# Q003：LangChain 的 Middleware 是什么？我们要不要？

> 提问日期：2026-12-24　｜　相关阶段：S02~S08、S24　｜　相关需求：[BACKLOG R09](../BACKLOG.md)

---

## 一句话答案

Middleware（中间件）就是**在 Agent Loop 的几个固定关口上，插入可插拔逻辑**的机制。对 Java 工程师来说，它就是 Servlet Filter、Spring `HandlerInterceptor`、AOP 环绕通知（`@Around`）那一套思路。

**值得要，但不是第一天就要。** 等出现第二个横切关注点（比如"重试"之后又来了"输出截断"）时再引入。

## 打个比方

机场的旅客路线是固定的：值机 → 安检 → 登机。Middleware 就是在每个关口加设的检查站：可以加、可以撤、可以调整顺序，**而不用改旅客路线本身**。

---

## LangChain v1 的中间件长什么样

LangChain v1 用 `create_agent(..., middleware=[...])` 创建 Agent，中间件可以挂在以下关口：

| 钩子 | 什么时候触发 | 类型 | Java 类比 |
|---|---|---|---|
| `before_agent` | 整次运行开始时，只触发一次 | 节点式 | 请求级的 `preHandle` |
| `before_model` | **每次**调用模型之前 | 节点式 | `preHandle` |
| `wrap_model_call` | 包住模型调用本身 | 环绕式 | `@Around` / `Filter.doFilter(chain)` |
| `after_model` | 每次模型返回之后 | 节点式 | `postHandle` |
| `wrap_tool_call` | 包住**每一次**工具执行 | 环绕式 | `@Around` |
| `after_agent` | 整次运行结束时，只触发一次 | 节点式 | `afterCompletion` |

两种类型的区别：

- **节点式（before / after）**：在关口上"看一眼、改一改"状态，例如往上下文里注入一段说明、统计用量。
- **环绕式（wrap）**：拿到"下一步"的调用句柄（handler），**自己决定调不调、调几次**。重试（调多次）、降级（失败后换模型）、缓存（直接返回不调用）、拦截（拒绝执行）都靠它。

### 洋葱模型

多个中间件一层套一层，像洋葱：

```mermaid
flowchart LR
    L["Agent Loop"] --> A["中间件 A<br/>（外层）"]
    A --> B["中间件 B<br/>（内层）"]
    B --> M["真正的模型调用"]
    M -. 返回 .-> B
    B -. 返回 .-> A
    A -. 返回 .-> L
```

请求从外往里穿，结果从里往外穿。所以 **before 类钩子按注册顺序执行，after 类钩子按相反顺序执行**。

---

## 一个重要发现：我们路线里一大半的坑，在 LangChain 里都是一个中间件

| LangChain 内置中间件 | 解决什么 | 本项目对应阶段 |
|---|---|---|
| `ModelRetryMiddleware` | 模型调用失败时指数退避重试 | S05 |
| `ModelFallbackMiddleware` | 主模型失败时切换到备用模型 | S05 / R08 |
| `ToolRetryMiddleware` | 工具执行失败时重试 | S06 |
| `ModelCallLimitMiddleware` / `ToolCallLimitMiddleware` | 限制调用次数，防死循环、防烧钱 | S08 |
| `ContextEditingMiddleware` | 清理旧的工具输出 | S11 |
| `SummarizationMiddleware` | 快超限时自动压缩历史 | S12 |
| `HumanInTheLoopMiddleware` | 敏感工具执行前暂停，等人审批 | S19 |
| `PIIMiddleware` | 识别并处理个人敏感信息 | 和 S21 相关 |
| `LLMToolSelectorMiddleware` | 工具太多时，先用小模型挑出相关工具 | S25（工具爆炸） |
| `TodoListMiddleware` | 给 Agent 加上任务规划能力 | S27 |
| `ShellToolMiddleware` / `FilesystemFileSearchMiddleware` | 提供 Shell 和文件搜索能力 | S15、S17 |
| `LLMToolEmulator` | 用 LLM 模拟工具执行，用于测试 | 类似 S00 的测试替身思路 |

> 这说明中间件是一个**组织"坑的解法"的好骨架**：每个坑的解法都是一个独立、可插拔的模块，Loop 本身保持干净。

---

## 其他框架：同一个思想，不同的名字

| 框架 | 叫法 | 特点 |
|---|---|---|
| LangChain v1 | Middleware | 节点式 + 环绕式两类钩子，内置中间件最丰富 |
| Google ADK | Callbacks + Plugins | `before/after_agent`、`before/after_model`、`before/after_tool` 六个回调；before 回调返回非空值就能跳过真实调用（例如直接返回缓存）。跨多个 Agent 复用的逻辑推荐打包成 Plugin |
| OpenAI Agents SDK | Hooks + Guardrails | `RunHooks` / `AgentHooks` 主要用于**观察**（日志、计费）；Guardrails 专门用于**拦截**，触发"绊线"（tripwire）就中止运行 |
| Claude Code | Hooks | `PreToolUse`、`PostToolUse`、`UserPromptSubmit`、`Stop` 等事件，执行的是**用户配置的外部命令**，通过退出码和输出决定放行还是阻止 |

### Middleware 和 Hooks（S24）的区别

| | Middleware | Hooks（S24） |
|---|---|---|
| 谁来写 | 框架开发者，写在进程内的代码 | 最终用户，在配置文件里指定外部脚本 |
| 能力 | 能改任何东西 | 只能通过约定的协议（退出码、JSON 输出）影响流程 |
| 信任程度 | 可信 | 不完全可信，需要超时和隔离 |
| 关系 | 底层机制 | 可以实现为"一个调用外部脚本的中间件" |

---

## 中间件自己的坑（这些就是学习点）

1. **顺序敏感**：`Retry(Fallback(调用))` 和 `Fallback(Retry(调用))` 行为完全不同。前者每次重试都会先试主模型再试备用模型；后者把主模型重试到放弃，才切换到备用模型。
2. **破坏不变量**：中间件改消息时，删掉了某个 tool_call 却留下了它的 tool_result（或反过来），下一次请求直接 400。
3. **隐形的控制流**：逻辑分散在各个中间件里，出了问题不知道是谁干的，需要靠 trace 记录"哪个中间件做了什么"。
4. **状态共享**：中间件实例里存了状态，多个 Agent 共用同一个实例时就会串台（🔗 R03）。状态应该放在每次运行自己的状态对象里。
5. **流式和环绕式冲突**：模型已经流式输出了一半，环绕式的重试中间件决定重来，用户会看到重复内容（S05 的坑）。
6. **过度抽象**：只有一个关注点时就上中间件框架，反而让代码更难懂。

---

## 对本项目的建议

1. **S02~S04 不引入中间件框架**，但 Loop 要写出清晰的"关口"：调用模型、执行工具都是独立的、命名清楚的函数，方便以后在这些位置插入中间件。
2. **在出现第二个横切关注点时引入**：S05（重试）和 S06（输出截断）是最自然的时机。
3. **一开始只做两个环绕式钩子**：`wrap_model_call` 和 `wrap_tool_call`。重试、降级、调用次数限制、输出截断、权限审批都能用它们实现。确实需要时再加 before / after。
4. 已作为 **R09** 记入[需求池](../BACKLOG.md)。**最终结论见下方"追问"：暂不搭建中间件框架（D008）。**

---

## 追问：真的有必要用中间件吗？

> 追问日期：2026-12-24　｜　结论已记为 [DECISIONS D008](../DECISIONS.md)　｜　LangChain 为什么需要它，详见 [Q006](Q006-why-langchain-middleware.md)

### 一句话答案

**对我们来说，现在没必要。** 中间件主要解决的是"**别人**不改我的源码，也能定制我的框架"，这是写通用库的人才有的问题。我们自己拥有全部源码，想加功能直接改 Loop 就行。

### 打个比方

- LangChain 像**出租的房子**：房东（LangChain）不允许租客（使用者）砸墙，所以要预先在墙上留好很多插座（中间件挂载点），租客只能插电器。
- 我们是**自己的房子**：想加一个开关，直接拉线就行，不需要预先布满插座。

### 证据：成熟的 Harness 很多都没有通用中间件框架

| 框架 | 有没有通用中间件 | 横切逻辑怎么写 |
|---|---|---|
| LangChain v1 | 有 | 中间件，因为它是给很多人用的通用库 |
| OpenAI Agents SDK | 没有 | 只有用于观察的 Hooks 和用于拦截的 Guardrails |
| Codex CLI | 据目前了解没有【待核实】 | 重试、压缩、审批等逻辑直接写在核心循环里 |
| mini-swe-agent | 没有 | 极简，没有任何扩展机制 |

### 不用中间件的代价

如果 Phase 2 里重试、输出截断、中断、死循环检测、预算控制全部堆进 Loop，Loop 函数可能膨胀成几百行。到那时候：

- 你会**亲身感受到**"Loop 越来越乱"的痛。
- 再把它重构成中间件，你会真正明白中间件**为什么存在、解决了什么问题**。

这比一开始就照着 LangChain 搭一个中间件框架学得更深。

### 最终决定

1. **不预先搭中间件框架。** 每个坑的解法写成独立、命名清楚的函数或类，在 Loop 里**显式调用**，控制流一眼能看清。
2. **Phase 2 结束时（S08 完成后）复盘一次**：如果 Loop 确实已经臃肿，就安排一次"重构为中间件"的学习环节；如果不臃肿，就继续不用。
3. 这个复盘已经登记在 [PROGRESS.md](../PROGRESS.md) 的待办提醒里，不会忘。
