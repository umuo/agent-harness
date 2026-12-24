"""
最小 Agent Loop 的测试。

所属阶段：S02 最小 Agent Loop（S03 起接入 ToolRegistry）
说明：
  - 全部使用 S00 的 ScriptedProvider 离线运行，不访问真实网络。
  - 每个"坑"至少对应一个 test_pitfall_* 测试。
"""

import asyncio

import pytest

from harness.events import (
    AssistantReplied,
    Event,
    RunFinished,
    StopReason,
    ToolCallFinished,
    ToolCallStarted,
)
from harness.loop import Agent, RunState, run, run_stream
from harness.messages import (
    AssistantMessage,
    FinishReason,
    ModelRequest,
    ModelResponse,
    SystemMessage,
    ToolCall,
    ToolResult,
    Usage,
    UserMessage,
)
from harness.testing import ScriptedProvider
from harness.tools import ToolRegistry, function_tool

_DEFAULT_USAGE = Usage(input_tokens=10, output_tokens=5)


def _reply(
    content: str | None = None,
    *,
    tool_calls: tuple[ToolCall, ...] = (),
    finish_reason: FinishReason | None = None,
    usage: Usage | None = _DEFAULT_USAGE,
) -> ModelResponse:
    """测试辅助函数：构造一个 ModelResponse。"""
    resolved_reason = (
        finish_reason
        if finish_reason is not None
        else (FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP)
    )
    return ModelResponse(
        message=AssistantMessage(content=content, tool_calls=tool_calls),
        finish_reason=resolved_reason,
        usage=usage,
    )


@function_tool(read_only=True)
def _add(a: int, b: int) -> int:
    """计算两个整数的和。"""
    return a + b


@function_tool(read_only=True)
def _ping() -> str:
    """测试连通性。"""
    return "pong"


@function_tool
def _step() -> str:
    """前进一步。"""
    return "ok"


@function_tool(read_only=True)
def _lookup(k: str) -> str:
    """按键查询值。"""
    return f"value({k})"


# ---------------------------------------------------------------- 正常流程


@pytest.mark.asyncio
async def test_single_turn_plain_text_completion() -> None:
    """最简单路径：一轮对话直接得到文字回答，事件顺序、历史、用量都正确。"""
    provider = ScriptedProvider[ModelRequest, ModelResponse]([_reply("你好！")])
    agent = Agent(name="assistant", provider=provider, system_prompt="你是助手")

    state = RunState()
    events: list[Event] = [e async for e in run_stream(agent, "打个招呼", state=state)]

    assert [type(e) for e in events] == [AssistantReplied, RunFinished]
    finished = events[-1]
    assert isinstance(finished, RunFinished)
    assert finished.stop_reason is StopReason.COMPLETED
    assert finished.turns == 1
    assert finished.final_message == AssistantMessage(content="你好！")
    assert state.messages == [
        SystemMessage(content="你是助手"),
        UserMessage(content="打个招呼"),
        AssistantMessage(content="你好！"),
    ]
    assert state.turn == 1
    assert state.usage == Usage(input_tokens=10, output_tokens=5)
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_multi_turn_tool_calls_then_complete() -> None:
    """多轮工具调用（包含一轮内多个工具）后正常结束。"""
    registry = ToolRegistry([_add])
    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [
            # 第 1 轮：调用 1 个工具
            _reply(
                tool_calls=(ToolCall(id="c1", name="_add", arguments='{"a":1,"b":2}'),),
                usage=Usage(input_tokens=20, output_tokens=10),
            ),
            # 第 2 轮：一次调用 2 个工具，验证按顺序执行并全部回传
            _reply(
                content="我再算两步",
                tool_calls=(
                    ToolCall(id="c2", name="_add", arguments='{"a":3,"b":4}'),
                    ToolCall(id="c3", name="_add", arguments='{"a":5,"b":6}'),
                ),
                usage=Usage(input_tokens=30, output_tokens=15),
            ),
            # 第 3 轮：给出最终答案
            _reply("全部算完了", usage=Usage(input_tokens=40, output_tokens=8)),
        ]
    )

    agent = Agent(name="calc", provider=provider, tools=registry)

    events: list[Event] = []
    state = RunState()
    async for event in run_stream(agent, "帮我算三道题", state=state):
        events.append(event)

    assert [type(e) for e in events] == [
        AssistantReplied,
        ToolCallStarted,
        ToolCallFinished,
        AssistantReplied,
        ToolCallStarted,
        ToolCallFinished,
        ToolCallStarted,
        ToolCallFinished,
        AssistantReplied,
        RunFinished,
    ]
    finished = events[-1]
    assert isinstance(finished, RunFinished)
    assert finished.stop_reason is StopReason.COMPLETED
    assert finished.turns == 3
    assert finished.final_message == AssistantMessage(content="全部算完了")
    assert state.usage == Usage(input_tokens=90, output_tokens=33)

    # 验证第 3 次发给模型的请求里包含了前两轮的所有工具调用和结果
    assert [type(m) for m in provider.requests[2].messages] == [
        UserMessage,
        AssistantMessage,
        ToolResult,
        AssistantMessage,
        ToolResult,
        ToolResult,
    ]
    assert provider.requests[0].tools == registry.specs
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_run_stream_yields_events_incrementally() -> None:
    """事件流是边跑边吐的，而不是等全部跑完再一次性返回。"""
    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [
            _reply(tool_calls=(ToolCall(id="c1", name="_ping", arguments="{}"),)),
            _reply("完成"),
        ]
    )
    agent = Agent(name="a", provider=provider, tools=ToolRegistry([_ping]))

    stream = run_stream(agent, "开始")
    first_event = await anext(stream)

    assert isinstance(first_event, AssistantReplied)
    # 关键：收到第 1 个事件时，模型只被调用了 1 次，第 2 轮还没开始。
    assert provider.call_count == 1

    # 消费完剩下的事件，保证异步生成器正常收尾。
    remaining = [e async for e in stream]
    assert isinstance(remaining[-1], RunFinished)
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_multi_turn_conversation_reusing_state() -> None:
    """同一个 RunState 连续跑两轮对话：不重复插 system_prompt，max_turns 按单次 run 计算。"""
    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [_reply("你好小明"), _reply("你叫小明")]
    )
    agent = Agent(name="chat", provider=provider, system_prompt="记住用户名字", max_turns=1)

    first = await run(agent, "我叫小明")
    second = await run(agent, "我叫什么？", state=first.state)

    assert first.output_text == "你好小明"
    assert second.output_text == "你叫小明"
    assert second.turns == 1
    assert second.state.turn == 2
    system_messages = [m for m in second.state.messages if isinstance(m, SystemMessage)]
    assert len(system_messages) == 1
    provider.assert_exhausted()


# ---------------------------------------------------------------- 各种坑的复现测试


@pytest.mark.asyncio
async def test_pitfall_max_turns_stops_loop_and_preserves_tool_result_pairing() -> None:
    """坑：模型一直调用工具不肯停下，没有 max_turns 会无限循环烧钱；
    更隐蔽的坑：如果截停时留下了悬空的 ToolCall（没有对应 ToolResult），
    之后续聊或恢复会话会被 API 直接拒绝（400，违反不变量 I2）。
    """
    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [
            _reply(tool_calls=(ToolCall(id="c1", name="_step", arguments="{}"),)),
            _reply(tool_calls=(ToolCall(id="c2", name="_step", arguments="{}"),)),
        ]
    )
    agent = Agent(name="looping", provider=provider, tools=ToolRegistry([_step]), max_turns=2)

    result = await run(agent, "一直做")

    assert result.stop_reason is StopReason.MAX_TURNS
    assert result.turns == 2
    assert result.final_message is None
    assert result.output_text is None
    # 核对不变量 I2：历史里发出的每个 tool_call_id 都恰好有一个对应的 ToolResult。
    call_ids = [
        call.id
        for m in result.state.messages
        if isinstance(m, AssistantMessage)
        for call in m.tool_calls
    ]
    result_ids = [m.tool_call_id for m in result.state.messages if isinstance(m, ToolResult)]
    assert call_ids == ["c1", "c2"]
    assert result_ids == ["c1", "c2"]
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_tool_calls_executed_even_when_finish_reason_is_stop() -> None:
    """坑：部分 OpenAI 兼容厂商在有工具调用时仍返回 finish_reason="stop"（S01 发现）。

    如果 Loop 只看 finish_reason == "tool_calls" 才执行工具，就会跳过工具调用提前结束。
    正确做法：以 tool_calls 是否为空为准。
    """
    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [
            _reply(
                tool_calls=(ToolCall(id="c1", name="_lookup", arguments='{"k":"v"}'),),
                finish_reason=FinishReason.STOP,  # 故意模拟不规范厂商
            ),
            _reply("查到了"),
        ]
    )
    agent = Agent(name="compat", provider=provider, tools=ToolRegistry([_lookup]))

    result = await run(agent, "帮我查一下")

    assert result.stop_reason is StopReason.COMPLETED
    assert result.turns == 2
    assert result.output_text == "查到了"
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_finish_reason_tool_calls_but_no_tool_calls() -> None:
    """坑：反过来的兼容问题——finish_reason="tool_calls" 但 tool_calls 列表为空。

    不能因此死循环或报错，应该按"没有工具调用"走结束分支。
    """
    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [_reply("其实不用调工具", tool_calls=(), finish_reason=FinishReason.TOOL_CALLS)]
    )
    agent = Agent(name="compat", provider=provider)

    result = await run(agent, "试试")

    assert result.stop_reason is StopReason.COMPLETED
    assert result.output_text == "其实不用调工具"
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_finish_reason_length_stops_as_truncated() -> None:
    """坑：finish_reason=length 说明回答达到输出上限被截断了。

    不能悄悄当成 COMPLETED 让调用方以为回答完整，也不能擅自伪造用户消息继续追问。
    应返回 StopReason.TRUNCATED，同时保留已经生成的那半截内容。
    """
    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [_reply("这篇长文写到一半突然", finish_reason=FinishReason.LENGTH)]
    )
    agent = Agent(name="writer", provider=provider)

    result = await run(agent, "写一篇很长的文章")

    assert result.stop_reason is StopReason.TRUNCATED
    assert result.output_text == "这篇长文写到一半突然"
    assert result.state.messages[-1] == AssistantMessage(content="这篇长文写到一半突然")
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_finish_reason_length_with_tool_calls_still_executes_tools() -> None:
    """坑：模型在生成工具调用参数时撞到输出长度上限（finish_reason=length，arguments 是半截 JSON）。

    不能跳过工具执行直接截停，否则历史里会留下悬空 tool_call（违反 I2）。
    照常交给 execute_tool 后，S03 的工具系统会自动把 JSON 解析错误回传给模型，由模型自行修正。
    """

    @function_tool
    def write(text: str) -> str:
        """写入文本。"""
        return f"wrote:{text}"

    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [
            _reply(
                tool_calls=(ToolCall(id="c1", name="write", arguments='{"text": "半截'),),
                finish_reason=FinishReason.LENGTH,
            ),
            _reply("收到错误，我改用简短内容回答"),
        ]
    )
    agent = Agent(name="a", provider=provider, tools=ToolRegistry([write]))

    result = await run(agent, "写文件")

    assert result.stop_reason is StopReason.COMPLETED
    assert result.turns == 2
    tool_results = [m for m in result.state.messages if isinstance(m, ToolResult)]
    assert len(tool_results) == 1
    assert tool_results[0].tool_call_id == "c1"
    assert tool_results[0].is_error is True
    assert "JSON" in tool_results[0].content
    provider.assert_exhausted()


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_content", [None, "", "   \n\t  "])
async def test_pitfall_empty_model_response_does_not_crash_or_poison_history(
    empty_content: str | None,
) -> None:
    """坑：模型返回空内容（None、空串或纯空白）且无工具调用。

    不处理会怎样：
      1. 下游调用 content.strip() 可能崩溃；
      2. 把空 assistant 消息塞进历史后，OpenAI / Anthropic 在下一轮请求可能报 400。
    正确做法：返回 StopReason.EMPTY_RESPONSE，不污染消息历史，但照常累加 token 用量。
    """
    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [_reply(empty_content, usage=Usage(input_tokens=12, output_tokens=0))]
    )
    agent = Agent(name="a", provider=provider)

    result = await run(agent, "说点什么")

    assert result.stop_reason is StopReason.EMPTY_RESPONSE
    assert result.final_message is None
    assert result.output_text is None
    assert result.state.messages == [UserMessage(content="说点什么")]
    assert result.state.usage == Usage(input_tokens=12, output_tokens=0)
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_finish_reason_length_with_empty_content_reports_truncated() -> None:
    """坑：推理模型把所有输出 token 都花在内部思考上，可见内容为空且 finish_reason=length。

    真正的根因是 TRUNCATED（输出被截断），而不是 EMPTY_RESPONSE，
    同时同样不能往历史里写入空的 assistant 消息。
    """
    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [_reply("", finish_reason=FinishReason.LENGTH)]
    )
    agent = Agent(name="reasoner", provider=provider)

    result = await run(agent, "解一道难题")

    assert result.stop_reason is StopReason.TRUNCATED
    assert result.final_message is None
    assert result.state.messages == [UserMessage(content="解一道难题")]
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_missing_usage_does_not_crash() -> None:
    """坑：部分兼容厂商不返回 usage（为 None），累加用量时不能崩溃。"""
    provider = ScriptedProvider[ModelRequest, ModelResponse]([_reply("ok", usage=None)])
    agent = Agent(name="a", provider=provider)

    result = await run(agent, "hi")

    assert result.stop_reason is StopReason.COMPLETED
    assert result.state.usage == Usage(input_tokens=0, output_tokens=0)


@pytest.mark.asyncio
async def test_pitfall_tool_call_without_registered_tools_returns_error_result() -> None:
    """坑：Agent 没有注册任何工具，但模型幻觉出了工具调用。

    不能抛 KeyError 崩溃，也不能忽略（破坏 I2）；回传错误 ToolResult 让模型自己改正（I5）。
    """
    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [
            _reply(tool_calls=(ToolCall(id="c1", name="ghost", arguments="{}"),)),
            _reply("抱歉，我直接回答你"),
        ]
    )
    agent = Agent(name="no-tools", provider=provider)

    result = await run(agent, "你好")

    assert result.stop_reason is StopReason.COMPLETED
    assert result.output_text == "抱歉，我直接回答你"
    tool_results = [m for m in result.state.messages if isinstance(m, ToolResult)]
    assert len(tool_results) == 1
    assert tool_results[0].tool_call_id == "c1"
    assert tool_results[0].is_error is True
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_concurrent_agents_do_not_share_mutable_state() -> None:
    """坑（🔗 为多 Agent 预留 R03、不变量 I6）：如果状态放在全局变量或单例里，
    两个 Agent 同时运行时消息历史、轮数和用量会互相污染。
    """
    provider_a = ScriptedProvider[ModelRequest, ModelResponse](
        [
            _reply(
                tool_calls=(ToolCall(id="a1", name="_ping", arguments="{}"),),
                usage=Usage(input_tokens=10, output_tokens=2),
            ),
            _reply("来自 A 的答案", usage=Usage(input_tokens=15, output_tokens=3)),
        ]
    )
    provider_b = ScriptedProvider[ModelRequest, ModelResponse](
        [_reply("来自 B 的答案", usage=Usage(input_tokens=100, output_tokens=20))]
    )
    agent_a = Agent(
        name="A", provider=provider_a, system_prompt="你是 A", tools=ToolRegistry([_ping])
    )
    agent_b = Agent(name="B", provider=provider_b, system_prompt="你是 B")

    # asyncio.gather：同时调度多个协程并等待它们全部完成，按传入顺序返回结果列表。
    # Java 类比：CompletableFuture.allOf()，注意默认一个失败不会取消其他任务。
    # 并发：agent_a 和 agent_b 在各自的 await 点交替执行，验证彼此的 RunState 完全隔离。
    result_a, result_b = await asyncio.gather(
        run(agent_a, "任务 A"),
        run(agent_b, "任务 B"),
    )

    assert result_a.output_text == "来自 A 的答案"
    assert result_b.output_text == "来自 B 的答案"
    assert result_a.state.turn == 2
    assert result_b.state.turn == 1
    assert result_a.state.usage == Usage(input_tokens=25, output_tokens=5)
    assert result_b.state.usage == Usage(input_tokens=100, output_tokens=20)
    assert all("B" not in str(m) for m in result_a.state.messages)
    assert all("A" not in str(m) for m in result_b.state.messages)
    provider_a.assert_exhausted()
    provider_b.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_invalid_config_and_empty_input_fail_fast() -> None:
    """坑：max_turns <= 0 或既不传 user_input 也没有历史消息，应当立刻报错，而不是悄悄出怪问题。"""
    provider = ScriptedProvider[ModelRequest, ModelResponse]([])

    with pytest.raises(ValueError, match="max_turns"):
        Agent(name="bad", provider=provider, max_turns=0)

    agent = Agent(name="ok", provider=provider)
    with pytest.raises(ValueError, match="user_input"):
        await run(agent)
