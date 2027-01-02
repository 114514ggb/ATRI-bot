# ATRI-bot Deployment & Operations Guide

<p align="right">
  <a href="./deploy.md">简体中文</a> | <a href="./deploy.en.md">English</a>
</p>

This guide covers all deployment paths for ATRI-bot, including frontend protocol setup, PostgreSQL and server extension initialization, model & optional runtime configuration, local execution, and Docker Compose deployment.

- **Platform Support**: Officially supports **Linux** and **Windows**. Because the two required PostgreSQL server extensions (`pgvector` / `pgroonga`) must be installed manually on native Windows, **Docker Compose is strongly recommended** (both extensions come preinstalled), followed by WSL2, and native Windows last.
- **Related Guides**:
  - [Windows Deployment Guide (CN)](./windows-deploy.md) — Compiling/installing PG extensions on native Windows, hybrid DB-in-Docker + native Bot setup, troubleshooting.
  - [Configuration Reference (CN)](../../assets/如何配置配置文件.md) — Full field dictionary, schema auto-completion, and WebUI hot-reload scope.
  - [Official QQ Bot Adapter (`qqbot`) (CN)](./qqbot-adapter.md) — Direct connection to QQ Open Platform API v2 without third-party frontends.
  - [Sandbox Dockerfile Tutorial (CN)](./沙盒Dockerfile教程.md) — Building and customizing the AI code execution sandbox image.

---

## Table of Contents

- [0. Choosing a Deployment Path](#0-choosing-a-deployment-path)
- [1. Frontend Connection (OneBot v11 / Official QQ Bot)](#1-frontend-connection-onebot-v11--official-qq-bot)
- [2. Database Configuration (PostgreSQL)](#2-database-configuration-postgresql)
- [3. Model & Environment Configuration](#3-model--environment-configuration)
  - [3.1 Embedding Model](#31-embedding-model)
  - [3.2 Text-to-Speech (TTS) - Optional](#32-text-to-speech-tts---optional)
  - [3.3 Code Sandbox Environment - Optional](#33-code-sandbox-environment---optional)
  - [3.4 Configuration File Checklist](#34-configuration-file-checklist)
- [4. Local Startup & Testing](#4-local-startup--testing)
- [5. Docker Compose Deployment (Recommended)](#5-docker-compose-deployment-recommended)

---

## 0. Choosing a Deployment Path

| Path | Best For | Advantages | Caveats |
|---|---|---|---|
| **A. Full Docker Compose** | Recommended for most production & self-hosted setups | Single command brings up PostgreSQL 18 (`pgvector` + `pgroonga` preinstalled) and the Bot | Requires `file_path.path_mapping` if the protocol backend runs on the host |
| **B. DB in Docker + Local Bot** | Local development & debugging, easiest path on Windows | Skips manual PostgreSQL extension builds while keeping native Python execution & IDE debugging | `docker compose up -d db` → `uv sync` → `uv run main.py` |
| **C. Pure Bare-Metal** | Linux servers without Docker or deeply customized environments | Zero container overhead, direct filesystem paths | Requires Python **3.14** and manual installation of `pgvector` + `pgroonga` |

---

## 1. Frontend Connection (OneBot v11 / Official QQ Bot)

ATRI-bot connects to chat platforms through `PlatformManager` and can run multiple platform instances simultaneously.

### Option 1: LuckyLillia or Other OneBot v11 Backends (Recommended)

**LuckyLillia** is the recommended OneBot v11 protocol frontend:
- [LuckyLillia Official Website](https://LuckyLillia.com)
- [LuckyLillia Installation Guide](https://LuckyLillia.com/guide/choice_install)
- [LuckyLillia Repository](https://github.com/LLOneBot/LuckyLilliaBot)

After installing and signing into QQ, enable the **OneBot 11** service:
- **Reverse WebSocket (Recommended)**: Add a reverse WebSocket connection in LuckyLillia pointing to `ws://127.0.0.1:8888/websocket` with the same token as ATRI's `access_token`. Set `adapter` to `onebot` and `connection_type` to `WebSocket_server` under `config.platforms.<name>` (default server WS path is `/websocket`).
- **Forward WebSocket / HTTP**: `connection_type` also supports `WebSocket_client` (with optional `ws_path` override) and `http`; the `snowluma` adapter is also supported.

### Option 2: Direct Official QQ Bot (`qqbot`)

Connect directly to the QQ Open Platform API v2 WebSocket gateway without any third-party client: set both `adapter` and `connection_type` to `qqbot` and configure `app_id` and `app_secret` (optional `sandbox`, `intents`, `id_map`, etc.). Due to official API restrictions, moderation/forward/emoji-reaction actions gracefully degrade to no-ops. See [`qqbot-adapter.md`](./qqbot-adapter.md) for setup details.

---

## 2. Database Configuration (PostgreSQL)

> If you use **Docker Compose** (including running only the `db` container), both extensions and the initialization schema are provisioned automatically — **you can skip this section**.

The project requires PostgreSQL (16 / 17 / 18 recommended):

1. **Install PostgreSQL**: Follow the [official PostgreSQL download & installation instructions](https://www.postgresql.org/download/).
2. **Install Server Extensions**:
   - [`pgvector`](https://github.com/pgvector/pgvector) — required for 1024-dim HNSW vector similarity search.
   - [`pgroonga`](https://pgroonga.github.io/) — required for multilingual full-text search in hybrid recall.
   > ⚠️ Both are **PostgreSQL server extensions**, not Python `pip` packages. For native Windows build/install steps, refer to [`windows-deploy.md`](./windows-deploy.md). Although runtime retrieval can fall back to vector-only search without `pgroonga`, **the SQL init script aborts at `CREATE EXTENSION pgroonga`**, leaving subsequent tables uncreated.
3. **Initialize the Schema**:
   Execute [`docker/db/info.sql`](../../docker/db/info.sql) (recommended; includes custom enums, tables, and HNSW / PGroonga indexes):
   ```bash
   sudo -u postgres psql -f docker/db/info.sql
   ```

---

## 3. Model & Environment Configuration

### 3.1 Embedding Model

Long-term memory and hybrid RAG rely on 1024-dimensional embeddings. Deploying `dengcao/Qwen3-Embedding-0.6B:F16` locally via [Ollama](https://ollama.com/) is recommended (any OpenAI-compatible Embedding / Reranker API also works):

```bash
ollama run dengcao/Qwen3-Embedding-0.6B:F16
```

> **Note**: Switching to an Embedding model with different dimensions or embedding space requires rebuilding stored memory vectors.

### 3.2 Text-to-Speech (TTS) - Optional

Integrates with [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) for voice replies via LLM tools or commands. Configure `tts` in `assets/config.json` (absolute paths are recommended):

```json
"tts": {
    "api_url": "http://127.0.0.1:9880",
    "emotions": {
        "calm": {
            "refer_wav_path": "D:/tts_reference/夏生さんが望むのでしたら.mp3",
            "prompt_text": "夏生さんが望むのでしたら",
            "prompt_language": "ja"
        }
    }
}
```

When omitted, built-in emotions (`高兴` / `机械` / `平静`) resolve reference audio under `document/audio/tts_reference/`.

### 3.3 Code Sandbox Environment - Optional

Provides an execution environment for the 7 sandbox-backed tools (`run_python_code`, `run_command`, `check_command`, `kill_command`, `send_file`, `add_file`, `read_multimodal_content`). The sandbox is **optional** — startup failures never block the bot.

Three backends are supported via `config.sand_box.type`:
- **`docker` (default, recommended)**: Strong container isolation. Build the sandbox image once from the **project root** before first use:
  ```bash
  docker build -t atri-sandbox:latest -f atribot/LLMchat/sandbox/Dockerfile .
  ```
  Preinstalls `numpy`, `pandas`, `matplotlib`, `seaborn`, `pillow`, `opencv-python-headless`, `scipy`, `sympy`, `ffmpeg`, and CJK fonts. Set `config.sand_box.image` to `atri-sandbox:latest`.
- **`none` / `no_sandbox` / `local` (direct host execution)**: Runs directly on the host without Docker, defaulting its workspace to `document/work` (no isolation; enable only for trusted whitelists).
- **`e2b`**: Connects to the E2B cloud sandbox backend.

Background shell job timeouts, concurrency caps, and output buffers are tunable under `sand_box.shell_jobs`; individual tool prompts and enablement flags can be customized via `sand_box.tool_prompts` and `sand_box.tools`.

### 3.4 Configuration File Checklist

Inspect the `assets/` directory before launching (see [`assets/如何配置配置文件.md`](../../assets/如何配置配置文件.md) for full details):

1. **Create Config Files from Templates**:
   ```bash
   cp "assets/config copy.json" assets/config.json
   cp "assets/supplier_config copy.json" assets/supplier_config.json
   ```
   > At startup, `atriConfig` automatically populates missing keys in memory from `ConfigSchema`. Edits saved in the WebUI hot-reload `model`, `ai_chat`, `tool_presets`, whitelists, `initiative_chat_keyword_trigger`, and `network` without restarting.
2. **Suppliers & Models** (`supplier_config.json` & `config.model`):
   - Add OpenAI-compatible providers in `supplier_config.json` (`base_url`, single string or array `api_key` for key-pool rotation, and `models` with `visual_sense` / `audio_sense` / `video_sense` flags).
   - Configure primary `model.connect` (with optional `model.group_chat` / `model.private_chat` per-scope overrides), `chat_parameter`, fallback `standby_model` list, `memory.summarize_model`, and `RAG` embedding/reranker models.
3. **Platforms & Whitelists**:
   - Configure `platforms.<name>`. The bot's own QQ ID and nickname are fetched automatically via `get_login_info` upon connection.
   - Set `root_user_id`, `group_white_list`, `group_initiative_chat_white_list`, `group_information_extraction`, `private_chat_white_list`, and `initiative_chat_keyword_trigger`.
4. **Tool Presets, MCP & Skills**:
   - `config.tool_presets` accepts a flat list or `{"default": [...], "deferred": [...]}` (`deferred` tools stay out of the initial prompt and are activated on demand via `tool_search`).
   - MCP servers are configured in `atribot/LLMchat/MCP/mcp_server.json` (`stdio`, remote `SSE`, or `"transport": "streamable_http"`, toggleable via `"active": false`).
   - Agent Skills live under `atribot/LLMchat/skills/agent_skills/`.
5. **Stickers / Emojis**: Place `.jpg/.jpeg/.png/.gif` images inside `document/img/emojis/<category_name>/` so the LLM can send them naturally.
6. **Web Admin Panel** (`config.web_panel`): Enabled by default on `127.0.0.1` (default port `5125`, repo config uses `5308`). **Replace `access_token` with your own strong random secret** before deployment (or remove it to use the `ATRI_PANEL_TOKEN` environment variable).
7. **Path Mapping** (`file_path.path_mapping`): Required whenever the bot and protocol backend run on separate filesystems (e.g., bot in Docker/WSL2, backend on Windows host). Maps local prefixes to backend prefixes (e.g. `"/app/document": "E:/ATRI/document"`) for `file://` media delivery.
8. **External Binaries (Optional)**: Audio/video transcoding uses **ffmpeg** from `PATH` (degrades gracefully with a warning if absent).

---

## 4. Local Startup & Testing

Requires **Python `>=3.14`** (enforced by `pyproject.toml`; Python 3.13 is rejected by `uv sync` / `pip install .` — do not bypass with `--ignore-requires-python`). Managing dependencies with [`uv`](https://docs.astral.sh/uv/) is recommended.

> ⚠️ **Always launch from the project root directory** so path resolution works properly.

### Using uv (Recommended)

```bash
uv sync
uv run main.py
```

### Using pip

Pick the lockfile matching your OS (they differ only in platform-specific packages like `pywin32`, `colorama`, `tzdata`):

```bash
# Linux: requirements-linux.txt | macOS: requirements-macos.txt | Windows: requirements-windows.txt
pip install -r requirements-linux.txt
python main.py
```

### Running Tests

```bash
uv run python -m pytest tests/ -q
```

---

## 5. Docker Compose Deployment (Recommended)

The repository ships a ready-to-run `docker-compose.yml` orchestrating two services:
- `atri-db`: PostgreSQL 18 based on the official Groonga image (`pgvector` + `pgroonga` preinstalled, auto-runs `info.sql`).
- `atri-bot` (service `app`): Main bot container (includes `uv` for `uvx` and Node.js for `npx` stdio MCP servers).

### 5.1 Preparation & Launch

1. Verify model endpoints in `assets/supplier_config.json` and ensure your frontend can reach `ws://host-ip:8888/websocket` (or adjust for client/qqbot modes).
2. If using the default Docker code sandbox, build the sandbox image once on the host:
   ```bash
   docker build -t atri-sandbox:latest -f atribot/LLMchat/sandbox/Dockerfile .
   ```
3. Copy the environment template and customize credentials/ports:
   ```bash
   cp .env.docker.example .env
   ```
4. Build and start in detached mode:
   ```bash
   docker compose up -d --build
   ```

> Upgrading from an older schema or older Compose layout (which mounted `/var/lib/postgresql/data` instead of PostgreSQL 18's `/var/lib/postgresql`) does not auto-migrate data. To recreate cleanly:
> ```bash
> docker compose down -v
> docker compose up -d --build
> ```

### 5.2 Environment Variables (`.env.docker.example`)

| Variable | Description | Default |
|---|---|---|
| `ATRI_DB_SUPERUSER_PASSWORD` | PostgreSQL superuser password | `180710` |
| `ATRI_DB_NAME` | Application database name (`database.database` in runtime config) | `atri` |
| `ATRI_DB_APP_USER` | Application database user | `atri` |
| `ATRI_DB_APP_PASSWORD` | Application database password | `180710` |
| `ATRI_DB_PORT_FORWARD` | Host port mapping for PostgreSQL (bound to `127.0.0.1` only) | `5432` |
| `ATRI_BOT_PORT` | Bot WebSocket service port | `8888` |
| `ATRI_ACCESS_TOKEN` | OneBot protocol connection token | `ATRI114514` |
| `ATRI_NAPCAT_URL` | OneBot WebSocket URL (`WebSocket_client` mode only) | `host.docker.internal:3001` |
| `ATRI_PANEL_PORT` | Web admin panel port (host mapping binds `127.0.0.1` by default) | `5308` |
| `ATRI_PANEL_TOKEN` | Web admin panel master token (required in Docker; overridden if `web_panel.access_token` is set in `config.json`) | empty |
| `ATRI_SANDBOX_IMAGE` | AI code sandbox image name | `atri-sandbox:latest` |
| `ATRI_APT_MIRROR` | Debian APT mirror during image build | `deb.debian.org` |
| `ATRI_PIP_INDEX_URL` | PyPI index URL during image build | `https://pypi.org/simple` |
| `ATRI_FILE_LOG` | `1` = write file logs to `atribot/log/`; `0` = stdout only | `1` |
| `TZ` | Container timezone | `Asia/Shanghai` |

**Per-Platform Overrides**: `.env` is injected into the `app` container, allowing `ATRI_PLATFORM_<NAME>_<FIELD>` to override `platforms.<name>.<field>` in the generated runtime config (`adapter` / `connection_type` / `access_token` / `app_id` / `app_secret` / `sandbox` / `url` / `host` / `port` / `source_name` / `enabled`). For example, disable an unreachable host entry with `ATRI_PLATFORM_<NAME>_ENABLED=false`.

### 5.3 Web Admin Panel & Authentication

Open in your browser:
```text
http://localhost:5308/
```
- **Master Token Precedence**: `web_panel.access_token` in `assets/config.json` > `ATRI_PANEL_TOKEN` in `.env` (never falls back to platform tokens; returns `503` across all endpoints if unconfigured). Remove `access_token` from `config.json` if you want `.env` to take control.
- **Session Tokens & Lockout**: Logging in exchanges the master token for an in-memory session token (fixed 4-hour lifetime by default, configurable 1–24h via `web_panel.session_ttl_hours`; logging out or rotating the master token revokes all sessions immediately). Three consecutive failed attempts trigger a **global exponential lockout** (starting at 10 minutes, doubling up to 24 hours; rejects even valid credentials with `429` while locked).
- **Open API & Docs**: `http://localhost:5308/api/v1/docs` (requires login; dynamically aggregates the core app plus all loaded extension routes). See [api.md](../../atribot/web_panel/docs/api.md), [extension_guide.md](../../atribot/web_panel/docs/extension_guide.md) and [SECURITY.md](../../atribot/web_panel/SECURITY.md) for details.

### 5.4 Protocol Backend & Path Mapping

- **Containerized Backend**: Follow the [LuckyLillia installation guide](https://LuckyLillia.com/guide/choice_install) on the same Docker network and point its reverse WebSocket to `ws://atri-bot:8888/websocket` with `ATRI_ACCESS_TOKEN`. Mount `document/` at identical container paths if both sides share local media files.
- **⚠️ Host-Side Backend (`path_mapping` required)**: When sending local TTS audio, stickers, images, or files, the containerized bot emits `file:///app/document/...` URIs that a host-side frontend cannot resolve. Add prefix mappings in host `assets/config.json`:
  ```json
  "file_path": {
      "path_mapping": {
          "/app/document": "<absolute path to host document directory>",
          "/app/assets": "<absolute path to host assets directory>"
      }
  }
  ```

### 5.5 Operations & Security Notes

```bash
# Follow live logs
docker compose logs -f app
docker compose logs -f db

# Open PostgreSQL shell
docker compose exec db psql -U postgres -d atri

# Graceful stop (uses stop_signal: SIGINT + 30s grace period to flush messages, close DB pool & clean sandboxes)
docker compose stop app

# Stop and remove containers (preserves DB volume)
docker compose down

# Stop and wipe database volume (clean rebuild)
docker compose down -v
```

- At startup, the container generates a runtime config from `assets/config.json` without mutating your host file. `assets/`, `document/`, `atribot/log/`, and `temp/` are bind-mounted from the host.
- Pass `--build-arg WITH_NODE=0` when building if you do not need Node.js-based `npx` MCP servers.
- **Docker Desktop on Windows**: Compose mounts `/var/run/docker.sock`, which Docker Desktop automatically forwards to Linux containers so sibling AI sandbox containers work out of the box while Desktop is running.
- ⚠️ **Security Warning**: Sample passwords/tokens (`180710`, `ATRI114514`, etc.) are well-known weak defaults — change all of them before deployment. Mounting `/var/run/docker.sock` grants host-root-equivalent privileges to the container; never expose the admin panel or unauthenticated ports directly to the public internet (keep `127.0.0.1` binding and use a TLS reverse proxy if remote access is needed).
