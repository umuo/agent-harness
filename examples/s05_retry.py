"""
S05 演示：API 错误分类、指数退避重试、流式防重与多 Agent 共享限流冷静期（全离线）。

所属阶段：S05 API 错误分类与重试
运行方式：
  uv run python examples/s05_retry.py
"""

import asyncio
from contextlib import aclosing

from harness.events import ModelRetrying, RunFinished, TextDelta
from harness.loop import Agent, run, run_stream
from harness.messages import (
    AssistantMessage,
    FinishReason,
    ModelResponse,
    StreamCompleted,
    StreamTextDelta,
)
from harness.providers import ProviderStreamError, classify_http_error
from harness.retry import RateLimitState, Retryer, RetryPolicy
from harness.testing import ScriptedModel


def _reply(text: str) -> ModelResponse:
    return ModelResponse(
        message=AssistantMessage(content=text),
        finish_reason=FinishReason.STOP,
    )


async def _demo_429_and_503_recovery() -> None:
    print("== 场景 1：429（带 Retry-After）和 503 临时故障自动退避恢复 ==")
    provider = ScriptedModel(
        [
            classify_http_error(429, "rate limited", {"Retry-After": "0.2"}),
            classify_http_error(503, "backend overloaded"),
            _reply("两次临时故障后，第 3 次成功拿到回答！"),
        ]
    )
    retryer = Retryer(RetryPolicy(max_retries=3, base_delay_seconds=0.1))
    agent = Agent(name="demo-1", provider=provider, retryer=retryer)

    async with aclosing(run_stream(agent, "帮我查一下状态")) as events:
        async for event in events:
            match event:
                case ModelRetrying(attempt=a, max_retries=m, delay_seconds=d, error_category=cat):
                    print(f"  [第 {a}/{m} 次重试] 分类={cat}，等待 {d:.2f}s 后重发…")
                case TextDelta(text=text):
                    print(text, end="", flush=True)
                case RunFinished(stop_reason=reason):
                    print(f"\n  [结束：{reason}]\n")
                case _:
                    pass


async def _demo_401_and_context_length_fail_fast() -> None:
    print("== 场景 2：401 鉴权错误与上下文超长——立刻停止，绝不白白重试 ==")
    for label, err in (
        ("401 API Key 错误", classify_http_error(401, '{"error":{"message":"Invalid API key"}}')),
        (
            "400 上下文超长",
            classify_http_error(
                400, '{"error":{"code":"context_length_exceeded","message":"too many tokens"}}'
            ),
        ),
    ):
        provider = ScriptedModel([err])
        agent = Agent(name="demo-2", provider=provider, retryer=Retryer(RetryPolicy(max_retries=3)))
        result = await run(agent, "你好")
        print(
            f"  {label} -> stop_reason={result.stop_reason}, "
            f"category={result.error_category}, 实际请求次数={provider.call_count}"
        )
    print()


async def _demo_mid_stream_protection() -> None:
    print("== 场景 3：流式中途断开——默认不重试防重复文字；开启 retry_mid_stream 时先清屏再重试 ==")
    # 默认安全策略：已输出半截后断流，不再重试
    provider_default = ScriptedModel(
        [(StreamTextDelta(text="写到一半"), ProviderStreamError("连接断开"))]
    )
    agent_default = Agent(
        name="safe",
        provider=provider_default,
        retryer=Retryer(RetryPolicy(max_retries=2, base_delay_seconds=0.05)),
    )
    result = await run(agent_default, "写一段话")
    print(
        f"  默认模式：stop_reason={result.stop_reason}, "
        f"调用次数={provider_default.call_count}, 历史条数={len(result.state.messages)}"
    )

    # 显式开启：UI 收到 reset_partial=True 清掉旧半截
    provider_reset = ScriptedModel(
        [
            (StreamTextDelta(text="旧半截"), ProviderStreamError("连接断开")),
            (
                StreamTextDelta(text="重来后的完整内容"),
                StreamCompleted(response=_reply("重来后的完整内容")),
            ),
        ]
    )
    agent_reset = Agent(
        name="reset-ui",
        provider=provider_reset,
        retryer=Retryer(RetryPolicy(max_retries=2, base_delay_seconds=0.05, retry_mid_stream=True)),
    )
    buffer: list[str] = []
    async with aclosing(run_stream(agent_reset, "写一段话")) as events:
        async for event in events:
            if isinstance(event, TextDelta):
                buffer.append(event.text)
            elif isinstance(event, ModelRetrying) and event.reset_partial:
                print(f"  开启重置模式：收到 reset_partial=True，清空旧内容 {''.join(buffer)!r}")
                buffer.clear()
    print(f"  最终屏幕显示：{''.join(buffer)!r}\n")


async def _demo_shared_cooldown() -> None:
    print("== 场景 4：两个并发 Agent 共享同一个限流冷静期（🔗 R02 预留） ==")
    shared = Retryer(
        RetryPolicy(max_retries=2, base_delay_seconds=0.05),
        rate_limit=RateLimitState(max_concurrency=2),
    )
    agent_a = Agent(
        name="A",
        provider=ScriptedModel(
            [classify_http_error(429, "limit", {"Retry-After": "0.15"}), _reply("A 完成")]
        ),
        retryer=shared,
    )
    agent_b = Agent(
        name="B",
        provider=ScriptedModel([_reply("B 等冷静期后一次成功")]),
        retryer=shared,
    )

    res_a, res_b = await asyncio.gather(run(agent_a, "任务 A"), run(agent_b, "任务 B"))
    print(f"  Agent A：{res_a.output_text}")
    print(f"  Agent B：{res_b.output_text}")


async def main() -> None:
    await _demo_429_and_503_recovery()
    await _demo_401_and_context_length_fail_fast()
    await _demo_mid_stream_protection()
    await _demo_shared_cooldown()


if __name__ == "__main__":
    asyncio.run(main())
