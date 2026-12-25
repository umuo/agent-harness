"""
Agent Loop 的事件类型与停止原因（数据层）。

所属阶段：S02 最小 Agent Loop（S04 增加流式增量事件，S05 增加 ERROR 停止原因与重试事件）
解决的坑：
  - 只返回最后一段文字，调用方分不清 Agent 是"正常做完了"还是"轮数用完被迫停下"、
    "回答被截断"或"返回了空内容"。
  - UI、日志、持久化、子 Agent 进度上报各自侵入 Loop 代码：统一成事件流后，
    大家订阅同一份事件（见 ARCHITECTURE 第 6 节、DECISIONS D009）。
设计要点：
  - 属于数据层，只依赖 messages.py，绝不依赖 loop.py 或具体 Provider（守住分层规则）。
  - 所有事件都是不可变 dataclass（frozen=True），防止一个消费者改了事件影响其他消费者。
  - StopReason 枚举随阶段逐步扩充，不提前定义用不到的值。
业界参考：
  - OpenAI Agents SDK：Runner.run_streamed() 产出事件流（RunItemStreamEvent 等），
    Runner.run() 只取最终结果。
  - Codex CLI：核心引擎通过事件流向前端推送状态变化。
"""

from dataclasses import dataclass
from enum import StrEnum

from harness.messages import AssistantMessage, ModelResponse, ToolCall, ToolResult, Usage


class StopReason(StrEnum):
    """一次运行为什么停下。

    为什么必须显式返回：在多 Agent 场景（R06）里，如果子 Agent 因为轮数用完停下，
    只返回最后一句文字会让主 Agent 误以为任务已经完成。
    """

    COMPLETED = "completed"
    """模型返回了有效回复，且不再调用工具，自然结束。"""
    MAX_TURNS = "max_turns"
    """达到本次运行的最大轮数上限，被强制截停。"""
    TRUNCATED = "truncated"
    """模型回复因达到输出长度上限被截断（finish_reason=length），且没有发起工具调用。"""
    EMPTY_RESPONSE = "empty_response"
    """模型既没有返回有效文字，也没有发起工具调用。"""
    ERROR = "error"
    """遇到无法恢复的 Provider 错误（如鉴权失败、参数非法、上下文超长或重试耗尽）。"""
    # TODO(S07)：新增 CANCELLED（被用户或父任务中断）
    # TODO(S08)：新增 LOOP_DETECTED（死循环检测）和 BUDGET_EXCEEDED（超出预算）


@dataclass(frozen=True)
class ModelRetrying:
    """（S05）模型调用遇到可重试错误，即将退避重试。

    当 reset_partial=True 时，说明上一次流式调用已经向外发过增量文字或工具碎片；
    UI 应清空或另起一段，避免与接下来的重试输出拼成重复内容。
    """

    turn: int
    attempt: int
    max_retries: int
    delay_seconds: float
    reason: str
    error_category: str
    reset_partial: bool = False


@dataclass(frozen=True)
class TextDelta:
    """（S04）模型流式输出的一小段文字，终端可以边收边打印。

    注意：增量事件只用于展示。这一轮的完整回复以随后的 AssistantReplied 为准；
    如果流在中途断开，已经发出去的增量不会进入消息历史。
    """

    turn: int
    text: str


@dataclass(frozen=True)
class ToolCallDelta:
    """（S04）模型流式输出的一个工具调用碎片。

    call_id 和 name 通常只在同一个 index 的第一个碎片里出现；
    arguments_delta 是半截 JSON，只适合展示"正在生成参数"，不要尝试解析。
    """

    turn: int
    index: int
    call_id: str | None
    name: str | None
    arguments_delta: str


@dataclass(frozen=True)
class AssistantReplied:
    """模型完成了一轮回复。"""

    turn: int
    """这是本次运行的第几轮（从 1 开始）。"""
    response: ModelResponse
    # TODO(S24)：为所有事件补充 agent_id 字段，用于多 Agent 进度上报（🔗 R05）。


@dataclass(frozen=True)
class ToolCallStarted:
    """即将执行一个工具调用。"""

    turn: int
    call: ToolCall


@dataclass(frozen=True)
class ToolCallFinished:
    """一个工具调用执行完成。"""

    turn: int
    call: ToolCall
    result: ToolResult


@dataclass(frozen=True)
class RunFinished:
    """一次运行结束，永远是事件流的最后一个事件。"""

    stop_reason: StopReason
    turns: int
    """本次运行实际调用模型的次数。"""
    final_message: AssistantMessage | None
    """最终呈现给调用方的助手消息；轮数用完或空回复时为 None。"""
    usage: Usage
    """本次运行结束时 RunState 上的累计 token 用量。"""
    error: str | None = None
    """停止原因为 ERROR 时的错误说明。"""
    error_category: str | None = None
    """停止原因为 ERROR 时的错误分类（如 auth / rate_limit / context_length）。"""


# 所有事件组成的联合类型，方便消费者用 match 语句做穷尽匹配。
type Event = (
    ModelRetrying
    | TextDelta
    | ToolCallDelta
    | AssistantReplied
    | ToolCallStarted
    | ToolCallFinished
    | RunFinished
)
