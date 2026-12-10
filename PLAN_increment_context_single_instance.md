# 用户级唯一增量上下文与中断复用计划

> 状态：第一版已实现（Shell 通知入口已预留，具体后台 Shell 接入待 Shell 工具计划）  
> 范围：`atribot/LLMchat/LLM_supervisor.py`、`atribot/LLMchat/chat.py`、`atribot/core/type/chat_types.py`、`atribot/core/cache/management_chat_example.py`、通知接入  
> 关联文档：`PLAN_run_command_opencode_upgrade.md`（Shell 工具升级）  
> 目标：把当前“每次 `run()` 临时创建、用完即丢”的增量上下文，升级为**每个用户唯一、可中断、可复用、可接收异步通知**的用户级增量上下文。

---

## 0. 结论摘要

1. 你说的“临时上下文”就是 `GenerationRequestSimplify.increment_messages`，运行时由 `LLM_supervisor._RunState.history` 持有。
2. 现在它是一次性的：每次 `run()` 都新建，结束后把 assistant/tool 消息写回长期上下文，增量上下文本身丢弃。
3. 计划把它提升为 `IncrementContext`，挂在用户级类 `PrivateContext` 上：
   - 每个 `user_id` **最多一个**；
   - 新用户消息到来时，追加到同一个增量上下文；
   - 如果已有 run 在跑，**取消当前 run，用同一个上下文重新跑**；
   - 这样新消息能看到上一轮已经产生的 assistant/tool 消息，不会丢上下文。
4. 后台 Shell 完成通知也进入这个增量上下文：
   - 本轮还在跑：在本轮下一轮模型请求前 drain 进去，**不额外起内部思考**；
   - 本轮已结束：才起一次通知 run（这才是“内部思考”）。
5. 快命令不会触发额外内部思考；只有“命令比本轮活得久”时才需要。
6. `trigger_internal_thought`、定时自触发、Shell 通知、用户消息，全部走同一个用户级增量上下文，避免同一用户并发多个 run。

---

## 1. 现状：增量上下文到底是什么

### 1.1 请求里的 `increment_messages`

`atribot/LLMchat/LLM_supervisor.py`

`GenerationRequestSimplify`（约 124-159 行）：

```python
@dataclass(slots=True)
class GenerationRequestSimplify:
    model: str
    messages: ChatMessages
    """模型聊天的历史上下文（长期上下文）"""
    increment_messages: ChatMessages | None = None
    """增量上下文"""
    ...
```

`chat.py` 里三个入口都会设置它：

- `GroupChat.step()`（约 1087-1094 行）
- `PrivateChat.step()`（约 1485-1491 行）
- `GroupChat.trigger_internal_thought()`（约 1222-1229 行）
- `PrivateChat.trigger_internal_thought()`（约 1608-1614 行）

典型写法：

```python
request = replace(
    self.template_request_simplify,
    increment_messages=[message_builder.build()],
    messages=collapse_tool_media(original_context.get_messages()),
    ...
)
```

也就是说：

- `messages` = 长期上下文（`PrivateContext.chat_context` / `GroupContext.chat_context`）
- `increment_messages` = 本轮新加的内容（用户消息、内部触发提示等）

### 1.2 运行时的 `_RunState.history`

`LLM_supervisor._RunState.__init__()`（约 205-230 行）：

```python
class _RunState:
    def __init__(self, request):
        self.request = request
        self.history: Context = Context(messages=list(request.increment_messages or []))
        """本轮新增的上下文(increment + assistant/tool)"""
        ...
```

`_run_rounds()`（约 391-449 行）：

- 每轮请求 `state.payload_messages()`（= `state.history.get_messages()`）
- 模型返回 assistant 消息后：
  - 如果有 `tool_calls`，`state.history.add_assistant_tool_message(...)`
  - 执行工具，`state.history.add_tool_message(...)`
  - 进入下一轮
- 如果没有 `tool_calls`，`state.history.add_assistant_message(...)`，返回

`build_response()`（约 257-265 行）：

```python
return GenerationResponse(
    model=self.request.model,
    messages=self.history.messages,
    ...
)
```

所以“增量上下文”就是：

> 本轮从用户消息开始，到最终 assistant 回复为止，中间所有 assistant/tool 消息的集合。

### 1.3 当前的生命周期

`chat.py` 在 `run()` 结束后：

1. `original_context.add_user_message(self._format_stored_message(...))`
2. `self._store_response_messages(original_context, response.messages)`

例如 `PrivateChat.step()`（约 1515-1521 行）：

```python
original_context.add_user_message(
    self._format_stored_message(
        prompt=prompt,
        body=self._format_private_batch_body(events),
    )
)
self._store_response_messages(original_context, response.messages)
```

然后：

- 增量上下文（`state.history`）不再被使用；
- 只把 assistant/tool 消息写回长期上下文；
- 用户消息写入的是精简后的 `<context><prompt>...</prompt></context>`，不是完整提示词。

### 1.4 当前存在的问题

1. **同一用户可能并发多个 run**
   - 私聊有 `MessageAggregationWindow` 串行化，但新消息会等当前 run 结束后再开新 run。
   - 群聊没有按用户串行；同一用户在群里的两次触发可能并发，各自有独立的 `_RunState`。
   - `trigger_internal_thought`、定时自触发、未来的 Shell 通知都可能再开一个 run。

2. **新消息看不到进行中的 assistant/tool 消息**
   - 新 run 的 `increment_messages` 只有新消息；
   - 上一轮正在进行的工具调用结果还没写回长期上下文；
   - 模型可能重复调用工具、重复回答，或者不知道上一轮已经做了什么。

3. **中断后上下文丢失**
   - 流式中断有 `GenerationResponse` 续写机制，但用户新消息打断时没有“保留增量上下文”的机制。
   - `_RunState.history` 是局部的，run 结束/异常后很难复用。

4. **通知没有统一入口**
   - Shell 完成、定时触发、内部思考各自找入口；
   - 没有“这个用户当前只有一个会话上下文”的约束；
   - 容易出现同一用户多条回复交错、上下文顺序错乱。

5. **“每用户最多一个”没有保证**
   - `ChatManager.get_private_context()` 先 `get`，再 `await` 数据库，再写入字典；并发调用可能创建两个 `PrivateContext`，后写覆盖前写。

---

## 2. 目标与非目标

### 目标

1. **每用户唯一增量上下文**
   - `user_id -> IncrementContext`，全局最多一个。
   - 推荐挂在 `PrivateContext`（用户级类）上。
2. **新消息中断并复用**
   - 新用户消息到来时，追加到现有增量上下文；
   - 如果当前有 run，取消当前 run；
   - 用同一个增量上下文重新跑，保留已完成的 assistant/tool 消息。
3. **异步通知统一进入增量上下文**
   - Shell 完成、定时自触发、内部思考都提交为 `Notification`；
   - 不再各自开独立 run。
4. **快慢路径**
   - 快命令/本轮内完成：drain 进当前 run，不额外起内部思考；
   - 慢命令/本轮已结束：起一次通知 run。
5. **提交去重**
   - 只有最新 generation 的 run 能提交长期上下文；
   - 取消的 run 不提交，避免重复消息。
6. **可清理、可观测**
   - 有明确状态、日志、任务引用；
   - Bot 退出时取消任务，避免悬挂。

### 非目标

- 不改变长期上下文（`Context`）的存储格式和数据库结构。
- 不改变工具调用的 JSON 协议。
- 不在第一版做“Bot 重启后恢复未完成增量上下文”（可作为 Phase 4）。
- 不要求把群聊和私聊合并成一个长期上下文；只保证“增量上下文”按用户唯一。

---

## 3. 术语与数据模型

### 3.1 `IncrementContext`

建议新增：

`atribot/LLMchat/agent/context/increment_context.py`

```python
@dataclass
class IncrementContext:
    """用户级唯一增量上下文（进程内，不持久化）"""

    model_messages: list[ChatMessageDict] = field(default_factory=list)
    """真正发给模型的增量消息（完整提示词/多模态）"""

    commit_messages: list[ChatMessageDict] = field(default_factory=list)
    """完成后写回长期上下文的消息（精简用户消息 + assistant/tool）"""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    """保护 messages / task / generation 的锁"""

    task: asyncio.Task | None = None
    """当前唯一的 run task"""

    generation: int = 0
    """代际计数；每次新输入 +1，旧 run 不能提交"""

    state: Literal["idle", "running", "closing", "closed"] = "idle"
    """当前状态"""

    pending: deque["Notification"] = field(default_factory=deque)
    """运行中收到的异步通知，等待 drain"""

    pending_commit_messages: list[ChatMessageDict] = field(default_factory=list)
    """已 drain 的通知中需要写回长期上下文的消息"""

    last_input_at: float = 0.0
    """最后一次输入时间，用于防抖/归档"""

    created_at: float = field(default_factory=time.time)
    """创建时间"""

    notification_task: asyncio.Task | None = None
    """空闲态防抖通知 run 的 task"""

    stats: dict[str, Any] = field(default_factory=dict)
    """调试统计：run 次数、取消次数、通知次数等"""
```

### 3.2 双列表：`model_messages` 与 `commit_messages`

为什么需要两份？

- 模型需要看到**完整**用户提示（含环境信息、媒体、记忆片段等）。
- 长期上下文只需要保存**精简**的用户消息（`_format_stored_message`），否则历史会爆炸。
- assistant/tool 消息两边通常一样。

提交时：

- 用 `model_messages` 构建请求；
- 用 `commit_messages` 写回长期上下文；
- 清空两份。

### 3.3 `Notification`

```python
@dataclass
class Notification:
    notification_id: str
    kind: Literal["user", "shell", "internal", "tool"]
    model_message: ChatMessageDict
    """给模型看的消息（role=user/system）"""
    commit_message: ChatMessageDict | None
    """写回长期上下文的消息；None 表示不写入长期上下文"""
    created_at: float = field(default_factory=time.time)
    priority: int = 0
    """0=普通；user 消息优先级更高"""
    interrupt: bool = False
    """是否允许中断当前 run。用户消息 True；shell/internal 默认 False"""
    metadata: dict[str, Any] = field(default_factory=dict)
```

### 3.4 `IncrementRunner`

`IncrementContext` 本身不依赖 `PrivateChat` / `GroupChat`。具体“怎么构建请求、怎么提交”由 runner 提供：

```python
class IncrementRunner(Protocol):
    async def build_request(
        self,
        context: IncrementContext,
    ) -> GenerationRequestSimplify:
        """用 context.model_messages 构建 GenerationRequestSimplify"""

    async def execute(
        self,
        request: GenerationRequestSimplify,
    ) -> GenerationResponse:
        """调用 LLMCoordinator.collect()/run()"""

    async def commit(
        self,
        context: IncrementContext,
    ) -> None:
        """把 context.commit_messages 写回长期上下文"""

    async def finalize(
        self,
        context: IncrementContext,
        response: GenerationResponse,
    ) -> None:
        """token 统计、上下文裁剪、输入状态复位等"""

    async def on_error(
        self,
        context: IncrementContext,
        error: BaseException,
    ) -> None:
        """错误处理/用户提示"""

    async def drain(
        self,
        context: IncrementContext,
    ) -> list[ChatMessageDict]:
        """在模型轮次之间取出待注入通知（默认由 IncrementContext 实现）"""
```

`build_request` / `commit` / `finalize` 是 chat.py 现有逻辑的搬家，不是重写。

---

## 4. 状态机与时序

### 4.1 状态

```text
        submit(user)
             │
             ▼
        ┌─────────┐   task 完成/提交   ┌──────┐
        │ running │ ─────────────────▶ │ idle │
        └────┬────┘                    └──────┘
             │ 新用户消息 / interrupt
             ▼
        ┌─────────────┐
        │ interrupting │  cancel 旧 task
        └──────┬──────┘
               │ 旧 task 退出
               ▼
        ┌─────────┐
        │ running │  generation+1，用同一 context 重新跑
        └─────────┘
```

- `idle`：没有 task；`model_messages` 可能为空（已提交）或非空（上次被取消/失败）。
- `running`：有唯一 task。
- `interrupting`：正在取消旧 task；期间新的用户消息继续追加，但不再重复取消。
- `closing` / `closed`：Bot 退出。

### 4.2 新用户消息

```text
用户消息 A
  -> context.submit(UserNotification(A), runner, interrupt=True)
  -> model_messages += A
  -> commit_messages += A'
  -> generation = 1
  -> 启动 task(run 1)

用户消息 B（run 1 还在跑）
  -> context.submit(UserNotification(B), runner, interrupt=True)
  -> model_messages += B
  -> commit_messages += B'
  -> generation = 2
  -> state = interrupting
  -> task.cancel()
  -> 等 task 退出（保留已完成的 assistant/tool 消息，丢弃未完成 tool_calls）
  -> 启动 task(run 2)，请求里包含 [A, B]

run 2 完成
  -> 如果 generation == 2
  -> commit(commit_messages)
  -> 清空 model_messages / commit_messages
  -> finalize(response)
  -> state = idle
```

关键点：

- **不是**开一个新上下文，而是同一个 `IncrementContext` 追加。
- 旧 run 被取消后**不能提交**；generation 守卫保证。
- 旧 run 已经完成的 assistant/tool 消息保留在 `model_messages` 里；新 run 能看到。
- 未完成的工具调用（流式半截 `tool_calls`）丢弃，避免格式错误；工具副作用由工具自己负责。

### 4.3 后台 Shell 完成（快/慢路径）

**快路径：本轮还活着**

```text
run 正在跑
  -> run_command(background=true) 返回 shell_id
  -> 模型继续调用其他工具/生成
  -> ShellJobManager 完成
  -> context.notify(ShellNotification)
  -> 因为 state == running：
       pending.append(notification)
       不取消当前 run
  -> LLMCoordinator 在下一轮请求前 drain：
       state.history.append(notification.model_message)
       继续下一轮模型请求
  -> 模型在本轮内看到 shell 结果
```

**慢路径：本轮已经结束**

```text
run 结束，state == idle
  -> ShellJobManager 完成
  -> context.notify(ShellNotification)
  -> 因为 state == idle：
       等待 notify_debounce_ms
       启动一次通知 run（这就是“内部思考”）
  -> 模型看到 shell 结果，决定回复/沉默
```

**为什么快路径不需要内部思考**

- 因为本轮还没结束，下一轮模型请求本来就要发；
- 把通知拼进这一轮的增量上下文即可，不需要额外开一次“内部思考”。

**为什么慢路径需要**

- 本轮已经结束，模型已经不再看上下文；
- 如果不启动一次 run，模型永远不会知道命令完成了。

### 4.4 定时自触发 / 内部思考

`trigger_internal_thought(custom_prompt, event)` 改为：

```python
notification = Notification(
    kind="internal",
    model_message={"role": "user", "content": f"<internal_thought>{prompt}</internal_thought>"},
    commit_message={"role": "user", "content": f"<context><prompt>{prompt}</prompt></context>"},
    priority=0,
    interrupt=False,
)
await context.notify(notification, runner)
```

- 如果用户正在聊天：不打断，排队，等当前 run 的下一个 drain 点。
- 如果 idle：按防抖后启动 run。
- 这样定时任务不会和用户消息抢同一个用户上下文。

### 4.5 取消 / 错误 / 重启

**取消（用户新消息）**

- `task.cancel()`。
- `LLMCoordinator.run()` 捕获 `asyncio.CancelledError`：
  - 已完成轮次的 assistant/tool 消息保留；
  - 当前流式半截内容按策略处理：
    - 纯文本：可以追加一条带 `[已中断]` 的 assistant 消息，或者丢弃；
    - 未完成 tool_calls：丢弃。
  - 不产出 `GenerationCompleted`。
- `IncrementContext` 等到 task 退出后，启动新 generation。

**错误（API 失败）**

- `LLMCoordinator` 内部已有备用模型/重试。
- 如果最终失败：
  - `runner.on_error()` 给用户提示；
  - `model_messages` 保留（下次用户消息可以接着用），或按策略清空；
  - `state = idle`。
- 不要让失败的增量上下文永久阻塞后续消息。

**Bot 重启**

- 第一版：增量上下文在内存，重启丢失；长期上下文已经定期落库，影响可控。
- Phase 4：把未提交的 `model_messages/commit_messages/pending` 写入 `temp/increment_contexts/<user_id>.json`，启动时恢复；需要处理重复提交和工具调用恢复，复杂度较高。

---

## 5. `LLM_supervisor` 改造

### 5.1 共享 `history`，不再复制

当前：

```python
self.history = Context(messages=list(request.increment_messages or []))
```

改为：

```python
if request.increment_context is not None:
    # 直接复用 context.model_messages 这个 list 对象，保证 _RunState 的增删
    # 对 IncrementContext 立即可见；Context 只是提供 get_messages() 等便捷方法。
    self.history = Context(messages=request.increment_context.model_messages)
else:
    self.history = Context(messages=list(request.increment_messages or []))
```

新增字段（二选一）：

- 方案 A：`GenerationRequestSimplify.increment_context: IncrementContext | None = None`
- 方案 B：`GenerationRequestSimplify.history: Context | None = None`（更轻量，只共享 `Context`）

推荐 A：`IncrementContext` 还能提供 `drain_notifications()`、`generation` 等。

`_RunState.build_response()` 继续返回 `messages=self.history.messages`；由于 `history` 是共享的，调用方在 run 结束后可以直接看到完整的增量消息。

### 5.2 取消安全

`LLMCoordinator.run()` 增加：

```python
try:
    async for event in self._run_rounds(state):
        yield event
except asyncio.CancelledError:
    state.on_cancel()
    raise
...
```

`_RunState.on_cancel()`：

- 把当前流式 accumulator 的**纯文本**部分按策略并入 `history`；
- 丢弃未完成 `tool_calls`；
- 不记录 `GenerationCompleted`；
- 更新 `reply_text`/`reasoning_content`（可选，用于日志）。

注意：

- `asyncio.CancelledError` 不能被 `except Exception` 吞掉；当前 `run()` 的 `except Exception` 需要显式排除 `CancelledError`。
- `_stream_round` 的 `except Exception` 也要排除 `CancelledError`，否则会被当成流式中断去续写。

### 5.3 轮次间 drain 通知

`_run_rounds()` 在两个位置调用 drain：

1. 每次 `_execute_tools()` 之后、下一轮模型请求之前。
2. 模型没有 `tool_calls`、准备 `return` 之前。

伪代码：

```python
async def _run_rounds(self, state):
    ...
    for round_index in range(_MAX_TOOL_ROUNDS):
        ...
        if not tool_calls:
            state.history.add_assistant_message(...)

            # 最终返回前，检查是否有异步通知
            if await self._drain_notifications(state):
                continue

            return

        state.history.add_assistant_tool_message(...)
        async for event in self._execute_tools(state, tool_calls):
            yield event

        # 工具执行后，检查是否有异步通知
        if await self._drain_notifications(state):
            continue
```

`_drain_notifications(state)`：

```python
async def _drain_notifications(self, state):
    ctx = state.request.increment_context
    if ctx is None:
        return False
    messages = await ctx.drain_notifications()
    if not messages:
        return False
    state.history.extend(messages)
    return True
```

- `continue` 会再请求一次模型；这次请求的 `payload_messages()` 已包含通知。
- 注意 `_MAX_TOOL_ROUNDS` 上限；通知轮次也计数，避免无限循环。
- `StepSummary` 会为通知轮次产出一条；这是正常的。

### 5.4 请求/响应/提交

- `request.increment_context` 由 chat.py 注入。
- `GenerationResponse.messages` 仍然是 `history.messages`，但调用方不再用它提交（避免重复）；提交由 `IncrementContext` 的 `commit` 完成。
- `_restore_resume`（API 错误续写）仍然可用；由于 `history` 共享，恢复时不要再 `extend` 已存在的消息，避免重复。需要检查：
  - 如果 `request.generation_response` 来自同一个 `IncrementContext`，恢复逻辑要幂等；
  - 建议在 `GenerationResponse` 里记录 `history_generation`，只恢复一次。

---

## 6. `chat.py` 改造

### 6.1 `PrivateChat.step()`

当前流程（约 1455-1555 行）一次性完成：

1. 构建 `MessageBuilder`
2. 取 `private_context.chat_context`
3. 构建 `request`
4. 调模型
5. 发送回复
6. 写回上下文
7. token 统计/裁剪

改为：

```python
async def step(self, events, prompt):
    latest = events[-1]
    user_id = latest.user_id
    private_context = await self.chat_manager.get_private_context(user_id)
    context = private_context.increment_context

    builder = await self.prompt_structure(...)

    turn = Notification(
        kind="user",
        model_message=builder.build(),
        commit_message={
            "role": "user",
            "content": self._format_stored_message(
                prompt=prompt,
                body=self._format_private_batch_body(events),
            ),
        },
        interrupt=True,
    )

    runner = PrivateIncrementRunner(
        chat=self,
        private_context=private_context,
        latest=latest,
        events=events,
        prompt=prompt,
        uid=uuid.uuid4().hex,
    )
    await context.submit(turn, runner)
```

`PrivateIncrementRunner` 负责：

- `build_request`：和当前 `step` 里的 `replace(...)` 一样，但 `increment_messages=context.model_messages`。
- `execute`：`await self.chat._request_model_with_fallback_(...)`。
- `commit`：把 `context.commit_messages` 写入 `private_context.chat_context`；使用 `Context.async_lock`。
- `finalize`：token 统计、`record_validity_check`、总结、`set_input_status(user_id, 0)`。
- `on_error`：发送错误提示，复位输入状态。

`step` 本身可以立即返回。`MessageAggregationWindow._drain_routine` 会继续处理下一批；如果下一批到来，`context.submit` 会取消当前 run 并复用上下文。

### 6.2 `GroupChat.step()`

当前流程（约 1051-1158 行）类似。改为：

- 用 `chat_manager.get_private_context(user_id).increment_context` 作为用户级增量上下文（即使长期上下文是群级）。
- `runner` 的 `commit` 目标：
  - 如果 `self._user_global_context` 为真：写回 `private_context.chat_context`；
  - 否则：写回 `group_context.chat_context`。
- 群聊的多个用户有各自的增量上下文，可以并发；但写回同一个 `GroupContext.chat_context` 时要加锁：
  - 复用 `Context.async_lock`，或新增 `commit_lock`。
- 群聊没有 `MessageAggregationWindow`；每次事件 `step` 都提交。如果同一用户快速连发，`context.submit` 会取消上一个 run 并复用，符合“中断拿着接着使用”。

### 6.3 `trigger_internal_thought()`

当前 `GroupChat.trigger_internal_thought()`（约 1160-1282 行）和 `PrivateChat.trigger_internal_thought()`（约 1575-1668 行）各自构建请求、调用模型、写回上下文。

改为：

```python
notification = Notification(
    kind="internal",
    model_message=builder.build(),
    commit_message={
        "role": "user",
        "content": self._format_stored_message(prompt=prompt, group_id=group_id, user_id=user_id),
    },
    interrupt=False,
)
await context.notify(notification, runner)
```

- 如果用户正在聊天，内部思考排队，不打断。
- 如果 idle，按防抖后启动 run。
- `schedule_self_trigger` 不需要改，继续调用 `trigger_internal_thought` 即可。

### 6.4 提交与 `finalize`

把当前 `step` 尾部的逻辑搬到 runner：

```python
async def commit(self, context):
    async with target_context.async_lock:
        for msg in context.commit_messages:
            target_context.messages.append(msg)
        # 或者继续用 _store_response_messages 的折叠逻辑

async def finalize(self, context, response):
    # token 统计
    # record_validity_check + summarize
    # set_input_status(user_id, 0)
```

注意：

- `commit_messages` 里的 assistant/tool 消息要经过 `collapse_tool_media`，和当前 `_store_response_messages` 一致。
- 用户消息已经在提交列表里，不要再额外 `add_user_message`，避免重复。
- 如果 `commit` 失败，保留 `commit_messages`，下次重试；不要清空。

### 6.5 双列表的维护

- `submit` 用户消息时：
  - `model_messages.append(turn.model_message)`
  - `commit_messages.append(turn.commit_message)`
- 模型产生 assistant/tool 消息时：
  - 由 `LLMCoordinator` 写入共享 `history`（即 `model_messages`）；
  - run 结束后，`commit` 从 `model_messages` 里筛出 assistant/tool，追加到 `commit_messages`，或直接由 `GenerationResponse.messages` 提供。
- 更简单的做法：
  - `commit_messages` 只保存用户消息（精简版）；
  - run 成功后，把 `response.messages` 里的 assistant/tool 追加到 `commit_messages`；
  - 一起写回长期上下文。

推荐：

```python
commit_messages = [
    *user_commit_messages,
    *filter_assistant_tool(response.messages),
]
```

这样不需要在运行过程中同步两份 assistant/tool 消息。

---

## 7. `ChatManager` / `PrivateContext`

### 7.1 挂到用户级类

`atribot/core/type/chat_types.py` 的 `PrivateContext` 增加：

```python
increment_context: "IncrementContext" = field(default_factory=IncrementContext, init=False)
"""用户级唯一增量上下文（进程内，不持久化）"""
```

`PrivateContext` 已经是 `ChatManager.private_dict[user_id]` 的值，天然按用户唯一。

### 7.2 保证 `get_private_context` 不重复创建

当前 `ChatManager.get_private_context()`（`management_chat_example.py` 约 289-325 行）：

```python
if private_example := self.private_dict.get(user_id):
    ...
else:
    stored = await self.lifecycle_manager.get_user_context(user_id)
    ...
    private_example = self.private_dict[user_id] = PrivateContext(...)
    return private_example
```

并发调用时，两个协程可能都走到 `else`，各自创建一个 `PrivateContext`，后写覆盖先写。

修复：

```python
self._private_locks: dict[int, asyncio.Lock] = {}

async def get_private_context(self, user_id: int) -> PrivateContext:
    lock = self._private_locks.setdefault(user_id, asyncio.Lock())
    async with lock:
        if ctx := self.private_dict.get(user_id):
            ctx.update_time()
            return ctx
        stored = await self.lifecycle_manager.get_user_context(user_id)
        ...
        ctx = self.private_dict[user_id] = PrivateContext(...)
        return ctx
```

同样的锁用于 `get_group_context()`。

### 7.3 生命周期

- `PrivateContext.increment_context` 随 `PrivateContext` 创建。
- `ChatManager.groom_context_storage()` 归档不活跃上下文时：
  - 如果增量上下文非空/有 task，不应归档；或先取消 task、提交/丢弃后再归档。
  - 建议：`last_msg_at` 更新时也更新 `increment_context.last_input_at`；归档前检查 `increment_context.state`。
- `ChatManager.cleanup()`：
  - 遍历 `private_dict`，取消所有 `increment_context.task` / `notification_task`；
  - 记录未提交消息数量；
  - 可选：写回长期上下文或落盘。

---

## 8. 通知投递

### 8.1 新增 `UserIncrementContextManager`

建议放在 `atribot/LLMchat/increment_context_manager.py` 或 `atribot/LLMchat/agent/context/manager.py`。

职责：

- 按 `user_id` 找到 `PrivateContext.increment_context`；
- 提供 `notify_shell_result(origin, shell_notification)`；
- 提供 `notify_internal_thought(...)`；
- 提供 `submit_user_message(...)`（可选，chat.py 也可以直接拿 context）。

```python
class UserIncrementContextManager:
    def __init__(self, chat_manager: ChatManager):
        self.chat_manager = chat_manager

    async def get_context(self, user_id: int) -> IncrementContext:
        private_context = await self.chat_manager.get_private_context(user_id)
        return private_context.increment_context

    async def notify_shell_result(self, origin, notification):
        if origin.user_id is None:
            return False
        context = await self.get_context(origin.user_id)
        await context.notify(notification, runner_factory=...)
        return True
```

Shell 工具层不直接依赖 `ChatManager`，而是依赖一个 `ShellResultSink` 协议；实现由这个 manager 提供。

### 8.2 Shell 通知消息格式

```text
<shell_notification shell_id="sh_xxx" status="completed" exit_code="0" duration="12.3s">
<command>...</command>
<workdir>...</workdir>
<output>
...末尾 3000 字符...
</output>
<log>...</log>
</shell_notification>
```

附加提示：

```text
这是后台 Shell 命令完成通知，不是用户新消息。
请判断是否需要告知用户、继续执行后续操作，或保持沉默。
```

### 8.3 `IncrementContext.notify()`

```python
async def notify(self, notification: Notification, runner: IncrementRunner) -> None:
    async with self.lock:
        self.pending.append(notification)
        self.last_input_at = time.time()

        if self.state == "running":
            # 不取消当前 run；等它在下一个 drain 点取走
            return

        if self.state == "idle":
            # 防抖后启动通知 run
            self._schedule_notification_run(runner)
```

`drain_notifications()`：

```python
async def drain_notifications(self) -> list[ChatMessageDict]:
    async with self.lock:
        if not self.pending:
            return []
        notifications = list(self.pending)
        self.pending.clear()

    messages = []
    for n in notifications:
        messages.append(n.model_message)
        if n.commit_message is not None:
            self._pending_commit_messages.append(n.commit_message)
    return messages
```

- `_pending_commit_messages` 在最终 commit 时并入。
- 如果通知在 run 结束后才被 drain（不应该），保留到下一次 run。

### 8.4 防抖

- `notify_debounce_ms`（建议 500-1000ms）。
- `idle` 时收到多个通知：
  - 取消上一个 `notification_task`，重新计时；
  - 时间到后一次 run 处理所有 pending。
- 用户消息不防抖：立即提交并打断。

### 8.5 避免不必要的内部思考

规则：

1. `run_command` 前台完成：直接 tool 结果，不通知。
2. `background=true` 且本轮内完成：drain 进本轮，不额外 run。
3. `background=true` 且本轮结束：一次通知 run。
4. 用户消息先到：用户 run 开始；Shell 完成时 drain 进用户 run，不额外 run。
5. 多个 Shell 同时完成：防抖合并为一次 run。
6. 工具描述明确：短命令用 `background=false`，长命令才用 `true`。

---

## 9. 并发、锁、去重

### 9.1 锁的层次

| 锁 | 保护 |
|---|---|
| `IncrementContext.lock` | `model_messages`、`commit_messages`、`task`、`generation`、`pending` |
| `Context.async_lock`（长期上下文） | 写回长期上下文、读取构建请求 |
| `ChatManager._private_locks[user_id]` | 防止重复创建 `PrivateContext` |
| `ChatManager._group_locks[group_id]` | 防止重复创建 `GroupContext` |

### 9.2 去重

- `notification_id` 去重：`drain` 时跳过已处理的 id。
- `generation` 守卫：旧 run 不能 commit，不能清空新消息。
- `ShellJob.notified`：Shell 完成只通知一次。
- `Notification` 只 drain 一次；drain 后从 `pending` 移除。

### 9.3 顺序

- 用户消息按提交顺序追加。
- 通知按到达顺序追加；同一批 drain 保持顺序。
- Shell 通知在用户消息之后到达时，追加在用户消息之后；模型看到的时间顺序正确。

### 9.4 限制

- 每个用户同时最多一个 run（硬约束）。
- `_MAX_TOOL_ROUNDS` 之外，增加 `max_notification_rounds`（建议 5），防止 Shell 通知导致无限工具循环。
- 同一用户连续通知 run 冷却（如 3 秒），避免刷屏。
- 群聊多用户并发提交时，长期上下文写入串行化。

---

## 10. 持久化与重启

### 第一版

- `IncrementContext` 只在内存。
- Bot 重启：
  - 未提交的增量消息丢失；
  - 长期上下文由现有 `ChatManager` 定期落库，影响可控；
  - Shell 日志仍在磁盘，`check_command` 可以读日志。
- 文档中明确这个限制。

### Phase 4（可选）

- 在 `IncrementContext` 变化时写 JSON：
  ```text
  temp/increment_contexts/<user_id>.json
  ```
- 内容：
  - `model_messages`
  - `commit_messages`
  - `pending`
  - `generation`
  - `updated_at`
- 启动时：
  - 读取并恢复；
  - 旧 `generation` 失效；
  - 未完成 tool_calls 丢弃；
  - 重新调度通知。
- 需要处理敏感内容、体积、并发写。

---

## 11. 实施阶段

### Phase 1：`IncrementContext` 类

- 新增 `increment_context.py`。
- 实现 `submit` / `notify` / `drain` / `cancel` / `commit` 骨架。
- 单元测试：单 task、generation、取消、通知 drain。

### Phase 2：挂到用户类

- `PrivateContext` 增加字段。
- `ChatManager` 加锁，保证唯一创建。
- `cleanup` 取消任务。
- 单元测试：并发 `get_private_context` 只创建一个实例。

### Phase 3：`LLM_supervisor` 共享 history

- `GenerationRequestSimplify` 增加 `increment_context`。
- `_RunState` 使用共享 history。
- 取消安全、drain notifications。
- 现有 `test_llm_stream.py` 回归。

### Phase 4：私聊接入

- `PrivateChat.step` 改为 submit。
- `PrivateIncrementRunner` 实现 build/execute/commit/finalize。
- 私聊聚合窗口行为验证。
- 新消息中断复用验证。

### Phase 5：群聊 + 内部触发

- `GroupChat.step` 接入。
- `trigger_internal_thought` 接入。
- 群聊多用户并发/长期上下文锁。
- 定时自触发回归。

### Phase 6：Shell 通知接入

- 依赖 Shell 工具计划。
- `UserIncrementContextManager.notify_shell_result`。
- 快路径 drain / 慢路径通知 run。
- 防抖、冷却、去重。

### Phase 7：收尾

- 持久化（可选）。
- 监控日志/统计。
- 文档更新。

---

## 12. 测试计划

### 12.1 单元测试

`tests/test_increment_context.py`：

- `submit` idle -> 只创建一个 task。
- `submit` while running -> 旧 task 取消，新 task 一个，消息为 [A, B]。
- 旧 task 不能 commit（generation 守卫）。
- `notify` while running -> 不取消，进入 pending。
- `drain` -> 返回通知并按顺序追加。
- `notify` idle -> 防抖后启动一次 run。
- 多个通知防抖合并为一次。
- `commit` 只执行一次，清空消息。
- `cancel` 保留已完成消息，丢弃未完成 tool_calls。
- 错误后状态回到 idle，后续消息可继续。

### 12.2 集成测试

- `tests/integration/test_private_chat_flow.py` 扩展：
  - 假模型延迟响应；
  - 用户发消息 A，run 未完成时发 B；
  - 断言：只有一个最终回复；请求里同时包含 A/B；长期上下文没有重复。
- 群聊：
  - 同一用户两次触发 -> 一个 context；
  - 两个用户 -> 两个 context，互不影响。
- 定时触发：
  - 用户聊天中触发内部思考 -> 排队，不并发。
- Shell：
  - 后台命令在本轮内完成 -> 同一轮多一次模型请求，没有额外通知 run。
  - 后台命令在本轮结束后完成 -> 一次通知 run。
  - 前台命令 -> 没有通知 run。
  - 多个 Shell 同时完成 -> 防抖合并。

### 12.3 回归

- `tests/integration/test_llm_stream.py`
- `tests/integration/test_private_chat_flow.py`
- `tests/integration/test_group_chat_flow.py`
- `tests/integration/test_message_flow.py`
- `tests/test_message_aggregation_window.py`

重点关注：

- 工具调用轮次；
- 流式中断续写；
- token 统计；
- 长期上下文内容/顺序；
- 发送文本没有重复。

---

## 13. 风险与开放问题

### 风险

1. **取消时机**：工具执行到一半被取消，副作用可能已发生；Shell 命令会继续在后台跑，其他工具不一定可回滚。
2. **消息重复提交**：generation/commit 锁写错会导致长期上下文重复；需要严格测试。
3. **群聊长期上下文并发**：两个用户的 runner 同时 commit，必须加锁。
4. **通知循环**：Shell 完成 -> 模型回复 -> 又执行 Shell -> 又通知；需要冷却/轮次上限。
5. **输入状态**：`set_input_status` 在多次打断时可能一直是 1；finalize/cancel 都要复位。
6. **归档竞争**：`ChatManager` 归档时如果增量上下文还在跑，可能把长期上下文归档掉；需要检查状态。
7. **提示词缓存**：增量上下文变化会改变请求前缀；这是预期的，但注意不要每轮都重排历史。
8. **`MessageAggregationWindow` 延迟**：私聊窗口 7 秒才 flush，新消息打断可能要等窗口关闭；如果希望更即时，需要缩短窗口或给窗口加“立即 flush”信号。
9. **`user_global_context`**：群聊/私聊长期上下文可能共享，增量上下文按用户唯一；commit 目标要明确。
10. **子代理/无 user_id**：`sub_agent` 等场景没有用户级上下文，通知应 fallback 到发送端或丢弃。

### 开放问题

1. 增量上下文按 **user_id** 唯一，还是按 **(chat_scope, group_id, user_id)** 唯一？
   - 推荐先按 `user_id`，符合“user 级别最多一个”。
2. 用户新消息是否无条件打断当前 run？
   - 推荐是；但可以加一个最短运行时间/防抖，避免连续打断。
3. Shell/内部通知是否允许打断用户 run？
   - 推荐不打断，只排队 drain；用户消息才打断。
4. 取消时纯文本半截 assistant 消息保留还是丢弃？
   - 推荐保留并加 `[已中断]` 标记，或按模型格式要求丢弃；需要在实现前定。
5. 增量上下文是否需要跨重启持久化？
   - 第一版不做；Phase 4 可选。
6. 通知 run 是否要计入用户 token 统计？
   - 建议计入，和普通 run 一样。
7. 通知 run 是否要发送“正在处理后台结果”之类的用户可见状态？
   - 建议不发送，避免刷屏；只在模型决定回复时发送。

---

## 14. 文件清单

### 新增

- `atribot/LLMchat/agent/context/increment_context.py`
- `atribot/LLMchat/increment_context_manager.py`（或 `agent/context/manager.py`）
- `tests/test_increment_context.py`
- `tests/integration/test_increment_context_flow.py`

### 修改

- `atribot/LLMchat/LLM_supervisor.py`
  - `GenerationRequestSimplify` 增加 `increment_context`
  - `_RunState` 共享 history
  - 取消安全
  - 轮次间 drain notifications
- `atribot/LLMchat/chat.py`
  - `PrivateChat.step`
  - `GroupChat.step`
  - `trigger_internal_thought`（两个）
  - runner 的 build/commit/finalize
  - 输入状态复位
- `atribot/core/type/chat_types.py`
  - `PrivateContext.increment_context`
- `atribot/core/cache/management_chat_example.py`
  - `get_private_context` / `get_group_context` 加锁
  - `cleanup` 取消增量任务
  - 归档时检查增量状态
- `atribot/LLMchat/tools/sandbox_tools/shell_jobs.py`（Shell 计划）
  - 完成通知调用 `ShellResultSink`
- `atribot/LLMchat/tools/sandbox_tools/tools.py`（Shell 计划）
  - `message_data` -> `ShellOrigin`
- `atribot/LLMchat/tools/README.md`
  - 说明增量上下文与通知机制（可选）

### 不改

- 长期上下文数据库表结构。
- `MessageAggregationWindow` 的核心逻辑（第一版保留；只改 `PrivateChat.step` 的返回时机）。
- 工具 JSON 协议。
- `schedule_self_trigger` 的调度逻辑（只改它调用的 `trigger_internal_thought` 内部实现）。
