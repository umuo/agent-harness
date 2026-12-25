"""
ScriptedProvider / ScriptedModel（脚本化假模型）的测试。

所属阶段：S00 工程脚手架（S04 增加 ScriptedModel）
说明：
  - 异步测试函数用 `async def` 定义，并标注 `@pytest.mark.asyncio`。
    pytest-asyncio 插件会为每个测试创建一个事件循环（event loop）并在里面运行它。
    Java 类比：事件循环近似一个单线程的 Executor，所有协程都在这一个线程上轮流执行。
"""

import pytest

import harness
from harness.messages import (
    AssistantMessage,
    FinishReason,
    ModelRequest,
    ModelResponse,
    StreamCompleted,
    StreamEvent,
    StreamTextDelta,
    StreamToolCallDelta,
    ToolCall,
    UserMessage,
)
from harness.providers import Provider
from harness.testing import ScriptedModel, ScriptedProvider, ScriptExhaustedError

_REQUEST = ModelRequest(messages=(UserMessage(content="hi"),))


def test_package_importable() -> None:
    """冒烟测试：包能被正常导入，说明 src layout 和构建配置是对的。"""
    assert harness.__version__ == "0.0.1"


@pytest.mark.asyncio
async def test_returns_responses_in_script_order() -> None:
    """按剧本顺序依次返回响应，并记录收到的每一个请求。"""
    provider = ScriptedProvider[str, str](["第一句", "第二句"])

    assert await provider.complete("请求 1") == "第一句"
    assert await provider.complete("请求 2") == "第二句"

    assert provider.requests == ["请求 1", "请求 2"]
    assert provider.call_count == 2
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_scripted_exception_is_raised() -> None:
    """剧本里放一个异常实例，调用到这一步时就抛出它，用来模拟 API 报错。

    后续阶段（S05 重试、S07 中断）都靠这个能力构造错误场景。
    """
    provider = ScriptedProvider[str, str]([TimeoutError("模拟超时"), "重试成功"])

    with pytest.raises(TimeoutError, match="模拟超时"):
        await provider.complete("第一次")
    assert await provider.complete("第二次") == "重试成功"
    provider.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_script_exhausted_raises_clear_error() -> None:
    """坑：剧本用完后还被调用。

    如果静默返回 None，调用方会在很远的地方才以 AttributeError 之类的形式出错，很难定位。
    正确做法：立刻抛出 ScriptExhaustedError，并说明剧本有几步、这是第几次调用。
    """
    provider = ScriptedProvider[str, str](["唯一一句"])
    await provider.complete("第一次")

    with pytest.raises(ScriptExhaustedError, match="剧本只有 1 步，却被调用了第 2 次"):
        await provider.complete("第二次")


@pytest.mark.asyncio
async def test_pitfall_unused_script_steps_are_detected() -> None:
    """坑：剧本没用完，测试就结束了。

    例如剧本写了"调用工具 → 最终回答"两步，但 Agent 有 bug，第一步之后就退出了。
    不检查的话测试照样通过。assert_exhausted() 会把这种情况揪出来。
    """
    provider = ScriptedProvider[str, str](["调用工具", "最终回答"])
    await provider.complete("只调用了一次")

    with pytest.raises(AssertionError, match="剧本还剩 1 步没有用到"):
        provider.assert_exhausted()


@pytest.mark.asyncio
async def test_pitfall_recorded_request_not_affected_by_later_mutation() -> None:
    """坑：调用方事后修改了请求对象，记录下来的请求跟着变了。

    Agent Loop 通常会复用同一个消息列表，每轮往里追加消息。
    如果假模型只保存引用，测试断言"第 1 次请求发了什么"时，看到的是追加之后的列表。
    正确做法：保存请求的深拷贝快照。
    """
    provider = ScriptedProvider[list[str], str](["好的"])
    messages = ["用户：你好"]

    await provider.complete(messages)
    messages.append("助手：好的")  # 模拟 Agent Loop 在请求之后继续追加消息

    assert provider.requests[0] == ["用户：你好"]


@pytest.mark.asyncio
async def test_pitfall_caller_mutating_script_list_does_not_change_script() -> None:
    """坑：创建假模型之后，调用方修改了传进来的剧本列表，剧本被悄悄改掉了。"""
    script = ["原始响应"]
    provider = ScriptedProvider[str, str](script)
    script[0] = "被篡改的响应"

    assert await provider.complete("请求") == "原始响应"


# ---------------------------------------------------------------- S01 / S04：接入 Provider 接口


@pytest.mark.asyncio
async def test_scripted_model_can_be_used_as_provider() -> None:
    """ScriptedModel 可以直接当 Provider 使用。

    Provider 是 Protocol（结构化接口），ScriptedModel 没有声明"实现"它，
    但 complete() 和 stream() 的签名一致，所以下面这行赋值能通过 pyright 的类型检查。
    S04 起 Provider 多了 stream()，只有 complete() 的泛型 ScriptedProvider 就不再满足接口了。
    """
    response = ModelResponse(
        message=AssistantMessage(content="你好"), finish_reason=FinishReason.STOP
    )
    provider: Provider = ScriptedModel([response])

    result = await provider.complete(_REQUEST)

    assert result == response


@pytest.mark.asyncio
async def test_scripted_model_stream_synthesizes_events_from_response() -> None:
    """剧本里是完整响应时，stream() 会自动拆成：文字 → 每个工具调用一个碎片 → StreamCompleted。"""
    response = ModelResponse(
        message=AssistantMessage(
            content="我查一下",
            tool_calls=(ToolCall(id="c1", name="search", arguments='{"q":"x"}'),),
        ),
        finish_reason=FinishReason.TOOL_CALLS,
    )
    model = ScriptedModel([response])

    events: list[StreamEvent] = [e async for e in model.stream(_REQUEST)]

    assert events == [
        StreamTextDelta(text="我查一下"),
        StreamToolCallDelta(index=0, id="c1", name="search", arguments='{"q":"x"}'),
        StreamCompleted(response=response),
    ]
    model.assert_exhausted()


@pytest.mark.asyncio
async def test_scripted_model_stream_script_can_fail_midway() -> None:
    """流式剧本里可以在事件中间插入异常，精确模拟"流到一半断开"。"""
    model = ScriptedModel([(StreamTextDelta(text="前半句"), ConnectionError("断开"))])

    received: list[StreamEvent] = []
    with pytest.raises(ConnectionError, match="断开"):
        async for event in model.stream(_REQUEST):
            received.append(event)

    assert received == [StreamTextDelta(text="前半句")]


@pytest.mark.asyncio
async def test_scripted_model_complete_accepts_stream_script() -> None:
    """剧本里是流式事件元组时，complete() 返回其中 StreamCompleted 携带的完整响应。"""
    response = ModelResponse(
        message=AssistantMessage(content="完整"), finish_reason=FinishReason.STOP
    )
    model = ScriptedModel([(StreamTextDelta(text="完整"), StreamCompleted(response=response))])

    assert await model.complete(_REQUEST) == response
