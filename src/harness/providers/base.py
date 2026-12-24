"""
Provider 接口和 Provider 层的异常类型。

所属阶段：S01 统一消息模型 + 第一个 Provider
解决的坑：
  - Loop 直接依赖某一家的适配器：测试时换不成假模型，接第二家时要改 Loop。
  - 厂商返回结构不完整时抛出 KeyError：看不出是哪个字段、哪个厂商出了问题。
设计要点：
  - 接口只有一个方法 complete()：给一份请求，返回一份响应。流式接口留到 S04。
  - 已经有两个实现（OpenAICompatProvider 和测试用的 ScriptedProvider），
    所以这里抽象出接口不算"提前抽象"。
业界参考：
  - OpenAI Agents SDK：Model 接口（get_response / stream_response），各家模型各自实现。
"""

from typing import Protocol

from harness.messages import ModelRequest, ModelResponse


class Provider(Protocol):
    """模型接入的统一接口。

    Protocol 相当于 Java 的 interface，但它是"结构化"的：
    一个类只要有同名、同签名的方法，就被视为实现了这个接口，**不需要写 implements**。
    这叫"结构化子类型"，类似 Go 的接口，pyright 会在静态检查时验证。

    例如 ScriptedProvider[ModelRequest, ModelResponse] 从没声明过实现 Provider，
    但它有签名一致的 complete() 方法，所以可以直接当 Provider 使用。
    """

    async def complete(self, request: ModelRequest) -> ModelResponse:
        """发送一次请求，等待完整响应。

        TODO(S04)：流式输出阶段会增加一个返回增量事件的方法。
        """
        ...


class ProviderError(Exception):
    """Provider 层所有异常的基类。调用方可以只捕获这一种。"""


class ProviderHTTPError(ProviderError):
    """模型 API 返回了 HTTP 错误状态码（4xx / 5xx）。

    TODO(S05)：按状态码区分可重试（429、5xx）和不可重试（400、401、403）。
    """

    def __init__(self, status_code: int, body: str) -> None:
        # 为什么：响应体里通常有厂商给出的具体错误原因，截取一段放进异常信息，排查时不用再抓包。
        #         截断是为了防止错误页面很长时刷屏。
        super().__init__(f"模型 API 返回 HTTP {status_code}：{body[:500]}")
        self.status_code = status_code
        self.body = body


class ProviderResponseError(ProviderError):
    """模型 API 返回的内容无法解析：不是 JSON，或者缺少必需的字段。"""
