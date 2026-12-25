"""
内部统一消息模型：Harness 内部只认这一套数据结构，不认任何厂商的 API 格式。

所属阶段：S01 统一消息模型 + 第一个 Provider
解决的坑：
  - 内部格式和厂商格式混用：接入第二家 Provider（S10）时到处都要改（不变量 I4）。
  - 反序列化时分不清是哪种消息：用 role 字段做"鉴别器"，持久化（S22）时能正确还原类型。
  - 消息被事后修改，历史不再可信：所有消息都是不可变对象（不变量 I3）。
设计要点：
  - 每种角色一个类，再组合成联合类型 Message。Java 类比：sealed interface + 若干 record。
  - ToolCall.arguments 原样保存模型给出的 JSON 字符串，不在这里解析。
    解析失败要作为错误回传给模型（S03），所以这里不能因为 JSON 不合法就报错。
  - 字段名用厂商中立的名字（如 input_tokens），厂商字段名的翻译只在 Provider 适配层做。
业界参考：
  - Vercel AI SDK：ModelMessage 是 system / user / assistant / tool 四种消息的联合类型，
    与各家 API 格式分离，由各 Provider 包负责转换。
  - LiteLLM：反例，直接以 OpenAI 的格式作为内部格式，再翻译成其他厂商的格式。
"""

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    """所有消息相关类型的公共基类：创建后不可修改。

    frozen=True 之后，给字段赋值会直接报错，效果近似 Java 的 record。
    坑：frozen 只是"浅不可变"。如果字段是 list，list 里面的元素照样能被 append，
        所以本模块里的集合字段一律用 tuple。
    """

    model_config = ConfigDict(frozen=True)


class ToolCall(_Frozen):
    """模型请求调用一个工具。"""

    id: str
    """工具调用的唯一 ID，对应的 ToolResult 必须带上同一个 ID（不变量 I2）。"""
    name: str
    arguments: str
    """模型给出的参数，原样保存的 JSON 字符串，可能不是合法 JSON。解析和校验在 S03 做。"""


class SystemMessage(_Frozen):
    role: Literal["system"] = "system"
    content: str


class UserMessage(_Frozen):
    role: Literal["user"] = "user"
    content: str


class AssistantMessage(_Frozen):
    role: Literal["assistant"] = "assistant"
    content: str | None = None
    """模型的文字回复。
    坑：只调用工具、不说话时，OpenAI 返回 null（这里是 None），而 DeepSeek 实测返回空字符串 ""。
        这里原样保留，以便回传时和厂商当初返回的一致。
        下游判断"有没有文字"时要用真假值（`if message.content:`），不要用 `is not None`。"""
    tool_calls: tuple[ToolCall, ...] = ()


class ToolResult(_Frozen):
    """工具执行结果，作为一条消息放回对话历史。"""

    role: Literal["tool"] = "tool"
    tool_call_id: str
    content: str
    is_error: bool = False
    """是否是错误结果。S03 起使用。
    取舍：OpenAI 协议没有这个字段（转换时丢弃），Anthropic 协议有。
         内部模型取两家的并集，现在就定好，避免 S10 时再改数据模型。"""


# 联合类型 + 鉴别器：pydantic 根据 role 字段的值决定反序列化成哪个类。
# Java 类比：Jackson 的 @JsonTypeInfo + @JsonSubTypes。
Message = Annotated[
    SystemMessage | UserMessage | AssistantMessage | ToolResult,
    Field(discriminator="role"),
]


class ToolSpec(_Frozen):
    """发给模型的工具说明：名字、用途、参数的 JSON Schema。

    S01 只定义数据结构，由调用方手写 parameters。
    TODO(S03)：工具系统会从 Python 类型注解自动生成 ToolSpec。
    """

    name: str
    description: str
    parameters: dict[str, Any]


class Usage(_Frozen):
    """一次模型调用的 token 用量。"""

    input_tokens: int
    output_tokens: int
    # TODO(S09)：加入缓存命中的 token 数，它和普通输入 token 价格不同。


class FinishReason(StrEnum):
    """模型停止生成的原因（内部统一取值）。

    StrEnum 是 Python 3.11 引入的字符串枚举，成员本身就是 str，序列化时直接得到字符串值。
    """

    STOP = "stop"
    """正常说完了。"""
    TOOL_CALLS = "tool_calls"
    """要调用工具。"""
    LENGTH = "length"
    """达到输出长度上限，回复被截断了。"""
    CONTENT_FILTER = "content_filter"
    """被内容安全策略拦截。"""
    UNKNOWN = "unknown"
    """厂商返回了约定之外的值，或者没有返回。原始值保存在 ModelResponse.raw_finish_reason。"""


class ModelRequest(_Frozen):
    """发给 Provider 的一次请求（厂商中立）。"""

    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()


class ModelResponse(_Frozen):
    """Provider 返回的一次响应（厂商中立）。"""

    message: AssistantMessage
    finish_reason: FinishReason
    raw_finish_reason: str | None = None
    """厂商返回的原始 finish_reason，方便排查兼容性问题。"""
    usage: Usage | None = None
    """坑：部分 OpenAI 兼容厂商不返回 usage，所以允许为 None。"""
    model: str | None = None
    """实际响应的模型名，可能和请求时指定的不完全一样（例如带上了版本后缀）。"""


# ---------------------------------------------------------------- 流式增量（S04）


class StreamTextDelta(_Frozen):
    """流式输出中新到达的一小段文字（厂商中立）。"""

    text: str


class StreamToolCallDelta(_Frozen):
    """流式输出中某个工具调用新到达的一个碎片（厂商中立）。

    坑：id 和 name 通常只在该工具调用的第一个碎片里出现，后续碎片只带 arguments 片段；
        arguments 是"半截 JSON"，必须等流结束、全部拼起来之后才能解析。
    """

    index: int
    """工具调用在本次回复中的序号，同一个工具调用的所有碎片 index 相同。"""
    id: str | None = None
    name: str | None = None
    arguments: str = ""
    """本次新到达的参数片段（不是累计值）。"""


class StreamCompleted(_Frozen):
    """流式输出正常结束，携带拼装完成的完整响应。永远是一次流的最后一个事件。"""

    response: ModelResponse


# Provider.stream() 产出的事件联合类型。
type StreamEvent = StreamTextDelta | StreamToolCallDelta | StreamCompleted
