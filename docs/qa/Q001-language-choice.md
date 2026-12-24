# Q001：用什么语言实现 Harness？

> 提问日期：2026-12-24　｜　相关决策：[D001](../DECISIONS.md)

---

## 一句话答案

**Python。** 原因不是"Python 最好"，而是要拿来对照学习的 Agent 框架，用 Python 写的最多。

## 打个比方

做这个项目主要是"偷师"。偷师时，最好用和师傅一样的工具，这样能一行一行地对着看。

## 背景

用户的熟练度是 Java > Python > TypeScript。

## 各语言对比

| | Python（选中） | Java | TypeScript |
|---|---|---|---|
| 用户熟练度 | 第二熟 | 最熟 | 最弱 |
| 能对照阅读的参考实现 | 最多：mini-swe-agent、SWE-agent、OpenHands、Aider、OpenAI Agents SDK | 很少，要自己从其他语言翻译 | 多：Claude Code、Gemini CLI、OpenCode |
| 对 Java 工程师是否友好 | 加上类型注解和 pydantic 后，风格接近 Java | 最顺手 | 类型系统好懂，异步模型需要适应 |

## 关键结论

- 用 Python 写，同时阅读 TypeScript 写的框架源码，是性价比最高的组合。Java 工程师读 TS 基本没有障碍。
- 什么时候该选 Java：目标是在公司的 Java 项目里落地时。代价是每个参考实现都要自己翻译一遍。

详细理由见 [DECISIONS D001](../DECISIONS.md)。
