"""
Provider 接口和 Provider 层的异常类型。

所属阶段：S01 统一消息模型 + 第一个 Provider（S04 增加流式接口）
解决的坑：
  - Loop 直接依赖某一家的适配器：测试时换不成假模型，接第二家时要改 Loop。
  - 厂商返回结构不完整时抛出 KeyError：看不出是哪个字段、哪个厂商出了问题。
  - 流在中途断开时，把半截回复当成完整回复交给上层（S04）。
设计要点：
  - 接口有两个方法：complete() 等完整响应；stream() 边收边产出增量事件，最后产出 StreamCompleted。
  - 已经有两个实现（OpenAICompatProvider 和测试用的 ScriptedModel），
    所以这里抽象出接口不算"提前抽象"。
业界参考：
  - OpenAI Agents SDK：Model 接口（get_response / stream_response），各家模型各自实现。
"""

from collections.abc import AsyncGenerator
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


class ProviderStreamError(ProviderError):
    """流式响应在中途断开：既没有收到结束标记，也没有收到结束原因。

    为什么单独一类：这种情况下已经收到的内容是"半截"的，绝不能当成完整回复使用。
    TODO(S05)：流式中途失败能否重试、重试后如何避免用户看到重复内容，在 S05 处理。
    """
