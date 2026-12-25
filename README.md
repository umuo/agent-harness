# agent-harness

一个**以学习为目的**、从 0 到 1 手写的 AI Agent Harness（Python 实现）。

目标：把 Claude Code、Codex CLI、OpenHands、SWE-agent 等业界框架踩过的坑**逐个复现、逐个解决、逐个讲清楚**。

## 文档导航

| 文档 | 用途 |
|---|---|
| [AGENTS.md](AGENTS.md) | AI Agent 在本仓库工作的守则（范围、代码、注释、测试规范） |
| [docs/ROADMAP.md](docs/ROADMAP.md) | 完整学习路线：9 个大阶段、32 个小阶段，从易到难 |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 架构总览：核心概念、分层、不变量、Loop 设计 |
| [docs/PROGRESS.md](docs/PROGRESS.md) | 当前进度和工作日志 |
| [docs/BACKLOG.md](docs/BACKLOG.md) | 需求池：想要但还没排进路线的能力 |
| [docs/qa/](docs/qa/index.md) | 问答笔记：学习中提出的有价值问题及回答 |
| [docs/DECISIONS.md](docs/DECISIONS.md) | 技术决策记录：为什么这样选 |
| [docs/stages/](docs/stages/) | 每个阶段的学习笔记（坑 → 业界方案 → 我们的实现） |

## 快速开始

需要先安装 [uv](https://docs.astral.sh/uv/)。

```bash
uv sync                        # 安装依赖（自动使用 .python-version 指定的 Python 3.12）
uv run pytest -v               # 运行测试
uv run ruff check              # 代码规范检查
uv run pyright                 # 类型检查
uv run mkdocs serve            # 本地预览文档站点：http://127.0.0.1:8000
```

### 用真实模型运行演示

```bash
cp .env.sample .env                                   # 然后在 .env 里填写 API Key
uv run --env-file .env python examples/s04_chat.py    # 里程碑 M1：命令行流式对话，模型可调用工具
```

每个 `examples/` 脚本都支持 `--offline` 参数，用假模型离线运行，不花钱。

`.env` 不会被提交到仓库；`.env.sample` 是只含占位符的模板。
