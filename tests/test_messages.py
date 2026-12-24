"""
内部消息模型的测试。

所属阶段：S01 统一消息模型 + 第一个 Provider
"""

import pytest
from pydantic import TypeAdapter, ValidationError

from harness.messages import (
    AssistantMessage,
    Message,
    SystemMessage,
    ToolCall,
    ToolResult,
    UserMessage,
)

# TypeAdapter 让 pydantic 能校验和反序列化"联合类型"这种不是 BaseModel 子类的类型。
_MESSAGE_LIST = TypeAdapter(list[Message])


def test_pitfall_messages_are_immutable() -> None:
    """坑：消息被事后修改，对话历史不再可信（不变量 I3）。

    例如某段代码"顺手"改了历史里某条消息的内容，持久化和回放的结果就和实际发生的对不上。
    所有消息都是 frozen 的，修改字段会直接报错。
    """
    message = UserMessage(content="原始内容")

    with pytest.raises(ValidationError):
        message.content = "被篡改"  # type: ignore[misc]


def test_pitfall_tool_calls_cannot_be_appended() -> None:
    """坑：frozen 只是浅不可变，如果 tool_calls 是 list，照样能被 append。

    所以集合字段用 tuple。tuple 没有 append 方法，从根上杜绝修改。
    """
    message = AssistantMessage(tool_calls=(ToolCall(id="c1", name="t", arguments="{}"),))

    assert isinstance(message.tool_calls, tuple)
    assert not hasattr(message.tool_calls, "append")


def test_pitfall_deserialize_restores_correct_message_types() -> None:
    """坑：把消息历史存成 JSON 再读回来，分不清每条是什么类型。

    靠 role 字段作为鉴别器，pydantic 会还原成正确的类。S22 会话持久化依赖这一点。
    """
    history: list[Message] = [
        SystemMessage(content="你是助手"),
        UserMessage(content="现在几点"),
        AssistantMessage(tool_calls=(ToolCall(id="c1", name="now", arguments="{}"),)),
        ToolResult(tool_call_id="c1", content="15:00"),
        AssistantMessage(content="现在是下午三点"),
    ]

    restored = _MESSAGE_LIST.validate_json(_MESSAGE_LIST.dump_json(history))

    assert restored == history
    assert [type(m) for m in restored] == [
        SystemMessage,
        UserMessage,
        AssistantMessage,
        ToolResult,
        AssistantMessage,
    ]


def test_tool_call_arguments_kept_as_raw_string_even_if_invalid_json() -> None:
    """ToolCall.arguments 原样保存，即使不是合法 JSON 也不在这里报错。

    为什么：不合法的参数要在 S03 作为错误回传给模型，让它自己改正。
    """
    call = ToolCall(id="c1", name="search", arguments='{"query": "没写完')

    assert call.arguments == '{"query": "没写完'
