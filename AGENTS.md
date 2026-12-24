# AGENTS.md：本仓库的 Agent 工作守则

> **任何 AI Agent 在本仓库动手之前，必须先读完本文件，再读 [docs/PROGRESS.md](docs/PROGRESS.md) 确认当前阶段。**
> 本文件的优先级高于 Agent 自身的默认习惯。修改本文件需要用户明确同意。

---

## 0. 这个项目是什么

一个**以学习为目的**、从 0 到 1 手写的 AI Agent Harness，也就是像 Claude Code、Codex CLI、Gemini CLI 那样包在大模型外面的运行框架。

- **目标**：把业界框架踩过的坑**逐个复现、逐个解决、逐个讲清楚**。
- **不是目标**：做出最强、最全、最快的产品。
- **用户背景**：Java 工程师，已有 LLM 和 Agent Loop 基础；Python 是第二熟练的语言。
- **一句话原则**：**清晰 > 简洁 > 功能多 > 性能**。

---

## 1. 每次会话开工前必做

1. 读 [docs/PROGRESS.md](docs/PROGRESS.md)，找到**当前阶段**（例如 `S03`）。
2. 读 [docs/ROADMAP.md](docs/ROADMAP.md) 中该阶段的：目标、要踩的坑、交付物、验收标准。
3. 读 [docs/DECISIONS.md](docs/DECISIONS.md)，避免推翻已经做过的决定。
4. 读 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，确保实现符合核心概念、分层和不变量。
5. 只做当前阶段的事。**需求和目标不清楚就问用户，不要猜；技术细节按第 7 节的决策规则处理。**
6. [docs/BACKLOG.md](docs/BACKLOG.md) 是需求池。**需求池里的需求在拆进 ROADMAP 之前不得实现**，但设计当前阶段时要留意别把路堵死。

---

## 2. 范围纪律（最重要，违反即视为跑偏）

1. **只实现当前阶段的内容。** 发现需要后续阶段的能力时，用最简单的占位实现，并写注释 `# TODO(S12): 这里将在 S12 自动压缩阶段替换`，**不要提前实现**。
2. **不得擅自修改路线。** 觉得阶段划分不合理，在回复里提出建议；用户同意后再改 ROADMAP，并在 DECISIONS.md 记一条。
3. **不做"顺手优化"。** 和当前阶段学习目标无关的重构、性能优化、花哨功能一律不做。
4. **阶段完成 = 四件套全部完成**：
   - 代码（`src/harness/`）
   - 测试（`tests/`，每个"坑"至少一个复现测试）
   - 阶段文档（`docs/stages/Sxx-<slug>.md`，按 [_TEMPLATE.md](docs/stages/_TEMPLATE.md) 写）
   - 更新 [docs/PROGRESS.md](docs/PROGRESS.md)
5. **阶段完成后自动提交并停下来。** 五项验收检查（`pytest`、`ruff check`、`ruff format --check`、`pyright`、`mkdocs build --strict`）全部通过，且用 `git status` 确认无 `.env` 或敏感文件被暂存后，自动 `git commit` 并推送到 `origin/main`（见 DECISIONS D015）。随后停下来向用户汇报，等用户确认后才能进入下一阶段。
6. **小步走。** 单个阶段新增的 `src/` 代码建议不超过约 500 行（不含测试和注释）。超了说明阶段切大了，先和用户商量拆分。
7. **遵守预留要求，按时提醒。** ROADMAP 里标了 `🔗 为多 Agent 预留` 的阶段，实现时必须满足预留要求。每次阶段汇报都要检查 PROGRESS.md 的"待办提醒"表，到了时机必须主动提醒用户。

---

## 3. 技术约束

### 3.1 语言与工具链

| 项 | 约定 |
|---|---|
| 语言 | Python ≥ 3.12 |
| 包管理 | `uv`（`uv sync`、`uv run`） |
| 目录结构 | src layout：`src/harness/`，测试在 `tests/`，可运行示例在 `examples/` |
| 类型检查 | `pyright`（standard 模式），**所有函数签名必须有类型注解** |
| Lint / 格式化 | `ruff check` + `ruff format` |
| 测试 | `pytest` + `pytest-asyncio` |
| 并发模型 | `asyncio`（理由见 DECISIONS D002） |

### 3.2 依赖白名单

只允许以下运行时依赖，**新增依赖必须先征得用户同意，并记入 DECISIONS.md**：

- `httpx`：HTTP 和 SSE 流式请求
- `pydantic`：数据模型、参数校验、JSON Schema 生成
- `rich`、`prompt_toolkit`：仅在终端 UI 相关阶段引入

**明确禁止**在 `src/` 中使用：LangChain、LlamaIndex、LiteLLM、任何现成的 Agent 框架、各厂商官方 SDK（如 `openai`、`anthropic`）。
理由：本项目要亲手面对线上协议的细节（见 DECISIONS D003）。官方 SDK 可以在 `scratch/` 里拿来**对照学习**，但不能进入 `src/`。

### 3.3 代码风格（为学习服务）

- **显式优于巧妙**：不用元类、不用深层继承、不用炫技的装饰器链。优先用函数、`dataclass` 和 pydantic `BaseModel`。
- **接口**用 `typing.Protocol` 或 `abc.ABC`，第一次出现时在注释里给出 Java 类比（例如"相当于 Java 的 interface"）。
- **命名**：标识符用英文，注释和文档用中文。
- **不要提前抽象**：只有一个实现时不要建工厂、不要建注册中心，等第二个实现出现再抽象。

---

## 4. 注释规范（必须遵守）

### 4.1 模块文件头

每个 `.py` 文件开头必须有模块 docstring，固定包含以下几段：

```python
"""
<一句话说明这个模块是干什么的>

所属阶段：S03 工具系统
解决的坑：
  - 模型幻觉出不存在的工具名
  - 模型给出的参数不是合法 JSON
设计要点：
  - <关键设计，1~3 条>
业界参考：
  - <框架名>：<对应做法，能给出文件路径或链接更好>
"""
```

### 4.2 行内标签

关键位置用以下固定标签，方便以后 `grep` 回顾：

| 标签 | 用途 | 示例 |
|---|---|---|
| `# 为什么：` | 解释设计动机 | `# 为什么：错误要作为 tool_result 回传，让模型自己改正，而不是让程序崩溃` |
| `# 坑：` | 标注这里防的是哪个坑 | `# 坑：tool_call 没有对应的 tool_result，下一次请求会被 API 拒绝（400）` |
| `# 参考：` | 指向业界实现 | `# 参考：Aider 的 SEARCH/REPLACE 编辑格式` |
| `# 取舍：` | 说明放弃了什么、为什么 | `# 取舍：先用字符数估算 token，精确计数留到 S09` |
| `# TODO(Sxx)：` | 留给后续阶段 | `# TODO(S07)：这里需要处理用户中断` |

### 4.3 asyncio 注释要求（用户对 asyncio 不熟，必须遵守）

1. 每个模块里**第一次**用到下表中的 asyncio API 时，要注释说明它的作用，并给出 Java 类比。
2. 有并发行为的地方用 `# 并发：` 标签说明：谁和谁在同时跑、哪里会切换、哪里可能被取消。
3. 每个 `create_task` 都要注释**这个 task 由谁负责等待和取消**，防止出现没人管的孤儿 task。
4. 捕获 `CancelledError` 时必须注释为什么捕获，并且默认要重新抛出。

| asyncio | Java 类比 | 注意 |
|---|---|---|
| `async def` 函数 | 返回 `CompletableFuture` 的方法 | 调用时**不会立即执行**，要 `await` 或 `create_task` 才会跑 |
| `await x` | `future.get()` | 只挂起当前协程，不阻塞线程 |
| `asyncio.create_task` | `executor.submit` / `supplyAsync` | 必须保存引用，否则可能被垃圾回收 |
| `asyncio.gather` | `CompletableFuture.allOf` | 默认一个失败不会取消其他任务 |
| `asyncio.wait(FIRST_COMPLETED)` / `as_completed` | `ExecutorCompletionService.take()` | 谁先完成先拿谁 |
| `asyncio.TaskGroup` | JDK 21 `StructuredTaskScope`（预览） | 一个任务失败会**取消所有兄弟任务** |
| `asyncio.Queue` | `BlockingQueue` | |
| `asyncio.Event` | 近似 `CountDownLatch(1)` | |
| `asyncio.Semaphore` | `Semaphore` | |
| `asyncio.timeout` / `wait_for` | `future.get(timeout)` / `orTimeout` | 超时是通过取消实现的 |
| `task.cancel()` | `future.cancel(true)` | 会在下一个 `await` 点抛出 `CancelledError` |

### 4.4 注释的度

- 注释讲**为什么**，不要逐行复述代码**做了什么**。
- 业界参考必须真实可查。**不确定的引用要标注【待核实】，严禁编造文件路径、函数名或行为。**

---

## 5. 测试规范

1. **测试不访问真实网络。** 统一使用 `S00` 实现的脚本化假模型（`ScriptedProvider`），按预设剧本返回响应。
2. **每个"坑"至少一个复现测试**，命名为 `test_pitfall_<描述>`，例如 `test_pitfall_dangling_tool_call_after_interrupt`。测试的 docstring 用中文写清楚：这个坑是什么，不处理会怎样。
3. 涉及文件系统和 Shell 的测试，只能在 `tmp_path` 临时目录里操作，**禁止在用户真实目录里执行破坏性命令**。
4. 需要调用真实模型的验证放在 `examples/` 里，由用户手动运行。API Key 只能从环境变量读取，**严禁写进代码或提交到仓库**。

---

## 6. 文档规范

- 每个阶段一份文档：`docs/stages/Sxx-<slug>.md`，严格按 [_TEMPLATE.md](docs/stages/_TEMPLATE.md) 的结构写。
- 新增阶段文档后，必须在 `mkdocs.yml` 的 `nav` 里登记。阶段文档里的源码路径用反引号书写，不写成链接（见 DECISIONS D007）。
- 阶段验收时必须跑通：`uv run pytest`、`uv run ruff check`、`uv run ruff format --check`、`uv run pyright`、`uv run mkdocs build --strict`。
- 文档要让**三个月后的用户**不看代码也能看懂：这个坑是什么、业界怎么解决、我们怎么做、为什么这样取舍。
- 多用图（mermaid）、表格、对比。少写空话。
- 重要的技术选择写进 [docs/DECISIONS.md](docs/DECISIONS.md)。
- **用户提出的有长期价值的问题**（概念、设计、"为什么"类问题），回答后整理成 `docs/qa/Qxxx-<slug>.md`，并登记到 `docs/qa/index.md` 和 `mkdocs.yml` 的 `nav`。一次性的操作问题不收录。

---

## 7. 与用户沟通

- 用**中文**回复，默认用 ELI5（像给五岁小孩讲）的方式解释；用户要求时再深入。
- 适合时用 Java 做类比（例如 `asyncio.Task` 类似 `CompletableFuture`）。
- 阶段完成时的汇报格式：**做了什么 → 学到了哪些坑 → 怎么验证的 → 下一阶段是什么**。

### 决策规则（见 DECISIONS D011）

用户正在学习，很多技术细节无从判断。所以：

- **技术细节 Agent 直接决定**：给出结论并执行，在 DECISIONS.md 记录理由，标注"Agent 推荐，用户未反对"。不要把"选 A 还是选 B"这类技术选择抛给用户。
- **只有这些事才问用户**：学习目标和范围、路线顺序调整、新增运行时依赖、修改本文件、花钱或访问外部账号的操作。
- 不得不问时，必须附带推荐答案和 ELI5 解释。
- 用户对某个设计提出质疑时，要认真对待，给出有证据的结论，而不是把问题再抛回去。
