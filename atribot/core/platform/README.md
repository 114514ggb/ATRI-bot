# 平台适配器开发指南

本文说明如何在 ATRI 中新增一个平台适配器：从「消息如何进来」到「消息如何发出去」，
以及注册、配置、生命周期与常见坑。

- 参考实现：[onebot/](onebot/)（OneBot v11，生产环境主链路）
- 轻量派生：[snowluma/](snowluma/)、[luckylillia/](luckylillia/)
- 非 OneBot 协议的完整示例：[qqbot/](qqbot/)（对接 QQ 开放平台 API v2），配置说明见 [qqbot-adapter.md](../../docs/qqbot-adapter.md)

---

## 1. 适配器在整体链路中的位置

```
平台服务（NapCat / LLBot / QQ 开放平台 / …）
        │  原始事件（JSON / WebSocket 帧 / HTTP 回调）
        ▼
┌───────────────────────── 适配器子包 ─────────────────────────┐
│ connection.py     连接 + 重连 + InboundPump（reader 只负责投递）│
│ translate.py      原始事件 → OneBotEvent                     │
│ message_event.py  atriMessageEvent 子类（信封 + message()）   │
│ adapter.py        PlatformAdapter 实现（启停 / 入队 / 账号）   │
│ send.py           SendClientBase 实现（出站）                 │
└──────────────────────────────────────────────────────────────┘
        │  await queue.push(atriMessageEvent)
        ▼
MessageQueue（容量 200；聊天类消息满则走溢出入库，其余丢弃）→ Pipeline（白名单 / 上下文中间件）
        ▼
EventBus（命令路由 / 群聊 / 私聊 / 插件监听器）
        ▼
event.send(...) → SendClientBase.send() → 平台 API
```

**核心约定：适配器只做「翻译 + 传输」。**
Pipeline、EventBus、命令、插件、LLM 全部只认
[atriMessageEvent](../type/bot_types.py) 和
[OneBotEvent](../type/onebot_event_types.py)，
不允许在下游写 `if 平台 == ...` 分支。新平台的一切差异都必须收敛在适配器子包内。

---

## 2. 目录与模块职责

| 文件 | 职责 |
|---|---|
| [base.py](base.py) | `PlatformAdapter` 抽象基类（适配器契约） |
| [\_\_init\_\_.py](__init__.py) | `register_adapter()` 装饰器、`get_adapter_class()`、`get_registered_adapters()` |
| [manager.py](manager.py) | `PlatformManager`：扫描子包 → 按配置创建适配器 → 启停 → 获取 bot 账号 |
| [message_queue.py](message_queue.py) | `MessageQueue`：入站队列、溢出处理、过期丢弃、统计 |
| [inbound.py](inbound.py) | `InboundPump`：单读者 / 单 worker 的入站事件泵 |
| [send_client.py](send_client.py) | `SendClientBase` 发送客户端基类 + `LoginInfo` |
| [onebot/](onebot/) | OneBot v11 参考实现（连接 / 事件解析 / 发送） |
| [qqbot/](qqbot/) | 非 OneBot 协议实现范例（token / gateway / api / translate / send 分层） |

---

## 3. 快速开始：最小适配器五步

1. **建子包**：`atribot/core/platform/<name>/`（必须是子包，见第 8 节发现机制）。
2. **写发送客户端**：`send.py`，继承 `SendClientBase`，至少实现 5 个抽象方法。
3. **写适配器**：`adapter.py`，继承 `PlatformAdapter`，用 `@register_adapter("<name>")` 注册。
4. **写事件信封**（可选）：`message_event.py`，继承 `atriMessageEvent`，覆写 `message()`。
5. **在包内 `__init__.py` 导入适配器类**，让 `@register_adapter` 执行；然后在
   `assets/config.json` 的 `platforms` 下加一条配置。

---

## 4. `PlatformAdapter` 契约

定义见 [base.py](base.py)。`PlatformManager` 通过关键字参数创建实例：

```python
adapter = adapter_cls(config=plat_cfg, queue=self._queue)
```

因此构造器签名必须兼容 `(config: PlatformInstanceConfig, queue: MessageQueue)`
（位置参数名至少要有 `config` 和 `queue`）。

| 成员 | 类型 | 是否必须 | 默认行为 |
|---|---|---|---|
| `start()` | 抽象方法 | ✅ | — |
| `stop()` | 抽象方法 | ✅ | — |
| `send(message: SendMessage)` | 抽象方法 | ✅ | — |
| `source_name` | 抽象属性 | ✅ | — |
| `get_client()` | 抽象方法 | ✅ | — |
| `is_connected` | 属性 | 建议覆写 | `False` |
| `get_connection_info()` | 方法 | 建议覆写 | `{"is_connected": ...}` |
| `call_api(action, params)` | 方法 | 按需 | 抛 `NotImplementedError` |
| `get_login_info()` | 方法 | 按需 | `None` |

各成员的实现要点：

- **`start()`**：注册事件接收器（`set_event_sink`）→ 起连接任务 → 有上限地等待连接建立。
  **不要在这里永久阻塞**：`PlatformManager.start_all()` 会顺序 `await` 每个适配器，
  并给所有适配器共享一个 10s 的账号信息等待预算（见第 9 节）。
  `start()` 必须幂等（内部用 `_started` 标记保护）。
- **`stop()`**：清 sink → `await connection.close()` → 取消连接任务 → `await send_client.close()`。
  同样必须幂等，且不能抛异常（`stop_all()` 会捕获但会记录堆栈）。
- **`send()`**：处理 `GroupMessage` / `PrivateMessage` 两类信封，其余类型记录错误并返回 `None`。
  通常是 `return await self._send_client.send(message)`。
- **`source_name`**：平台来源标识，写入 `atriMessageEvent.source`，也是日志区分依据。
  一般取 `config.source_name`（缺省等于 `platforms` 的 key）。
- **`get_client()`**：**必须返回 `SendClientBase` 实例**。
  持久化定时任务会用它在原平台上重建事件
  （[trigger_scheduler.py](../../LLMchat/tools/schedule_self_trigger/trigger_scheduler.py)）；
  不满足 `isinstance(client, SendClientBase)` 会回退到其他适配器，全部不可用时抛 `RuntimeError`。
- **`get_connection_info()`**：给 `/platform` 命令
  （[platform_status.py](../../commands/interior/platform_status.py)）展示用。
  推荐字段：`adapter` / `is_started` / `is_running` / `is_connected` / `retry_count` / `inbound`（泵统计）。
  Web 面板另走两条独立路径：`GET /api/platforms` 只读 `is_connected` / `source_name`，
  `POST /api/message/call` 调用 `call_api`。

---

## 5. 入站链路

### 5.1 连接层：reader 只投递，业务在 pump 里跑

见 [inbound.py](inbound.py)。三条不变式：

1. **reader 只投递**：读取循环解析完帧后同步 `pump.submit()`，绝不 `await` 业务；
2. **submit 永不阻塞**：内部只用 `put_nowait`，队列满时丢弃并计数；
3. **单 worker 保序**：同一连接内事件按投递顺序处理。

这一点对双工协议（OneBot 的 `echo` 回包与事件共用同一条 socket）是硬要求：
sink 里调用 API 等待回包时，若读取循环也被业务占住，就会互相等待直至超时。
参考 [onebot/connection.py](onebot/connection.py) 的 `_DuplexRPC`。

推荐连接对象提供统一命名，便于 `get_connection_info()` 复用：
`set_event_sink()` / `clear_event_sink()` / `pump_stats()` / `is_running` / `is_connected` / `wait_for_connection(timeout)`。

### 5.2 事件归一化：必须产出 `OneBotEvent`

`EventBus` 按 `msg.event.post_type` 分发；`ChatManager` 中间件用
`isinstance(ev, PrivateMessageEvent)` 判断私聊并注入 `private_context`
（[management_chat_example.py](../cache/management_chat_example.py)）；
存储、命令、插件、LLM 都依赖 `llm_formatted_message` / `primeval` 等字段。

所以适配器的职责是：**把平台事件翻译成 OneBot 事件字典，再交给 `OneBotEvent.from_dict()`**，
而不是自定义一套事件模型。最少需要保证的字段：

| 字段 | 说明 |
|---|---|
| `time` | Unix 秒；`atriMessageEvent.create_time` 直接取自它 |
| `self_id` | bot 账号 ID |
| `post_type` | `message` / `message_sent` / `notice` / `request` / `meta_event` |
| `message_type` | `group` / `private`（消息事件） |
| `group_id` | 群号（群聊消息与群通知） |
| `user_id` | 发送者 ID |
| `message` | 消息段数组（推荐 array 格式；string 形式需先转 CQ 为段，见 `cq_to_segments`） |
| `is_at` | **不是原始字段**：由 `segments` 中的 `at` 段与 `self_id` 比较自动推导（见 `MessageEvent.__post_init__`） |

> 因为 `is_at` 是推导出来的，平台应把「@ 机器人」表达成
> `{"type": "at", "data": {"qq": "<self_id>"}}` 消息段；若平台事件结构无法自然表达段，
> 也可在构造后显式置 `event.is_at = True`（见 [qqbot/translate.py](qqbot/translate.py)
> 用 `mentions` 兜底）。否则 `AtCommandRule` 与聊天路由不会命中。
> `self_id` 必须先于事件可用（网关 READY / `get_login_info` 时写入）。

两种落点：

- **复用 OneBotAdapter**：覆写 `_normalize_event(data)` 预处理字段差异
  （如 [luckylillia/adapter.py](luckylillia/adapter.py) 把 string 消息转 array）。
- **完全自定义协议**：另写 `translate.py`（如 [qqbot/translate.py](qqbot/translate.py)），
  把网关 payload 组装成 OneBot 事件字典。平台特有的原始 ID 建议挂在
  `primeval["_<平台>"]` 下（qqbot 用 `primeval["_qqbot"]`，并配套
  `atriMessageEvent.get_platform_openid()` 供白名单使用）。

### 5.3 包装信封并入队

```python
msg = self._message_event_cls(
    event=event,
    source=self._source_name,
    direction="incoming",
    send_client=self._send_client,
)
if not await self._queue.push(msg):
    self._log.warning("消息未能入队（队列已满）: %s", type(event).__name__)
```

- `atriMessageEvent.__init__` 会从 `event` 上取 `time` / `group_id` / `user_id` / `is_at`，
  并把 `chat_scope` 置为 `"group"` / `"private"`。
- `queue.push()` 返回 `False` 表示队列（默认 200）已满，消息已被丢弃或走了溢出入库；
  不要吞掉这个返回值。
- **不要绕过 MessageQueue 直接调 EventBus / 处理函数**：白名单、上下文加载、
  消息入库、过期丢弃都在队列与 Pipeline 层完成。

---

## 6. 出站链路：`SendClientBase`

定义见 [send_client.py](send_client.py)。

### 6.1 必须实现的 5 个抽象方法

```python
async def send(self, message: SendMessage) -> Optional[dict]: ...
async def async_send(self, action: str, params: dict) -> Optional[dict]: ...
async def send_group_msg(self, group_id: int, message: str | list) -> Optional[dict]: ...
async def send_private_msg(self, user_id: int, message: str | list, auto_escape: bool = False) -> Optional[dict]: ...
async def close(self) -> None: ...
```

`send()` 通常按信封类型分发：

```python
if isinstance(message, GroupMessage):
    return await self.send_group_msg(message.group_id, message.data)
if isinstance(message, PrivateMessage):
    return await self.send_private_msg(message.user_id, message.data)
self.log.error("不支持的消息类型: %s", type(message))
return None
```

### 6.2 消息格式

`message` 参数既可能是纯文本 `str`，也可能是消息段数组
`list[{"type": "text" | "image" | "at" | "reply" | "record" | "video" | "file" | ...,"data": {...}}]`
（`SendMessage.data` 即这种格式）。适配器负责把它转成平台格式。

媒体引用有三种写法：`http(s)://…`、`file://绝对路径`、`base64://…`。
需要读本地文件时用 `container.get_by_type(atriConfig).file_path.*` 拼接绝对路径。

### 6.3 可选能力：未实现就安全 no-op

基类里其余方法（禁言、戳一戳、贴表情、合并转发、群成员查询、QQ 空间等）默认抛
`NotImplementedError`。**自定义适配器应显式覆写为返回 `None` 的安全 no-op**，
否则 LLM 工具调用会直接失败。参考 [qqbot/send.py](qqbot/send.py) 末尾的一组 no-op 实现。

### 6.4 账号信息

`get_login_info()` 返回 `{"user_id": int, "nickname": str}`（`LoginInfo`）。
`PlatformManager` 用它填充 `config.account`，供提示词里的 bot 账号片段使用。

### 6.5 被动回复类平台

若平台要求「回复必须挂载入站消息 ID」（如 QQ 开放平台 5 分钟窗口），
请在发送客户端里保存入站目标（qqbot 的 `remember_inbound()` + `_PassiveTarget`），
在入站回调里登记，发送时自动复用；配额用尽时按配置决定丢弃还是发主动消息。

---

## 7. 三种实现路线

### 7.1 同一个 OneBot 协议、只有默认值不同 → 只写类属性

[snowluma/adapter.py](snowluma/adapter.py) 全文只有类属性：

```python
@register_adapter("snowluma")
class SnowLumaAdapter(OneBotAdapter):
    _log_name = "SnowLumaAdapter"
    _message_event_cls = SnowLumaMessageEvent
    _send_client_cls = SnowLumaSendClient
    _default_ws_path = "/"
```

`OneBotAdapter` 支持的钩子：

| 钩子 | 用途 |
|---|---|
| `_log_name` | 日志子名 |
| `_message_event_cls` | 事件信封类型 |
| `_send_client_cls` | 发送客户端类型 |
| `_default_ws_path` | 正向 WS 默认路径（`None` 沿用 NapCat 的 `/websocket`） |
| `_build_connection()` | 返回 `(连接对象, HTTP 基址)`，适配不同的连接形态 |
| `_build_send_client(http_base_url)` | 构造发送客户端 |
| `_normalize_event(data)` | 事件预处理（补全合并转发、CQ 转段等） |

### 7.2 同一个 OneBot 协议、连接/发送细节不同 → 覆写钩子

[luckylillia/adapter.py](luckylillia/adapter.py)：覆写 `_build_connection()`（LLBot 正向 WS 只在根路径）
与 `_build_send_client()`（语音/文件走 WS、本地路径直传），并覆写 `_normalize_event()`
兼容 `message_format=string`。

### 7.3 全新协议 → 分层实现

以 [qqbot/](qqbot/) 为模板，建议文件划分：

| 文件 | 职责 |
|---|---|
| `auth.py` | 凭据换取 / 刷新 token |
| `gateway.py` | 长连接：鉴权、心跳、Resume、把 dispatch 交给 sink |
| `api.py` | HTTP API 封装 |
| `translate.py` | 平台事件 → OneBot 事件字典（`build_event()`） |
| `id_map.py` | 平台 ID（openid 等）↔ 整数的稳定映射 |
| `cq.py` | CQ 码解析（若平台只给纯文本） |
| `message_event.py` | `atriMessageEvent` 子类 |
| `send.py` | `SendClientBase` 子类 |
| `adapter.py` | `PlatformAdapter` 子类，串起以上模块 |
| `__init__.py` | 导入适配器类，触发注册 |

---

## 8. 注册与配置

### 8.1 注册机制：只有子包会被扫描

[manager.py](manager.py) 的 `_discover_adapters()` 使用
`pkgutil.iter_modules(_platform_pkg.__path__)` 遍历 `atribot/core/platform/`，
**只导入 `is_pkg=True` 的子包**，靠子包 `__init__.py` 里的导入触发
`@register_adapter`。因此：

- 适配器不能只放一个 `xxx.py` 单文件——那样永远不会被导入、永远「未知适配器类型」；
- `<pkg>/__init__.py` 必须 `from ...adapter import XxxAdapter`；
- 同名重复注册会打 warning，后注册的覆盖先注册的。

查询当前已注册类型：`get_registered_adapters()`，或发给 bot `/platform`（需管理员）。

### 8.2 配置

```json
{
  "platforms": {
    "<平台名>": {
      "adapter": "<注册名>",
      "connection_type": "WebSocket_client",
      "access_token": "…",
      "url": "127.0.0.1:8888",
      "source_name": "",
      "enabled": true
    }
  }
}
```

| 字段 | 说明 |
|---|---|
| `adapter` | 与 `@register_adapter("<name>")` 一致 |
| `connection_type` | 决定配置被解析成哪个 dataclass（见下） |
| `source_name` | 来源标识，缺省取平台条目 key |
| `enabled` | `false` 时不创建适配器 |

现有 `connection_type` 与配置类型（[atri_config.py](../atri_config.py)）：

| `connection_type` | 配置 dataclass | 关键字段 |
|---|---|---|
| `WebSocket_client`（旧别名 `WebSocket`） | `WebSocketClientConfig` | `url`、`ws_path` |
| `WebSocket_server` | `WebSocketServerConfig` | `host`、`port` |
| `http` | `HttpAdapterConfig` | `url`、`host`、`port` |
| `qqbot` | `QQBotPlatformConfig` | `app_id`、`app_secret`、`sandbox`、`intents`、`id_map` 等 |

**新增一种 `connection_type` 必须同时改四处**：

1. 在 [atri_config.py](../atri_config.py) 新建配置 dataclass（字段 + `source_name` / `enabled`）；
2. 加入 `PlatformInstanceConfig` 的 `Union[...]`；
3. 在 `PlatformsConfig.from_dict()` 增加对应 `elif conn_type == "..."` 分支
   ——否则会静默落到末尾的 `else: # "http"` 分支；
4. 加入 [config.py](../../web_panel/routes/config.py) 的 `_VALID_CONN_TYPES`
   ——否则 Web 管理面板保存主配置时会以 400 拒绝该 `connection_type`。

---

## 9. 启动、账号信息与关闭

`BotFramework.initialize()` 中的时序（[bot_framework.py](../../bot_framework.py)）：

1. `PlatformManager(config)` **构造全部适配器**——构造器只做参数校验和对象组装，
   **不得建立网络连接**；构造抛异常则该平台被跳过并记录日志；
2. `start_all()` 逐个 `await adapter.start()`，单个失败只记录、不影响其他平台；
3. 启动 `EventBus` 主循环；
4. `_resolve_login_info()`：以 0.2s 步进等待 `is_connected`，再以 1s 间隔重试 `get_login_info()`；
   **所有适配器共享同一个 `LOGIN_INFO_TIMEOUT = 10s` 截止时间**（前面的平台等待会挤占后面的预算）；
   超时只告警、不阻断启动（此时 `config.account` 保持 `None`）；
5. `stop_all()`：取消 EventBus → `wait_pending()` → 逐个 `await adapter.stop()`。

由此得出的实现要求：

- `is_connected` 必须真实反映连接状态（`start()` 返回不代表连上了）；
- `start()` 里对连接的等待要有上限（OneBot 用 `wait_for_connection(timeout=5.0)`），
  否则会拖慢后续平台与账号信息获取；
- 适配器不负责往容器注册服务，也无需实现 `ServiceBase` 生命周期；
  `PlatformManager` 自己注册了 `cleanup=stop_all`。

---

## 10. 日志、路径与异步规范

```python
from logging import Logger
from atribot.core.service_container import container

self._log: Logger = container.get_by_type(Logger).getChild(f"{self._log_name}.{self._source_name}")
```

- 日志统一走命名子日志器，格式为 `%(asctime)s [%(levelname)s] atri-bot.ModuleName | %(message)s`；
- 路径统一用 `container.get_by_type(atriConfig).file_path.*`（均为 `Path`），禁止相对路径；
- 所有 IO 用 `async/await`；反向 WS 的帧回调、HTTP 回调这类「框架调用你」的入口，
  同样只做解析 + 投递（反向 WS 走 `pump.submit()`；HTTP 每个请求独立，可直接
  `await sink()`，但 sink 内部仍只做「翻译 + 入队」，不跑业务）；
- aiohttp 会话必须经 `atribot.common_utils.net_utils.create_session` 创建
  （系统 DNS、代理、超时由 `config.network` 统一控制）。

---

## 11. 常见坑清单

- [ ] 子包 `__init__.py` 没导入适配器 → 启动日志出现「未知适配器类型」；
- [ ] `start()` 里忘了 `connection.set_event_sink(...)` → 连接正常但队列永远为空；
- [ ] 在 socket 读取协程里 `await` 业务 → 心跳超时、RPC 回包超时、事件乱序；
- [ ] `is_connected` 永远 `False` → 启动时 10s 后告警「未建立连接」，`config.account` 为空；
- [ ] `get_client()` 返回的不是 `SendClientBase` → 定时自触发无法在原平台重建，只能回退到其他适配器；
- [ ] 消息没翻译成 `OneBotEvent` → EventBus 不按 `post_type` 分发，Pipeline 不注入上下文；
- [ ] `send()` 没区分 `GroupMessage` / `PrivateMessage` → `PlatformManager.send()` 广播返回 `None`；
- [ ] 可选能力仍抛 `NotImplementedError` → LLM 工具（禁言、戳一戳等）直接失败；
- [ ] 自定义 `connection_type` 只写了适配器没改 `atri_config` → 配置被当成 `http` 解析；
- [ ] 忘了把新 `connection_type` 加进 `_VALID_CONN_TYPES` → Web 面板保存配置返回 400；
- [ ] 多个平台实例共用同一 `source_name` → 日志与 `/platform` 输出混淆；
- [ ] 入站忘了检查 `queue.push()` 返回值 → 队列满时静默丢消息、无告警。

---

## 12. 自测

```powershell
# 适配器/连接层单测（参考现有用例写法）
uv run python -m pytest tests/test_qqbot_adapter.py tests/test_onebot_connection.py -q

# 全量
uv run python -m pytest tests/ -q
```

手工验证：

1. 启动后看日志「已发现的适配器类型」，确认注册名出现；
2. 发给 bot `/platform`（需要管理员权限），检查连接状态、重连次数、`inbound` 计数；
3. 在目标群里 @bot 发一条命令，确认命令路由命中（说明 `is_at` 与 `message` 段解析正确）；
4. 私聊一句话，确认 `private_context` 注入（说明事件翻译成了 `PrivateMessageEvent`）；
5. 让 bot 发一条图片/语音，确认出站媒体引用解析正确。

---

## 13. 骨架代码

> 以「复用 OneBot 协议」为例；全新协议请参考第 7.3 节的文件分层。
> 下面的 `ExampleConnection` 是占位（按第 5.1 节自行实现），
> 若平台本身就是标准 OneBot 实现，直接继承 `OneBotAdapter` 可完全跳过连接层。

### 13.1 `send.py`

```python
from logging import Logger
from typing import Any, Optional

from atribot.core.platform.send_client import LoginInfo, SendClientBase
from atribot.core.type.chat_message_types import GroupMessage, PrivateMessage, SendMessage


class ExampleSendClient(SendClientBase):
    def __init__(self, api: Any, log: Logger) -> None:
        self._api = api
        self.log = log

    async def send(self, message: SendMessage) -> Optional[dict]:
        if isinstance(message, GroupMessage):
            return await self.send_group_msg(message.group_id, message.data)
        if isinstance(message, PrivateMessage):
            return await self.send_private_msg(message.user_id, message.data)
        self.log.error("不支持的消息类型: %s", type(message))
        return None

    async def send_group_msg(self, group_id: int, message: str | list) -> Optional[dict]:
        return await self._api.call("send_group_msg", {"group_id": group_id, "message": message})

    async def send_private_msg(
        self, user_id: int, message: str | list, auto_escape: bool = False
    ) -> Optional[dict]:
        return await self._api.call(
            "send_private_msg",
            {"user_id": user_id, "message": message, "auto_escape": auto_escape},
        )

    async def async_send(self, action: str, params: dict) -> Optional[dict]:
        return await self._api.call(action, params)

    async def get_login_info(self) -> LoginInfo | None:
        raw = await self._api.call("get_login_info", {})
        if not raw:
            return None
        return {"user_id": int(raw["user_id"]), "nickname": str(raw.get("nickname") or "")}

    async def close(self) -> None:
        await self._api.close()
```

### 13.2 `message_event.py`

```python
from atribot.core.platform.send_client import SendClientBase
from atribot.core.type.bot_types import atriMessageEvent
from atribot.core.type.chat_message_types import GroupMessage, PrivateMessage, SendMessage
from atribot.core.type.onebot_event_types import OneBotEvent


class ExampleMessageEvent(atriMessageEvent):
    __slots__ = ()

    def __init__(
        self,
        event: OneBotEvent,
        *,
        send_client: SendClientBase,
        direction: str = "incoming",
        source: str = "example",
    ) -> None:
        super().__init__(event=event, send_client=send_client, direction=direction, source=source)

    def message(self) -> SendMessage:
        if self.group_id:
            return GroupMessage(group_id=self.group_id)
        if self.user_id:
            return PrivateMessage(user_id=self.user_id)
        return SendMessage()
```

### 13.3 `adapter.py`

```python
import asyncio
from logging import Logger
from typing import Any

from atribot.core.atri_config import PlatformInstanceConfig
from atribot.core.platform import register_adapter
from atribot.core.platform.base import PlatformAdapter
from atribot.core.platform.example.message_event import ExampleMessageEvent
from atribot.core.platform.example.send import ExampleSendClient
from atribot.core.platform.message_queue import MessageQueue
from atribot.core.platform.send_client import LoginInfo
from atribot.core.service_container import container
from atribot.core.type.chat_message_types import SendMessage
from atribot.core.type.onebot_event_types import OneBotEvent


@register_adapter("example")
class ExampleAdapter(PlatformAdapter):
    _log_name = "ExampleAdapter"
    _message_event_cls = ExampleMessageEvent
    _send_client_cls = ExampleSendClient

    def __init__(self, config: PlatformInstanceConfig, queue: MessageQueue) -> None:
        self._config = config
        self._queue = queue
        self._source_name = config.source_name or "example"
        self._log: Logger = container.get_by_type(Logger).getChild(
            f"{self._log_name}.{self._source_name}"
        )
        self._started = False
        self._conn_task: asyncio.Task[None] | None = None

        # 构造阶段只组装对象，不建立连接
        self._connection = ExampleConnection(config.url, log=self._log.getChild("WS"))
        self._send_client = self._send_client_cls(
            api=self._connection, log=self._log.getChild("Send")
        )

    @property
    def source_name(self) -> str:
        return self._source_name

    @property
    def is_connected(self) -> bool:
        return bool(getattr(self._connection, "is_connected", False))

    def get_connection_info(self) -> dict[str, Any]:
        return {
            "adapter": type(self).__name__,
            "is_started": self._started,
            "is_connected": self.is_connected,
            "retry_count": getattr(self._connection, "retry_count", None),
            "inbound": self._connection.pump_stats(),
        }

    async def start(self) -> None:
        if self._started:
            return
        self._connection.set_event_sink(self._on_raw_event)
        self._conn_task = asyncio.create_task(
            self._connection.start(), name=f"ExampleConnection.{self._source_name}"
        )
        self._started = True
        if not await self._connection.wait_for_connection(timeout=5.0):
            self._log.warning("连接尚未建立，后台继续重连")

    async def stop(self) -> None:
        if not self._started:
            return
        self._connection.clear_event_sink()
        await self._connection.close()
        task, self._conn_task = self._conn_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self._send_client.close()
        self._started = False

    async def send(self, message: SendMessage) -> Any:
        return await self._send_client.send(message)

    def get_client(self) -> object:
        return self._send_client

    async def call_api(self, action: str, params: dict) -> Any:
        return await self._send_client.async_send(action, params)

    async def get_login_info(self) -> LoginInfo | None:
        return await self._send_client.get_login_info()

    async def _on_raw_event(self, data: dict) -> None:
        """连接层事件回调：翻译 → 信封 → 入队（不在 reader 协程里执行）"""
        try:
            event = OneBotEvent.from_dict(data)
        except Exception:
            self._log.warning("事件解析失败: %s", data, exc_info=True)
            return

        msg = self._message_event_cls(
            event=event,
            source=self._source_name,
            direction="incoming",
            send_client=self._send_client,
        )
        if not await self._queue.push(msg):
            self._log.warning("消息未能入队（队列已满）: %s", type(event).__name__)
```

### 13.4 `__init__.py`

```python
from atribot.core.platform.example.adapter import ExampleAdapter
from atribot.core.platform.example.message_event import ExampleMessageEvent
from atribot.core.platform.example.send import ExampleSendClient

__all__ = ["ExampleAdapter", "ExampleMessageEvent", "ExampleSendClient"]
```

### 13.5 配置

```json
{
  "platforms": {
    "example": {
      "adapter": "example",
      "connection_type": "WebSocket_client",
      "url": "127.0.0.1:9000",
      "access_token": "your-token",
      "enabled": true
    }
  }
}
```

> `ExampleConnection` 未在此展开：请按第 5.1 节实现
> `set_event_sink / clear_event_sink / pump_stats / is_connected / wait_for_connection / start / close`，
> 内部用 `InboundPump` 承接 `_on_raw_event`；另外需要提供 `send.py` 里用到的
> `call(action, params)` / `close()`（也可以把这些替换成你单独的 HTTP API 封装）。
