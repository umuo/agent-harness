"""
工具注册表与分发器：管理可用工具集合，并把模型发出的 ToolCall 安全地转换成 ToolResult。

所属阶段：S03 工具系统
解决的坑：
  - 模型幻觉出不存在的工具名：不抛 KeyError，而是回传带"当前可用工具列表"的错误 ToolResult。
  - 模型给出非法 JSON（如截断的半截 JSON）或非 JSON 对象（如数组/数字）：
    捕获并回传清晰的错误说明，让模型自己改正。
  - 模型给出合法 JSON 但不符合参数 Schema（缺必填项、类型错、多余参数）：
    提炼 pydantic 的 ValidationError 关键信息回传给模型，不塞几十行无用链接浪费上下文。
  - 工具函数内部抛异常：捕获 Exception 并转为 is_error=True 的 ToolResult，
    同时绝不捕获 asyncio.CancelledError（属于 BaseException），确保取消信号能正常向上传播。
  - tool_call_id 对应不上：所有分支（成功、不存在、JSON 错、Schema 错、抛异常）都强制绑定 call.id，
    守住不变量 I2。
  - 重复注册同名工具悄悄覆盖：register() 时直接报 ValueError。
设计要点：
  - specs 属性保持注册时的确定顺序（为 S13 Prompt Caching 保持前缀稳定打基础）。
  - 提供 copy()（给 Agent 构造时做快照，守住不可变性 I6）
    与 subset()（为 S28 子 Agent 收窄工具集预留）。
业界参考：
  - OpenAI Agents SDK：src/agents/tool.py 默认捕获参数校验失败与工具内部异常，
    转为错误文本交还模型自行修正（支持通过 failure_error_function 定制）。
  - Anthropic Tool Use：工具失败时返回带 is_error=true 的 tool_result，不中断对话循环。
"""

import json
from collections.abc import Iterable, Sequence

from pydantic import ValidationError

from harness.messages import ToolCall, ToolResult, ToolSpec
from harness.tools.base import Tool


def _format_validation_error(tool_name: str, error: ValidationError) -> str:
    """把 pydantic 的 ValidationError 提炼成简短、模型能看懂并据此改正的提示。

    为什么不直接 str(error)：pydantic 默认输出包含文档 URL 和内部模型名，
    白白消耗上下文 token，还会把内部实现细节暴露给模型。
    """
    lines: list[str] = []
    for item in error.errors():
        loc = ".".join(str(part) for part in item["loc"])
        msg = item["msg"]
        if loc:
            lines.append(f"- 参数 '{loc}'：{msg}")
        else:
            lines.append(f"- {msg}")
    detail = "\n".join(lines)
    return f"错误：工具 {tool_name!r} 参数校验失败：\n{detail}\n请根据工具参数说明修正后重试。"


class ToolRegistry:
    """工具注册表：按工具名存储工具，并负责校验参数与安全分发执行。

    Java 类比：类似 Map<String, Tool> 加上统一的异常处理与分发门面。
    """

    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        # Python 3.7+ 的 dict 保持插入顺序，从而保证 specs 的顺序稳定（对 S13 缓存命中很关键）。
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool) -> None:
        """注册一个工具；若同名工具已存在则立刻报错。"""
        if tool.name in self._tools:
            # 坑：静默覆盖同名工具会导致极难排查的 bug（尤其是 S25 接入外部 MCP 工具后）。
            raise ValueError(f"工具 {tool.name!r} 已经注册，不能重复注册。")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        """按名字查找工具，不存在时返回 None。"""
        return self._tools.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        """所有已注册工具的名字（保持注册顺序）。"""
        return tuple(self._tools.keys())

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        """生成发给模型的 ToolSpec 列表（保持注册顺序）。"""
        return tuple(tool.spec for tool in self._tools.values())

    def copy(self) -> "ToolRegistry":
        """返回包含相同工具的新注册表（浅拷贝字典，Tool 本身不可变）。

        为什么：Agent 构造时拷贝一份快照，外部之后继续 register() 不会悄悄改掉已有 Agent（I6）。
        """
        return ToolRegistry(self._tools.values())

    def subset(self, names: Sequence[str]) -> "ToolRegistry":
        """按指定名字切出一份只含部分工具的新注册表（为 S28 子 Agent 收窄权限预留）。"""
        selected: list[Tool] = []
        for name in names:
            tool = self._tools.get(name)
            if tool is None:
                raise KeyError(f"无法切出子集：工具 {name!r} 不存在于当前注册表中。")
            selected.append(tool)
        return ToolRegistry(selected)

    def __len__(self) -> int:
        return len(self._tools)

    async def execute(self, call: ToolCall) -> ToolResult:
        """按 ToolCall 查找工具、解析并校验参数、执行工具，始终返回绑定了 call.id 的 ToolResult。

        核心原则（不变量 I2 & I5）：
          - 不论发生哪种工具层错误（不存在、JSON 错、Schema 错、执行抛异常），
            都转换成 is_error=True 的 ToolResult 回传给模型，让模型自己改正，绝不让 Loop 崩溃。
          - 每个分支都把 tool_call_id 设成 call.id，确保调用和结果严格一一对应。
        """
        # 1. 查找工具
        tool = self._tools.get(call.name)
        if tool is None:
            available = ", ".join(self._tools.keys()) if self._tools else "（无）"
            # 为什么：把当前可用工具列表告诉模型（ACI 原则），模型下一轮就能改调正确的工具。
            return ToolResult(
                tool_call_id=call.id,
                content=f"错误：工具 {call.name!r} 不存在。当前可用工具：{available}。",
                is_error=True,
            )

        # 2. 解析 JSON
        raw_text = call.arguments.strip()
        if not raw_text:
            # 坑：部分模型在调用无参工具时会发空字符串 "" 而不是 "{}"。
            #     统一当成 "{}"；如果工具实际有必填参数，下一步 Schema 校验会给出更精准的缺参提示。
            parsed: object = {}
        else:
            try:
                parsed = json.loads(raw_text)
            except json.JSONDecodeError as error:
                return ToolResult(
                    tool_call_id=call.id,
                    content=(
                        f"错误：工具 {call.name!r} 的参数不是合法 JSON"
                        f"（{error.msg}，位置第 {error.pos} 个字符）。"
                        "请提供合法的 JSON 对象。"
                    ),
                    is_error=True,
                )

        if not isinstance(parsed, dict):
            # 坑："[1, 2]"、"42"、"null" 都是合法 JSON，但工具参数必须是键值对对象。
            return ToolResult(
                tool_call_id=call.id,
                content=(
                    f"错误：工具 {call.name!r} 的参数必须是 JSON 对象（键值对），"
                    f"实际收到 {type(parsed).__name__}。"
                ),
                is_error=True,
            )

        # 3. 按 pydantic 模型校验参数 Schema
        try:
            validated_args = tool.args_model.model_validate(parsed)
        except ValidationError as error:
            return ToolResult(
                tool_call_id=call.id,
                content=_format_validation_error(call.name, error),
                is_error=True,
            )

        # 4. 执行工具并捕获普通异常
        try:
            # 并发：await 期间如果外部取消了当前任务，会抛出 asyncio.CancelledError。
            #       CancelledError 继承自 BaseException 而非 Exception，下面的 except 不会捕获它，
            #       取消信号会直接向上传播给 Loop（S07 负责中断清理）。
            output = await tool.invoke(validated_args)
        except Exception as error:
            # 为什么：工具内部异常（除零、文件不存在等）要变成给模型看的错误消息（I5），
            #         不把整段 Python 堆栈塞进上下文，既省 token 又避免泄露内部路径。
            return ToolResult(
                tool_call_id=call.id,
                content=f"错误：工具 {call.name!r} 执行失败（{type(error).__name__}）：{error}",
                is_error=True,
            )

        return ToolResult(tool_call_id=call.id, content=output, is_error=False)
