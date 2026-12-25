"""
API 错误分类、指数退避重试与多 Agent 共享限流的测试。

所属阶段：S05 API 错误分类与重试
说明：
  - 全部离线运行，通过注入假时钟（FakeClock）和假随机函数实现 100% 确定性且零真实等待。
  - 每个"坑"都至少对应一个 test_pitfall_* 复现测试。
"""

import asyncio
from datetime import UTC, datetime

import pytest

from harness.events import Event, ModelRetrying, RunFinished, StopReason, TextDelta
from harness.loop import Agent, RunState, run, run_stream
from harness.messages import (
    AssistantMessage,
    FinishReason,
    ModelResponse,
    StreamCompleted,
    StreamTextDelta,
    ToolCall,
    ToolResult,
    Usage,
    UserMessage,
)
from harness.providers import (
    ContextLengthError,
    ErrorCategory,
    ProviderConnectionError,
    ProviderError,
    ProviderHTTPError,
    ProviderResponseError,
    ProviderStreamError,
    ProviderTimeoutError,
    classify_http_error,
    parse_retry_after,
)
from harness.retry import RateLimitState, Retryer, RetryNotice, RetryPolicy, compute_backoff_delay
from harness.testing import ScriptedModel
from harness.tools import ToolRegistry, function_tool


class _FakeClock:
    """可推进的假单调时钟：sleep() 不真睡，而是直接推进时钟并记录每次等待时长。"""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        # 并发：让出一次事件循环，便于测试多协程交替执行。
        await asyncio.sleep(0)


def _reply(text: str = "好的", *, tool_calls: tuple[ToolCall, ...] = ()) -> ModelResponse:
    return ModelResponse(
        message=AssistantMessage(content=text, tool_calls=tool_calls),
        finish_reason=FinishReason.TOOL_CALLS if tool_calls else FinishReason.STOP,
        usage=Usage(input_tokens=10, output_tokens=5),
    )


def _deterministic_retryer(
    policy: RetryPolicy | None = None,
    *,
    clock: _FakeClock | None = None,
    rand_value: float = 1.0,
    max_concurrency: int | None = None,
) -> tuple[Retryer, _FakeClock]:
    """构造测试用重试器：rand_value=1.0 时 Equal Jitter 恰好等于 cap，方便断言精确数值。"""
    fake_clock = clock or _FakeClock()
    rate_limit = RateLimitState(
        max_concurrency=max_concurrency,
        clock=fake_clock,
        sleep=fake_clock.sleep,
    )
    retryer = Retryer(
        policy=policy or RetryPolicy(),
        rate_limit=rate_limit,
        sleep=fake_clock.sleep,
        rand=lambda: rand_value,
        clock=fake_clock,
    )
    return retryer, fake_clock


# ---------------------------------------------------------------- 坑 1：错误分类


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "expected_category"),
    [
        (400, ErrorCategory.INVALID_REQUEST),
        (401, ErrorCategory.AUTH),
        (403, ErrorCategory.AUTH),
        (404, ErrorCategory.INVALID_REQUEST),
        (422, ErrorCategory.INVALID_REQUEST),
    ],
)
async def test_pitfall_non_retryable_http_errors_fail_immediately(
    status_code: int, expected_category: ErrorCategory
) -> None:
    """坑：把 400/401/403/404 当成普通异常反复重试。

    不处理会怎样：密钥错或请求格式错重试 10 次也不会成功，纯属白等、掩盖配置问题，
    甚至触发风控封号。正确做法：立刻停止重试，返回 StopReason.ERROR 和清晰分类。
    """
    error = classify_http_error(status_code, '{"error": {"message": "bad request"}}')
    assert error.category is expected_category
    assert error.retryable is False

    provider = ScriptedModel([error])
    retryer, clock = _deterministic_retryer(RetryPolicy(max_retries=3))
    agent = Agent(name="a", provider=provider, retryer=retryer)

    result = await run(agent, "你好")

    assert result.stop_reason is StopReason.ERROR
    assert result.error_category == expected_category.value
    assert result.error is not None
    assert provider.call_count == 1
    assert clock.sleeps == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        classify_http_error(408, "request timeout"),
        classify_http_error(429, "rate limit exceeded"),
        classify_http_error(500, "internal server error"),
        classify_http_error(502, "bad gateway"),
        classify_http_error(503, "service unavailable"),
        classify_http_error(504, "gateway timeout"),
        classify_http_error(529, "overloaded"),
        ProviderTimeoutError("read timeout"),
        ProviderConnectionError("connection reset"),
    ],
)
async def test_retryable_errors_succeed_after_backoff(error: ProviderError) -> None:
    """可重试的瞬态错误（408/429/5xx/超时/连接断开）会在退避后自动重试并恢复。"""
    assert error.retryable is True

    provider = ScriptedModel([error, _reply("恢复成功")])
    retryer, clock = _deterministic_retryer(RetryPolicy(max_retries=2, base_delay_seconds=0.5))
    agent = Agent(name="a", provider=provider, retryer=retryer)

    result = await run(agent, "试试")

    assert result.stop_reason is StopReason.COMPLETED
    assert result.output_text == "恢复成功"
    assert provider.call_count == 2
    assert clock.sleeps == [0.5]
    provider.assert_exhausted()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "body"),
    [
        # OpenAI 标准结构化 error.code
        (400, '{"error": {"code": "context_length_exceeded", "message": "too long"}}'),
        # 兼容厂商不给 code，只在 message 里说明
        (400, '{"error": {"message": "This model maximum context length is 128000 tokens"}}'),
        # Anthropic 风格
        (400, '{"error": {"type": "invalid_request_error", "message": "prompt is too long"}}'),
        # 网关直接返回 413 Payload Too Large
        (413, "Request Entity Too Large"),
    ],
)
async def test_pitfall_context_length_exceeded_is_classified_separately_and_not_retried(
    status_code: int, body: str
) -> None:
    """坑：上下文超长在线上协议里通常也返回 HTTP 400，混在普通 400 里无法被 S11 兜底识别。

    正确做法：单独识别为 ContextLengthError（继承 ProviderHTTPError），标记为不可直接重试，
    让 Loop 立即停止并报告 error_category='context_length'（供 S11 裁剪历史后恢复）。
    """
    error = classify_http_error(status_code, body)
    assert isinstance(error, ContextLengthError)
    assert isinstance(error, ProviderHTTPError)
    assert error.category is ErrorCategory.CONTEXT_LENGTH
    assert error.retryable is False

    provider = ScriptedModel([error])
    retryer, clock = _deterministic_retryer(RetryPolicy(max_retries=3))
    agent = Agent(name="a", provider=provider, retryer=retryer)

    result = await run(agent, "超长输入")

    assert result.stop_reason is StopReason.ERROR
    assert result.error_category == ErrorCategory.CONTEXT_LENGTH.value
    assert provider.call_count == 1
    assert clock.sleeps == []


def test_pitfall_ordinary_400_is_not_misclassified_as_context_length() -> None:
    """坑：上下文超长的关键词匹配不能太宽泛，不能把普通的 400（如参数错）误判为超长。"""
    ordinary = classify_http_error(
        400, '{"error": {"code": "invalid_request_error", "message": "Invalid tool_call_id"}}'
    )
    assert not isinstance(ordinary, ContextLengthError)
    assert ordinary.category is ErrorCategory.INVALID_REQUEST


# ---------------------------------------------------------------- 坑 2：Retry-After 解析与遵守


def test_pitfall_retry_after_header_formats_and_malformed_values() -> None:
    """坑：服务端返回的 Retry-After 可能是秒数、小数、HTTP-date、retry-after-ms，
    也可能是乱码或负数。解析失败绝不能抛异常把原本可以重试的请求搞崩。
    """
    now = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)

    # 1. 标准整数与小数秒，头名大小写无关
    assert parse_retry_after({"Retry-After": "3"}, now=now) == 3.0
    assert parse_retry_after({"retry-after": "1.5"}, now=now) == 1.5
    assert parse_retry_after({"Retry-After": "0"}, now=now) == 0.0

    # 2. retry-after-ms 优先于 Retry-After（精度更高）
    assert parse_retry_after({"retry-after-ms": "750", "Retry-After": "2"}, now=now) == 0.75

    # 3. RFC 7231 HTTP-date：未来时间算出差值，已过去的时间截断为 0
    assert parse_retry_after({"Retry-After": "Fri, 25 Dec 2026 10:00:08 GMT"}, now=now) == 8.0
    assert parse_retry_after({"Retry-After": "Fri, 25 Dec 2026 09:59:50 GMT"}, now=now) == 0.0

    # 4. 非法脏值安全返回 None，绝不崩溃
    for bad in ("-5", "not-a-date", "NaN", "inf", ""):
        assert parse_retry_after({"Retry-After": bad}, now=now) is None
    assert parse_retry_after(None, now=now) is None


@pytest.mark.asyncio
async def test_pitfall_retry_after_respected_when_larger_than_backoff() -> None:
    """坑：忽略服务端返回的 Retry-After 按自己短间隔提前重发，会不断刷新限流惩罚窗口。"""
    rate_limit_error = classify_http_error(429, "slow down", {"Retry-After": "5"})
    provider = ScriptedModel([rate_limit_error, _reply("通过")])
    retryer, clock = _deterministic_retryer(RetryPolicy(max_retries=2, base_delay_seconds=0.5))

    result = await run(Agent(name="a", provider=provider, retryer=retryer), "hi")

    assert result.stop_reason is StopReason.COMPLETED
    assert clock.sleeps == [5.0]


@pytest.mark.asyncio
async def test_pitfall_excessive_retry_after_fails_fast_instead_of_hanging() -> None:
    """坑：服务端返回超长 Retry-After（例如 3600 秒）时，盲目照等会让程序卡死 1 小时，
    强行截断提前发又违反限流要求。超过 max_retry_after_seconds 时应直接放弃重试。
    """
    too_long = classify_http_error(429, "daily quota exhausted", {"Retry-After": "3600"})
    provider = ScriptedModel([too_long])
    retryer, clock = _deterministic_retryer(
        RetryPolicy(max_retries=3, max_retry_after_seconds=60.0)
    )

    result = await run(Agent(name="a", provider=provider, retryer=retryer), "hi")

    assert result.stop_reason is StopReason.ERROR
    assert result.error_category == ErrorCategory.RATE_LIMIT.value
    assert provider.call_count == 1
    assert clock.sleeps == []


# ---------------------------------------------------------------- 坑 3：指数退避 + 抖动


def test_pitfall_exponential_backoff_with_jitter_spreads_retries_and_caps_at_max() -> None:
    """坑：没有抖动的固定退避会让同时失败的请求在同一时刻再次一起砸向服务端（惊群效应）；
    没有上限的指数退避会 2^n 爆炸。
    """
    policy = RetryPolicy(max_retries=5, base_delay_seconds=1.0, max_delay_seconds=5.0)

    # rand=0.0 给出 Equal Jitter 下界（0.5 * cap），rand=1.0 给出上界（cap）
    lows = [compute_backoff_delay(policy, i, rand=lambda: 0.0) for i in range(5)]
    highs = [compute_backoff_delay(policy, i, rand=lambda: 1.0) for i in range(5)]
    mids = [compute_backoff_delay(policy, i, rand=lambda: 0.5) for i in range(5)]

    # cap 依次为 1, 2, 4, 5, 5（在 max_delay_seconds=5.0 处封顶）
    assert lows == [0.5, 1.0, 2.0, 2.5, 2.5]
    assert highs == [1.0, 2.0, 4.0, 5.0, 5.0]
    assert mids == [0.75, 1.5, 3.0, 3.75, 3.75]
    # 超过 max_retries 返回 None
    assert compute_backoff_delay(policy, 5, rand=lambda: 0.5) is None


# ---------------------------------------------------------------- 坑 4：流式中断重试与防重


@pytest.mark.asyncio
async def test_stream_failure_before_first_delta_is_retried_transparently() -> None:
    """流式请求在还没产出任何增量前失败（429/503/超时/空流断开）：
    用户屏幕上一个字还没出现，可以完全透明地重试。
    """
    provider = ScriptedModel(
        [
            # 第 1 次：连首块都没收到就断流
            (ProviderStreamError("首块前断开"),),
            # 第 2 次：HTTP 503
            classify_http_error(503, "unavailable"),
            # 第 3 次：成功流式返回
            (
                StreamTextDelta(text="你好"),
                StreamCompleted(response=_reply("你好")),
            ),
        ]
    )
    retryer, clock = _deterministic_retryer(RetryPolicy(max_retries=3, base_delay_seconds=0.5))
    agent = Agent(name="a", provider=provider, retryer=retryer)

    events: list[Event] = [e async for e in run_stream(agent, "hi")]

    retrying_events = [e for e in events if isinstance(e, ModelRetrying)]
    assert len(retrying_events) == 2
    assert [(e.attempt, e.reset_partial) for e in retrying_events] == [(1, False), (2, False)]
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["你好"]
    assert clock.sleeps == [0.5, 1.0]
    finished = events[-1]
    assert isinstance(finished, RunFinished)
    assert finished.stop_reason is StopReason.COMPLETED
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_mid_stream_failure_not_retried_by_default_avoids_duplicate_output() -> None:
    """坑：流式响应已经输出了一半文字才断线。

    不处理会怎样：如果静默重试，模型重新从头生成一遍回复，界面会把旧半截和新回复拼在一起，
    用户看到重复混乱的内容。
    正确做法：默认（retry_mid_stream=False）绝不自动重试，优雅返回 StopReason.ERROR，
    且半截内容绝不写入消息历史（守住 I2、I3）。
    """
    provider = ScriptedModel(
        [
            (
                StreamTextDelta(text="今天天气真"),
                ProviderStreamError("读流中途断线"),
            ),
        ]
    )
    retryer, clock = _deterministic_retryer(RetryPolicy(max_retries=3))
    agent = Agent(name="a", provider=provider, retryer=retryer)
    state = RunState()

    events: list[Event] = [e async for e in run_stream(agent, "天气怎么样", state=state)]

    assert [e for e in events if isinstance(e, ModelRetrying)] == []
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["今天天气真"]
    finished = events[-1]
    assert isinstance(finished, RunFinished)
    assert finished.stop_reason is StopReason.ERROR
    assert finished.error_category == ErrorCategory.STREAM_INTERRUPTED.value
    assert provider.call_count == 1
    assert clock.sleeps == []
    # 历史、轮数、用量保持原样，半截内容不入历史
    assert state.messages == [UserMessage(content="天气怎么样")]
    assert state.turn == 0
    assert state.usage == Usage(input_tokens=0, output_tokens=0)


@pytest.mark.asyncio
async def test_mid_stream_retry_emits_reset_partial_when_opted_in() -> None:
    """当 UI 显式支持清屏回退并开启 retry_mid_stream=True 时，
    中途断流会先发出 ModelRetrying(reset_partial=True)，再重发并拿到完整回复。
    """
    provider = ScriptedModel(
        [
            (StreamTextDelta(text="旧半截"), ProviderConnectionError("连接重置")),
            (
                StreamTextDelta(text="全新的完整回复"),
                StreamCompleted(response=_reply("全新的完整回复")),
            ),
        ]
    )
    retryer, _ = _deterministic_retryer(
        RetryPolicy(max_retries=2, base_delay_seconds=0.5, retry_mid_stream=True)
    )
    agent = Agent(name="a", provider=provider, retryer=retryer)
    state = RunState()

    # 模拟一个能响应 reset_partial 的终端缓冲
    screen: list[str] = []
    retrying: list[ModelRetrying] = []
    async for event in run_stream(agent, "说句话", state=state):
        if isinstance(event, TextDelta):
            screen.append(event.text)
        elif isinstance(event, ModelRetrying):
            retrying.append(event)
            if event.reset_partial:
                screen.clear()

    assert len(retrying) == 1
    assert retrying[0].reset_partial is True
    # 屏幕上只有新回复，没有旧半截残留；历史里也只有新回复
    assert "".join(screen) == "全新的完整回复"
    assert state.messages[-1] == AssistantMessage(content="全新的完整回复")
    provider.assert_exhausted()


# ---------------------------------------------------------------- 重试耗尽、非流式、取消传播


@pytest.mark.asyncio
async def test_retries_exhausted_returns_error_and_preserves_prior_turn_pairing() -> None:
    """第 1 轮工具调用成功后，第 2 轮连续 503 重试耗尽：
    返回 StopReason.ERROR，且第 1 轮已配对的 ToolCall / ToolResult 完好无损（守住 I2）。
    """

    @function_tool(read_only=True)
    def ping() -> str:
        """检查连通性。"""
        return "pong"

    err = classify_http_error(503, "server down")
    provider = ScriptedModel(
        [
            _reply("", tool_calls=(ToolCall(id="c1", name="ping", arguments="{}"),)),
            err,
            err,
            err,  # 首次 + 2 次重试全部失败
        ]
    )
    retryer, clock = _deterministic_retryer(RetryPolicy(max_retries=2, base_delay_seconds=0.5))
    agent = Agent(name="a", provider=provider, tools=ToolRegistry([ping]), retryer=retryer)

    result = await run(agent, "先 ping 一下")

    assert result.stop_reason is StopReason.ERROR
    assert result.error_category == ErrorCategory.SERVER_ERROR.value
    assert result.turns == 1  # 第 2 轮没成功，不计入完成轮数
    assert clock.sleeps == [0.5, 1.0]
    assert [type(m) for m in result.state.messages] == [UserMessage, AssistantMessage, ToolResult]
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_non_stream_mode_retries_and_emits_retrying_event() -> None:
    """Agent(stream=False) 走同一套重试逻辑，也会产出 ModelRetrying 事件。"""
    provider = ScriptedModel([ProviderTimeoutError("超时"), _reply("非流式成功")])
    retryer, clock = _deterministic_retryer(RetryPolicy(max_retries=2, base_delay_seconds=0.5))
    agent = Agent(name="a", provider=provider, stream=False, retryer=retryer)

    events = [e async for e in run_stream(agent, "hi")]

    assert any(isinstance(e, ModelRetrying) and not e.reset_partial for e in events)
    finished = events[-1]
    assert isinstance(finished, RunFinished)
    assert finished.stop_reason is StopReason.COMPLETED
    assert clock.sleeps == [0.5]


@pytest.mark.asyncio
async def test_retryer_run_complete_direct_usage() -> None:
    """Retryer.run_complete() 可以脱离 Loop 单独使用，并回调 on_retry。"""
    clock = _FakeClock()
    retryer, _ = _deterministic_retryer(
        RetryPolicy(max_retries=2, base_delay_seconds=0.5), clock=clock
    )
    attempts = 0
    notices: list[RetryNotice] = []

    async def flaky() -> ModelResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ProviderConnectionError("临时断连")
        return _reply("ok")

    response = await retryer.run_complete(flaky, on_retry=notices.append)

    assert response.message.content == "ok"
    assert len(notices) == 1
    assert notices[0].attempt == 1
    assert clock.sleeps == [0.5]


@pytest.mark.asyncio
async def test_pitfall_cancelled_during_backoff_sleep_propagates_immediately() -> None:
    """坑：在等待退避睡眠时任务被取消，CancelledError 必须立刻向上传播，绝不能被重试循环吞掉。"""
    entered_sleep = asyncio.Event()

    async def blocking_sleep(seconds: float) -> None:
        entered_sleep.set()
        await asyncio.sleep(seconds)

    retryer = Retryer(
        policy=RetryPolicy(max_retries=3, base_delay_seconds=10.0),
        sleep=blocking_sleep,
        rand=lambda: 1.0,
    )
    provider = ScriptedModel([classify_http_error(503, "busy")])
    agent = Agent(name="a", provider=provider, retryer=retryer)

    # asyncio.create_task：在事件循环里启动协程；本测试负责在下面 cancel 并 await 它。
    task = asyncio.create_task(run(agent, "hi"))
    await entered_sleep.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


# ---------------------------------------------------------------- 坑 5：多 Agent 共享限流（🔗 R02）


@pytest.mark.asyncio
async def test_pitfall_shared_rate_limit_cooldown_pauses_sibling_agents() -> None:
    """坑（🔗 为多 Agent 预留 R02）：多个子 Agent 并发请求同一个 Provider 时，
    如果限流状态写死在单个 Agent 里，Agent A 撞上 429 后，Agent B 毫不知情还在继续发请求。

    正确做法：显式共享同一个 Retryer / RateLimitState。Agent A 收到 429(Retry-After: 5) 后，
    推进共享冷静期，Agent B 发起请求前会自动等到冷静期结束再发送。
    """
    clock = _FakeClock(start=100.0)
    shared_retryer, _ = _deterministic_retryer(
        RetryPolicy(max_retries=2, base_delay_seconds=0.5), clock=clock
    )

    provider_a = ScriptedModel(
        [classify_http_error(429, "limit", {"Retry-After": "5"}), _reply("A")]
    )
    provider_b = ScriptedModel([_reply("B")])
    agent_a = Agent(name="A", provider=provider_a, retryer=shared_retryer)
    agent_b = Agent(name="B", provider=provider_b, retryer=shared_retryer)

    # 先让 A 撞上 429 并进入冷静期（但用事件卡住 A 的退避睡眠，在冷静期内启动 B）
    a_recorded_429 = asyncio.Event()
    release_a = asyncio.Event()
    b_started_at: list[float] = []

    orig_sleep = clock.sleep

    async def coordinated_sleep(seconds: float) -> None:
        if not a_recorded_429.is_set():
            # 这是 A 在 429 后的退避睡眠，此时共享冷静期已经写进 shared_retryer.rate_limit
            a_recorded_429.set()
            await release_a.wait()
        await orig_sleep(seconds)

    shared_retryer._sleep = coordinated_sleep  # pyright: ignore[reportPrivateUsage]
    shared_retryer.rate_limit._sleep = orig_sleep  # pyright: ignore[reportPrivateUsage]

    async def run_b_after_a_429() -> str | None:
        await a_recorded_429.wait()
        # 此时时钟仍在 100.0，共享冷静期到 105.0，B 必须先等够 5 秒才能真正发请求。
        assert shared_retryer.rate_limit.remaining_cooldown() == 5.0
        result_b = await run(agent_b, "任务 B")
        b_started_at.append(clock.now)
        release_a.set()
        return result_b.output_text

    result_a, b_text = await asyncio.gather(run(agent_a, "任务 A"), run_b_after_a_429())

    assert result_a.output_text == "A"
    assert b_text == "B"
    # B 等完共享冷静期后，时钟已推进到 >= 105.0
    assert b_started_at == [105.0]
    provider_a.assert_exhausted()
    provider_b.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_backoff_sleep_releases_concurrency_semaphore() -> None:
    """坑：在持有 asyncio.Semaphore 期间 sleep 等待退避，会把其他本来能跑的并发 Agent 堵死。

    正确做法：退出 rate_limit.acquire() 释放槽位后再睡。
    """
    a_in_backoff = asyncio.Event()
    release_a_backoff = asyncio.Event()
    b_finished_during_a_sleep = False

    clock = _FakeClock()
    rate_limit = RateLimitState(max_concurrency=1, clock=clock, sleep=clock.sleep)

    async def a_sleep(_seconds: float) -> None:
        a_in_backoff.set()
        await release_a_backoff.wait()

    retryer_a = Retryer(
        RetryPolicy(max_retries=1, base_delay_seconds=1.0),
        rate_limit=rate_limit,
        sleep=a_sleep,
        rand=lambda: 1.0,
    )
    retryer_b = Retryer(
        RetryPolicy(max_retries=1),
        rate_limit=rate_limit,
        sleep=clock.sleep,
        rand=lambda: 1.0,
    )

    provider_a = ScriptedModel([classify_http_error(503, "busy"), _reply("A ok")])
    provider_b = ScriptedModel([_reply("B ok")])

    async def run_b_while_a_sleeps() -> str | None:
        nonlocal b_finished_during_a_sleep
        await a_in_backoff.wait()
        # 如果 A 没释放信号量，这里会死锁（用 timeout 兜底防止测试卡住）
        result_b = await asyncio.wait_for(
            run(Agent(name="B", provider=provider_b, retryer=retryer_b), "B"),
            timeout=1.0,
        )
        b_finished_during_a_sleep = True
        release_a_backoff.set()
        return result_b.output_text

    result_a, b_text = await asyncio.gather(
        run(Agent(name="A", provider=provider_a, retryer=retryer_a), "A"),
        run_b_while_a_sleeps(),
    )

    assert b_finished_during_a_sleep is True
    assert result_a.output_text == "A ok"
    assert b_text == "B ok"


def test_separate_rate_limit_states_do_not_interfere() -> None:
    """不变量 I6：限流状态不是全局单例，两个独立 Retryer 的冷静期互不影响。"""
    clock = _FakeClock(start=10.0)
    state_a = RateLimitState(clock=clock)
    state_b = RateLimitState(clock=clock)

    state_a.record_rate_limit(5.0)

    assert state_a.remaining_cooldown() == 5.0
    assert state_b.remaining_cooldown() == 0.0


def test_invalid_retry_policy_and_rate_limit_fail_fast() -> None:
    """非法配置应在构造时立刻报错。"""
    with pytest.raises(ValueError, match="max_retries"):
        RetryPolicy(max_retries=-1)
    with pytest.raises(ValueError, match="max_delay_seconds"):
        RetryPolicy(base_delay_seconds=5.0, max_delay_seconds=1.0)
    with pytest.raises(ValueError, match="max_concurrency"):
        RateLimitState(max_concurrency=0)
    assert ProviderResponseError("bad").retryable is False
