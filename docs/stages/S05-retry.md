# S05：API 错误分类与重试

> 所属：Phase 2 健壮性　｜　难度：★★　｜　状态：✅ 已完成
> 相关代码：`src/harness/providers/base.py`、`src/harness/providers/openai_compat.py`、`src/harness/retry.py`、`src/harness/events.py`、`src/harness/loop.py`
> 相关测试：`tests/test_retry.py`、`tests/test_openai_compat.py`
> 演示脚本：`examples/s05_retry.py`

---

## 1. 一句话说清楚

给模型发请求就像打电话叫外卖：对方占线（429）或者电话断了一下（503 / 超时），等一会儿再拨一次就能通；但如果是**打错了号码**（401 Key 错、400 参数错），重拨一百遍也打不通。更麻烦的是，如果对方**菜名刚报到一半断线了**，重拨会让对面从头再念一遍，直接接在后面就会听出重复的话。S05 就是教 Harness 分清"哪些该重拨、隔多久拨、断在半路怎么办、多个小弟一起打时怎么别撞车"。

## 2. 要踩的坑

### 坑 1：把所有错误一刀切（盲目重试 401/400，或遇到 429 直接崩）

- **是什么**：HTTP 401/403（密钥或权限错）、400/404/422（参数、消息格式或模型名错）是**永久性错误**；HTTP 408/429/5xx、网络超时、连接被重置是**暂时性错误**。另外 `httpx` 的网络异常如果不翻译直接抛到上层，上层就会被迫绑定 `httpx`。
- **不处理会怎样**：对 401 重试只是白白浪费几十秒甚至触发风控；不对 429/503 重试，模型服务一抖动整个长任务就白跑。
- **解法**：在 `src/harness/providers/base.py` 建立 `ErrorCategory` 和清晰的异常子类（`ProviderHTTPError`、`ContextLengthError`、`ProviderTimeoutError`、`ProviderConnectionError`、`ProviderResponseError`、`ProviderStreamError`），每个异常自带 `category` 和 `retryable`。在适配器层把 `httpx.TimeoutException` 和 `httpx.NetworkError` 等统一翻译成厂商与传输中立的异常。
- **复现测试**：`test_pitfall_non_retryable_http_errors_fail_immediately`、`test_retryable_errors_succeed_after_backoff`、`test_pitfall_httpx_timeout_and_network_errors_translated_in_complete`、`test_pitfall_httpx_errors_translated_during_stream_open_and_read`

### 坑 2：上下文超长（Context Length Exceeded）藏在普通 400 里

- **是什么**：对话历史太长撑爆模型上下文窗口时，OpenAI 返回 HTTP 400（`error.code="context_length_exceeded"`），部分兼容厂商只在 `message` 里写 `"maximum context length"`，Anthropic 写 `"prompt is too long"`，部分网关直接返回 413。
- **不处理会怎样**：原样重试 100 次都会失败；而如果和普通 400 混成一类，到了 S11（裁剪）和 S12（压缩）就无法精准触发兜底恢复。
- **解法**：`classify_http_error()` 专门识别上下文超长并抛出 `ContextLengthError`（继承 `ProviderHTTPError`，`category=CONTEXT_LENGTH`，`retryable=False`），同时确保普通 400（如 `Invalid tool_call_id`）不会被误判。
- **复现测试**：`test_pitfall_context_length_exceeded_is_classified_separately_and_not_retried`、`test_pitfall_ordinary_400_is_not_misclassified_as_context_length`、`test_http_400_context_length_exceeded_raises_context_length_error`

### 坑 3：无视 `Retry-After`，或者盲目信任超长 `Retry-After`

- **是什么**：429/503 响应里服务端经常附带 `Retry-After`（可能是整数秒、小数秒、RFC 7231 HTTP-date，或是更高精度的 `retry-after-ms`），也可能出现负数/乱码，或者在日额度耗尽时返回一个超长值（例如 `3600` 秒）。
- **不处理会怎样**：忽略它提前重发，会不断刷新限流窗口；解析脏值不防御会抛 `ValueError` 崩掉；盲目听从 `Retry-After: 3600` 会让程序原地卡死一小时。
- **解法**：`parse_retry_after()` 兼容全部格式并安全忽略非法值；`compute_backoff_delay()` 保证等待时间不少于 `retry_after`；超过 `max_retry_after_seconds`（默认 60 秒）时直接放弃重试，不死等也不违规提前发。
- **复现测试**：`test_pitfall_retry_after_header_formats_and_malformed_values`、`test_pitfall_retry_after_respected_when_larger_than_backoff`、`test_pitfall_excessive_retry_after_fails_fast_instead_of_hanging`

### 坑 4：固定间隔退避引发"惊群效应"（Thundering Herd）

- **是什么**：多个并发请求在同一秒撞上限流，如果大家都按固定 `1s -> 2s -> 4s` 重试，1 秒后所有请求又在**同一毫秒**齐刷刷砸向服务器，全军覆没；不做封顶的话，`2^n` 还会无限膨胀。
- **解法**：采用 **Equal Jitter**（`cap = min(max_delay, base_delay * 2^attempt)`，实际等待落在 `[0.5 * cap, cap]`），既有下界不会立刻猛打服务端，又保留一半宽度的随机区间打散并发峰值。
- **复现测试**：`test_pitfall_exponential_backoff_with_jitter_spreads_retries_and_caps_at_max`

### 坑 5：流式输出到一半断线，重试后用户看到重复内容

- **是什么**：流式请求可能在**首块之前**失败（建连超时、HTTP 429/503），也可能在**已经往屏幕打印了半段话之后**断开。
- **不处理会怎样**：如果屏幕已经印出 `"今天天气真"`，框架悄悄从头重发一次，模型吐出 `"今天天气不错"`，界面拼在一起就成了 `"今天天气真今天天气不错"`。
- **解法**：区分两种时刻：
  1. **首块之前失败**（尚未产出任何 `TextDelta` / `ToolCallDelta`）：透明重试，产出 `ModelRetrying(reset_partial=False)`。
  2. **已经产出过增量后断流**：默认 `retry_mid_stream=False`，**直接停止重试**并返回 `StopReason.ERROR`，历史保持原样（I2/I3）；如果 UI 支持清屏回退，可显式开启 `retry_mid_stream=True`，重试器会先产出 `ModelRetrying(reset_partial=True)` 通知 UI 丢弃前一段后再重发。
- **复现测试**：`test_stream_failure_before_first_delta_is_retried_transparently`、`test_pitfall_mid_stream_failure_not_retried_by_default_avoids_duplicate_output`、`test_mid_stream_retry_emits_reset_partial_when_opted_in`

### 坑 6：多 Agent 并发撞限流（🔗 为多 Agent 预留 R02）与占着信号量睡觉

- **是什么**：
  1. 多个子 Agent 共用同一个 Provider 时，Agent A 撞上 429，如果限流状态写死在单个 Agent 里，Agent B/C 毫不知情继续发请求。
  2. 如果用了 `asyncio.Semaphore` 限制并发数，在持有信号量槽位期间 `await sleep(delay)` 等退避，会把其他本来能跑的 Agent 一起堵死。
- **解法**：抽出可显式共享的 `RateLimitState`（用单调时钟 `time.monotonic()` 维护 `cooldown_until`，可选 `asyncio.Semaphore` 控制并发，不用全局变量以守住 I6）。退出 `async with rate_limit.acquire():` 释放槽位之后再 `await sleep(delay)`。
- **复现测试**：`test_pitfall_shared_rate_limit_cooldown_pauses_sibling_agents`、`test_pitfall_backoff_sleep_releases_concurrency_semaphore`、`test_separate_rate_limit_states_do_not_interfere`

### 坑 7：退避睡眠期间吞掉取消信号

- **是什么**：在 `await sleep(delay)` 等待重试时，外部取消了任务（例如 S07 用户按 Ctrl+C）。
- **解法**：`Retryer` 只捕获 `ProviderError`，绝不捕获 `BaseException` / `CancelledError`，取消信号立刻向外传播。
- **复现测试**：`test_pitfall_cancelled_during_backoff_sleep_propagates_immediately`

---

## 3. 业界怎么解决

| 框架 / 方案 | 做法 | 优点 | 缺点 | 出处 |
|---|---|---|---|---|
| OpenAI 官方 Python SDK | 默认重试 2 次；重试 408/409/429/5xx 与连接错误；优先读 `retry-after-ms`，再读 `retry-after`；退避带 0.75~1.0 抖动 | 覆盖细、开箱即用 | 细节隐藏在 SDK 内部；默认每个客户端各自重试，不向 Loop 事件流汇报进度 | 只作对照阅读（D003 不进 `src/`）【细节随版本可能微调】 |
| Anthropic 官方 SDK | 同类指数退避，额外把 529（Overloaded）视为可重试服务端过载 | 针对自家限流与过载码精确 | 同样不感知上层 Agent Loop 事件流 | 只作对照阅读【待核实具体行号】 |
| AWS《Exponential Backoff And Jitter》 | 对比 No Jitter / Full Jitter / Equal Jitter / Decorrelated Jitter | 数学和仿真结论清晰 | 只讲算法，不涉及流式防重 | AWS Architecture Blog |
| 我们 | Provider 层做纯函数错误分类与 `Retry-After` 解析；独立的 `Retryer` + 可共享 `RateLimitState` 接入 `call_model()`；默认禁止流中途静默重试，失败时 Loop 返回 `StopReason.ERROR` | 层次清晰、测试 100% 确定性零等待、天然支持多 Agent 共享冷静期与 UI 重试提示 | 需要多维护一个 `retry.py` 模块 | `src/harness/retry.py`、`src/harness/providers/base.py` |

### 三种退避抖动对比

| 方式 | 公式 | 特点 |
|---|---|---|
| No Jitter（无抖动） | `cap` | 并发失败后会在同一时刻再次撞车（惊群效应） |
| Full Jitter | `[0, cap]` 随机 | 打散最彻底，但偶尔会随机出 `0.001s` 立刻猛打服务端 |
| **Equal Jitter（我们选用）** | `[0.5 * cap, cap]` 随机 | 既保证至少等一半时间，又保留一半随机区间打散峰值 |

---

## 4. 我们的实现

### 4.1 整体结构与决策流

```mermaid
flowchart TD
    REQ["call_model() 发起请求"] --> GATE["RateLimitState.acquire()<br/>等共享冷静期 + 拿并发槽位"]
    GATE --> CALL["provider.stream() / complete()"]
    CALL -->|成功| OK["产出增量 + StreamCompleted"]
    CALL -->|抛出 ProviderError| CHECK{"retryable == True<br/>且未超次数?"}
    CHECK -->|否: 401/400/上下文超长/超次数| STOP["Loop 捕获 ProviderError<br/>返回 StopReason.ERROR<br/>历史与轮数保持原样"]
    CHECK -->|是| STREAM{"流式已产出增量?"}
    STREAM -->|是 且 retry_mid_stream=False| STOP
    STREAM -->|否 或 retry_mid_stream=True| RA{"Retry-After ><br/>max_retry_after?"}
    RA -->|是| STOP
    RA -->|否| WAIT["若是 429 → 更新共享冷静期<br/>释放并发槽位 → 产出 ModelRetrying<br/>→ Equal Jitter 退避睡眠"]
    WAIT --> GATE
```

### 4.2 多 Agent 共享冷静期（🔗 R02）

```mermaid
sequenceDiagram
    participant A as Agent A
    participant RL as 共享 RateLimitState
    participant B as Agent B
    participant API as 模型 API

    A->>RL: acquire()（未限流，直接通过）
    A->>API: POST /chat/completions
    API-->>A: 429 + Retry-After: 5
    A->>RL: record_rate_limit(5s) → cooldown_until = now + 5
    Note over A: 释放槽位并退避睡眠
    B->>RL: acquire()（检测到剩余冷静期 5s）
    Note over B: 主动挂起等待，不立刻撞 429
    Note over RL: 5s 后冷静期结束
    B->>API: POST /chat/completions（一次成功）
    API-->>B: 200 OK
```

### 4.3 关键代码导读

1. **错误分类与解析**（`src/harness/providers/base.py`）：`ErrorCategory` 枚举列出 9 种故障类别；`parse_retry_after()` 依次解析 `retry-after-ms`、秒数和 HTTP-date；`classify_http_error()` 优先识别 `ContextLengthError`（413 或 400 中含上下文超长错误码/关键词），其余按状态码构造 `ProviderHTTPError`。
2. **网络异常翻译**（`src/harness/providers/openai_compat.py`）：`complete()` 与 `stream()` 统一把 `httpx.TimeoutException` 转为 `ProviderTimeoutError`，把 `httpx.NetworkError` / `RemoteProtocolError` / `ProxyError` 转为 `ProviderConnectionError`，让上层完全不感知 `httpx`。
3. **退避与共享限流**（`src/harness/retry.py`）：`compute_backoff_delay()` 实现 Equal Jitter 与 `Retry-After` 合并；`RateLimitState` 基于单调时钟 `time.monotonic` 和可选 `asyncio.Semaphore` 维护共享冷静期；`Retryer.run_stream()` 跟踪 `emitted_delta` 并在退出 `acquire()` 释放槽位后再 `sleep`。
4. **Loop 接入**（`src/harness/loop.py`、`src/harness/events.py`）：`Agent` 持有 `retryer: Retryer`（多 Agent 可共享同一实例）；`call_model()` 将流式和非流式统一走 `retryer.run_stream()`；`run_stream()` 把 `RetryNotice` 转为 `ModelRetrying` 事件，并把最终无法恢复的 `ProviderError` 转为 `RunFinished(stop_reason=StopReason.ERROR, error=..., error_category=...)`，不掩盖程序自身 bug 和 `CancelledError`。

### 4.4 取舍

| 我们选择了 | 放弃了 | 为什么 |
|---|---|---|
| 重试器作为独立对象由 `Agent` 持有，在 `call_model()` 显式调用 | 包装一层 `RetryingProvider` | Loop 能直接产出 `ModelRetrying` 事件给 UI，且符合 D008“显式调用”原则 |
| 流中途断开默认不重试（`retry_mid_stream=False`），可选开启并带 `reset_partial=True` | 总是静默重试，或永远禁止重试 | 默防重复输出最安全，同时给支持清屏的终端 UI 留好清晰协议 |
| `Retry-After` 超过 `max_retry_after_seconds` 直接放弃重试 | 截断成 30 秒提前重发，或盲目死等 | 提前发违反服务端限流，盲目等会卡死程序 |
| `RunFinished` 保存字符串 `error` / `error_category` | 在事件对象里塞原始 `Exception` 实例 | 守住数据层不依赖能力层的分层规则，也方便 S22/S30 序列化事件流 |
| 只把 `ProviderError` 转为 `StopReason.ERROR` | 捕获所有 `Exception` | 程序自身 bug（如 `TypeError`）和 `CancelledError` 必须立刻暴露，绝不能掩盖 |

## 5. 怎么验证

```bash
uv run pytest tests/test_retry.py tests/test_openai_compat.py -v
uv run pytest -q                 # 全部 155 个测试（S05 新增 38 个），离线零真实等待
uv run ruff check && uv run ruff format --check
uv run pyright
uv run mkdocs build --strict
```

运行 S05 离线演示（4 个场景：429/503 自动恢复、401 与上下文超长立刻停止、流中途断线防重 vs 重置重来、多 Agent 共享冷静期）：

```bash
uv run python examples/s05_retry.py
```

## 6. 留给后续阶段的 TODO

- `TODO(S07)`：中断与取消——用户按 Ctrl+C 取消任务时，退避睡眠会立刻收到 `CancelledError` 退出，由 S07 在 Loop 层统一转为 `StopReason.CANCELLED` 并修补悬空 `tool_call`。
- `TODO(S10)`：Anthropic Provider 适配器直接复用 `classify_http_error()` 和 `parse_retry_after()`（已内置 529 过载和 `"prompt is too long"` 识别）。
- `TODO(S11)`：在 `call_model()` 里捕获 `ContextLengthError` 作为上下文估算不准时的兜底，触发裁剪历史后再重试一次。

## 7. 小练习

1. 把 `Retryer.run_stream()` 里 `await self._sleep(retry_delay)` 移进 `async with self.rate_limit.acquire():` 代码块里，运行 `uv run pytest tests/test_retry.py -k semaphore`，观察为什么并发测试会超时卡住。
2. 把 `RetryPolicy.retry_mid_stream` 的默认值改成 `True`，运行 `uv run pytest tests/test_retry.py -k duplicate`，观察如果不处理 `reset_partial`，用户看到的增量会变成什么样。
3. 在 `examples/s05_retry.py` 场景 1 里把 `Retry-After` 改成 `"120"`（超过默认上限 60 秒），跑一次看看行为有什么变化。
