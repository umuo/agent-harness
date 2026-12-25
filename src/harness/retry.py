"""
API 调用重试与共享限流控制：指数退避 + 抖动 + Retry-After + 多 Agent 共享冷静期。

所属阶段：S05 API 错误分类与重试
解决的坑：
  - 固定间隔或无抖动退避导致"惊群效应"：多个 Agent 同时撞 429，又在同一时刻一起重发。
  - 无视服务端 Retry-After 响应头（被反复拒绝），或盲目信任超长 Retry-After（卡死数小时）。
  - 流式响应已经输出一半时失败：如果静默重试，用户会看到新旧两段回复拼在一起的重复内容。
  - 多 Agent 并发请求同一个 Provider 时各自为战（🔗 为多 Agent 预留 R02）：
    Agent A 收到 429 后，Agent B/C 不知道还在继续发请求。
  - 在持有并发信号量（Semaphore）期间 sleep 等待退避，把其他本来可以跑的任务也堵死。
  - 用系统墙钟 time.time() 计算冷静期，系统 NTP 校时回调时钟会导致等待时间错乱。
设计要点：
  - RetryPolicy 不可变，描述退避参数和流式重试策略。
  - RateLimitState 是显式传入的可共享对象（守住不变量 I6，不用全局变量），
    持有共享冷静期（基于单调时钟 time.monotonic）和可选的并发上限（asyncio.Semaphore）。
  - Retryer 依赖注入 clock / sleep / rand，单元测试 100% 确定性且零真实等待。
业界参考：
  - AWS Architecture Blog《Exponential Backoff And Jitter》：通过抖动打散并发重试峰值。
  - OpenAI / Anthropic 官方 Python SDK：指数退避 + 抖动 + 尊重 Retry-After。
"""

import asyncio
import random
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass

from harness.messages import ModelResponse, StreamEvent, StreamTextDelta, StreamToolCallDelta
from harness.providers.base import ErrorCategory, ProviderError

type SleepFn = Callable[[float], Awaitable[None]]
type ClockFn = Callable[[], float]
type RandFn = Callable[[], float]


@dataclass(frozen=True)
class RetryPolicy:
    """重试策略配置（不可变）。"""

    max_retries: int = 3
    """最多重试次数（不含首次请求；0 表示完全不重试）。"""
    base_delay_seconds: float = 0.5
    """第 1 次重试的退避上限基数（秒）。"""
    max_delay_seconds: float = 30.0
    """指数退避的封顶时间（秒），防止 2^n 无限增长。"""
    max_retry_after_seconds: float = 60.0
    """可接受的服务端 Retry-After 上限（秒）；超过则直接放弃重试，避免长时间卡死。"""
    retry_mid_stream: bool = False
    """流式响应已经向外产出过增量后如果断开，是否允许重试。

    为什么默认 False：调用方可能已经把前半段文字打印到屏幕上了；如果静默重发，
    模型从头生成的新回复会和旧半截拼在一起，用户会看到重复内容。
    只有能处理 ModelRetrying(reset_partial=True) 清屏/回退的 UI 才应设为 True。
    """

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ValueError(f"max_retries 必须 >= 0，当前为 {self.max_retries}")
        if self.base_delay_seconds < 0:
            raise ValueError(f"base_delay_seconds 必须 >= 0，当前为 {self.base_delay_seconds}")
        if self.max_delay_seconds < self.base_delay_seconds:
            raise ValueError(
                f"max_delay_seconds({self.max_delay_seconds}) 不能小于 "
                f"base_delay_seconds({self.base_delay_seconds})"
            )
        if self.max_retry_after_seconds < 0:
            raise ValueError(
                f"max_retry_after_seconds 必须 >= 0，当前为 {self.max_retry_after_seconds}"
            )


@dataclass(frozen=True)
class RetryNotice:
    """重试器产出的内部通知，由 Loop 翻译为对外事件 ModelRetrying。"""

    attempt: int
    """即将开始第几次重试（从 1 开始）。"""
    max_retries: int
    delay_seconds: float
    error: ProviderError
    reset_partial: bool = False
    """本次重试前是否已经向外输出过流式增量（True 表示 UI 需要作废之前的半截输出）。"""


def compute_backoff_delay(
    policy: RetryPolicy,
    attempt: int,
    *,
    retry_after: float | None = None,
    rand: RandFn = random.random,
) -> float | None:
    """计算本次失败后需要等待的秒数；返回 None 表示应放弃重试。

    参数 attempt：从 0 开始（0 表示首次请求失败后、第 1 次重试前的等待）。

    算法（Equal Jitter）：
      cap = min(max_delay, base_delay * 2^attempt)
      delay = cap * (0.5 + 0.5 * rand())    # 落在 [0.5 * cap, cap]

    为什么选 Equal Jitter 而不是不加抖动或纯 Full Jitter：
      - 不加抖动：多个并发 Agent 同时撞限流后，会在同一毫秒再次齐刷刷砸向服务端（惊群效应）。
      - Equal Jitter 既保证至少等一半退避时间（不会像 Full Jitter 偶尔随机出 0.001 秒立刻猛打），
        又保留一半宽度的随机区间把并发请求打散。
    """
    if attempt >= policy.max_retries:
        return None

    if retry_after is not None and retry_after > policy.max_retry_after_seconds:
        # 坑：如果服务端要求等 1 小时（Retry-After: 3600），盲目照等会卡死程序；
        #     截断成 30 秒提前重发又违反服务端限流要求。超出容忍上限时直接放弃重试。
        return None

    cap = min(policy.max_delay_seconds, policy.base_delay_seconds * (2**attempt))
    jitter_factor = 0.5 + 0.5 * min(max(rand(), 0.0), 1.0)
    backoff = cap * jitter_factor

    if retry_after is not None:
        # 坑：必须尊重服务端给出的 Retry-After，绝不能比它要求的时间更早重发。
        return max(retry_after, backoff)
    return backoff


class RateLimitState:
    """可被多个 Agent 共享的限流冷静期与并发上限（🔗 为多 Agent 预留 R02）。

    设计要点：
      - 显式实例化并传入多个 Agent 共享，不放到全局变量（守住不变量 I6）。
      - 使用单调时钟（time.monotonic）而非墙钟（time.time），不受系统校时回拨影响。
      - 可选设置 max_concurrency，底层用 asyncio.Semaphore 限制同时在途的请求数。
    """

    def __init__(
        self,
        *,
        max_concurrency: int | None = None,
        clock: ClockFn = time.monotonic,
        sleep: SleepFn = asyncio.sleep,
    ) -> None:
        if max_concurrency is not None and max_concurrency < 1:
            raise ValueError(f"max_concurrency 必须 >= 1，当前为 {max_concurrency}")
        self._clock = clock
        self._sleep = sleep
        self._cooldown_until: float = 0.0
        # asyncio.Semaphore：异步信号量，限制同时进入临界区的协程数量。
        # Java 类比：java.util.concurrent.Semaphore，但等待时只挂起协程、不阻塞线程。
        self._semaphore = (
            asyncio.Semaphore(max_concurrency) if max_concurrency is not None else None
        )

    def record_rate_limit(self, delay_seconds: float) -> float:
        """记录一次限流冷静期，只往更晚推、不往回缩，返回更新后的剩余冷静秒数。"""
        if delay_seconds <= 0:
            return self.remaining_cooldown()
        target = self._clock() + delay_seconds
        if target > self._cooldown_until:
            self._cooldown_until = target
        return self.remaining_cooldown()

    def remaining_cooldown(self) -> float:
        """距离冷静期结束还剩多少秒（未限流时为 0.0）。"""
        return max(0.0, self._cooldown_until - self._clock())

    async def wait_if_needed(self) -> float:
        """如果当前处于共享冷静期内，挂起等到冷静期结束；返回累计等待秒数。"""
        waited = 0.0
        # 并发：醒来后再检查一次，因为睡眠期间可能有其他 Agent 又收到了更晚的 429 冷静期。
        while (remaining := self.remaining_cooldown()) > 0:
            await self._sleep(remaining)
            waited += remaining
        return waited

    @asynccontextmanager
    async def acquire(self) -> AsyncGenerator[None, None]:
        """发送一次模型请求前的门控：等冷静期 + 申请并发槽位。

        `@asynccontextmanager` 让函数能用 `async with` 调用；Java 类比：自定义 AutoCloseable 资源。
        """
        # 并发：先等冷静期再申请并发槽位，拿到槽位后再确认一次冷静期，
        #       既避免空占槽位睡觉，也避免排队拿槽位期间新触发的 429 被漏掉。
        await self.wait_if_needed()
        if self._semaphore is None:
            yield
            return
        async with self._semaphore:
            await self.wait_if_needed()
            yield


class Retryer:
    """模型调用重试器：统一处理错误分类、退避等待、流式断流保护和共享限流。

    多 Agent 共享方式（🔗 R02）：
        shared = Retryer(
            policy=RetryPolicy(max_retries=3),
            rate_limit=RateLimitState(max_concurrency=2),
        )
        agent_a = Agent(name="a", provider=provider, retryer=shared)
        agent_b = Agent(name="b", provider=provider, retryer=shared)
    """

    def __init__(
        self,
        policy: RetryPolicy | None = None,
        *,
        rate_limit: RateLimitState | None = None,
        sleep: SleepFn = asyncio.sleep,
        rand: RandFn = random.random,
        clock: ClockFn = time.monotonic,
    ) -> None:
        self.policy = policy if policy is not None else RetryPolicy()
        self.rate_limit = (
            rate_limit if rate_limit is not None else RateLimitState(clock=clock, sleep=sleep)
        )
        self._sleep = sleep
        self._rand = rand

    def _decide_retry_delay(
        self, error: ProviderError, *, attempt: int, emitted_delta: bool
    ) -> float | None:
        """决定本次失败后是重试（返回等待秒数）还是放弃（返回 None）。"""
        if not error.retryable:
            return None
        if emitted_delta and not self.policy.retry_mid_stream:
            # 坑：流式输出已经打印了一半才断线；默认绝不静默重试，防止出现重复内容。
            return None
        return compute_backoff_delay(
            self.policy,
            attempt,
            retry_after=error.retry_after,
            rand=self._rand,
        )

    async def run_complete(
        self,
        call: Callable[[], Awaitable[ModelResponse]],
        *,
        on_retry: Callable[[RetryNotice], None] | None = None,
    ) -> ModelResponse:
        """带重试地执行一次非流式模型调用。"""
        attempt = 0
        while True:
            retry_delay: float | None = None
            caught: ProviderError | None = None
            async with self.rate_limit.acquire():
                try:
                    # 并发：外部取消时 CancelledError 不会命中 except ProviderError，直接向上传播。
                    return await call()
                except ProviderError as error:
                    retry_delay = self._decide_retry_delay(
                        error, attempt=attempt, emitted_delta=False
                    )
                    if retry_delay is None:
                        raise
                    if error.category is ErrorCategory.RATE_LIMIT:
                        self.rate_limit.record_rate_limit(retry_delay)
                    caught = error

            # 坑：务必在退出 rate_limit.acquire()（释放并发槽位）后再 sleep，
            #     避免退避等待期间长期占用信号量饿死其他并发 Agent。
            assert retry_delay is not None and caught is not None
            attempt += 1
            notice = RetryNotice(
                attempt=attempt,
                max_retries=self.policy.max_retries,
                delay_seconds=retry_delay,
                error=caught,
                reset_partial=False,
            )
            if on_retry is not None:
                on_retry(notice)
            await self._sleep(retry_delay)

    async def run_stream(
        self,
        open_stream: Callable[[], AsyncGenerator[StreamEvent, None]],
    ) -> AsyncGenerator[StreamEvent | RetryNotice, None]:
        """带重试地执行一次流式模型调用。

        行为约定：
          - 尚未产出增量（TextDelta / ToolCallDelta）前的可重试错误：透明重试并产出 RetryNotice。
          - 已经产出过增量后的断流：默认（retry_mid_stream=False）直接放弃并抛出异常，
            防止调用方拼接出重复回复；显式开启 retry_mid_stream=True 时，
            产出 RetryNotice(reset_partial=True) 通知上层作废半截内容后再重试。
        """
        attempt = 0
        while True:
            emitted_delta = False
            retry_delay: float | None = None
            caught: ProviderError | None = None
            async with self.rate_limit.acquire():
                try:
                    async with aclosing(open_stream()) as stream:
                        async for event in stream:
                            if isinstance(event, StreamTextDelta | StreamToolCallDelta):
                                emitted_delta = True
                            yield event
                    return
                except ProviderError as error:
                    retry_delay = self._decide_retry_delay(
                        error, attempt=attempt, emitted_delta=emitted_delta
                    )
                    if retry_delay is None:
                        raise
                    if error.category is ErrorCategory.RATE_LIMIT:
                        self.rate_limit.record_rate_limit(retry_delay)
                    caught = error

            # 坑：释放并发槽位后再通知上层并等待退避。
            assert retry_delay is not None and caught is not None
            attempt += 1
            yield RetryNotice(
                attempt=attempt,
                max_retries=self.policy.max_retries,
                delay_seconds=retry_delay,
                error=caught,
                reset_partial=emitted_delta,
            )
            await self._sleep(retry_delay)
