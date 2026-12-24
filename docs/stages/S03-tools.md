# S03：工具系统

> 所属：Phase 1 最小闭环　｜　难度：★★　｜　状态：✅ 已完成
> 相关代码：`src/harness/tools/base.py`、`src/harness/tools/registry.py`、`src/harness/loop.py`
> 相关测试：`tests/test_tools.py`、`tests/test_loop.py`
> 演示脚本：`examples/s03_tools.py`

---

## 1. 一句话说清楚

给每个 Python 工具函数配上**自动说明书**和**安全防弹衣**：写完带类型注解的 Python 函数，自动生成发给模型的 JSON Schema；模型调用时不管犯什么错（叫错名字、JSON 写残、参数不对、工具自己报错），都**不让程序崩溃**，而是把清晰的错因装进 `ToolResult` 递回去，让模型自己改对。

## 2. 要踩的坑

### 坑 1：模型幻觉出不存在的工具名

- **是什么**：模型自己编了一个没注册的工具名（例如只给了 `divide`，它却调用 `div` 或 `search_web`）。
- **不处理会怎样**：`dict[call.name]` 直接抛出 `KeyError`，整个 Agent 崩溃。
- **解法**：返回 `ToolResult(tool_call_id=call.id, is_error=True)`，并在错误信息里顺手列出**当前真正可用的工具名**，帮模型下一轮改对。
- **复现测试**：`test_pitfall_hallucinated_tool_name_returns_error_with_available_list`

### 坑 2：参数不是合法 JSON，或者不是 JSON 对象

- **是什么**：模型输出可能半路截断（`'{"a": 1,'`），或者给出合法 JSON 但不是键值对对象（`"[1, 2]"`、`42`、`null`）；另外部分模型调用无参工具时会传空字符串 `""` 而不是 `"{}"`。
- **不处理会怎样**：`json.loads` 抛 `JSONDecodeError` 崩掉循环；或者把数组当字典传给 `**kwargs` 报 `TypeError`。
- **解法**：
  - 空字符串 / 纯空白先当作 `{}`（无参工具直接通过，有必填参数的工具交给下一步 Schema 校验报缺参）。
  - `JSONDecodeError` 和非 `dict` 类型各自返回明确的 `is_error=True` 错误提示。
- **复现测试**：`test_pitfall_invalid_json_arguments_returns_error_result`、`test_pitfall_non_object_json_arguments_returns_error_result`、`test_pitfall_empty_arguments_string_handled_gracefully`

### 坑 3：JSON 合法，但不符合 Schema（缺参数、类型错、多余参数）

- **是什么**：缺少必填字段、类型不对（把数字写成汉字），或者模型凭空编了一个 Schema 里没有的多余参数名。
- **不处理会怎样**：pydantic 默认 `extra="ignore"` 会悄悄把多余参数扔掉，模型还以为自己传的选项生效了；如果直接把 `str(ValidationError)` 原样塞回上下文，几十行官方文档链接会白白烧掉 token。
- **解法**：动态参数模型启用 `ConfigDict(extra="forbid")`（同时在 Schema 里生成 `"additionalProperties": false`），并把 `ValidationError.errors()` 提炼成简短的字段级错误列表回传给模型。
- **复现测试**：`test_pitfall_schema_validation_errors_returned_cleanly`

### 坑 4：工具函数内部抛异常（以及不能吞掉 `CancelledError`）

- **是什么**：工具自己可能报 `ZeroDivisionError`、`ValueError`、网络超时等；同时在 asyncio 下，用户取消任务会抛出 `asyncio.CancelledError`。
- **不处理会怎样**：不捕获普通异常会导致整个 Agent 崩溃；如果贪方便写了 `except BaseException:`，就会把 `CancelledError` 一起吞掉，导致 S07 的中断与超时彻底失效。
- **解法**：只捕获 `Exception`（在 Python 3.8+ 中 `CancelledError` 继承自 `BaseException` 而非 `Exception`），转成简洁的 `is_error=True` 结果；绝不吞掉 `CancelledError`。
- **复现测试**：`test_pitfall_tool_exception_returned_as_error_result`、`test_pitfall_cancelled_error_is_not_swallowed`

### 坑 5：`tool_call_id` 必须和结果严格一一对应

- **是什么**：一轮里有多个工具调用，其中有的成功、有的失败。
- **不处理会怎样**：漏掉任何一条或者 `tool_call_id` 写错，下一次请求就会违反不变量 I2，被模型 API 以 **HTTP 400** 拒绝。
- **解法**：`ToolRegistry.execute(call)` 的全部 5 条返回路径都强制绑定 `tool_call_id=call.id`。
- **复现测试**：`test_pitfall_loop_recovers_across_all_tool_error_types_with_matching_ids`

### 坑 6：注册期与架构上的小陷阱

| 坑 | 不处理会怎样 | 解法 | 复现测试 |
|---|---|---|---|
| `read_only` 忘记标注（🔗 D010） | S18 误把写操作并行化，S19 误自动放行危险工具 | 默认 `read_only=False`（安全默认） | `test_pitfall_read_only_defaults_to_false` |
| 工具函数参数缺类型注解或用 `*args` / `**kwargs` | Schema 失去约束，运行时才出怪错 | 包装时立刻抛 `TypeError` | `test_pitfall_missing_type_annotation_rejected`、`test_pitfall_varargs_rejected` |
| 工具没写 docstring 也没给 `description` | 模型不知道何时该用它 | 包装时立刻抛 `ValueError` | `test_pitfall_missing_description_rejected` |
| 重复注册同名工具 | 后注册的悄悄覆盖前面的（S25 MCP 极易踩坑） | `register()` 直接抛 `ValueError` | `test_pitfall_duplicate_tool_name_rejected` |
| 创建 Agent 后继续修改外部 `ToolRegistry` | 悄悄改掉已创建的 Agent（违反 I6） | `Agent.__post_init__` 拷贝一份快照 | `test_pitfall_mutating_external_registry_does_not_mutate_agent` |

## 3. 业界怎么解决

| 框架 | 做法 | 优点 | 缺点 | 出处 |
|---|---|---|---|---|
| OpenAI Agents SDK | `@function_tool` 检查函数签名动态生成 pydantic 模型与严格 JSON Schema；校验失败和执行异常默认转成错误文本交还模型（支持 `failure_error_function` 定制） | Schema 与校验同源，不会漂移；开发体验极顺手 | 需要处理 OpenAI strict schema 的额外限制（如全部字段必填） | `src/agents/function_schema.py`、`src/agents/tool.py` |
| Anthropic Tool Use / MCP | 工具自带 `input_schema`，生态里用元数据标注只读属性；失败时在 `tool_result` 中设置 `is_error: true` 并交由模型自纠错 | 协议层直接区分正常结果与错误结果 | 原生 API 不自动从 Python 函数生成 Schema，需要上层封装 | Anthropic Tool Use 官方文档 |
| 我们 | 借鉴 OpenAI Agents SDK 的动态 pydantic 模型思路 + Anthropic 的 `is_error` 标记 + D010 的 `read_only` 元数据，集中在 `Tool` 与 `ToolRegistry` 两个小文件里 | 零手工同步 Schema、报错精炼省 token、无缝对接 S02 Loop | 暂不支持复杂的自定义 Schema 转换或 OpenAI strict 强制全必填模式 | `src/harness/tools/base.py`、`src/harness/tools/registry.py` |

## 4. 我们的实现

### 4.1 整体结构

```mermaid
flowchart LR
    FN["Python 函数<br/>(def / async def + 类型注解)"] -->|"@function_tool"| TOOL["Tool（不可变）<br/>name / description / read_only<br/>args_model / handler"]
    TOOL -->|"register()"| REG["ToolRegistry"]
    REG -->|"specs"| MODEL["ModelRequest.tools<br/>发给模型"]
    TC["模型返回 ToolCall"] -->|"execute(call)"| PIPE["5 步安全管道<br/>1. 查名字 → 2. 解析 JSON → 3. 校验 Schema<br/>4. 调用函数 → 5. 捕获 Exception"]
    REG -.-> PIPE
    PIPE -->|"始终绑定 call.id"| TR["ToolResult(is_error=...)<br/>回传给模型"]
```

### 4.2 关键代码导读

1. **同源 Schema 与校验**（`src/harness/tools/base.py` 的 `_build_args_model`）：
   - 用 `inspect.signature` 和 `typing.get_type_hints(..., include_extras=True)` 提取参数名、类型、默认值以及 `Annotated[T, Field(description=...)]` 说明，交给 `pydantic.create_model` 动态构造模型类。
   - 这个类同时干两件事：发请求前用 `model_json_schema()` 生成说明书（并删掉无用的顶层 `title`），模型返回后用 `model_validate()` 做参数校验。说明书和安检永远一致，不可能漂移。
2. **同步 / 异步通吃与返回值规范化**（`Tool.invoke` 与 `_format_output`）：
   - `inspect.iscoroutinefunction` 自动区分 `async def` 和普通 `def`。
   - 返回 `dict` / `list` 时用 `json.dumps(..., ensure_ascii=False)` 保留中文原文，避免转成 `\uXXXX` 浪费 token；返回 `BaseModel` 用 `model_dump_json()`；返回 `None` 转成空串。
3. **5 步安全分发管道**（`src/harness/tools/registry.py` 的 `ToolRegistry.execute`）：
   - 依次完成：查工具 → 解析 JSON 对象 → Schema 校验 → 调用函数 → 捕获 `Exception`。
   - 任何一步失败都转成 `ToolResult(tool_call_id=call.id, is_error=True)`，Loop 不会崩，模型下一轮就能看见报错并自纠错。
4. **与 S02 Loop 无缝替换**（`src/harness/loop.py`）：
   - 移除 S02 临时占位的 `ToolExecutor` 回调，改为 `Agent.tools: ToolRegistry`（构造时自动 `copy()` 做快照守住 I6）。
   - `ToolRegistry.names` / `specs` 保持注册顺序，为 S13 Prompt Caching 铺路；`subset()` 为 S28 子 Agent 收窄工具集预留。

### 4.3 取舍

| 我们选择了 | 放弃了 | 为什么 |
|---|---|---|
| `ConfigDict(extra="forbid")` 拒绝多余参数 | pydantic 默认的 `extra="ignore"` | 悄悄丢弃模型传的参数会造成隐蔽错误；明确拒收让模型立刻知道该参数无效 |
| 提炼精简后的字段错误文本 | 直接 `str(ValidationError)` 或贴 Python 堆栈 | 省 token、不泄露内部路径和类名，模型更容易抓住重点改正 |
| 同步工具直接调用 | 全部包一层 `asyncio.to_thread` | S03 阶段的工具都是轻量计算，直接调用最清晰；耗时同步 I/O 在后续阶段按需放到线程池 |
| `Agent` 直接持有 `ToolRegistry` 快照 | 继续保留 `ToolSpec` + `ToolExecutor` 两个分离字段 | 避免 specs 和执行器不同步，也让 S18/S19 能直接按工具名读取 `tool.read_only`（D014） |

## 5. 怎么验证

```bash
uv run pytest -v                 # 79 个测试（S03 新增 23 个），全部离线
uv run ruff check && uv run ruff format --check
uv run pyright
uv run mkdocs build --strict
```

运行演示脚本：

```bash
# 离线模式：打印自动生成的 JSON Schema，并看模型连续犯错后自动改对
uv run python examples/s03_tools.py --offline

# 真模型模式（手动运行，产生少量费用）
uv run --env-file .env python examples/s03_tools.py
```

## 6. 留给后续阶段的 TODO

- `TODO(S06)`：在 `execute_tool` 层加入工具执行超时和大输出截断（保留头尾）。
- `TODO(S13)`：利用 `ToolRegistry.specs` 的稳定顺序，配合 Prompt Caching 提升缓存命中率。
- `TODO(S18)`：利用 `Tool.read_only` 标记，让同一轮里的多个只读工具并发执行、写工具串行执行。
- `TODO(S19)`：利用 `Tool.read_only` 和权限规则决定 `allow / ask / deny`。
- `TODO(S25)`：将外部 MCP 服务器暴露的工具包装成 `Tool` 注册进同一个 `ToolRegistry`（需要命名空间防重名）。
- `TODO(S28)`：使用 `ToolRegistry.subset()` 给子 Agent 分配收窄后的工具子集。

## 7. 小练习（可选）

1. 把 `src/harness/tools/base.py` 里的 `extra="forbid"` 改成 `extra="ignore"`，运行 `uv run pytest tests/test_tools.py`，看哪个测试失败，思考为什么悄悄丢弃模型传的参数很危险。
2. 把 `src/harness/tools/registry.py` 里的 `except Exception as error:` 改成 `except BaseException as error:`，跑一下测试，看 `test_pitfall_cancelled_error_is_not_swallowed` 如何立刻报警。
3. 给 `examples/s03_tools.py` 自己加一个带默认参数的新工具（例如四舍五入），运行 `--offline` 看它自动生成了怎样的 JSON Schema。
