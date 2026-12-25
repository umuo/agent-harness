"""
最小 Agent Loop：请求模型 → 有工具调用就执行 → 追加结果 → 再请求 → 直到停止。

所属阶段：S02 最小 Agent Loop（S04 接入流式增量事件，S05 接入 API 错误分类与重试）
解决的坑：
  - 死循环没有兜底：必须有 max_turns 上限；并且在达到上限前把最后一轮的工具调用执行完，
    守住不变量 I2（每个 ToolCall 必须有对应的 ToolResult），否则下次续聊会被 API 拒收（400）。
  - 只看 finish_reason 判断是否调用工具：部分兼容厂商有工具调用时也返回 "stop"（S01 发现的坑），
    必须以 tool_calls 是否为空为准。
  - finish_reason=length（回复被截断）：没有工具调用时不能假装 COMPLETED，也不能悄悄伪造
    用户消息自动续写；应明确返回 StopReason.TRUNCATED 交由上层决定。
  - 模型返回空内容（content 为 None / 空串 / 纯空白且无工具调用）：不能崩溃，也不能把空的
    assistant 消息塞进历史（OpenAI / Anthropic 下轮请求可能因此报 400）。
  - 状态放在全局变量里：多个 Agent 同时运行时历史会串台（🔗 为多 Agent 预留 R03、不变量 I6）。
  - （S04）流在中途断开：已经发给界面的增量文字不能写进消息历史，只有完整响应才进历史。
  - （S04）调用方提前停止消费事件流（break）：嵌套的异步生成器不会自动关闭，
    底层 HTTP 连接会一直挂着。每一层都要用 contextlib.aclosing() 保证逐层关闭。
  - （S05）可重试的临时故障（429/5xx/超时）直接让整轮失败；不可重试错误（401/400/上下文超长）
    盲目重试浪费时间；流中途断开静默重试导致用户看到重复输出。
设计要点：
  - 按 DECISIONS D009 实现四条设计：配置（Agent）与状态（RunState）分离、返回明确停止原因、
    核心 run_stream() 产出事件流 + 便捷函数 run() 只取结果、call_model / execute_tool 拆为独立关口。
  - 严格遵守依赖方向：只依赖 Provider 接口，不认识 OpenAICompatProvider。
业界参考：
  - mini-swe-agent：src/minisweagent/agents/default.py 中的 DefaultAgent，循环调用 step()，
    并在超出 step_limit / cost_limit 时以 LimitsExceeded 截停。
  - OpenAI Agents SDK：src/agents/run.py 中的 Runner，把不可变的 Agent 配置与运行期分离，
    提供 run() 与 run_streamed() 两种入口，并用 max_turns 控制最大模型调用次数。
"""

from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field

from harness.events import (
    AssistantReplied,
    Event,
    ModelRetrying,
    RunFinished,
    StopReason,
    TextDelta,
    ToolCallDelta,
    ToolCallFinished,
    ToolCallStarted,
)
from harness.messages import (
    AssistantMessage,
    FinishReason,
    Message,
    ModelRequest,
    ModelResponse,
    StreamCompleted,
    StreamEvent,
    StreamTextDelta,
    StreamToolCallDelta,
    SystemMessage,
    ToolCall,
    ToolResult,
    Usage,
    UserMessage,
)
from harness.providers.base import Provider, ProviderError, ProviderStreamError
from harness.retry import Retryer, RetryNotice
from harness.tools import ToolRegistry


@dataclass(frozen=True)
class Agent:
    """Agent 配置：不可变，可安全复用于多个并发运行（🔗 R03、不变量 I6）。

    Java 类比：近似 Spring 里不可变的单例配置对象，或 Java record。
    """

    name: str
    provider: Provider
    system_prompt: str = ""
    tools: ToolRegistry = field(default_factory=ToolRegistry)
    max_turns: int = 20
    """单次 run 允许调用模型的最大次数。"""
    stream: bool = True
    """是否使用流式请求。开启时事件流里会多出 TextDelta / ToolCallDelta 增量事件；
    关闭时走 provider.complete()，适合调试或不支持流式的服务。"""
    retryer: Retryer = field(default_factory=Retryer)
    """（S05）模型调用重试器，封装退避策略与可共享的限流冷静期。
    多个并发 Agent 传入同一个 Retryer 实例即可共享 429 冷静期与并发上限（🔗 R02）。"""

    def __post_init__(self) -> None:
        if self.max_turns < 1:
            raise ValueError(f"max_turns 必须 >= 1，当前为 {self.max_turns}")
        # 坑：ToolRegistry 本身支持 register()，是可变的。如果直接保存外部传进来的引用，
        #     外部事后注册新工具会悄悄改掉已经创建好的 Agent。
        #     这里拷贝一份快照，保证 Agent 不可变，守住不变量 I6。
        object.__setattr__(self, "tools", self.tools.copy())


@dataclass
class RunState:
    """一次运行的可变状态：每次运行独立一份，不存全局变量（🔗 R03、不变量 I6）。

    Java 类比：近似请求作用域（request scope）里的状态对象。
    """

    messages: list[Message] = field(default_factory=list)
    turn: int = 0
    """该会话累计完成的模型调用次数（跨多次 run 累加）。"""
    usage: Usage = field(default_factory=lambda: Usage(input_tokens=0, output_tokens=0))
    # TODO(S09)：接入 Token 计量与成本账本，支持按 Agent 统计并汇总到父 Agent（🔗 R08）。
    # TODO(S22)：接入会话持久化，补充 agent_id / parent_agent_id（🔗 R07）。


@dataclass(frozen=True)
class RunResult:
    """便捷函数 run() 的返回值。"""

    stop_reason: StopReason
    state: RunState
    final_message: AssistantMessage | None
    turns: int
    """本次 run 实际调用模型的次数。"""
    error: str | None = None
    """停止原因为 ERROR 时的错误说明。"""
    error_category: str | None = None
    """停止原因为 ERROR 时的错误分类（如 auth / rate_limit / context_length）。"""

    @property
    def output_text(self) -> str | None:
        """最终回复的文字；没有最终回复或没有文字时返回 None。"""
        return self.final_message.content if self.final_message is not None else None


# ---------------------------------------------------------------- 两个独立关口（D009）


async def call_model(
    agent: Agent, messages: Sequence[Message]
) -> AsyncGenerator[StreamEvent | RetryNotice, None]:
    """调用一次模型（含重试与共享限流），产出增量或重试通知，最后产出 StreamCompleted。

    为什么单独拆成函数（D009）：把"发请求给模型"集中在一个关口，
    S05 重试、S11 上下文裁剪、S12 自动压缩以及将来可能的中间件（D008）都在这里接入。

    S04 起它是一个异步生成器；S05 起把流式和非流式都包进同一条 retryer.run_stream() 路径，
    这样两种模式共享同一套错误分类、指数退避、Retry-After 和多 Agent 共享限流逻辑。
    """
    # TODO(S11)：上下文窗口管理将在这里基于完整历史生成"发给模型的裁剪视图"，不修改原历史（I3），
    #           并在捕获 ContextLengthError 时兜底触发裁剪后重试。
    request = ModelRequest(messages=tuple(messages), tools=agent.tools.specs)

    def _open_stream() -> AsyncGenerator[StreamEvent, None]:
        if agent.stream:
            return agent.provider.stream(request)

        async def _complete_once() -> AsyncGenerator[StreamEvent, None]:
            # 并发：await 期间挂起等待模型返回，事件循环可调度其他协程。
            #       如果外部取消了任务，CancelledError 会从这里向上传播（S07 处理中断收尾）。
            yield StreamCompleted(response=await agent.provider.complete(request))

        return _complete_once()

    # 坑：异步生成器不支持 `yield from`，只能写 async for 逐个转发。
    #     更关键的是：如果本生成器被上层提前关闭，内层的生成器**不会**自动跟着关闭，
    #     它持有的 HTTP 连接要等垃圾回收才释放。aclosing() 保证退出代码块时一定调用 aclose()。
    #     Java 类比：try-with-resources，只不过资源是一个正在进行的数据流。
    async with aclosing(agent.retryer.run_stream(_open_stream)) as events:
        async for event in events:
            yield event


async def execute_tool(agent: Agent, call: ToolCall) -> ToolResult:
    """执行一次工具调用。

    为什么单独拆成函数（D009）：把"执行工具"集中在一个关口，
    后续 S06 输出截断与超时、S19 权限审批、S24 Hooks 都在这里接入。
    """
    # TODO(S06)：加入工具超时与大输出截断。
    # TODO(S19)：根据 tool.read_only 和权限规则决定 allow / ask / deny。
    # TODO(S24)：触发 PreToolUse / PostToolUse Hooks。
    # 并发：await 期间挂起等待工具完成；S07 会在这里处理取消与悬空 tool_call 修补。
    return await agent.tools.execute(call)


# ---------------------------------------------------------------- 主循环与便捷入口


def _has_visible_text(message: AssistantMessage) -> bool:
    """判断助手消息是否包含非空白文字。

    坑：OpenAI 在无文字时返回 None，DeepSeek 实测返回 ""（S01 发现），
        有的模型还会只返回空格或换行。不能只写 `message.content is not None`。
    """
    return bool(message.content and message.content.strip())


def _accumulate_usage(current: Usage, delta: Usage | None) -> Usage:
    """累加 token 用量；部分兼容厂商不返回 usage（为 None），此时原样保留。"""
    if delta is None:
        return current
    return Usage(
        input_tokens=current.input_tokens + delta.input_tokens,
        output_tokens=current.output_tokens + delta.output_tokens,
    )


async def run_stream(
    agent: Agent,
    user_input: str | None = None,
    *,
    state: RunState | None = None,
) -> AsyncGenerator[Event, None]:
    """核心 Agent Loop：边执行边通过异步生成器向外产出事件流。

    异步生成器（`async def` 里写 `yield`）：每次 `yield` 交出一个事件并暂停，
    等调用方用 `async for` 取下一个事件时再继续往下跑。
    Java 类比：近似 Reactor 的 Flux，或一个"每次 next() 都可以非阻塞 await"的 Iterator。

    参数说明：
      - 首次对话：传 `user_input="你好"`，不传 `state`，内部自动新建一份 RunState。
      - 多轮续聊：把上一轮的 `state` 传进来，并传新的 `user_input`，不会重复插入 system_prompt。
      - 从已有历史直接续跑（如 S22 恢复会话）：只传 `state`，`user_input` 留 None。

    坑（S04）：如果调用方只想看前几个事件就 break，请用
        `async with contextlib.aclosing(run_stream(...)) as events:` 包住再遍历，
        否则正在进行的流式请求要等垃圾回收时才会被关闭。
    """
    run_state = state if state is not None else RunState()

    if not run_state.messages and agent.system_prompt:
        run_state.messages.append(SystemMessage(content=agent.system_prompt))
    if user_input is not None:
        run_state.messages.append(UserMessage(content=user_input))

    if not run_state.messages:
        # 坑：如果既没给 user_input，state.messages 又是空的，发给模型 API 只会换来一个 400。
        #     在入口处立刻报错，比发完请求再排查省事得多。
        raise ValueError("至少需要提供 user_input 或非空的 state.messages")

    steps_in_run = 0

    while True:
        # 坑：在"下一轮调用模型之前"检查 max_turns，而不是在上一轮拿到 tool_calls 后立刻截停。
        #     这样上一轮模型发出的所有 tool_calls 已经执行完毕并写入了 ToolResult，
        #     守住不变量 I2（消息历史里没有悬空的 tool_call），以后续聊或恢复不会触发 400。
        if steps_in_run >= agent.max_turns:
            yield RunFinished(
                stop_reason=StopReason.MAX_TURNS,
                turns=steps_in_run,
                final_message=None,
                usage=run_state.usage,
            )
            return

        # TODO(S08)：在这里检查死循环检测与 token/费用预算上限。
        turn = steps_in_run + 1
        response: ModelResponse | None = None
        try:
            async with aclosing(call_model(agent, run_state.messages)) as model_events:
                async for item in model_events:
                    match item:
                        case RetryNotice():
                            yield ModelRetrying(
                                turn=turn,
                                attempt=item.attempt,
                                max_retries=item.max_retries,
                                delay_seconds=item.delay_seconds,
                                reason=str(item.error),
                                error_category=item.error.category.value,
                                reset_partial=item.reset_partial,
                            )
                        case StreamTextDelta(text=text):
                            yield TextDelta(turn=turn, text=text)
                        case StreamToolCallDelta():
                            yield ToolCallDelta(
                                turn=turn,
                                index=item.index,
                                call_id=item.id,
                                name=item.name,
                                arguments_delta=item.arguments,
                            )
                        case StreamCompleted(response=completed):
                            response = completed
        except ProviderError as error:
            # 为什么只捕获 ProviderError 而不捕获 Exception：
            #   - 已知的 Provider 致命错误（401、400、上下文超长、重试耗尽的 429/5xx/断流）
            #     应优雅停止并返回 StopReason.ERROR，同时守住 I2/I3（历史、轮数、用量保持原样）。
            #   - 程序自身 bug（TypeError 等）和取消信号（CancelledError）继续向上抛出，绝不掩盖。
            yield RunFinished(
                stop_reason=StopReason.ERROR,
                turns=steps_in_run,
                final_message=None,
                usage=run_state.usage,
                error=str(error),
                error_category=error.category.value,
            )
            return

        if response is None:
            # 坑：Provider 的流正常结束了却没有产出 StreamCompleted，说明实现有 bug。
            #     这时没有完整回复，绝不能拿增量片段拼一个凑合着用。
            raise ProviderStreamError("模型流式响应结束，但没有产出 StreamCompleted。")

        # 为什么到这里才更新状态：只有拿到完整响应才算"完成了一轮"。
        #         流在中途断开时异常会在上面抛出，消息历史和计数都保持原样（I2、I3）。
        steps_in_run = turn
        run_state.turn += 1
        run_state.usage = _accumulate_usage(run_state.usage, response.usage)

        reply = response.message
        yield AssistantReplied(turn=steps_in_run, response=response)

        # 坑：判断要不要执行工具，必须以 tool_calls 是否为空为准，绝不能只看 finish_reason。
        #     S01 发现部分兼容厂商明明发起了工具调用，finish_reason 却仍返回 "stop"；
        #     反过来也可能有实现返回 finish_reason="tool_calls" 但 tool_calls 为空。
        if reply.tool_calls:
            run_state.messages.append(reply)
            # 取舍：S02 按顺序依次执行多个工具调用；并发执行只读工具留到 S18。
            # TODO(S18)：支持只读工具并发执行，同时保持结果按 tool_call_id 顺序对应。
            for call in reply.tool_calls:
                yield ToolCallStarted(turn=steps_in_run, call=call)
                result = await execute_tool(agent, call)
                run_state.messages.append(result)
                yield ToolCallFinished(turn=steps_in_run, call=call, result=result)
            continue

        # 走到这里说明模型没有发起工具调用，本轮决定停止原因并结束。
        has_text = _has_visible_text(reply)
        if has_text:
            run_state.messages.append(reply)
        # 坑：如果没有可见文字（None / "" / 纯空白）且没有工具调用，不要把这条空消息追加进历史。
        #     OpenAI / Anthropic 在后续请求里看到既无内容又无 tool_calls 的 assistant 消息会报 400。

        # 坑：先检查 TRUNCATED（finish_reason=length），再检查 EMPTY_RESPONSE。
        #     推理模型有时会把输出额度全部花在内部思考上，可见内容为空且 finish_reason="length"，
        #     真正的根因是输出被截断，而不是模型主动返回空内容。
        # 取舍：被截断时不自动伪造一条 UserMessage("请继续") 去续写，避免污染历史或悄悄多花钱，
        #       把判断权交给上层调用方。
        if response.finish_reason is FinishReason.LENGTH:
            stop_reason = StopReason.TRUNCATED
        elif not has_text:
            stop_reason = StopReason.EMPTY_RESPONSE
        else:
            stop_reason = StopReason.COMPLETED

        yield RunFinished(
            stop_reason=stop_reason,
            turns=steps_in_run,
            final_message=reply if has_text else None,
            usage=run_state.usage,
        )
        return


async def run(
    agent: Agent,
    user_input: str | None = None,
    *,
    state: RunState | None = None,
) -> RunResult:
    """运行 Agent 直到停止，只返回最终结果（run_stream 的便捷包装）。"""
    run_state = state if state is not None else RunState()
    finished: RunFinished | None = None

    # `async for`：异步循环，每轮向异步生成器取下一个事件并挂起等待。
    # Java 类比：近似消费一个异步流（如 Reactor Flux）的每个元素。
    async with aclosing(run_stream(agent, user_input, state=run_state)) as events:
        async for event in events:
            if isinstance(event, RunFinished):
                finished = event

    if finished is None:  # pragma: no cover - 正常路径 run_stream 必然产出 RunFinished
        raise RuntimeError("run_stream 未产出 RunFinished 事件")

    return RunResult(
        stop_reason=finished.stop_reason,
        state=run_state,
        final_message=finished.final_message,
        turns=finished.turns,
        error=finished.error,
        error_category=finished.error_category,
    )
