"""
完整实现 Provider 接口的脚本化假模型：既能 complete()，也能 stream()。

所属阶段：S04 流式输出
解决的坑：
  - S04 起 Provider 接口多了 stream()，只有 complete() 的 ScriptedProvider 不再满足接口。
  - 需要精确模拟"流到一半断开"：剧本里可以在事件序列中间插入一个异常实例。
设计要点：
  - 继承 ScriptedProvider，复用剧本游标、请求快照、assert_exhausted() 等能力。
  - 剧本的每一步可以是三种东西：
      1. ModelResponse：complete() 直接返回它；stream() 自动拆成增量事件再产出。
      2. 事件元组（StreamEvent 或异常实例组成）：stream() 原样逐个产出，遇到异常就抛出；
         complete() 返回元组里 StreamCompleted 携带的响应。
      3. 异常实例：直接抛出，模拟请求失败。
业界参考：
  - OpenAI Agents SDK：tests/fake_model.py 中的 FakeModel，
    同时实现了 get_response 和 stream_response。
"""

import asyncio
from collections.abc import AsyncGenerator

from harness.messages import ModelRequest, ModelResponse, StreamCompleted, StreamEvent
from harness.providers.streaming import events_from_response
from harness.testing.scripted_provider import ScriptedProvider

# 一段流式剧本：按顺序产出的事件，可以在中间插入异常来模拟断流。
type StreamScript = tuple[StreamEvent | BaseException, ...]


class ScriptedModel(ScriptedProvider[ModelRequest, ModelResponse | StreamScript]):
    """实现了完整 Provider 接口（complete + stream）的假模型。

    用法示例：

        model = ScriptedModel([
            ModelResponse(...),                                   # 普通一步
            (StreamTextDelta(text="你"), ConnectionError("断了")),  # 流到一半断开
        ])
    """

    async def complete(self, request: ModelRequest) -> ModelResponse:
        step = await self._next_step(request)
        if isinstance(step, ModelResponse):
            return step
        for item in step:
            if isinstance(item, BaseException):
                raise item
            if isinstance(item, StreamCompleted):
                return item.response
        raise AssertionError("流式剧本里没有 StreamCompleted，complete() 无法得到完整响应。")

    async def stream(self, request: ModelRequest) -> AsyncGenerator[StreamEvent, None]:
        step = await self._next_step(request)
        items: StreamScript = (
            tuple(events_from_response(step)) if isinstance(step, ModelResponse) else step
        )
        for item in items:
            if isinstance(item, BaseException):
                raise item
            # 并发：每产出一个事件前让出一次执行权，模拟数据一块一块从网络到达。
            await asyncio.sleep(0)
            yield item
