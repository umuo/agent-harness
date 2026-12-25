"""
流式输出的测试：拼装器、OpenAI 流式块翻译、以及 OpenAICompatProvider.stream() 的端到端行为。

所属阶段：S04 流式输出
说明：
  - 网络部分用 httpx.MockTransport + 自定义的分块字节流，按任意大小切块"播放"录制好的 SSE 文本，
    完全离线。Java 类比：OkHttp 的 MockWebServer 配合限速的响应体。
"""

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from typing import Any

import httpx
import pytest

from harness.messages import (
    AssistantMessage,
    FinishReason,
    ModelRequest,
    StreamCompleted,
    StreamEvent,
    StreamTextDelta,
    StreamToolCallDelta,
    ToolCall,
    Usage,
    UserMessage,
)
from harness.providers import (
    OpenAICompatProvider,
    ProviderHTTPError,
    ProviderResponseError,
    ProviderStreamError,
)
from harness.providers.openai_compat import apply_openai_chunk, build_request_body
from harness.providers.streaming import ResponseAccumulator

_REQUEST = ModelRequest(messages=(UserMessage(content="hi"),))


def _sse(*chunks: Any, done: bool = True) -> str:
    """把若干个 JSON 块拼成一段 SSE 文本，模拟录制下来的流式响应。"""
    text = "".join(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks)
    return text + ("data: [DONE]\n\n" if done else "")


def _delta(delta: dict[str, Any], finish_reason: str | None = None) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}


def _tool_fragment(
    index: int, *, call_id: str | None = None, name: str | None = None, arguments: str = ""
) -> dict[str, Any]:
    fragment: dict[str, Any] = {"index": index, "function": {"arguments": arguments}}
    if call_id is not None:
        fragment["id"] = call_id
        fragment["type"] = "function"
    if name is not None:
        fragment["function"]["name"] = name
    return _delta({"tool_calls": [fragment]})


_TEXT_STREAM = _sse(
    {"model": "gpt-x", **_delta({"role": "assistant", "content": ""})},
    _delta({"content": "你好"}),
    _delta({"content": "，世界"}),
    _delta({}, finish_reason="stop"),
    {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}},
)


class _ChunkedStream(httpx.AsyncByteStream):
    """按固定字节数切块"播放"的响应体，并记录自己有没有被关闭。"""

    def __init__(self, payload: bytes, chunk_size: int) -> None:
        self._payload = payload
        self._chunk_size = chunk_size
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for start in range(0, len(self._payload), self._chunk_size):
            yield self._payload[start : start + self._chunk_size]

    async def aclose(self) -> None:
        self.closed = True


def _stream_provider(
    text: str,
    *,
    chunk_size: int = 10_000,
    status_code: int = 200,
    content_type: str = "text/event-stream",
    captured: list[httpx.Request] | None = None,
    **provider_kwargs: Any,
) -> tuple[OpenAICompatProvider, httpx.AsyncClient, _ChunkedStream]:
    body = _ChunkedStream(text.encode("utf-8"), chunk_size)

    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        return httpx.Response(status_code, headers={"content-type": content_type}, stream=body)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatProvider(
        base_url="https://api.example.com/v1",
        api_key="sk-secret",
        model="gpt-x",
        client=client,
        **provider_kwargs,
    )
    return provider, client, body


async def _collect(provider: OpenAICompatProvider) -> list[StreamEvent]:
    return [event async for event in provider.stream(_REQUEST)]


def _final(events: Sequence[StreamEvent]) -> StreamCompleted:
    last = events[-1]
    assert isinstance(last, StreamCompleted)
    return last


# ---------------------------------------------------------------- 拼装器与流式块翻译（纯函数）


def _feed(chunks: Sequence[dict[str, Any]]) -> tuple[list[StreamEvent], ResponseAccumulator]:
    accumulator = ResponseAccumulator()
    events: list[StreamEvent] = []
    for chunk in chunks:
        events.extend(apply_openai_chunk(accumulator, chunk))
    return events, accumulator


def test_text_chunks_accumulate_into_full_response() -> None:
    """文字片段逐个产出增量事件，最后拼成完整回复；空字符串的 role 块不产生增量。"""
    events, accumulator = _feed(
        [
            {"model": "gpt-x", **_delta({"role": "assistant", "content": ""})},
            _delta({"content": "你好"}),
            _delta({"content": "，世界"}),
            _delta({}, finish_reason="stop"),
        ]
    )

    assert events == [StreamTextDelta(text="你好"), StreamTextDelta(text="，世界")]
    response = accumulator.build()
    assert response.message == AssistantMessage(content="你好，世界")
    assert response.finish_reason is FinishReason.STOP
    assert response.model == "gpt-x"


def test_pitfall_final_usage_chunk_has_empty_choices() -> None:
    """坑：开启 include_usage 后，最后一个块是 {"choices": [], "usage": {...}}。

    写 chunk["choices"][0] 的代码会在这里 IndexError。正确做法是遍历 choices，并从块顶层读 usage。
    """
    events, accumulator = _feed(
        [
            _delta({"content": "ok"}, finish_reason="stop"),
            {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 1}},
        ]
    )

    assert events == [StreamTextDelta(text="ok")]
    assert accumulator.build().usage == Usage(input_tokens=7, output_tokens=1)


def test_pitfall_tool_call_arguments_arrive_as_fragments() -> None:
    """坑：工具调用的参数是一段一段到达的半截 JSON，id 和 name 只在第一个碎片里。

    每个碎片单独都不是合法 JSON，必须按 index 累加，流结束后才能得到完整参数。
    """
    events, accumulator = _feed(
        [
            _tool_fragment(0, call_id="call_1", name="get_weather", arguments=""),
            _tool_fragment(0, arguments='{"ci'),
            _tool_fragment(0, arguments='ty": "北'),
            _tool_fragment(0, arguments='京"}'),
            _delta({}, finish_reason="tool_calls"),
        ]
    )

    assert events[0] == StreamToolCallDelta(index=0, id="call_1", name="get_weather", arguments="")
    assert [e.arguments for e in events if isinstance(e, StreamToolCallDelta)][1:] == [
        '{"ci',
        'ty": "北',
        '京"}',
    ]
    response = accumulator.build()
    assert response.message.content is None
    assert response.message.tool_calls == (
        ToolCall(id="call_1", name="get_weather", arguments='{"city": "北京"}'),
    )
    assert response.finish_reason is FinishReason.TOOL_CALLS


def test_pitfall_interleaved_tool_calls_grouped_by_index() -> None:
    """坑：两个工具调用的碎片交错到达（0 号一段、1 号一段、0 号一段……）。

    如果按到达顺序把参数拼在一起，两个工具的参数会混成一团。必须按 index 分组。
    """
    _, accumulator = _feed(
        [
            _tool_fragment(0, call_id="c_a", name="add", arguments=""),
            _tool_fragment(1, call_id="c_b", name="get_weather", arguments=""),
            _tool_fragment(0, arguments='{"a": 1,'),
            _tool_fragment(1, arguments='{"city":'),
            _tool_fragment(0, arguments=' "b": 2}'),
            _tool_fragment(1, arguments=' "上海"}'),
            _delta({}, finish_reason="tool_calls"),
        ]
    )

    assert accumulator.build().message.tool_calls == (
        ToolCall(id="c_a", name="add", arguments='{"a": 1, "b": 2}'),
        ToolCall(id="c_b", name="get_weather", arguments='{"city": "上海"}'),
    )


def test_pitfall_repeated_name_in_every_fragment_not_concatenated() -> None:
    """坑：有的实现在每个碎片里都重复完整的 id 和 name。简单拼接会得到 "addaddadd"。"""
    _, accumulator = _feed(
        [
            _tool_fragment(0, call_id="c1", name="add", arguments='{"a":'),
            _tool_fragment(0, call_id="c1", name="add", arguments=" 1,"),
            _tool_fragment(0, call_id="c1", name="add", arguments=' "b": 2}'),
            _delta({}, finish_reason="tool_calls"),
        ]
    )

    assert accumulator.build().message.tool_calls == (
        ToolCall(id="c1", name="add", arguments='{"a": 1, "b": 2}'),
    )


def test_missing_index_falls_back_to_tool_call_id() -> None:
    """防御性处理：碎片缺少 index 时，用 id 判断是不是新的工具调用，不带 id 的归到上一个。"""
    chunks = [
        _delta({"tool_calls": [{"id": "c1", "function": {"name": "a", "arguments": "{"}}]}),
        _delta({"tool_calls": [{"function": {"arguments": "}"}}]}),
        _delta({"tool_calls": [{"id": "c2", "function": {"name": "b", "arguments": "{}"}}]}),
        _delta({}, finish_reason="tool_calls"),
    ]
    _, accumulator = _feed(chunks)

    assert accumulator.build().message.tool_calls == (
        ToolCall(id="c1", name="a", arguments="{}"),
        ToolCall(id="c2", name="b", arguments="{}"),
    )


def test_pitfall_tool_call_missing_id_at_end_raises() -> None:
    """坑：流结束时某个工具调用始终没收到 id 或 name，说明数据残缺，不能拼出一个坏的 ToolCall。"""
    _, accumulator = _feed(
        [_tool_fragment(0, arguments='{"x": 1}'), _delta({}, finish_reason="tool_calls")]
    )

    with pytest.raises(ProviderResponseError, match="缺少 id 或 name"):
        accumulator.build()


def test_pitfall_error_chunk_inside_200_stream() -> None:
    """坑：HTTP 状态码是 200，但流到一半厂商发来一个错误块（如触发限流或内容审核）。"""
    accumulator = ResponseAccumulator()

    with pytest.raises(ProviderResponseError, match="rate limit"):
        apply_openai_chunk(accumulator, {"error": {"message": "rate limit exceeded"}})


def test_stream_request_body_options() -> None:
    """流式请求要带 stream=true；默认开启 include_usage，也可以关闭（个别兼容实现不认这个字段）。"""
    with_usage = build_request_body(_REQUEST, "m", stream=True)
    without_usage = build_request_body(_REQUEST, "m", stream=True, include_usage=False)
    non_stream = build_request_body(_REQUEST, "m")

    assert with_usage["stream"] is True
    assert with_usage["stream_options"] == {"include_usage": True}
    assert "stream_options" not in without_usage
    assert "stream" not in non_stream


# ---------------------------------------------------------------- Provider.stream() 端到端


@pytest.mark.asyncio
async def test_stream_end_to_end_text_and_usage() -> None:
    """完整的文字流：边收边产出增量，最后的 StreamCompleted 带完整回复和用量。"""
    captured: list[httpx.Request] = []
    provider, client, _ = _stream_provider(_TEXT_STREAM, captured=captured)

    async with client:
        events = await _collect(provider)

    assert events[:-1] == [StreamTextDelta(text="你好"), StreamTextDelta(text="，世界")]
    final = _final(events)
    assert final.response.message == AssistantMessage(content="你好，世界")
    assert final.response.usage == Usage(input_tokens=5, output_tokens=3)
    sent = json.loads(captured[0].content)
    assert sent["stream"] is True
    assert sent["stream_options"] == {"include_usage": True}


@pytest.mark.asyncio
async def test_pitfall_utf8_character_split_across_byte_chunks() -> None:
    """坑：一个中文字符在 UTF-8 里占 3 个字节，网络块可能正好从中间切开。

    每块单独 bytes.decode() 会直接抛 UnicodeDecodeError（下面先演示这个坑）。
    Provider 用增量解码器，即使每块只有 1 个字节，结果也必须完全正确。
    """
    with pytest.raises(UnicodeDecodeError):
        "你".encode()[:2].decode("utf-8")

    provider, client, _ = _stream_provider(_TEXT_STREAM, chunk_size=1)
    async with client:
        events = await _collect(provider)

    assert _final(events).response.message.content == "你好，世界"


@pytest.mark.asyncio
async def test_pitfall_stream_cut_off_midway_raises() -> None:
    """坑：连接在中途断开，既没有 [DONE] 也没有 finish_reason。

    已经收到的"你好"只是半截回复，绝不能当成完整响应交给上层。
    """
    text = _sse(_delta({"content": "你好"}), done=False)
    provider, client, _ = _stream_provider(text)

    received: list[StreamEvent] = []
    async with client:
        with pytest.raises(ProviderStreamError, match="中途断开"):
            async for event in provider.stream(_REQUEST):
                received.append(event)

    assert received == [StreamTextDelta(text="你好")]


@pytest.mark.asyncio
async def test_pitfall_truncated_last_event_raises() -> None:
    """坑：连接恰好在一个事件中间断开，最后一个 data 是半截 JSON。"""
    text = _sse(_delta({"content": "你好"}), done=False) + 'data: {"choices": [{"del'
    provider, client, _ = _stream_provider(text)

    async with client:
        with pytest.raises(ProviderStreamError, match="不是合法 JSON"):
            await _collect(provider)


@pytest.mark.asyncio
async def test_finish_reason_without_done_is_accepted() -> None:
    """收到了 finish_reason 但没收到 [DONE]（例如在 usage 块之前断开）。

    回复内容已经完整，只是缺少 usage，按正常结束处理。
    """
    text = _sse(_delta({"content": "完整回复"}, finish_reason="stop"), done=False)
    provider, client, _ = _stream_provider(text)

    async with client:
        events = await _collect(provider)

    final = _final(events)
    assert final.response.message.content == "完整回复"
    assert final.response.usage is None


@pytest.mark.asyncio
async def test_pitfall_http_error_body_must_be_read_before_access() -> None:
    """坑：流式请求返回 4xx/5xx 时，响应体还没读。

    直接访问 response.text 会抛 httpx.ResponseNotRead。
    必须先 aread() 才能拿到厂商给出的错误原因。
    """
    provider, client, _ = _stream_provider(
        json.dumps({"error": {"message": "Invalid API key"}}),
        status_code=401,
        content_type="application/json",
    )

    async with client:
        with pytest.raises(ProviderHTTPError, match="Invalid API key") as info:
            await _collect(provider)

    assert info.value.status_code == 401


@pytest.mark.asyncio
async def test_pitfall_server_ignores_stream_flag_returns_json() -> None:
    """坑：部分厂商或代理忽略 stream=true，直接返回完整 JSON。降级为非流式解析，调用方无感知。"""
    message = {"role": "assistant", "content": "一次性返回"}
    body = {"model": "gpt-x", "choices": [{"message": message, "finish_reason": "stop"}]}
    provider, client, _ = _stream_provider(json.dumps(body), content_type="application/json")

    async with client:
        events = await _collect(provider)

    assert events[0] == StreamTextDelta(text="一次性返回")
    assert _final(events).response.message.content == "一次性返回"


@pytest.mark.asyncio
async def test_pitfall_abandoned_stream_closes_http_connection() -> None:
    """坑：调用方只取了第一个事件就不要了。用 aclosing 包住，HTTP 响应体必须被及时关闭。"""
    provider, client, body = _stream_provider(_TEXT_STREAM, chunk_size=5)

    async with client:
        async with aclosing(provider.stream(_REQUEST)) as events:
            async for _ in events:
                break
        assert body.closed is True


@pytest.mark.asyncio
async def test_recorded_deepseek_stream_shape() -> None:
    """按 S04 实测录下的 DeepSeek 流式格式回放（字段结构照抄，内容有删减）。

    和 OpenAI 示例相比的差异，正是兼容层要扛住的东西：
      - 先流式输出 reasoning_content（思考过程），此时 content 是 null；
      - 每个块都带 "usage": null，最后一个带 finish_reason 的块里直接给出 usage，
        而不是单独再发一个 choices 为空的块；
      - 结束块里 "tool_calls": null、"content": ""。
    """
    head = {"id": "x", "object": "chat.completion.chunk", "model": "deepseek-flash"}
    chunks: list[dict[str, Any]] = [
        {
            **head,
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": None, "reasoning_content": ""},
                    "finish_reason": None,
                }
            ],
            "usage": None,
        },
        {
            **head,
            "choices": [
                {
                    "index": 0,
                    "delta": {"content": None, "reasoning_content": "The user asks"},
                    "finish_reason": None,
                }
            ],
            "usage": None,
        },
    ]
    for index, (call_id, city) in enumerate([("call_00_a", "北京"), ("call_01_b", "上海")]):
        fragments = ["", '{"', "city", '"', ': "', city, '"', "}"]
        for position, piece in enumerate(fragments):
            call: dict[str, Any] = {"index": index, "function": {"arguments": piece}}
            if position == 0:
                call.update(id=call_id, type="function")
                call["function"]["name"] = "get_weather"
            chunks.append(
                {
                    **head,
                    "choices": [
                        {"index": 0, "delta": {"tool_calls": [call]}, "finish_reason": None}
                    ],
                    "usage": None,
                }
            )
    chunks.append(
        {
            **head,
            "choices": [
                {
                    "index": 0,
                    "delta": {"content": "", "reasoning_content": None, "tool_calls": None},
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 292, "completion_tokens": 97, "total_tokens": 389},
        }
    )
    provider, client, _ = _stream_provider(_sse(*chunks), chunk_size=17)

    async with client:
        events = await _collect(provider)

    assert not any(isinstance(e, StreamTextDelta) for e in events)  # 思考过程暂不输出（S10）
    response = _final(events).response
    assert response.message.content == ""
    assert response.message.tool_calls == (
        ToolCall(id="call_00_a", name="get_weather", arguments='{"city": "北京"}'),
        ToolCall(id="call_01_b", name="get_weather", arguments='{"city": "上海"}'),
    )
    assert response.finish_reason is FinishReason.TOOL_CALLS
    assert response.usage == Usage(input_tokens=292, output_tokens=97)


@pytest.mark.asyncio
async def test_include_usage_can_be_disabled() -> None:
    """个别兼容实现不认 stream_options 字段，可以通过构造参数关闭。"""
    captured: list[httpx.Request] = []
    provider, client, _ = _stream_provider(
        _TEXT_STREAM, captured=captured, stream_include_usage=False
    )

    async with client:
        await _collect(provider)

    assert "stream_options" not in json.loads(captured[0].content)
