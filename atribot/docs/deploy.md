# ATRI-bot 部署与运行指南

<p align="right">
  <a href="./deploy.md">简体中文</a> | <a href="./deploy.en.md">English</a>
</p>

本文档汇总了 ATRI-bot 的完整部署路径、前端协议对接、PostgreSQL 数据库与扩展初始化、模型及可选环境配置、本地运行以及 Docker Compose 容器化部署说明。

- **平台支持**：官方支持 **Linux** 与 **Windows**。数据库依赖的两个 PostgreSQL 服务端扩展（`pgvector` / `pgroonga`）在原生 Windows 上需手工安装，因此**优先推荐 Docker Compose 部署**（数据库与扩展开箱即用），其次 WSL2，最后原生 Windows。
- **相关专题文档**：
  - [Windows 部署指南](./windows-deploy.md)（原生 Windows 编译/安装扩展、数据库容器 + 本机 Bot 混合方案、排障）
  - [配置文件详细说明](../../assets/如何配置配置文件.md)（全部字段、缺省自动补全、WebUI 热更新范围）
  - [QQ 官方机器人适配器（qqbot）](./qqbot-adapter.md)（无需第三方端直连开放平台 API v2）
  - [沙盒 Dockerfile 教程](./沙盒Dockerfile教程.md)（AI 代码执行沙盒镜像构建与自定义扩展）

---

## 目录

- [0. 部署方案选型](#0-部署方案选型)
- [1. 前端连接（OneBot v11 / QQ 官方机器人）](#1-前端连接onebot-v11--qq-官方机器人)
- [2. 数据库配置（PostgreSQL）](#2-数据库配置postgresql)
- [3. 模型与环境配置](#3-模型与环境配置)
  - [3.1 嵌入模型（Embedding）](#31-嵌入模型embedding)
  - [3.2 语音合成（TTS，可选）](#32-语音合成tts可选)
  - [3.3 代码沙盒环境（Sandbox，可选）](#33-代码沙盒环境sandbox可选)
  - [3.4 配置文件检查清单](#34-配置文件检查清单)
- [4. 本地启动与测试](#4-本地启动与测试)
- [5. 使用 Docker Compose 部署（推荐）](#5-使用-docker-compose-部署推荐)

---

## 0. 部署方案选型

| 方案 | 适用场景 | 优点 | 注意事项 |
|---|---|---|---|
| **A. Docker Compose 全容器** | 推荐，绝大多数生产/自托管环境 | 一条命令拉起 PostgreSQL 18（预装 `pgvector` + `pgroonga`）与 Bot | 协议端跑在宿主机时需配 `file_path.path_mapping` |
| **B. 数据库容器 + 本地 Bot** | 本地开发调试、Windows 用户首选折中方案 | 免去手工安装数据库扩展，同时保留宿主机 Python 直接运行与断点调试 | `docker compose up -d db` → `uv sync` → `uv run main.py` |
| **C. 纯宿主机部署** | Linux 服务器不想引入 Docker，或深度定制环境 | 无容器开销，路径直观 | 需 Python **3.14**，并自行给 PostgreSQL 安装 `pgvector` 与 `pgroonga` |

---

## 1. 前端连接（OneBot v11 / QQ 官方机器人）

ATRI-bot 通过多平台适配层（`PlatformManager`）接入聊天前端，支持同时启用多个平台实例。

### 方式一：LuckyLillia 等 OneBot v11 协议端（推荐，功能最完整）

推荐使用 **LuckyLillia** 作为 QQ 协议端：
- [LuckyLillia 官方网站](https://LuckyLillia.com)
- [LuckyLillia 安装指南](https://LuckyLillia.com/guide/choice_install)
- [LuckyLillia 项目地址](https://github.com/LLOneBot/LuckyLilliaBot)

安装并登录 QQ 后，在协议端启用 **OneBot 11** 服务：
- **反向 WebSocket（推荐）**：在协议端添加 WebSocket 反向连接，地址填 `ws://127.0.0.1:8888/websocket`，Token 与 ATRI 配置一致；此时 ATRI 的 `config.platforms.<name>` 中 `adapter` 填 `onebot`，`connection_type` 填 `WebSocket_server`（默认监听路径 `/websocket`）。
- **正向 WebSocket / HTTP**：`connection_type` 也支持 `WebSocket_client`（支持 `ws_path` 自定义路径）与 `http`；另支持 `snowluma` 适配器。

### 方式二：直连 QQ 官方机器人（`qqbot`）

无需部署第三方协议端，直接对接 QQ 开放平台 API v2 WebSocket 网关：将 `adapter` 与 `connection_type` 均设为 `qqbot`，填入 `app_id` 与 `app_secret`（可选 `sandbox`、`intents`、`id_map` 等）。受官方平台能力限制，部分群管/合并转发/贴表情动作会自动降级，开通步骤详见 [QQ 官方机器人适配器文档](./qqbot-adapter.md)。

---

## 2. 数据库配置（PostgreSQL）

> 若使用 **Docker Compose**（含仅启动 `db` 容器的混合方案），镜像已内置所需扩展并会自动执行初始化脚本，**可跳过本节**。

项目当前仅支持 PostgreSQL（推荐 16 / 17 / 18）：

1. **安装 PostgreSQL**：参考 [PostgreSQL 官方下载与安装文档](https://www.postgresql.org/download/)。
2. **安装服务端扩展**：
   - 必装 [`pgvector`](https://github.com/pgvector/pgvector)（1024 维 HNSW 向量检索）
   - 必装 [`pgroonga`](https://pgroonga.github.io/)（多语种全文检索，混合召回的另一路）
   > ⚠️ 两者均为 **PostgreSQL 服务端扩展**，不是 Python `pip` 包。Windows 下的编译/解压方法见 [Windows 部署指南](./windows-deploy.md)。缺失 `pgroonga` 时虽然运行期记忆检索可降级为纯向量，但**初始化脚本会在 `CREATE EXTENSION pgroonga` 处报错中断**，导致后续表结构未创建。
3. **执行建库 SQL**：
   推荐使用仓库内的 [`docker/db/info.sql`](../../docker/db/info.sql)（含完整枚举、表结构、HNSW 与 PGroonga 索引）；开发参考见 [`atribot/docs/PostgreSQL基础.sql`](./PostgreSQL基础.sql)。
   ```bash
   sudo -u postgres psql -f docker/db/info.sql
   ```

---

## 3. 模型与环境配置

### 3.1 嵌入模型（Embedding）

长期记忆与混合检索依赖 1024 维向量嵌入，推荐本地部署 `dengcao/Qwen3-Embedding-0.6B:F16`（也可接入任意 OpenAI 兼容的 Embedding / Reranker API）：

```bash
# 使用 Ollama 一键拉起本地嵌入模型
ollama run dengcao/Qwen3-Embedding-0.6B:F16
```

> **注意**：更换不同维度或不同分布的 Embedding 模型后，既有向量不可混用，需重建记忆向量数据。

### 3.2 语音合成（TTS，可选）

支持接入 [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) 让 Bot 在聊天中通过工具或命令发送语音。参考音频路径无需改代码，直接在 `assets/config.json` 的 `tts` 段配置（跨平台建议填绝对路径）：

```json
"tts": {
    "api_url": "http://127.0.0.1:9880",
    "emotions": {
        "平静": {
            "refer_wav_path": "/home/atri/tts_reference/夏生さんが望むのでしたら.mp3",
            "prompt_text": "夏生さんが望むのでしたら",
            "prompt_language": "ja"
        }
    }
}
```

留空时回退内置情感（`高兴` / `机械` / `平静`），并从 `document/audio/tts_reference/` 读取参考音频。

### 3.3 代码沙盒环境（Sandbox，可选）

为 LLM 提供隔离的代码与终端执行环境（驱动 `run_python_code`、`run_command`、`check_command`、`kill_command`、`send_file`、`add_file`、`read_multimodal_content` 等工具）。沙盒为**可选组件**，启动失败不会阻断 Bot 主进程。

支持三种后端（通过 `config.sand_box.type` 切换）：
- **`docker`（默认，推荐）**：隔离性最好。首次使用前需在**项目根目录**手动构建沙盒镜像：
  ```bash
  docker build -t atri-sandbox:latest -f atribot/LLMchat/sandbox/Dockerfile .
  ```
  镜像预装了 `numpy` / `pandas` / `matplotlib` / `seaborn` / `pillow` / `opencv-python-headless` / `scipy` / `sympy` 等科学计算库以及 `ffmpeg` 与中文字体，并在 `config.sand_box.image` 中指定为 `atri-sandbox:latest`。镜像定制详见 [沙盒 Dockerfile 教程](./沙盒Dockerfile教程.md)。
- **`none` / `no_sandbox` / `local`（本机直执行）**：无需 Docker，直接在宿主机子进程运行，默认工作区位于 `document/work`（无隔离，请仅在受信任名单内开启）。
- **`e2b`**：对接 E2B 云端沙盒后端。

此外可通过 `sand_box.shell_jobs` 调整前台等待超时自动转后台、并发任务上限与输出保留长度，通过 `sand_box.tool_prompts` / `sand_box.tools` 覆盖单个工具描述或启停工具。

### 3.4 配置文件检查清单

启动前请检查 `assets/` 目录（完整字段字典见 [如何配置配置文件.md](../../assets/如何配置配置文件.md)）：

1. **生成配置文件**：从模板复制 `config.json` 与 `supplier_config.json`：
   ```bash
   cp "assets/config copy.json" assets/config.json
   cp "assets/supplier_config copy.json" assets/supplier_config.json
   ```
   > `atriConfig` 启动时会自动按 `ConfigSchema` 在内存中补齐缺省键，并在 WebUI 保存时支持 `model`、`ai_chat`、`tool_presets`、各类白名单、`initiative_chat_keyword_trigger`、`network` 等配置段的**免重启热更新**。
2. **供应商与模型**（`supplier_config.json` & `config.model`）：
   - 在 `supplier_config.json` 中填写任意 OpenAI 兼容供应商的 `base_url`、`api_key`（支持数组做号池轮询）与 `models`（含 `visual_sense` / `audio_sense` / `video_sense` 多模态能力声明）。
   - 在 `config.model` 中设置主模型 `connect`（可选用 `group_chat` / `private_chat` 为群聊与私聊分别指定模型）、采样参数 `chat_parameter`、降级队列 `standby_model`、记忆小模型 `memory.summarize_model` 及 `RAG` 嵌入/重排模型。
3. **平台与名单**（`config.platforms` & 白名单）：
   - 配好 `platforms.<name>` 连接参数。Bot 自身 QQ 号与昵称无需手工填写，连接建立后会自动通过 `get_login_info` 获取。
   - 按需配置 `root_user_id`、`group_white_list`、`group_initiative_chat_white_list`、`group_information_extraction`、`private_chat_white_list` 以及主动聊天触发词 `initiative_chat_keyword_trigger`。
4. **工具预设、MCP 与 Skills**：
   - `config.tool_presets` 支持列表或 `{"default": [...], "deferred": [...]}`（`deferred` 工具不占初始上下文，由 `tool_search` 按需发现激活）。
   - MCP 服务配置位于 `atribot/LLMchat/MCP/mcp_server.json`（支持 `stdio`、远程 `SSE` 及 `"transport": "streamable_http"`，可用 `"active": false` 单独关闭）。
   - Agent Skills 存放于 `atribot/LLMchat/skills/agent_skills/`。
5. **表情包与静态资源**：在 `document/img/emojis/<情感或分类名>/` 下放入 `.jpg/.jpeg/.png/.gif` 图片，LLM 即可在回复中自然引用。
6. **Web 管理面板**（`config.web_panel`）：`enable` 默认开启，`host` 默认 `127.0.0.1`，`port` 缺省 `5125`（仓库示例配置为 `5308`）。**请务必将 `access_token` 修改为高强度随机口令**（或删掉该键改用环境变量 `ATRI_PANEL_TOKEN`）。
7. **跨文件系统路径映射**（`file_path.path_mapping`）：当 Bot 与协议端不在同一文件系统（如 Bot 跑在 Docker / WSL2，协议端跑在 Windows 宿主机）时，配置本地路径前缀到协议端路径前缀的映射（如 `"/app/document": "E:/ATRI/document"`），发送 `file://` 媒体时自动转换。
8. **外部工具（可选）**：音视频处理依赖宿主机 `PATH` 中的 **ffmpeg**（缺失时自动降级并告警）。

---

## 4. 本地启动与测试

项目要求 **Python `>=3.14`**（`pyproject.toml` 硬性约束，Python 3.13 会被包管理器直接拒绝，请勿用 `--ignore-requires-python` 绕过），推荐使用 [`uv`](https://docs.astral.sh/uv/) 管理环境。

> ⚠️ **必须在项目根目录执行启动命令**，路径解析依赖当前工作目录。

### 使用 uv（推荐）

```bash
uv sync
uv run main.py
```

### 使用 pip

按操作系统选择对应的锁定依赖文件（仅平台专属包如 `pywin32` / `colorama` / `tzdata` 有差异）：

```bash
# Linux: requirements-linux.txt | macOS: requirements-macos.txt | Windows: requirements-windows.txt
pip install -r requirements-linux.txt
python main.py
```

### 运行测试套件

```bash
uv run python -m pytest tests/ -q
```

---

## 5. 使用 Docker Compose 部署（推荐）

仓库内置开箱即用的 `docker-compose.yml`，默认编排两个容器：
- `atri-db`：基于 Groonga 官方镜像的 PostgreSQL 18（已就绪 `pgvector` + `pgroonga`，自动执行建表脚本）
- `atri-bot`（服务名 `app`）：ATRI 主程序容器（内置 `uv` 与 Node.js，可直接运行 `uvx`/`npx` 型 stdio MCP 服务）

### 5.1 准备与启动

1. 确认 `assets/supplier_config.json` 中的模型接口可用，且协议端可访问 `ws://宿主机IP:8888/websocket`（或按实际连接模式配置）。
2. 若需在容器内使用默认 Docker 代码沙盒，先在宿主机项目根目录构建一次沙盒镜像：
   ```bash
   docker build -t atri-sandbox:latest -f atribot/LLMchat/sandbox/Dockerfile .
   ```
3. 复制环境变量文件并按需修改端口与口令：
   ```bash
   cp .env.docker.example .env
   ```
4. 构建并后台启动：
   ```bash
   docker compose up -d --build
   ```

> 若从旧版数据库表结构或旧版 Compose（旧挂载点 `/var/lib/postgresql/data`，新版 PostgreSQL 18 为 `/var/lib/postgresql`）升级且无需保留旧库，可清卷重建：
> ```bash
> docker compose down -v
> docker compose up -d --build
> ```

### 5.2 环境变量说明（`.env.docker.example`）

| 变量 | 说明 | 默认值 |
|---|---|---|
| `ATRI_DB_SUPERUSER_PASSWORD` | PostgreSQL 超级用户密码 | `180710` |
| `ATRI_DB_NAME` | 应用数据库名称（写入运行时配置 `database.database`） | `atri` |
| `ATRI_DB_APP_USER` | 应用数据库用户 | `atri` |
| `ATRI_DB_APP_PASSWORD` | 应用数据库密码 | `180710` |
| `ATRI_DB_PORT_FORWARD` | 数据库宿主机映射端口（仅绑定 `127.0.0.1`） | `5432` |
| `ATRI_BOT_PORT` | Bot WebSocket 服务端口 | `8888` |
| `ATRI_ACCESS_TOKEN` | OneBot 协议端连接验证 Token | `ATRI114514` |
| `ATRI_NAPCAT_URL` | OneBot 正向 WebSocket 地址（仅 `WebSocket_client` 模式生效） | `host.docker.internal:3001` |
| `ATRI_PANEL_PORT` | Web 管理面板端口（宿主机默认仅绑定 `127.0.0.1`） | `5308` |
| `ATRI_PANEL_TOKEN` | Web 管理面板登录主令牌（Docker 必填；若 `config.json` 中非空则以文件为准） | 空 |
| `ATRI_SANDBOX_IMAGE` | AI 代码沙盒镜像名 | `atri-sandbox:latest` |
| `ATRI_APT_MIRROR` | 镜像构建阶段的 Debian 软件源（国内可设 `mirrors.ustc.edu.cn`） | `deb.debian.org` |
| `ATRI_PIP_INDEX_URL` | 镜像构建阶段的 PyPI 源（国内可设阿里云等镜像） | `https://pypi.org/simple` |
| `ATRI_FILE_LOG` | `1` = 同时写 `atribot/log/` 文件日志；`0` = 仅输出 stdout | `1` |
| `TZ` | 容器时区 | `Asia/Shanghai` |

**动态平台覆盖**：`.env` 会整体注入 `app` 容器，支持用 `ATRI_PLATFORM_<平台名>_<字段>` 覆盖运行时配置 `platforms.<平台名>.<字段>`（支持字段：`adapter` / `connection_type` / `access_token` / `app_id` / `app_secret` / `sandbox` / `url` / `host` / `port` / `source_name` / `enabled`）。例如关闭容器内不可达的平台实例可写 `ATRI_PLATFORM_<平台名>_ENABLED=false`。

### 5.3 Web 管理面板与鉴权规则

启动后在本机浏览器访问：
```text
http://localhost:5308/
```
- **主令牌优先级**：`assets/config.json` 的 `web_panel.access_token` > `.env` 的 `ATRI_PANEL_TOKEN`（**不会**回退平台 Token，两者皆空时面板接口一律返回 `503`）。若希望仅通过 `.env` 管理口令，请将 `config.json` 中的 `web_panel.access_token` 置空。
- **会话令牌与防爆破**：登录接口用主令牌换取内存态会话令牌（默认有效期 4 小时，可通过 `web_panel.session_ttl_hours` 在 1~24 小时内调整；登出或轮换主令牌立即吊销全部会话）。连续输错 3 次触发**全局指数锁定**（10 分钟起翻倍，封顶 24 小时，锁定期间即使口令正确也返回 `429`）。
- **开放接口与文档**：`http://localhost:5308/api/v1/docs`（需登录，OpenAPI 实时汇总主应用与全部已加载扩展路由）；详细调用说明与 curl 示例见 [api.md](../../atribot/web_panel/docs/api.md)，扩展开发见 [extension_guide.md](../../atribot/web_panel/docs/extension_guide.md)，安全加固与部署建议见 [SECURITY.md](../../atribot/web_panel/SECURITY.md)。

### 5.4 协议端对接与路径映射

- **协议端同样容器化部署**：参考 [LuckyLillia 官方安装指南](https://LuckyLillia.com/guide/choice_install)，在同一 Docker 网络内启用 OneBot 11 反向 WebSocket 连接至 `ws://atri-bot:8888/websocket`（Token 与 `ATRI_ACCESS_TOKEN` 一致）。若双方需互读本地媒体，请将宿主机 `document/` 以相同容器路径挂载到两个容器。
- **⚠️ 协议端跑在宿主机时（必配 `path_mapping`）**：Bot 发送本地语音、表情包、图片或文件时携带的是容器内路径（如 `file:///app/document/...`），宿主机协议端无法直接读取，需在宿主机 `assets/config.json` 配置前缀转换：
  ```json
  "file_path": {
      "path_mapping": {
          "/app/document": "<宿主机 document 目录绝对路径>",
          "/app/assets": "<宿主机 assets 目录绝对路径>"
      }
  }
  ```

### 5.5 常用运维命令与注意事项

```bash
# 查看实时日志
docker compose logs -f app
docker compose logs -f db

# 进入 PostgreSQL 命令行
docker compose exec db psql -U postgres -d atri

# 优雅停止 Bot（Compose 配置了 stop_signal: SIGINT 与 30s 宽限期，确保面板、连接池、消息冲尾与沙盒清理完成）
docker compose stop app

# 停止并移除容器（保留数据库卷）
docker compose down

# 停止并连同数据库卷一并销毁（清库重建）
docker compose down -v
```

**补充说明与安全提醒**：
- 容器启动时基于挂载的 `assets/config.json` 生成临时运行时配置，不会污染宿主机原文件；`assets/`、`document/`、`atribot/log/`、`temp/` 默认挂载到宿主机。
- 若无需 Node.js 型 MCP 服务，构建时可传 `--build-arg WITH_NODE=0` 缩减镜像体积。
- **Windows Docker Desktop 下的沙盒**：Compose 默认挂载 `/var/run/docker.sock`，Docker Desktop for Windows 的 Linux 容器可直接通过该 Socket 调用宿主守护进程拉起兄弟沙盒容器（保持 Docker Desktop 运行即可）。
- ⚠️ **安全警告**：示例中的默认密码/Token（`180710`、`ATRI114514` 等）均为公开弱口令，上线前请全部替换；挂载 `/var/run/docker.sock` 等价于授予容器宿主机高权限，切勿将管理面板或无鉴权端口直接暴露在公网（如需远程访问面板，请保持宿主机 `127.0.0.1` 绑定并通过带 TLS 的反向代理转发）。
