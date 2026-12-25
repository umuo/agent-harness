# Agent Harness 学习笔记

一个**以学习为目的**、从 0 到 1 手写的 AI Agent Harness（Python 实现）。

目标：把 Claude Code、Codex CLI、OpenHands、SWE-agent 等业界框架踩过的坑**逐个复现、逐个解决、逐个讲清楚**。

## 从哪里开始读

| 想了解 | 去看 |
|---|---|
| 整体学习路线，一共要学什么 | [路线图](ROADMAP.md) |
| 框架的核心概念、分层和铁律 | [架构总览](ARCHITECTURE.md) |
| 现在学到哪了 | [进度看板](PROGRESS.md) |
| 将来还想加的能力（例如多 Agent 编排） | [需求池](BACKLOG.md) |
| 为什么选 Python、为什么不用官方 SDK…… | [技术决策](DECISIONS.md) |
| AI Agent 在本仓库干活要守的规矩 | [Agent 守则](agents.md) |
| 前沿 Harness 架构与工程专题深读 | [技术文章](articles/index.md) |
| 每个阶段的坑和解法 | 左侧"阶段笔记" |

## 本地预览这个站点

```bash
uv sync              # 安装依赖（第一次需要）
uv run mkdocs serve  # 打开 http://127.0.0.1:8000 ，改了文档会自动刷新
```
