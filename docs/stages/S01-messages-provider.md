# S01：统一消息模型 + 第一个 Provider

> 所属：Phase 1 最小闭环　｜　难度：★　｜　状态：✅ 已完成
> 相关代码：`src/harness/messages.py`、`src/harness/providers/base.py`、`src/harness/providers/openai_compat.py`
> 相关测试：`tests/test_messages.py`、`tests/test_openai_compat.py`
> 演示脚本：`examples/s01_chat.py`

---

## 1. 一句话说清楚

定一套**我们自己的"普通话"**（内部消息模型），再写一个**翻译官**（OpenAI 兼容适配器），负责把普通话翻译成 OpenAI 的"方言"发出去，再把回复翻译回来。以后接 Anthropic（S10），只需要再请一个翻译官，Harness 其他部分一行都不用改。

## 2. 要踩的坑

### 坑 1：内部格式和厂商格式混用

- **是什么**：直接拿 OpenAI 的 JSON 字典当内部数据结构到处传。
- **不处理会怎样**：接第二家 Provider 时，所有读写消息的地方都得改（违反不变量 I4）。
- **解法**：内部只用 `messages.py` 里的类型，格式转换只发生在 `openai_compat.py`。
- **复现测试**：`test_converts_all_message_types_to_openai_format`、`test_assistant_message_round_trip`

### 坑 2：arguments 是 JSON 字符串，不是对象，而且可能不合法

- **是什么**：协议里工具调用的参数是 `"arguments": "{\"city\":\"北京\"}"` 这样的**字符串**。模型偶尔会给出不合法的 JSON。
- **不处理会怎样**：如果解析响应时就 `json.loads`，遇到不合法的参数整个请求直接失败。正确做法是把错误回传给模型，让它自己改（S03）。
- **解法**：`ToolCall.arguments` 原样保存字符串，S01 不解析。
- **复现测试**：`test_pitfall_tool_call_arguments_is_json_string_not_object`

### 坑 3：只调用工具时 content 是 null（或空字符串）

- **是什么**：模型只调用工具、不说话时，OpenAI 返回 `content: null`；而 S01 用真实模型（DeepSeek `deepseek-flash`）实测时，返回的是空字符串 `""`。
- **不处理会怎样**：对 `None` 调 `.strip()` 会直接抛 `AttributeError`；反过来，如果用 `content is not None` 判断"模型有没有说话"，就会把 DeepSeek 的空字符串 `""` 误判成"模型说了话"。
- **解法**：`AssistantMessage.content` 类型是 `str | None`，原样保留和回传；下游判断"有没有文字"一律用真假值（`if message.content:`）。
- **复现测试**：`test_pitfall_assistant_content_null_when_only_calling_tools`、`test_pitfall_content_empty_string_instead_of_null`

### 坑 4：finish_reason 不可靠

- **是什么**：可能出现约定之外的值，或者是 null；部分兼容实现即使有工具调用，也返回 `"stop"`。
- **不处理会怎样**：Loop 如果只看 `finish_reason == "tool_calls"` 来决定是否执行工具，就会漏掉工具调用，Agent 莫名其妙地停下。
- **解法**：未知值映射成 `UNKNOWN` 并保留原始值；**Loop 以 `tool_calls` 是否为空为准**（已写进 ARCHITECTURE 第 6 节，S02 遵守）。
- **复现测试**：`test_pitfall_finish_reason_stop_but_has_tool_calls`、`test_pitfall_unexpected_finish_reason_becomes_unknown`

### 坑 5：兼容厂商的"小差异"

| 差异 | 解法 | 复现测试 |
|---|---|---|
| 不返回 `usage`，或者字段不完整 | `usage` 允许为 `None` | `test_pitfall_missing_usage_is_none` |
| 返回 `"tool_calls": null` | 当作没有工具调用 | `test_pitfall_tool_calls_null_treated_as_no_tool_calls` |
| 响应结构不完整 | 转换成带上下文的 `ProviderResponseError`，而不是光秃秃的 `KeyError` | `test_pitfall_malformed_response_raises_clear_error` |
| 网关出错时返回 200 + HTML 页面 | 检查是否为合法 JSON | `test_pitfall_non_json_200_response` |

### 坑 6：请求组装的细节

| 坑 | 解法 | 复现测试 |
|---|---|---|
| 没有工具时发送 `"tools": []`，OpenAI 返回 400 | 没有工具就整个省略 `tools` 字段 | `test_pitfall_empty_tools_field_is_omitted` |
| `base_url` 带末尾斜杠，拼出 `//chat/completions` | 拼接前去掉末尾斜杠 | `test_pitfall_base_url_trailing_slash` |
| OpenAI 协议没有 `is_error` 字段 | 转换时丢弃 | `test_pitfall_tool_result_is_error_dropped_for_openai` |

### 坑 7：工程上的小陷阱

| 坑 | 不处理会怎样 | 解法 | 复现测试 |
|---|---|---|---|
| httpx 默认超时只有 5 秒 | 模型稍微想久一点就 `ReadTimeout` | 默认超时设为 120 秒 | `test_pitfall_default_timeout_is_not_httpx_default` |
| 对象被打印进日志 | API Key 泄露 | 手写 `__repr__`，不展示密钥 | `test_pitfall_api_key_not_leaked_in_repr` |
| 关闭了外部传入的 HTTP 客户端 | 外部后续使用时报错 | 只关闭自己创建的客户端（谁创建谁关闭） | `test_pitfall_injected_client_not_closed_by_provider` |
| 消息被事后修改 | 历史不可信（违反 I3） | 所有消息 frozen，集合字段用 tuple | `test_pitfall_messages_are_immutable`、`test_pitfall_tool_calls_cannot_be_appended` |
| 存成 JSON 再读回来，分不清消息类型 | 持久化（S22）无法还原 | 用 `role` 做鉴别器 | `test_pitfall_deserialize_restores_correct_message_types` |

## 3. 业界怎么解决

| 框架 | 内部消息格式 | 优点 | 缺点 |
|---|---|---|---|
| Vercel AI SDK | 自己定义 system / user / assistant / tool 四种消息的联合类型，各 Provider 包负责转换 | 厂商中立，接新厂商只需写转换层 | 要维护一套自己的格式 |
| LiteLLM | 直接以 OpenAI 格式作为内部格式，再翻译成其他厂商的格式 | 用户上手零成本，OpenAI 生态的代码直接能用 | 其他厂商独有的能力（如 Anthropic 的 `is_error`、thinking block）很难自然地表达 |
| 我们 | 和 Vercel AI SDK 思路一致：四种消息的联合类型，字段取各家的并集（例如提前加入 `is_error`） | 不被一家绑死；S10 接 Anthropic 时不用改数据模型 | 多了一层转换代码 |

## 4. 我们的实现

### 4.1 整体结构

```mermaid
classDiagram
    class Message {
        <<联合类型，按 role 区分>>
    }
    class SystemMessage { content }
    class UserMessage { content }
    class AssistantMessage { content 可为 None; tool_calls }
    class ToolResult { tool_call_id; content; is_error }
    class ToolCall { id; name; arguments 原始字符串 }
    Message <|-- SystemMessage
    Message <|-- UserMessage
    Message <|-- AssistantMessage
    Message <|-- ToolResult
    AssistantMessage o-- ToolCall

    class Provider {
        <<Protocol 结构化接口>>
        complete(ModelRequest) ModelResponse
    }
    class OpenAICompatProvider
    class ScriptedProvider
    Provider <|.. OpenAICompatProvider : 签名一致即实现
    Provider <|.. ScriptedProvider : 签名一致即实现
```

### 4.2 一次请求的数据流

```mermaid
sequenceDiagram
    participant C as 调用方（以后是 Loop）
    participant P as OpenAICompatProvider
    participant F as 纯函数转换层
    participant API as 模型 API

    C->>P: complete(ModelRequest)
    P->>F: build_request_body()
    F-->>P: OpenAI 格式的 JSON
    P->>API: POST /chat/completions
    API-->>P: 响应 JSON
    P->>F: parse_openai_response()
    F-->>P: ModelResponse（内部格式）
    P-->>C: ModelResponse
```

### 4.3 关键代码导读

1. **联合类型 + 鉴别器**（`messages.py` 中的 `Message`）：`Annotated[A | B | C | D, Field(discriminator="role")]`，pydantic 根据 `role` 字段决定反序列化成哪个类。Java 类比：Jackson 的 `@JsonTypeInfo` + `@JsonSubTypes`，或者 sealed interface + record。
2. **`match` + `assert_never`**（`to_openai_messages`）：按消息类型分别转换。最后的 `assert_never` 保证将来新增消息类型却忘了处理时，pyright 会报错。Java 类比：对 sealed 接口的 switch 不写全会编译失败。
3. **Protocol 结构化接口**（`providers/base.py`）：`ScriptedProvider` 从没声明过"实现" Provider，但签名一致，就能直接当 Provider 用。这和 Java 必须显式写 `implements` 不同，更像 Go 的接口。
4. **格式转换是纯函数**：转换函数不碰网络，网络请求只在 `OpenAICompatProvider.complete()` 里。所以绝大部分测试都不需要模拟 HTTP。
5. **`async with`**：异步版的 try-with-resources，退出时自动调用 `aclose()` 关闭连接池。

### 4.4 取舍

| 我们选择了 | 放弃了 | 为什么 |
|---|---|---|
| 每种角色一个类 | 一个 Message 类加一堆可选字段 | 类型更精确：只有 `AssistantMessage` 有 `tool_calls`，只有 `ToolResult` 有 `tool_call_id`，写错了 pyright 能发现 |
| 提前加入 `is_error` 字段 | 等 S03 再加 | 数据模型最好一次想清楚（见 Q002）；Anthropic 协议有这个字段，S10 时不用改模型 |
| `arguments` 保存原始字符串 | 解析成 dict | 不合法的 JSON 要回传给模型（S03），解析失败不能在这一层发生 |
| 线上格式用 `dict` | 为 OpenAI 格式也建 pydantic 模型 | 线上格式只在转换函数里短暂存在，再建一套模型收益不大 |
| 网络异常暂时原样抛出 | 现在就统一包装 | 错误分类和重试属于 S05 |
| 统一使用 `system` 角色 | 对 OpenAI 新模型使用 `developer` 角色 | `system` 仍被兼容，且绝大多数兼容厂商只认 `system` |

## 5. 怎么验证

```bash
uv run pytest -v                 # 39 个测试，全部离线
uv run ruff check && uv run ruff format --check
uv run pyright
uv run mkdocs build --strict
```

用真实模型验证（手动运行，会产生少量费用）：

```bash
cp .env.sample .env     # 第一次使用时；然后在 .env 里填写 API Key、地址和模型名
uv run --env-file .env python examples/s01_chat.py
```

> `.env` 已被 `.gitignore` 忽略，不会提交。`uv run --env-file` 是 uv 自带的功能，不需要引入 python-dotenv 之类的依赖。

预期输出：第一段是普通回复和 token 用量；第二段 `文字回复` 通常是 `None` 或 `''`（实测 DeepSeek `deepseek-flash` 返回 `''`），并打印出一条 `get_weather` 工具调用（只展示，不执行）。已使用 DeepSeek `deepseek-flash` 真实运行验证通过。

## 6. 留给后续阶段的 TODO

- `TODO(S03)`：工具系统从 Python 类型注解自动生成 `ToolSpec`。
- `TODO(S04)`：Provider 接口增加流式方法。
- `TODO(S05)`：HTTP 错误和网络异常的分类与重试。
- `TODO(S09)`：`Usage` 加入缓存命中的 token 数。

## 7. 小练习

1. 把 `AssistantMessage.tool_calls` 的类型从 `tuple` 改成 `list`，看哪个测试失败，想想为什么。
2. 在 `to_openai_messages` 里删掉 `case ToolResult():` 分支，运行 `uv run pyright`，看 `assert_never` 报了什么错。
3. 用真实模型运行演示脚本，把 `HARNESS_BASE_URL` 换成两家不同的厂商，对比它们返回的 `finish_reason` 和 `usage` 有没有差异。
