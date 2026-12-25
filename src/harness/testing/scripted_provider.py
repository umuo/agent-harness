"""
脚本化假模型：按预先写好的"剧本"依次返回响应，让测试不需要访问真实 LLM。

所属阶段：S00 工程脚手架
解决的坑：
  - 测试依赖真实 LLM：结果不稳定、要花钱、速度慢、需要联网。
  - 剧本用完了还被调用：如果静默返回 None，错误会在很远的地方才暴露，难以定位。
  - 剧本没用完测试就结束了：Agent 提前退出，测试却显示通过。
  - 记录下来的请求被调用方事后修改：断言时看到的不是"当时"发出去的内容。
设计要点：
  - 剧本是一个列表，每一步要么是"响应"，要么是"异常实例"（遇到异常就抛出，用来模拟 API 报错）。
  - 每次调用都保存一份请求的深拷贝快照，供测试断言。
  - 用泛型支持任意请求/响应类型：S00 时还没有消息模型，S01 之后再具体化。
业界参考：
  - mini-swe-agent：src/minisweagent/models/test_models.py 中的 DeterministicModel，
    用预设的输出列表依次返回。
  - OpenAI Agents SDK：tests/fake_model.py 中的 FakeModel，
    用 set_next_output / add_multiple_turn_outputs 预设每一轮的输出，也可以预设一个异常。
"""

import asyncio
import copy
from collections.abc import Sequence


class ScriptExhaustedError(AssertionError):
    """剧本已经用完，但还在被调用。

    为什么继承 AssertionError：出现这个错误说明"剧本和 Agent 的实际行为对不上"，
    本质上是一次测试断言失败，pytest 会按断言失败的格式展示它。
    """


class ScriptedProvider[RequestT, ResponseT]:
    """按剧本依次返回响应的假模型。

    `class ScriptedProvider[RequestT, ResponseT]` 是 Python 3.12 的泛型语法，
    相当于 Java 的 `class ScriptedProvider<RequestT, ResponseT>`。

    用法示例：

        provider = ScriptedProvider[str, str](["你好", TimeoutError("模拟超时")])
        await provider.complete("第一次请求")   # 返回 "你好"
        await provider.complete("第二次请求")   # 抛出 TimeoutError
        await provider.complete("第三次请求")   # 抛出 ScriptExhaustedError

    S01 起：参见 harness.testing.ScriptedModel，它在本类基础上实现了完整的 Provider 接口
    （S04 起 Provider 还要求 stream() 方法）。这里保留泛型，是为了让 S00 的测试
    和其他需要"按剧本返回"的场景继续可用。
    """

    def __init__(self, script: Sequence[ResponseT | BaseException]) -> None:
        # 为什么：复制成一个新 list，防止调用方事后修改传进来的列表，悄悄改掉剧本。
        self._script: list[ResponseT | BaseException] = list(script)
        self._cursor = 0
        # 每次调用 complete() 时收到的请求快照，测试可以直接断言它。
        self.requests: list[RequestT] = []

    async def complete(self, request: RequestT) -> ResponseT:
        """模拟一次 LLM 调用：记录请求，然后返回剧本的下一步。

        `async def` 定义的是协程函数。Java 类比：相当于一个返回 CompletableFuture 的方法，
        但有一点不同：调用 `provider.complete(x)` 时函数体**不会立即执行**，
        只有被 `await`（或者交给 asyncio.create_task）时才会真正运行。
        """
        return await self._next_step(request)

    async def _next_step(self, request: RequestT) -> ResponseT:
        """记录请求快照，取出剧本的下一步；如果这一步是异常就抛出。

        拆成单独的方法，是为了让子类 ScriptedModel 的 complete() 和 stream() 复用同一套逻辑。
        """
        # 坑：必须深拷贝。调用方（后面的 Agent Loop）通常会继续往同一个消息列表里追加内容，
        #     如果只保存引用，测试断言时看到的是被改过之后的列表。
        #     Java 里同样存在这个问题：List 作为参数传的是引用。
        self.requests.append(copy.deepcopy(request))

        if self._cursor >= len(self._script):
            # 坑：剧本用完时必须大声报错，而不是返回 None。
            #     返回 None 的话，错误会在调用方很远的地方才以 AttributeError 等形式出现。
            raise ScriptExhaustedError(
                f"剧本只有 {len(self._script)} 步，却被调用了第 {self._cursor + 1} 次。"
                "Agent 可能多跑了一轮，或者剧本少写了一步。"
            )

        step = self._script[self._cursor]
        self._cursor += 1

        # asyncio.sleep(0)：主动让出一次执行权，让其他协程有机会运行。
        # Java 类比：近似 Thread.yield()，但让出的是当前协程，不涉及线程切换。
        # 为什么：真实的网络请求在 await 时一定会挂起，假模型也挂起一次，行为才更接近真实情况，
        #         后面阶段的并发问题也才有机会在测试里暴露出来。
        # 并发：在这个 await 点，当前协程可能被取消（抛出 CancelledError），
        #       这里不捕获，让它直接向上传播。
        # TODO(S07)：中断与取消阶段会在这里加入可配置的延迟，用来测试"请求进行中被取消"。
        await asyncio.sleep(0)

        if isinstance(step, BaseException):
            raise step
        return step

    @property
    def call_count(self) -> int:
        """complete() 被调用的总次数（包括抛出异常的那些次）。"""
        return len(self.requests)

    def assert_exhausted(self) -> None:
        """断言剧本已经全部用完。建议在每个使用假模型的测试结尾调用。

        坑：没有这一步的话，Agent 提前结束（例如少跑了一轮工具调用）时测试也可能通过。
        """
        remaining = len(self._script) - self._cursor
        if remaining > 0:
            raise AssertionError(
                f"剧本还剩 {remaining} 步没有用到（共 {len(self._script)} 步）。"
                "Agent 可能提前结束了。"
            )
