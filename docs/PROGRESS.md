# 进度看板（PROGRESS）

> Agent 每次开工先看这里。每完成一个阶段，必须更新本文件。

## 当前阶段

| 项 | 值 |
|---|---|
| **当前阶段** | `S06` 工具输出治理 |
| **状态** | ⬜ 未开始（S05 已完成，等待用户确认后开始） |
| **阻塞 / 待用户决定** | 无（技术细节按 D011 由 Agent 决定） |

状态图例：⬜ 未开始　🟡 进行中　✅ 已完成　⏸ 暂停

## ⏰ 待办提醒（到点必须处理，不能跳过）

| 触发时机 | 要做的事 | 依据 |
|---|---|---|
| S08 完成后 | 复盘 Loop 是否臃肿，决定是否安排"重构为中间件"的学习环节 | D008 |
| S24 完成后、开始 S25 之前 | 和用户一起评审 [BACKLOG.md](BACKLOG.md) 的 R02~R08（多 Agent 编排），拆进 ROADMAP | D006 |
| 2027 年 4 月前后 | Material for MkDocs 将于 2027-05-05 停止维护，提醒用户评估是否迁移到 Zensical | D007 |
| 做到带 🔗 标记的阶段时 | 满足 ROADMAP 里写的"为多 Agent 预留"要求 | BACKLOG 第五节 |

---

## 阶段总览

| 阶段 | 名称 | 难度 | 状态 | 阶段文档 |
|---|---|---|---|---|
| **Phase 0** | **工程地基** | | | |
| S00 | 工程脚手架 + 脚本化假模型 | ★ | ✅ | [S00](stages/S00-scaffold.md) |
| **Phase 1** | **最小闭环（M1 ✅ 已达成）** | | | |
| S01 | 统一消息模型 + 第一个 Provider | ★ | ✅ | [S01](stages/S01-messages-provider.md) |
| S02 | 最小 Agent Loop | ★ | ✅ | [S02](stages/S02-minimal-loop.md) |
| S03 | 工具系统 | ★★ | ✅ | [S03](stages/S03-tools.md) |
| S04 | 流式输出 | ★★ | ✅ | [S04](stages/S04-streaming.md) |
| **Phase 2** | **健壮性（M2）** | | | |
| S05 | API 错误分类与重试 | ★★ | ✅ | [S05](stages/S05-retry.md) |
| S06 | 工具输出治理 | ★★ | ⬜ | — |
| S07 | 中断与取消 | ★★★ | ⬜ | — |
| S08 | 死循环检测与预算控制 | ★★ | ⬜ | — |
| **Phase 3** | **上下文工程（M3）** | | | |
| S09 | Token 计量与成本账本 | ★ | ⬜ | — |
| S10 | 第二个 Provider：Anthropic | ★★ | ⬜ | — |
| S11 | 上下文窗口管理（裁剪） | ★★ | ⬜ | — |
| S12 | 自动压缩（Compaction） | ★★★ | ⬜ | — |
| S13 | Prompt Caching | ★★ | ⬜ | — |
| S14 | 项目记忆与指令文件 | ★ | ⬜ | — |
| **Phase 4** | **编程工具集（M4）** | | | |
| S15 | 文件读取与搜索 | ★★ | ⬜ | — |
| S16 | 文件编辑 | ★★★ | ⬜ | — |
| S17 | Shell 工具 | ★★★ | ⬜ | — |
| S18 | 并行工具调用 | ★★ | ⬜ | — |
| **Phase 5** | **安全与权限（M5）** | | | |
| S19 | 权限系统 | ★★★ | ⬜ | — |
| S20 | 路径边界与 OS 沙箱 | ★★★ | ⬜ | — |
| S21 | 提示注入的防御意识 | ★★ | ⬜ | — |
| **Phase 6** | **状态与持久化（M6）** | | | |
| S22 | 会话持久化与恢复 | ★★ | ⬜ | — |
| S23 | 检查点与撤销 | ★★★ | ⬜ | — |
| S24 | Hooks 与事件总线 | ★★ | ⬜ | — |
| **Phase 7** | **扩展性（M7）** | | | |
| S25 | MCP 客户端 | ★★★ | ⬜ | — |
| S26 | Skills 与斜杠命令 | ★★ | ⬜ | — |
| S27 | 计划与 Todo 工具 | ★ | ⬜ | — |
| S28 | 子 Agent | ★★★ | ⬜ | — |
| **Phase 8** | **体验与质量（M8）** | | | |
| S29 | 终端 UI | ★★ | ⬜ | — |
| S30 | 可观测性与回放 | ★★ | ⬜ | — |
| S31 | 评测体系 | ★★★ | ⬜ | — |

---

## 工作日志

> 每次会话结束追加一条，最新的放最上面。格式：`日期｜阶段｜做了什么｜遗留问题`

- 2026-12-25｜—｜新增「技术文章」专题专栏（`docs/articles/`），撰写 3 篇架构与工程深度文章（01 面向人类注意力的 Harness 工程、02 上下文经济学：前缀冻结/三级压缩/账本、03 工具输出治理与 PTC），未改动 `src/` 代码；五项检查通过，已自动提交推送｜等待用户确认开始 S06
- 2026-12-25｜—｜新增问答 Q008（拆解 MiniMax Bunny 事件驱动全局架构）；按用户确认将 5 项核心设计沉淀进 ROADMAP（S12/S13/S24）、BACKLOG（R02/R04/R06 及新增 R12）与 D019，保持原阶段顺序不变；五项检查通过，已自动提交推送｜等待用户确认开始 S06
- 2026-12-25｜S05｜完成 API 错误分类与重试（`providers/base.py` 错误分类与 `Retry-After` 解析、`ContextLengthError`、`openai_compat.py` 网络异常翻译、`retry.py` 指数退避+Equal Jitter+可共享 `RateLimitState` 满足 🔗 R02 预留、Loop 接入 `ModelRetrying` 与 `StopReason.ERROR`、D018、`examples/s05_retry.py`）；新增 38 个测试（共 155 个），五项检查全部通过，已自动提交推送｜等待用户确认开始 S06
- 2026-12-25｜—｜按 request body（`messages` JSON）视角重绘 Q007 插话动画并补充请求体对比示例；用户确认 R11（运行中插话）先留在需求池不并入 S07；五项检查通过，已自动提交推送｜等待用户确认开始 S05
- 2026-12-25｜—｜为 Q007 制作两张原理动画 GIF（`docs/assets/q007/steering.gif`、`strategies.gif`）并嵌入文档；新增可复现脚本 `tools/animations/` 及技术决策 D017，在 `docs` 依赖组加入 `pillow`；五项检查全部通过，已自动提交推送｜待用户确认是否把 R11 并进 S07，及何时开始 S05
- 2026-12-25｜—｜新增问答 Q007（Agent 干活时用户又发消息怎么处理：拒绝 / 排队 / 插话 / 打断 / 回滚）；需求池新增 R11 运行中插话｜待用户确认是否把 R11 并进 S07
- 2026-12-25｜S04｜完成流式输出（`providers/sse.py`、`providers/streaming.py`、`openai_compat.stream()`、`testing/scripted_model.py`、Loop 增量事件、D016），达成里程碑 M1（`examples/s04_chat.py`）；用 DeepSeek 实测流式并录成回放测试；新增 38 个测试（共 117 个），五项检查全部通过，已自动提交推送｜—
- 2026-12-24｜—｜推送 S02~S03 至 GitHub；用户确认每阶段验收通过后自动提交并推送（D015，已写入 AGENTS.md）；暂缓开始 S04，用户先学习现有源码｜—
- 2026-12-24｜S03｜完成工具系统（`tools/base.py`、`tools/registry.py`、`examples/s03_tools.py`、D014）：`@function_tool` 自动生成 Schema、参数校验与异常隔离、预留 `read_only`（D010）与 `subset()`，替换 S02 占位接入 `loop.py`；新增 23 个测试（共 79 个），五项检查全部通过｜S02、S03 尚未提交 git
- 2026-12-24｜S02｜提交并推送 S00~S01 至 GitHub；完成最小 Agent Loop（`events.py`、`loop.py`、`examples/s02_loop.py`、D013），满足 D009 四条设计与 🔗 多 Agent 并发隔离预留（R03）；新增 17 个测试（共 56 个），五项检查全部通过｜S02 尚未提交 git；`examples/s02_loop.py` 离线模式已验，真模型模式可由用户按需手动运行
- 2026-12-24｜S01｜补充 `.env.sample` / `.env` 配置；使用 DeepSeek（`deepseek-flash`）真实运行 `examples/s01_chat.py` 验证通过，实测发现只调用工具时 `content` 返回空字符串 `""` 而非 `null`，补写复现测试 `test_pitfall_content_empty_string_instead_of_null` 并更新注释与 S01 笔记；39 个测试及五项检查全部通过｜无，等待用户确认后开始 S02
- 2026-12-24｜S01｜完成消息模型（D012）、Provider 接口、OpenAI 兼容适配器、真实模型演示脚本；引入 httpx、pydantic（白名单内）；新增 Q006（LangChain 为什么用 Middleware）；38 个测试全部通过｜演示脚本尚未用真实模型跑过，需用户手动运行
- 2026-12-24｜—｜用户质疑中间件的必要性 → 决定不预先搭建（D008）；采纳 Loop 四条设计（D009）和工具只读标记（D010）；确立"技术细节由 Agent 决定"规则（D011，AGENTS.md 第 7 节）；编写 ARCHITECTURE.md｜—
- 2026-12-24｜—｜新增问答 Q003（Middleware）、Q004（内置工具）、Q005（Agent Loop 设计）；需求池新增 R09 中间件、R10 更多内置工具，R04 增加"运行中插话"备注｜待用户决定 3 件事（见上方）
- 2026-12-24｜—｜新增问答笔记 docs/qa/（Q001 语言选择、Q002 第一步做什么），AGENTS.md 增加问答留存规则｜待用户决定是否先写架构文档
- 2026-12-24｜S00｜完成工程脚手架（uv、ruff、pyright、pytest）、ScriptedProvider 及 7 个测试、mkdocs 文档站点（D007）、git init；五项检查全部通过｜Material for MkDocs 将于 2027-05-05 停止维护，到时评估迁移 Zensical；尚未做第一次 git commit
- 2026-12-24｜—｜用户决定多 Agent 编排留在 Phase 7（D006）；ROADMAP 增加 🔗 预留标记和 Phase 7 前置提醒；PROGRESS 增加待办提醒｜可以开始 S00
- 2026-12-24｜—｜用户确认 D001~D004；新增需求池 BACKLOG.md（R01~R08）；AGENTS.md 增加 asyncio 注释要求｜多 Agent 阶段的位置待用户决定
- 2026-12-24｜—｜初始化路线文档：AGENTS.md、ROADMAP、PROGRESS、DECISIONS、阶段文档模板｜等待用户确认路线后开始 S00
