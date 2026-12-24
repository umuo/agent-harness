"""
S03 演示：工具系统——从类型注解自动生成 JSON Schema，并在模型犯错时把错误回传让它自己改正。

所属阶段：S03 工具系统
运行方式：
  离线跑（展示自动生成的 JSON Schema，并模拟模型连续犯错后自纠错）：
    uv run python examples/s03_tools.py --offline

  真模型跑（读取 .env 里的配置，用真实模型调用工具）：
    uv run --env-file .env python examples/s03_tools.py
"""

import asyncio
import json
import os
import sys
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
)
from harness.providers import OpenAICompatProvider, Provider
from harness.testing import ScriptedProvider
from harness.tools import ToolRegistry, function_tool


@function_tool(read_only=True)
def divide(
    dividend: Annotated[float, Field(description="被除数")],
    divisor: Annotated[float, Field(description="除数，不能为 0")],
) -> float:
    """计算两数相除的结果。"""
    if divisor == 0:
        raise ValueError("除数不能为 0")
    return dividend / divisor


def _offline_provider() -> ScriptedProvider[ModelRequest, ModelResponse]:
    """剧本：故意让模型先犯 2 个错（名字写错 + 除数为 0），再改对。"""
    return ScriptedProvider(
        [
            ModelResponse(
                message=AssistantMessage(
                    tool_calls=(
                        ToolCall(id="c1", name="div", arguments='{"dividend": 10, "divisor": 2}'),
                        ToolCall(
                            id="c2", name="divide", arguments='{"dividend": 10, "divisor": 0}'
                        ),
                    )
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                message=AssistantMessage(
                    tool_calls=(
                        ToolCall(
                            id="c3", name="divide", arguments='{"dividend": 10, "divisor": 2}'
                        ),
                    )
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            ModelResponse(
                message=AssistantMessage(content="10 除以 2 等于 5.0。"),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )


async def _run_demo(provider: Provider, registry: ToolRegistry) -> None:
    print("===== 自动生成的 JSON Schema =====")
    for spec in registry.specs:
        print(json.dumps(spec.model_dump(), ensure_ascii=False, indent=2))

    print("\n===== 开始运行 Agent Loop =====")
    agent = Agent(
        name="tool-demo",
        provider=provider,
        system_prompt="你是一个简洁的中文助手，做除法运算时必须调用 divide 工具。",
        tools=registry,
        max_turns=5,
    )

    async for event in run_stream(agent, "帮我算 10 除以 2 等于多少？"):
        match event:
            case AssistantReplied(turn=turn, response=resp):
                print(
                    f"[轮次 {turn}] 模型回复：content={resp.message.content!r} "
                    f"tool_calls={len(resp.message.tool_calls)}"
                )
            case ToolCallStarted(turn=turn, call=call):
                print(f"[轮次 {turn}] -> 调用 {call.name}({call.arguments})")
            case ToolCallFinished(turn=turn, call=call, result=result):
                tag = "ERROR" if result.is_error else "OK"
                print(f"[轮次 {turn}] <- [{tag}] {call.name}: {result.content}")
            case RunFinished(stop_reason=reason, turns=turns, final_message=msg):
                print(f"\n=== 结束：{reason}（共 {turns} 轮）===")
                print(f"最终回复：{msg.content if msg else None}")


async def main() -> None:
    registry = ToolRegistry([divide])

    if "--offline" in sys.argv:
        await _run_demo(_offline_provider(), registry)
        return

    api_key = os.environ.get("HARNESS_API_KEY")
    if not api_key:
        sys.exit("请先设置 HARNESS_API_KEY，或加 --offline 参数离线运行")

    provider = OpenAICompatProvider(
        base_url=os.environ.get("HARNESS_BASE_URL", "https://api.openai.com/v1"),
        api_key=api_key,
        model=os.environ.get("HARNESS_MODEL", "gpt-4o-mini"),
    )
    async with provider:
        await _run_demo(provider, registry)


if __name__ == "__main__":
    asyncio.run(main())
