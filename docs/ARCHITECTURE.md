# 架构总览（ARCHITECTURE）

> 本文档是 Harness 的"设计宪法"：核心概念、分层、不变量、Loop 设计。**所有阶段的实现都必须符合本文档。**
> 修改本文档中的不变量或分层规则，需要在 [DECISIONS.md](DECISIONS.md) 记录原因。
> 本文档会随阶段推进补充，但**已有的规则不轻易推翻**。
>
> 背景讨论见：[Q002 第一步做什么](qa/Q002-first-step.md)、[Q003 中间件](qa/Q003-middleware.md)、[Q004 内置工具](qa/Q004-builtin-tools.md)、[Q005 Loop 设计](qa/Q005-agent-loop-design.md)。

---

## 1. 一句话定位

**模型是大脑，Harness 是身体、神经和记事本。** 模型只会"看一段文字、回一段文字"；看什么、做什么、记什么、什么时候停，全部由 Harness 负责。

---

## 2. 职责清单

| 职责 | 一句话 | 主要阶段 |
|---|---|---|
| 和模型通信 | 把内部消息翻译成各家 API 的格式，再翻译回来 | S01、S04、S10 |
| 组装上下文 | 决定这一次请求带上哪些内容 | S11~S14 |
| 执行工具 | 把模型的"意图"变成真实的动作 | S03、S15~S18 |
| 控制循环 | 什么时候继续、什么时候停、出错怎么办 | S02、S05~S08 |
| 守住安全 | 什么能做、什么要先问、什么绝对不行 | S19~S21 |
| 保存状态 | 关掉能恢复，改坏能撤销 | S22~S24 |
| 可观测 | 事后能看清楚发生了什么、花了多少钱 | S09、S30 |

---

## 3. 核心概念与术语

> 代码、文档、注释中统一使用以下术语。

| 术语 | 含义 | 首次出现 |
|---|---|---|
| **Message**（消息） | 对话历史中的一条记录，角色为 system / user / assistant / tool 之一 | S01 |
| **ToolCall**（工具调用） | assistant 消息里，模型请求执行某个工具，带有唯一的 `id` | S01 |
| **ToolResult**（工具结果） | 工具执行的结果，通过 `tool_call_id` 和 ToolCall 一一对应 | S01 |
| **Usage**（用量） | 一次模型调用消耗的 token 数 | S01 |
| **Provider**（模型接入） | 负责和某一家模型 API 通信的适配器，例如 OpenAI 兼容接口、Anthropic | S01 |
| **Tool**（工具） | 名字 + 说明 + 参数 schema + 执行函数 + 是否只读 | S03 |
| **Agent** | 一份**不可变的配置**：用哪个 Provider、system prompt、哪些工具、最大轮数 | S02 |
| **RunState**（运行状态） | 一次运行的**可变状态**：消息历史、当前轮数、累计用量 | S02 |
| **run**（一次运行） | 处理一次用户输入，直到停下为止 | S02 |
| **step**（一步） | 一次模型调用，加上它引出的所有工具执行 | S02 |
| **Event**（事件） | Loop 运行过程中对外产出的通知，例如"模型回复了""工具执行完了""运行结束" | S02 |
| **StopReason**（停止原因） | 一次运行为什么停下：完成、轮数用完、被取消、出错、打转、超预算 | S02 |

### Agent 和 RunState 的关系

```mermaid
classDiagram
    class Agent {
        <<不可变配置>>
        name
        provider
        system_prompt
        tools
        max_turns
    }
    class RunState {
        <<可变状态，每次运行一份>>
        messages
        turn
        usage
    }
    class Event {
        <<对外通知>>
    }
    Agent "1" --> "多个" RunState : 同一份配置可以同时跑多次
    RunState --> Event : 运行中不断产出
```

Java 类比：`Agent` 像单例 Bean 的配置，`RunState` 像请求作用域（request scope）里的对象。

---

## 4. 分层与依赖方向

```mermaid
flowchart TD
    subgraph 上层["上层：使用者"]
        CLI["命令行 / 终端 UI<br/>examples/、S29"]
    end
    subgraph 编排层["编排层（后续阶段）"]
        SESS["会话持久化 S22"]
        ORCH["多 Agent 编排 Phase 7"]
    end
    subgraph 核心层["核心层"]
        LOOP["Agent Loop<br/>S02"]
    end
    subgraph 能力层["能力层"]
        PROV["Provider 适配器<br/>S01、S10"]
        TOOLS["工具<br/>S03、S15~S17"]
        CTX["上下文管理<br/>S11~S14"]
    end
    subgraph 数据层["数据层"]
        MSG["消息模型、事件、停止原因<br/>S01、S02"]
    end

    CLI --> LOOP
    SESS --> LOOP
    ORCH --> LOOP
    LOOP --> PROV
    LOOP --> TOOLS
    LOOP --> CTX
    PROV --> MSG
    TOOLS --> MSG
    CTX --> MSG
    LOOP --> MSG
```

**依赖规则**：

1. **只能上层依赖下层**，下层绝不能 import 上层。例如消息模型不能知道 Loop 的存在。
2. **Loop 只依赖接口，不依赖具体实现**：Loop 认识的是"Provider 接口"，不认识"OpenAI 适配器"。测试时塞进 `ScriptedProvider`，生产时塞进真实的适配器。Java 类比：面向接口编程，依赖注入。
3. **数据层不依赖任何人**：它只是一堆数据结构，可以被任何一层使用。

### 包结构（随阶段生长，不提前创建）

```
src/harness/
├── testing/
│   ├── scripted_provider.py  # S00 ✅ 通用的按剧本返回工具（泛型）
│   └── scripted_model.py     # S04 ✅ 完整实现 Provider 接口的假模型（complete + stream）
├── messages.py           # S01 ✅ 消息模型、ToolSpec、ModelRequest / ModelResponse；S04 ✅ 流式增量类型
├── providers/
│   ├── base.py           # S01 ✅ Provider 接口和异常；S04 ✅ 增加 stream()；S05 ✅ 错误分类与 Retry-After 解析
│   ├── sse.py            # S04 ✅ 手写 SSE 解析器（厂商中立）
│   ├── streaming.py      # S04 ✅ 流式拼装器 ResponseAccumulator（厂商中立）
│   └── openai_compat.py  # S01 ✅ OpenAI 兼容适配器；S04 ✅ 流式；S05 ✅ 网络异常翻译；S10 新增 anthropic.py
├── retry.py              # S05 ✅ 指数退避 + 抖动重试器、可共享的限流冷静期（🔗 R02）
├── tools/
│   ├── base.py           # S03 ✅ Tool 定义与 @function_tool（自动 Schema 生成）
│   └── registry.py       # S03 ✅ ToolRegistry（注册、校验、安全分发）；S15~S17 新增内置工具
├── events.py             # S02 ✅ 事件和停止原因；S04 ✅ TextDelta / ToolCallDelta；S05 ✅ ERROR / ModelRetrying
├── loop.py               # S02 ✅ Agent、RunState、run_stream()、run()；S05 ✅ 接入 Retryer 与 ERROR 停止原因
└── context/              # S11~S14 上下文管理
```

> 实际文件划分以实现时为准，原则是"一个模块一个职责"。新的子包在需要时才创建。

---

## 5. 不变量（永远成立的规则）

> 绝大多数 bug 都是某条不变量被破坏了。每条不变量都要有测试守护。

| # | 不变量 | 为什么 | 谁负责守护 |
|---|---|---|---|
| I1 | **消息历史是唯一事实来源**：Agent 的全部状态都能从"消息历史 + 配置"重建 | 断点恢复（S22）、多 Agent 恢复（R07）的前提 | Loop；S22 测试 |
| I2 | **每个 ToolCall 恰好对应一个 ToolResult**：出错、超时、被中断时也要补上 | 否则下一次请求会被 API 拒绝（400） | S03、S07、S11、S22 都要测 |
| I3 | **完整历史只追加，不就地修改**：裁剪和压缩生成的是"发给模型的视图"，完整记录另行保留 | 便于调试、回放、审计 | S11、S12 |
| I4 | **内部格式不依赖任何厂商**：格式转换只发生在 Provider 适配层 | 避免被一家厂商绑死；S10 专门检验 | S01、S10 |
| I5 | **工具出错不让程序崩溃**：错误变成 ToolResult 交给模型 | 让模型自己改正，Loop 能继续跑 | S03、S06 |
| I6 | **没有全局可变状态**：所有可变状态都在 RunState 或显式传入的对象里 | 多个 Agent 实例可以同时存在、互不干扰（R03） | 所有阶段；代码评审 |

---

## 6. Agent Loop 设计

详细讨论见 [Q005](qa/Q005-agent-loop-design.md)，决定记录在 D009。

### 6.1 主流程

```mermaid
stateDiagram-v2
    [*] --> 检查停止条件
    检查停止条件 --> 调用模型: 继续
    检查停止条件 --> [*]: 轮数用完 / 超预算 / 被取消
    调用模型 --> 处理模型回复
    处理模型回复 --> [*]: 没有工具调用（COMPLETED）
    处理模型回复 --> 执行工具: 有工具调用
    执行工具 --> 检查停止条件: 结果追加进历史
```

### 6.2 四条设计规则

1. **配置和状态分开**：`Agent` 不可变，`RunState` 每次运行一份。
2. **返回明确的停止原因**：`StopReason` 枚举，区分"真的完成了"和"被迫停下"。
3. **核心产出事件流**：`run_stream()` 是异步生成器，边跑边产出事件；另有便捷函数 `run()` 只返回最终结果。终端 UI、日志、持久化、子 Agent 进度上报都订阅同一份事件流。
4. **关口是独立函数**：`call_model()`、`execute_tool()` 是独立、命名清楚的函数。
5. **是否执行工具，以 `tool_calls` 是否为空为准，不看 `finish_reason`**：部分兼容实现在有工具调用时也返回 `"stop"`（S01 发现的坑）。
6. **只有完整响应才进历史**（S04）：流式增量事件只用于展示；拿到 `StreamCompleted` 才写入消息历史、累加轮数和用量。流中途断开时历史保持原样。
7. **嵌套异步生成器逐层 `aclosing`**（S04）：`run_stream → call_model → provider.stream` 每一层都用 `contextlib.aclosing()` 包住下一层，调用方提前退出时 HTTP 连接能被及时关闭。
8. **可恢复错误在关口重试，致命 Provider 错误转为 `StopReason.ERROR`**（S05）：`call_model()` 通过显式传入、可共享的 `Retryer` 处理退避重试与 429 冷静期，流式已输出增量后默认不重试以防重复；无法恢复的 `ProviderError` 转为 `StopReason.ERROR` 且保持历史不变，程序 bug 和 `CancelledError` 不被吞掉。

### 6.3 停止原因

| StopReason | 含义 | 引入阶段 |
|---|---|---|
| `COMPLETED` | 模型不再调用工具，自然结束 | S02 ✅ |
| `MAX_TURNS` | 达到最大轮数 | S02 ✅ |
| `TRUNCATED` | 模型回复因输出长度上限被截断（`finish_reason=length`）且无工具调用 | S02 ✅ |
| `EMPTY_RESPONSE` | 模型既未返回有效文字，也未发起工具调用 | S02 ✅ |
| `ERROR` | 无法恢复的错误 | S05 ✅ |
| `CANCELLED` | 用户中断 | S07 |
| `LOOP_DETECTED` | 检测到原地打转 | S08 |
| `BUDGET_EXCEEDED` | 超出 token 或费用预算 | S08 |

> 枚举值随阶段逐步加入，不提前定义用不到的值。

---

## 7. 错误分级

| 级别 | 例子 | 去向 | 阶段 |
|---|---|---|---|
| 工具错误 | 参数不对、文件不存在、命令返回非 0 | 变成 ToolResult 交给模型（I5） | S03、S06 |
| 可恢复的模型调用错误 | 429 限流、5xx、超时 | 重试，对 Loop 主流程透明 | S05 |
| 致命错误 | API Key 错误、预算耗尽 | 停止运行，返回对应的 StopReason | S05、S08 |

**无论走哪条路，都必须保持 I2**：已发出的 ToolCall 必须有对应的 ToolResult。

---

## 8. 横切关注点的处理策略

重试、截断、打转检测、预算、权限……这些"到处都要插一脚"的逻辑：

- **当前策略（D008）**：不搭建中间件框架。每个关注点写成独立的函数或类，在 Loop 中**显式调用**，控制流一眼能看清。
- **复盘时机**：S08 完成后评估 Loop 是否臃肿，必要时安排"重构为中间件"的学习环节。

---

## 9. 并发模型

- 全部 I/O 使用 asyncio（D002）。
- **每个 task 都必须有明确的"主人"**：谁创建，谁负责等待它结束、在需要时取消它。不允许出现没人管的孤儿 task。
- **取消必须能传递**：父任务被取消时，它启动的子任务也要被取消（S07、R07）。
- **故障隔离**：一个子任务失败，是否影响兄弟任务，必须是显式的设计决定，不能依赖默认行为（注意 `TaskGroup` 默认会取消所有兄弟任务）。

---

## 10. 本文档的维护

- 每个阶段完成时，如果引入了新的核心概念、改变了分层，要同步更新本文档。
- 不变量（第 5 节）只增不删；确实要修改时，必须在 DECISIONS.md 记录原因。
