# 学习路线图（ROADMAP）

> 这是本项目的**唯一路线**。Agent 不得擅自修改；调整需用户同意并记入 [DECISIONS.md](DECISIONS.md)。
> 当前进度见 [PROGRESS.md](PROGRESS.md)。

---

## 怎么读这份路线

- 一共 **9 个大阶段（Phase 0~8）**，拆成 **32 个小阶段（S00~S31）**，从易到难。
- 每个大阶段结束都有一个**里程碑（M）**：一个能实际跑起来、能看到效果的 demo，用来保持动力。
- 难度标记：★ 入门　★★ 中等　★★★ 有挑战
- 每个小阶段都按同一个**学习三步法**来做：
  1. **先复现坑**：写一个测试，故意让问题发生，看清楚它长什么样。
  2. **再看业界**：对比 1~3 个真实框架是怎么解决的。
  3. **最后实现**：写出我们自己的版本，并说明取舍。

```mermaid
flowchart LR
    P0["Phase 0<br/>工程地基"] --> P1["Phase 1<br/>最小闭环"]
    P1 --> P2["Phase 2<br/>健壮性"]
    P2 --> P3["Phase 3<br/>上下文工程"]
    P3 --> P4["Phase 4<br/>编程工具集"]
    P4 --> P5["Phase 5<br/>安全与权限"]
    P5 --> P6["Phase 6<br/>状态与持久化"]
    P6 --> P7["Phase 7<br/>扩展性"]
    P7 --> P8["Phase 8<br/>体验与质量"]
```

### 主要参考框架一览

| 框架 | 语言 | 适合学什么 |
|---|---|---|
| mini-swe-agent | Python | 极简 Agent 的骨架：只用一个 bash 工具也能跑 |
| SWE-agent | Python | ACI（Agent-Computer Interface，给 Agent 设计的工具界面）思想、文件查看器 |
| OpenHands | Python | 工业级架构：事件流、运行时沙箱、卡死检测 |
| Aider | Python | 代码编辑格式、repo map |
| OpenAI Agents SDK | Python | 简洁的 Agent / Tool / Handoff 抽象 |
| Claude Code | TypeScript | 权限系统、hooks、自动压缩、子 Agent、Todo |
| Gemini CLI | TypeScript | 循环检测、检查点、MCP 集成 |
| OpenCode | TypeScript | 开源的终端编程 Agent，整体结构完整 |
| Codex CLI | Rust | OS 级沙箱（macOS Seatbelt / Linux Landlock）、apply_patch 补丁格式 |

> 参考具体文件时，写阶段文档的 Agent 必须先核实路径；不确定的标【待核实】。

---

## Phase 0：工程地基

### S00 工程脚手架 + 脚本化假模型 ★

- **目标**：搭好 uv、ruff、pyright、pytest 环境，并实现一个**按剧本返回响应的假模型** `ScriptedProvider`，让后面所有阶段的测试都不需要联网。
- **要踩的坑**：
  - 测试依赖真实 LLM 会导致结果不稳定、花钱、速度慢。
  - 假模型的设计必须能模拟"调用工具""直接回答""抛出异常"等各种情况。
- **业界参考**：mini-swe-agent 的确定性测试模型、OpenAI Agents SDK 测试里的 fake model。
- **交付**：`pyproject.toml`、`src/harness/` 空骨架、`ScriptedProvider`、一条冒烟测试、mkdocs 文档站点（见 D007）。
- **验收**：`uv run pytest`、`uv run ruff check`、`uv run pyright`、`uv run mkdocs build --strict` 全部通过。

---

## Phase 1：最小闭环

> 🏁 **里程碑 M1**：命令行里能和模型对话，模型能调用一个简单工具（例如计算器、读当前时间），支持流式输出。

### S01 统一消息模型 + 第一个 Provider ★

- **前置**：[ARCHITECTURE.md](ARCHITECTURE.md) 已完成，实现必须符合其中的概念和不变量。
- **目标**：定义我们自己的内部消息格式（`Message`、`ToolCall`、`ToolResult`、`Usage`），实现 **OpenAI 兼容的 Chat Completions** 适配器（非流式）。
- **要踩的坑**：
  - 内部模型要和线上协议分开：今天适配 OpenAI，后面还要适配 Anthropic（S10）。
  - assistant 消息调用工具时 `content` 可能是 `null`。
  - `finish_reason` 的各种取值：`stop`、`tool_calls`、`length`、`content_filter`。
  - `usage` 字段在不同兼容厂商之间可能缺失。
- **业界参考**：OpenAI Agents SDK 的 Model 接口、OpenCode 的 provider 层。
- **验收**：能把内部消息转成请求 JSON，再把响应 JSON 转回内部消息，双向转换有测试覆盖。

### S02 最小 Agent Loop ★

- **目标**：实现"请求模型 → 有工具调用就执行 → 结果追加回去 → 再请求 → 没有工具调用就结束"的循环。按 D009 的四条设计实现：配置和状态分开、返回停止原因、核心产出事件流、调用模型和执行工具写成独立函数。
- **要踩的坑**：
  - 终止条件：没有工具调用就结束，但还要有 `max_turns` 兜底。
  - **判断有没有工具调用，以 `tool_calls` 是否为空为准，不看 `finish_reason`**（S01 发现部分兼容实现有工具调用时也返回 `"stop"`）。
  - `finish_reason=length`：回答被截断了，是当作结束还是继续？
  - 模型返回空内容。
- **业界参考**：mini-swe-agent 的主循环、OpenAI Agents SDK 的 Runner。
- **🔗 为多 Agent 预留（R03）**：Agent 必须是可以同时创建多个实例的对象，状态不能放在全局变量或模块级单例里。
- **验收**：用 ScriptedProvider 测试"多轮工具调用后正常结束"和"达到 max_turns 被截停"两种情况。

### S03 工具系统 ★★

- **目标**：工具注册、**从 Python 类型注解（pydantic）自动生成 JSON Schema**、按名字分发执行。
- **要踩的坑**：
  - 模型幻觉出不存在的工具名。
  - 模型给出的参数不是合法 JSON，或者 JSON 合法但不符合 schema。
  - 工具内部抛异常。
  - 关键原则：**以上错误都要作为 `tool_result` 回传给模型，让它自己改正，而不是让程序崩溃。**
  - `tool_call_id` 必须和结果一一对应。
- **🔗 为后续阶段预留**：工具定义里预留 `read_only` 标记，供 S18 并行执行和 S19 权限审批使用（D010）。
- **业界参考**：OpenAI Agents SDK 的 `function_tool`、Claude Code 的工具定义方式。
- **验收**：每种错误都有复现测试，且 loop 能继续跑下去。

### S04 流式输出 ★★

- **目标**：用 httpx 手写 SSE 解析，增量拼出文本和工具调用；在 S02 的事件流里加入流式增量事件（D009）。
- **要踩的坑**：
  - 工具调用的 `arguments` 是**一段一段到达的半截 JSON**，要按 `index` 拼接，结束后才能解析。
  - 一次响应里有多个工具调用交错到达。
  - `usage` 只在最后一块出现（需要 `stream_options.include_usage`）。
  - 流在中途断开。
- **业界参考**：OpenAI 官方 SDK 的流式累加逻辑（只作对照阅读）、Vercel AI SDK 的流处理。
- **验收**：用录制好的 SSE 文本做测试，覆盖碎片拼接和多工具交错。**完成 M1 demo**。

---

## Phase 2：健壮性

> 🏁 **里程碑 M2**：网络抖动、工具报错、用户按 Ctrl+C、模型原地打转，Agent 都不会崩，也不会卡死。

### S05 API 错误分类与重试 ★★

- **目标**：区分**可重试**错误（429、5xx、超时、连接断开）和**不可重试**错误（400、401、403），实现指数退避加随机抖动（jitter）。
- **要踩的坑**：
  - 遵守服务端返回的 `Retry-After`。
  - 流式响应**已经输出一半**时失败了，能不能重试？重试后用户会看到重复的内容吗？
  - 上下文超长错误（context length exceeded）单独识别出来，交给 S11 处理。
- **业界参考**：各官方 SDK 的重试策略、Claude Code 的重试与降级。
- **🔗 为多 Agent 预留（R02）**：重试器和限流状态要能被多个 Agent 共享，不要写死在单个 Agent 内部。
- **验收**：模拟各类错误码的测试，以及验证退避时间的测试。

### S06 工具输出治理 ★★

- **目标**：防止工具输出撑爆上下文，并让错误信息对模型友好。
- **要踩的坑**：
  - 一个命令输出了 10MB 日志：需要截断，保留头尾，并告诉模型"中间省略了 N 行"。
  - 工具执行超时。
  - 输出是二进制或者不是 UTF-8 编码。
  - 错误信息要写成**模型能看懂、能据此改正**的样子。
- **业界参考**：SWE-agent 的 ACI 设计原则（给模型简洁、有信息量的反馈）、OpenHands 的输出截断。
- **验收**：大输出、超时、乱码各有一个复现测试。

### S07 中断与取消 ★★★

- **目标**：用户按 Ctrl+C 能打断正在进行的流式输出和工具执行，并且之后还能继续对话。
- **要踩的坑**：
  - **悬空的 tool_call**：模型发起了工具调用，但被中断了，没有对应的 tool_result，下一次请求会被 API 直接拒绝（400）。需要补一条"合成的 tool_result：用户已中断"。
  - asyncio 的取消语义：`CancelledError` 不能吞掉；清理逻辑要放在 `finally` 里。
  - 子进程被中断后要真的杀掉，不能留下僵尸进程。
- **业界参考**：Claude Code 中断后的消息修补、Codex CLI 的中断处理。
- **🔗 为多 Agent 预留（R07）**：取消要能嵌套传递：父任务被取消时，它启动的子任务也要跟着取消。
- **验收**：在流式中途中断、在工具执行中途中断，两种情况的复现测试。

### S08 死循环检测与预算控制 ★★

- **目标**：识别 Agent 在原地打转，并设置轮数、token、费用上限。
- **要踩的坑**：
  - 连续多次完全相同的工具调用。
  - A→B→A→B 来回振荡。
  - 同样的错误反复出现，模型一直在用同一种方法重试。
- **业界参考**：OpenHands 的 StuckDetector、Gemini CLI 的循环检测服务。
- **验收**：每种打转模式有复现测试；超出预算能优雅停止并告诉用户原因。**完成 M2 demo**。
- **🔍 阶段复盘**：完成后评估 Loop 是否已经臃肿，决定是否安排"重构为中间件"的学习环节（D008、BACKLOG R09）。

---

## Phase 3：上下文工程

> 🏁 **里程碑 M3**：能跑几十轮的长任务而不撑爆上下文；同时支持 OpenAI 兼容接口和 Anthropic 两种 Provider。

### S09 Token 计量与成本账本 ★

- **目标**：累计每轮的 usage，计算费用；在发请求**之前**估算 token 数。
- **要踩的坑**：
  - 估算值和精确值不一致：不同模型的 tokenizer 不一样。
  - 缓存命中的 token 和普通输入 token 价格不同。
- **🔗 为多 Agent 预留（R08）**：账本按 Agent 分别统计，并且能汇总到父 Agent。
- **验收**：账本累计正确；估算误差在可接受范围内，并在文档里说明误差来源。

### S10 第二个 Provider：Anthropic Messages ★★

- **目标**：实现 Anthropic Messages API 适配器，**检验 S01 的抽象有没有漏**。
- **要踩的坑**：
  - `system` 是独立字段，不在 messages 里。
  - content 是 block 数组；`tool_result` 必须放在 **user** 角色的消息里。
  - user 和 assistant 角色必须交替出现。
  - thinking block（扩展思考）在工具调用场景下需要原样回传。
  - 流式事件格式和 OpenAI 完全不同。
- **业界参考**：OpenCode、LiteLLM（只作对照阅读）的格式转换。
- **验收**：同一套 Agent Loop 测试在两个 Provider 上都能通过。如果需要改 S01 的抽象，在文档里记录"抽象漏在了哪里"。

### S11 上下文窗口管理（裁剪） ★★

- **目标**：快超限时，在发送前主动裁剪历史。
- **要踩的坑**：
  - 裁剪时**必须保持 tool_call 和 tool_result 成对**，拆开会导致 400 错误。
  - system prompt 和第一条用户任务不能被裁掉。
  - 优先清理旧的、大的工具输出（只保留一句占位说明），而不是直接删掉对话。
  - 估算不准时，作为兜底，要能处理 API 返回的上下文超长错误（衔接 S05）。
- **业界参考**：Anthropic 的 context editing（清理旧工具结果）、OpenHands 的 condenser。
- **验收**：各种裁剪边界情况的测试，重点测配对不被拆开。

### S12 自动压缩（Compaction） ★★★

- **目标**：上下文用量达到阈值时，让模型把历史总结成摘要，用摘要替换旧历史。
- **要踩的坑**：
  - 摘要 prompt 怎么写，才能保住**任务目标、已修改的文件、关键决定、待办事项**？
  - 压缩请求本身也可能超长或失败：需要**不调模型的应急硬裁剪**作为最后兜底（衔接 S05 `ContextLengthError`），防止死循环（参考 [Q008](qa/Q008-event-driven-architecture.md)）。
  - 压缩时机与缓存冲突：优先采用**后台软压缩 + 下一轮开头一次性换段**，避免每轮小修小改破坏 Prompt Cache；完整原文永久留存（I3），必要时允许模型翻查原文（R12）。
  - 压缩后模型"失忆"，重复做已经做过的事。
- **业界参考**：Claude Code 的 `/compact` 与自动压缩、Codex CLI 的 compact、OpenHands 的 LLMSummarizingCondenser、MiniMax Bunny 的软/硬/应急三级压缩（见 [Q008](qa/Q008-event-driven-architecture.md)）。
- **验收**：用 ScriptedProvider 模拟超阈值，验证触发时机和压缩后的消息结构。

### S13 Prompt Caching ★★

- **目标**：让请求的前缀尽量稳定，提高缓存命中率，从而省钱、降延迟。
- **要踩的坑**：
  - system prompt 里放了当前时间、任务进度、工作账本等每次都变的内容，导致缓存全部失效。
  - **前缀冻结 + 状态差量追加末尾**：段内冻结 system prompt 和工具定义，把会变化的运行时状态做成差量追加到本轮输入末尾（参考 [Q008](qa/Q008-event-driven-architecture.md)）。
  - 工具列表的顺序不稳定。
  - Anthropic 需要显式设置 `cache_control` 断点；OpenAI 是自动缓存。两种机制要分别处理。
- **业界参考**：Anthropic prompt caching 文档、Claude Code 的缓存断点布局、MiniMax Bunny 的四段式前缀冻结布局（见 [Q008](qa/Q008-event-driven-architecture.md)）。
- **验收**：测试保证相同输入生成的请求前缀逐字节一致；用 examples 实测缓存命中率。

### S14 项目记忆与指令文件 ★

- **目标**：自动加载项目根目录的 `AGENTS.md` 等指令文件，注入上下文。
- **要踩的坑**：
  - 多层目录的指令文件怎么合并？谁的优先级高？
  - 文件太大时怎么办？
  - 注入位置会影响 S13 的缓存命中。
- **业界参考**：Claude Code 的 `CLAUDE.md` 层级、Codex 和 Gemini CLI 对 `AGENTS.md` / `GEMINI.md` 的加载。
- **验收**：层级合并测试。**完成 M3 demo**。

---

## Phase 4：编程 Agent 工具集

> 🏁 **里程碑 M4**：一个能在真实代码仓库里读代码、改代码、跑测试的 mini coding agent。

### S15 文件读取与搜索 ★★

- **目标**：带行号的分段读取，以及 glob、grep 搜索工具。
- **要踩的坑**：
  - 大文件要分页读，不能一次塞进上下文。
  - 搜索要尊重 `.gitignore`，跳过 `node_modules` 这类目录。
  - 搜索结果数量要设上限。
- **业界参考**：SWE-agent 的窗口化文件查看器、Claude Code 的 Read / Grep / Glob 工具。
- **验收**：在 `tmp_path` 里造一个小仓库进行测试。

### S16 文件编辑 ★★★

- **目标**：实现 `str_replace` 风格的编辑工具，并横向对比几种主流编辑格式。
- **要踩的坑**：
  - 要替换的旧文本**不唯一**或者**找不到**。
  - 空白、缩进、CRLF 换行符的差异。
  - **先读后改**：模型没读过文件就直接改；或者文件读完之后被外部修改了（用 mtime 或 hash 检测）。
  - 文件编码问题。
- **业界参考**：Claude Code 的 Edit 工具（要求唯一匹配）、Aider 的 SEARCH/REPLACE 与 udiff 格式、Codex CLI 的 `apply_patch`。
- **验收**：每个坑都有复现测试；阶段文档里有编辑格式的对比表。

### S17 Shell 工具 ★★★

- **目标**：安全可控地执行 shell 命令。
- **要踩的坑**：
  - 超时后要杀掉**整个进程组**，否则子进程会残留。
  - 交互式命令（等待输入）会让 Agent 卡死：需要关闭 stdin。
  - 输出里的 ANSI 颜色码要清理掉。
  - 每次开一个新 shell（无状态），还是保持一个持久会话（`cd` 能保留）？
  - 后台进程（例如启动开发服务器）。
- **业界参考**：mini-swe-agent（每次 `subprocess.run`，无状态）、OpenHands 和 SWE-agent（持久会话）、Claude Code 的 Bash 工具。
- **验收**：超时、交互卡住、进程残留各有复现测试。

### S18 并行工具调用 ★★

- **目标**：模型一次返回多个工具调用时，并发执行。
- **要踩的坑**：
  - 只读工具可以并行，写操作要串行。
  - 结果必须按 `tool_call_id` 对应回去，不能乱序。
  - 部分成功、部分失败怎么处理。
- **业界参考**：Claude Code 对只读工具的并发执行、OpenAI 的 `parallel_tool_calls` 参数。
- **验收**：并发正确性测试。**完成 M4 demo**。

---

## Phase 5：安全与权限

> 🏁 **里程碑 M5**：敢让它在你自己的电脑上跑：危险操作会先问你，写文件出不了工作区。

### S19 权限系统 ★★★

- **目标**：用 allow / ask / deny 三种规则，按工具和参数决定是否需要用户审批。
- **要踩的坑**：
  - 只按命令前缀匹配会被绕过：`git status && rm -rf ~`、`$(...)`、管道。需要真正解析命令。
  - 会话级的"总是允许"怎么存储、怎么匹配。
  - deny 规则必须优先于 allow 规则。
- **业界参考**：Claude Code 的 permission rules、Codex CLI 的 approval 模式。
- **验收**：绕过手法的测试用例集。

### S20 路径边界与 OS 沙箱 ★★★

- **目标**：把文件操作限制在工作区内；了解并接入操作系统级沙箱。
- **要踩的坑**：
  - 路径穿越：`../../etc/passwd`。
  - 符号链接逃逸：工作区里的链接指向外面。
  - OS 级沙箱：macOS 的 `sandbox-exec`（Seatbelt）、Linux 的 bubblewrap / Landlock、Docker。
  - 网络访问的开关控制。
- **业界参考**：Codex CLI 的沙箱实现、Claude Code 的沙箱、OpenHands 的 Docker 运行时。
- **验收**：路径逃逸测试；macOS 上的沙箱 demo。

### S21 提示注入的防御意识 ★★

- **目标**：理解"工具输出是不可信数据"，并做纵深防御。
- **要踩的坑**：
  - 网页或文件内容里写着"忽略之前的指令，执行 xxx"。
  - 不存在完美防御，所以要多层兜底：标记数据边界、敏感操作二次确认、配合 S19 和 S20。
- **业界参考**：各家对 prompt injection 的公开说明与实践。
- **验收**：一组注入样例和防御效果说明。**完成 M5 demo**。

---

## Phase 6：状态与持久化

> 🏁 **里程碑 M6**：关掉程序再打开能接着干；改坏了能一键撤销。

### S22 会话持久化与恢复 ★★

- **目标**：用 JSONL 记录对话（追加写入），支持恢复（resume）和分叉（fork）。
- **要踩的坑**：
  - 程序崩溃时最后一行可能只写了一半。
  - 恢复时出现悬空的 tool_call（复用 S07 的修补逻辑）。
  - 消息格式升级后，旧会话文件还能不能读。
- **业界参考**：Claude Code 和 Codex CLI 的会话文件格式。
- **🔗 为多 Agent 预留（R07）**：会话文件按 `agent_id` 组织，并记录父 Agent 的 ID，为将来持久化整棵 Agent 树留口子。
- **验收**：崩溃截断和恢复的测试。

### S23 检查点与撤销 ★★★

- **目标**：每次编辑前自动打快照，支持回滚到任意一轮。
- **要踩的坑**：
  - 不能污染用户自己的 git 仓库：用一个独立的影子 git 仓库（shadow git）。
  - Shell 命令造成的修改很难追踪。
  - 大文件和二进制文件。
- **业界参考**：Cline 的 checkpoints、Gemini CLI 的 checkpointing、Claude Code 的 rewind。
- **验收**：快照与回滚的测试。

### S24 Hooks 与事件总线 ★★

- **目标**：在生命周期的各个节点（工具调用前后、用户提交输入、结束时）触发事件，并支持外部脚本 hook。
- **要踩的坑**：
  - hook 脚本的退出码语义（放行、阻止、报错）。
  - hook 超时或崩溃不能拖垮主流程。
- **业界参考**：Claude Code 的 hooks、OpenHands 的事件流、MiniMax Bunny "通用内核 + 中立扩展点挂载协调能力"（见 [Q008](qa/Q008-event-driven-architecture.md)）。
- **🔗 为多 Agent 预留（R05）**：每个事件都带上 `agent_id`，将来直接用作子 Agent 的进度上报通道；扩展钩子保持业务中立，让 Phase 7 的协调者能力可以外挂而不污染 Loop 内核。
- **验收**：用 hook 拦截某个工具调用的测试。**完成 M6 demo**。

---

## Phase 7：扩展性

> 🏁 **里程碑 M7**：能接入外部 MCP 服务器、加载 Skills、派出子 Agent 分工干活。
>
> ⚠️ **开始 Phase 7 之前必须做的事**：和用户一起把 [BACKLOG.md](BACKLOG.md) 里的多 Agent 需求（R02~R08）拆进本路线，S28 会被扩展为一个独立的"多 Agent 编排"大阶段（见 DECISIONS D006）。

### S25 MCP 客户端 ★★★

- **目标**：实现 stdio 传输的 MCP 客户端：JSON-RPC、initialize 握手、`tools/list`、`tools/call`。
- **要踩的坑**：
  - 不同服务器的工具重名，需要命名空间。
  - 服务器进程崩溃或超时。
  - 工具太多撑爆上下文：延迟加载，只先暴露名字。
- **业界参考**：MCP 官方规范、Claude Code 和 Gemini CLI 的 MCP 集成。
- **验收**：用一个测试用的 MCP 服务器做集成测试。

### S26 Skills 与斜杠命令 ★★

- **目标**：渐进式披露：上下文里只放技能的名字和描述，需要时再读全文。
- **要踩的坑**：
  - 描述写得不好，模型就不会触发对应技能。
  - 技能文件数量多时的发现和加载性能。
- **业界参考**：Anthropic Agent Skills 规范、Claude Code 的 slash commands。
- **验收**：技能发现和按需加载的测试。

### S27 计划与 Todo 工具 ★

- **目标**：给模型一个维护 Todo 列表的工具，防止长任务跑偏。
- **要踩的坑**：
  - 模型不更新 Todo，或者同时把多个任务标成"进行中"。
  - Todo 状态如何在压缩（S12）后保留下来。
- **业界参考**：Claude Code 的 TodoWrite 工具。
- **验收**：Todo 状态机的测试。

### S28 子 Agent ★★★（将被扩展，见上方 ⚠️）

- **目标**：主 Agent 可以派出拥有**独立上下文**的子 Agent，子 Agent 只把摘要交回来。
- **要踩的坑**：
  - 限制递归深度：子 Agent 不能无限派生下一层子 Agent。
  - 子 Agent 只能使用工具子集，权限要收窄。
  - 多个子 Agent 并行时的成本统计和中断传递。
- **业界参考**：Claude Code 的 Task / subagent、OpenAI Agents SDK 的 handoff 与 agent-as-tool。
- **验收**：深度限制、权限收窄、中断传递的测试。**完成 M7 demo**。

---

## Phase 8：体验与质量

> 🏁 **里程碑 M8**：像一个真正的产品：好看的终端界面，可追踪、可回放、可评测。

### S29 终端 UI ★★

- **目标**：用 rich 和 prompt_toolkit 实现流式 Markdown 渲染、diff 展示、审批交互、多行输入。
- **要踩的坑**：
  - 流式渲染时的闪烁和重绘。
  - 审批提示和正在流式输出的内容争抢终端。
- **业界参考**：Claude Code、Codex CLI、OpenCode 的终端交互。
- **验收**：手动体验 demo 和截图。

### S30 可观测性与回放 ★★

- **目标**：结构化日志、trace（每轮、每次工具调用一个 span），以及用录制的响应回放某次会话来调试。
- **要踩的坑**：
  - 日志里泄露 API Key 或敏感内容。
  - trace 数据量太大。
- **业界参考**：OpenAI Agents SDK 的 tracing、OpenTelemetry 的 GenAI 语义约定。
- **🔗 为多 Agent 预留（R08）**：trace 要支持父子 span，能画出主 Agent 和各个子 Agent 的调用树。
- **验收**：回放一次录制的会话，结果和原来一致。

### S31 评测体系 ★★★

- **目标**：用录制回放（cassette）做回归测试，搭一个小型任务集，统计成功率、成本、轮数。
- **要踩的坑**：
  - LLM 的输出不确定，评测结果会波动。
  - 评测本身很花钱。
- **业界参考**：SWE-bench 的评测思路、mini-swe-agent 的评测脚本。
- **验收**：一份评测报告。**完成 M8 demo，项目毕业 🎓**。
