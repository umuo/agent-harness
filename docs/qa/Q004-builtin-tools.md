# Q004：Harness 要内置哪些工具？

> 提问日期：2026-12-24　｜　相关阶段：S03、S15~S18、S27、S28　｜　相关需求：[BACKLOG R10](../BACKLOG.md)

---

## 一句话答案

编程 Agent 的**最小核心工具集大约 6 个**：读文件、找文件、搜内容、写文件、改文件、执行命令。再加 **2 个"管理自己"的工具**：Todo 计划和子 Agent。

原则是**少而精**：工具越多，模型越容易选错，工具说明占的上下文也越多。

## 打个比方

给新来的实习生配工具：

- **眼睛**：读文件、找文件、搜内容
- **手**：写文件、改文件
- **万能钥匙**：执行命令，什么都能干，但也最危险
- **记事本**：Todo，防止干着干着忘了要干什么
- **叫帮手**：子 Agent，把一块活整体交出去

---

## 业界框架的工具对比

> 工具名以各项目某一时期的版本为准，会随版本变化，引用前请核实【待核实】。

| 能力 | Claude Code | Codex CLI | Gemini CLI | OpenHands | mini-swe-agent |
|---|---|---|---|---|---|
| 读文件 | Read | 用 shell | read_file | str_replace_editor（view） | 只有 bash |
| 找文件 | Glob | 用 shell | glob、list_directory | 用 bash | 只有 bash |
| 搜内容 | Grep | 用 shell | search_file_content | 用 bash | 只有 bash |
| 写文件 | Write | apply_patch | write_file | str_replace_editor（create） | 只有 bash |
| 改文件 | Edit | apply_patch | replace | str_replace_editor（str_replace） | 只有 bash |
| 执行命令 | Bash | shell | run_shell_command | execute_bash | bash |
| 计划 | TodoWrite | update_plan | — | — | — |
| 子 Agent | Task | — | — | — | — |
| 网络 | WebFetch、WebSearch | web_search | web_fetch、google_web_search | 浏览器 | — |

### 两个流派

| | 专用工具派 | Shell 万能派 |
|---|---|---|
| 代表 | Claude Code、Gemini CLI | mini-swe-agent；Codex 也偏这一派 |
| 做法 | 读、搜、写、改各有专门的工具 | 一个 bash 走天下 |
| 优点 | 权限可以细分（允许读、禁止写）；输出可控（带行号、能截断、能分页）；能做"先读后改"检查；跨平台；UI 好展示 diff | 极简；模型本来就很熟悉 shell（训练数据里大量出现） |
| 缺点 | 工具说明占上下文；模型要学会更多工具 | 权限很难控制（要解析命令）；输出不可控；不跨平台；用 sed 或 heredoc 改文件很容易出错 |

**有意思的一点**：连偏 Shell 派的 Codex，也给"改文件"专门做了 `apply_patch` 工具；SWE-agent 也专门设计了编辑命令。**改文件是所有人都觉得必须专门做的那个工具**，因为它最容易出错（S16 会专门研究）。

---

## 设计工具的原则

这些原则来自 SWE-agent 论文提出的 ACI（Agent-Computer Interface，"给 Agent 用的界面"）思想，以及 Anthropic 的工程博客《Building effective agents》《Writing effective tools for agents》。

1. **少而精**：能合并的就合并，每多一个工具就多一次选错的机会。
2. **工具说明本身就是 prompt**：写清楚什么时候用、什么时候不该用，最好附上例子。
3. **输出简洁、有信息量**：带行号；太长就截断，并告诉模型"省略了多少行、怎么看剩下的"。
4. **错误信息要能指导改正**：说"找到 3 处匹配，请提供更多上下文让匹配唯一"，而不是只说"error"。
5. **防呆设计（poka-yoke）**：让模型很难用错，例如要求绝对路径、要求先读后改、要求匹配唯一。
6. **给工具分级**：只读、写入、执行三类。分级决定了哪些能并行执行（S18）、哪些要用户审批（S19）。

---

## 本项目的工具安排

| 工具 | 阶段 | 说明 |
|---|---|---|
| 玩具工具：计算器、当前时间 | S02~S04 | 只为验证 Loop，不追求实用 |
| `read_file` | S15 | 带行号，支持分段读取 |
| `glob`、`grep` | S15 | 尊重 `.gitignore`，结果有上限 |
| `write_file`、`edit_file` | S16 | `edit_file` 用 str_replace 风格（唯一匹配） |
| `bash` | S17 | 超时、杀进程组、关闭 stdin |
| `todo_write` | S27 | |
| `task`（派发子 Agent） | S28 | 之后会扩展为多 Agent 编排 |
| MCP 外部工具 | S25 | 不内置，按需接入 |
| Skill 加载 | S26 | |

**路线里还没有的**（已作为 R10 记入[需求池](../BACKLOG.md)）：

- `web_fetch` / `web_search`：读网页、搜索。
- `ask_user`：Agent 主动向用户提问。在多 Agent 场景里，子 Agent 向主 Agent 提问也是同一个思路。
- `think`：一个什么都不做、只让模型"停下来想一想"的工具（Anthropic 博客《The "think" tool》介绍过）。

## 对 S03 的建议（✅ 已采纳，见 DECISIONS D010）

S03 定义工具结构时，除了名字、说明、参数 schema，**建议预留一个"是否只读"的标记**。现在用不上，但 S18 并行执行和 S19 权限审批都要靠它，提前留好可以避免返工。
