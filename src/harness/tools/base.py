"""
单个工具的定义与自动 Schema 生成：用 Python 类型注解 + pydantic 生成给模型看的 JSON Schema。

所属阶段：S03 工具系统
解决的坑：
  - 手写 JSON Schema 容易和函数签名漂移（改了函数参数却忘了改 Schema）：
    直接从函数签名和类型注解动态生成 pydantic 模型，Schema 和参数校验共用同一份定义。
  - 函数参数漏写类型注解或使用 *args / **kwargs：注册时立刻报错，不拖到模型调用时才出怪错。
  - 模型传入了 Schema 之外的多余参数：pydantic 默认 extra="ignore" 会悄悄丢弃，
    改为 extra="forbid" 明确拒绝，并在 Schema 里生成 additionalProperties: false。
  - 缺少工具描述（docstring）：模型不知道什么时候该调这个工具，注册时强制要求说明。
  - 同步与异步工具混用：同时支持 def 和 async def 函数。
  - 返回值不是字符串：ToolResult.content 必须是 str，自动把 dict / list / 数字转成可读文本。
设计要点：
  - 预留 read_only 标记（默认 False，安全优先），供 S18 并行执行和 S19 权限审批使用（D010）。
  - 用 pydantic.create_model 动态构造参数校验模型，复用 pydantic 现成的 Schema 生成和校验能力。
业界参考：
  - OpenAI Agents SDK：src/agents/function_schema.py 与 src/agents/tool.py，
    通过 @function_tool 检查函数签名并动态生成 pydantic 模型（params_pydantic_model）
    和 JSON Schema（params_json_schema）。
  - Anthropic Tool Use / MCP：通过工具元信息区分只读与写操作，错误回传时标注 is_error=true。
"""

import inspect
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, get_type_hints, overload

from pydantic import BaseModel, ConfigDict, create_model

from harness.messages import ToolSpec

# 参数校验模型的配置：禁止传入未声明的额外参数，同时让生成的 JSON Schema 带上
# "additionalProperties": false，减少模型幻觉出多余字段的机会。
_STRICT_ARGS_CONFIG = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class Tool:
    """一个可被模型调用的工具（不可变）。

    Java 类比：相当于封装了元数据、反射校验器和执行 Method 的不可变对象。
    """

    name: str
    description: str
    args_model: type[BaseModel]
    """由函数签名动态生成的 pydantic 模型，同时负责生成 JSON Schema 和校验模型传来的参数。"""
    handler: Callable[..., Any]
    """底层实际执行的 Python 函数（可以是普通 def，也可以是 async def）。"""
    read_only: bool = False
    """该工具是否只读（不会修改文件、执行写操作或产生外部副作用）。

    为什么默认 False（安全默认，D010）：忘记标注时宁可保守地当成"可能产生副作用"，
    防止 S18 误把写操作并行化，或 S19 误给危险工具自动放行。
    """

    @property
    def spec(self) -> ToolSpec:
        """生成发给模型的 ToolSpec（含 JSON Schema）。"""
        schema = self.args_model.model_json_schema()
        # 坑：pydantic 生成的顶层 Schema 会带上辅助类名作为 "title"（如 "add_args"），
        #     对模型毫无用处还浪费 token，删掉顶层 title 保持干净（保留 $defs 以支持嵌套模型）。
        schema.pop("title", None)
        return ToolSpec(name=self.name, description=self.description, parameters=schema)

    async def invoke(self, args: BaseModel) -> str:
        """用已经通过校验的参数模型调用底层函数，并把返回值规范化为字符串。

        `async def` 协程函数（Java 类比：返回 CompletableFuture 的方法，await 时才执行）。
        """
        # 为什么：用 dict(args) 而不是 args.model_dump()，可以保留嵌套 pydantic 模型实例，
        #         让接收 BaseModel 参数的工具函数拿到真正的模型对象而不是裸 dict。
        kwargs = {field_name: getattr(args, field_name) for field_name in type(args).model_fields}

        if inspect.iscoroutinefunction(self.handler):
            # 并发：await 期间挂起等待异步工具完成，事件循环可调度其他协程；
            #       如果任务被取消，CancelledError 从这里抛出，绝不吞掉。
            raw_result = await self.handler(**kwargs)
        else:
            # 取舍：S03 假设同步工具函数都是轻量的纯计算，直接调用；
            #       将来遇到耗时同步阻塞 I/O，改用 asyncio.to_thread() 扔进线程池以免卡住事件循环。
            raw_result = self.handler(**kwargs)

        return _format_output(raw_result)


def _format_output(value: Any) -> str:
    """把工具函数的任意返回值转成给模型阅读的字符串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, BaseModel):
        return value.model_dump_json()
    if isinstance(value, (dict, list, tuple)):
        # 为什么：ensure_ascii=False 保留中文原文，避免把"北京"转成 "\u5317\u4eac" 浪费 token。
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _build_args_model(func: Callable[..., Any], tool_name: str) -> type[BaseModel]:
    """根据 Python 函数的签名和类型注解，动态构造一个 pydantic 参数校验模型。"""
    signature = inspect.signature(func)
    # include_extras=True 保留 Annotated[str, Field(description=...)] 里的字段说明，
    # 这些说明会自动进入生成的 JSON Schema，帮助模型理解每个参数的含义。
    type_hints = get_type_hints(func, include_extras=True)

    fields: dict[str, Any] = {}
    for param_name, param in signature.parameters.items():
        # 坑：*args 和 **kwargs 无法表达成固定的 JSON Schema 属性，注册时立刻拒绝。
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            raise TypeError(
                f"工具 {tool_name!r} 的参数 {param_name!r} 不能使用 *args 或 **kwargs，"
                "请声明具名参数。"
            )
        # 坑：缺少类型注解时如果悄悄当成 Any，JSON Schema 会失去类型约束。
        if param_name not in type_hints:
            raise TypeError(f"工具 {tool_name!r} 的参数 {param_name!r} 缺少类型注解。")

        annotation = type_hints[param_name]
        default: Any = ... if param.default is inspect.Parameter.empty else param.default
        fields[param_name] = (annotation, default)

    return create_model(f"{tool_name}_args", __config__=_STRICT_ARGS_CONFIG, **fields)


@overload
def function_tool(func: Callable[..., Any], /) -> Tool: ...


@overload
def function_tool(
    *,
    name: str | None = None,
    description: str | None = None,
    read_only: bool = False,
) -> Callable[[Callable[..., Any]], Tool]: ...


def function_tool(
    func: Callable[..., Any] | None = None,
    /,
    *,
    name: str | None = None,
    description: str | None = None,
    read_only: bool = False,
) -> Tool | Callable[[Callable[..., Any]], Tool]:
    """把一个 Python 函数包装成 Tool。支持不带括号和带括号两种装饰器写法：

    @function_tool
    def add(a: int, b: int) -> int:
        \"\"\"计算两个整数的和。\"\"\"
        return a + b

    @function_tool(name="now", read_only=True)
    async def current_time() -> str:
        \"\"\"获取当前时间。\"\"\"
        ...
    """

    def wrap(fn: Callable[..., Any]) -> Tool:
        tool_name = name or fn.__name__
        tool_description = (description if description is not None else inspect.getdoc(fn)) or ""
        tool_description = tool_description.strip()
        if not tool_description:
            # 坑：工具说明本身就是发给模型的 prompt（见 Q004），没有说明模型容易瞎调用。
            raise ValueError(f"工具 {tool_name!r} 必须提供 description 或函数 docstring。")

        args_model = _build_args_model(fn, tool_name)
        return Tool(
            name=tool_name,
            description=tool_description,
            args_model=args_model,
            handler=fn,
            read_only=read_only,
        )

    if func is not None:
        return wrap(func)
    return wrap
