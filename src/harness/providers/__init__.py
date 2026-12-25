"""
Provider（模型接入）层：把内部消息模型翻译成各家模型 API 的格式，再把响应翻译回来。

所属阶段：S01 统一消息模型 + 第一个 Provider
设计要点：
  - Loop 只依赖 base.Provider 接口，不依赖任何具体的适配器（见 ARCHITECTURE 第 4 节）。
"""

from harness.providers.base import (
    ContextLengthError,
    ErrorCategory,
    Provider,
    ProviderConnectionError,
    ProviderError,
    ProviderHTTPError,
    ProviderResponseError,
    ProviderStreamError,
    ProviderTimeoutError,
    classify_http_error,
    parse_retry_after,
)
from harness.providers.openai_compat import OpenAICompatProvider

__all__ = [
    "ContextLengthError",
    "ErrorCategory",
    "OpenAICompatProvider",
    "Provider",
    "ProviderConnectionError",
    "ProviderError",
    "ProviderHTTPError",
    "ProviderResponseError",
    "ProviderStreamError",
    "ProviderTimeoutError",
    "classify_http_error",
    "parse_retry_after",
]
