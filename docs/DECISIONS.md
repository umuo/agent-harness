# 技术决策记录（DECISIONS）

> 记录"为什么这样选"。推翻已有决定前，必须先和用户确认，并新增一条记录说明原因，**不要直接删改旧记录**。
>
> 格式：背景 → 决定 → 理由 → 放弃的方案 → 什么情况下重新考虑

---

## D001：使用 Python 作为实现语言

- **日期**：2026-12-24　｜　**状态**：✅ 用户已确认
- **背景**：用户的熟练度是 Java > Python > TypeScript，项目目标是学习业界 harness 的解决方案。
- **决定**：使用 Python ≥ 3.12。
- **理由**：
  - 可以直接对照阅读的 Agent 框架里，Python 的最多（mini-swe-agent、SWE-agent、OpenHands、Aider、OpenAI Agents SDK）。
  - TypeScript 写的框架（Claude Code、Gemini CLI、OpenCode）Java 工程师也能读懂，"用 Python 写、同时读 TS 源码"最划算。
  - 加上类型注解和 pydantic 后，Python 代码的风格接近 Java，用户容易接受。
- **放弃的方案**：Java（几乎没有可以对照的 harness 实现，要自己从别的语言翻译）；TypeScript（用户最不熟）。
- **重新考虑的条件**：用户明确要把成果迁移到 Java 生产项目时。

## D002：并发模型使用 asyncio，从第一天开始

- **日期**：2026-12-24　｜　**状态**：✅ 用户已确认（附加要求：用户对 asyncio 不熟，注释必须清晰，见 AGENTS.md 4.3）
- **背景**：流式输出（S04）、中断取消（S07）、并行工具（S18）、子 Agent（S28）都需要并发。
- **决定**：从 S01 起所有 I/O 接口都写成 `async`。
- **理由**：先写同步代码、后面再改成 async，要改动几乎所有函数签名，代价很大。asyncio 也是 Python Agent 框架的主流选择。
- **Java 类比**：`async def` 返回的协程类似一个还没启动的任务；`asyncio.Task` 类似 `CompletableFuture`；`task.cancel()` 类似 `Future.cancel(true)`，不过 Python 的取消是通过在 `await` 点抛出 `CancelledError` 来实现的。
- **放弃的方案**：同步代码加线程池（取消语义差，流式处理别扭）。
- **重新考虑的条件**：无。

## D003：手写 HTTP 调用，不使用厂商官方 SDK

- **日期**：2026-12-24　｜　**状态**：✅ 用户已确认
- **背景**：官方 SDK 帮你处理了 SSE 解析、重试、类型转换等细节，而这些细节恰恰是要学的"坑"。
- **决定**：`src/` 中只用 `httpx` 直接调用 HTTP API。官方 SDK 只能在 `scratch/` 里拿来对照学习。
- **理由**：亲手处理线上协议，才能真正理解流式碎片拼接、错误码分类、Provider 之间的格式差异。
- **放弃的方案**：官方 SDK、LiteLLM（屏蔽了太多细节）。
- **重新考虑的条件**：某个 Provider 的协议复杂到严重偏离学习目标时，经用户同意可以单独破例。

## D004：第一个 Provider 选择 OpenAI 兼容的 Chat Completions

- **日期**：2026-12-24　｜　**状态**：✅ 用户已确认
- **决定**：S01 先实现 OpenAI 兼容的 Chat Completions，S10 再实现 Anthropic Messages。
- **理由**：OpenAI 兼容接口覆盖面最广（OpenAI、DeepSeek、通义千问、Kimi、本地 Ollama 等都支持），用户上手和调试的成本最低；第二个 Provider 刚好用来检验抽象有没有漏。
- **重新考虑的条件**：用户主要使用的模型只提供 Anthropic 接口时。

## D005：不使用任何现成的 Agent 框架

- **日期**：2026-12-24
- **决定**：禁止在 `src/` 中引入 LangChain、LlamaIndex 等 Agent 或 LLM 编排框架。
- **理由**：本项目的目的就是自己造一遍这些轮子，用了它们就失去了学习意义。
- **重新考虑的条件**：无。

## D006：多 Agent 编排留在 Phase 7 学习，用三道保险防遗漏

- **日期**：2026-12-24　｜　**状态**：✅ 用户已确认
- **背景**：用户提出了 8 条核心能力需求（BACKLOG R01~R08），其中多 Agent 编排（R02~R07）在现有路线里只对应 S28 一个阶段，远远不够。
- **决定**：保持原路线顺序，多 Agent 编排在 Phase 7 学习；需求先留在需求池，不提前实现。
- **防遗漏的三道保险**：
  1. ROADMAP 的 Phase 7 开头写明：开始前必须先把 R02~R08 拆进路线。
  2. PROGRESS.md 的"待办提醒"表里登记了触发时机（S24 完成后）。
  3. 前置阶段（S02、S05、S07、S09、S22、S24、S30）标注了 🔗 预留要求，避免前面的设计把路堵死。
- **放弃的方案**：把多 Agent 编排提前到 Phase 3 之后（用户认为后面学也没问题）。
- **重新考虑的条件**：用户希望提前接触多 Agent 时。

## D007：用 mkdocs + Material 主题把 docs/ 构建成文档网站

- **日期**：2026-12-24　｜　**状态**：✅ 用户提出
- **背景**：用户希望文档能自动构建成网页，方便阅读。
- **决定**：使用 `mkdocs` + `mkdocs-material`，作为 `docs` 依赖组（只用于开发，不是运行时依赖）。
- **理由**：
  - 直接读取现有的 Markdown，不需要改变写文档的方式。
  - Material 主题原生支持 mermaid 图、中文界面、搜索、暗色模式。
  - `mkdocs build --strict` 能检查文档里的坏链接，把它当作阶段验收的一部分。
- **约定**：
  - 新增阶段文档后，必须在 `mkdocs.yml` 的 `nav` 里登记。
  - 阶段文档里的源码路径用反引号书写，不写成链接（站点只包含 `docs/`，指向 `src/` 的链接会失效）。
  - `AGENTS.md` 留在仓库根目录，由 `tools/mkdocs_hooks.py` 在构建时嵌入站点。
- **放弃的方案**：Sphinx（需要 reStructuredText 或额外插件，配置更重）；Docusaurus、VitePress（需要 Node.js 工具链）。
- **注意**：`mkdocs build` 的输出提示，Material for MkDocs 将于 **2027-05-05 停止维护**（之前仍提供关键修复和安全更新），官方继任者是同一团队的 Zensical，可以直接读取现有的 mkdocs.yml。目前 Material 可以正常使用；临近停止维护时再评估迁移（迁移指南：https://zensical.org/docs/compatibility/mkdocs/migration/ ）。
- **重新考虑的条件**：mkdocs 或 Material 出现无法解决的兼容性问题时。

## D008：不预先搭建中间件框架，Phase 2 结束时再评估

- **日期**：2026-12-24　｜　**状态**：✅ 用户提出疑问，Agent 给出结论（见 [Q003 追问](qa/Q003-middleware.md)）
- **背景**：讨论 LangChain middleware 后，用户质疑是否有必要。
- **决定**：不预先搭建中间件框架。各个坑的解法写成独立的函数或类，在 Loop 中显式调用。S08 完成后复盘 Loop 的复杂度，确实臃肿时再安排"重构为中间件"的学习环节。
- **理由**：
  - 中间件主要解决"使用者不改源码也能定制框架"，这是通用库的需求；本项目自己拥有全部源码。
  - 显式调用让控制流一目了然，符合"清晰 > 简洁"的原则。
  - 先感受到"Loop 变乱"的痛，再引入抽象，学得更深。这也符合 AGENTS.md "不要提前抽象"的规定。
- **放弃的方案**：S05 就引入中间件框架。
- **重新考虑的条件**：S08 复盘时 Loop 已明显臃肿；或者多 Agent 阶段需要给不同 Agent 组合不同的策略。

## D009：Agent Loop 的四条基本设计

- **日期**：2026-12-24　｜　**状态**：✅ Agent 推荐，用户未反对（见 [Q005](qa/Q005-agent-loop-design.md)）
- **决定**：
  1. 配置（`Agent`，不可变）和运行状态（`RunState`，每次运行一份）分开。
  2. 运行结束时返回明确的停止原因（`StopReason` 枚举）。
  3. 从 S02 起 Loop 的核心就产出事件流（异步生成器），另提供一个只返回最终结果的便捷函数。S02 只有粗粒度事件，S04 再加入流式增量事件。
  4. "调用模型"和"执行工具"写成独立、命名清楚的函数。
- **理由**：分别服务于多 Agent 并发（R03）、子 Agent 结果验收（R06）、UI / 日志 / 持久化 / 进度上报共用一份事件流（R05）、以及将来可能的中间件重构（D008）。第 3 条如果拖到 S04 再做，要改 Loop 的对外接口，代价更大。
- **重新考虑的条件**：S02 实现时发现事件流让代码明显难懂。

## D010：工具定义预留"只读"标记

- **日期**：2026-12-24　｜　**状态**：✅ Agent 推荐，用户未反对（见 [Q004](qa/Q004-builtin-tools.md)）
- **决定**：S03 定义工具结构时预留 `read_only` 标记。
- **理由**：S18 并行执行（只读工具才能并行）和 S19 权限审批（只读工具可以免审批）都需要它，提前留好避免返工。

## D011：技术细节由 Agent 推荐并决定，用户保留否决权

- **日期**：2026-12-24　｜　**状态**：✅ 用户提出（"你问我我也不知道"）
- **背景**：Agent 多次把技术细节抛给用户选择，而用户正处于学习阶段，缺乏判断依据。
- **决定**：
  - **技术细节**（接口怎么设计、某个机制要不要、放在哪个阶段等）：Agent 直接给出结论并执行，在 DECISIONS.md 记录理由，状态标注"Agent 推荐，用户未反对"。用户随时可以否决。
  - **只有以下事项才问用户**：学习目标和范围、路线顺序的调整、新增运行时依赖、修改 AGENTS.md、涉及花钱或访问外部账号的操作。
  - 问用户时必须附带推荐答案和 ELI5 解释。

## D012：内部消息模型的设计

- **日期**：2026-12-24　｜　**状态**：✅ Agent 推荐，用户未反对（S01）
- **决定**：
  1. 每种角色一个类（`SystemMessage`、`UserMessage`、`AssistantMessage`、`ToolResult`），组合成按 `role` 鉴别的联合类型 `Message`。
  2. 所有消息都是 pydantic frozen 模型，集合字段用 `tuple`（frozen 只是浅不可变）。
  3. `ToolCall.arguments` 原样保存模型给出的 JSON 字符串，S01 不解析。
  4. 字段取各家协议的并集：`ToolResult.is_error` 现在就加入（OpenAI 适配器转换时丢弃）。
  5. 字段名用厂商中立的名字，例如 `Usage.input_tokens` / `output_tokens`。
- **理由**：类型精确、能被 pyright 检查；满足不变量 I3（不可修改）和 I4（厂商中立）；S22 持久化可以直接序列化和还原；S10 接 Anthropic 时不需要改数据模型。
- **放弃的方案**：以 OpenAI 格式作为内部格式（LiteLLM 的做法）；单个 Message 类加一堆可选字段。
- **重新考虑的条件**：需要支持图片等多模态内容时，`content` 要从 `str` 扩展为内容块列表。

## D013：S02 最小 Agent Loop 的停止条件与边界语义

- **日期**：2026-12-24　｜　**状态**：✅ Agent 推荐，用户未反对（S02）
- **决定**：
  1. `max_turns` 按**单次 `run`** 计算并在"下一轮调用模型之前"检查，确保最后一轮发出的 `ToolCall` 都执行完毕并写入 `ToolResult`（守住不变量 I2），同时 `final_message` 设为 `None`。
  2. `finish_reason=length` 且无 `tool_calls` 时，停止并返回 `StopReason.TRUNCATED`，不自动伪造 `UserMessage("请继续")` 续写；若带有 `tool_calls`（如参数 JSON 被截断），照常交给 `execute_tool` 以守住 I2（S03 可把解析错误回传给模型）。
  3. 模型返回空内容（`None`、空串、纯空白）且无 `tool_calls` 时，返回 `StopReason.EMPTY_RESPONSE`（若同时 `finish_reason=length` 则优先报 `TRUNCATED`），且**不把空 `AssistantMessage` 追加进历史**（防止 OpenAI / Anthropic 下一轮请求报 400），但照常累加 `usage`。
  4. S02 暂用简单的异步回调 `ToolExecutor` 作为工具执行占位，完整工具系统留到 S03。
- **理由**：守住不变量 I2、I5、I6；不悄悄污染对话历史或额外花钱；把"截断/空回复/超轮数"全部做成显式的 `StopReason`，便于上层和多 Agent 验收（R06）准确判断结果。
- **放弃的方案**：超轮数时抛出异常（OpenAI Agents SDK 的 `MaxTurnsExceeded`）；`finish_reason=length` 时静默自动续写。
- **重新考虑的条件**：未来需要为特定场景提供"自动续写被截断输出"开关时，可作为显式配置项加在 Loop 外层。

## D014：S03 工具系统的 Schema 生成、校验与集成方式

- **日期**：2026-12-24　｜　**状态**：✅ Agent 推荐，用户未反对（S03）
- **决定**：
  1. 用 `@function_tool` 读取 Python 函数签名与类型注解，通过 `pydantic.create_model` 动态构造参数校验模型（配置 `extra="forbid"`），使 JSON Schema 生成和运行时参数校验共享同一份定义。
  2. `Tool.read_only` 默认为 `False`（安全优先，D010）；注册期拒绝缺类型注解、`*args`/`**kwargs`、缺描述及重名工具。
  3. `ToolRegistry.execute` 只捕获 `Exception`（绝不捕获 `BaseException` / `CancelledError`），将所有工具层错误转为简洁且绑定 `call.id` 的 `ToolResult(is_error=True)`。
  4. 移除 S02 占位的 `ToolExecutor` 回调，`Agent.tools` 直接持有 `ToolRegistry`（并在 `Agent.__post_init__` 中 `copy()` 快照以守住不可变性 I6）。
- **理由**：Schema 和参数校验永不漂移；错误精炼省 token 且不吞取消信号；`Agent` 直接通过 `ToolRegistry` 读取 `specs`、`read_only` 和 `subset()`，为 S13、S18、S19、S28 扫清障碍。
- **放弃的方案**：手写 JSON Schema + 手写校验函数（容易漂移）；在 `Agent` 上保留 `ToolSpec` 和 `ToolExecutor` 两套字段（容易不同步且拿不到 `read_only`）。
- **重新考虑的条件**：S25 接入 MCP 外部工具时，外部工具本身已有原始 JSON Schema 而非 Python 函数，届时让 `Tool` 支持从原始 JSON Schema 构造或增加专门的外部工具适配即可。

## D015：阶段验收通过后自动提交并推送

- **日期**：2026-12-24　｜　**状态**：✅ 用户已确认
- **背景**：每个阶段完成后，用户希望省去手动提醒提交和推送的步骤。
- **决定**：每完成一个阶段，在五项验收检查（`pytest`、`ruff check`、`ruff format --check`、`pyright`、`mkdocs build --strict`）全部通过，并用 `git status` 核对无 `.env` 或密钥文件混入后，自动执行 `git commit` 并推送到 `origin/main`，再停下来向用户汇报。
- **理由**：每个阶段对应一条清晰的 git 历史节点，方便随时回看对比各阶段的演进。
- **重新考虑的条件**：后续改为分支 PR 流程或用户希望暂停自动推送时。

## D016：S04 流式输出的分层与 Loop 集成方式

- **日期**：2026-12-25　｜　**状态**：✅ Agent 推荐，用户未反对（S04）
- **决定**：
  1. 流式数据走四层流水线：增量 UTF-8 解码 → `SSEParser`（手写，厂商中立）→ `apply_openai_chunk`（OpenAI 专用）→ `ResponseAccumulator`（厂商中立）。
  2. `Provider` 接口增加 `stream()`，签名为 `def stream(...) -> AsyncGenerator[StreamEvent, None]`，最后一个事件必须是 `StreamCompleted`；流式增量类型（`StreamTextDelta`、`StreamToolCallDelta`、`StreamCompleted`）放在数据层 `messages.py`。
  3. `call_model()` 改为异步生成器，非流式模式也只产出一个 `StreamCompleted`；`Agent.stream` 默认 `True`；Loop 新增 `TextDelta`、`ToolCallDelta` 事件。
  4. 只有拿到 `StreamCompleted` 才更新消息历史、轮数和用量；流中途断开时抛 `ProviderStreamError`（或底层异常），状态保持原样。
  5. 三层嵌套的异步生成器每层都用 `contextlib.aclosing()` 包住下一层。
  6. 新增 `ScriptedModel` 作为完整实现 Provider 接口的测试替身；泛型 `ScriptedProvider` 保留给通用场景。
- **理由**：SSE 解析和拼装器与厂商无关，S10 可直接复用；`run_stream` 只需处理一种形状；守住 I2、I3；避免提前退出时连接泄漏。
- **放弃的方案**：用 `httpx.aiter_lines()` 或 httpx-sse（看不到协议细节）；在 Loop 里分别写流式和非流式两套分支；流中途断开时把已收到的部分当作完整回复。
- **重新考虑的条件**：S05 引入重试时，需要决定流式中途失败能否重试以及如何避免重复内容。

## D017：用 Pillow 脚本生成可复现的文档动画（GIF）

- **日期**：2026-12-25　｜　**状态**：✅ Agent 推荐，用户未反对
- **背景**：Q007 讨论"Agent 干活时用户又发消息"涉及时间差和并发交错，纯文字和静态时序图不够直观，用户希望在文档里加入动画 GIF。
- **决定**：
  1. 在 `[dependency-groups].docs` 中加入 `pillow`（仅用于文档工具链，不进入 `src/` 运行时依赖，不触碰核心依赖白名单）。
  2. 动画生成脚本放在 `tools/animations/`（公共绘图工具 `common.py` + 按主题命名的生成脚本），生成的 GIF 存放在 `docs/assets/<主题>/`。
  3. 导出 GIF 时，用均匀抽样帧加上所有停留 ≥ 400ms 的关键帧构建共享 128 色调色板，保证关键画面不偏色，同时把单张体积控制在 200 KB 左右。
- **理由**：
  - 代码驱动的动画可复现、可 diff、易修改，改一句文案或节奏只需要改脚本重跑，不用重新手绘或录屏。
  - GIF 在 MkDocs 网页和 GitHub Markdown 页面都能直接播放，零前端脚本依赖。
  - 共享调色板显著减小体积（从约 900 KB 降到 200 KB 以内），适合随仓库版本管理。
- **放弃的方案**：手工录屏或外部作图工具（不可复现、难以维护）；Manim（依赖 cairo/ffmpeg/LaTeX，环境过重）；自定义 HTML/JS 动画（在 GitHub 直接浏览 Markdown 时无法渲染）。
- **重新考虑的条件**：后续需要绘制极复杂的 3D 或交互式演示，GIF 表达能力明显不足时。

## D018：S05 API 错误分类、退避重试与共享限流设计

- **日期**：2026-12-25　｜　**状态**：✅ Agent 推荐，用户未反对（S05）
- **决定**：
  1. 在 `providers/base.py` 建立 `ErrorCategory` 和传输中立的异常层次：`ProviderHTTPError`、`ContextLengthError`（继承 `ProviderHTTPError`，专门识别上下文超长供 S11 兜底）、`ProviderTimeoutError`、`ProviderConnectionError`、`ProviderResponseError`、`ProviderStreamError`。适配器层统一翻译 `httpx` 异常，不让上层依赖 `httpx`。
  2. 退避算法采用 **Equal Jitter**（`[0.5 * cap, cap]`），解析并尊重 `retry-after-ms` / `Retry-After`（秒数与 HTTP-date）；超过 `max_retry_after_seconds` 直接放弃重试。
  3. 流式重试按是否已产出增量区别对待：首块前失败透明重试；已经产出过增量后断流默认不重试（`retry_mid_stream=False`）以防重复输出；显式开启时先发 `ModelRetrying(reset_partial=True)` 通知 UI 作废旧半截再重试。
  4. 限流冷静期与并发槽位抽成可显式共享的 `RateLimitState`（单调时钟 + 可选 `asyncio.Semaphore`，不用全局变量，守住 I6），由独立模块 `retry.py` 中的 `Retryer` 持有并在 `call_model()` 中显式调用（遵循 D008，满足 🔗 R02 多 Agent 共享限流预留）；等待退避前先释放并发槽位。
  5. `run_stream()` 只把最终无法恢复的 `ProviderError` 转为 `StopReason.ERROR`（事件里只存字符串 `error` / `error_category`，守住数据层不依赖能力层的规则），程序自身 bug 和 `CancelledError` 继续向上抛出。
- **理由**：分类明确且对 S10/S11 友好；默认保护终端体验不出现重复文字；多 Agent 共享冷静期与并发上限一步到位且不引入全局状态；事件流保持纯数据结构方便后续序列化。
- **放弃的方案**：用装饰器 `RetryingProvider` 静默包住 Provider（UI 看不到重试进度和 `reset_partial` 信号）；流中途断开时一律静默重试（界面会出现重复内容）；捕获所有 `Exception` 转为 `StopReason.ERROR`（会掩盖代码 bug）。
- **重新考虑的条件**：S11 实现上下文自动裁剪兜底时，将在 `call_model()` 捕获 `ContextLengthError` 并在裁剪后重试一次；若 S08 复盘决定引入中间件，重试逻辑可平滑迁入 `wrap_model_call`。

## D019：吸收事件驱动与多 Agent 协同的 5 项设计到路线参考与需求池

- **日期**：2026-12-25　｜　**状态**：✅ 用户已确认（见 [Q008](qa/Q008-event-driven-architecture.md)）
- **背景**：对照讨论 MiniMax Bunny 全局架构后，用户希望把其中有价值的架构思想纳入路线与需求池。
- **决定**：保持现有 S00~S31 阶段顺序不变，将 5 项设计分别沉淀到对应阶段要点与需求池：
  1. **S12 自动压缩**：补充软/硬/不调模型的应急三级压缩与换段替换思路。
  2. **S13 Prompt Caching**：补充"前缀冻结 + 状态差量追加末尾"的上下文布局原则。
  3. **S24 / Phase 7**：明确扩展钩子保持业务中立，上层协调能力外挂而不改内核。
  4. **BACKLOG R02 / R04 / R06**：补充统一 Inbox 事件驱动（同会话串行/跨会话并行 + 零模型门禁合批）、只派一层、代码拼首条任务消息、确定性机检 + 只读 `verifier` 两级验收。
  5. **BACKLOG 新增 R12**：工作状态账本与原文归档检索（翻原话）。
- **放弃的方案**：照搬多端 IM 通道、Outbox 三级打扰门控以及数据库分布式消息队列（偏离学习型 Harness 核心目标）。
- **重新考虑的条件**：进入 Phase 7 正式拆分多 Agent 编排路线（D006）时再细化落地方案。
