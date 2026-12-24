# S02：最小 Agent Loop

> 所属：Phase 1 最小闭环　｜　难度：★　｜　状态：✅ 已完成
> 相关代码：`src/harness/events.py`、`src/harness/loop.py`
> 相关测试：`tests/test_loop.py`
> 演示脚本：`examples/s02_loop.py`

---

## 1. 一句话说清楚

搭出 Agent 的**心脏循环**：把问题发给模型 → 如果模型想用工具就替它跑、把结果交回去再问 → 直到模型不再用工具（或撞到轮数上限）才停下。同时把**配置**和**运行状态**分开，并把每一步发生的事做成**事件流**广播出去。

## 2. 要踩的坑

### 坑 1：没有 `max_turns` 兜底，或者截停时留下悬空的 ToolCall

- **是什么**：模型可能一直调用工具不肯停下；更隐蔽的是，如果达到 `max_turns` 时刚把模型的 `AssistantMessage(tool_calls=...)` 放进历史就直接退出，没把对应的 `ToolResult` 补进去。
- **不处理会怎样**：没有上限会无限循环烧钱；留下悬空的 `ToolCall` 会违反不变量 I2，下一次续聊或断点恢复时，模型 API 会直接报 **HTTP 400**。
- **解法**：在"下一轮调用模型之前"检查 `steps_in_run >= agent.max_turns`，把上一轮模型发出的工具调用执行完并记录 `ToolResult` 后再停下，并返回 `StopReason.MAX_TURNS` 且 `final_message=None`。
- **复现测试**：`test_pitfall_max_turns_stops_loop_and_preserves_tool_result_pairing`

### 坑 2：只看 `finish_reason` 判断要不要执行工具

- **是什么**：S01 发现部分 OpenAI 兼容厂商明明发起了工具调用，`finish_reason` 却仍然返回 `"stop"`；反过来也可能出现 `finish_reason="tool_calls"` 但 `tool_calls` 列表为空。
- **不处理会怎样**：只看 `finish_reason == "tool_calls"` 会漏掉工具调用、提前结束；反过来的情况则可能引起死循环或报错。
- **解法**：**永远以 `bool(reply.tool_calls)` 为准**，不以 `finish_reason` 作为是否执行工具的判断条件。
- **复现测试**：`test_pitfall_tool_calls_executed_even_when_finish_reason_is_stop`、`test_pitfall_finish_reason_tool_calls_but_no_tool_calls`

### 坑 3：`finish_reason=length`（回复达到输出上限被截断）

- **是什么**：模型回答到一半撞到了 `max_tokens` 上限，存在两种情况：
  1. **纯文字被截断**（无 `tool_calls`）：话只说了一半。
  2. **工具调用被截断**（有 `tool_calls`）：例如写文件工具的参数 JSON 生成到一半被切掉。
- **不处理会怎样**：纯文字被截断却返回 `COMPLETED`，调用方会误以为回答完整；工具调用被截断却直接停下，历史里会留下悬空 `ToolCall`（违反 I2）。
- **解法**：
  - 有 `tool_calls` 时照常交给 `execute_tool`（到 S03 由工具层把 JSON 解析错误回传给模型，让它拆小再试）。
  - 无 `tool_calls` 时停止并返回 `StopReason.TRUNCATED`，保留已经生成的那半截文字，**不擅自伪造用户消息自动续写**。
- **复现测试**：`test_pitfall_finish_reason_length_stops_as_truncated`、`test_pitfall_finish_reason_length_with_tool_calls_still_executes_tools`、`test_pitfall_finish_reason_length_with_empty_content_reports_truncated`

### 坑 4：模型返回空内容

- **是什么**：模型没有发起工具调用，且 `content` 是 `None`、空字符串 `""` 或纯空白字符。
- **不处理会怎样**：直接调 `content.strip()` 会崩溃；如果把一条既无内容又无 `tool_calls` 的 `AssistantMessage` 塞进历史，OpenAI 和 Anthropic 在下一轮请求时可能直接返回 **HTTP 400**。
- **解法**：返回 `StopReason.EMPTY_RESPONSE`、`final_message=None`，不把空消息写入历史，但照常累加本次调用消耗的 token 用量。
- **复现测试**：`test_pitfall_empty_model_response_does_not_crash_or_poison_history`

### 坑 5：推理模型把输出额度花光在思考上

- **是什么**：模型返回 `finish_reason=length` 且可见 `content` 为空（全部输出 token 都消耗在内部思考中）。
- **不处理会怎样**：如果先检查"是否空回复"，会误报成 `EMPTY_RESPONSE`，掩盖了真正的根因。
- **解法**：先判断 `finish_reason is FinishReason.LENGTH`（报 `TRUNCATED`），再判断是否空内容（报 `EMPTY_RESPONSE`）；且两者都不会往历史里写空消息。
- **复现测试**：`test_pitfall_finish_reason_length_with_empty_content_reports_truncated`

### 坑 6：其他边界与并发预留

| 坑 | 不处理会怎样 | 解法 | 复现测试 |
|---|---|---|---|
| 状态放在全局变量里（🔗 R03） | 多个 Agent 同时跑时对话历史、轮数、用量互相串台 | `Agent` 不可变，每次运行独占一份 `RunState` | `test_pitfall_concurrent_agents_do_not_share_mutable_state` |
| 没配工具执行器，模型却幻觉出工具调用 | 抛 `TypeError: 'NoneType' object is not callable` | 回传 `ToolResult(is_error=True)`，守住 I2 和 I5 | `test_pitfall_tool_call_without_executor_returns_error_result` |
| 部分厂商不返回 `usage`（为 `None`） | 累加用量时抛 `AttributeError` | 遇到 `None` 跳过累加 | `test_pitfall_missing_usage_does_not_crash` |
| `max_turns <= 0` 或空历史且无输入 | 发出非法请求收到难懂的 400 | 入口处立即抛 `ValueError` | `test_pitfall_invalid_config_and_empty_input_fail_fast` |

## 3. 业界怎么解决

| 框架 | 做法 | 优点 | 缺点 | 出处 |
|---|---|---|---|---|
| mini-swe-agent | `DefaultAgent` 循环调 `step()`，靠 `step_limit`、`cost_limit`、`wall_time_limit_seconds` 等兜底，超限时以 `LimitsExceeded` 停下 | 极简清晰，所有状态一目了然 | 没有事件流抽象，主要面向单 Agent CLI | `src/minisweagent/agents/default.py` |
| OpenAI Agents SDK | 把不可变的 `Agent` 和运行器 `Runner` 分开；提供 `Runner.run()` 和 `Runner.run_streamed()` 两种入口；超轮数抛 `MaxTurnsExceeded`（异常上挂载已产生的 `run_data`） | 同一配置可并发复用；流式与非流式统一 | 超轮数走异常分支，调用方必须 `try/except` 才能区分 | `src/agents/run.py` |
| 我们 | 结合两者优点：`Agent` 不可变 + 每次运行独立 `RunState`；核心 `run_stream()` 是异步生成器，`run()` 直接消费它；所有停止原因统一通过 `StopReason` 枚举返回 | 正常完成、超轮数、截断、空回复走同一数据结构，多 Agent 验收（R06）不用靠猜 | 相比 mini-swe-agent 多了事件定义层 | `src/harness/loop.py`、`src/harness/events.py` |

## 4. 我们的实现

### 4.1 整体结构

```mermaid
flowchart TD
    IN["run() / run_stream(agent, user_input, state)"] --> PREP["初始化 RunState<br/>首次补 system_prompt，追加 UserMessage"]
    PREP --> CHK{"steps_in_run >= max_turns?"}
    CHK -- 是 --> FIN_MAX["yield RunFinished(MAX_TURNS)"]
    CHK -- 否 --> MODEL["call_model(agent, messages)<br/>独立关口：S05 / S11 / S12 接入点"]
    MODEL --> Y_REP["累加轮数与用量<br/>yield AssistantReplied"]
    Y_REP --> HAS_TC{"reply.tool_calls 非空?"}
    HAS_TC -- 是 --> EXEC["追加 AssistantMessage<br/>循环 execute_tool(agent, call)<br/>yield ToolCallStarted / ToolCallFinished<br/>追加 ToolResult"]
    EXEC --> CHK
    HAS_TC -- 否 --> STOP{"判断停止原因<br/>LENGTH → TRUNCATED<br/>无可见文字 → EMPTY_RESPONSE<br/>否则 → COMPLETED"}
    STOP --> FIN_OK["有可见文字才追加历史<br/>yield RunFinished(...)"]
```

### 4.2 关键代码导读

1. **事件与停止原因**（`src/harness/events.py`）：
   - 属于数据层，只依赖 `messages.py`。包含 `StopReason` 枚举和 4 个不可变事件：`AssistantReplied`、`ToolCallStarted`、`ToolCallFinished`、`RunFinished`。
2. **配置与状态分离**（`src/harness/loop.py` 的 `Agent` 与 `RunState`）：
   - `Agent` 是 `frozen=True` 的不可变配置；`RunState` 是每次运行独立一份的可变状态，满足 🔗 为多 Agent 预留（R03）和不变量 I6。
3. **两个独立关口**（`call_model` 与 `execute_tool`）：
   - 严格按 D009 拆成独立函数，现在只有几行，未来重试（S05）、裁剪（S11）、压缩（S12）、工具校验（S03）、输出截断（S06）、审批（S19）都从这里长出来。
4. **异步生成器 `run_stream()` 与便捷函数 `run()`**：
   - `run_stream()` 在 `async def` 里用 `yield` 边跑边吐事件，类似 Java 里异步版的 `Iterator` 或 Reactor `Flux`。
   - `run()` 只是用 `async for` 把事件流消费完，取出最后的 `RunFinished` 包装成 `RunResult`。
5. **多轮续聊时的 `max_turns`**：
   - `steps_in_run` 统计**本次 `run`** 调用模型的次数，用于和 `agent.max_turns` 比较；`state.turn` 统计**整个会话**累计的模型调用次数。这样同一个 `RunState` 连续多轮对话时，新一轮不会立刻撞上限。

### 4.3 取舍

| 我们选择了 | 放弃了 | 为什么 |
|---|---|---|
| 用 `StopReason` 返回停止原因 | 像 OpenAI Agents SDK 那样超轮数抛 `MaxTurnsExceeded` | 截停、截断、空回复都是常见运行结果，不是程序异常；用枚举表达更利于多 Agent 验收和调用方 `match` 处理 |
| `finish_reason=length` 返回 `TRUNCATED` | 自动注入一条 `"请继续"` 续写 | 不污染用户历史，也不悄悄多花钱；把"要不要继续"的决定权留给上层（D013） |
| 达到 `max_turns` 前把最后一轮的工具执行完 | 收到 tool_calls 后直接停下 | 守住不变量 I2（没有悬空 ToolCall），让 `state.messages` 随时可以合法续聊或持久化（D013） |
| S02 用简单的 `ToolExecutor` 函数占位 | 提前写好工具注册表和 Schema 生成 | 严守范围纪律，完整工具系统留给 S03 |
| 同一轮多个工具按顺序执行 | 现在就做并发执行 | 并发执行和只读分级属于 S18 |

## 5. 怎么验证

```bash
uv run pytest -v                 # 56 个测试（其中 S02 新增 17 个），全部离线
uv run ruff check && uv run ruff format --check
uv run pyright
uv run mkdocs build --strict
```

运行演示脚本：

```bash
# 离线假模型演示（不花钱，看事件流输出）
uv run python examples/s02_loop.py --offline

# 连接 .env 里的真实模型跑一轮工具调用循环（手动运行，产生少量费用）
uv run --env-file .env python examples/s02_loop.py
```

## 6. 留给后续阶段的 TODO

- `TODO(S03)`：将 `ToolExecutor` 占位接入真正的工具系统（自动生成 Schema、工具名校验、JSON 参数校验、异常捕获）。
- `TODO(S04)`：在 `events.py` 和 `run_stream()` 中加入流式增量事件（`TextDelta`、`ToolCallDelta`）。
- `TODO(S05)`：在 `call_model` 层接入错误分类与指数退避重试，并新增 `StopReason.ERROR`。
- `TODO(S06)`：在 `execute_tool` 层接入工具超时与大输出截断。
- `TODO(S07)`：处理 `CancelledError` 取消中断与悬空 `ToolCall` 修补，新增 `StopReason.CANCELLED`。
- `TODO(S08)`：在循环顶部接入死循环检测与预算控制，新增 `StopReason.LOOP_DETECTED`、`BUDGET_EXCEEDED`。
- `TODO(S09)`：将 `RunState.usage` 升级为支持按 Agent 统计与汇总的成本账本（🔗 R08）。
- `TODO(S11)`：在 `call_model` 中基于完整历史生成裁剪视图，不改原历史（I3）。
- `TODO(S18)`：同一轮多个只读工具并发执行。
- `TODO(S22)` / `TODO(S24)`：为 `RunState` 与事件补充 `agent_id`（🔗 R05、R07）。

## 7. 小练习（可选）

1. 在 `src/harness/loop.py` 里把判断条件 `if reply.tool_calls:` 改成 `if response.finish_reason is FinishReason.TOOL_CALLS:`，跑 `uv run pytest tests/test_loop.py`，看哪两个复现测试立刻报警。
2. 试着把 `examples/s02_loop.py` 里的 `max_turns=5` 改成 `max_turns=1`，再用 `--offline` 运行，观察事件流和最后的 `StopReason` 变成了什么，以及历史里的 `ToolCall` 是否依然有对应的 `ToolResult`。
3. 用你的 `.env` 跑一次 `uv run --env-file .env python examples/s02_loop.py`，看看真实模型如何在一轮或多轮里调用 `add` 和 `current_time` 两个工具。
