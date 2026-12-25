"""
S04 演示 / 里程碑 M1：命令行流式对话 Agent，模型可以调用工具，回复一个字一个字地打印出来。

所属阶段：S04 流式输出（完成 Phase 1 里程碑 M1）
运行方式：
  离线跑（不花钱，用 ScriptedModel 播放一段预先写好的流式对话）：
    uv run python examples/s04_chat.py --offline

  真模型交互式对话（读取 .env 里的配置，输入空行或 exit 退出）：
    uv run --env-file .env python examples/s04_chat.py
"""

import asyncio
import os
import sys
from contextlib import aclosing
from datetime import datetime
from typing import Annotated

from pydantic import Field

from harness.events import (
    RunFinished,
    TextDelta,
    ToolCallDelta,
    ToolCallFinished,
    ToolCallStarted,
)
from harness.loop import Agent, RunState, run_stream
from harness.messages import (
    AssistantMessage,
    FinishReason,
    ModelResponse,
    StreamCompleted,
    StreamTextDelta,
    StreamToolCallDelta,
    ToolCall,
)
from harness.providers import OpenAICompatProvider, Provider, ProviderError
from harness.testing import ScriptedModel
from harness.tools import ToolRegistry, function_tool


@function_tool(read_only=True)
def add(
    a: Annotated[float, Field(description="第一个数")],
    b: Annotated[float, Field(description="第二个数")],
) -> float:
    """计算两个数的和。"""
    return a + b


@function_tool(read_only=True)
def current_time() -> str:
    """获取当前本地时间。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


_SYSTEM_PROMPT = "你是一个简洁的中文助手。需要计算或查询时间时，必须调用工具，不要自己编。"


def _offline_model() -> ScriptedModel:
    """离线剧本：第 1 轮流式发出工具调用（参数分 3 段到达），第 2 轮逐字流式回答。"""
    tool_call = ToolCall(id="c1", name="add", arguments='{"a": 19, "b": 23}')
    answer = "19 加 23 等于 42。"
    return ScriptedModel(
        [
            (
                StreamToolCallDelta(index=0, id="c1", name="add", arguments='{"a": '),
                StreamToolCallDelta(index=0, arguments='19, "b": '),
                StreamToolCallDelta(index=0, arguments="23}"),
                StreamCompleted(
                    response=ModelResponse(
                        message=AssistantMessage(tool_calls=(tool_call,)),
                        finish_reason=FinishReason.TOOL_CALLS,
                    )
                ),
            ),
            (
                *(StreamTextDelta(text=char) for char in answer),
                StreamCompleted(
                    response=ModelResponse(
                        message=AssistantMessage(content=answer),
                        finish_reason=FinishReason.STOP,
                    )
                ),
            ),
        ]
    )


async def _chat_once(agent: Agent, state: RunState, user_input: str, *, slow: bool) -> None:
    """跑一轮对话，并把事件流实时打印到终端。"""
    printing_text = False
    # 为什么用 aclosing：用户按 Ctrl+C 或代码中途 break 时，保证底层 HTTP 连接被及时关闭。
    async with aclosing(run_stream(agent, user_input, state=state)) as events:
        async for event in events:
            match event:
                case TextDelta(text=text):
                    if not printing_text:
                        print("助手：", end="", flush=True)
                        printing_text = True
                    # flush=True：立刻输出到终端，否则会被缓冲，看不到"一个字一个字"的效果。
                    print(text, end="", flush=True)
                    if slow:
                        # 离线剧本瞬间就播放完了，人为放慢一点，方便看清流式效果。
                        await asyncio.sleep(0.05)
                case ToolCallDelta(name=name) if name:
                    if printing_text:
                        print()
                        printing_text = False
                    print(f"  [正在生成工具调用 {name} 的参数…]", flush=True)
                case ToolCallStarted(call=call):
                    print(f"  -> 调用 {call.name}({call.arguments})")
                case ToolCallFinished(call=call, result=result):
                    tag = "出错" if result.is_error else "结果"
                    print(f"  <- {tag}：{result.content}")
                case RunFinished(stop_reason=reason, usage=usage):
                    if printing_text:
                        print()
                    print(f"  [本轮结束：{reason}，会话累计用量 {usage}]")
                case _:
                    pass


async def _offline_demo() -> None:
    agent = Agent(
        name="m1-demo",
        provider=_offline_model(),
        system_prompt=_SYSTEM_PROMPT,
        tools=ToolRegistry([add, current_time]),
    )
    question = "19 加 23 等于多少？"
    print(f"你：{question}")
    await _chat_once(agent, RunState(), question, slow=True)


async def _interactive(provider: Provider) -> None:
    agent = Agent(
        name="m1-chat",
        provider=provider,
        system_prompt=_SYSTEM_PROMPT,
        tools=ToolRegistry([add, current_time]),
        max_turns=8,
    )
    # 为什么在循环外创建 RunState：同一个 state 跨多轮复用，模型才记得之前聊过什么。
    state = RunState()
    print("输入问题开始对话，输入空行或 exit 退出。\n")
    while True:
        # asyncio.to_thread：把会阻塞的 input() 放到线程池里执行，不卡住事件循环。
        # Java 类比：CompletableFuture.supplyAsync(() -> scanner.nextLine(), executor)。
        user_input = (await asyncio.to_thread(input, "你：")).strip()
        if user_input in ("", "exit", "quit"):
            break
        try:
            await _chat_once(agent, state, user_input, slow=False)
        except ProviderError as error:
            # TODO(S05)：错误分类与自动重试；目前只把错误打印出来，会话可以继续。
            print(f"\n  [调用模型失败：{error}]")


async def main() -> None:
    if "--offline" in sys.argv:
        await _offline_demo()
        return

    api_key = os.environ.get("HARNESS_API_KEY")
    if not api_key:
        sys.exit("请先设置 HARNESS_API_KEY（可用 uv run --env-file .env），或加 --offline 离线运行")

    provider = OpenAICompatProvider(
        base_url=os.environ.get("HARNESS_BASE_URL", "https://api.openai.com/v1"),
        api_key=api_key,
        model=os.environ.get("HARNESS_MODEL", "gpt-4o-mini"),
    )
    print(f"模型：{provider!r}")
    async with provider:
        await _interactive(provider)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        # TODO(S07)：中断与取消阶段会让 Ctrl+C 只打断当前这一轮，而不是退出整个程序。
        print("\n已退出。")
