# 03：工具输出的两种治法——从截断超时到程序化工具调用（PTC）

> 专题定位：防止工具输出撑爆上下文、减少无谓的 LLM 往返轮次
> 对应路线：[S06 工具输出治理](../ROADMAP.md)（下一阶段）、[S17 Shell 工具](../ROADMAP.md)、[S20 OS 沙箱](../ROADMAP.md)

---

## 1. 为什么"工具输出"是上下文的头号杀手？

一个编程 Agent 跑着跑着突然爆窗、变慢、变傻，十有八九不是因为用户聊得太长，而是因为**某一次工具调用往 `messages` 里倒进了一整车垃圾**：

- 模型调了一次 `run_tests`，结果项目里几百个用例一起报错，吐出 **5,000 行日志**；
- 模型调 `read_file` 误读了一个打包产物 `bundle.min.js` 或日志文件，单行 **2 MB**；
- 模型调 `cat image.png`，读出一堆非 UTF-8 **二进制乱码**；
- 模型跑了一条忘了加参数的命令（如 `tail -f`、`npm start`），**永远不退出**，把整个协程卡死。

更致命的是上一篇 [02 上下文经济学](02-context-caching-and-compaction.md) 提到的平方效应：这一条 20 万字符的 `role: "tool"` 一旦塞进 `messages` 数组，**后面每一轮发请求都要带着它一起反复付钱！**

业界对付工具输出，有**一近一远两种治法**：
- **第一层（治标且必做）：单次输出治理**——在工具结果写进 `messages` 之前，把大输出、超时、乱码、糟糕的报错全部拦下来修整干净（对应我们即将做的 **S06**）。
- **第二层（治本的进阶武器）：PTC（Programmatic Tool Calling，程序化工具调用）**——让大量中间检索和过滤在本地沙箱里一次性跑完，**原始数据压根不进 `messages`**！

---

## 2. 第一层治法：单次输出治理（S06 的核心课题）

把工具执行器想象成一个**厨房传菜口**：后厨（Shell / 文件系统）端出来的东西可能太烫、太大盘、甚至端错了砖头，传菜口必须做四道安检，才能端到大模型桌上：

### 2.1 头尾保留截断（为什么不能只留开头？）

最容易踩的坑是直接写 `output[:4000]` 只留前 4000 个字。

想一想 Java / Python 跑构建或单测时的输出长什么样：
- **开头 200 行**：环境版本、依赖加载、前 50 个 `PASSED` 用例；
- **中间 4000 行**：铺天盖地的 INFO 日志；
- **最后 30 行**：**真正的 `AssertionError` 堆栈和失败汇总！**

如果你只截了前 4000 个字，恰好把**最有用的报错尾巴切掉了**，模型根本不知道错在哪！

所以业界（OpenHands、SWE-agent、Claude Code）的标准做法是 **保留头尾 + 中间明示省略量**：

```json
{
  "role": "tool",
  "tool_call_id": "c1",
  "content": "...[前 2000 字符：启动信息与命令头]...\n\n...（中间省略 148,320 字符 / 3,412 行；如需查看请缩小范围或分页读取）...\n\n...[后 2000 字符：AssertionError 与失败汇总]..."
}
```

### 2.2 超时控制（而且不能留僵尸进程）

工具执行必须有超时上限（Python 里用 `asyncio.timeout` / `asyncio.wait_for`，Java 类比 `future.get(timeout)`）：
- 超时后绝不能让整个 Agent 崩溃，而是把超时翻译成一条清晰的 `ToolResult(is_error=True)` 告诉模型："命令运行超过 30 秒已终止，请检查是否是交互式或常驻命令（如加 `--watch=false`）"。
- 到了 `S17` 真正启子进程时，超时还要杀掉**整个进程组**，否则父 shell 死了、里面的 `pytest` 子进程还在后台吃 CPU。

### 2.3 非 UTF-8 / 二进制输出防护

工具吐出二进制字节流时，直接 `.decode("utf-8")` 会抛 `UnicodeDecodeError` 炸掉流程。正确做法是识别含空字节（`\x00`）或高比例不可打印字符的二进制输出，直接返回一段友好提示（如 `"检测到二进制输出（共 42,810 字节），已省略内容"`），而不是把乱码塞进 `messages` 污染模型。

### 2.4 ACI 原则：把错误写成"模型读完就知道怎么改"的反馈

SWE-agent 提出过一个经典概念叫 **ACI（Agent-Computer Interface，面向 Agent 的计算机界面）**：人用的命令行报错面向人类，Agent 用的工具报错应该面向模型。

| 糟糕的报错（模型容易原地打转） | ACI 友好的报错（模型一步改对） |
|---|---|
| `FileNotFoundError: foo.py` | `文件 foo.py 不存在。当前目录相近文件：src/foo.py、tests/test_foo.py` |
| `TimeoutError` | `命令执行超过 30s 已终止（已截获最后 20 行输出：...）。请勿运行交互式或持续监听命令。` |
| `exit code 1` | `命令退出码 1。stderr 最后 30 行：...` |

---

## 3. 第二层治法：PTC（程序化工具调用）——让噪音压根不进 `messages`

第一层治法能保住单次调用不爆窗，但它解决不了一个更深的结构性浪费：**当模型需要连续做 10 次"查目录 → 读文件 → 过滤字段 → 统计数量"时，传统 Function Calling 要来回发 10 次 HTTP 请求！**

直接看 **`request body` 里的 `messages`** 对比，一眼就能看出差距：

### 传统 Function Calling：5 次 LLM 往返，原始数据全留历史

假设任务是："找出 `src/` 下所有超过 300 行的 `.py` 文件，并列出里面带 `TODO` 的行。"

```mermaid
sequenceDiagram
    participant L as 模型 API
    participant H as Harness
    Note over L,H: 第 1 次 POST：模型调 glob("src/**/*.py") → 返回 40 个文件路径
    Note over L,H: 第 2 次 POST：模型调 read_file(file1..file5) → 5 个文件全文塞进 messages
    Note over L,H: 第 3 次 POST：模型调 read_file(file6..file10) → 又塞进 5 个文件全文
    Note over L,H: ……往返 N 轮，几十 KB 原始代码永远躺在 messages 里反复计费……
    Note over L,H: 最后 1 次 POST：模型总结出 3 行答案
```

发出去的第 5 次 `request body` 里，`messages` 已经肿成了这样：

```json
{
  "messages": [
    {"role": "user", "content": "找出 src/ 下超过 300 行的 py 文件里的 TODO"},
    {"role": "assistant", "tool_calls": [{"id": "c1", "name": "glob"}]},
    {"role": "tool", "tool_call_id": "c1", "content": "40 个文件路径..."},
    {"role": "assistant", "tool_calls": [{"id": "c2", "name": "read_file"}, {"id": "c3", "name": "read_file"}]},
    {"role": "tool", "tool_call_id": "c2", "content": "500 行完整源码..."},
    {"role": "tool", "tool_call_id": "c3", "content": "420 行完整源码..."}
    // 后面每一轮还要继续把这几万字完整重发一遍！
  ]
}
```

### PTC（Programmatic Tool Calling）：1 次往返，沙箱内消化所有中间数据

Anthropic 提出并在 MiniMax Code 等框架中被默认启用的 **PTC** 思路极其巧妙（MiniMax Code 使用轻量的 QuickJS WebAssembly 沙箱）：**允许模型不逐个发 JSON tool call，而是写一小段短脚本，在本地沙箱里一次性编排多次工具调用、循环过滤，最后只把精炼结果返回给模型！**

```json
// 只需要 2 次 POST！第 1 次返回的一条 tool_call 里是一段小脚本：
{
  "messages": [
    {"role": "user", "content": "找出 src/ 下超过 300 行的 py 文件里的 TODO"},
    {
      "role": "assistant",
      "tool_calls": [{
        "id": "c1",
        "name": "run_script",
        "arguments": "{\"code\": \"const files = glob('src/**/*.py'); const out = []; for (const f of files) { const lines = read(f).split('\\n'); if (lines.length > 300) out.push({f, todos: lines.filter(l => l.includes('TODO'))}); } return out;\"}"
      }]
    },
    // 40 个文件的几十 KB 原文全在本地沙箱内存里过滤掉了，进 messages 的只有最终 6 行！
    {
      "role": "tool",
      "tool_call_id": "c1",
      "content": "[{\"f\":\"src/harness/loop.py\",\"todos\":[\"TODO(S08)...\",\"TODO(S11)...\"]}]"
    }
  ]
}
```

### 两种方式直观对比

| 维度 | 传统逐轮 Function Calling | PTC（程序化工具调用） |
|---|---|---|
| 完成批量查文件 + 过滤的往返次数 | 5~15 次 LLM POST 请求 | **1~2 次** |
| 中间原始数据去哪了 | 永久写进 `messages`，后续每轮反复计费（`O(n²)`） | 在本地沙箱内存里过滤销毁，**不进 `messages`** |
| 延迟与 Token 账单 | 高（受限于网络 RTT × 轮数） | 极低（MiniMax Code 实测显著压降 Token 消耗） |
| 适用场景 | 单次精准调用、写操作、需要人工逐步审批的操作 | 批量检索、聚合统计、多步只读探查、大 JSON 过滤 |

---

## 4. PTC 不是没有代价：它会引入的新坑

如果 PTC 这么好，为什么不是所有框架一上来就只留一个 `run_script`？因为它有三个现实门槛：

1. **安全沙箱是硬前提**：让模型执行一段任意脚本（哪怕只暴露受控工具函数），必须跑在**无网络、无越权文件系统访问、带内存与 CPU 超时限制的隔离沙箱**（如 QuickJS WASM、Deno 权限沙箱或 OS 沙箱，对应我们的 **S20**）里，否则就是远程代码执行漏洞。
2. **脚本写错的调试成本**：简单查一次文件，直接调 `read_file({"path": "a.py"})` 几乎不会出错；写成脚本反而可能遇到语法错、空指针、超沙箱内存，多一轮修脚本的开销。
3. **权限审批粒度变粗**：在 S19 权限系统里，单次工具调用很容易做"读文件自动放行、删文件弹窗审批"；脚本里混着循环和分支时，必须把权限拦截做在**沙箱暴露出去的每个底层宿主函数里**，不能只在最外层审一次就全放行。

---

## 5. 我们的学习节奏：先治标（S06），再看治本

明白这两种治法的关系后，学习路线就非常清晰了：

1. **先踏实做好 S06（工具输出治理）**：不管有没有 PTC，**任何工具调用（包括 PTC 脚本自己的最终输出）都必须经过单次输出治理**——头尾保留截断、执行超时、二进制乱码防护、ACI 友好错误信息，这是地基中的地基。
2. **等 S15~S20（编程工具集 + 权限 + 沙箱）稳固之后**：再回来看 PTC，你会发现它的每个前置依赖（只读标记 `read_only`、权限钩子、隔离沙箱、输出截断）我们都已经亲手造齐了。
