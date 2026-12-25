"""
流式响应拼装器：把一个个增量碎片拼回一个完整的 ModelResponse（厂商中立）。

所属阶段：S04 流式输出
解决的坑：
  - 工具调用的参数是一段一段到达的半截 JSON，必须按 index 分组累加，流结束后才完整。
  - 多个工具调用的碎片可能交错到达（先来 0 号的一段，再来 1 号的一段，再来 0 号的一段）。
  - id 和 name 通常只在第一个碎片出现；也有实现在每个碎片里都重复一遍完整的 name，
    如果简单拼接，会得到 "addaddadd" 这样的错误名字。
  - 流结束时某个工具调用始终没有收到 id 或 name：说明数据残缺，必须报错，不能拼出一个坏的 ToolCall。
设计要点：
  - 只认识内部的增量概念（文字片段、工具调用碎片、结束原因、用量），不认识任何厂商的 JSON 格式。
    各厂商适配器负责把自家的流式格式翻译成对本类的调用。S10 的 Anthropic 适配器可以直接复用。
  - events_from_response() 反过来把一个完整响应"拆"成流式事件，
    用于厂商没有真正流式返回时的降级，以及测试替身。
业界参考：
  - OpenAI 官方 SDK 的流式累加逻辑：按 tool_calls[].index 合并碎片（只作对照阅读）。
  - Vercel AI SDK：把各厂商的流统一成内部的增量事件，再在上层组装。
"""

from dataclasses import dataclass, field

from harness.messages import (
    AssistantMessage,
    FinishReason,
    ModelResponse,
    StreamCompleted,
    StreamEvent,
    StreamTextDelta,
    StreamToolCallDelta,
    ToolCall,
    Usage,
)
from harness.providers.base import ProviderResponseError


@dataclass
class _PartialToolCall:
    """正在拼装中的工具调用（可变，只在拼装器内部使用）。"""

    id: str | None = None
    name: str | None = None
    argument_parts: list[str] = field(default_factory=list)


class ResponseAccumulator:
    """把流式碎片累加成完整响应。每次流式请求新建一个，用完即弃。"""

    def __init__(self) -> None:
        self._text_parts: list[str] = []
        self._saw_text_field = False
        # 为什么用 dict 按 index 存：碎片可能交错到达，靠 index 才能找到它属于哪个工具调用。
        self._tool_calls: dict[int, _PartialToolCall] = {}
        self._last_tool_index: int | None = None
        self._finish_reason: FinishReason | None = None
        self._raw_finish_reason: str | None = None
        self._usage: Usage | None = None
        self._model: str | None = None

    @property
    def has_finish_reason(self) -> bool:
        """是否已经收到结束原因。用来判断流是正常结束还是中途断开。"""
        return self._finish_reason is not None

    def add_text(self, text: str) -> StreamTextDelta | None:
        """累加一段文字；空字符串只记录"出现过文字字段"，不产生增量事件。"""
        self._saw_text_field = True
        if not text:
            return None
        self._text_parts.append(text)
        return StreamTextDelta(text=text)

    def resolve_index(self, index: int | None, call_id: str | None) -> int:
        """为缺少 index 的碎片推断它属于哪个工具调用。

        防御性处理【个别兼容实现的行为待核实】：协议规定每个碎片都带 index。
        万一缺失：带着一个没见过的 id 就当作新的工具调用，否则归到上一个工具调用。
        """
        if index is not None:
            return index
        if call_id is not None:
            for existing_index, partial in self._tool_calls.items():
                if partial.id == call_id:
                    return existing_index
            return max(self._tool_calls, default=-1) + 1
        if self._last_tool_index is not None:
            return self._last_tool_index
        return 0

    def add_tool_call_fragment(
        self,
        index: int,
        *,
        call_id: str | None,
        name: str | None,
        arguments: str,
    ) -> StreamToolCallDelta:
        """累加一个工具调用碎片。"""
        partial = self._tool_calls.setdefault(index, _PartialToolCall())
        # 坑：id 和 name 只在第一次出现时记录，不做拼接。
        #     有的实现会在每个碎片里重复完整的 name，拼接会得到 "addadd"。
        if call_id and partial.id is None:
            partial.id = call_id
        if name and partial.name is None:
            partial.name = name
        if arguments:
            partial.argument_parts.append(arguments)
        self._last_tool_index = index
        return StreamToolCallDelta(index=index, id=call_id, name=name, arguments=arguments)

    def set_finish_reason(self, finish_reason: FinishReason, raw: str | None) -> None:
        self._finish_reason = finish_reason
        self._raw_finish_reason = raw

    def set_usage(self, usage: Usage) -> None:
        # 取舍：有的实现在每个块里都带一份累计用量，以最后收到的为准。
        self._usage = usage

    def set_model(self, model: str) -> None:
        self._model = model

    def build(self) -> ModelResponse:
        """流结束后调用，拼出完整响应。数据残缺时抛 ProviderResponseError。"""
        tool_calls: list[ToolCall] = []
        for index in sorted(self._tool_calls):
            partial = self._tool_calls[index]
            if not partial.id or not partial.name:
                raise ProviderResponseError(
                    f"流式响应结束时，第 {index} 个工具调用缺少 id 或 name，数据不完整。"
                )
            arguments = "".join(partial.argument_parts)
            tool_calls.append(ToolCall(id=partial.id, name=partial.name, arguments=arguments))

        # 为什么区分"没收到文字字段"和"收到了空字符串"：和非流式保持一致，
        # 只调用工具时 OpenAI 是 null（None），DeepSeek 是 ""（S01 发现的差异）。
        content = "".join(self._text_parts) if self._saw_text_field else None
        return ModelResponse(
            message=AssistantMessage(content=content, tool_calls=tuple(tool_calls)),
            finish_reason=self._finish_reason or FinishReason.UNKNOWN,
            raw_finish_reason=self._raw_finish_reason,
            usage=self._usage,
            model=self._model,
        )


def events_from_response(response: ModelResponse) -> list[StreamEvent]:
    """把一个完整响应拆成流式事件：一段文字、每个工具调用一个碎片，最后是 StreamCompleted。

    用途：厂商忽略了 stream=true、直接返回完整 JSON 时的降级；以及测试替身生成流式事件。
    """
    events: list[StreamEvent] = []
    if response.message.content:
        events.append(StreamTextDelta(text=response.message.content))
    for index, call in enumerate(response.message.tool_calls):
        events.append(
            StreamToolCallDelta(index=index, id=call.id, name=call.name, arguments=call.arguments)
        )
    events.append(StreamCompleted(response=response))
    return events
