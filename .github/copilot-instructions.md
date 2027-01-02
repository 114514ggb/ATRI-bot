````instructions
# ATRI-bot AI Coding Instructions

## Architecture Overview
- **Entry Point**: `main.py` → `atribot/bot_framework.py`（`BotFramework.create()` 工厂方法）；服务在 `initialize()` 中**严格按顺序**注册/解析，初始化完成后依次执行 `_platform_manager.start_all()` 与 `_start_runtime_services()`（启动定时循环 + Web 管理面板后台任务）
- **实际初始化流程**（`BotFramework.initialize()`，见 `atribot/bot_framework.py`）:
  1. 注册 `config`（atriConfig 实例）
  2. `_register_services()` — 分两组注册：`_SERVICE_CLASSES`（类名即服务名，含 `CommandLoader`、`PluginManager`、`MessageSender`）和 `_NAMED_SERVICE_CLASSES`（显式指定服务名的类：`AsyncPostgreSQL`→`"database"`、`ToolManager`→`"MCP"`、`LLMConnectionManager`→`"LLMSupplier"`、`ToolCalls`→`"ToolCalls"`）
  3. 创建 `PlatformManager`（`atribot/core/platform/manager.py`）并注册（cleanup=`stop_all`，另手动补写 `_type_map`）；发送能力入口统一走 `PlatformManager` / `atriMessageEvent.send_client`，**不再注册 `SendMessage` 服务**（旧桥接 `container.register("SendMessage", ...)` 已移除），无适配器时仅 warning
  4. `_start_sandbox()` — **在服务解析之前**启动沙盒（可选，失败不阻断）：由 `sand_box.type` 选择后端 `docker`（默认）/ `none|no_sandbox|local`（本机直执行）/ `e2b`，统一经 `sandbox/factory.py` 构建，成功后注册容器服务 `"SandBox"`（cleanup=`stop`）
  5. `_resolve_services()` — 按以下 `_RESOLVE_TARGETS` 顺序解析（实例化 + 依赖注入 + `initialize()`），共 21 项：
     `HTTPClient` → `TimeTriggerSupervisor` → `MCP`(ToolManager) → `database`(AsyncPostgreSQL) → `TokenManager` → `LLMSupplier`(LLMConnectionManager) → `SkillsManager` → `MemorySystem` → `UserSystem` → `ChatManager` → `EmojiCore` → `MessageSender` → `PermissionsManagement` → `ToolCalls` → `MediaProcessor` → `CommandSystem` → `CommandLoader` → `LLMCoordinator`（服务名即类名）→ `GroupChat` → `PrivateChat` → `PluginManager`（最后解析，其 `initialize()` 会扫描并加载 `config.file_path.plugins` 下全部插件）
  6. `_register_message_storage()` — 挂载 `WhitelistMiddleware`（群白名单过滤）到 Pipeline，并接入消息存储 `MessageStore`（`container.register_class` + `resolve` 得到单例；`queue.set_overflow_handler(store.store)` + `event_bus.on_message(priority=101)(store.store)`）。`MessageStore` 分两条路：`users` / `user_group` 首次见到就**立即 await 写入**（`_seen_*` LRU 去重），`message` 正文进**有界队列**（上限 `MAX_PENDING`，满即丢弃并计数）由单 worker 按 `BATCH_SIZE`/`FLUSH_INTERVAL` 批量 `executemany`；worker 由容器 `cleanup()` 回收并冲尾（**不能**挂在 `create_background_task` 上）；`ChatManager` 自身注册为 Pipeline 中间件，负责向 `event._extra` 注入 `group_context` / `private_context`
  7. `_register_at_routes()` — 在 EventBus 上注册两条消息路由（两个聊天入口实例在此方法内直接构造）：
     - `@bus.on_message(rule=AtCommandRule(), priority=10)` → `CommandSystem.dispatch_command(event)`（`@` + `/` 开头的命令；处理完成后置 `event.stop_propagation = True`）
     - `@bus.on_message(priority=100)` → 群聊消息（`_extra` 含 `group_context`）走 `initiativeChat().decision(event, group_context)`（普通聊天 / 主动对话决策）；私聊消息（`_extra` 含 `private_context`）走 `privateChatTrigger().decision(event)`（LLM 私聊，受 `private_chat_white_list` 白名单限制）
     > 注：`AtCommandRule.order=10` < `AlwaysRule.order=50`，命令路由总是先于聊天路由执行
  8. `_platform_manager.start_all()` — 启动所有平台适配器 + EventBus 主循环
  9. `_start_runtime_services()` — 启动 `TimeTriggerSupervisor` 循环，并以受控后台任务（名称 `BotFramework.admin_panel`）启动内置 Web 管理面板（见「Web 管理面板」一节）
  > 注：旧的 `_register_network()` / `_start_network()` 已删除；`EventTrigger`、`message_router`（`core/message_manage.py`）已成遗留代码（不再解析/调用）
- **后台任务管理**: `BotFramework.create_background_task(coro, name=...)` 创建受控后台任务（自动跟踪、异常记录日志、`shutdown` 时统一取消）；`graceful_shutdown()` 使用 `asyncio.shield` 保护关闭流程不被取消；`shutdown()` 幂等，顺序为：停面板（≤8s）→ 取消后台任务 → 停 `TimeTriggerSupervisor` → 停适配器/EventBus（`PlatformManager.stop_all()`，幂等，容器清理时会重复调用）→ `container.shutdown()`（逆序清理：`MessageStore` 冲尾 → … → 数据库关池）
- **依赖注入**: 使用模块级单例 `container`（`from atribot.core.service_container import container` = `DIContainer()` 单例）核心 API：

  | 方法 | 说明 | 推荐 |
  |---|---|---|
  | `container.get_by_type(ClassName)` | 按类型获取实例：先精确匹配 `_type_map`，再 `isinstance` 遍历查找 | ✅ **优先使用** |
  | `container.get("ServiceName")` | 按名称获取已解析实例（不存在抛 `ValueError`） | ⚠️ 字符串回退 |
  | `container.exists(name)` | 检查服务是否已注册 | |
  | `container.register(name, obj, cleanup=None)` | 注册已创建的实例（同名覆盖会 warning），可选附带清理回调 | |
  | `container.register_class(cls, name=None)` | 注册类供后续 `resolve()` 自动实例化 + 注入依赖 | |
  | `container.register_factory(cls, factory, name=None)` | 注册自定义工厂函数（替代默认构造器） | |
  | `container.unregister(name)` | 注销服务及其清理回调，同时清理 `_type_map` | |
  | `container.resolve(cls)` | **最核心方法**（见下方详解） | |
  | `container.register_cleanup(name, handler)` | 单独注册清理回调（同名重复抛 `ValueError`） | |
  | `container.shutdown()` | 按**注册逆序**执行所有 cleanup 回调（`reversed` 遍历 `_cleanup_handlers`；不清理回调表，重复调用会重复执行） | |

  **`resolve(cls)` 详细流程**：
  1. 先尝试 `get_by_type(cls)`，若已解析则直接返回
  2. 通过 `ContextVar` 追踪解析栈，检测**循环依赖**（抛出 `RecursionError`）
  3. 查找 `_factories[cls]`（`register_class`/`register_factory` 注册的），若找不到且 `cls` 是类则用 `cls` 自身作为工厂
  4. 若工厂类继承 `ServiceBase` 且覆写了 `factory()` 类方法，则使用自定义工厂
  5. **依赖解析**（`_resolve_kwargs`）：检查工厂函数/构造器的类型注解，从容器中递归 `resolve()` 每个参数类型；参数有默认值且容器无法提供时保留默认值；无类型注解且无默认值的参数会报错
  6. 调用工厂获得实例（支持异步工厂）
  7. 若实例继承 `ServiceBase` 且覆写了 `initialize()`，则解析 `initialize` 的参数并调用
  8. 若实例继承 `ServiceBase` 且覆写了 `cleanup()`，提取为清理回调
  9. 调用 `register(name, instance, cleanup=cleanup)` 注册到容器

  **关键设计点**：
  - `_type_map: dict[type, str]` — 类型→名称映射，`register()` 时自动维护，同名类型覆盖会 warning
  - `_resolving_local: ContextVar` — 协程安全的循环依赖检测，不同协程各自维护独立解析栈
  - `shutdown()` 使用 `reversed(list(self._cleanup_handlers.items()))` 保证**先注册后清理**的顺序

- **ServiceBase 生命周期**（`atribot/core/service_container.py`）：服务可选择继承 `ServiceBase` 基类，它定义了三个可覆写的生命周期钩子：
  ```python
  class ServiceBase:
      @classmethod
      def factory(cls, **kwargs) -> Any:        # 自定义工厂（类方法），可转换容器依赖到 __init__ 参数
          return cls(**kwargs)
      async def initialize(self) -> None: ...   # 异步初始化（resolve 后自动调用）
      async def cleanup(self) -> None: ...      # 异步清理（shutdown 时自动调用）
  ```
  - `factory()` — 若覆写，`resolve()` 会用自定义工厂替代默认构造器典型用法：`AsyncPostgreSQL.factory(config)` 通过 `config` 从容器获取 `atriConfig` 并提取数据库连接参数（`host`/`port`/`user`/`password`，**库名取 `config.database.database`**）
  - `initialize()` — 若覆写，`resolve()` 在实例化后自动调用（同样注入参数），用于异步初始化逻辑
  - `cleanup()` — 若覆写，`resolve()` 自动提取为清理回调注册到容器，`shutdown` 时逆序调用
  - **不强制继承**：即使不继承 `ServiceBase`，只要在 `container.register(name, obj, cleanup=fn)` 时手动传入清理回调即可

- **消息流**: `NapCat`（外部QQ，OneBot v11）/`QQ 官方机器人` → 平台适配器（`OneBotAdapter`，支持 WebSocket client/server 与 HTTP；`QQBotAdapter`，官方 API v2 网关） → `MessageQueue` → `Pipeline`（`WhitelistMiddleware` 群白名单过滤 + `ChatManager` 上下文中间件） → `EventBus`（按 `PostType` 分发） → 监听器（存储入库 priority=101 / `AtCommandRule` 命令路由 / `initiativeChat`·`privateChatTrigger` 聊天路由 / 插件 handlers）；群聊由 `GroupChat` 处理，私聊由 `PrivateChat` 处理
- **适配器内部收发解耦（`atribot/core/platform/inbound.py`）**: 平台连接的读取循环只做三件事：`recv` → 解析帧 → `InboundPump.submit()`，**绝不在读取循环里 `await` 业务**。原因：OneBot 的 action 回包（`echo`）与事件共用同一条 socket，回包只能由读取循环读取；若读取循环等待业务、业务又等待 echo，就会互相等待直到超时（历史故障「拉取合并转发超时(8.0s)」）。三条不变式：① reader 只投递、`submit` 必须同步（内部 `put_nowait`），有界时丢弃并计数；② 单 worker 串行消费保证同源事件保序；③ sink（`OneBotAdapter._on_raw_message` / `QQBotAdapter._on_dispatch`）= 反序列化 + `MessageQueue.push`。registry 为 `connection.set_event_sink()` / `clear_event_sink()`；HTTP 上报模式不接泵（无共享读循环，直接 `await sink`）
- **QQ 官方机器人适配器（`qqbot`）**: 位于 `atribot/core/platform/qqbot/`（`auth.py` 取 token、`gateway.py` WS 网关 Identify/心跳/Resume、`api.py` HTTP 接口、`translate.py` 官方事件→OneBot 事件、`id_map.py` openid→整数、`cq.py` CQ 解析、`send.py` 发送、`adapter.py` 装配）。要点：订阅群 @ 消息与 C2C 消息（`intents = 1 << 25`），并同时支持平台下发的全量群消息事件 `GROUP_MESSAGE_CREATE`（正文 `<@openid>` 提及标记 / `mentions[].is_you` 判定 `is_at`，与 @ 事件按官方消息 ID 去重，其他机器人消息忽略）；`group_openid`/`user_openid` 经稳定哈希映射为 62 位整数（最高位置 1，避免与真实 QQ 号冲突），可用 `platforms.<name>.id_map` 手工指定，白名单可直接写 openid 字符串（`atriMessageEvent.get_platform_openid("group"|"user")`）；发送走被动回复（`msg_id` + `msg_seq`，5 分钟窗口、`max_passive_replies` 次上限），无被动目标时默认丢弃（`allow_proactive=true` 才发主动消息）；富媒体先 `POST /v2/{groups|users}/{id}/files`（url 或 base64 `file_data`）再以 `msg_type=7` 发送；禁言/戳一戳/贴表情/合并转发/群成员查询等能力为安全 no-op
- **数据库**: PostgreSQL + `pgvector`（HNSW 1024维，m=16/ef=64）+ `pgroonga` 扩展全异步，使用 `async with db as db:` 上下文管理器Schema 定义在 `docker/db/info.sql`，含自定义枚举 `permission_type`、`memory_category`
- **配置访问**: `atriConfig` 将 JSON 包装为支持点操作的 `ConfigObject`（`assets/config.json`）路径统一通过 `config.file_path.*` 访问，均为 `Path` 对象；多平台连接配置在 `config.platforms.<name>`（`adapter` 支持 `onebot`/`snowluma`/`qqbot`，`connection_type` 支持 `WebSocket_client`/`WebSocket_server`/`http`/`qqbot`，`WebSocket_client` 可用 `ws_path` 覆盖连接路径，默认 `/websocket`，旧别名 `"WebSocket"` 自动归一；`connection_type: "qqbot"` 使用 `app_id`/`app_secret`/`sandbox`/`intents`/`id_map`/`text_chunk_size`/`max_passive_replies`/`allow_proactive`，详见 `atribot/docs/qqbot-adapter.md`）；**配置默认值**：唯一来源是 `config_schema.py` 的 `ConfigSchema` dataclass 字段（同时充当 IDE 类型镜像），`atri_config.CONFIG_DEFAULTS` 由它自动生成，`atriConfig` 初始化时深度合并补齐（**只补内存、不写回文件**，日志打印"配置补全 N 项"，WebUI 下次保存时落盘），`reload_section()` 也会先补全该段；因此**禁止** `getattr(config.xxx, "key", 默认值)` 这类兜底写法，直接写 `config.model.connect.supplier`，缺键即视为拼写错误（`AttributeError` 提示检查 `CONFIG_DEFAULTS`）；新增配置项＝在对应 dataclass 加字段（默认值写在那里）并给 `atriConfig` 补注解；`file_path`/`platforms`/`network` 由类型化配置类自带默认值、不在表内；配置里 schema 之外的键只记一条 warning（`FreeForm` 标记的自由形态段如 `tool_presets`/`model.chat_parameter`/`tts.emotions` 不检查）
- **bot 账号信息**: 配置文件的 `account` 段已废弃（读取时仅告警并忽略）；`config.account` 是运行时值（`AccountInfo`，`id` 为 QQ 号、`name` 为昵称），由 `PlatformManager.start_all()` 在适配器启动后调用 `get_login_info` 自动填充**一次**（换号/改昵称需重启）：先以 0.2s 步进等待 `is_connected`，再以 1s 间隔重试，所有适配器共享统一上限 `LOGIN_INFO_TIMEOUT=10s`（`platform/manager.py`，刻意不配置化）；**超时只告警不阻断启动**（Web 管理面板与命令仍可用），此时 `config.account` 保持 `None`，`build_prompt.bot_id` 返回 `None` 且提示词中省略 bot QQ 号片段

## 完整服务名称表
| 服务名 | 类型 | 推荐获取方式 | Shutdown | 备注 |
|---|---|---|---|---|
| `log` | `Logger` | `get_by_type(Logger)` | — | 容器初始化时自动注册 |
| `config` | `atriConfig` | `get_by_type(atriConfig)` 或 `get("config")` | — | |
| `HTTPClient` | `HTTPClient` | `get_by_type(HTTPClient)` | — | 异步 HTTP 客户端（`get_bytes`/`post_form`/`post_json`） |
| `database` | `AsyncPostgreSQL` | `get_by_type(AsyncPostgreSQL)` 或 `get("database")` | ✅ `close_pool()` | 需 `async with` 使用 |
| `TokenManager` | `TokenManager` | `get_by_type(TokenManager)` | — | Token 用量统计 |
| `LLMSupplier` | `LLMConnectionManager` | `get_by_type(LLMConnectionManager)` 或 `get("LLMSupplier")` | ✅ `close()` | LLM 供应商连接管理 |
| `LLMCoordinator` | `LLMCoordinator` | `get_by_type(LLMCoordinator)` | — | LLM 调度协调（**服务名即类名**，不存在 `LLMSupervisor` 服务名）；`run()` 为异步生成器（流式事件 + `GenerationCompleted`），`collect()` 取最终响应 |
| `CommandSystem` | `CommandSystem` | `get_by_type(CommandSystem)` | — | 命令注册与解析 |
| `MemorySystem` | `MemorySystem` | `get_by_type(MemorySystem)` | — | 记忆系统门面（聚合 Retriever/Extractor/Consolidator） |
| `SandBox` | `SandBoxBase`（`DockerSandbox` / `NoSandbox` / `E2BSandbox`） | `get_by_type(SandBoxBase)` 或 `get("SandBox")`（先 `exists` 检查） | ✅ `stop()` | 后端由 `sand_box.type` 选定：docker（默认）/ local / e2b；初始化失败不阻断；工具层须惰性获取（见沙盒工具约束） |
| `SkillsManager` | `SkillsManager` | `get_by_type(SkillsManager)` | — | Agent Skills 加载与管理 |
| `MCP` | `ToolManager` | `get_by_type(ToolManager)` 或 `get("MCP")` | ✅ `terminate()` | MCP 通过后台队列（`mcp_service_queue`，init/terminate 指令）异步初始化，支持断线重连 |
| `TimeTriggerSupervisor` | `TimeTriggerSupervisor` | `get_by_type(TimeTriggerSupervisor)` | ✅ `stop()` | 定时任务调度 |
| `UserSystem` | `UserSystem` | `get_by_type(UserSystem)` | — | 用户信息管理 |
| `ChatManager` | `ChatManager` | `get_by_type(ChatManager)` | — | 群聊/私聊上下文管理；持有 `ChatTurnManager`（`.turns`）做轮次抢占与发送门，`context_key()` 给出上下文 key |
| `EmojiCore` | `EmojiCore` | `get_by_type(EmojiCore)` | — | 表情系统 |
| `MessageSender` | `MessageSender` | `get_by_type(MessageSender)` | — | AI 输出格式化（LaTeX/表情标签→图片 CQ、回复前缀）+ 发送降级纯文本；注入 `GroupChat`/`PrivateChat` |
| `PermissionsManagement` | `PermissionsManagement` | `get_by_type(PermissionsManagement)` | — | async 创建，权限 0-3 四级 |
| `PlatformManager` | `PlatformManager` | `get_by_type(PlatformManager)` | ✅ `stop_all()` | 多平台适配器管理器（持有 MessageQueue + Pipeline + EventBus），替代旧 `_register_network()`/WebSocket 单例 |
| `PluginManager` | `PluginManager` | `get_by_type(PluginManager)` | ✅ `cleanup()`（卸载全部插件） | 插件系统管理器，`initialize()` 自动扫描加载 `atribot/plugins/` |
| `CommandLoader` | `CommandLoader` | `get_by_type(CommandLoader)` | — | 命令模块加载器；`reload_commands()` 供 `/reload`（authority_level=3）热重载：清 `sys.modules` + 清双注册表后重扫 |
| ~~`EventTrigger`~~ | `EventTrigger` | — | — | **遗留代码**：已被 EventBus + 插件系统取代，不再在解析目标中 |
| ~~`WebSocket`~~ | `WebSocketServer` / `WebSocketClient` | — | — | **遗留代码**：已由 `PlatformManager` 取代（多平台配置见 `config.platforms.*`） |
| `ToolCalls` | `ToolCalls` | `get_by_type(ToolCalls)` 或 `get("ToolCalls")` | ✅ cleanup | 本地工具加载与预设管理 |
| `MediaProcessor` | `MediaProcessor` | `get_by_type(MediaProcessor)` | — | 多模态转文本（image/audio/video → text） |
| `GroupChat` | `GroupChat` | `get_by_type(GroupChat)` | — | 群聊 LLM 对话处理 |
| `PrivateChat` | `PrivateChat` | `get_by_type(PrivateChat)` | — | 私聊 LLM 对话处理 |

## 消息类型系统

### atriMessageEvent 事件信封（处理函数第一参数）
命令、插件与 EventBus 处理函数的**第一个参数固定为** `atriMessageEvent` 及其类型别名（`atribot/core/type/bot_types.py`）：

```python
from atribot.core.type.bot_types import (
    atriMessageEvent,       # 基类（泛型）
    MessageEventEnvelope,   # = atriMessageEvent[MessageEvent]，群聊/私聊消息通用
    GroupMessageEnvelope,   # 群聊消息
    PrivateMessageEnvelope, # 私聊消息
    NoticeEnvelope,         # 通知事件
    RequestEnvelope,        # 请求事件
    MetaEnvelope,           # 元事件
)
```

**常用属性**：

| 属性 | 说明 |
|---|---|
| `event` | 平台事件对象（OneBot 事件，如 `GroupMessageEvent`），含 `message_id`、`llm_formatted_message` 等 |
| `group_id` / `user_id` | 群号 / 发送者 QQ（无则为 `None`） |
| `is_at` | 是否 @ 了 Bot |
| `send_client` | 发送客户端（`SendClientBase`），用于发消息 |
| `source` | 来源平台标识（如 `napcat`） |
| `stop_propagation` | 设为 `True` 中断 EventBus 后续监听器的传播 |
| `prevent_default` | 设为 `True` 阻止默认行为 |
| `chat_scope` | 会话类型 `"group"` / `"private"`（`ChatScope`） |
| `direction` | 消息方向，如 `"incoming"` |
| `_extra` | 通用上下文挂载点（Pipeline 中间件写入，如 `event._extra["group_context"]` / `["private_context"]`） |
| `primeval` / `llm_formatted_message` | 原始事件字典 / AI 可读格式化消息 |
| 时序元数据 | `create_time` / `receive_time` / `process_time`；方法 `update_process_time()`；属性 `age_seconds` / `latency_seconds` / `node_elapsed_seconds` |

**常用方法**：

| 方法 | 说明 |
|---|---|
| `await event.send(SendMessage)` | 发送已构建的类型化消息（自动路由） |
| `event.text("...")` / `event.reply_text("...")` | 纯文本 / 回复+文本消息构建（reply 自动带原消息 ID） |
| `event.image(file, file_name=None, summary=None)` / `event.markdown(text)` | 图片 / Markdown 消息构建 |
| `event.message()` | 创建预填目标 ID 的类型化消息构建器 |
| `event.set_extra(key, value)` / `event.get_extra(key, default)` | 挂载 / 读取上下文数据 |
| `event.is_stale(max_age=300)` / `event.is_discardable(max_latency=60)` | 消息时效判断 |
| `await event.deliver_image(url_img, ...)` | 发送图片到当前会话（群发群、私发私，自动路由） |
| `await event.deliver_file(url_file, name=None, ...)` | 发送文件到当前会话 |
| `await event.deliver_merge_text(message, source="ATRI")` | 发送合并转发文本（长文本防刷屏） |
| `await event.deliver_audio(url_audio, ...)` | 发送语音到当前会话 |
| `await event.deliver_music(type, id=None, ...)` | 分享音乐卡片到当前会话 |

### ChatMessage 对象（内部 LLM 格式化模型）
`ChatMessage`（`atribot/core/type/chat_message_types.py`）仍存在，但**不再是处理函数的入参**，仅用于内部 LLM 消息格式化（`format_for_llm()`）：
```python
@dataclass
class ChatMessage:
    self_id: int              # 接收账号 QQ
    user_id: int | None       # 发送者 QQ
    group_id: int | None      # None = 私聊
    message_id: int           # 消息唯一 ID
    time: int                 # Unix 时间戳
    raw_message: str          # 原始 CQ 码文本
    user_cq_message: str      # 精简版 CQ 码文本
    primeval: dict            # 原始事件完整字典
    llm_formatted_message: str = ""  # AI 可读格式化消息（默认空，需调用 update_llm_formatted_message() 更新）
    pure_text: str = ""       # 提取的纯文本内容
    segments: List[MessageSegment] = field(default_factory=list)  # 结构化消息段列表
    sender_info: Dict[str, Any] = field(default_factory=dict)    # 发送者信息：{'user_id', 'nickname', 'card', 'role'}
    
    def update_llm_formatted_message(self) -> None  # 调用 format_for_llm() 更新 llm_formatted_message 字段
```

> **注意**：`sender_nickname` 不是独立字段，通过 `sender_info["nickname"]` 访问

### LLM 消息字典类型（TypedDict）
`atribot/core/type/llm_message_types.py` 按 OpenAI Chat Completions 的 message 格式定义上下文消息类型，供 `Context` / `MessageBuilder` / `LLMCoordinator` / `model_api` / `chat.py` 共用（**仅类型标注，运行期仍是 `dict`**）：
- `ChatRole`、`ChatContent`（`str` 或内容段列表）、`ChatContentPart`（`text` / `image_url` / `input_audio` / `video_url` / `file`）
- `ToolCallDict`（完整工具调用，区别于流式 delta 片段）、`SystemMessage` / `UserMessage` / `AssistantMessage` / `ToolMessage`
- `ChatMessageDict`（宽松版，用于动态拼装）、`ChatMessages`（`list[ChatMessageDict]`，上下文与 `messages` 参数的统一标注）

> 响应侧类型（流式 `Delta`/`ToolCall`、`ChatCompletion`、`ChatCompletionMessage`）仍在 `atribot/LLMchat/model_api/llm_types.py`，其中 `ExtraContent` / `GoogleThought` 由 core 模块定义并由它 re-export。

### MessageSegment 消息段类型
| 类名 | 用途 | 构造 |
|---|---|---|
| `TextSegment` | 纯文本 | `TextSegment(text)` |
| `MarkdownSegment` | Markdown 文本 | `MarkdownSegment(text)` |
| `XmlSegment` | XML 消息 | `XmlSegment(text)` |
| `ImageSegment` | 图片 | `ImageSegment(file: File, file_name=None, url=None, summary=None)` |
| `AtSegment` | @用户 | `AtSegment(user_id)` |
| `ReplySegment` | 回复消息 | `ReplySegment(message_id)` |
| `RecordSegment` | 语音 | `RecordSegment(file: File, file_name=None, url=None)` |
| `VideoSegment` | 视频 | `VideoSegment(file: File, file_name=None, url=None, thumb=None)` |
| `FaceSegment` | QQ 表情 | `FaceSegment(face_id)` |
| `MFaceSegment` | 商城表情 | `MFaceSegment(data: dict)`（含 summary/emoji_id/url） |
| `ForwardSegment` | 合并转发 | `ForwardSegment(id, content=None)` |
| `JsonSegment` | JSON 卡片 | `JsonSegment(json_data: dict \| str)` |
| `FileSegment` | 文件 | `FileSegment(file: File, file_name=None)` |
| `NodeSegment` | 转发节点 | `NodeSegment(content: list, nickname="ATRI-亚托莉", ...)` |
| `UnknownSegment` | 未适配类型 | `UnknownSegment(type_str, data)` |

> 媒体段说明：`FileMessageSegment`（抽象基类，持有 file/file_name/url/path/file_size）+ `TextDescriptableMixin` 提供 `text_description` 属性（MediaProcessor 识别文本缓存，供非多模态模型复用）；外部通过 `segment.text_description` 读/写

### File 封装类
`File` 是一个 `@dataclass`（`chat_message_types.py`），用于封装文件路径：
```python
@dataclass
class File:
    file: str  # 支持 file://、http(s)://、base64:// 协议前缀
```
- 工厂方法：`File.from_local_path(path)`（自动加 `file://`）、`File.from_url(url)`、`File.from_base64(data)`（自动加 `base64://`）；`File.detect_type(file_str)` 按前缀返回 `local` / `http` / `https` / `base64` / `unknown`

### SendMessage（多模态消息构建）
> **注意**：此处的 `SendMessage` 是多模态消息构建器类（位于 `atribot/core/type/chat_message_types.py`），不再是发送服务。实际发送通过 `atriMessageEvent.send_client`（`SendClientBase`）或 `PlatformManager.send()` 完成

```python
from atribot.core.type.chat_message_types import SendMessage

msg = (SendMessage()
    .add_text("说明文字")
    .add_image("https://...")
    .add_at(123456789)
    .add_reply(987654321)
    .add_markdown("**粗体**"))   # 链式调用，.data 属性 → List[Dict[str, Any]]（OneBot 标准格式）
```

**完整方法列表**（均返回 `self` 支持链式调用）：
| 方法 | 说明 |
|---|---|
| `add_text(text: str)` | 添加纯文本 |
| `add_markdown(text: str)` | 添加 Markdown 文本 |
| `add_xml(text: str)` | 添加 XML 消息 |
| `add_image(file, file_name=None, summary=None)` | 添加图片（file 可为 `str` 或 `File`） |
| `add_at(user_id: int)` | @用户 |
| `add_reply(message_id)` | 回复消息 |
| `add_face(face_id)` | QQ 表情 |
| `add_record(file, file_name=None)` | 添加语音 |
| `add_video(file, file_name=None, thumb=None)` | 添加视频 |
| `add_file(file, file_name=None)` | 添加文件 |
| `add_json(json_data: str)` | 添加 JSON 卡片 |
| `add_forward(id, content=None)` | 合并转发 |
| `add_node(content, nickname="ATRI-亚托莉", ...)` | 转发节点 |
| `add_segment(segment: MessageSegment)` | 添加自定义消息段 |
| `clear()` | 清空消息 |
| `is_empty()` / `__len__` / `__bool__` / `__str__` | 判空 / 段数 / 真值判断 / CQ 码字符串 |
| `data` (属性) | 返回 `List[Dict[str, Any]]` |
| `to_json()` | 返回 JSON 字符串 |

> `add_node()` 支持 `id` / `uin` / `name` / `source` / `news` / `prompt` / `time` 等转发节点元信息参数

> **类型化消息**：`GroupMessage` 与 `PrivateMessage`（`chat_message_types.py`）继承自 `SendMessage`，构造时预填目标 ID，可直接 `await event.send(msg)` 或 `await send_client.send(msg)` 发送：
> ```python
> from atribot.core.type.chat_message_types import GroupMessage, PrivateMessage
> msg = GroupMessage(group_id=123456789).add_text("群聊消息")   # 或 PrivateMessage(user_id=...)
> await event.send(msg)
> ```

## 权限体系
`PermissionsManagement`（`atribot/core/command/async_permissions_management.py`；文件名为 async_ 前缀，类名即 `PermissionsManagement`）四级权限：
- `0`：黑名单（被封禁）
- `1`：普通用户（默认）
- `2`：管理员
- `3`：Root 用户

`authority_level` 字段含义：`0`=无限制，`1`=普通用户可用，`2`=管理员，`3`=Root

## Key Extension Patterns

### 1. 添加新命令
- 在 `atribot/commands/<category>/` 下创建目录，`command_loader`（`CommandLoader`）自动扫描并加载各子目录的 `__init__.py`
- **重要**：`CommandLoader` 动态注入父模块时必须设置 `__path__`（否则子模块绝对导入会报"不是包"）；加载命令包时应先执行 `__init__.py`，再加载同级其他 `.py` 文件，避免同包绝对导入失败
- 热重载：`/reload`（别名 `重载` / `reload_commands`，authority_level=3）调用 `CommandLoader.reload_commands()`：清 `sys.modules` 中已加载模块 + 清空命令/别名注册表后重新扫描
- 处理函数**第一个参数固定为** `message_data: MessageEventEnvelope`，通过 `message_data.group_id`、`message_data.user_id` 等属性访问
- **三种参数装饰器**（顺序：register_command → option/argument/flag → 处理函数）：

```python
from atribot.core.service_container import container
from atribot.core.type.bot_types import MessageEventEnvelope

cmd_system = container.get_by_type(CommandSystem)

@cmd_system.register_command(
    name="cmd",
    description="命令描述",
    authority_level=1,
    aliases=["别名"],
    usage="自定义用法说明",
    examples=["/cmd arg --opt value"]
)
# 位置参数（/cmd value）
@cmd_system.argument(name="param", description="...", required=True, type=str, multiple=False, choices=["a","b"], metavar="PARAM")
# 选项参数（--opt value 或 -o value）
@cmd_system.option(name="opt", short="o", long="--opt", description="...", required=False, default=None, type=str, choices=["x","y"], metavar="VAL")
# 布尔标志（--flag 或 -f，无值）
@cmd_system.flag(name="verbose", short="v", long="--verbose", description="详细输出")
async def handler(message_data: MessageEventEnvelope, param: str, opt: str | None, verbose: bool) -> None:
    # 方式一：事件信封自带发送客户端
    await message_data.send_client.send_group_msg(message_data.group_id, f"Response: {param}")
    # 方式二：快捷回复（自动带 reply 段）
    # await message_data.send(message_data.reply_text(f"Response: {param}"))
```

### 2. LLM Function Calling 工具
- 权威编写说明见 `atribot/LLMchat/tools/README.md`；三种注册方式：
  1. **目录式**：在 `atribot/LLMchat/tools/<tool_name>/` 创建目录 + `__init__.py`，必须导出 `tool_json`（OpenAI function calling 格式）和 `async def main(**kwargs)`；目录名不要以 `_` 开头（扫描器会跳过）
  2. **装饰器式**：`@ToolCalls.register_tool(name=..., concurrent=..., background=...)`（如 `sub_agent`）或 `@ToolCalls.register_dynamic_tool(provider)`（`provider` 运行时返回完整 `tool_json`，用于随环境变化的工具，如沙盒 4 工具）
  3. **沙盒工具**：`sandbox_tools/` 统一实现 `run_python_code` / `run_command` / `send_file` / `add_file`，由 `ToolCalls._load_sandbox_tools()` 按后端动态生成描述与 `active`
- `tool_json` 常用可选字段：`active`（是否启用）、`chat_scope`（`"group"` / `"private"`）、`concurrent`（允许并发）、`background`（后台执行）

```python
tool_json = {
    "name": "unique_tool_name",
    "description": "工具说明",
    "properties": {
        "param": {"type": "string", "description": "参数说明", "enum": ["a", "b"]},
        "count": {"type": "number", "description": "数量", "minimum": 1, "maximum": 100}
    }
}

async def main(**kwargs) -> Any:
    param = kwargs.get("param")
    # kwargs key 与 tool_json.properties 一致
```

- **沙盒工具硬约束**：工具模块顶层**禁止** `container.get("SandBox")` —— 工具模块经 `exec_module` 执行且异常会被静默吞掉，会导致工具整体消失；统一在 `sandbox_tools/runtime.py` 内惰性获取（`get_sandbox()` / `require_sandbox()`）
- 刷新入口：`/tools reload`、Web 面板 `POST /api/tools/refresh` 与 `POST /api/sandbox/refresh-tools`；沙盒 start/stop/restart 后自动刷新

**已内置工具（19 个）**：
- 检索 / 记忆：`web_search`、`web_extract`、`memory_search`、`memory_storage`、`memory_update`、`get_user_info`、`get_stranger_info`
- 代码 / 沙盒：`run_python_code`（沙盒 Python）、`run_command`（沙盒 Shell）、`send_file`（沙盒内文件送出）、`add_file`（文件上传沙盒）
- 消息 / 互动：`send_image_message`、`send_speech_message`（TTS）、`set_group_ban`、`send_cloud_music`
- 调度 / 协作：`schedule_self_trigger`（定时自触发新群聊思考）、`sub_agent`（子代理）、`load_skill_prompt`、`tool_search`（deferred 工具动态发现，见下一节）
> 注：`send_create_image` 已废弃，源码已删除（`atribot/LLMchat/discard_tools/` 仅剩空目录）

### 3. 工具预设与 deferred 工具发现
- 预设配置位于 `config.tool_presets`，支持两种形态：list（全部默认启用）或 dict `{"default": [...], "deferred": [...]}`；`deferred` 名单中的工具不直接提供给 LLM，而是通过 `tool_search` 动态发现（`tool_search` 自身必须放在 `default`）
- 每轮对话由 `ChatBasics._prepare_round_toolset()` 复制模板 `ToolSet`（`replace()` 为浅拷贝，必须每轮 `copy()`，否则会污染长生命周期模板预设）；`LLMCoordinator._build_payload()` 每次 API 请求重读 `request.tool_json`，本轮内动态追加的工具即时生效
- `tool_search` 触发流程：抛 `ToolSearchRequested`（`atribot/core/type/context_types.py`）→ `LLMCoordinator._handle_tool_search_request` → `ToolCalls.enable_deferred_tools(query, limit, target_toolset, preset_name)` 评分并临时加入本轮可用工具，下一轮自动还原
- 相关 API：`ToolCalls.resolve_toolset(preset=...)` / `get_openai(toolset=...)` / `enable_deferred_tools()` / `get_deferred_tools_prompt(preset)`；`ToolSet` 定义于 `atribot/LLMchat/MCP/tool_model.py`；评分函数 `score_tool` 位于 `tool_calls.py` 模块级

### 4. 定时任务
- 通过 `container.get_by_type(TimeTriggerSupervisor)` 获取调度器，支持一次性延迟、固定间隔、Cron 三种模式：
  ```python
  trigger = container.get_by_type(TimeTriggerSupervisor)
  # 一次性延迟任务（5 秒后执行）
  await trigger.add_task(func=my_async_func, trigger_delta=5.0, remarks="一次性任务")
  # 固定间隔循环任务（每 60 秒执行）
  await trigger.add_task(func=my_func, trigger_delta=0.0, interval=60.0, remarks="每分钟")
  # Cron 表达式任务（每天 9:00）
  await trigger.add_cron_task(func=my_func, cron_expression="0 9 * * *", remarks="每天9点")
  # 取消任务
  trigger.remove_task(task_id)
  ```
- `add_task()` 完整签名：`add_task(func, trigger_delta, task_id=None, priority=10, interval=0.0, timeout=5.0, kwargs=None, remarks="")`
- `add_cron_task()` 完整签名：`add_cron_task(func, cron_expression, task_id=None, priority=10, timeout=5.0, kwargs=None, remarks="")`
- 说明：`TimeTriggerSupervisor` 无持久化能力（未完成任务不跨进程恢复），且未注册容器 cleanup —— 由 `BotFramework.shutdown()` 显式 `stop()`

### 5. Agent Skills
- 在 `atribot/LLMchat/skills/agent_skills/<skill-name>/` 下创建含 YAML frontmatter 的 `SKILL.md`
- 必填字段：`name`（小写字母+数字+`-`）和 `description`；可选：`version`、`author`、`tags`
- 参考说明文档：`atribot/LLMchat/skills/agent_skills/如何创建一个skills.md`
- 技能在运行时通过 `load_skill_prompt` 工具加载给 LLM 使用，也可通过 `container.get_by_type(SkillsManager).get_skill_md_prompt(skill_name)` 直接获取
- **性能说明**：`SkillsManager` 启动时使用 `validator.load_validated_properties()` 一次性完成读取、解析、验证和 `SkillProperties` 构建，避免重复 I/O

### 6. EventBus 事件扩展
- 消息路由由 `EventBus`（`atribot/core/event_bus/bus.py`）负责，通过 `container.get_by_type(PlatformManager).event_bus` 获取
- 监听器按 `(rule.order, -priority)` 排序执行（`priority` 越大越先执行）；规则类见 `atribot/core/event_bus/rule.py`（括号内为 `order`）：`AtCommandRule`(10) / `CommandRule`(20) / `RegexRule`(30) / `GroupRule`(40) / `AlwaysRule`(50) / `UserRule`(50) / `AtRule`(70) / `AndRule` / `OrRule` / `NotRule`(90)
  ```python
  from atribot.core.event_bus.rule import RegexRule
  from atribot.core.platform.manager import PlatformManager
  from atribot.core.service_container import container
  from atribot.core.type.bot_types import MessageEventEnvelope, NoticeEnvelope

  bus = container.get_by_type(PlatformManager).event_bus

  @bus.on_message(rule=RegexRule(r"关键词"), priority=0)
  async def on_keyword(event: MessageEventEnvelope) -> None:
      await event.send(event.reply_text("收到关键词！"))
      # event.stop_propagation = True  # 拦截后续监听器

  @bus.on_notice(priority=0)      # 通知事件（如戳一戳）
  async def on_poke(event: NoticeEnvelope) -> None:
      pass

  @bus.on_request(priority=0)     # 请求事件（如加群申请）
  @bus.on_meta(priority=0)        # 元事件（如心跳）
  @bus.on_message_sent(priority=0)  # 自身发送的消息
  ```
- 也可用通用 `bus.on(PostType, rule=..., priority=..., once=...)`，`PostType` 取自 `atribot/core/type/onebot_event_types.py`；`once=True` 触发后自动移除监听器
- 处理函数签名 `async def handler(event: atriMessageEvent) -> None`；单个监听器异常会被捕获记日志，不影响后续监听器；`stop_propagation` 在分发入口与每个监听器前都会被检查；管线/分发并发上限各 50
- 总线其他 API：`bus.remove_listener(...)` / `bus.clear()` / `bus.listener_count` / `await bus.wait_pending()`
- 自定义规则：继承 `Rule`（`atribot/core/event_bus/rule.py`），实现 `async def match(msg) -> bool` 并声明 `rule_type`/`order` 类属性

### 7. 插件系统（推荐的事件扩展方式）
- 插件目录：`atribot/plugins/<name>/`，`PluginManager` 启动时自动扫描加载；**无需手动注册**，`Plugin.__init_subclass__` 会自动收集事件处理器/中间件并写入注册表
- 在插件包内定义 `Plugin` 子类（`atribot/plugins/plugin.py`）：
  ```python
  from atribot.core.event_bus.rule import RegexRule
  from atribot.core.type.bot_types import MessageEventEnvelope
  from atribot.plugins.plugin import Plugin

  class MyPlugin(Plugin):
      plugin_name = "my_plugin"
      plugin_version = "1.0.0"
      plugin_description = "示例插件"
      plugin_author = "ATRI"

      @Plugin.on_message(rule=RegexRule(r"^你好"), priority=0)
      async def on_hello(self, event: MessageEventEnvelope) -> None:
          await event.send(event.reply_text("你好呀！"))

      @Plugin.middleware(stage="message", name="filter")
      async def my_middleware(self, event: MessageEventEnvelope) -> MessageEventEnvelope | None:
          if ...: return None   # 丢弃消息
          return event
  ```
- **事件装饰器**：`@Plugin.on_message / on_message_sent / on_notice / on_request / on_meta`，签名 `(rule=None, priority=0, once=False)`
- **中间件**：`@Plugin.middleware(stage="message", name="")`，`stage` 声明值 `"message"/"command"/"ai"/"tool"/"http"` —— 目前仅作声明约定，所有中间件**统一挂载到主 Pipeline**（无按 stage 拆分，装饰器也不支持 `priority`）；方法返回 `atriMessageEvent | None`，返回 `None` 则丢弃消息
- **生命周期**：`async def initialize(self)`（加载后调用）、`async def cleanup(self)`（卸载前调用）；实例属性 `self.log`、`self.event_bus`；插件类经 `Plugin.__init_subclass__` 自动收集注册（注册表 key 为 `cls.__module__`），框架文件为 `plugin.py`/`manager.py`/`loader.py`/`registry.py`/`runtime.py`
- **PluginManager API**（`container.get_by_type(PluginManager)`）：`load_plugin(module_path)` / `unload_plugin(module_path)` / `reload_plugin(module_path)`（热重载：清 `sys.modules` 后重新导入，无文件监听）/ `get_plugin(module_path)` / `list_plugins()` / `loaded_plugins`；未初始化时调用抛 `RuntimeError`
- **内置插件**：`emoji_like`（消息贴表情镜像）、`group_manager`（关键词回复 + 群成员变动通知 + 加群审批）、`poke_reaction`（戳一戳反馈）
- 插件可通过 `container.get_by_type(...)` 访问全部核心服务

### 8. LLM 流式生成事件与钩子
- `LLMCoordinator.run(request: GenerationRequestSimplify)` 是**异步生成器**（与 `agent/runners/base_runner.py` 同构），状态全部放在每次调用新建的局部 `_RunState`（服务是容器单例、会被多会话并发调用，**禁止挂实例状态**）
  - `request.parameter["stream"] = True`：逐 chunk 产出 `ReasoningDeltaChunk` / `TextDeltaChunk` / `ToolCallStartChunk` / `ToolCallResultChunk`
  - `stream` 为假：不产出增量事件
  - **两种模式都会在每一轮结束后产出一条 `StepSummary`**（`content` 为该轮完整正文，`step_index` 为轮次，`is_final` 表示不再调用工具），并且都在该轮工具执行之前产出
  - 最终都以 `GenerationCompleted`（携带完整 `GenerationResponse`）结束；`collect(request)` 直接取最终响应，`step()` 保留兼容签名
- **逐步解析分发**：`chat.py` 的 `_consume_generation()` 收到 `StepSummary` 就立即用该步 `content` 解析 actions JSON 并分发（`_on_step_summary`），不再等整次 `run()` 结束；`_ActionDispatchState` 只记录是否执行过有效 action（`executed`）与本轮句柄（`turn`，用于发送门），收尾 `_finalize_response_actions()` **不再补发 `reply_text`**，仅在整轮没有任何有效 action 时用合并转发兜底一次；跨备用模型尝试共享该状态
- **中断重试（丢弃半截输出，不污染临时上下文）**：流式中断时丢弃半截 `tool_calls`（不执行、不重试），**也丢弃已流出的半截正文**（记 warning），重建 accumulator 整轮重试（上限 `_MAX_STREAM_RESUMES=3`）。之所以不保留前缀续写：半截文本会留在本轮临时上下文里，下一条新消息复用该上下文时会被贴在新 user 消息后面，形成脏数据与重复内容
- **续写恢复（整段复用上一轮消息）**：`_restore_resume()` 直接复用 `generation_response.messages`（上一轮实际请求的 **user turn + 已完成 assistant/tool 步骤**），不再筛选步骤、也不再另外拼一条 user 消息（因此不可能出现连续两个 user，或「回答所针对的提问」与「本轮提问」对不上）；只做一次 `sanitize_tool_messages(..., drop_partial_tail=True)`：残缺工具 step 与末尾半截正文丢弃。旧的 `GenerationRequestSimplify.resume_user_message`（精简 user 消息替换）**已移除**。清洗后若一条 `assistant` 都不剩（没有可继承步骤）则按全新请求走完整提示；`user` turn 缺失时才用 `increment_messages` 兜底，保证消息列表不以 assistant 开头
- **步级重试**：流式无输出时重置 accumulator 并重建 payload 整步重试；非流式请求异常同样在 `_MAX_EMPTY_RETRIES` 内重建请求重试该步，超限才抛 `LLMSRequestFailed` 交给备用模型
- **失败传递**：重试耗尽抛 `LLMSRequestFailed(error, partial)`（partial 由 `_RunState.snapshot()` 产出，**不改动自身状态**）；`chat.py` 以 `e.get_response()` 中的已完成步骤作为继承起点，备用模型**接着已完成步骤继续**（半截正文已丢弃、不延续），且某个候选再次失败时会把最新部分结果回写 `request.generation_response`
- **轮次抢占（turn preemption）**：`ChatTurnManager`（`atribot/LLMchat/turn_manager.py`，由 `ChatManager.turns` 持有）按**上下文 key**（`ChatManager.context_key()`：`user:<uid>`，或群聊独占时的 `group:<gid>`）串行化轮次。同一 key 有新消息时 `submit()` 只给旧轮次置 `preempt` 事件，**在轮次边界退出**——`LLMCoordinator._run_rounds` 里两个检查点：①进入新一轮请求前（`_check_preempt`，被抢占就不再发请求，省 token）；②该轮工具**整批执行完并写入 history 后**（用户因此能拿到"工具完成"的结果，且不会留下 `assistant(tool_calls)` 缺 `tool` 结果的半截 step）。超过模块常量 `PREEMPT_GRACE_SECONDS`（写死 8s，不进配置文件）仍未退出才 `task.cancel()` 兜底。被抢占轮次抛 `TurnPreempted`（**不是** `LLMSRequestFailed`，`chat.py` 直接向上抛、不切备用模型）
- **跨轮继承（增量上下文原样传递，多模态不改写）**：`TurnHandle` 只维护**两个**状态——`incremental_messages`（增量上下文，原始消息原样保留，含多模态）与 `user_message`（写回用的纯文本，跨轮累积）。被抢占时 `extract_inherited_messages(response.messages)` 只做一次 `sanitize_tool_messages(drop_partial_tail=True)` 就整段交给下一轮（不二次裁剪、不改写多模态）。**`increment_messages` 就是累积的增量上下文**：`ChatBasics._build_increment_messages(handle.incremental_messages, [本轮提示], uid)` 用 `merge_boundary_user_turns()` 把继承段与本轮提示拼起来（接缝处两条 user 合并成一条，新多模态内容接在原有 user 内容后面），因此 `GenerationResponse.messages` 天然等于「整段增量 + 本轮步骤」，多轮抢占靠它累积、不会丢更早轮次。共享历史通过 `shared.get_messages(inject_text=本轮静态提示)` 只读取得（system + 历史）。`user_message` 由 `TurnHandle.add_user_message()` 逐轮拼接（`\n\n` 连接），**只在最终正常写回时使用**（接管时不参与请求）。发送门：`ChatTurnManager.is_current(handle)` 校验 epoch，旧轮次即使还在跑也不会发出内容（`_on_step_summary` / `reply_conduct` 两处检查，句柄经 `event.set_extra("chat_turn", ...)` 传给分发目标）
- **上下文不复制，只拼接**：`Context` 只负责拼装消息，`shared.get_messages(inject_text=本轮静态提示)` 直接得到带 system 头的列表，共享历史全程只读，本轮增量全部走 `request.increment_messages`；正常结束由 `_commit_turn(shared, user_message=handle.user_message, response=response, turn=handle)` 在 `Context.async_lock` 内追加：一条 `add_user_message`（累积的纯文本）→ `_store_response_messages(shared, response.messages)`（按原顺序只取 `assistant`/`tool`，存入时 `collapse_tool_media`）。因为 `response.messages` 已含继承段，**不需要再单独写继承步骤**（`_commit_turn` 内直接取 `assistant`/`tool` 并 `collapse_tool_media`）。被抢占则什么都不写；四个轮次执行体（群聊 / 群通知 / 私聊 / 私聊通知）共用 `_finish_turn()` 完成「发送门校验 → 兜底分发 → 写回 → 记账与总结」并只传 `done_label` 区分结束文案
- **媒体折叠在存入时做**：`_commit_turn()` 在把 `response.messages` 转录进共享上下文时就 `collapse_tool_media()`，所以读取上下文时不需要再折叠（各处 `messages=` 不再包 `collapse_tool_media`）
- **工具消息清洗**：`atribot/LLMchat/context_hygiene.py::sanitize_tool_messages()` 以"完整 step"为单位裁剪——`assistant(tool_calls)` 缺任一配对 `tool` 结果则整步丢弃，孤儿 `tool` 也丢弃；`drop_partial_tail=True` 时额外丢弃末尾半截正文（`user` turn 一律原样保留）；配套 `has_completed_steps()` 判断清洗后是否还剩可继承的 `assistant` 步骤。同模块另有 `merge_boundary_user_turns()`（只合并拼接接缝处的两条 user，多模态内容原样追加，供 `_build_increment_messages` 使用）。在 `_restore_resume()` / `extract_inherited_messages()` 入口调用清洗，避免把中断留下的非法 payload 回灌给模型。`_execute_tools` 也已改为**先整批写 history、再逐条 yield 事件**，中途异常不会留下半个 step
- **工具调用统一**：`LLMCoordinator` 与 `SubAgentRunner` 共用 `ToolCalls.executor.execute_batch()`（并发/background、per-tool 信号量、统一错误文本、`ToolSearchRequested`）；`ToolCalls.get_func(name)` 为公共访问入口
- **钩子**：
  - LLM 层：`atribot/LLMchat/hooks.py::BaseLLMHooks`（`before_run` / `after_run` / `on_round_start` / `on_retry` / `on_stream_interrupt` / `on_tool_call` / `on_tool_return` / `on_error`），挂到 `GenerationRequest(Simplify).hooks`，异常只记日志
  - chat 层：`ChatBasics._consume_generation()` 统一消费事件，可覆写 `_on_generation_event` / `_on_step_summary` / `_on_text_delta` / `_on_tool_call_start` / `_on_tool_call_result` / `_should_stream_response` / `_supports_incremental_send` / `_send_incremental_delta` / `_on_fallback_model`
  - 平台层：`SendClientBase.supports_streaming`（默认 `False`）+ `send_stream_delta()`（默认 `NotImplementedError`）——**增量发送目前无平台声明，留作计划**

## SendMessage API（SendClientBase / event.send_client）
> ~~`SendMessage` 服务~~（旧 `QQAPIClient` / `container.get("SendMessage")` 已废弃删除）。发送能力统一走 `atriMessageEvent` 信封体系：事件处理函数中用 `event.send_client`（`SendClientBase`）；广播发送用 `container.get_by_type(PlatformManager).send(GroupMessage(...))`（遍历全部适配器逐个发送）

```python
send_message = message_data.send_client                  # 事件处理函数内
send_message = container.get_by_type(PlatformManager)    # 或用于广播发送

# 基础发送（message 可为 str 或 list[dict]）
await send_message.send_group_msg(group_id, message)
await send_message.send_group_reply_msg(group_id, message, reply_message_id)  # 自动拼接 reply 段
await send_message.send_group_pictures(group_id, url_img, default=False, local_Path_type=True)  # 图片
await send_message.send_group_image(group_id, url_img)      # 图片（简易版）
await send_message.send_group_audio(group_id, url_audio)    # 语音
await send_message.send_group_video(group_id, url_video)    # 视频
await send_message.send_group_file(group_id, url_file, name=None, ...)  # 文件

# 类型化消息发送（自动路由）
await send_message.send(GroupMessage(group_id=...).add_text("..."))
await send_message.send_group(message, echo=False)          # 发送 GroupMessage 对象
await send_message.send_private(message, echo=False)        # 发送 PrivateMessage 对象

# 私聊对应方法（首参为 qq_id，与群聊成对）
await send_message.send_personal_pictures / send_personal_audio / send_personal_file / send_personal_music(...)

# 合并转发
await send_message.send_group_merge_text(group_id, message, source="来源")      # 单文本合并转发
await send_message.send_group_merge_forward(group_id, input_messages, ...)      # 多节点合并转发
await send_message.send_private_merge_text(...) / send_private_merge_forward(...)  # 私聊版本

# 群管理 / 互动
await send_message.set_group_ban(group_id, user_id, duration=1800)  # 禁言（秒）
await send_message.set_group_add_request(flag, approve=True, reason="不行哦!")  # 处理加群申请
await send_message.send_poke(user_id, group_id=group_id)            # 戳一戳（群聊传 group_id，私聊省略）
await send_message.delete_msg(message_id)                           # 撤回消息
await send_message.set_msg_emoji_like(message_id, emoji_id, set)    # 消息贴表情

# 查询（get_msg_details 返回 MessageEventEnvelope）
await send_message.get_group_info(group_id) / get_stranger_info(qq_id)
await send_message.get_msg_details(message_id)
await send_message.get_img_details(file_id) / get_recordg_details(file, file_id)
await send_message.get_login_info()                          # 当前登录账号（user_id / nickname）

# 其它
await send_message.send_group_json(group_id, json_dict)
await send_message.send_group_music(group_id, type, id, ...)
await send_message.async_send(action, params)               # 底层 OneBot action 直发
```

URL 格式：`http(s)://...`、`file://绝对路径`（需 `local_Path_type=True`）、`base64://编码字符串`

> **MessageSender（AI 输出专用格式化发送）**：`container.get_by_type(MessageSender)`（`atribot/LLMchat/message_sender.py`）。`format_text()` 把 LLM 输出转为 CQ 消息：LaTeX 公式（`$...$` / `$$...$$` / `\(...\)` / `\[...\]`）→ codecogs 图片、表情标签 → 图片 CQ、回复引用前缀（`max_emoji=3`）；发送失败时用 `fallback_text()` 剥标签降级重发。主要方法：`send_group_text` / `send_group_text_list` / `send_private_text` / `send_private_text_list`（均需传 `send_client`，列表版支持 `delay` 控制分条间隔，`chat.py` 使用 `MESSAGE_DELAY=1.5`）

## Web 管理面板（web_panel）
- 与 Bot **同进程**运行：`BotFramework._start_runtime_services()` 以受控后台任务（名称 `BotFramework.admin_panel`）启动 FastAPI + uvicorn（`atribot/web_panel/`），根路径 `/`（兼容 `/admin/` 302 跳转至 `/`）；端口被占用或启动失败不影响主服务。旧版面板归档保留在 `atribot/web_panel_legacy/`（不参与启动）
- 监听地址/端口取值顺序：环境变量 `ATRI_WEB_PANEL_HOST` / `ATRI_WEB_PANEL_PORT` > `config.web_panel.host` / `port` > 默认 `127.0.0.1:5125`（Docker 部署用 env 绑 `0.0.0.0` 才能从宿主机访问；本仓库 `assets/config.json` 使用 5308，compose 宿主映射默认仅绑 `127.0.0.1`）
- 配置 `config.web_panel`：`enable`（默认启用）、`host`、`port`、`access_token`、`session_ttl_hours`、`mask_secrets`、`block_weak_token`、`db_console_readonly`、`extensions`（扩展启用状态与设置）；关闭时 `_stop_admin_panel()` 等待后台任务退出（≤8s）
- 鉴权（`core/deps.py` + `core/auth_routes.py` + `core/security/sessions.py`）：主口令（`web_panel.access_token` > 环境变量 `ATRI_PANEL_TOKEN`，**无平台令牌兜底**，未配置时接口 503）仅用于 `POST /api/v1/auth/login` 换取**短期会话密钥**（仅内存态存摘要、固定有效期默认 4 小时可由 `web_panel.session_ttl_hours` 调 1–24、容量 100、`POST /api/v1/auth/logout` 可吊销、主口令轮换清空全部会话、前端到点自动退出）；其余 HTTP/WS/静态/query 端点一律只认会话密钥（HTTP 走 `Authorization: Bearer`，WebSocket 走 `Sec-WebSocket-Protocol: ["atri.v1", "bearer.<token>"]`）；登录失败**全局计数**（不区分 IP）：连续 3 次触发锁定（10min×2^(n-3) 封顶 24h），锁定期内一律 429（正确口令也拒绝），成功登录清零；已建立 WS 每 30s 复验会话并以 4401 断开；默认全局依赖 `require_session`，仅 `@public` 标记端点放行（登录、`/ping`、首页、`/static/shell|sdk`、扩展入口 JS/CSS 与 `public_dirs`）；terminal WS 命令写入 `atri-bot.Terminal` 审计日志；`core/security/redact.py` 中 `RedactFilter` 屏蔽日志里的 Bearer/token/password
- 扩展架构（`app.py` 工厂 + `extensions/` + `core/` + `builtin/` + `services/` + `static/{shell,sdk}`）：
  - 统一协议：成功 `{"data": ..., "meta": {"request_id", "page"}}`，失败 `{"error": {"code", "message", "details"}, "meta": {"request_id"}}`；`X-Request-ID` 透传/生成；游标分页 `?cursor=&limit=`（上限 200）；`/api/:path` 加 `Cache-Control: no-store` 与安全头（CSP 等）
  - **单一 WebSocket 通道** `/api/v1/stream`（`core/ws.py` + `core/stream.py`）：子协议鉴权，按主题 `subscribe`/`unsubscribe`；`logs`（`core/logs.py`）、`jobs`（`core/jobs.py`，202 + job_id）、`chat.<session_id>`、`ext.<ext_id>.<topic>`（`ctx.publish()`）
  - **扩展热插拔**（`extensions/spec.py`、`registry.py`、`loader.py`、`dispatcher.py`、`assets.py`、`context.py`、`plugin_bridge.py`）：`PanelExtension` manifest（`id`/`version`/`api_version`/`nav`/`router`/`static_dir`/`entry`/`settings_schema`/`requires_services`/`on_load`/`on_unload`）；ASGI 级分发 `/api/v1/ext/{id}/{path}`（未加载 404、排空 503）；静态资源 `/static/ext/{id}/{version}/{path}` 路径穿越双校验；`ExtensionLoader` 扫描 builtin 与插件目录、开启状态落盘 `config.web_panel.extensions.<id>.enabled`（第三方默认禁用）、卸载排空 + 取消 `ctx.create_task()` 任务 + 清 `sys.modules`、热重载指纹 `asset_version`；`Plugin.panel` 与 `PluginLoader` 通过 `plugin_bridge` 联动
  - **内置扩展**（`builtin/`，每个含 `extension.py` + `routes.py` + `service.py` + `static/`）：`dashboard`（`#/` 概览）、`personas`、`memory`、`data`、`logs`、`extensions`（扩展管理页）、`config`、`supplier`、`mcp`、`tools`、`sandbox`、`terminal`、`database`、`chat`（多会话/流式/附件，共享业务层在 `services/chat_service.py`，与 `BackgroundTaskCoordinator` 联动）、`system`（优雅关闭）、`_template`（扩展模板，`_` 前缀不加载）
  - **前端 SDK 与组件库**（`static/sdk/`）：原生 ES module 无构建；`api`/`auth`/`events`/`router`/`stream`/`createExtApi`/`createExtStream`；`ui/` 原生 `<atri-*>` 组件（inputs/choices/pickers/collections/feedback/layout/table/editors/log-view/form/safe-html）、设计令牌 `styles/tokens.css`（亮/暗主题）、`#/ui-gallery` 组件展示页；富文本必须走 `safe-html.js` 白名单净化
  - **OpenAPI 文档**：`core/openapi_routes.py` 动态合并主应用 + 已加载扩展子应用 → `GET /api/v1/openapi.json`（需鉴权）与同源查看调试页 `GET /api/v1/docs`
  - 扩展开发指南见 `atribot/web_panel/docs/extension_guide.md`，调用说明见 `atribot/web_panel/docs/api.md`，安全说明见 `atribot/web_panel/SECURITY.md`
- 开发模式：`uv run python -m atribot.web_panel.dev`（mock 环境 + `dev-token`，端口默认 5125）

## 记忆系统
- `MemorySystem` 是门面类（`atribot/LLMchat/memory/memory_system.py`），内部聚合 `MemoryRetriever`（向量+全文检索）、`MemoryExtractor`（LLM 提取记忆）和 `MemoryConsolidator`（记忆合并去重）；`UserSystem`（用户画像）位于 `memory/user_info_system.py`
- **关键实践**：构建时共享 `MemoryRetriever`/`MemoryExtractor` 实例注入 `MemoryConsolidator`，避免重复初始化 LLM 供应商；相似度边 SQL 聚集逻辑归属 `MemoryRetriever`，`MemoryConsolidator` 仅负责编排聚集/合并流程

**MemoryCategory** 8 种分类（`atribot/LLMchat/RAG/vector_store.py`）：
```
"preference"  # 用户偏好
"fact"        # 事实性记忆（默认）
"experience"  # 经历记忆
"emotion"     # 情感记忆
"group_topic" # 群聊话题/群体共识
"knowledge"   # 通用知识条目
"domain"      # 领域专业知识
"guideline"   # 行为准则知识
```

`group_id` 语义：`None` = 知识库，`0` = 私聊，`>0` = 群聊记忆条目含 `importance`（1-10）和 `credibility`（1-10）质量指标，另有 `access_count`/`last_accessed` 检索统计，HNSW 向量索引 + pgroonga 全文索引双重检索

- **高级群聊提取**：`extract_stored_group_message_advanced()` 通过 LLM 做 `add/update/overwrite/skip` 决策，支持批量插入 + 批量更新
- **混合召回**：`hybrid_recall()` —— 向量 + pgroonga 全文各取 top40，RRF 融合后再叠加 importance / access_count / 时间衰减附加分（权重在 `memory_retriever.py`）；`query_memories(category=..., min_importance=..., min_credibility=..., update_stats=...)` 支持质量过滤
- **自动整理**：`MemoryConsolidator` 构建时自动注册 24 小时定时维护任务（`scheduled_memory_maintenance`，task_id=1101），先清理过期记忆再聚类合并；门面暴露 `cleanup_expired_memories()` / `consolidate_memories()`
- **半衰期（时间衰减 λ）**：`group_topic`≈7 天、`emotion`≈30 天、`experience`≈60 天、`fact`/`preference`≈90 天、`knowledge`/`domain`/`guideline`≈10 年

## 数据库 API（AsyncPostgreSQL）
```python
db = container.get_by_type(AsyncPostgreSQL)
async with db as db:
    rows = await db.fetch(sql, params)
    row  = await db.fetchrow(sql, params)
    await db.execute(sql, params)
    # 内置便捷方法
    await db.add_user(user_id, nickname)
    await db.add_message(message_id, content, ...)
    await db.add_group(group_id, group_name)
```
连接参数取自 `config.database`（`host`/`port`/`user`/`password`/`database`，库名默认 `atri`，Docker 部署可用 `ATRI_DB_NAME` 覆盖）
核心表：`users`、`user_group`、`user_info`（JSONB 用户画像）、`permissions`、`message`、`atri_memory`（pgvector 1024维 + importance/credibility + access_count/last_accessed）、`chat_context`（JSONB 上下文）、`token_statistics`（Token 用量统计，配合 `TokenManager`）

## Coding Standards
- **异步优先**: 所有 IO（DB、网络、LLM API）必须使用 `async/await`
- **绝对路径**: 使用 `container.get_by_type(atriConfig).file_path.*` 获取路径，**禁止使用相对路径**
  - 项目路径：`project_root`、`document_root`
  - 核心目录：`commands`、`chat_manager`、`supplier_config_path`、`agent_skills`、`tool_calls`、`mcp_config`、`plugins`
  - 文档目录：`emoji`、`audio`、`img`、`video`、`temp`、`file`
- **日志**: 使用命名子日志器标识模块来源获取方式：`log = container.get_by_type(Logger).getChild("ModuleName")`日志输出格式为 `%(asctime)s [%(levelname)s] atri-bot.ModuleName | %(message)s`统一使用 `self.log`（实例变量）或 `log`（局部/模块级变量），类型注解为 `Logger`
- **类型注解**: 所有函数参数和返回值都需添加类型注解
- **网络出口 / DNS**: 所有 aiohttp 会话统一经 `atribot/common_utils/net_utils.py` 的 `create_session` / `create_tcp_connector` 创建（默认 `dns_mode=system` 走系统 `getaddrinfo`，避免 aiodns/c-ares 报 `Could not contact DNS servers`）；DNS / 代理由顶层 `config.network` 控制（`dns_mode`/`dns_nameservers`/`proxy`/`proxy_bypass`/`trust_env`/超时/`probe_hosts`）。`HTTPClient` 订阅 `network` 热重建连接池，其他长连接需重启生效；`BotFramework._diagnose_network()` 在创建任何会话前做启动自检并自动降级
- **优雅关闭**: 新服务注册后，调用 `container.register_cleanup(name, cleanup_coro)` 注册清理回调（shutdown 按逆序执行）

## Critical Developer Workflows
- **运行 Bot**: 从**项目根目录**执行 `uv run main.py` 或 `python main.py`，路径解析依赖工作目录
- **数据库 Schema**: 修改持久化逻辑前先查看 `docker/db/info.sql`，所有新建表应在此文件定义
- **LLM 供应商配置**: 在 `assets/supplier_config.json` 的 `api` 数组添加条目：`name` + `base_url` + `api_key` + `models` + `model_parameter`（JSON 键为 `models`，dataclass 字段名才是 `model_dict`）；`api_key` 为 list 时走号池轮询；智谱 bigModel 为普通配置条目（**无硬编码注册**；`model_api/bigModel_api.py` 为未引用的死代码）
- **备用模型**: `config.model.standby_model` 列表维护备选模型；切换逻辑在 `chat.py`（`GroupChat`/`PrivateChat` 的 `_request_model_with_fallback_` 按列表逐个回退，含视觉能力差异处理），`LLMCoordinator` 本身不做降级；失败时 `LLMSRequestFailed` 携带已产出的部分结果，备用模型可**接着已输出内容续写**（见「流式生成事件与钩子」）
- **RAG/Memory**: 记忆系统基于 pgvector 向量检索（Qwen3-Embedding 1024维 + Qwen3-Reranker 重排序），入口为 `container.get_by_type(MemorySystem)`，向量分类参见 MemoryCategory 8 种枚举
- **MCP 服务**: 配置文件路径由 `config.file_path.mcp_config` 指定（`atribot/LLMchat/MCP/mcp_server.json`）；支持 stdio（`command`/`args`/`env`）与 url 型远程服务（默认 SSE；`"transport": "streamable_http"` 切换为 Streamable HTTP）；`active: false` 的服务不会启动；`ToolManager` 通过后台 `mcp_service_queue` 队列管理启停（`{"type": "init"}` / `{"type": "terminate"}`），并支持断线重连；部分包需固定 `"mcp<2"`（如 ms_image_gen_mcp）。配置格式：
  ```json
  {
    "mcpServers": {
      "server_name": {
        "command": "uvx",
        "args": ["..."],
        "env": {"KEY": "VALUE"},
        "active": true
      },
      "remote_name": {"url": "http://...", "transport": "streamable_http", "active": true}
    }
  }
  ```
- **SandBox**: 使用前调用 `container.exists("SandBox")` 检查；后端由 `sand_box.type` 决定：`docker`（默认，镜像默认 `python:3.12-slim`，`atribot/LLMchat/sandbox/Dockerfile` 预装 numpy/pandas/matplotlib/seaborn/pillow/opencv-python-headless/scipy/sympy + ffmpeg/中文字体）/ `none|no_sandbox|local`（本机直执行，工作区在 `document/work`）/ `e2b`；初始化失败不阻断启动；沙盒工具描述按 后端×平台×shell 动态生成，可用 `sand_box.tool_prompts.<工具名>` 覆盖描述、`sand_box.tools.<工具名>: false` 禁用
- **群组白名单**: `config.group_white_list` 控制哪些群接收消息处理（由 `WhitelistMiddleware` 在 Pipeline 层过滤，`root_user_id` 可绕过），`group_initiative_chat_white_list` 控制主动发起对话的群，`group_information_extraction` 指定自动提取话题的群，`private_chat_white_list` 控制哪些用户可触发 LLM 私聊（由 `privateChatTrigger` 在 EventBus 路由层判定，非白名单用户的私聊消息仍会入库和执行命令，只是不进 LLM；`root_user_id` 可绕过）
- **主动聊天关键词**: `config.initiative_chat_keyword_trigger`（字符串数组，顶层，与名单位置并列）控制 `initiativeChat` 的关键词触发词表：未配置（缺键/`null`）回退模块常量 `DEFAULT_KEYWORD_TRIGGER`（`哈基莉`/`atri-bot`/`ATRI-bot`），显式 `[]` 表示关闭关键词触发，非数组时 warning 并回退默认；匹配为 `casefold()` 子串匹配（大小写不敏感）。`initiativeChat` 初始化时缓存该表并订阅 `config.on_change("initiative_chat_keyword_trigger", ...)`，WebUI 保存后由回调刷新，不在每次决策时重读配置
- **抢占宽限期**: 写死在 `atribot/LLMchat/turn_manager.py` 的模块常量 `PREEMPT_GRACE_SECONDS`（`8.0` 秒），**不进配置文件**；超时后才 `cancel()` 兜底
- **配置变更回调（`atriConfig`）**: `config.on_change(section, callback)` 订阅顶层配置段（回调入参为该段最新值，可返回 awaitable；返回取消订阅函数）、`off_change()` 取消、`notify_change()` 手动触发；`reload_section(key)` 重载后**自动通知**订阅者（schema 内的段会先按 `CONFIG_DEFAULTS` 补齐缺失键再通知；WebUI 保存时也按同样规则规范化两侧后再判断是否变化，用户省略缺省键不算改动）。WebUI 保存配置（`PUT /api/v1/ext/config`）与回滚会用 `builtin/config/service.py` 对比出变化的顶层段并逐个重载（返回 `hot_reloaded`）。当前订阅者：`ToolCalls`（`tool_presets`）、`initiativeChat`（关键词）、`WhitelistMiddleware`（`group_white_list`/`root_user_id`）、`privateChatTrigger`（`private_chat_white_list`/`root_user_id`）、`GroupChat`/`PrivateChat`（`model`）
- **群聊/私聊分模型**: `config.get_chat_model("group_chat" | "private_chat")` 返回 `(supplier, model_name)`：`model.group_chat` / `model.private_chat` 覆盖块优先，缺省或空串回退 `model.connect`。`ChatBasics._apply_model_config()` 在初始化和 `model` 段变更时重建 `model_api` / 多模态能力 / `api_order` / `template_request_simplify`；指向未加载的供应商或模型时只告警并保留旧模型（`supplier_config.json` 改动仍需重启）
- **运行测试**: 项目根目录 `uv run python -m pytest tests/ -q`
- **依赖升级 / 同步导出**: 改 `pyproject.toml` 依赖后，`uv.lock` 与三份 `requirements-*.txt` 必须一起更新（CI 与 Docker 直接装后者，只改 lock 会留着旧版本被 Dependabot 继续报漏洞）：
  `uv lock --upgrade` → `uv pip compile pyproject.toml -o requirements-{linux,macos,windows}.txt --python-platform {linux,macos,windows} --upgrade`
  （`uv pip compile` 默认会沿用输出文件里已有的固定版本，**必须加 `--upgrade`**）。传递依赖的安全下限写在 `[tool.uv] constraint-dependencies`，不要直接改 lock

````
环境里面要运行py代码请使用uv