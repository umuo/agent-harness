# Q005：Agent Loop 怎么设计？

> 提问日期：2026-12-24　｜　相关阶段：S02、S04、S05~S08　｜　相关问答：[Q003 Middleware](Q003-middleware.md)

---

## 一句话答案

循环本身很简单，你已经会写。**设计的关键是回答 5 个问题**：状态放在哪、什么时候停、怎么向外汇报、错误往哪里走、在哪里留扩展口。

## 打个比方

工厂流水线。让传送带转起来不难，难的是：

- 原料和半成品放在哪？（**状态**）
- 什么情况下停线？（**终止条件**）
- 车间外的人怎么知道里面进展如何？（**事件汇报**）
- 出了次品怎么处理？（**错误分级**）
- 以后要加新工位，加在哪里？（**扩展口**）

---

## 先看最朴素的版本

```python
messages = [system, user_input]
while True:
    response = call_model(messages)
    messages.append(response)
    if not response.tool_calls:
        break  # 模型不再调用工具，就算完成
    for call in response.tool_calls:
        messages.append(execute_tool(call))
```

这就是所有 Agent 的骨架。下面 5 个问题，都是在这个骨架上做设计。

---

## 问题 1：状态放在哪？

**把"配置"和"状态"分开。**

| | Agent（配置） | Run（运行状态） |
|---|---|---|
| 内容 | 模型、system prompt、工具列表、最大轮数 | 消息历史、当前轮数、累计用量 |
| 可变性 | 不可变，可复用 | 每次运行一份，随运行变化 |
| Java 类比 | 单例 Bean 的配置 | 请求作用域（request scope）里的对象 |

好处：

- 同一个 Agent 定义可以**同时跑多个 Run**，这正是多 Agent 需要的（🔗 R03）。
- 持久化（S22）只需要保存 Run。
- 测试时可以构造任意 Run 状态，从中间开始测。

业界参考：OpenAI Agents SDK 把 `Agent`（配置）、`Runner.run()`（执行）和 `RunResult`（结果）分开。

---

## 问题 2：什么时候停？

### 停止原因要明确返回

| 停止原因 | 含义 | 对应阶段 |
|---|---|---|
| `COMPLETED` | 模型不再调用工具，自然结束 | S02 |
| `MAX_TURNS` | 达到最大轮数被截停 | S02 |
| `CANCELLED` | 用户中断 | S07 |
| `ERROR` | 无法恢复的错误 | S05 |
| `LOOP_DETECTED` | 检测到原地打转 | S08 |
| `BUDGET_EXCEEDED` | 超出 token 或费用预算 | S08 |

**为什么必须返回停止原因**：调用方需要区分"真的做完了"和"被迫停下"。在多 Agent 场景下这一点尤其关键：子 Agent 因为轮数用完而停下，如果只返回最后一句话，主 Agent 会误以为它完成了任务。

### 自然结束 vs 显式"完成"工具

| | 自然结束 | 显式完成工具 |
|---|---|---|
| 做法 | 模型不再调用工具就结束 | 模型必须调用 `finish` / `submit` 之类的工具才算完成 |
| 代表 | Claude Code、Codex、OpenAI Agents SDK 默认行为 | SWE-agent（submit）、OpenHands（finish） |
| 优点 | 简单、自然 | "完成"的意图明确，可以附带结构化的结果 |
| 缺点 | 模型可能聊着聊着就停了，任务其实没做完 | 多一个工具；模型忘了调用就会一直跑到轮数上限 |

**建议**：交互式的主 Agent 用自然结束；多 Agent 阶段的子 Agent 可以考虑用显式完成工具交回结构化结果，方便主 Agent 验收（R06）。

---

## 问题 3：怎么向外汇报？

两种接口风格：

- **只返回最终结果**：`result = await run(agent, input)`，简单，但运行过程中外面什么都看不到。
- **产出事件流**：Loop 每做一件事就"吐"出一个事件（模型说了一段话、开始调用工具、工具返回、运行结束……），外面边跑边看。

**建议用事件流做核心，再包一个只返回结果的便捷函数。** 因为后面很多模块都要"边跑边看"：

```mermaid
flowchart LR
    L["Agent Loop<br/>（产出事件流）"] --> UI["终端界面 S29"]
    L --> LOG["日志与 trace S30"]
    L --> P["持久化 S22"]
    L --> H["Hooks S24"]
    L --> PR["子 Agent 进度上报 R05"]
    L --> R["便捷函数 run()<br/>只取最终结果"]
```

- Python 里用**异步生成器**（`async def` 函数里写 `yield`）实现。Java 类比：近似 Reactor 的 `Flux`，或者一个"每次取下一个元素时可以 await"的 `Iterator`。
- 业界参考：OpenAI Agents SDK 的 `Runner.run_streamed()` 配合 `stream_events()`；Claude Agent SDK 的 `query()` 返回异步迭代器；Codex CLI 的核心通过事件队列向界面推送事件。
- 坑预告：异步生成器在被中途放弃时的清理和取消比较微妙，S07 会专门处理。

---

## 问题 4：错误往哪里走？

把错误分成三级，各走各的路：

| 级别 | 例子 | 去向 | 阶段 |
|---|---|---|---|
| 工具错误 | 参数不对、文件不存在、命令返回非 0 | 变成 tool_result 交给模型，让它自己改正 | S03、S06 |
| 可恢复的模型调用错误 | 429 限流、5xx、超时 | 交给重试层，对 Loop 透明 | S05 |
| 致命错误 | API Key 错误（401）、预算耗尽 | 停止循环，返回 `ERROR` 等停止原因 | S05、S08 |

**无论走哪条路，消息历史都必须保持合法**：比如已经发出的 tool_call 必须补上 tool_result，否则下次请求（包括恢复会话后的请求）会被 API 拒绝。

---

## 问题 5：在哪里留扩展口？

骨架里有 4 个天然的关口，正好对应中间件的挂载点（见 [Q003](Q003-middleware.md)）：

```mermaid
stateDiagram-v2
    [*] --> 检查停止条件
    检查停止条件 --> 调用模型: 继续
    检查停止条件 --> [*]: 轮数/预算/中断
    调用模型 --> 处理模型回复
    处理模型回复 --> [*]: 没有工具调用（COMPLETED）
    处理模型回复 --> 执行工具: 有工具调用
    执行工具 --> 检查停止条件: 结果追加进历史
```

- "调用模型"前后 → `before_model` / `wrap_model_call` / `after_model`
- "执行工具"的每一次 → `wrap_tool_call`

S02 不需要做中间件框架，但要让这几个关口都是**独立、命名清楚的函数**。

---

## 其他值得提前想清楚的点

1. **术语要统一**：建议约定 **run**（处理一次用户输入直到停下）、**step**（一次模型调用加上它引出的工具执行）。不同框架用词不一，例如 OpenAI Agents SDK 的 `max_turns` 实际上数的是模型调用次数。我们会在架构文档里写死定义。
2. **一轮多个工具调用**：S02 先按顺序执行，S18 再做并行。结果必须按 tool_call 的顺序和 ID 对应。
3. **运行中插话**：Claude Code、Codex 允许用户在 Agent 干活时继续输入，新消息排队，等到"轮次边界"再插进去。这和 R04 里"子 Agent 结果在轮次边界注入主 Agent"是**同一个机制**。已在需求池 R04 中备注。
4. **为什么不做成图（像 LangGraph）**：图适合固定的工作流；Agent Loop 只是"模型节点 ↔ 工具节点"两个节点的循环，用 while 循环表达更直观，学习时也更容易看懂。顺带一提，LangChain v1 的 `create_agent` 底层就是建在 LangGraph 上的。

---

## 设计草图（不是最终代码）

```python
@dataclass(frozen=True)
class Agent:  # 配置：不可变，可复用
    name: str
    provider: Provider
    system_prompt: str
    tools: list[Tool]
    max_turns: int = 20


@dataclass
class RunState:  # 状态：每次运行一份
    messages: list[Message]
    turn: int = 0


async def run_stream(agent: Agent, state: RunState) -> AsyncIterator[Event]:
    while True:
        if state.turn >= agent.max_turns:
            yield RunFinished(StopReason.MAX_TURNS)
            return
        reply = await call_model(agent, state.messages)  # 扩展口：wrap_model_call
        state.messages.append(reply)
        yield AssistantReplied(reply)
        if not reply.tool_calls:
            yield RunFinished(StopReason.COMPLETED)
            return
        for call in reply.tool_calls:
            result = await execute_tool(agent, call)  # 扩展口：wrap_tool_call
            state.messages.append(result)
            yield ToolFinished(result)
        state.turn += 1
```

## 对 S02 的建议（✅ 已采纳，见 DECISIONS D009）

1. Agent（配置）和 RunState（状态）分开。
2. 返回明确的停止原因（`StopReason` 枚举）。
3. 从 S02 起 Loop 就产出事件流：S02 只有粗粒度事件，S04 再加入流式的增量事件。避免 S04 时再改 Loop 的接口。
4. 调用模型、执行工具写成独立、命名清楚的函数，作为以后的中间件挂载点。
