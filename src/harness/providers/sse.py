"""
手写的 SSE（Server-Sent Events）解析器：把一块块到达的文本，切成一个个完整的事件。

所属阶段：S04 流式输出
解决的坑：
  - 网络分块和事件边界不对齐：一个事件可能被拆进好几个网络块，一个网络块也可能包含好几个事件，
    甚至在一行的中间被切开。必须先缓冲、凑出完整的行，再按空行切出完整事件。
  - 行尾符有三种：\\r\\n、\\n、\\r。更阴险的是 \\r\\n 可能正好被拆在两个块之间，
    第一块以 \\r 结尾时，不能立刻断定行结束了，要等下一块再看是不是 \\n。
  - 以冒号开头的注释行（心跳保活，如 ": keep-alive"）必须忽略，不能当成数据。
  - 一个事件可以有多行 data，要用 \\n 拼起来；冒号后面的第一个空格要去掉，但只去掉一个。
设计要点：
  - 只做 SSE 协议本身，不认识 OpenAI 或任何厂商，所以 S10 接 Anthropic 时可以直接复用。
  - 纯同步、无 I/O，喂文本进去、拿事件出来，测试时可以按任意位置切块。
  - 不负责字节解码：SSE 规定必须是 UTF-8，解码交给调用方的增量解码器（见 openai_compat.py）。
业界参考：
  - WHATWG HTML 标准中的 "Server-sent events" 一节（event stream 的解析规则）。
  - httpx-sse 库：同样基于 httpx 的 SSE 解析实现（本项目只作对照阅读，不引入依赖）。
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SSEEvent:
    """一个完整的 SSE 事件。"""

    data: str
    """事件数据；多行 data 已用 \\n 拼接。"""
    event: str = "message"
    """事件类型；没有 event 字段时按标准默认为 "message"。"""


@dataclass
class SSEParser:
    """增量式 SSE 解析器。用法：每收到一块文本就 feed()，流结束时调用一次 flush()。"""

    _buffer: str = ""
    """还没凑成完整一行的文本。"""
    _data_lines: list[str] = field(default_factory=list)
    """当前事件已经收到的 data 行。"""
    _event_type: str = ""

    def feed(self, text: str) -> list[SSEEvent]:
        """喂入一块新文本，返回这块文本里凑齐的所有完整事件（可能是 0 个或多个）。"""
        self._buffer += text
        events: list[SSEEvent] = []
        while (line := self._next_line(at_eof=False)) is not None:
            event = self._process_line(line)
            if event is not None:
                events.append(event)
        return events

    def flush(self) -> list[SSEEvent]:
        """流结束时调用：处理缓冲区里剩下的最后一行，并派发还没遇到空行的事件。

        取舍：标准规定流结束时未完成的事件应当丢弃。但有些服务端发完最后一个事件后
              不再补一个空行就直接断开，丢弃会导致最后一块数据（如 [DONE]）丢失。
              这里选择派发它；如果它其实是被截断的半截数据，上层解析 JSON 时会报错暴露问题。
        """
        events: list[SSEEvent] = []
        while (line := self._next_line(at_eof=True)) is not None:
            event = self._process_line(line)
            if event is not None:
                events.append(event)
        event = self._dispatch()
        if event is not None:
            events.append(event)
        return events

    def _next_line(self, *, at_eof: bool) -> str | None:
        """从缓冲区取出下一行（不含行尾符）；凑不齐一整行时返回 None。"""
        buffer = self._buffer
        if not buffer:
            return None
        cr = buffer.find("\r")
        lf = buffer.find("\n")

        if cr == -1 and lf == -1:
            if at_eof:
                # 流结束了，缓冲里剩下的就是最后一行（没有行尾符）。
                self._buffer = ""
                return buffer
            return None

        if lf != -1 and (cr == -1 or lf < cr):
            self._buffer = buffer[lf + 1 :]
            return buffer[:lf]

        # 走到这里说明先遇到的是 \r。
        if cr == len(buffer) - 1 and not at_eof:
            # 坑：\r 正好是这一块的最后一个字符，它可能是被拆开的 \r\n 的前半截。
            #     现在断定"行结束"的话，下一块开头的 \n 会被误当成一个空行，提前派发事件。
            return None
        end = cr + 2 if buffer[cr + 1 : cr + 2] == "\n" else cr + 1
        self._buffer = buffer[end:]
        return buffer[:cr]

    def _process_line(self, line: str) -> SSEEvent | None:
        """按 SSE 规则处理一行；遇到空行时派发当前事件。"""
        if line == "":
            return self._dispatch()
        if line.startswith(":"):
            # 坑：以冒号开头的是注释行，服务端常用它做心跳保活，必须忽略。
            return None

        # 没有冒号时，整行都是字段名，值为空字符串（标准规定）。
        name, _, value = line.partition(":")
        if value.startswith(" "):
            # 坑：只去掉冒号后的第一个空格。"data:  x" 的值是 " x"，不是 "x"。
            value = value[1:]

        if name == "data":
            self._data_lines.append(value)
        elif name == "event":
            self._event_type = value
        # 取舍：id 和 retry 字段用于浏览器自动重连，本项目用不上，和未知字段一样忽略。
        return None

    def _dispatch(self) -> SSEEvent | None:
        """把当前收集到的字段组装成一个事件，并重置状态。没有 data 时不派发。"""
        if not self._data_lines:
            self._event_type = ""
            return None
        event = SSEEvent(data="\n".join(self._data_lines), event=self._event_type or "message")
        self._data_lines = []
        self._event_type = ""
        return event
