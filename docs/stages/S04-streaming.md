# S04：流式输出

> 所属：Phase 1 最小闭环　｜　难度：★★　｜　状态：✅ 已完成（达成里程碑 M1）
> 相关代码：`src/harness/providers/sse.py`、`src/harness/providers/streaming.py`、`src/harness/providers/openai_compat.py`、`src/harness/loop.py`、`src/harness/testing/scripted_model.py`
> 相关测试：`tests/test_sse.py`、`tests/test_streaming.py`、`tests/test_loop.py`、`tests/test_scripted_provider.py`
> 演示脚本：`examples/s04_chat.py`（M1 命令行流式对话）

---

## 1. 一句话说清楚

以前是"等模型把整封信写完再一次性寄过来"，现在改成"模型写一个字，我们就收一个字"。难点在于：信是被**撕成碎片、随机切开**寄过来的，我们要把碎片拼回原样；而且中途可能断线，断线时手里那半封信绝不能当成完整的信。

## 2. 要踩的坑

### 坑 1：网络分块和事件边界不对齐

- **是什么**：SSE 流里每个事件以空行结束，但网络每次送来的数据块可能从任意位置切开：一行的中间、一个 JSON 的中间，甚至 `\r\n` 的中间。
- **不处理会怎样**：直接按块解析会得到半截 JSON；把 `\r` 和 `\n` 分开处理会多出一个"空行"，导致事件被提前派发。
- **解法**：手写 `SSEParser`：先缓冲，凑齐完整的行再处理；块末尾是 `\r` 时先不下结论，等下一块。
- **复现测试**：`test_pitfall_events_split_at_any_position`（把同一段文本按 1~N 个字符切块，结果必须完全一样）、`test_pitfall_crlf_split_across_chunks`

### 坑 2：一个中文字符被字节切块拦腰切断

- **是什么**：一个中文字符在 UTF-8 里占 3 个字节，网络块可能正好在第 1、2 个字节之后切开。
- **不处理会怎样**：每块单独 `bytes.decode()` 直接抛 `UnicodeDecodeError`。
- **解法**：用 `codecs.getincrementaldecoder("utf-8")` 增量解码，不完整的尾巴先存着，等下一块到了再拼。SSE 标准规定必须是 UTF-8，所以不看响应头里的 charset。
- **复现测试**：`test_pitfall_utf8_character_split_across_byte_chunks`（每块只有 1 个字节）

### 坑 3：工具调用参数是一段一段到达的半截 JSON

- **是什么**：`{"city": "北京"}` 会被拆成 `{"`、`city`、`"`、`: "`、`北京`、`"`、`}` 好几段到达。`id` 和 `name` 只在第一个碎片里出现。
- **不处理会怎样**：每段单独 `json.loads` 都会失败；多个工具调用的碎片交错到达时，按到达顺序拼接会把两个工具的参数混成一团。
- **解法**：`ResponseAccumulator` 按 `index` 分组累加，流结束后才拼出完整的 `ToolCall`。`id` 和 `name` 只在第一次出现时记录，不做拼接（有的实现每个碎片都重复完整的 name，拼接会得到 `addaddadd`）。
- **复现测试**：`test_pitfall_tool_call_arguments_arrive_as_fragments`、`test_pitfall_interleaved_tool_calls_grouped_by_index`、`test_pitfall_repeated_name_in_every_fragment_not_concatenated`、`test_pitfall_tool_call_missing_id_at_end_raises`

### 坑 4：usage 只在最后一个块里，而且那个块的 choices 是空数组

- **是什么**：流式模式默认不返回 token 用量，必须在请求里加 `stream_options: {"include_usage": true}`。OpenAI 会在 `[DONE]` 之前多发一个 `{"choices": [], "usage": {...}}`。
- **不处理会怎样**：写 `chunk["choices"][0]` 的代码会在最后这个块上 `IndexError`。
- **解法**：遍历 `choices` 而不是取下标；从块的顶层读 `usage`，以最后收到的为准。DeepSeek 的做法又不一样：每个块都带 `"usage": null`，最后一个带 `finish_reason` 的块里直接给出 usage。两种都能处理。
- **复现测试**：`test_pitfall_final_usage_chunk_has_empty_choices`、`test_recorded_deepseek_stream_shape`

### 坑 5：流在中途断开

- **是什么**：连接被重置、代理超时……流在半路就结束了。
- **不处理会怎样**：把已经收到的半截回复当成完整回复交给 Loop，写进消息历史。下一轮模型会看到一句莫名其妙的半截话。
- **解法**：
  - Provider 层：既没收到 `[DONE]` 也没收到 `finish_reason` 时，抛 `ProviderStreamError`；最后一个事件是半截 JSON 时也抛。收到了 `finish_reason` 但没收到 `[DONE]`（例如在 usage 块之前断开），回复已经完整，按正常结束处理。
  - Loop 层：只有拿到 `StreamCompleted` 才算完成一轮。异常时消息历史、轮数、用量都保持原样，已经发给界面的增量文字不进历史（守住 I2、I3）。
- **复现测试**：`test_pitfall_stream_cut_off_midway_raises`、`test_pitfall_truncated_last_event_raises`、`test_finish_reason_without_done_is_accepted`、`test_pitfall_mid_stream_failure_does_not_write_partial_reply_to_history`、`test_pitfall_stream_ends_without_completed_raises`

### 坑 6：调用方 break 之后，HTTP 连接一直挂着

- **是什么**：调用方只看了前几个事件就 `break`。异步生成器在 `break` 之后只是"暂停"在 `yield` 处，并不会结束；它持有的 HTTP 连接要等垃圾回收才释放。
- **更隐蔽的是**：`run_stream → call_model → provider.stream` 是**三层嵌套**的异步生成器。外层被关闭时，内层**不会**自动跟着关闭。
- **解法**：每一层都用 `contextlib.aclosing()` 包住下一层，关闭信号才能一路传到底。对外的文档里也提醒调用方用 `aclosing(run_stream(...))`。Java 类比：try-with-resources，只不过资源是一个正在进行的数据流。
- **复现测试**：`test_pitfall_break_does_not_close_stream_but_aclosing_does`（先演示 break 后流没有关闭，再演示 aclosing 关闭了三层）、`test_pitfall_abandoned_stream_closes_http_connection`

### 坑 7：其他边界

| 坑 | 不处理会怎样 | 解法 | 复现测试 |
|---|---|---|---|
| 流式请求返回 4xx/5xx，响应体还没读 | 访问 `response.text` 抛 `httpx.ResponseNotRead`，看不到错误原因 | 先 `await response.aread()` | `test_pitfall_http_error_body_must_be_read_before_access` |
| HTTP 200 的流里夹带一个 `{"error": ...}` 块 | 错误被当成普通数据忽略，最后报一个莫名其妙的错 | 识别错误块，抛 `ProviderResponseError` | `test_pitfall_error_chunk_inside_200_stream` |
| 厂商或代理忽略 `stream=true`，直接返回完整 JSON | 按 SSE 解析一个 JSON 文本，什么也解析不出来 | 按 `content-type` 判断，降级为非流式解析再拆成流式事件 | `test_pitfall_server_ignores_stream_flag_returns_json` |
| 心跳注释行（如 `: OPENROUTER PROCESSING`） | 被当成数据解析失败 | 冒号开头的行直接忽略 | `test_pitfall_comment_lines_ignored` |
| `data:  x` 有两个空格 | 多去掉一个空格，数据被篡改 | 只去掉冒号后的第一个空格 | `test_pitfall_only_one_leading_space_removed` |

## 3. 业界怎么解决

| 框架 | 做法 | 优点 | 缺点 | 出处 |
|---|---|---|---|---|
| OpenAI 官方 Python SDK | 内置 SSE 解析和流式累加，按 `tool_calls[].index` 合并碎片 | 开箱即用 | 细节全藏在 SDK 里，看不到坑（D003 不在 `src/` 中使用） | 只作对照阅读 |
| httpx-sse | 基于 httpx 的通用 SSE 解析库 | 实现标准、可靠 | 多一个依赖；只解决 SSE 协议这一层 | 只作对照阅读 |
| Vercel AI SDK | 各厂商的流统一翻译成内部的增量事件，再在上层组装 | 上层与厂商无关 | — | 只作对照阅读 |
| 我们 | 四层流水线：增量 UTF-8 解码 → `SSEParser`（协议）→ `apply_openai_chunk`（OpenAI 格式翻译）→ `ResponseAccumulator`（拼装） | 只有第三层是 OpenAI 专用的，S10 接 Anthropic 时 SSE 解析和拼装器可以直接复用 | 自己维护 SSE 解析的边界情况 | `src/harness/providers/` |

## 4. 我们的实现

### 4.1 流式数据的四层流水线

```mermaid
flowchart LR
    NET["网络字节块<br/>（任意位置切开）"] --> DEC["增量 UTF-8 解码<br/>codecs 增量解码器"]
    DEC --> SSE["SSEParser<br/>凑齐行 → 切出事件<br/>（厂商中立）"]
    SSE --> OAI["apply_openai_chunk<br/>OpenAI 块 → 内部增量<br/>（OpenAI 专用）"]
    OAI --> ACC["ResponseAccumulator<br/>按 index 拼装<br/>（厂商中立）"]
    OAI -->|"StreamTextDelta /<br/>StreamToolCallDelta"| OUT["Provider.stream() 产出"]
    ACC -->|"流结束后 build()"| DONE["StreamCompleted<br/>（完整 ModelResponse）"]
    DONE --> OUT
```

### 4.2 事件在三层生成器之间的流动

```mermaid
sequenceDiagram
    participant UI as 调用方（终端界面）
    participant RS as run_stream()
    participant CM as call_model()
    participant P as provider.stream()

    UI->>RS: async for（用 aclosing 包住）
    RS->>CM: async for（aclosing）
    CM->>P: async for（aclosing）
    P-->>CM: StreamTextDelta("你")
    CM-->>RS: StreamTextDelta("你")
    RS-->>UI: TextDelta(turn=1, "你")
    P-->>CM: StreamCompleted(完整响应)
    CM-->>RS: StreamCompleted
    Note over RS: 拿到完整响应才写入历史、累加轮数和用量
    RS-->>UI: AssistantReplied
    UI--xRS: 提前退出（aclose）
    RS--xCM: aclose
    CM--xP: aclose → 关闭 HTTP 连接
```

### 4.3 关键代码导读

1. **`SSEParser`**（`src/harness/providers/sse.py`）：`feed()` 喂文本、拿事件；`flush()` 在流结束时处理残留。核心在 `_next_line()`：块末尾是 `\r` 时返回 `None` 等下一块。
2. **`ResponseAccumulator`**（`src/harness/providers/streaming.py`）：按 `index` 存工具调用碎片的字典；`build()` 时检查每个工具调用都有 `id` 和 `name`。`events_from_response()` 反过来把完整响应拆成流式事件，用于降级和测试替身。
3. **`OpenAICompatProvider.stream()`**（`src/harness/providers/openai_compat.py`）：用 `client.stream()` 而不是 `client.post()`，拿到响应头就开始读；`async with` 保证连接一定被关闭。
4. **`Provider.stream()` 的签名**（`src/harness/providers/base.py`）：接口里写 `def` 而不是 `async def`，返回类型写 `AsyncGenerator` 而不是 `AsyncIterator`。前者让签名和"异步生成器"对上，后者才带 `aclose()` 方法。
5. **Loop 的改动**（`src/harness/loop.py`）：`call_model()` 从"返回响应的协程"变成"产出事件的异步生成器"，非流式模式也只是产出一个 `StreamCompleted`，所以 `run_stream()` 只需处理一种形状。新增 `Agent.stream`（默认 `True`），以及 `TextDelta`、`ToolCallDelta` 两个事件。
6. **`ScriptedModel`**（`src/harness/testing/scripted_model.py`）：S04 起 Provider 接口多了 `stream()`，新增这个完整实现。剧本可以写完整响应（自动拆成流），也可以写事件元组，并在中间插入异常模拟断流。

### 4.4 取舍

| 我们选择了 | 放弃了 | 为什么 |
|---|---|---|
| 手写 SSE 解析 | 用 `httpx` 的 `aiter_lines()` 或引入 httpx-sse | 学习目标就是亲手面对分块、行尾符、注释行这些坑（D003） |
| 增量解码字节，不看响应头 charset | 用 `aiter_text()` | SSE 标准规定必须是 UTF-8；有的服务端不写 charset 或写错 |
| 拼装器做成厂商中立 | 写在 OpenAI 适配器里 | S10 接 Anthropic 时可以直接复用 |
| `call_model` 改为异步生成器，非流式也产出 `StreamCompleted` | 流式、非流式两套分支 | `run_stream` 只处理一种形状，代码更清晰 |
| `Agent.stream` 默认 `True` | 默认非流式 | 真实使用几乎都需要流式；保留开关便于调试和对接不支持流式的服务 |
| 流中途断开时直接抛异常 | 自动重试 | 重试会让用户看到重复内容，属于 S05 的课题 |
| 暂时忽略 `reasoning_content` | 现在就输出思考过程 | 思考内容的格式和回传规则各家不同，留到 S10 统一处理 |

### 4.5 真实模型实测记录

用 DeepSeek（`deepseek-flash`）实测流式接口，发现了几处和 OpenAI 示例不同的地方，都已经录成测试 `test_recorded_deepseek_stream_shape`：

| 观察 | 对我们的影响 |
|---|---|
| 先流式输出 `reasoning_content`（思考过程），这段时间 `content` 都是 `null` | 界面上会先"安静"一会儿再开始出字；思考过程的展示留到 S10 |
| 每个块都带 `"usage": null`，最后一个带 `finish_reason` 的块里直接给出 usage | 不能假设 usage 一定在 `choices` 为空的单独块里 |
| 结束块里是 `"tool_calls": null`、`"content": ""` | `tool_calls` 为 `null` 时要当成空列表 |
| 两个工具调用按顺序依次流式到达，`id` 和 `name` 只在第一个碎片里 | 和 OpenAI 一致 |

## 5. 怎么验证

```bash
uv run pytest -v                 # 117 个测试（S04 新增 38 个），全部离线
uv run ruff check && uv run ruff format --check
uv run pyright
uv run mkdocs build --strict
```

运行 M1 演示：

```bash
# 离线：播放一段流式剧本，能看到工具调用参数分段生成、回复逐字打印
uv run python examples/s04_chat.py --offline

# 真实模型交互式对话（输入空行或 exit 退出）
uv run --env-file .env python examples/s04_chat.py
```

## 6. 留给后续阶段的 TODO

- `TODO(S05)`：读流过程中的网络异常分类；流式中途失败能否重试、重试后如何避免重复内容。
- `TODO(S07)`：Ctrl+C 只打断当前这一轮，而不是退出整个程序；中断时修补悬空的 tool_call。
- `TODO(S10)`：处理 `reasoning_content` 等思考内容的展示与回传；Anthropic 流式事件复用 `SSEParser` 和 `ResponseAccumulator`。

## 7. 小练习

1. 在 `SSEParser._next_line()` 里删掉"块末尾是 `\r` 就先等一等"的判断，运行 `uv run pytest tests/test_sse.py`，看哪个测试失败。
2. 把 `openai_compat.py` 里的增量解码器换成每块 `raw.decode("utf-8")`，运行 `test_pitfall_utf8_character_split_across_byte_chunks`。
3. 把 `call_model()` 里的 `async with aclosing(...)` 改成直接 `async for event in agent.provider.stream(request)`，运行 `test_pitfall_break_does_not_close_stream_but_aclosing_does`，体会"嵌套生成器不会自动关闭"。
