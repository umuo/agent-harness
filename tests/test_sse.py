"""
SSE 解析器的测试。

所属阶段：S04 流式输出
说明：
  - SSEParser 是纯同步、无 I/O 的，直接喂文本测。
  - 重点是"网络在任意位置切块"时结果必须完全一样。
"""

import pytest

from harness.providers.sse import SSEEvent, SSEParser


def _parse_in_chunks(text: str, chunk_size: int) -> list[SSEEvent]:
    """把文本按固定大小切块喂给解析器，模拟网络分块到达。"""
    parser = SSEParser()
    events: list[SSEEvent] = []
    for start in range(0, len(text), chunk_size):
        events.extend(parser.feed(text[start : start + chunk_size]))
    events.extend(parser.flush())
    return events


def test_parses_basic_events() -> None:
    """基本格式：每个事件以空行结束，data 冒号后的一个空格会被去掉。"""
    events = _parse_in_chunks('data: {"a":1}\n\ndata: [DONE]\n\n', chunk_size=10_000)

    assert events == [SSEEvent(data='{"a":1}'), SSEEvent(data="[DONE]")]


def test_pitfall_events_split_at_any_position() -> None:
    """坑：网络分块和事件边界不对齐，可能在一行中间、甚至一个字符后面切开。

    不缓冲就直接按块解析的话，会得到半截 JSON。这里把同一段文本按 1~N 个字符切块，
    每种切法的解析结果都必须完全一样。
    """
    text = (
        'data: {"choices":[{"delta":{"content":"你好"}}]}\n\n'
        ": keep-alive\n\n"
        'data: {"choices":[{"delta":{"content":"世界"}}]}\r\n\r\n'
        "data: [DONE]\n\n"
    )
    expected = [
        SSEEvent(data='{"choices":[{"delta":{"content":"你好"}}]}'),
        SSEEvent(data='{"choices":[{"delta":{"content":"世界"}}]}'),
        SSEEvent(data="[DONE]"),
    ]

    for chunk_size in range(1, len(text) + 1):
        assert _parse_in_chunks(text, chunk_size) == expected, f"切块大小 {chunk_size} 时解析错误"


def test_pitfall_crlf_split_across_chunks() -> None:
    """坑：\\r\\n 被拆在两个块之间，第一块以 \\r 结尾。

    如果看到 \\r 就立刻断定"行结束"，下一块开头的 \\n 会被当成一个空行，
    导致事件被提前派发，或者把一个事件拆成两个。
    """
    parser = SSEParser()

    first = parser.feed("data: line1\r")
    second = parser.feed("\ndata: line2\r\n\r\n")

    assert first == []
    assert second == [SSEEvent(data="line1\nline2")]


def test_pitfall_comment_lines_ignored() -> None:
    """坑：以冒号开头的注释行（服务端心跳保活）不是数据，必须忽略。"""
    events = _parse_in_chunks(": ping\n: OPENROUTER PROCESSING\n\ndata: x\n\n", chunk_size=7)

    assert events == [SSEEvent(data="x")]


def test_multiline_data_joined_with_newline() -> None:
    """一个事件里有多行 data，按标准用 \\n 拼接。"""
    events = _parse_in_chunks("data: 第一行\ndata: 第二行\n\n", chunk_size=3)

    assert events == [SSEEvent(data="第一行\n第二行")]


@pytest.mark.parametrize(
    ("line", "expected"),
    [("data:x", "x"), ("data: x", "x"), ("data:  x", " x"), ("data", "")],
)
def test_pitfall_only_one_leading_space_removed(line: str, expected: str) -> None:
    """坑：只去掉冒号后的第一个空格，多出来的空格属于数据本身；没有冒号时值为空字符串。"""
    events = _parse_in_chunks(f"{line}\n\n", chunk_size=100)

    assert events == [SSEEvent(data=expected)]


def test_event_field_and_empty_dispatch() -> None:
    """event 字段设置事件类型；只有空行、没有 data 时不派发事件。"""
    events = _parse_in_chunks("\n\nevent: ping\n\nevent: delta\ndata: 1\n\n", chunk_size=4)

    assert events == [SSEEvent(data="1", event="delta")]


def test_flush_dispatches_last_event_without_trailing_blank_line() -> None:
    """有的服务端发完最后一个事件后不补空行就断开。flush() 仍要把它派发出来，否则会丢掉 [DONE]。"""
    parser = SSEParser()

    assert parser.feed("data: [DONE]") == []
    assert parser.flush() == [SSEEvent(data="[DONE]")]
