"""
工具系统（Tool、@function_tool、ToolRegistry）的测试。

所属阶段：S03 工具系统
说明：
  - 全部离线运行，不访问真实网络。
  - 覆盖自动 JSON Schema 生成、参数校验、异常隔离、tool_call_id 一一对应、
    CancelledError 不被吞掉、以及和 Agent Loop 联动的端到端自纠错测试。
"""

import asyncio
from typing import Annotated

import pytest
from pydantic import BaseModel, Field

from harness.events import StopReason
from harness.loop import Agent, run
from harness.messages import (
    AssistantMessage,
    FinishReason,
    ModelRequest,
    ModelResponse,
    ToolCall,
    ToolResult,
)
from harness.testing import ScriptedProvider
from harness.tools import ToolRegistry, function_tool


class _Filter(BaseModel):
    keyword: str
    limit: int = 10


# ---------------------------------------------------------------- Schema 生成与正常执行


def test_function_tool_generates_json_schema_from_type_hints() -> None:
    """从类型注解、默认值、Annotated Field 说明、嵌套 BaseModel 自动生成干净的 JSON Schema。"""

    @function_tool(read_only=True)
    def search(
        query: Annotated[str, Field(description="搜索关键词")],
        filt: _Filter,
        case_sensitive: bool = False,
    ) -> str:
        """在文档中搜索内容。"""
        return f"{query}:{filt.keyword}:{case_sensitive}"

    spec = search.spec
    assert spec.name == "search"
    assert spec.description == "在文档中搜索内容。"
    assert search.read_only is True

    schema = spec.parameters
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    # 顶层辅助类名 title 已清理，但保留嵌套模型所需的 $defs
    assert "title" not in schema
    assert "$defs" in schema
    assert schema["required"] == ["query", "filt"]
    assert schema["properties"]["query"]["description"] == "搜索关键词"
    assert schema["properties"]["case_sensitive"]["default"] is False


@pytest.mark.asyncio
async def test_function_tool_supports_sync_async_and_custom_metadata() -> None:
    """同时支持同步函数、异步函数、无参函数，以及自定义 name / description / read_only。"""

    @function_tool(name="custom_add", description="把两个数相加", read_only=True)
    def _impl(a: int, b: int = 10) -> int:
        return a + b

    @function_tool(read_only=True)
    async def fetch_tag() -> str:
        """异步获取标签。"""
        await asyncio.sleep(0)
        return "v1"

    registry = ToolRegistry([_impl, fetch_tag])

    r1 = await registry.execute(ToolCall(id="c1", name="custom_add", arguments='{"a": 5}'))
    r2 = await registry.execute(ToolCall(id="c2", name="fetch_tag", arguments="{}"))

    assert r1 == ToolResult(tool_call_id="c1", content="15", is_error=False)
    assert r2 == ToolResult(tool_call_id="c2", content="v1", is_error=False)


@pytest.mark.asyncio
async def test_function_tool_formats_various_return_types() -> None:
    """返回值不是 str（dict / BaseModel / int / None）时自动转为对模型友好的字符串。"""

    @function_tool
    def return_dict() -> dict[str, object]:
        """返回字典。"""
        return {"city": "北京", "temp": 25}

    @function_tool
    def return_model() -> _Filter:
        """返回 pydantic 模型。"""
        return _Filter(keyword="hello", limit=3)

    @function_tool
    def return_none() -> None:
        """无返回值。"""
        return None

    registry = ToolRegistry([return_dict, return_model, return_none])

    r_dict = await registry.execute(ToolCall(id="c1", name="return_dict", arguments="{}"))
    r_model = await registry.execute(ToolCall(id="c2", name="return_model", arguments="{}"))
    r_none = await registry.execute(ToolCall(id="c3", name="return_none", arguments="{}"))

    assert r_dict.content == '{"city": "北京", "temp": 25}'
    assert '"keyword":"hello"' in r_model.content
    assert r_none.content == ""


def test_registry_preserves_order_and_supports_subset() -> None:
    """specs 保持注册顺序（对 S13 Prompt Caching 关键），并支持按名字切出子集（S28 预留）。"""

    @function_tool(read_only=True)
    def t_b() -> str:
        """工具 B。"""
        return "b"

    @function_tool(read_only=True)
    def t_a() -> str:
        """工具 A。"""
        return "a"

    registry = ToolRegistry([t_b, t_a])
    assert registry.names == ("t_b", "t_a")
    assert [s.name for s in registry.specs] == ["t_b", "t_a"]

    sub = registry.subset(["t_a"])
    assert sub.names == ("t_a",)

    with pytest.raises(KeyError, match="missing"):
        registry.subset(["missing"])


# ---------------------------------------------------------------- 各种坑的复现测试


def test_pitfall_read_only_defaults_to_false() -> None:
    """坑（🔗 D010）：工具忘记标注 read_only 时，必须保守默认 False。

    否则 S18 可能把写操作误当只读并发执行，S19 可能给危险工具自动放行。
    """

    @function_tool
    def delete_something(target: str) -> str:
        """删除目标。"""
        return target

    assert delete_something.read_only is False


def test_pitfall_missing_type_annotation_rejected() -> None:
    """坑：函数参数漏写类型注解。

    如果悄悄当成 Any，JSON Schema 会失去类型信息，校验也形同虚设。应在注册时立刻报错。
    """

    def untyped(x) -> str:  # type: ignore[no-untyped-def]
        """缺少参数类型。"""
        return str(x)

    with pytest.raises(TypeError, match="缺少类型注解"):
        function_tool(untyped)


def test_pitfall_varargs_rejected() -> None:
    """坑：*args / **kwargs 无法表达为固定的 JSON Schema 属性，应在注册时立刻报错。"""

    def with_args(*args: str) -> str:
        """可变位置参数。"""
        return ",".join(args)

    def with_kwargs(**kwargs: str) -> str:
        """可变关键字参数。"""
        return str(kwargs)

    with pytest.raises(TypeError, match=r"\*args"):
        function_tool(with_args)
    with pytest.raises(TypeError, match=r"\*\*kwargs"):
        function_tool(with_kwargs)


def test_pitfall_missing_description_rejected() -> None:
    """坑：工具没有 docstring 也没传 description，模型不知道何时该调用它。注册时立刻报错。"""

    def no_doc(x: int) -> int:
        return x

    with pytest.raises(ValueError, match="description"):
        function_tool(no_doc)


def test_pitfall_duplicate_tool_name_rejected() -> None:
    """坑：注册同名工具如果静默覆盖，后面的工具会悄悄顶掉前面的，极难排查（如 S25 MCP）。"""

    @function_tool(name="dup")
    def first() -> str:
        """第一个。"""
        return "1"

    @function_tool(name="dup")
    def second() -> str:
        """第二个。"""
        return "2"

    registry = ToolRegistry([first])
    with pytest.raises(ValueError, match="已经注册"):
        registry.register(second)


@pytest.mark.asyncio
async def test_pitfall_hallucinated_tool_name_returns_error_with_available_list() -> None:
    """坑：模型幻觉出不存在的工具名。

    不处理会抛 KeyError 让程序崩溃；正确做法是返回 is_error=True 的 ToolResult，
    绑定相同的 tool_call_id，并附上可用工具列表帮助模型自己改正。
    """

    @function_tool(read_only=True)
    def get_weather(city: str) -> str:
        """查天气。"""
        return city

    registry = ToolRegistry([get_weather])
    result = await registry.execute(
        ToolCall(id="call_99", name="search_web", arguments='{"q":"news"}')
    )

    assert result.tool_call_id == "call_99"
    assert result.is_error is True
    assert "search_web" in result.content
    assert "get_weather" in result.content


@pytest.mark.asyncio
async def test_pitfall_invalid_json_arguments_returns_error_result() -> None:
    """坑：模型给出的 arguments 不是合法 JSON（例如输出被截断或少了引号）。

    不能让 json.loads 抛 JSONDecodeError 崩掉 Loop，要转成 ToolResult 回传给模型。
    """

    @function_tool
    def add(a: int, b: int) -> int:
        """相加。"""
        return a + b

    registry = ToolRegistry([add])
    result = await registry.execute(ToolCall(id="call_bad_json", name="add", arguments='{"a": 1,'))

    assert result.tool_call_id == "call_bad_json"
    assert result.is_error is True
    assert "JSON" in result.content


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_args", ["[1, 2]", "42", "null", '"hello"'])
async def test_pitfall_non_object_json_arguments_returns_error_result(raw_args: str) -> None:
    """坑：arguments 是合法 JSON，但不是 JSON 对象（键值对），而是数组、数字、null 或字符串。"""

    @function_tool
    def add(a: int, b: int) -> int:
        """相加。"""
        return a + b

    registry = ToolRegistry([add])
    result = await registry.execute(ToolCall(id="c_non_obj", name="add", arguments=raw_args))

    assert result.tool_call_id == "c_non_obj"
    assert result.is_error is True
    assert "JSON 对象" in result.content


@pytest.mark.asyncio
async def test_pitfall_empty_arguments_string_handled_gracefully() -> None:
    """坑：部分模型调用无参工具时传空字符串 "" 而不是 "{}"。

    无参工具应正常执行；有必填参数的工具则应走 Schema 校验，给出明确的缺参提示。
    """

    @function_tool(read_only=True)
    def ping() -> str:
        """返回 pong。"""
        return "pong"

    @function_tool
    def greet(name: str) -> str:
        """打招呼。"""
        return f"hi {name}"

    registry = ToolRegistry([ping, greet])

    ok = await registry.execute(ToolCall(id="c1", name="ping", arguments="   "))
    missing = await registry.execute(ToolCall(id="c2", name="greet", arguments=""))

    assert ok == ToolResult(tool_call_id="c1", content="pong", is_error=False)
    assert missing.tool_call_id == "c2"
    assert missing.is_error is True
    assert "name" in missing.content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_args", "expected_field"),
    [
        ('{"a": 1}', "b"),  # 缺少必填参数
        ('{"a": "不是数字", "b": 2}', "a"),  # 类型不匹配
        ('{"a": 1, "b": 2, "extra": 3}', "extra"),  # Schema 之外的多余参数（extra="forbid"）
    ],
)
async def test_pitfall_schema_validation_errors_returned_cleanly(
    raw_args: str, expected_field: str
) -> None:
    """坑：JSON 合法但不符合 Schema（缺参数、类型错、多余参数）。

    应返回简洁的错误提示（不夹带 pydantic 官方文档 URL 浪费 token），让模型照着改。
    """

    @function_tool
    def add(a: int, b: int) -> int:
        """相加。"""
        return a + b

    registry = ToolRegistry([add])
    result = await registry.execute(ToolCall(id="c_schema", name="add", arguments=raw_args))

    assert result.tool_call_id == "c_schema"
    assert result.is_error is True
    assert expected_field in result.content
    assert "errors.pydantic.dev" not in result.content


@pytest.mark.asyncio
async def test_pitfall_tool_exception_returned_as_error_result() -> None:
    """坑：工具函数内部抛出异常（同步和异步）。

    不处理会让整个 Agent 程序崩溃；正确做法是捕获并转成 is_error=True 的 ToolResult。
    """

    @function_tool
    def divide(a: int, b: int) -> float:
        """整数除法。"""
        return a / b

    @function_tool
    async def boom() -> str:
        """模拟异步失败。"""
        await asyncio.sleep(0)
        raise RuntimeError("数据库连接断开")

    registry = ToolRegistry([divide, boom])

    r_sync = await registry.execute(ToolCall(id="c1", name="divide", arguments='{"a": 1, "b": 0}'))
    r_async = await registry.execute(ToolCall(id="c2", name="boom", arguments="{}"))

    assert r_sync.tool_call_id == "c1"
    assert r_sync.is_error is True
    assert "ZeroDivisionError" in r_sync.content

    assert r_async.tool_call_id == "c2"
    assert r_async.is_error is True
    assert "RuntimeError" in r_async.content
    assert "数据库连接断开" in r_async.content


@pytest.mark.asyncio
async def test_pitfall_cancelled_error_is_not_swallowed() -> None:
    """坑（asyncio 关键规矩）：工具执行期间任务被取消，CancelledError 绝对不能被当成普通异常吞掉。

    如果写了 `except BaseException:`，用户按 Ctrl+C 或超时取消（S07）时工具层会把取消信号吃掉，
    导致取消失效。这里用 asyncio.Event 精确卡在工具执行中途再取消。
    """
    # asyncio.Event：一次性信号灯，类似 Java 的 CountDownLatch(1)。
    # started.set() 亮灯，await started.wait() 等灯亮。
    started = asyncio.Event()

    @function_tool
    async def slow_tool() -> str:
        """假装耗时很久的工具。"""
        started.set()
        await asyncio.sleep(60)
        return "never"

    registry = ToolRegistry([slow_tool])
    # asyncio.create_task：把协程提交给事件循环并发运行（Java 类比：executor.submit）。
    # 负责等待和取消这个 task 的是下面的 cancel() + pytest.raises(CancelledError) 中的 await。
    task = asyncio.create_task(
        registry.execute(ToolCall(id="c1", name="slow_tool", arguments="{}"))
    )

    # 并发：等 slow_tool 真正进入 sleep 后再发起取消，避免取消发生在协程启动之前。
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


def test_pitfall_mutating_external_registry_does_not_mutate_agent() -> None:
    """坑（不变量 I6）：创建 Agent 后继续往外部 registry 注册工具，不应悄悄改变已创建的 Agent。"""

    @function_tool
    def t1() -> str:
        """工具 1。"""
        return "1"

    @function_tool
    def t2() -> str:
        """工具 2。"""
        return "2"

    registry = ToolRegistry([t1])
    agent = Agent(name="a", provider=ScriptedProvider([]), tools=registry)
    registry.register(t2)

    assert agent.tools.names == ("t1",)
    assert registry.names == ("t1", "t2")


@pytest.mark.asyncio
async def test_pitfall_loop_recovers_across_all_tool_error_types_with_matching_ids() -> None:
    """端到端坑测试：同一轮连续触发 4 种错误（不存在、非法 JSON、Schema 错、抛异常），
    Loop 不崩且 4 条 ToolResult 的 tool_call_id 一一对应，下一轮模型看到错误后自己改对并完成。
    """

    @function_tool(read_only=True)
    def divide(a: int, b: int) -> float:
        """计算 a 除以 b。"""
        return a / b

    provider = ScriptedProvider[ModelRequest, ModelResponse](
        [
            # 第 1 轮：同时犯下 4 种典型错误
            ModelResponse(
                message=AssistantMessage(
                    tool_calls=(
                        ToolCall(id="c1", name="no_such_tool", arguments="{}"),
                        ToolCall(id="c2", name="divide", arguments='{"a": 10, '),
                        ToolCall(id="c3", name="divide", arguments='{"a": "十", "b": 2}'),
                        ToolCall(id="c4", name="divide", arguments='{"a": 10, "b": 0}'),
                    )
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            # 第 2 轮：模型读完 4 条错误回传后，给出正确调用
            ModelResponse(
                message=AssistantMessage(
                    tool_calls=(ToolCall(id="c5", name="divide", arguments='{"a": 10, "b": 2}'),)
                ),
                finish_reason=FinishReason.TOOL_CALLS,
            ),
            # 第 3 轮：给出最终回复
            ModelResponse(
                message=AssistantMessage(content="修正后算出来是 5.0。"),
                finish_reason=FinishReason.STOP,
            ),
        ]
    )

    agent = Agent(name="math", provider=provider, tools=ToolRegistry([divide]))
    result = await run(agent, "帮我算 10 除以 2")

    assert result.stop_reason is StopReason.COMPLETED
    assert result.turns == 3
    assert result.output_text == "修正后算出来是 5.0。"

    tool_results = [m for m in result.state.messages if isinstance(m, ToolResult)]
    assert [(r.tool_call_id, r.is_error) for r in tool_results] == [
        ("c1", True),
        ("c2", True),
        ("c3", True),
        ("c4", True),
        ("c5", False),
    ]
    assert tool_results[4].content == "5.0"
    provider.assert_exhausted()
