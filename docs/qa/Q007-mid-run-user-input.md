# Q007：Agent 正在干活时用户又发了消息，框架是怎么处理的？

> 提问日期：2026-12-25　｜　相关阶段：S07 中断与取消、Phase 7 多 Agent　｜　相关需求：[BACKLOG R04、R11](../BACKLOG.md)

---

## 一句话答案

模型"正在想"的那一刻是**听不到你说话的**。框架能做的只有两件事：

1. **等到下一个"轮次边界"再把你的话塞进去**（插话 / steering）：当前这次模型调用和这一批工具执行完之后，把你的消息追加进对话历史，模型下一步就能看到。你在反重力里感受到的"没有排队、很快就被看到"，就是这种。
2. **立刻打断，丢掉进行中的这一步，带着你的新消息重来**（打断 / interrupt），比如按 Esc 或 Ctrl+C。

此外还有"排到整个任务结束后再处理"（排队 / enqueue）、"直接拒绝"（reject）、"撤销刚才的进度再重来"（rollback）这几种策略。

## 打个比方

模型就像一个**正在打电话的同事**，一次模型调用就是一通电话：电话一旦拨出去，内容就定了，中途改不了。

- **插话**：你在他桌上贴一张便利贴。他挂了这通电话、看一眼桌子就能看到，然后带着新信息打下一通。
- **打断**：你直接按掉他的电话，跟他说"先别打了，听我说"。这通电话说到一半的内容就浪费了。
- **排队**：你把便利贴压在一摞文件最底下，等他把整个任务全部做完才会看到。

## 为什么模型"在想的时候"听不到

一次模型调用就是一个 HTTP 请求：请求发出去的那一刻，输入（整段对话历史）就封好了。模型在生成回答时，输入不可能再变。

所以无论哪个框架，"让模型知道你的新消息"只有两条路：

- **等这次调用结束**，下一次调用时把新消息放进输入里（插话）；
- **取消这次调用**，带着新消息重新发一次（打断）。

---

## 五种处理策略

LangGraph 部署平台把"用户在 Agent 没跑完时又发消息"这种情况叫 **double texting**（连发消息），提供了 `reject`、`enqueue`、`interrupt`、`rollback` 四种策略。再加上 Claude Code、Codex 这类编程 Agent 常用的"插话"，一共五种：

| 策略 | 正在进行的这一步 | 新消息 | 优点 | 缺点 |
|---|---|---|---|---|
| **拒绝**（reject） | 继续跑完 | 直接拒收（例如返回 409） | 最简单、最安全 | 用户体验差 |
| **排队**（enqueue） | 继续跑完**整个任务** | 任务结束后作为下一轮输入 | 不会打乱正在进行的工作 | 想纠正方向时要等很久，可能白跑一大段 |
| **插话**（steer） | 跑完**当前这一步** | 在下一个轮次边界插入对话历史 | 能及时纠偏，又不浪费已完成的工作 | 实现最复杂（见下文的坑） |
| **打断**（interrupt） | 立刻取消 | 带着新消息从当前状态重新开始 | 响应最快 | 进行中那一步的成本浪费；处理不好会留下悬空的工具调用 |
| **回滚**（rollback） | 立刻取消，并撤销这次运行的全部进度 | 从运行开始前的状态重新开始 | 不会留下半截状态 | 已经做的工作全部丢掉 |

![同一时刻发来的消息：五种策略分别什么时候处理](../assets/q007/strategies.gif)

### 用 request body 里的 `messages` 一眼对比五种策略

假设现在正在执行第 2 个工具 `c2`（`run_tests`），用户突然发来 `"改用 Python 3.12"`。**接下来发出的下一次 `POST /v1/chat/completions` 请求体**里，`messages` 分别长这样：

- **拒绝（reject）**：直接给前端报错（409），新消息丢弃，`messages` 不变。
- **排队（enqueue）**：本次 Request #2 的 `messages` 里**没有**新消息；一直等到模型给出最终 `assistant` 回复、整轮任务结束，下一轮新请求的 `messages` 末尾才追加 `{"role": "user", "content": "改用 Python 3.12"}`。
- **插话（steer）**：等 `c2` 跑完把它的 `tool` 写进数组，Request #2 的 `messages` 立刻带上新消息：

```json
{
  "messages": [
    {"role": "user", "content": "帮我修测试"},
    {"role": "assistant", "tool_calls": [{"id": "c1", "name": "read_file"}, {"id": "c2", "name": "run_tests"}]},
    {"role": "tool", "tool_call_id": "c1", "content": "源码…"},
    {"role": "tool", "tool_call_id": "c2", "content": "3 failed"},
    {"role": "user", "content": "【中途补充】改用 Python 3.12"}
  ]
}
```

- **打断（interrupt）**：立刻取消正在跑的 `c2`，但不能直接删掉 `c2`（否则缺配对会 400！），所以先补一条假的 `tool` 占位，再紧跟用户新消息发 Request #2：

```json
{
  "messages": [
    {"role": "user", "content": "帮我修测试"},
    {"role": "assistant", "tool_calls": [{"id": "c1", "name": "read_file"}, {"id": "c2", "name": "run_tests"}]},
    {"role": "tool", "tool_call_id": "c1", "content": "源码…"},
    {"role": "tool", "tool_call_id": "c2", "content": "[用户已中断，未执行完]"},
    {"role": "user", "content": "改用 Python 3.12"}
  ]
}
```

- **回滚（rollback）**：把这一轮发出的 `assistant` 和所有 `tool` 全删掉，退回起点带着新要求重发：

```json
{
  "messages": [
    {"role": "user", "content": "帮我修测试"},
    {"role": "user", "content": "改用 Python 3.12"}
  ]
}
```

### 各家产品怎么做

| 产品 | 做法 |
|---|---|
| Claude Code | Agent 工作时输入消息并回车，消息先显示为"待处理"，等**当前这批工具调用结束**后插进同一轮里（插话）；按 Esc 立即打断。如果卡在一个很长的工具（比如跑完整测试套件）里，消息要等这个工具结束 |
| Codex CLI | 工作时回车：在下一个步骤插入当前这一轮（插话）；按 Tab：排到当前任务结束后作为新的一轮（排队）【快捷键细节随版本可能变化，待核实】 |
| Gemini CLI | 消息队列：工作时输入的消息先存起来，当前这轮结束后自动作为下一轮发出（排队）。社区反馈过排队消息插错位置的竞态问题 |
| LangGraph 平台 | 通过 `multitask_strategy` 参数在 reject / enqueue / interrupt / rollback 中选择，默认 enqueue |
| 反重力（你正在用的） | 从我（Agent）这一侧看：你在我干活时发的消息，会在我**下一步开始时**送到我面前，也就是当前这批工具调用返回之后。所以属于插话。点"停止"则是打断 |

> 注意：插话和排队的区别不在于"有没有队列"，两者都有队列。区别在于**队列在什么时候被取出来**：插话是每一步都看一眼，排队是整个任务做完才看。

---

## 插话的流程（以 `messages` 请求体为例）

![插话（steering）：request body 里的 messages 怎么一步步变化](../assets/q007/steering.gif)

直接看 `POST /v1/chat/completions` 的请求体变化，三步就能看透：

**1. 发出 Request #1（已发出，中途锁死改不了）**

```json
{
  "messages": [
    {"role": "user", "content": "帮我修测试"}
  ]
}
```

模型还在推理这个请求时，用户发来 `"改用 Python 3.12"`。因为 Request #1 已经在路上了，框架只能先把这句话放进本地收件箱（`asyncio.Queue`）。

**2. 收到 Response #1 后，为什么不能立刻把新消息塞进去？（❌ 400 反面教材）**

模型返回了两条工具调用 `c1`（`read_file`）和 `c2`（`run_tests`）。如果框架急着把用户消息插在 `assistant` 后面，发出去的 Request #2 会长这样：

```json
{
  "messages": [
    {"role": "user", "content": "帮我修测试"},
    {"role": "assistant", "tool_calls": [{"id": "c1", "name": "read_file"}, {"id": "c2", "name": "run_tests"}]},
    {"role": "user", "content": "改用 Python 3.12"},
    {"role": "tool", "tool_call_id": "c1", "content": "源码…"},
    {"role": "tool", "tool_call_id": "c2", "content": "3 failed"}
  ]
}
```

API 会直接返回 **400 Bad Request**：协议硬性规定，带 `tool_calls` 的 `assistant` 后面**必须紧跟**对应 `tool_call_id` 的 `tool` 消息，中间不允许插任何 `user` 消息。

**3. 正确的 Request #2（在轮次边界注入 → ✅ 200）**

等 `c1`、`c2` 两个工具都跑完，两条 `role: "tool"` 都紧跟写进 `messages` 了——这里就是**轮次边界**。把收件箱里的消息追加到数组末尾再发 Request #2：

```json
{
  "messages": [
    {"role": "user", "content": "帮我修测试"},
    {"role": "assistant", "tool_calls": [{"id": "c1", "name": "read_file"}, {"id": "c2", "name": "run_tests"}]},
    {"role": "tool", "tool_call_id": "c1", "content": "源码…"},
    {"role": "tool", "tool_call_id": "c2", "content": "3 failed"},
    {"role": "user", "content": "【中途补充】改用 Python 3.12"}
  ]
}
```

模型收到 Request #2 时，既拿到了之前已经查好的文件源码和测试结果（一点没浪费），又看到了你的新要求，直接按 Python 3.12 继续修。

把动画里的关键节点摊平成静态时序图：

```mermaid
sequenceDiagram
    participant U as 用户
    participant I as 收件箱（队列）
    participant L as Agent Loop
    participant M as 模型
    participant T as 工具

    L->>M: 第 1 次调用（输入已经封好）
    U->>I: "改用 Python 3.12！"
    Note over M: 模型听不到，继续生成
    M-->>L: 回复：调用 read_file、run_tests
    L->>T: 执行 read_file
    L->>T: 执行 run_tests
    Note over L: 轮次边界：所有工具结果都已写入历史
    L->>I: 取出全部排队消息
    I-->>L: "改用 Python 3.12！"
    L->>L: 追加为一条用户消息
    L->>M: 第 2 次调用（这次能看到新消息了）
```

---

## 实现插话时要踩的坑

### 坑 1：插入位置不对，API 直接报 400

模型发出工具调用后，对话历史必须紧接着放对应的工具结果。如果把用户消息插在"工具调用"和"工具结果"之间，就违反了不变量 I2，下一次请求会被拒绝。

**解法**：只在轮次边界插入，也就是这一批工具结果**全部写完之后**、下一次调用模型之前。Anthropic 的协议还要求 user 和 assistant 交替出现，工具结果本身就放在一条 user 消息里，所以插话要并进那条消息，作为工具结果后面的一个文字块（S10 处理）。

### 坑 2：模型正在等一个很慢的工具

插话只能在轮次边界生效。如果当前在跑一个 10 分钟的构建，你的消息就要等 10 分钟。

**解法**：插话管不了这种情况，要靠打断（S07）：取消正在执行的工具，并给它补一条"已被用户中断"的工具结果，守住 I2。

### 坑 3：任务刚好要结束时，消息到了

模型刚给出最终回答（没有工具调用），Loop 正准备结束，这时用户的消息到了。如果不检查，这条消息就**丢了**，或者被当成下一个任务，而模型以为自己已经做完了。

**解法**：结束之前再看一眼收件箱，有消息就不结束，继续跑下一步。

### 坑 4：输入和 Loop 在两个"线程"里

用户输入来自界面，Loop 在另一个协程里跑，两边要安全地传递消息。

**解法**：用 `asyncio.Queue` 做收件箱（Java 类比：`BlockingQueue`）。界面往里放，Loop 在轮次边界把里面的消息一次性全部取完（drain），多条消息合并成一条用户消息，避免让模型连续看到好几条零散消息。

### 坑 5：模型没意识到这是"中途补充"

一条普通的用户消息突然出现在工具结果后面，模型可能不知道它和当前任务的关系，或者忽略它。

**解法**：插入时给它加一个明确的标记，例如"【用户在你工作期间补充】……"，让模型知道要调整当前的计划。

### 坑 6：插话要能持久化和回放

按不变量 I1，Agent 的全部状态都要能从消息历史重建。插话的消息也必须写进历史，并标明它是中途插入的，否则恢复会话（S22）或回放调试（S30）时看不出模型为什么突然改了方向。

### 坑 7：分不清用户是"补充"还是"推翻"

"顺便把测试也跑一下"是补充，适合插话；"停！别删那个文件"是推翻，必须立刻打断。框架没法可靠地猜出用户意图，所以成熟的产品都给用户**两个按键**：Claude Code 是回车插话、Esc 打断；Codex 是回车插话、Tab 排队。

---

## 我们的框架能怎么做

S02 定下的 Loop 结构天然留好了位置：`run_stream()` 的 `while` 循环顶部就是轮次边界。

```python
# 设计草图，不是最终代码
inbox: asyncio.Queue[str]  # 界面往里放，Loop 往外取

while True:
    # 轮次边界：上一批工具结果都已写入历史，可以安全插入
    injected = drain(inbox)  # 一次取完，合并成一条
    if injected:
        state.messages.append(UserMessage(content=f"【用户在你工作期间补充】{injected}"))
        yield UserInjected(...)  # 新事件，界面可以把"待处理"标成"已送达"

    reply = ...  # 调用模型
    if not reply.tool_calls:
        if not inbox.empty():
            continue  # 坑 3：结束前再看一眼，有新消息就不结束
        yield RunFinished(...)
        return
```

| 能力 | 放在哪个阶段 |
|---|---|
| 打断（Ctrl+C、取消进行中的模型调用和工具、修补悬空的工具调用） | 已在路线 **S07** |
| 插话（收件箱 + 轮次边界注入 + 结束前检查） | 暂留在需求池 **R11**（已确认先不做代码、只留文档，避免 S07 过复杂，以后需要再拆） |
| 子 Agent 完成后把结果送回主 Agent | 需求池 **R04**，和插话是**同一个机制**：都是在轮次边界把外部消息注入对话 |

---

> 动画复现说明：本页的两张 GIF 由脚本 `tools/animations/q007_strategies.py` 和 `tools/animations/q007_steering.py` 生成（见 [DECISIONS D017](../DECISIONS.md#d017-pillow-gif)）。修改文案或节奏后，在仓库根目录运行 `uv run python tools/animations/q007_strategies.py` 与 `uv run python tools/animations/q007_steering.py` 即可重新生成。
