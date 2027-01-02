<img src="./assets/ATRI-bot.png" width="400" height="400" alt="ATRI-bot" align="right" />
<div align="center">

<p align="right">
  <a href="./README.md">
    <img src="https://img.shields.io/badge/lang-简体中文-red" alt="简体中文">
  </a>
  <a href="./README.en.md">
    <img src="https://img.shields.io/badge/lang-English-blue" alt="English">
  </a>
</p>

# ATRI-bot

>_時よ止まれ、おまえは美しい_
>
> — **𝓐𝓣𝓡𝓘 -𝓜𝔂 𝓓𝓮𝓪𝓻 𝓜𝓸𝓶𝓮𝓷𝓽𝓼-**
>
Logo illustrated by [吖密](https://space.bilibili.com/1196260828)  
[![Python](https://img.shields.io/badge/Python-3.14-blue.svg)](https://www.python.org/)
[![PostgreSQL](https://img.shields.io/badge/Database-PostgreSQL-336791.svg)](https://www.postgresql.org/)
[![Docker](https://img.shields.io/badge/Container-Docker-2496ED.svg)](https://www.docker.com/)
[![LuckyLillia](https://img.shields.io/badge/Backend-LuckyLillia-green.svg)](https://github.com/LLOneBot/LuckyLilliaBot)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](./LICENSE)
[![Version](https://img.shields.io/badge/version-1.2.4-orange.svg)](./pyproject.toml)
[![Ask DeepWiki](https://deepwiki.com/badge.svg)](https://deepwiki.com/114514ggb/ATRI-bot)

</div>

---

<details>
<summary>📑 Table of Contents (click to expand)</summary>

- [📖 Introduction](#-introduction)
- [✨ Core Features](#-core-features)
  - [🧠 Deep LLM Chat Integration](#-deep-llm-chat-integration)
  - [📦 Multi-Backend Code Sandbox & Background Shell Jobs](#-multi-backend-code-sandbox--background-shell-jobs)
  - [💻 Unix-like Command System](#-unix-like-command-system)
  - [🖥️ Web Admin Panel](#-web-admin-panel)
  - [🛠️ Other Practical Features](#-other-practical-features)
- [🚀 Quick Start & Deployment Guides](#-quick-start--deployment-guides)
  - [Minimal Quick Start](#minimal-quick-start)
  - [📚 Deployment & Topic Guides](#-deployment--topic-guides)
- [📂 Project Structure](#-project-structure)
- [🏗️ Architecture Design](#-architecture-design)
  - [Message Flow Overview](#message-flow-overview)
  - [🧠 LLM Orchestration & Turn Preemption](#-llm-orchestration--turn-preemption)
  - [💾 Memory System Design](#-memory-system-design)
- [🤝 Contributing](#-contributing)
- [📄 License](#-license)

</details>

---

## 📖 Introduction

A personal hobby project created by a beginner learning (or rather, "combining the strengths of many" ✨) from various sources.
It is primarily a **highly customized** learning-oriented project (focused on providing a deeply tailored group chat bot experience), shared here for exchange and learning purposes.

You can explore the following technical practices in this repository:

- **End-to-End LLM & Turn-Orchestration Pipeline**: From prompt assembly, streaming step-by-step Action dispatch, and Function Calling / MCP tool loops to **soft turn preemption and lossless cross-turn incremental context inheritance**.
- **Multi-Backend Sandbox & Async Background Shell Jobs**: Supports Docker / Local / E2B sandboxes with automatic foreground-timeout promotion to background jobs, persistent logs, and debounced completion notifications.
- **Evolving Two-Tier Memory System**: Token-budgeted short-term compression + multimodal folding, paired with pgvector long-term memory featuring **`add/update/overwrite/skip` conflict-resolution decisions**.
- **Hybrid RAG**: Vector retrieval (`pgvector` HNSW) + full-text search (`pgroonga`) dual-path recall, RRF fusion + category-specific half-life decay.
- **DI & Plugin Architecture**: Singleton `DIContainer` lifecycle management, `InboundPump`-decoupled multi-platform adapters, and hot-reloadable plugins/configs.

The codebase is cleanly structured with detailed comments across core pipelines — ideal for anyone curious about building a resilient LLM Agent Bot from scratch.

- [ATRI-bot Official Site: 亚托莉.top](https://亚托莉.top/)

---

## ✨ Core Features

A QQ Bot supporting both **OneBot v11** (LuckyLillia / SnowLuma recommended) and the **Official QQ Bot API v2 (`qqbot`)**, deeply tailored for group chats while providing full private chat support.

### 🧠 Deep LLM Chat Integration

A completely self-implemented LLM chat pipeline with fine-grained control over input perception, turn concurrency, and structured output:

- **Fully Asynchronous & Per-Scope Models**: End-to-end async execution with multi-supplier API key pool rotation and dedicated model overrides for **group vs. private chats** (`model.group_chat` / `model.private_chat`).
- **Streaming Step-by-Step Action Dispatch**: `LLMCoordinator.run()` is an async generator that emits a `StepSummary` at the end of **every reasoning step** (before running tools), allowing `chat.py` to immediately parse and dispatch structured JSON decisions (`speak` / `update` / `silence`) — enabling natural "reply first, then run tools" pacing instead of waiting for the entire loop to finish.
- **Turn Preemption & Lossless Incremental Inheritance**: When a user sends follow-up messages while the bot is still thinking or calling tools, `ChatTurnManager` **soft-preempts** the active turn at safe step boundaries (saving tokens and avoiding half-written tool steps), **inherits completed tool steps and raw multimodal inputs untouched** into the new turn, and enforces an Epoch send-gate so stale turns never emit late replies.
- **Rich Tool Ecosystem (21 Built-in Tools + MCP + Skills)**:
  - **21 built-in Function Calling tools**: web search & extraction, long-term memory read/write, user profile queries, **7 sandbox code & shell job tools**, image/TTS voice/cloud music delivery, group ban moderation, **sub-agent delegation (`sub_agent`)**, **scheduled self-trigger (`schedule_self_trigger`)**, Agent Skills loader, and **`tool_search` on-demand discovery**.
  - **Deferred tool discovery**: Low-frequency tools placed under `deferred` in `config.tool_presets` consume zero initial prompt tokens and are dynamically scored and activated mid-turn via `tool_search`.
  - Native **MCP (Model Context Protocol)** client (`stdio`, `SSE`, and `streamable_http` with background auto-reconnect) plus modular **Agent Skills** (`SKILL.md`).
- **Evolving Two-Tier Memory System**:
  - *Short-term*: Per-group / per-user sliding `ChatContext` governed by **both turn count and conservative Token budgets**, automatically triggering LLM summarization when exceeded; caps historical raw media count and **folds tool-returned media into text placeholders** on commit so Base64 payloads never bloat history.
  - *Long-term*: Extracted facts are matched against similar existing memories so the LLM can make **`add` / `update` / `overwrite` / `skip` merge decisions**; retrieval combines **pgvector HNSW + pgroonga full-text RRF fusion + importance/frequency/half-life decay**, backed by a 24h connected-graph clustering consolidator.
- **User Profiles (`UserSystem`)**: Maintains structured JSON profiles (nickname, relationship, personality, recent topics, preferences) embedded in prompts and updated dynamically during chat.
- **Resume-Capable High-Availability Fallback**: Stream interruptions discard partial dirty output and cleanly retry the step; if the primary model fails, `_request_model_with_fallback_` iterates through `standby_model` **resuming directly after already-completed tool steps**, while adapting or stripping multimodal parts according to each fallback model's `visual_sense` / `audio_sense` / `video_sense`.
- **LaTeX Rendering & Human-like Interaction**:
  - LaTeX formulas (`$...$`, `$$...$$`, `\(...\)`, `\[...\]`) are automatically rendered into images.
  - Naturally sends local stickers, splits replies with typing delays, proactively joins group topics via hot-reloadable keywords (`initiative_chat_keyword_trigger`), and supports 19 built-in personas.

### 📦 Multi-Backend Code Sandbox & Background Shell Jobs

Equips the AI with a persistent session workspace and 7 unified `sandbox_tools` whose descriptions adapt dynamically to `backend × OS × shell`:

- **Three Sandbox Backends**: Default isolated **`docker`** container (preinstalled scientific Python stack, `ffmpeg`, and CJK fonts), containerless **`local` (`none`)** host execution, and **`e2b`** cloud sandboxes.
- **Async Background Shell Jobs (`ShellJobManager`)**: `run_command` supports immediate background execution or **automatic promotion to background upon foreground timeout (without killing the process)**, returning a `shell_id` with disk-persisted logs; the model can inspect output tails via `check_command`, terminate process trees via `kill_command`, and receive debounced completion notifications.
- **Workspace File & Multimodal I/O**: Upload chat attachments into the workspace (`add_file`), send generated charts/files back to chat (`send_file`), and let multimodal models directly inspect workspace images/audio/video (`read_multimodal_content`).

### 💻 Unix-like Command System

Trigger commands in groups by mentioning the bot followed by `/` (e.g., `@atri-bot /help --list`, using an actual QQ mention):

- **Decorator-Driven & Auto `--help`**: Supports positional arguments, `-o/--opt` options, and boolean flags with type conversion, choices validation, and auto-generated help text.
- **4-Tier Permissions & Hot-Reload**: Blacklist (0) / User (1) / Admin (2) / Root (3) authorization, plus `/reload` to clear module caches and hot-reload all commands online.

### 🖥️ Web Admin Panel

Runs as a managed in-process FastAPI background task (root path `/`, with `/admin/` redirecting to `/`, isolated so panel errors never affect bot availability):

- **Visual Operations & Hot-Reload**: Online editor for `config.json`, suppliers, and MCP servers (with automatic `.bak` backups, rollback, and **zero-restart hot-reload** for models, whitelists, tool presets, keywords, and token budgets), DB inspector & SQL console, memory browser, persona switcher, live log stream, and an **interactive browser WebSocket sandbox terminal** — mobile-friendly out of the box.
- **Multi-Session Web Chat**: Chat with the bot directly in your browser with multi-session management, live streaming reasoning/tool traces, file uploads, and a dedicated `webui` tool preset.
- **Hot-Pluggable Extensions + OpenAPI**: All built-in modules (`dashboard` / `chat` / `config` / `memory` / ...) load with the exact same extension structure as third-party extensions; a single WebSocket endpoint `/api/v1/stream` multiplexes real-time topics; authenticated OpenAPI docs (`/api/v1/docs`) and an in-repo component gallery (`#/ui-gallery`) are built in.
- **Session Auth & Brute-Force Lockout**: Master token exchanges for a fixed-TTL in-memory session token at login (default 4h, revoked immediately on logout or token rotation); 3 consecutive failed logins trigger a global exponential lockout (10m doubling up to 24h).

### 🛠️ Other Practical Features

- **Plugin System**: Auto-discovers plugins under `atribot/plugins/` with `@Plugin.on_message / on_notice / on_request` handlers, pipeline middleware, and `PluginManager.reload_plugin` hot-reloading.
- **Deadlock-Free Inbound Decoupling**: Platform connections feed a bounded `InboundPump` so socket reader loops never block on business logic, eliminating OneBot `echo` response deadlocks during heavy operations.
- **Sub-Agent & Scheduled Self-Trigger**: `sub_agent` delegates complex multi-step research to an isolated agent loop; `schedule_self_trigger` wakes the bot after a delay or schedule to initiate fresh group thoughts.
- **Moderation & Social Reactions**: Millisecond **AC Automaton** keyword matching across tens of thousands of rules, member join/leave alerts, join-request approval, emoji-reaction mirroring, and poke-back interactions.

---

## 🚀 Quick Start & Deployment Guides

- **Prerequisites**: **Python `>=3.14`** (for host execution), **PostgreSQL 16+** (with server extensions `pgvector` and `pgroonga`), an accessible LLM API, and a chat protocol frontend (**LuckyLillia** recommended, or direct official QQ Bot `qqbot`).
- **Platform Advice**: Officially supports **Linux** and **Windows**. Because building/installing PostgreSQL server extensions on native Windows takes extra effort, **Docker Compose is strongly recommended** (DB and extensions work out of the box), or run PostgreSQL in Docker (`docker compose up -d db`) while running the bot natively via `uv`.

### Minimal Quick Start

**Option A: Docker Compose (Recommended)**

```bash
# 1. Prepare config files & env vars (fill in LLM API keys, platform settings & a strong panel token)
cp "assets/config copy.json" assets/config.json
cp "assets/supplier_config copy.json" assets/supplier_config.json
cp .env.docker.example .env

# 2. (Optional) Build the default Docker code sandbox image once
docker build -t atri-sandbox:latest -f atribot/LLMchat/sandbox/Dockerfile .

# 3. Start PostgreSQL (with pgvector + pgroonga) and ATRI-bot
docker compose up -d --build
# Web Admin Panel (bound to 127.0.0.1 by default): http://localhost:5308/
```

**Option B: Local `uv` Execution (Great for dev/debugging; pair with `docker compose up -d db`)**

```bash
# Must be executed from the project root directory (Python >= 3.14)
uv sync
uv run main.py

# Run the test suite
uv run python -m pytest tests/ -q
```

### 📚 Deployment & Topic Guides

Detailed frontend setup, database initialization, Docker environment tables, cross-container/WSL path mapping, and troubleshooting live in dedicated guides:

| Guide | Scope & Contents |
|-------|------------------|
| 📘 **[Full Deployment & Operations Guide](./atribot/docs/deploy.en.md)** ([简体中文](./atribot/docs/deploy.md)) | **Primary deployment manual**: topology comparison, LuckyLillia setup, PostgreSQL extensions & schema, Embedding/TTS/Sandbox setup, Docker Compose reference & `path_mapping` |
| 🪟 **[Windows Deployment Guide (CN)](./atribot/docs/windows-deploy.md)** | Comparing the 3 Windows paths, compiling/installing `pgvector` & `pgroonga` natively, and the hybrid "DB in Docker + native Windows Bot" workflow |
| ⚙️ **[Configuration Reference (CN)](./assets/如何配置配置文件.md)** | Complete field dictionary for `config.json` & `supplier_config.json`, schema default auto-completion, and WebUI hot-reload coverage |
| 🤖 **[Official QQ Bot Adapter (`qqbot`) (CN)](./atribot/docs/qqbot-adapter.md)** | Direct QQ Open Platform API v2 gateway setup without third-party clients, OpenID mapping, and platform capability notes |
| 🐳 **[Sandbox Dockerfile Tutorial (CN)](./atribot/docs/沙盒Dockerfile教程.md)** | Building `atri-sandbox`, preinstalled scientific packages, custom image extensions, and FAQ |
| 🔧 **[Authoring LLM Tools (CN)](./atribot/LLMchat/tools/README.md)** | Local Function Calling directory conventions, `message_data` injection, sandbox tool specs, and live reloading |
| 🌐 **[Web Admin Panel API & Extension Guide (CN)](./atribot/web_panel/docs/api.md)** | Open HTTP / WebSocket protocol, authentication flow, curl examples, and extension authoring guide ([extension_guide.md](./atribot/web_panel/docs/extension_guide.md)) |

---
## 📂 Project Structure

```text
ATRI-main/
├─main.py                       # Project entry point
├─pyproject.toml                # Python project dependencies & build config
├─docker-compose.yml            # Docker Compose startup config
├─.env.docker.example           # Docker environment variables template
├─README.md / README.en.md      # Chinese / English documentation
├─requirements-*.txt            # Platform-specific dependency exports
├─tests/                        # 🧪 Unit & integration tests
├─assets/                       # ⚙️ Configuration files & examples
├─atribot/                      # Core code
│  ├─bot_framework.py           # Bot initialization & assembly entry point
│  ├─commands/                  # 💻 Group chat command implementations
│  │  ├─audio/                  # Audio & TTS commands
│  │  ├─bromidic/               # Image processing / token query & miscellaneous commands
│  │  ├─interior/               # Internal management & status commands
│  │  └─test/                   # Experimental / test commands
│  ├─common_utils/              # Shared utility modules
│  │  ├─cluster_utils.py        # Graph clustering & connected-component analysis
│  │  ├─http_client.py          # Async HTTP client (hot-rebuilds pool on network changes)
│  │  ├─json_utils.py           # JSON parsing, repair & serialization
│  │  ├─net_utils.py            # System DNS probing, proxy & TCP connectors
│  │  └─file/                   # File, image, audio/video & text utilities
│  ├─core/                      # Core framework architecture
│  │  ├─atri_config.py          # Config loader, auto-completion & on_change hot-reload
│  │  ├─config_schema.py        # Single source of truth for config defaults (ConfigSchema)
│  │  ├─logger.py               # Structured logging system
│  │  ├─service_container.py    # Singleton DIContainer & ServiceBase lifecycle
│  │  ├─time_trigger.py         # Scheduled task supervisor (delay / interval / cron)
│  │  ├─cache/                  # Context cache (ChatManager), lifecycle & async MessageStore
│  │  ├─command/                # Command parser, hot-reloader (CommandLoader) & 4-tier permissions
│  │  ├─db/                     # Async PostgreSQL connection pool & data access
│  │  ├─event_bus/              # Event bus (PostType + Rule priority dispatch)
│  │  ├─pipeline/               # Middleware pipeline (incl. group WhitelistMiddleware)
│  │  ├─platform/               # Multi-platform adapters (inbound.py pump / onebot / snowluma / qqbot)
│  │  └─type/                   # Core types (atriMessageEvent envelope / segments / LLM dicts)
│  ├─docs/                      # Deployment & topic guides (deploy.en.md / qqbot-adapter.md / ...)
│  ├─LLMchat/                   # 🧠 LLM chat & Agent orchestration
│  │  ├─chat.py                 # Group/private chat controller, step dispatch & fallback
│  │  ├─context_hygiene.py      # Tool-step sanitization & boundary user-turn merging
│  │  ├─emoji_system.py         # Local sticker/emoji management
│  │  ├─hooks.py                # LLM lifecycle hooks (BaseLLMHooks)
│  │  ├─initiative_chat.py      # Proactive group chat & keyword trigger decisions
│  │  ├─LLM_supervisor.py       # Streaming async-generator coordinator & tool loop (LLMCoordinator)
│  │  ├─media_context.py        # Model capability stripping & tool-media placeholder folding
│  │  ├─media_processor.py      # Multimodal-to-text recognition cache
│  │  ├─message_sender.py       # AI output formatting (LaTeX/stickers → CQ) & fallback delivery
│  │  ├─prepare_model_prompt.py # System & incremental prompt builder
│  │  ├─private_chat_trigger.py # Private chat whitelist & message aggregation window
│  │  ├─turn_manager.py         # Per-context turn serialization, soft preemption & send-gate
│  │  ├─token/                  # Token usage accounting (TokenManager)
│  │  ├─agent/                  # Sub-agent runner & message context models
│  │  ├─character_setting/      # Persona presets (19 built-in characters)
│  │  ├─MCP/                    # MCP client & unified tool execution engine
│  │  │  ├─mcp_tool_manager.py  # MCP server lifecycle & auto-reconnect queue
│  │  │  ├─tool_calls.py        # Tool registry, presets & deferred tool scoring
│  │  │  ├─tool_executor.py     # Batch execution engine (concurrency / semaphores / background)
│  │  │  └─tool_model.py        # FunctionTool & ToolSet models
│  │  ├─memory/                 # Two-tier memory & user profiles
│  │  │  ├─memory_system.py     # Memory facade
│  │  │  ├─memory_extractor.py  # Fact extraction & add/update/overwrite/skip merge decisions
│  │  │  ├─memory_retriever.py  # pgvector + pgroonga hybrid recall & RRF scoring
│  │  │  ├─memory_consolidator.py # Connected-graph clustering defragmentation & expiry cleanup
│  │  │  └─user_info_system.py  # Structured JSON user profile store
│  │  ├─model_api/              # OpenAI-compatible supplier clients & key-pool rotation
│  │  ├─RAG/                    # Vector store (vector_store.py / MemoryCategory) & reranking
│  │  ├─sandbox/                # Code sandbox backends (Docker / Local / E2B) & factory
│  │  ├─skills/                 # Agent Skills YAML validator, parser & prompt loader
│  │  └─tools/                  # Function calling toolset (21 built-in tools)
│  │     ├─sandbox_tools/       # 7 sandbox tools (Python, async Shell jobs, file I/O, media read)
│  │     ├─web_search/ & web_extract/       # Web search & content extraction
│  │     ├─memory_search/ & memory_storage/ # Long-term memory query & write
│  │     ├─get_user_info/ & get_stranger_info/ # Profile & user lookup
│  │     ├─send_image_message/ & send_speech_message/ & send_cloud_music/ # Media delivery
│  │     ├─set_group_ban/       # Group moderation
│  │     ├─schedule_self_trigger/ # Scheduled proactive thinking
│  │     ├─sub_agent/           # Isolated sub-agent delegation
│  │     ├─load_skill_prompt/   # Agent Skills loader
│  │     └─tool_search/         # On-demand deferred tool discovery
│  ├─plugins/                   # 🔌 Plugin system
│  │  ├─plugin.py               # Plugin base class (event / middleware decorators)
│  │  ├─manager.py / loader.py / runtime.py / registry.py # Plugin management, loading (hot-reload) & runtime mounting
│  │  ├─emoji_like/             # Message emoji mirror
│  │  ├─group_manager/          # Group management + AC-Automaton keyword replies + join approval
│  │  └─poke_reaction/          # Poke feedback
│  ├─log/                       # Runtime logs (daily rotation, 7 days)
│  └─web_panel/                 # 🖥️ Web admin panel (hot-pluggable extension architecture)
│     ├─app.py / server.py      # FastAPI app factory & uvicorn lifecycle
│     ├─core/                   # Unified response/errors, session auth, lockout, single WS stream, redaction, OpenAPI
│     ├─extensions/             # PanelExtension loader/registry/dispatcher/assets/plugin bridge
│     ├─builtin/                # Built-in extensions (dashboard / chat / config / memory / tools / ...)
│     ├─services/               # FastAPI-free shared business layer (e.g. chat_service)
│     ├─docs/                   # api.md (usage) & extension_guide.md (extension authoring)
│     ├─templates/              # Shell & API docs templates
│     └─static/{shell,sdk}/     # Frontend shell, SDK (api/router/stream) & <atri-*> component library
├─docker/                       # 🐳 Docker resources
│  ├─db/                        # Database init scripts (info.sql) & images
│  └─python/                    # Container image & runtime config bootstrap
├─document/                     # 🎨 Runtime resource directory
│  ├─audio/                     # Audio & TTS reference assets
│  ├─file/                      # Generic text / file resources
│  ├─img/                       # Image & sticker directory (emojis/)
│  ├─video/                     # Video assets
│  ├─work/                      # Local sandbox (local backend) default workspace
│  └─temp/                      # Temporary runtime files
```

---

## 🏗️ Architecture Design

### Message Flow Overview

```
OneBot v11 Backend (LuckyLillia / SnowLuma)  or  Official QQ Bot Gateway (qqbot)
      │  WebSocket / HTTP
      ▼
Platform Adapter (OneBotAdapter / QQBotAdapter)
  └─ InboundPump bounded decoupling pump (reader loop only enqueues; prevents echo-reply deadlocks)
      │
      ▼
MessageQueue (global message queue)
      │
      ▼
Pipeline (WhitelistMiddleware group filter + plugin middleware + ChatManager context injection)
      │
      ▼
EventBus (concurrent dispatch by PostType + Rule.order / priority)
      │
      ├──► Message storage listener (priority=101, MessageStore: immediate user/group upsert + batched messages)
      ├──► AtCommandRule route      (order=10, priority=10: @bot /cmd → CommandSystem, stops propagation)
      ├──► Plugin event handlers    (Plugin.on_message / on_notice / on_request, etc.)
      └──► Chat route               (priority=100: group initiativeChat / private privateChatTrigger → LLM turn manager)
```

Group chats are handled by `GroupChat` and private chats by `PrivateChat`. Command and chat routes are wired in `bot_framework._register_at_routes()`, while `WhitelistMiddleware` and `MessageStore` are attached in `_register_message_storage()` (storage at priority 101 runs ahead of chat routing at 100).

**Core Supporting Subsystems**:

| Module | Role |
|--------|------|
| `PlatformManager` | Multi-platform adapter manager (OneBot / SnowLuma / `qqbot` side-by-side), owns MessageQueue + Pipeline + EventBus, and auto-fetches bot login info |
| `atriConfig` & `ConfigSchema` | Typed config center: auto-populates defaults in memory, warns on unknown keys, and broadcasts `on_change` WebUI hot-reloads |
| `ChatTurnManager` | Serializes turns per context key with soft preemption, lossless incremental context inheritance, and an Epoch send-gate |
| `SandBox` & `ShellJobManager` | Docker / Local / E2B code sandboxes plus async background shell jobs with timeout promotion, disk logs, and debounced completion alerts |
| `PluginManager` & `CommandLoader` | Dynamic plugin & command loaders supporting live module hot-reload and `/reload` command rescanning |
| `TimeTriggerSupervisor` | Task scheduler supporting one-shot delays, fixed intervals, and Cron expressions |
| `MediaProcessor` & `MessageSender` | Multimodal-to-text recognition cache and AI output formatter (LaTeX/stickers → CQ images with plain-text fallback) |
| `PermissionsManagement` | 4-tier authorization (0 Blacklist → 1 User → 2 Admin → 3 Root) |
| `web_panel/` Web Admin Panel | Managed in-process FastAPI server (`127.0.0.1`, root path `/`) with hot-pluggable extensions for hot config editing, streaming Web chat, sandbox terminal, and authenticated OpenAPI docs |

---

### 🧠 LLM Orchestration & Turn Preemption

The core chat pipeline in `atribot/LLMchat/` centers on **async streaming generators, immediate per-step action dispatch, soft turn preemption, and resume-capable fallback**.

<div align="center">
  <a href="./atribot/docs/llm_mermaid_flow.svg">
    <img src="./atribot/docs/llm_mermaid_flow.svg" alt="ATRI-bot End-to-End Message Routing, Turn Preemption & Memory Flowchart" width="100%" />
  </a>
  <p><sub>💡 Click the diagram to open the lossless SVG vector view (message routing, ChatTurnManager soft preemption, LLMCoordinator streaming loop &amp; memory consolidation)</sub></p>
</div>

```
User Message (MessageEventEnvelope)
      │
      ▼
chat.py → ChatTurnManager.submit(context_key)   ← Serializes per user:<uid> or group:<gid> & soft-preempts active turn
      │
      ├─① Assemble Read-Only History + Incremental Turn (_build_increment_messages)
      │     ├─ Read-only shared history: persona / recent group window / user profile / memories / stickers / Skills / deferred catalog
      │     └─ If previous turn was preempted mid-request: losslessly merge inherited multimodal inputs & completed tool steps
      │
      ├─② LLMCoordinator.run() Async Generator Loop (supports streaming deltas)
      │     ├─ [Checkpoint A] Check preempt flag before issuing model request (exits early to save tokens)
      │     ├─ Emit StepSummary ──► chat.py immediately parses JSON actions & checks Epoch send-gate:
      │     │     ├─ "speak"   → MessageSender formats & delivers (LaTeX / stickers / segmented typing delay)
      │     │     ├─ "update"  → UserSystem updates user profile asynchronously
      │     │     └─ "silence" → Stay quiet
      │     ├─ If Function Calling present: execute batch via ToolCalls.executor.execute_batch()
      │     │     ├─ On tool_search → dynamically score & inject matching deferred tools into current ToolSet
      │     │     └─ Atomically append full batch of tool results to turn history
      │     └─ [Checkpoint B] Re-check preempt after full tool batch is recorded (never leaves orphan tool_calls)
      │
      └─③ Finalize & Commit (_finish_turn)
            ├─ Normal completion: verify send-gate → fold tool media Base64 (collapse_tool_media) → atomic commit to shared Context
            ├─ Over turn count or Token budget: asynchronously trigger summarize_context() compression
            └─ Preempted by new message (TurnPreempted): skip partial commit, sanitize tail & hand completed steps to next turn
```

**Key Engineering Highlights**:
- **Step-by-Step Action Dispatch**: Instead of staying silent until a multi-tool chain finishes, ATRI parses and dispatches `actions` JSON on every `StepSummary` right before tool execution (e.g., saying *"Let me run that script for you"* first, then executing `run_python_code`), falling back to a merged-forward message at the end only if zero valid JSON actions occurred across the entire run.
- **Soft Preemption & Lossless Inheritance**: When a follow-up message arrives for the same context, the running turn is given an 8-second grace period (`PREEMPT_GRACE_SECONDS`) to exit cleanly at Checkpoint A or B rather than being abruptly cancelled mid-tool. `sanitize_tool_messages(drop_partial_tail=True)` drops any incomplete tail while passing **raw multimodal inputs + completed tool call steps** straight into the next turn; meanwhile `ChatTurnManager.is_current(handle)` acts as an **Epoch send-gate** blocking stale turns from sending late messages.
- **Clean Stream Retry & Resume-on-Fallback**:
  - *Stream interruptions*: Mid-stream disconnects discard partial text and partial `tool_calls` and retry the step cleanly (up to 3 times) so broken prefixes never pollute context.
  - *Standby model continuation*: If retries are exhausted (`LLMSRequestFailed` with snapshot), `_request_model_with_fallback_` switches through `config.model.standby_model` **resuming right after already-completed tool steps**, while stripping or rebuilding multimodal inputs based on each standby model's `visual_sense` / `audio_sense` / `video_sense`.

---

### 💾 Memory System Design

Memory is split into a **short-term sliding context (`ChatManager`)** and **long-term hybrid vector memory (`MemorySystem` + PostgreSQL)**:

#### Short-Term Context: Dual-Threshold Token Budget & Multimodal Folding
- **Turn Count + Token Budget Compression**: Each group or user holds a `ChatContext` bounded by both turn limits (`ai_max_record` / `private_max_record`, `-1` for token-only) and token budgets (`max_context_tokens`, default 256k, reserving `max_output_tokens`, default 32k). Exceeding either threshold triggers `MemorySystem.summarize_context()` to compress older turns into a summary header.
- **Media Quotas & Tool-Media Folding**: Historical raw media is capped by `history_image_limit` / `history_audio_limit` / `history_video_limit` (excess items or non-multimodal models fall back to cached `MediaProcessor` text descriptions / placeholders). Media returned by tools (such as `read_multimodal_content`) is visible during the active turn and automatically folded into text placeholders by `collapse_tool_media()` when committed to shared history.

#### Long-Term Vector Memory: Merge-Decision Extraction & Hybrid Recall

Rather than blindly appending duplicate or contradictory facts, group memory extraction runs a **Recall Candidates → LLM Merge Decision → Batch Write/Update** pipeline (`extract_stored_group_message_advanced`):

```
Conversation / Group Message Window
      │
      ▼
① Initial LLM Fact Extraction (PURE_GROUP_FACT_RETRIEVAL_PROMPT / FACT_RETRIEVAL_PROMPT)
      │  Produces candidate items: per-user events + group_topic (with category / importance / credibility / timestamp)
      ▼
② Per-Item Hybrid Recall of Similar Existing Memories (MemoryRetriever.hybrid_recall, Top-5 candidates)
      │
      ▼
③ LLM Conflict & Merge Decision (GROUP_MEMORY_DECISION_PROMPT)
      ├─ "add"       → Brand-new fact; insert new memory row
      ├─ "update"    → Complements/extends an existing memory; merge text & weights
      ├─ "overwrite" → State changed / old fact outdated; replace target memory_id
      └─ "skip"      → Duplicate or low-value noise; discard
      │
      ▼
④ RAGManager.calculate_embedding() (1024-dim) ──► Batch insert / update in PostgreSQL atri_memory
```

**8 Memory Categories (`MemoryCategory`) & Half-Lives**:

| Category | Meaning | Half-life |
|----------|---------|-----------|
| `preference` | User preferences & habits | 90 days |
| `fact` | Objective factual memory (default) | 90 days |
| `experience` | Personal experiences & events | 60 days |
| `emotion` | Emotional states & attitudes | 30 days |
| `group_topic` | Recent group topics / memes | 7 days |
| `knowledge` | General knowledge entries | ~10 years |
| `domain` | Domain-specific expertise | ~10 years |
| `guideline` | Behavioral guidelines & rules | ~10 years |

**Hybrid Recall (`hybrid_recall`)**: A single CTE SQL query executes **pgvector HNSW cosine distance search** and **pgroonga full-text search** (Top-40 each), fuses rankings via RRF (Reciprocal Rank Fusion), and adds importance, logarithmic access-frequency boost, and category-specific exponential time decay (with optional `min_importance` / `min_credibility` filters):

```
Query Text
    │
    ├─ pgvector vector path     (HNSW cosine distance, Top-40 candidates)
    ├─ pgroonga full-text path  (multilingual full-text score, Top-40 candidates)
    │
    └─ RRF Rank Fusion
           + importance / 10.0     × importance weight
           + ln(1 + access_count)  × access frequency weight
           + EXP(-λ × age_days)    × time decay (λ derived from category half-life)
           │
           └─► Return Top-N relevant memories (optionally re-scored by Reranker)
```

**Scheduled Clustering Defragmentation (`MemoryConsolidator`)**:
Alongside write-time merge decisions, a 24-hour background maintenance task is registered automatically at startup (and exposed manually via `cleanup_expired_memories()` / `consolidate_memories()`):

```
24h Scheduled Maintenance / Manual Trigger
      │
      ├─① Expiry Sweep: purge stale group topics & low-weight fragments past their category half-life
      │
      └─② Connected-Graph Clustering (Cluster Utils)
             ├─ Query high-similarity pgvector edges to form same-user, same-category connected clusters
             └─ Sequentially merge conflicting/redundant fragments via LLM → update primary vector & max weights → batch-delete redundant nodes
```

**User Profiles (`UserSystem`)**: Stored separately from episodic memories, a structured JSON profile (preferred name, relationship, personality traits, recent topics, interaction style) is maintained per user, injected into system prompts, and updated live whenever the model emits an `"update"` decision.

---

## 🤝 Contributing

You are very welcome to contribute to this project! Whether it's reporting bugs, fixing code, or suggesting new features.
Let's make ATRI smarter and cuter together!
(Though it’s still quite rough at the moment.)

---
## 📄 License

This project is licensed under the **MIT License**.
See the [LICENSE](./LICENSE) file for details.

---<div align="center">
  
_私は、高性能ですから!_  
  
<img src="https://files.astrbot.app/watashiwa-koseino-desukara.gif" width="100"/>

❤️ ATRI-bot ❤️
</div>
