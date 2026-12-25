"""
OpenAI 兼容的 Chat Completions 适配器（非流式 complete() + 流式 stream()）。

所属阶段：S01 统一消息模型 + 第一个 Provider（S04 增加流式输出，S05 增加网络与 HTTP 错误分类）
解决的坑：
  - 工具调用的 arguments 在协议里是 JSON **字符串**，不是 JSON 对象。
  - 只调用工具时，assistant 消息的 content 可能是 null（OpenAI）或空字符串 ""（DeepSeek 实测）。
  - 部分兼容厂商返回 "tool_calls": null，或者根本不返回 usage。
  - finish_reason 不可靠：可能是约定之外的值；有工具调用时也可能是 "stop"，
    所以 Loop 要以 tool_calls 是否为空为准，不能只看 finish_reason。
  - 请求里带 "tools": [] 空数组会被 OpenAI 以 400 拒绝，没有工具时要整个省略这个字段。
  - httpx 默认超时只有 5 秒，模型稍微想久一点就会 ReadTimeout。
  - 把带 api_key 的对象打印到日志里，导致密钥泄露。
  - （S04）usage 只在最后一个块里，而且那个块的 choices 是空数组，直接取 choices[0] 会 IndexError。
  - （S04）字节块可能把一个中文字符（3 个字节）拦腰切开，每块单独 decode 会报错或乱码。
  - （S04）流式响应出错时，body 还没读，直接访问 response.text 会抛 httpx.ResponseNotRead。
  - （S04）流在中途断开：没收到 [DONE] 也没收到 finish_reason，不能把半截回复当成完整的。
  - （S04）HTTP 200 的流里夹带一个 {"error": ...} 块。
  - （S04）厂商或代理忽略 stream=true，直接返回完整 JSON。
设计要点：
  - 格式转换写成纯函数（to_openai_messages / to_openai_tools / parse_openai_response），
    不碰网络，单元测试最好写。
  - 只关闭自己创建的 httpx 客户端，外部传入的客户端由外部负责关闭。
  - 流式分三层：增量 UTF-8 解码 → SSEParser（协议，厂商中立）→ apply_openai_chunk
    （OpenAI 格式翻译）→ ResponseAccumulator（拼装，厂商中立）。只有第三层是 OpenAI 专用的。
业界参考：
  - OpenAI 官方 Chat Completions API 文档（请求与响应格式）。
  - Vercel AI SDK 的 openai-compatible provider：同样把格式转换和网络请求分开。
"""

import codecs
import json
from collections.abc import AsyncGenerator, Sequence
from types import TracebackType
from typing import Any, Self, assert_never

import httpx

from harness.messages import (
    AssistantMessage,
    FinishReason,
    Message,
    ModelRequest,
    ModelResponse,
    StreamCompleted,
    StreamEvent,
    SystemMessage,
    ToolCall,
    ToolResult,
    ToolSpec,
    Usage,
    UserMessage,
)
from harness.providers.base import (
    ProviderConnectionError,
    ProviderResponseError,
    ProviderStreamError,
    ProviderTimeoutError,
    classify_http_error,
)
from harness.providers.sse import SSEEvent, SSEParser
from harness.providers.streaming import ResponseAccumulator, events_from_response

# 协议里的 JSON 对象。取舍：线上格式用 dict 表示，不再为它单独建 pydantic 模型，
# 因为它只在本模块内部短暂存在，用完就转换成内部模型。
JsonObject = dict[str, Any]

_FINISH_REASON_MAP: dict[str, FinishReason] = {
    "stop": FinishReason.STOP,
    "tool_calls": FinishReason.TOOL_CALLS,
    # 旧版 function calling 接口使用的取值，部分兼容厂商仍会返回。
    "function_call": FinishReason.TOOL_CALLS,
    "length": FinishReason.LENGTH,
    "content_filter": FinishReason.CONTENT_FILTER,
}

# 坑：httpx 默认超时是 5 秒，生成较长回复时很容易超时。
_DEFAULT_TIMEOUT_SECONDS = 120.0


# ---------------------------------------------------------------- 内部格式 → 线上格式


def to_openai_messages(messages: Sequence[Message]) -> list[JsonObject]:
    """把内部消息列表转成 Chat Completions 的 messages 字段。"""
    wire: list[JsonObject] = []
    for message in messages:
        # match 是 Python 3.10 的结构化模式匹配，类似 Java 21 对 sealed 类型的 switch 模式匹配。
        match message:
            case SystemMessage():
                # 取舍：OpenAI 较新的推理模型推荐使用 "developer" 角色，但 "system" 仍被兼容，
                #       而且绝大多数兼容厂商只认 "system"，所以统一用 "system"。
                wire.append({"role": "system", "content": message.content})
            case UserMessage():
                wire.append({"role": "user", "content": message.content})
            case AssistantMessage():
                wire.append(_assistant_to_openai(message))
            case ToolResult():
                # 取舍：OpenAI 协议没有 is_error 字段，这里丢弃；错误内容本身已经写在 content 里。
                wire.append(
                    {
                        "role": "tool",
                        "tool_call_id": message.tool_call_id,
                        "content": message.content,
                    }
                )
            case _:
                # assert_never：如果将来 Message 新增了一种类型却忘了在这里处理，
                # pyright 会在这一行报错。Java 类比：sealed 接口的 switch 不写全会编译失败。
                assert_never(message)
    return wire


def _assistant_to_openai(message: AssistantMessage) -> JsonObject:
    # 坑：只调用工具时，OpenAI 返回 content=null（None），DeepSeek 实测返回 content=""。
    #     这里原样回传，不擅自把 None 改空串或把空串改 None，保证和厂商当初返回的一致。
    wire: JsonObject = {"role": "assistant", "content": message.content}
    if message.tool_calls:
        # 坑：把模型自己的工具调用回传给它时，格式必须和它当初返回的一致：
        #     type 固定为 "function"，arguments 是字符串。
        wire["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in message.tool_calls
        ]
    return wire


def to_openai_tools(tools: Sequence[ToolSpec]) -> list[JsonObject]:
    """把工具说明转成 Chat Completions 的 tools 字段。"""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in tools
    ]


def build_request_body(
    request: ModelRequest,
    model: str,
    *,
    stream: bool = False,
    include_usage: bool = True,
) -> JsonObject:
    """组装完整的请求体。"""
    body: JsonObject = {"model": model, "messages": to_openai_messages(request.messages)}
    # 坑：没有工具时必须省略 tools 字段，发送空数组会被 OpenAI 以 400 拒绝。
    if request.tools:
        body["tools"] = to_openai_tools(request.tools)
    if stream:
        body["stream"] = True
        if include_usage:
            # 坑：流式模式默认不返回 usage，必须显式开启。开启后会在 [DONE] 之前多发一个
            #     choices 为空数组、只带 usage 的块。个别兼容实现不认这个字段，所以做成可关闭。
            body["stream_options"] = {"include_usage": True}
    return body


# ---------------------------------------------------------------- 线上格式 → 内部格式


def parse_openai_response(data: Any) -> ModelResponse:
    """把 Chat Completions 的响应 JSON 转成内部的 ModelResponse。

    参数类型是 Any 而不是 dict：响应来自外部，不能假设它的结构一定正确。
    """
    try:
        choice = data["choices"][0]
        raw_message = choice["message"]
    except (KeyError, IndexError, TypeError) as error:
        # 坑：不做这层转换的话，调用方只会看到一个光秃秃的 KeyError('choices')。
        raise ProviderResponseError(f"响应缺少 choices[0].message：{_preview(data)}") from error

    content = raw_message.get("content")
    if content is not None and not isinstance(content, str):
        raise ProviderResponseError(f"message.content 既不是字符串也不是 null：{_preview(content)}")

    # 坑：有的厂商不返回 tool_calls 字段，有的返回 "tool_calls": null，两种情况都当作没有工具调用。
    raw_tool_calls = raw_message.get("tool_calls") or []
    tool_calls = tuple(_parse_tool_call(raw) for raw in raw_tool_calls)

    raw_finish_reason = choice.get("finish_reason")
    finish_reason = _FINISH_REASON_MAP.get(raw_finish_reason or "", FinishReason.UNKNOWN)

    return ModelResponse(
        message=AssistantMessage(content=content, tool_calls=tool_calls),
        finish_reason=finish_reason,
        raw_finish_reason=raw_finish_reason,
        usage=_parse_usage(data.get("usage")),
        model=data.get("model"),
    )


def _parse_tool_call(raw: Any) -> ToolCall:
    try:
        function = raw["function"]
        call_id = raw["id"]
        name = function["name"]
        arguments = function.get("arguments", "")
    except (KeyError, TypeError) as error:
        raise ProviderResponseError(f"工具调用缺少必需字段：{_preview(raw)}") from error

    # 坑：协议规定 arguments 是 JSON 字符串。防御性处理：万一某个兼容实现返回了 JSON 对象，
    #     就把它序列化回字符串，保持内部格式统一【个别厂商的行为待核实】。
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments, ensure_ascii=False)

    # 为什么：这里不校验 arguments 是不是合法 JSON。
    #         不合法的参数要作为错误回传给模型，让它自己改正（S03），而不是在解析响应时就失败。
    return ToolCall(id=call_id, name=name, arguments=arguments)


def _parse_usage(raw: Any) -> Usage | None:
    if not isinstance(raw, dict):
        return None
    input_tokens = raw.get("prompt_tokens")
    output_tokens = raw.get("completion_tokens")
    if not isinstance(input_tokens, int) or not isinstance(output_tokens, int):
        return None
    # 内部字段名用厂商中立的 input/output，OpenAI 叫 prompt/completion。
    return Usage(input_tokens=input_tokens, output_tokens=output_tokens)


def _preview(value: Any) -> str:
    """把任意值转成一小段文本，放进错误信息里。"""
    text = repr(value)
    return text if len(text) <= 300 else text[:300] + "…"


# ---------------------------------------------------------------- 流式块 → 内部增量（S04）


def apply_openai_chunk(accumulator: ResponseAccumulator, chunk: Any) -> list[StreamEvent]:
    """把一个流式块（chat.completion.chunk）的内容累加进拼装器，返回本块产生的增量事件。"""
    if not isinstance(chunk, dict):
        raise ProviderResponseError(f"流式块不是 JSON 对象：{_preview(chunk)}")
    if chunk.get("error") is not None:
        # 坑：HTTP 状态码是 200，但流到一半厂商发来一个错误块（例如触发限流或内容审核）。
        raise ProviderResponseError(f"流式响应中返回了错误：{_preview(chunk['error'])}")

    model = chunk.get("model")
    if isinstance(model, str) and model:
        accumulator.set_model(model)
    usage = _parse_usage(chunk.get("usage"))
    if usage is not None:
        accumulator.set_usage(usage)

    events: list[StreamEvent] = []
    # 坑：开启 include_usage 后，最后一个块是 {"choices": [], "usage": {...}}。
    #     直接写 chunk["choices"][0] 会在这里 IndexError，所以遍历而不是取下标。
    for choice in chunk.get("choices") or []:
        # 取舍：只支持 n=1（一次只要一个回复），忽略其他序号的 choice。
        if choice.get("index", 0) != 0:
            continue
        delta = choice.get("delta") or {}

        content = delta.get("content")
        if isinstance(content, str):
            text_event = accumulator.add_text(content)
            if text_event is not None:
                events.append(text_event)
        # TODO(S10)：DeepSeek 等推理模型会在 delta.reasoning_content 里流式输出思考过程，暂时忽略。

        for raw_call in delta.get("tool_calls") or []:
            function = raw_call.get("function") or {}
            call_id = raw_call.get("id")
            raw_index = raw_call.get("index")
            index = accumulator.resolve_index(
                raw_index if isinstance(raw_index, int) else None,
                call_id if isinstance(call_id, str) else None,
            )
            arguments = function.get("arguments") or ""
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments, ensure_ascii=False)
            events.append(
                accumulator.add_tool_call_fragment(
                    index,
                    call_id=call_id if isinstance(call_id, str) else None,
                    name=function.get("name") if isinstance(function.get("name"), str) else None,
                    arguments=arguments,
                )
            )

        raw_finish_reason = choice.get("finish_reason")
        if raw_finish_reason is not None:
            accumulator.set_finish_reason(
                _FINISH_REASON_MAP.get(raw_finish_reason, FinishReason.UNKNOWN), raw_finish_reason
            )
    return events


def _apply_sse_event(accumulator: ResponseAccumulator, event: SSEEvent) -> list[StreamEvent]:
    try:
        chunk = json.loads(event.data)
    except json.JSONDecodeError as error:
        # 坑：连接在一个事件中途断开时，最后一个 data 是半截 JSON。
        raise ProviderStreamError(f"流式数据不是合法 JSON：{event.data[:300]}") from error
    return apply_openai_chunk(accumulator, chunk)


# ---------------------------------------------------------------- 网络请求


class OpenAICompatProvider:
    """调用 OpenAI 兼容的 Chat Completions 接口。

    适用于 OpenAI、DeepSeek、通义千问、Kimi、本地 Ollama 等提供 OpenAI 兼容接口的服务。

    推荐用 `async with` 使用，退出时自动关闭连接：

        async with OpenAICompatProvider(base_url=..., api_key=..., model=...) as provider:
            response = await provider.complete(request)

    `async with` 是异步版的上下文管理器。Java 类比：try-with-resources，
    退出代码块时自动调用 __aexit__（相当于 close()），即使中途抛了异常也会调用。
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        stream_include_usage: bool = True,
    ) -> None:
        # 坑：用户填的 base_url 可能带末尾斜杠（"https://api.deepseek.com/v1/"），
        #     直接拼接会得到 "//chat/completions"，部分服务会因此返回 404。
        self._endpoint = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self.model = model
        self._stream_include_usage = stream_include_usage

        # 为什么：AsyncClient 内部维护连接池，应当复用，而不是每次请求都新建一个。
        #         外部传入 client（例如测试用的 MockTransport）时，由外部负责关闭；
        #         自己创建的才由自己关闭。和 asyncio task 一样：谁创建，谁负责收尾。
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)

    def __repr__(self) -> str:
        # 坑：如果把这个类写成 dataclass，自动生成的 repr 会包含 api_key，
        #     一旦对象被打印进日志或异常信息，密钥就泄露了。所以手写 repr，只展示安全的字段。
        return f"OpenAICompatProvider(endpoint={self._endpoint!r}, model={self.model!r})"

    async def complete(self, request: ModelRequest) -> ModelResponse:
        body = build_request_body(request, self.model)
        # 并发：await 期间当前协程挂起，等待网络响应；事件循环可以去运行其他协程。
        #       如果此时任务被取消，CancelledError（继承 BaseException）不会被下面的
        #       except httpx.* 捕获，直接向上传播。
        try:
            response = await self._client.post(
                self._endpoint,
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        except httpx.TimeoutException as error:
            raise ProviderTimeoutError(f"请求模型 API 超时：{error}") from error
        except (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError) as error:
            raise ProviderConnectionError(f"连接模型 API 失败：{error}") from error

        if response.is_error:
            raise classify_http_error(response.status_code, response.text, response.headers)

        try:
            data = response.json()
        except ValueError as error:
            # 坑：网关或代理出错时，可能返回 200 状态码加一个 HTML 页面。
            raise ProviderResponseError(f"响应不是合法 JSON：{response.text[:300]}") from error
        return parse_openai_response(data)

    async def stream(self, request: ModelRequest) -> AsyncGenerator[StreamEvent, None]:
        """流式请求：边收边产出增量事件，最后产出 StreamCompleted。

        这是一个异步生成器（async def + yield）。Java 类比：近似返回一个 Flux，
        调用方每取一个元素，这里才往下执行到下一个 yield。
        """
        body = build_request_body(
            request, self.model, stream=True, include_usage=self._stream_include_usage
        )
        # 为什么用 client.stream() 而不是 client.post()：post() 会等整个响应体下载完才返回，
        #         就不是"流式"了。stream() 拿到响应头就返回，响应体由我们一块一块读。
        # 并发：`async with` 保证无论正常结束、抛异常，还是生成器被调用方提前 aclose()，
        #       都会关闭这条 HTTP 连接。
        #       但前提是调用方真的调用了 aclose()（见 loop.py 的 aclosing）。
        # 坑（S05）：网络超时或连接重置既可能发生在建连阶段，也可能发生在读流中途，
        #           所以把整个 stream 生命周期包进 try，统一转成厂商/传输中立的 Provider 异常。
        try:
            async with self._client.stream(
                "POST",
                self._endpoint,
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
            ) as response:
                if response.is_error:
                    # 坑：流式响应 body 还没读，直接访问 response.text 会抛 ResponseNotRead，
                    #     必须先 aread() 把错误详情读出来。
                    await response.aread()
                    raise classify_http_error(response.status_code, response.text, response.headers)

                if response.headers.get("content-type", "").startswith("application/json"):
                    # 坑：部分厂商或代理忽略 stream=true，直接返回完整 JSON。
                    #     降级为按非流式解析，再拆成流式事件，调用方无感知。
                    await response.aread()
                    try:
                        data = response.json()
                    except ValueError as error:
                        raise ProviderResponseError(
                            f"响应不是合法 JSON：{response.text[:300]}"
                        ) from error
                    for event in events_from_response(parse_openai_response(data)):
                        yield event
                    return

                accumulator = ResponseAccumulator()
                parser = SSEParser()
                # 坑：中文字符在 UTF-8 里占 3 字节，网络块可能从中间切开，每块单独 decode 会报错。
                #     增量解码器会暂存不完整的尾巴等下一块再拼；SSE 规范固定 UTF-8，不看 charset。
                decoder = codecs.getincrementaldecoder("utf-8")()
                done = False

                async for raw in response.aiter_bytes():
                    for sse in parser.feed(decoder.decode(raw)):
                        if sse.data == "[DONE]":
                            done = True
                            break
                        for event in _apply_sse_event(accumulator, sse):
                            yield event
                    if done:
                        break

                if not done:
                    # 流结束了但没收到 [DONE]：处理缓冲区里剩下的数据。
                    for sse in parser.feed(decoder.decode(b"", final=True)) + parser.flush():
                        if sse.data == "[DONE]":
                            done = True
                            break
                        for event in _apply_sse_event(accumulator, sse):
                            yield event

                if not done and not accumulator.has_finish_reason:
                    # 坑：没有结束标记也没有结束原因，说明连接在中途断了。
                    #     已经收到的只是半截回复，绝不能当成完整响应交给上层。
                    raise ProviderStreamError(
                        "流式响应在中途断开：没有收到 [DONE]，也没有收到 finish_reason。"
                    )

                # 取舍：收到了 finish_reason 但没收到 [DONE]（例如连接在最后的 usage 块之前断开），
                #       回复内容已经完整，只是可能缺少 usage，按正常结束处理。
                yield StreamCompleted(response=accumulator.build())
        except httpx.TimeoutException as error:
            raise ProviderTimeoutError(f"流式请求超时：{error}") from error
        except (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError) as error:
            raise ProviderConnectionError(f"流式连接中断：{error}") from error

    async def aclose(self) -> None:
        """关闭底层 HTTP 客户端（只关闭自己创建的）。"""
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()
