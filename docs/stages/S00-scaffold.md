# S00：工程脚手架 + 脚本化假模型

> 所属：Phase 0 工程地基　｜　难度：★　｜　状态：✅ 已完成
> 相关代码：`src/harness/testing/scripted_provider.py`　｜　相关测试：`tests/test_scripted_provider.py`

---

## 1. 一句话说清楚

盖房子之前先搭脚手架：把**构建、检查、测试、文档**这一套工具准备好，再造一个**按剧本说台词的假模型**。以后每个阶段的测试都让它扮演 LLM，不联网、不花钱、每次结果都一样。

## 2. 要踩的坑

### 坑 1：测试依赖真实 LLM

- **是什么**：Agent 的测试如果直接调用真实模型，同样的输入每次输出都可能不同。
- **不处理会怎样**：测试时好时坏（flaky）、每跑一次都花钱、没有网络就跑不了。更麻烦的是，你**没法稳定地制造错误场景**，比如"第二次请求超时"。
- **解法**：用 `ScriptedProvider` 按剧本返回，剧本里放异常实例就能模拟报错。
- **复现测试**：`test_scripted_exception_is_raised`

### 坑 2：剧本用完了还被调用

- **是什么**：Agent 比预期多跑了一轮，又来调用模型，可剧本已经没有台词了。
- **不处理会怎样**：如果返回 `None`，调用方会在很远的地方才报出 `AttributeError: 'NoneType' object has no attribute ...`，很难看出是剧本的问题。
- **解法**：立刻抛出 `ScriptExhaustedError`，并说明"剧本有几步、这是第几次调用"。
- **复现测试**：`test_pitfall_script_exhausted_raises_clear_error`

### 坑 3：剧本没用完，测试就结束了

- **是什么**：剧本写了"调用工具 → 最终回答"两步，但 Agent 有 bug，第一步之后就退出了。
- **不处理会怎样**：测试照样通过，bug 被掩盖。
- **解法**：测试结尾调用 `assert_exhausted()`，检查剧本是否全部用完。
- **复现测试**：`test_pitfall_unused_script_steps_are_detected`

### 坑 4：记录下来的请求被事后修改

- **是什么**：Agent Loop 通常复用同一个消息列表，每轮往里追加消息。假模型如果只保存这个列表的**引用**，测试断言"第 1 次请求发了什么"时，看到的是追加之后的内容。
- **不处理会怎样**：断言结果和"当时实际发出去的内容"对不上，排查时会非常困惑。Java 里同样有这个问题：`List` 作为参数传递的是引用。
- **解法**：每次调用时保存请求的**深拷贝**（`copy.deepcopy`）。
- **复现测试**：`test_pitfall_recorded_request_not_affected_by_later_mutation`

## 3. 业界怎么解决

| 框架 | 做法 | 出处 |
|---|---|---|
| mini-swe-agent | `DeterministicModel`：构造时传入输出列表，每次调用按顺序返回一条；放在包内，配置里可以用 `deterministic` 这个简称引用 | `src/minisweagent/models/test_models.py` |
| OpenAI Agents SDK | `FakeModel`：用 `set_next_output()` 预设下一轮输出（也可以是一个异常），用 `add_multiple_turn_outputs()` 一次预设多轮 | `tests/fake_model.py` |
| 我们 | `ScriptedProvider`：构造时传入完整剧本（响应或异常），额外提供请求快照和"剧本用完"检查 | `src/harness/testing/scripted_provider.py` |

两家的核心思路一致：**把 LLM 当成一个可以预先编排输出的依赖，在测试里替换掉它**。Java 里对应的就是用 Mockito 给接口打桩：`when(llm.complete(any())).thenReturn(a, b).thenThrow(e)`。

## 4. 我们的实现

### 4.1 工具链：和 Java 的对照

| Python 工具 | 作用 | Java 世界的近似物 |
|---|---|---|
| `uv` | 管理 Python 版本、虚拟环境、依赖 | Maven / Gradle + SDKMAN |
| `pyproject.toml` | 项目元数据和工具配置 | `pom.xml` / `build.gradle` |
| `uv.lock` | 锁定所有依赖的精确版本 | Gradle 的 lockfile |
| `.venv/` | 项目私有的依赖安装目录 | 有点像项目独享的 `~/.m2` |
| `ruff` | 代码规范检查和格式化 | Checkstyle + Spotless |
| `pyright` | 静态类型检查 | `javac` 的类型检查 |
| `pytest` | 测试框架 | JUnit 5 |
| `mkdocs` + Material 主题 | 把 `docs/` 构建成网站 | 没有完全对应的，近似 Maven Site |

### 4.2 ScriptedProvider 的结构

```mermaid
sequenceDiagram
    participant T as 测试代码
    participant A as 被测对象（以后是 Agent Loop）
    participant P as ScriptedProvider

    T->>P: 创建，传入剧本 [响应1, 异常, 响应2]
    T->>A: 运行
    A->>P: complete(请求1)
    P->>P: 保存请求1的深拷贝
    P-->>A: 响应1
    A->>P: complete(请求2)
    P-->>A: 抛出异常
    A->>P: complete(请求3)
    P-->>A: 响应2
    T->>P: assert_exhausted()，检查剧本已用完
    T->>P: 断言 requests 里记录的请求
```

### 4.3 关键代码导读

1. **泛型**：`class ScriptedProvider[RequestT, ResponseT]` 是 Python 3.12 的新语法，等价于 Java 的 `class ScriptedProvider<RequestT, ResponseT>`。S00 还没有消息模型，所以先用泛型，S01 再具体化。
2. **`async def complete()`**：这是第一次出现 asyncio。要记住一点：调用 `provider.complete(x)` **不会执行函数体**，只会得到一个协程对象，必须 `await` 它才会运行。这一点和 Java 调用一个返回 `CompletableFuture` 的方法不同，后者调用时任务通常已经开始执行了。
3. **`await asyncio.sleep(0)`**：主动让出一次执行权，模拟真实网络请求时的挂起。现在看起来多余，但到了 S07（中断与取消）和多 Agent 阶段，就需要假模型在 `await` 点真正挂起，才能测出并发问题。
4. **剧本和请求都会复制**：构造时 `list(script)` 防止外部修改剧本；调用时 `copy.deepcopy(request)` 防止外部修改请求快照。

### 4.4 文档站点

- `mkdocs.yml` 配置了 Material 主题、中文界面、mermaid 渲染、亮色和暗色两种模式。
- `AGENTS.md` 必须放在仓库根目录（各家 Agent 工具约定从根目录读取），而 mkdocs 只认 `docs/` 里的文件。`tools/mkdocs_hooks.py` 在构建时把它嵌进 `docs/agents.md` 页面，并修正里面的相对链接。

### 4.5 取舍

| 我们选择了 | 放弃了 | 为什么 |
|---|---|---|
| 假模型放在 `src/harness/testing/` | 放在 `tests/` 下 | `examples/` 里的演示脚本也能用它离线运行；mini-swe-agent 也是放在包内 |
| 构造时一次给完整剧本 | OpenAI SDK 那样逐轮 `set_next_output()` | 一眼就能看到整场对话的全貌，读测试更直观 |
| 泛型的请求和响应类型 | 现在就定义消息模型 | 消息模型属于 S01，不提前实现 |
| 运行时依赖为空 | 先把 httpx、pydantic 装上 | 每个依赖都在真正需要它的阶段引入，引入理由清楚 |
| 固定使用 Python 3.12（`.python-version`） | 使用本机最新的 3.14 | 3.12 是项目支持的最低版本，在最低版本上开发，避免不小心用到更新版本才有的特性 |
| 代码路径在文档里用反引号书写 | 写成指向源码的链接 | 文档站点只包含 `docs/`，指向 `src/` 的链接在网页上会失效，`--strict` 构建也会报错 |

## 5. 怎么验证

```bash
uv sync                          # 安装依赖（需要联网）
uv run pytest -v                 # 运行测试
uv run ruff check                # 代码规范检查
uv run ruff format --check       # 格式检查
uv run pyright                   # 类型检查
uv run mkdocs build --strict     # 构建文档站点，任何警告都会导致失败
uv run mkdocs serve              # 本地预览：http://127.0.0.1:8000
```

## 6. 留给后续阶段的 TODO

- `TODO(S01)`：定义 Provider 接口和消息模型，让 `ScriptedProvider` 实现该接口，并具体化泛型参数。
- `TODO(S07)`：给 `ScriptedProvider` 加可配置的延迟，用来测试"请求进行中被取消"。

## 7. 小练习

1. 把 `complete()` 里的 `copy.deepcopy(request)` 改成直接 `request`，运行测试，看哪个测试失败、错误信息是什么。
2. 在 Python 交互环境里执行 `c = provider.complete("x")`，然后 `print(c)`，看看不加 `await` 时得到的是什么。再执行 `asyncio.run(c)` 对比一下。
3. 故意把某个测试的 `@pytest.mark.asyncio` 删掉，观察 pytest 怎么提示。
