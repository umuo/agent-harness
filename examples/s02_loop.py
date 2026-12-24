"""
S02 演示：最小 Agent Loop（支持离线假模型，也支持连接 .env 里的真实模型）。

所属阶段：S02 最小 Agent Loop（S03 起已切换为 @function_tool + ToolRegistry）
运行方式：
  离线跑（不花钱，用 ScriptedProvider 演示多轮工具调用与事件流）：
    uv run python examples/s02_loop.py --offline

  真模型跑（读取 .env 里的 HARNESS_API_KEY 等配置）：
    uv run --env-file .env python examples/s02_loop.py
"""

import asyncio
import os
import sys
from datetime import datetime
from typing import Annotated

from pydantic import Field

from harness.events import AssistantReplied, RunFinished, ToolCallFinished, ToolCallStarted
from harness.loop import Agent, run_stream
from harness.messages import (
    AssistantMessage,
    FinishReason,
    ModelRequest,
    ModelResponse,
    ToolCall,
    Usage,
)
from harness.providers import OpenAICompatProvider, Provider
from harness.testing import ScriptedProvider
from harness.tools import ToolRegistry, function_tool


@function_tool(read_only=True)
def add(
    a: Annotated[int, Field(description="第一个整数")],
    b: Annotated[int, Field(description="第二个整数")],
) -> int:
    """计算两个整数的和。"""
    return a + b


@function_tool(read_only=True)
def current_time() -> str:
    """获取当前本地时间。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _offline_provider() -> ScriptedProvider[ModelRequest, ModelResponse]:
    return ScriptedProvider(
        [
            ModelResponse(
                message=AssistantMessage(
                    tool_calls=(
                        ToolCall(id="c1", name="add", arguments='{"a": 19, "b": 23}'),
                        ToolCall(id="c2", name="current_time", arguments="{}"),
                    )
                ),
                finish_reason=FinishReason.TOOL_CALLS,
                usage=Usage(input_tokens=60, output_tokens=25),
            ),
            ModelResponse(
                message=AssistantMessage(content="19 + 23 = 42，当前时间已经帮你查好了。"),
                finish_reason=FinishReason.STOP,
                usage=Usage(input_tokens=95, output_tokens=18),
            ),
        ]
    )


async def _run_demo(provider: Provider) -> None:
    agent = Agent(
        name="demo",
        provider=provider,
        system_prompt="你是一个简洁的中文助手，需要计算或查时间时必须调用工具。",
        tools=ToolRegistry([add, current_time]),
        max_turns=5,
    )

    async for event in run_stream(agent, "帮我算 19 + 23，并告诉我现在几点？"):
        match event:
            case AssistantReplied(turn=turn, response=resp):
                print(
                    f"[轮次 {turn}] 模型回复：content={resp.message.content!r} "
                    f"tool_calls={len(resp.message.tool_calls)}"
                )
            case ToolCallStarted(turn=turn, call=call):
                print(f"[轮次 {turn}] -> 调用工具 {call.name}({call.arguments})")
            case ToolCallFinished(turn=turn, call=call, result=result):
                print(f"[轮次 {turn}] <- 工具返回 {call.name}: {result.content!r}")
            case RunFinished(stop_reason=reason, turns=turns, final_message=msg, usage=usage):
                print(f"\n=== 运行结束：{reason}（共 {turns} 轮，用量 {usage}）===")
                print(f"最终回复：{msg.content if msg else None}")


async def main() -> None:
    if "--offline" in sys.argv:
        print("模式：离线假模型（ScriptedProvider）\n")
        await _run_demo(_offline_provider())
        return

    api_key = os.environ.get("HARNESS_API_KEY")
    if not api_key:
        sys.exit("请先设置 HARNESS_API_KEY，或加 --offline 参数离线运行")

    provider = OpenAICompatProvider(
        base_url=os.environ.get("HARNESS_BASE_URL", "https://api.openai.com/v1"),
        api_key=api_key,
        model=os.environ.get("HARNESS_MODEL", "gpt-4o-mini"),
    )
    print(f"模式：真实模型（{provider!r}）\n")
    async with provider:
        await _run_demo(provider)


if __name__ == "__main__":
    asyncio.run(main())
