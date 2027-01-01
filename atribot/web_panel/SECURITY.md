# Web 管理面板安全说明（威胁模型 / 加固清单 / 部署建议）

管理面板与 Bot **同进程**运行，默认监听 `127.0.0.1:5125`。**持有面板登录口令等价于持有主机权限**——内置扩展中的终端、沙盒终端、SQL 控制台、工具试运行、平台接口调用等都在同一条鉴权边界之内，且第三方 Python 面板扩展与主进程同权限。请按"等同 SSH 凭据"的标准保管口令，并只安装可信的第三方扩展。

## 信任边界

| 层级 | 凭证 | 存储 / 传递 |
|---|---|---|
| 主口令 | `web_panel.access_token` 或环境变量 `ATRI_PANEL_TOKEN` | 仅用于 `POST /api/v1/auth/login` 换取短期会话密钥；未配置时所有受保护接口返回 `503` |
| 会话密钥 | `POST /api/v1/auth/login` 签发（`secrets.token_urlsafe(32)`） | **仅内存态**，只保存 SHA-256 摘要（不存明文）、默认 4 小时固定有效期、容量 100 满额淘汰最早、重启/登出/主口令轮换即失效 |
| HTTP 传递 | `Authorization: Bearer <会话密钥>` | 不用 Cookie（无 CSRF / `Secure` 降级问题）；`/api/*` 全量 `Cache-Control: no-store` |
| WebSocket 传递 | `Sec-WebSocket-Protocol: ["atri.v1", "bearer.<会话密钥>"]` | **不放 URL**，避免会话密钥进入反代访问日志；建连后每 30s 复验会话并发 `ping`，失效以关闭码 `4401` 断开 |

## 加固清单

| 项 | 说明 |
|---|---|
| 默认全局鉴权 | `require_session` 作为 FastAPI 应用级全局依赖挂在主应用与全部扩展子应用上；新路由不会因遗漏依赖而裸奔。仅显式 `@public` 标记的端点放行 |
| 公开白名单 | 仅：`POST /api/v1/auth/login`、`GET /api/v1/ping`、`GET /`（外壳）、`GET /api/v1/docs`（同源文档外壳，schema 仍需 Bearer）、`/static/shell/`、`/static/sdk/`、扩展浏览器模块资源（`.js`/`.mjs`/`.css`/`.map`）与扩展显式声明的 `public_dirs` |
| 主口令比较 | 使用 `hmac.compare_digest` 常量时间比较 |
| 登录锁定 | 连续 3 次失败即锁定，时长 `10min × 2^(n-3)`、封顶 24h；锁定期内**正确口令也 429**（硬锁定）；每次失败加固定延迟（默认 1s）拖慢爆破；成功后清零 |
| 会话容量与过期 | 默认 100 条上限（满额淘汰最早）；有效期钳制 1–24 小时，不滑动；前端到点自动退出 |
| 主口令轮换 | `PanelState.master_token()` 每次校验比对摘要，主口令变更立刻清空全部旧会话 |
| 安全响应头 | 全站下放：`X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`Content-Security-Policy`（`default-src 'none'; script-src 'self' https://cdn.jsdelivr.net/npm/katex@0.19.8/dist/katex.min.mjs; style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net/npm/katex@0.19.8/dist/katex.min.css; img-src 'self' data: blob: https://q1.qlogo.cn; media-src 'self' blob:; connect-src 'self'; font-src 'self' https://cdn.jsdelivr.net/npm/katex@0.19.8/dist/fonts/; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'`）；KaTeX 仅放行 jsDelivr 上指定版本的脚本、样式与字体路径 |
| 前端 XSS 防护 | 原生 ES module、**零内联脚本**（CSP `script-src 'self'`，仅额外放行 KaTeX CDN 脚本）、组件统一 `textContent` 渲染；Markdown 富文本必须经 `sdk/ui/safe-html.js` 白名单净化（拦截 `script`/`on*`/`style`/`javascript:` 等） |
| 日志脱敏 | `RedactFilter` 挂在 `atri-bot.WebPanel` 与 uvicorn 日志器，屏蔽 `Bearer`/`Basic`、`token=`/`password:`、JSON 键值、异常堆栈中的凭据 |
| 路径穿越防护 | 扩展静态资源 `/static/ext/{id}/{version}/{path}` 经原始路径中间件拦截 `..` 并以 `resolve()` 双校验必须位于扩展 `static_dir` 内 |
| 聊天附件安全 | 落盘名 = 128-bit 随机 hex ID + 净化扩展名（仅字母数字）；MIME 仅查服务端白名单推导（**绝不信任客户端 content_type**，HTML/SVG 伪装成图片一律降级 `application/octet-stream`）；下载强制响应头 `Content-Security-Policy: default-src 'none'` + `nosniff`；按类别限制大小（图片 30MB / 音频 50MB / 文件 100MB / 视频 200MB）；24h 自动过期清理 |
| 配置与密钥接口 | `core/config_io.py` 默认开启 `mask_secrets`，密钥字段以 `__KEEP__` 占位，保存时自动还原磁盘旧值；修改前自动备份 `.bak` 并支持一键回滚 |
| SQL 控制台 | `builtin/database` 默认只读保护 + 配置双重开关；每次执行写 `atri-bot.WebPanelDB` 审计日志 |
| 终端 | `builtin/terminal` 每条命令写 `atri-bot.Terminal` 审计日志 |
| 扩展热插拔安全 | 扩展声明 `api_version` 与宿主不匹配直接拒绝加载；单个扩展导入/`on_load` 失败仅标记 `failed` 不影响外壳；**第三方扩展默认禁用**，需在扩展管理页启用；排空卸载（`draining` 503）与受控任务回收 |
| 明文监听告警 | `warn_if_exposed(host)`：监听非回环地址且无 HTTPS 时启动告警一次（不阻断启动） |

## 配置开关（`config.json` → `web_panel`）

| 键 | 默认 | 说明 |
|---|---|---|
| `enable` | `true` | 为 `false` 时不启动面板 |
| `host` / `port` | `127.0.0.1` / `5125` | 监听地址与端口；环境变量 `ATRI_WEB_PANEL_HOST` / `ATRI_WEB_PANEL_PORT` 优先 |
| `access_token` | `""` | 主口令；**必须 16 字符以上随机值**（推荐 `python -c "import secrets; print(secrets.token_urlsafe(32))"`） |
| `session_ttl_hours` | `4` | 会话有效期（钳制 1–24 小时） |
| `mask_secrets` | `true` | 配置接口对密钥打码 |
| `block_weak_token` | `false` | 为 `true` 时拒绝弱口令登录 |
| `db_console_readonly` | `false` | 为 `true` 时 SQL 控制台强制只读 |
| `extensions` | `{}` | 扩展启用状态与设置：`{ext_id: {"enabled": bool, "settings": {...}}}` |

补充环境变量：`ATRI_PANEL_TOKEN`（主口令兜底来源，优先级低于 `access_token`）。

## 部署建议（Docker + 反向代理）

- **保持面板只绑本机**：compose 里 `ATRI_WEB_PANEL_HOST=0.0.0.0` 仅供容器内监听，宿主机端口映射默认只绑 `127.0.0.1:5308:5308`，**不要把 `0.0.0.0` 直接暴露到公网**。
- **远程访问必须经反向代理 + HTTPS（WSS）**；nginx 参考配置：

```nginx
location / {
    proxy_pass http://127.0.0.1:5308;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;   # WebSocket（日志 / 任务 / 聊天 / 终端）
    proxy_set_header Connection "upgrade";
    proxy_set_header Sec-WebSocket-Protocol $http_sec_websocket_protocol;  # 透传 WS 子协议鉴权头
}

# 访问日志脱敏：不要使用包含 $request_uri / $args 的格式
log_format atri_panel '$remote_addr - [$time_local] "$request_method $uri" $status $body_bytes_sent';
access_log /var/log/nginx/atri-panel.log atri_panel;
```

- 按需**禁用高危内置扩展**：`database`、`terminal`、`sandbox`、`tools`（工具试运行）可在「扩展管理」页一键禁用；不需要的扩展禁用后即不加载、不暴露路由。
- 可在反代层叠加 IP 白名单、HTTP Basic 与限速（`limit_req`），与面板自身的登录锁定形成纵深防护。
- 扩展与主进程同权限：只安装可信代码，第三方扩展默认禁用，启用前务必审阅源码。

## 登录锁定（有意保留的取舍）

- 失败计数为**全局优先 + 按 IP 双层记录，触发锁定取全局计数**（不区分 IP 也可通过连续失败把登录锁在门外）：连续 3 次失败即锁，时长 `10min × 2^(n-3)` 封顶 24h；锁定期内**正确口令也 429**；重启 Bot 进程可清零（内存态）。
- 缓解：面板只绑回环 + 反代层限速/IP 白名单；已被成功签发的会话不受锁定影响。

## 复测清单（自动化 + 手动验证用例）

自动化测试：

```bash
uv run python -m pytest tests/test_web_panel_v2.py -q
```

手动（开发模式：`uv run python -m atribot.web_panel.dev`，口令 `dev-token`，地址 `http://127.0.0.1:5125/`）：

| # | 用例 | 预期 |
|---|---|---|
| 1 | 未带 `Authorization` 请求 `/api/v1/extensions` | `401 auth.required`；未配置口令时 `503 auth.not_configured` |
| 2 | `curl -sI http://127.0.0.1:5125/` | 包含 `X-Frame-Options: DENY`、`Content-Security-Policy`、`Referrer-Policy: no-referrer`、`X-Content-Type-Options: nosniff` |
| 3 | 无 Bearer 请求 `/api/v1/openapi.json` | `401` |
| 4 | 连续 3 次错误口令调用 `/api/v1/auth/login` | 第 3 次返回 `429` 并带锁定时长；锁定期内正确口令同样 `429` |
| 5 | 登出后继续使用旧会话密钥 | 所有接口 `401`；旧的 WS 连接数秒内以 `4401` 断开 |
| 6 | 无密钥或错误子协议连接 `/api/v1/stream` | 以 `4401` 关闭 |
| 7 | 上传 `evil.html`（伪装 `image/png`）到 `/api/v1/ext/chat/attachments` | 响应 MIME 为非 `text/html`（`application/octet-stream`）；无 Bearer 下载附件返回 `401`；携带 Bearer 下载带 `CSP: default-src 'none'` + `nosniff` |
| 8 | 上传文件名含 `../`、`:`、`<` | 落盘名为随机 hex + 净化后扩展名，不保留原文件名中的路径或特殊字符 |
| 9 | 消息/日志/工具结果中塞 `<img src=x onerror=alert(1)>`、`"><svg/onload=alert(1)>` | 仅显示为文本或经白名单净化，控制台无 CSP 报错、无弹窗 |
| 10 | `GET /static/ext/<id>/<ver>/../../config.json` | `400`（路径穿越被拦截） |
| 11 | `GET /api/v1/ext/config`（配置接口） | `web_panel.access_token` 等敏感字段显示为 `__KEEP__`；保存无关字段后口令未丢失 |
| 12 | 执行任意 SQL 后查看日志 | 出现 `atri-bot.WebPanelDB` 审计行；终端命令出现 `atri-bot.Terminal` 审计行 |
| 13 | 扩展管理页禁用 `terminal` 后请求 `/api/v1/ext/terminal/targets` | `404 ext.not_found` |

## 已知取舍与后续加固项

- 登录锁定 DoS 风险：保持"防爆破优先"的硬锁定设计（见上节）。
- 面板自身只提供 HTTP：外网访问必须置于 HTTPS 反向代理之后；无 HTTPS 监听非回环地址时启动告警一次。
- 上传附件仍保留进程内注册表与 24 小时自动清理；未做单用户总配额限制。
- 第三方扩展与主进程同权限且日志器共享进程，不提供资源隔离沙箱。
