"""
Provider 接口、错误分类与 HTTP 错误/Retry-After 解析。

所属阶段：S01 统一消息模型 + 第一个 Provider（S04 增加流式接口，S05 完善错误分类）
解决的坑：
  - Loop 直接依赖某一家的适配器：测试时换不成假模型，接第二家时要改 Loop。
  - 厂商返回结构不完整时抛出 KeyError：看不出是哪个字段、哪个厂商出了问题。
  - 流在中途断开时，把半截回复当成完整回复交给上层（S04）。
  - （S05）把 401/400 和 429/503 混为一谈：盲目重试鉴权错误白白浪费时间，
    或者遇到临时限流直接让整轮任务失败。
  - （S05）上下文超长（context length exceeded）也返回 HTTP 400，
    必须单独识别出来，不能直接重试，留给 S11 裁剪上下文后兜底。
  - （S05）服务端返回的 Retry-After 可能是秒数、小数、HTTP-date、retry-after-ms，
    甚至可能是格式错乱的脏值，解析时绝不能崩溃。
  - （S05）httpx 超时和连接异常直接裸抛到上层，导致上层被迫认识 httpx。
设计要点：
  - 接口有两个方法：complete() 等完整响应；stream() 边收边产出增量事件，最后产出 StreamCompleted。
  - 所有 Provider 层异常统一继承 ProviderError，并携带 ErrorCategory 和 retryable 标记。
  - ContextLengthError 继承 ProviderHTTPError：既保留 status_code/body，又能被精确捕获。
  - parse_retry_after() 和 classify_http_error() 写成纯函数，OpenAI 和未来的 Anthropic 适配器共用。
业界参考：
  - OpenAI 官方 Python SDK：按状态码区分可重试（408/429/5xx）和不可重试，优先读取 retry-after-ms。
  - Anthropic 官方 SDK：识别 529（Overloaded）为可重试服务端过载。
"""

import json
import math
from collections.abc import AsyncGenerator, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Protocol

from harness.messages import ModelRequest, ModelResponse, StreamEvent


class Provider(Protocol):
    """模型接入的统一接口。

    Protocol 相当于 Java 的 interface，但它是"结构化"的：
    一个类只要有同名、同签名的方法，就被视为实现了这个接口，**不需要写 implements**。
    这叫"结构化子类型"，类似 Go 的接口，pyright 会在静态检查时验证。
    """

    async def complete(self, request: ModelRequest) -> ModelResponse:
        """发送一次请求，等待完整响应。"""
        ...

    def stream(self, request: ModelRequest) -> AsyncGenerator[StreamEvent, None]:
        """发送一次请求，边接收边产出增量事件；最后一个事件必须是 StreamCompleted。

        坑 1：这里写的是 `def` 而不是 `async def`。
              实现方用 `async def ... yield` 写成异步生成器，
              调用它会**直接返回**一个异步生成器对象，
              而不是返回一个需要 await 的协程。如果接口写成 `async def`，
              pyright 会认为它返回"一个要 await 才能拿到迭代器的协程"，和实现对不上。
        坑 2：返回类型写 AsyncGenerator 而不是 AsyncIterator。
              只有 AsyncGenerator 带 aclose() 方法，调用方才能用 contextlib.aclosing()
              保证提前退出时 HTTP 连接被及时关闭（见 loop.py）。
        """
        ...


class ErrorCategory(StrEnum):
    """Provider 层错误的分类，决定重试器该立刻放弃、退避重试，还是交由上下文裁剪兜底。"""

    RATE_LIMIT = "rate_limit"
    """429 限流：可重试，且触发共享冷静期。"""
    SERVER_ERROR = "server_error"
    """5xx 服务端故障（含 500/502/503/504/529）：可重试。"""
    TIMEOUT = "timeout"
    """网络超时或 HTTP 408：可重试。"""
    CONNECTION = "connection"
    """连接失败、连接被重置或协议中断：可重试。"""
    STREAM_INTERRUPTED = "stream_interrupted"
    """流式响应中途断开：仅在允许重试的时机（默认仅首块前）可重试。"""
    AUTH = "auth"
    """401 / 403 鉴权或权限错误：不可重试。"""
    CONTEXT_LENGTH = "context_length"
    """输入超出模型上下文窗口：不可直接重试，需交由 S11 裁剪或 S12 压缩处理。"""
    INVALID_REQUEST = "invalid_request"
    """其他 4xx 客户端请求错误（参数、消息顺序、模型不存在等）：不可重试。"""
    BAD_RESPONSE = "bad_response"
    """响应无法解析或流内返回错误块：不可重试。"""


# ---------------------------------------------------------------- 异常层次


class ProviderError(Exception):
    """Provider 层所有异常的基类。调用方可以只捕获这一种。"""

    category: ErrorCategory = ErrorCategory.BAD_RESPONSE
    retryable: bool = False
    retry_after: float | None = None


class ProviderHTTPError(ProviderError):
    """模型 API 返回了 HTTP 错误状态码（4xx / 5xx）。"""

    def __init__(
        self,
        status_code: int,
        body: str,
        *,
        retry_after: float | None = None,
        category: ErrorCategory | None = None,
        retryable: bool | None = None,
    ) -> None:
        # 为什么：响应体里通常有厂商给出的具体错误原因，截取一段放进异常信息，排查时不用再抓包。
        #         截断是为了防止错误页面很长时刷屏。
        super().__init__(f"模型 API 返回 HTTP {status_code}：{body[:500]}")
        self.status_code = status_code
        self.body = body
        self.retry_after = retry_after

        inferred_category, inferred_retryable = _classify_status_code(status_code)
        self.category = category if category is not None else inferred_category
        self.retryable = retryable if retryable is not None else inferred_retryable


class ContextLengthError(ProviderHTTPError):
    """输入超出了模型的上下文长度限制。

    为什么单独拆成子类：它在线上协议里通常也是 HTTP 400（或 413），
    原样重试只会再次失败，但和普通 400 不同——S11 裁剪历史或 S12 压缩后就能恢复。
    继承自 ProviderHTTPError，保留 status_code 和 body，且兼容 `except ProviderHTTPError`。
    """

    def __init__(self, status_code: int, body: str) -> None:
        super().__init__(
            status_code,
            body,
            category=ErrorCategory.CONTEXT_LENGTH,
            retryable=False,
        )


class ProviderTimeoutError(ProviderError):
    """请求或读取响应超时（包装 httpx.TimeoutException，不把 httpx 暴露给上层）。"""

    category = ErrorCategory.TIMEOUT
    retryable = True


class ProviderConnectionError(ProviderError):
    """底层网络连接失败或中断（DNS、建连失败、连接被重置、远端协议错误）。"""

    category = ErrorCategory.CONNECTION
    retryable = True


class ProviderResponseError(ProviderError):
    """模型 API 返回的内容无法解析：不是 JSON，或者缺少必需的字段。"""

    category = ErrorCategory.BAD_RESPONSE
    retryable = False


class ProviderStreamError(ProviderError):
    """流式响应在中途断开：既没有收到结束标记，也没有收到结束原因。

    为什么单独一类：这种情况下已经收到的内容是"半截"的，绝不能当成完整回复使用。
    是否重试取决于当时是否已经向调用方输出过增量（见 retry.py）。
    """

    category = ErrorCategory.STREAM_INTERRUPTED
    retryable = True


# ---------------------------------------------------------------- HTTP 错误与 Retry-After 解析


def _classify_status_code(status_code: int) -> tuple[ErrorCategory, bool]:
    """按 HTTP 状态码给出默认错误分类与是否可重试。"""
    if status_code == 429:
        return ErrorCategory.RATE_LIMIT, True
    if status_code == 408:
        return ErrorCategory.TIMEOUT, True
    if 500 <= status_code < 600:
        # 包含常见的 500/502/503/504 以及 Anthropic 过载码 529。
        return ErrorCategory.SERVER_ERROR, True
    if status_code in (401, 403):
        return ErrorCategory.AUTH, False
    return ErrorCategory.INVALID_REQUEST, False


# 各家模型 API 返回上下文超长时常见的错误码和关键词（统一按小写匹配）。
_CONTEXT_LENGTH_CODES = frozenset({"context_length_exceeded", "string_above_max_length"})
_CONTEXT_LENGTH_PHRASES = (
    "context_length_exceeded",
    "maximum context length",
    "prompt is too long",
    "too many tokens",
    "input is too long",
    "exceeds the context window",
    "token limit exceeded",
)


def is_context_length_error(status_code: int, body: str) -> bool:
    """判断一次 HTTP 错误是否属于"上下文超长"。

    坑：不同厂商表达上下文超长的方式不统一：
      - OpenAI 返回 400 + error.code="context_length_exceeded"
      - 部分兼容厂商没有 error.code，只在 message 里写 "maximum context length"
      - Anthropic 返回 400 + "prompt is too long"
      - 部分网关直接返回 413 Payload Too Large
    """
    if status_code == 413:
        return True
    if status_code != 400:
        return False

    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict):
        error_obj = data.get("error")
        if isinstance(error_obj, dict):
            code = error_obj.get("code")
            if isinstance(code, str) and code.lower() in _CONTEXT_LENGTH_CODES:
                return True

    lowered = body.lower()
    return any(phrase in lowered for phrase in _CONTEXT_LENGTH_PHRASES)


def _parse_non_negative_float(raw: str) -> float | None:
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def parse_retry_after(
    headers: Mapping[str, str] | None, *, now: datetime | None = None
) -> float | None:
    """从 HTTP 响应头解析服务端建议的等待秒数。

    支持三种格式（按优先级）：
      1. `retry-after-ms`：毫秒数（OpenAI / 部分网关提供，精度高于秒）。
      2. `retry-after` 为非负数字（整数或小数秒，如 "3"、"1.5"）。
      3. `retry-after` 为 HTTP-date（RFC 7231，如 "Fri, 25 Dec 2026 10:00:05 GMT"）。

    坑：响应头里出现负数、NaN、乱码或已经过去的时间时，不能抛异常崩溃；
        乱码/非法值返回 None，已过去的时间截断为 0.0。
    """
    if not headers:
        return None

    lowered = {k.lower(): v for k, v in headers.items()}

    raw_ms = lowered.get("retry-after-ms")
    if raw_ms is not None:
        ms = _parse_non_negative_float(raw_ms)
        if ms is not None:
            return ms / 1000.0

    raw = lowered.get("retry-after")
    if raw is None:
        return None

    seconds = _parse_non_negative_float(raw)
    if seconds is not None:
        return seconds

    try:
        target = parsedate_to_datetime(raw.strip())
    except (TypeError, ValueError):
        return None

    if target.tzinfo is None:
        target = target.replace(tzinfo=UTC)
    current = now if now is not None else datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return max(0.0, (target - current).total_seconds())


def classify_http_error(
    status_code: int,
    body: str,
    headers: Mapping[str, str] | None = None,
    *,
    now: datetime | None = None,
) -> ProviderHTTPError:
    """把 HTTP 错误响应转成精确分类的 ProviderHTTPError（或其子类 ContextLengthError）。"""
    if is_context_length_error(status_code, body):
        return ContextLengthError(status_code, body)
    retry_after = parse_retry_after(headers, now=now)
    return ProviderHTTPError(status_code, body, retry_after=retry_after)
