# ATRI Web 管理面板 API 调用与登录说明

面板与 Bot **同进程**启动，默认监听 `http://127.0.0.1:5125/`（由 `config.json` 的 `web_panel.host` / `web_panel.port` 或环境变量 `ATRI_WEB_PANEL_HOST` / `ATRI_WEB_PANEL_PORT` 决定）。

- **交互式 OpenAPI 文档**：`GET /api/v1/docs`（同源页面，登录后可查看并在线调试）
- **OpenAPI Schema（JSON）**：`GET /api/v1/openapi.json`（**需要携带有效 `Authorization: Bearer <session_token>`**，实时合并全部已加载的内置与第三方扩展路由）

---

## 1. 鉴权流程（短期会话密钥）

所有开放 HTTP 接口（除 `POST /api/v1/auth/login` 与 `GET /api/v1/ping`）均要求携带会话密钥。

1. 从配置或环境变量取得**主口令**：
   - `config.json` → `web_panel.access_token`
   - 或环境变量 `ATRI_PANEL_TOKEN`（优先级低于 `access_token`）
   - 若未配置任何口令，管理接口返回 `503 auth.not_configured`。
2. 调用 `POST /api/v1/auth/login` 用主口令换取**会话密钥**（只存内存、默认 4 小时有效，可由 `web_panel.session_ttl_hours` 在 1–24 小时内调节）。
3. 之后每个 HTTP 请求都带请求头 `Authorization: Bearer <session_token>`。
4. 到期或调用 `POST /api/v1/auth/logout` 后失效；主口令变更也会立即清空全部旧会话。

### 登录获取密钥（curl）

```bash
# 1) 登录换取短期会话密钥
TOKEN=$(curl -s -X POST http://127.0.0.1:5125/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"token":"YOUR_PANEL_ACCESS_TOKEN"}' | python -c "import sys,json; print(json.load(sys.stdin)['data']['token'])")

# 2) 查看剩余有效期
curl -s http://127.0.0.1:5125/api/v1/auth/me \
  -H "Authorization: Bearer $TOKEN"

# 3) 查看已加载的扩展清单与导航
curl -s http://127.0.0.1:5125/api/v1/extensions \
  -H "Authorization: Bearer $TOKEN"

# 4) 退出并吊销当前会话
curl -s -X POST http://127.0.0.1:5125/api/v1/auth/logout \
  -H "Authorization: Bearer $TOKEN"
```

> 登录失败防范：连续 3 次错误口令触发全局锁定（`10min × 2^(n-3)`，封顶 24h）；锁定期内一律返回 `429`（附带 `retry_after` 详情与 `Retry-After` 响应头）。成功登录后清零。

---

## 2. 统一响应协议

- **成功**：HTTP `200`（或任务提交 `202`）
  ```json
  {
    "data": { "..." : "..." },
    "meta": {
      "request_id": "b7f1c2d3e4f5",
      "page": { "next_cursor": "102", "limit": 50 }
    }
  }
  ```
- **失败**：HTTP 状态码语义正确，统一结构：
  ```json
  {
    "error": {
      "code": "chat.session_not_found",
      "message": "会话 #999 不存在",
      "details": { "..." : "..." }
    },
    "meta": { "request_id": "b7f1c2d3e4f5" }
  }
  ```
- 每个响应均带 `X-Request-ID`（客户端传入合法 `X-Request-ID` 时原样回显）。
- 游标分页：`?cursor=<上一页 next_cursor>&limit=<1..200>`，下一页游标位于 `meta.page.next_cursor`（无更多时为 `null`）；若接口返回 `meta.page.total`，表示过滤条件下的总条数，可用于计算总页数。

---

## 3. 内置扩展 REST 示例（curl）

### 3.1 系统概览与状态（`dashboard`）

```bash
curl -s http://127.0.0.1:5125/api/v1/ext/dashboard/status \
  -H "Authorization: Bearer $TOKEN"

curl -s http://127.0.0.1:5125/api/v1/ext/dashboard/stats \
  -H "Authorization: Bearer $TOKEN"
```

### 3.2 数据浏览（`data` — 游标分页）

```bash
curl -s "http://127.0.0.1:5125/api/v1/ext/data/groups?limit=20" \
  -H "Authorization: Bearer $TOKEN"

curl -s "http://127.0.0.1:5125/api/v1/ext/data/messages?limit=50&cursor=12345" \
  -H "Authorization: Bearer $TOKEN"
```

### 3.3 在线多会话聊天（`chat`）

```bash
# 创建会话
SID=$(curl -s -X POST http://127.0.0.1:5125/api/v1/ext/chat/sessions \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"persona_key":"none"}' | python -c "import sys,json; print(json.load(sys.stdin)['data']['id'])")

# 上传附件（返回受鉴权下载地址 url）
curl -s -X POST http://127.0.0.1:5125/api/v1/ext/chat/attachments \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@./demo.png"

# 发送消息（异步启动生成；流式事件经 WebSocket /api/v1/stream 的 chat.<SID> 主题推送）
curl -s -X POST "http://127.0.0.1:5125/api/v1/ext/chat/sessions/$SID/messages" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"text":"你好呀","settings":{"supplier":"YOUR_SUPPLIER","model":"YOUR_MODEL","persona_key":"none"}}'

# 停止当前生成 / 列表 / 删除会话
curl -s -X POST "http://127.0.0.1:5125/api/v1/ext/chat/sessions/$SID/stop" -H "Authorization: Bearer $TOKEN"
curl -s http://127.0.0.1:5125/api/v1/ext/chat/sessions -H "Authorization: Bearer $TOKEN"
curl -s -X DELETE "http://127.0.0.1:5125/api/v1/ext/chat/sessions/$SID" -H "Authorization: Bearer $TOKEN"
```

### 3.4 长任务（`jobs` — `202 + job_id`）

```bash
# 例如提交记忆整理后台任务
JOB=$(curl -s -X POST http://127.0.0.1:5125/api/v1/ext/memory/consolidate \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"cleanup_expired":true,"recent_days":14,"threshold":0.2}' \
  | python -c "import sys,json; print(json.load(sys.stdin)['data']['id'])")

# 查询进度与结果
curl -s "http://127.0.0.1:5125/api/v1/jobs/$JOB" -H "Authorization: Bearer $TOKEN"
```

---

## 4. WebSocket 实时流（`/api/v1/stream`）

- 仅保留单一入口：`ws://127.0.0.1:5125/api/v1/stream`
- 鉴权：浏览器 WebSocket 无法自定义请求头，因此通过 **`Sec-WebSocket-Protocol` 子协议**传递，不放入 URL（避免进入访问日志）：
  - 子协议：`["atri.v1", "bearer.<session_token>"]`
  - 鉴权失败或会话过期：服务端先 `accept` 再以自定义关闭码 `4401` 关闭。
- 连接建立后服务端发送 `{"type":"ready"}`，客户端按主题订阅：

```json
{"op":"subscribe","topic":"chat.1"}
```

- 常用主题：
  - `logs`：日志实时流（订阅时附带最近历史 `snapshot`）
  - `jobs`：后台任务状态进度
  - `chat.<session_id>`：在线聊天的流式事件（`history` / `user_message` / `event` / `attachment` / `done` 等）
  - `ext.<ext_id>.<name>`：扩展通过 `ctx.publish()` 推送的自定义主题
- 服务端每 30s 复验会话并发 `{"type":"ping"}`；会话过期后以 `4401` 断开连接。

### Python WebSocket 订阅示例

```python
import asyncio, json
from websockets.asyncio.client import connect

async def main():
    token = "YOUR_SESSION_TOKEN"
    async with connect(
        "ws://127.0.0.1:5125/api/v1/stream",
        subprotocols=["atri.v1", f"bearer.{token}"],
    ) as ws:
        print(await ws.recv())  # {"type": "ready"}
        await ws.send(json.dumps({"op": "subscribe", "topic": "logs"}))
        while True:
            print(await ws.recv())

asyncio.run(main())
```

---

## 5. 开发模式（不依赖完整 Bot）

```bash
# 启动独立开发服务器（默认口令 dev-token，地址 http://127.0.0.1:5125/）
uv run python -m atribot.web_panel.dev

# 指定端口与口令
uv run python -m atribot.web_panel.dev --port 5200 --token my-dev-token
```

开发服务器默认启用周期模拟日志流，便于直接调试 `logs` 主题、组件库（`#/ui-gallery`）与 API 文档页（`/api/v1/docs`）。
