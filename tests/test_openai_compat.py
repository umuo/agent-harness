"""
OpenAI 兼容适配器的测试。

所属阶段：S01 统一消息模型 + 第一个 Provider
说明：
  - 格式转换函数是纯函数，直接测。
  - 网络部分用 httpx.MockTransport：httpx 官方提供的假传输层，请求不会真的发出去，
    而是交给我们写的处理函数，由它返回预设的响应。Java 类比：OkHttp 的 MockWebServer。
"""

import json
from typing import Any

import httpx
import pytest

from harness.messages import (
    AssistantMessage,
    FinishReason,
    ModelRequest,
    SystemMessage,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)
from harness.providers import (
    ContextLengthError,
    ErrorCategory,
    OpenAICompatProvider,
    ProviderConnectionError,
    ProviderHTTPError,
    ProviderResponseError,
    ProviderTimeoutError,
)
from harness.providers.openai_compat import (
    build_request_body,
    parse_openai_response,
    to_openai_messages,
)

_WEATHER_TOOL = ToolSpec(
    name="get_weather",
    description="查询城市天气",
    parameters={"type": "object", "properties": {"city": {"type": "string"}}},
)


def _response_json(message: dict[str, Any], finish_reason: Any = "stop", **extra: Any) -> Any:
    """构造一个 Chat Completions 响应 JSON。"""
    return {"choices": [{"message": message, "finish_reason": finish_reason}], **extra}


# ---------------------------------------------------------------- 内部格式 → 线上格式


def test_converts_all_message_types_to_openai_format() -> None:
    """四种消息都能正确转换。"""
    wire = to_openai_messages(
        [
            SystemMessage(content="你是助手"),
            UserMessage(content="北京天气"),
            AssistantMessage(
                tool_calls=(ToolCall(id="c1", name="get_weather", arguments='{"city":"北京"}'),)
            ),
            ToolResult(tool_call_id="c1", content="晴，25 度"),
        ]
    )

    assert wire == [
        {"role": "system", "content": "你是助手"},
        {"role": "user", "content": "北京天气"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "get_weather", "arguments": '{"city":"北京"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "晴，25 度"},
    ]


def test_pitfall_tool_result_is_error_dropped_for_openai() -> None:
    """坑：OpenAI 协议没有 is_error 字段，多发一个字段可能被严格的兼容实现拒绝。

    转换时丢弃它，错误信息本身已经写在 content 里。
    """
    wire = to_openai_messages([ToolResult(tool_call_id="c1", content="文件不存在", is_error=True)])

    assert wire == [{"role": "tool", "tool_call_id": "c1", "content": "文件不存在"}]


def test_pitfall_empty_tools_field_is_omitted() -> None:
    """坑：没有工具时发送 "tools": []，OpenAI 会返回 400。必须整个省略这个字段。"""
    request = ModelRequest(messages=(UserMessage(content="你好"),))

    body = build_request_body(request, model="gpt-x")

    assert "tools" not in body


def test_tools_are_converted_when_present() -> None:
    request = ModelRequest(messages=(UserMessage(content="天气"),), tools=(_WEATHER_TOOL,))

    body = build_request_body(request, model="gpt-x")

    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "查询城市天气",
                "parameters": _WEATHER_TOOL.parameters,
            },
        }
    ]


# ---------------------------------------------------------------- 线上格式 → 内部格式


def test_parses_plain_text_response() -> None:
    response = parse_openai_response(
        _response_json(
            {"role": "assistant", "content": "你好！"},
            usage={"prompt_tokens": 10, "completion_tokens": 3},
            model="gpt-x-2026",
        )
    )

    assert response.message == AssistantMessage(content="你好！")
    assert response.finish_reason is FinishReason.STOP
    assert response.usage is not None
    assert (response.usage.input_tokens, response.usage.output_tokens) == (10, 3)
    assert response.model == "gpt-x-2026"


def test_pitfall_assistant_content_null_when_only_calling_tools() -> None:
    """坑：模型只调用工具、不说话时，content 是 null 而不是空字符串。

    如果代码里写 response.content.strip() 之类的操作，就会在这里崩溃。
    """
    response = parse_openai_response(
        _response_json(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "get_weather", "arguments": '{"city":"北京"}'},
                    }
                ],
            },
            finish_reason="tool_calls",
        )
    )

    assert response.message.content is None
    assert response.message.tool_calls == (
        ToolCall(id="c1", name="get_weather", arguments='{"city":"北京"}'),
    )
    assert response.finish_reason is FinishReason.TOOL_CALLS


def test_pitfall_content_empty_string_instead_of_null() -> None:
    """坑：只调用工具时，OpenAI 返回 content=null，而 DeepSeek 实测返回 content=""。

    S01 用真实模型运行时发现的差异。两种写法都要能解析，并且原样保留，
    回传时和厂商当初返回的一致。
    下游判断"有没有文字"要用真假值（if content:），用 is not None 会把空字符串当成有文字。
    """
    response = parse_openai_response(
        _response_json(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "t", "arguments": "{}"}}
                ],
            },
            finish_reason="tool_calls",
        )
    )

    assert response.message.content == ""
    assert not response.message.content  # 用真假值判断：None 和 "" 都表示"没有文字"
    assert to_openai_messages([response.message])[0]["content"] == ""


def test_pitfall_tool_call_arguments_is_json_string_not_object() -> None:
    """坑：协议里 arguments 是 JSON **字符串**，不是对象，而且可能不是合法 JSON。

    解析响应时不能对它做 json.loads 然后在失败时报错，要原样保留，交给 S03 处理。
    """
    response = parse_openai_response(
        _response_json(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "get_weather", "arguments": '{"city": "北'},
                    }
                ],
            },
            finish_reason="tool_calls",
        )
    )

    assert response.message.tool_calls[0].arguments == '{"city": "北'


def test_pitfall_finish_reason_stop_but_has_tool_calls() -> None:
    """坑：部分兼容实现在有工具调用时也返回 finish_reason="stop"。

    所以 tool_calls 必须照常解析出来，Loop 也要以 tool_calls 是否为空为准（S02），
    不能只看 finish_reason。
    """
    response = parse_openai_response(
        _response_json(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "t", "arguments": "{}"}}
                ],
            },
            finish_reason="stop",
        )
    )

    assert response.finish_reason is FinishReason.STOP
    assert len(response.message.tool_calls) == 1


def test_pitfall_tool_calls_null_treated_as_no_tool_calls() -> None:
    """坑：有的厂商返回 "tool_calls": null，直接遍历 None 会抛 TypeError。"""
    response = parse_openai_response(
        _response_json({"role": "assistant", "content": "好的", "tool_calls": None})
    )

    assert response.message.tool_calls == ()


@pytest.mark.parametrize("raw", ["eos", None, "something_new"])
def test_pitfall_unexpected_finish_reason_becomes_unknown(raw: Any) -> None:
    """坑：finish_reason 可能是约定之外的值，或者干脆是 null。

    映射成 UNKNOWN 而不是报错，原始值保留下来方便排查。
    """
    response = parse_openai_response(
        _response_json({"role": "assistant", "content": "hi"}, finish_reason=raw)
    )

    assert response.finish_reason is FinishReason.UNKNOWN
    assert response.raw_finish_reason == raw


def test_pitfall_missing_usage_is_none() -> None:
    """坑：部分兼容厂商不返回 usage，或者字段不完整。不能因此报错。"""
    no_usage = parse_openai_response(_response_json({"role": "assistant", "content": "hi"}))
    partial = parse_openai_response(
        _response_json({"role": "assistant", "content": "hi"}, usage={"prompt_tokens": 5})
    )

    assert no_usage.usage is None
    assert partial.usage is None


@pytest.mark.parametrize("data", [{}, {"choices": []}, {"choices": [{}]}, "不是对象", None])
def test_pitfall_malformed_response_raises_clear_error(data: Any) -> None:
    """坑：响应结构不完整时，直接取字段会抛出 KeyError / IndexError / TypeError，
    错误信息只有一个字段名，看不出是哪里的问题。

    统一转换成 ProviderResponseError，并在信息里附上响应内容。
    """
    with pytest.raises(ProviderResponseError, match="choices"):
        parse_openai_response(data)


def test_assistant_message_round_trip() -> None:
    """模型返回的 assistant 消息，下一轮要原样回传给模型。

    坑：回传时格式必须和模型当初返回的一致（type 为 "function"、arguments 是字符串），
    否则模型 API 会拒绝请求。
    """
    original_wire = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "get_weather", "arguments": '{"city":"北京"}'},
            }
        ],
    }

    parsed = parse_openai_response(_response_json(original_wire, finish_reason="tool_calls"))

    assert to_openai_messages([parsed.message]) == [original_wire]


# ---------------------------------------------------------------- 网络请求


def _provider_with(handler: Any, base_url: str = "https://api.example.com/v1") -> Any:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatProvider(
        base_url=base_url, api_key="sk-secret", model="gpt-x", client=client
    )
    return provider, client


@pytest.mark.asyncio
async def test_complete_sends_expected_http_request() -> None:
    """请求的 URL、鉴权头、请求体都正确，响应被正确解析。"""
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=_response_json({"role": "assistant", "content": "你好"}))

    provider, client = _provider_with(handler)
    async with client:
        response = await provider.complete(ModelRequest(messages=(UserMessage(content="hi"),)))

    request = captured[0]
    assert str(request.url) == "https://api.example.com/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer sk-secret"
    assert json.loads(request.content) == {
        "model": "gpt-x",
        "messages": [{"role": "user", "content": "hi"}],
    }
    assert response.message.content == "你好"


@pytest.mark.asyncio
async def test_pitfall_base_url_trailing_slash() -> None:
    """坑：用户填写的 base_url 带末尾斜杠，直接拼接会得到 "//chat/completions"。"""
    captured: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(str(request.url))
        return httpx.Response(200, json=_response_json({"role": "assistant", "content": "ok"}))

    provider, client = _provider_with(handler, base_url="https://api.example.com/v1/")
    async with client:
        await provider.complete(ModelRequest(messages=(UserMessage(content="hi"),)))

    assert captured == ["https://api.example.com/v1/chat/completions"]


@pytest.mark.asyncio
async def test_http_error_wrapped_with_status_and_body() -> None:
    """HTTP 错误被包装成 ProviderHTTPError，带上状态码和厂商给出的错误原因。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "Invalid API key"}})

    provider, client = _provider_with(handler)
    async with client:
        with pytest.raises(ProviderHTTPError, match="Invalid API key") as info:
            await provider.complete(ModelRequest(messages=(UserMessage(content="hi"),)))

    assert info.value.status_code == 401


@pytest.mark.asyncio
async def test_pitfall_non_json_200_response() -> None:
    """坑：网关或代理出错时，可能返回 200 状态码加一个 HTML 页面。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>Bad Gateway</html>")

    provider, client = _provider_with(handler)
    async with client:
        with pytest.raises(ProviderResponseError, match="不是合法 JSON"):
            await provider.complete(ModelRequest(messages=(UserMessage(content="hi"),)))


def test_pitfall_api_key_not_leaked_in_repr() -> None:
    """坑：对象被打印到日志或异常信息里时，把 API Key 一起带了出去。"""
    provider = OpenAICompatProvider(
        base_url="https://api.example.com/v1", api_key="sk-secret", model="gpt-x"
    )

    assert "sk-secret" not in repr(provider)
    assert "gpt-x" in repr(provider)


@pytest.mark.asyncio
async def test_pitfall_default_timeout_is_not_httpx_default() -> None:
    """坑：httpx 默认超时只有 5 秒，模型生成稍长的回复就会 ReadTimeout。"""
    async with OpenAICompatProvider(
        base_url="https://api.example.com/v1", api_key="k", model="m"
    ) as provider:
        # 测试里读取私有属性：只为验证配置，这个检查没有更好的公开入口。
        assert provider._client.timeout.read == 120.0  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_pitfall_injected_client_not_closed_by_provider() -> None:
    """坑：Provider 关闭了外部传进来的 client，外部后续再用它时报错。

    原则：谁创建，谁关闭。外部传入的 client 由外部负责。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_response_json({"role": "assistant", "content": "ok"}))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with OpenAICompatProvider(
        base_url="https://api.example.com/v1", api_key="k", model="m", client=client
    ):
        pass

    assert not client.is_closed
    await client.aclose()


# ---------------------------------------------------------------- S05：网络异常与 HTTP 分类


@pytest.mark.asyncio
async def test_pitfall_httpx_timeout_and_network_errors_translated_in_complete() -> None:
    """坑（S05）：httpx 的超时和连接异常直接裸抛到上层，导致重试器和 Loop 被迫依赖 httpx。

    正确做法：在 Provider 适配层统一转成 ProviderTimeoutError / ProviderConnectionError。
    """

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("读取超时", request=request)

    provider, client = _provider_with(timeout_handler)
    async with client:
        with pytest.raises(ProviderTimeoutError) as info:
            await provider.complete(ModelRequest(messages=(UserMessage(content="hi"),)))
    assert info.value.retryable is True
    assert info.value.category is ErrorCategory.TIMEOUT

    def conn_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("无法连接", request=request)

    provider2, client2 = _provider_with(conn_handler)
    async with client2:
        with pytest.raises(ProviderConnectionError) as info2:
            await provider2.complete(ModelRequest(messages=(UserMessage(content="hi"),)))
    assert info2.value.retryable is True
    assert info2.value.category is ErrorCategory.CONNECTION


@pytest.mark.asyncio
async def test_pitfall_httpx_errors_translated_during_stream_open_and_read() -> None:
    """坑（S05）：流式请求在建连时超时，或者在读流中途连接被重置，都要转成 Provider 异常。"""

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("建连超时", request=request)

    provider, client = _provider_with(timeout_handler)
    async with client:
        with pytest.raises(ProviderTimeoutError):
            async for _ in provider.stream(ModelRequest(messages=(UserMessage(content="hi"),))):
                pass

    class _BreakingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"index":0,"delta":{"content":"\xe4\xbd\xa0"}}]}\n\n'
            raise httpx.RemoteProtocolError("peer closed connection")

    def breaking_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=_BreakingStream()
        )

    provider2, client2 = _provider_with(breaking_handler)
    async with client2:
        with pytest.raises(ProviderConnectionError):
            async for _ in provider2.stream(ModelRequest(messages=(UserMessage(content="hi"),))):
                pass


@pytest.mark.asyncio
async def test_http_429_parses_retry_after_header_for_complete_and_stream() -> None:
    """429 响应里的 Retry-After 头在非流式和流式路径下都会被解析并挂到异常上。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "3"}, text="rate limited")

    provider, client = _provider_with(handler)
    async with client:
        with pytest.raises(ProviderHTTPError) as info:
            await provider.complete(ModelRequest(messages=(UserMessage(content="hi"),)))
        assert info.value.status_code == 429
        assert info.value.retryable is True
        assert info.value.retry_after == 3.0

        with pytest.raises(ProviderHTTPError) as stream_info:
            async for _ in provider.stream(ModelRequest(messages=(UserMessage(content="hi"),))):
                pass
        assert stream_info.value.status_code == 429
        assert stream_info.value.retry_after == 3.0


@pytest.mark.asyncio
async def test_http_400_context_length_exceeded_raises_context_length_error() -> None:
    """400 上下文超长响应在适配器里被识别为 ContextLengthError（供 S11 兜底）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": "context_length_exceeded",
                    "message": "This model's maximum context length is 128000 tokens.",
                }
            },
        )

    provider, client = _provider_with(handler)
    async with client:
        with pytest.raises(ContextLengthError) as info:
            await provider.complete(ModelRequest(messages=(UserMessage(content="很长"),)))
    assert info.value.status_code == 400
    assert info.value.retryable is False
    assert info.value.category is ErrorCategory.CONTEXT_LENGTH
