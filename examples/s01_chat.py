"""
S01 演示：用真实模型验证消息模型和 OpenAI 兼容适配器。需要用户手动运行，会产生少量费用。

所属阶段：S01 统一消息模型 + 第一个 Provider
运行方式：
    cp .env.sample .env        # 第一次使用时，然后在 .env 里填写 HARNESS_API_KEY 等配置
    uv run --env-file .env python examples/s01_chat.py
  也可以不用 .env，直接 export 环境变量 HARNESS_API_KEY / HARNESS_BASE_URL / HARNESS_MODEL。
演示内容：
  1. 一次普通对话：看模型的回复、finish_reason 和 token 用量。
  2. 带一个工具说明的请求：看模型返回的原始工具调用（只展示，不执行，执行在 S02/S03）。
"""

import asyncio
import os
import sys

from harness.messages import ModelRequest, ModelResponse, SystemMessage, ToolSpec, UserMessage
from harness.providers import OpenAICompatProvider, ProviderError

_WEATHER_TOOL = ToolSpec(
    name="get_weather",
    description="查询指定城市当前的天气",
    parameters={
        "type": "object",
        "properties": {"city": {"type": "string", "description": "城市名，例如：北京"}},
        "required": ["city"],
    },
)


def _print_response(title: str, response: ModelResponse) -> None:
    print(f"\n===== {title} =====")
    print(f"模型：{response.model}")
    print(f"finish_reason：{response.finish_reason}（原始值：{response.raw_finish_reason!r}）")
    print(f"文字回复：{response.message.content!r}")
    for call in response.message.tool_calls:
        print(f"工具调用：id={call.id} name={call.name} arguments={call.arguments}")
    print(f"用量：{response.usage}")


async def main() -> None:
    # 为什么：API Key 只从环境变量读取，严禁写进代码（AGENTS.md 第 5 节）。
    api_key = os.environ.get("HARNESS_API_KEY")
    if not api_key:
        sys.exit("请先设置环境变量 HARNESS_API_KEY")

    provider = OpenAICompatProvider(
        base_url=os.environ.get("HARNESS_BASE_URL", "https://api.openai.com/v1"),
        api_key=api_key,
        model=os.environ.get("HARNESS_MODEL", "gpt-4o-mini"),
    )
    print(f"使用：{provider!r}")  # repr 里不会出现 API Key

    async with provider:
        system = SystemMessage(content="你是一个简洁的助手，用中文回答。")
        try:
            plain = await provider.complete(
                ModelRequest(messages=(system, UserMessage(content="用一句话介绍你自己。")))
            )
            _print_response("普通对话", plain)

            with_tool = await provider.complete(
                ModelRequest(
                    messages=(system, UserMessage(content="北京现在天气怎么样？")),
                    tools=(_WEATHER_TOOL,),
                )
            )
            _print_response("带工具的请求", with_tool)
        except ProviderError as error:
            sys.exit(f"调用失败：{error}")


if __name__ == "__main__":
    # asyncio.run：创建事件循环、运行协程直到结束、最后关闭事件循环。
    # 是同步代码进入异步世界的入口。Java 类比：近似在 main 里对 CompletableFuture 调用 join()。
    asyncio.run(main())
