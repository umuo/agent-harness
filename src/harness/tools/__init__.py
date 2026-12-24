"""
工具系统：把普通 Python 函数包装成带 JSON Schema 校验的 Tool，并通过 ToolRegistry 按名分发。

所属阶段：S03 工具系统
设计要点：
  - 属于能力层，只依赖 messages.py，不依赖 loop.py 或具体 Provider（守住分层规则）。
  - 暴露三个核心对象：Tool、function_tool、ToolRegistry。
"""

from harness.tools.base import Tool, function_tool
from harness.tools.registry import ToolRegistry

__all__ = ["Tool", "ToolRegistry", "function_tool"]
