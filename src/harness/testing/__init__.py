"""
测试辅助工具：让测试不依赖真实 LLM。

所属阶段：S00 工程脚手架（S04 增加 ScriptedModel）
设计要点：
  - 放在 src/ 而不是 tests/ 下，这样 examples/ 里的演示脚本也能使用假模型离线运行。
  - ScriptedProvider：通用的"按剧本返回"工具（泛型）。
  - ScriptedModel：在 ScriptedProvider 基础上实现完整 Provider 接口（complete + stream）。
业界参考：
  - mini-swe-agent 同样把假模型放在包内：src/minisweagent/models/test_models.py
"""

from harness.testing.scripted_model import ScriptedModel, StreamScript
from harness.testing.scripted_provider import ScriptedProvider, ScriptExhaustedError

__all__ = ["ScriptExhaustedError", "ScriptedModel", "ScriptedProvider", "StreamScript"]
