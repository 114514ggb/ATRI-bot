<img src="./assets/ATRI-bot.png" width = "400" height = "400" alt="ATRI-bot" align="right" />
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
> — *𝓐𝓣𝓡𝓘 -𝓜𝔂 𝓓𝓮𝓪𝓻 𝓜𝓸𝓶𝓮𝓷𝓽𝓼-*
>
项目Logo由[吖密](https://space.bilibili.com/1196260828)绘制  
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
<summary>📑 目录（点击展开）</summary>

- [📖 前言](#-前言)
- [✨ 项目核心功能](#-项目核心功能)
  - [🧠 深度 LLM 聊天集成](#-深度-llm-聊天集成)
  - [📦 多后端代码沙盒与后台终端任务](#-多后端代码沙盒与后台终端任务)
  - [💻 类 Unix 命令系统](#-类-unix-命令系统)
  - [🖥️ Web 管理面板](#-web-管理面板)
  - [🛠️ 其他实用功能](#-其他实用功能)
- [🚀 快速开始与部署指引](#-快速开始与部署指引)
  - [极简启动](#极简启动)
  - [📚 部署与专题文档导航](#-部署与专题文档导航)
- [📂 项目结构](#-项目结构)
- [🏗️ 架构设计](#-架构设计)
  - [整体消息流](#整体消息流)
  - [🧠 LLM 聊天调度与轮次抢占机制](#-llm-聊天调度与轮次抢占机制)
  - [💾 记忆系统设计](#-记忆系统设计)
- [🤝 参与贡献](#-参与贡献)
- [📄 开源协议](#-开源协议)

</details>

---

## 📖 前言

来自萌新到处学习(抄袭，不对是集百家之长✨)做出来私用的神秘项目
主要是**按照自己的需求**编写一个专到狭窄的学习性质的项目(专注于提供一个深度定制化的群聊机器人体验),发出来是用来交流学习的
你可以在里面了解到以下这些技术实践：

- **完整的 LLM 聊天与轮次调度全链路**：从提示词构建、流式生成逐步 Action 分发、Function Calling / MCP 工具编排，到同会话**轮次软抢占与增量上下文无损继承**
- **多后端沙盒与异步后台 Shell 任务**：支持 Docker / 本机 / E2B 沙盒，前台超时自动转后台、日志落盘与完成防抖通知
- **演进式两级记忆系统**：Token 预算触发的短期摘要压缩 + 多模态折叠，以及支持 `add/update/overwrite/skip` 冲突归并决策的 pgvector 长期记忆
- **混合检索（Hybrid RAG）**：向量检索（pgvector HNSW）+ 全文检索（pgroonga）双路召回，RRF 融合 + 时间半衰期衰减评分
- **依赖注入与插件化架构**：基于单例 `DIContainer` 的全异步服务生命周期管理，配合收发解耦（`InboundPump`）的多平台适配层与热重载插件/配置体系

项目结构清晰，核心链路注释详细，适合想了解「如何从零搭建一个高可用 LLM Agent Bot」的同学参考。

- [ATRI-bot官网:亚托莉.top](https://亚托莉.top/)

---

## ✨ 项目核心功能

一个支持 **OneBot v11**（推荐 LuckyLillia / SnowLuma）与 **QQ 官方机器人 API v2（`qqbot`）** 多平台接入的 QQ Bot，以群聊场景为核心深度定制，同时完整支持私聊对话。

### 🧠 深度 LLM 聊天集成

完全自主实现的 LLM 聊天全链路，从输入感知、轮次并发控制到输出决策全部可控：

- **全异步高并发与分场景模型**：回复流程全异步，支持多供应商 API Key 号池轮询，支持为**群聊与私聊分别指定模型**（`model.group_chat` / `model.private_chat`）。
- **流式逐步决策分发**：`LLMCoordinator.run()` 采用异步生成器架构，模型在多步工具循环的**每一轮结束（`StepSummary`）即可即时解析并分发**结构化 JSON 决策（`speak` 回复 / `update` 更新画像 / `silence` 静默），实现「边查工具边说话」的自然节奏，无需苦等整条工具链跑完。
- **轮次抢占与跨轮增量继承（Turn Preemption）**：用户在模型思考或调工具途中连发新消息时，`ChatTurnManager` 会在轮次边界**软抢占**旧轮次（不浪费后续请求 Token、不打断正在写入的工具 step），并将已完成步骤与多模态内容**原样继承**到新轮次一并回答，同时由 Epoch 发送门杜绝旧轮次迟发过期回复。
- **丰富的工具扩展生态（内置 21 个工具 + MCP + Skills）**：
  - 原生内置 **21 个工具**：涵盖网页搜索与正文提取、长期记忆读写、用户信息查询、**7 个沙盒代码与终端工具**、图片/TTS 语音/网易云音乐发送、群禁言、**子代理（`sub_agent`）**、**定时自触发（`schedule_self_trigger`）**、Skills 加载以及 **`tool_search` 按需工具发现**。
  - 支持 **deferred 延迟工具发现**：在 `config.tool_presets` 中将低频工具划入 `deferred` 组，不占用初始上下文 Token，由模型通过 `tool_search` 动态检索并在当轮即时激活。
  - 原生集成 **MCP (Model Context Protocol)**（支持 `stdio`、`SSE` 与 `streamable_http`，具备后台重连机制）以及 **Agent Skills** 模块化提示词。
- **两级演进式记忆系统**：
  - *短期*：每个群 / 用户维护独立的滑动上下文，按**对话轮数 + Token 保守预算**双阈值自动触发 LLM 压缩摘要；历史多模态数量受控，且工具产出的图片/音视频在写回历史时**自动折叠为文本占位**，避免 Base64 撑爆上下文。
  - *长期*：对话提取事件时先检索相似旧记忆，由 LLM 做出 **`add` / `update` / `overwrite` / `skip` 归并决策**；召回采用 **pgvector 向量 + pgroonga 全文双路 RRF 融合 + 重要度/频次/分类半衰期衰减**，并由后台 24h 定时聚类任务持续合并去重、清扫过期碎片。
- **用户画像**：为每位用户维护称呼、关系、性格、近期话题、偏好等 JSON 画像文档，嵌入对话上下文并随交流动态演进。
- **断点续写式高可用降级**：流式中断自动丢弃半截脏输出整步重试；主模型不可用时按 `standby_model` 列表回退，**自动继承前序已完成的工具步骤续写**，并根据备用模型的视觉/音频/视频能力自适应裁剪或重建多模态片段。
- **公式图片化与拟人交互**：
  - 回复中的 LaTeX 公式（`$...$`、`$$...$$`、`\(...\)`、`\[...\]`）自动渲染为图片发送。
  - 自然穿插本地表情包、模拟打字节奏分段发送；支持关键词（`initiative_chat_keyword_trigger` 热更新）与白名单群主动插话、19 套内置人设切换。

### 📦 多后端代码沙盒与后台终端任务

为 AI 配备了完整的工作区与代码执行能力（统一由 `sandbox_tools` 驱动 7 个工具，描述按「后端 × 操作系统 × Shell」动态适配）：

- **三种沙盒后端**：默认 **`docker`** 隔离沙盒（预装科学计算栈、`ffmpeg` 与中文字体）、免容器的 **`local`（`none`）** 本机直执行后端，以及 **`e2b`** 云端沙盒。
- **异步后台 Shell 任务（`ShellJobManager`）**：`run_command` 支持立即后台运行或**前台等待超时自动转入后台（不强杀进程）**，返回 `shell_id` 并持续落盘日志；模型可随时用 `check_command` 查看尾部输出、`kill_command` 终止进程树，任务结束时经防抖合并自动通知会话。
- **多模态与文件互通**：支持将聊天文件送入沙盒（`add_file`）、将沙盒生成的图表/产物发回聊天（`send_file`），以及让多模态模型直接读取工作区内的图片/音视频（`read_multimodal_content`）。

### 💻 类 Unix 命令系统

在群里 `@bot` 后以 `/` 开头即可触发（例如 `@atri-bot /help --list`，需使用 QQ 的真实 @）：

- **装饰器声明与自动 `--help`**：支持位置参数、`-o/--opt` 选项与布尔 Flag，内置类型转换与枚举校验，自动生成帮助文档。
- **四级权限与热重载**：黑名单(0) / 普通用户(1) / 管理员(2) / Root(3) 四级鉴权；支持 `/reload` 在线清空模块缓存并重扫热重载全部命令。

### 🖥️ Web 管理面板

Bot 启动时以同进程受控后台任务拉起 FastAPI Web 管理面板（根路径 `/`，兼容 `/admin/` 自动跳转，异常不波及主服务）：

- **可视化运维与热更新**：在线编辑 `config.json` / 供应商 / MCP 配置（保存自动 `.bak` 备份与一键回滚，修改模型、白名单、工具预设、关键词、Token 预算等**保存即热生效**）、数据库浏览与 SQL 控制台、记忆检索管理、人设切换、实时日志流，以及**浏览器内直连沙盒的 WebSocket 交互终端**，完整适配移动端。
- **Web 多会话在线聊天**：在浏览器内直接与 Bot 对话，支持多会话管理、推理与工具调用流式展示、附件上传及专属 `webui` 工具预设。
- **可热插拔扩展架构 + OpenAPI**：所有内置功能（`dashboard` / `chat` / `config` / `memory` 等）以与第三方扩展完全一致的结构热加载，单个扩展失败不影响外壳；单条 WebSocket `/api/v1/stream` 统一订阅实时主题；内置受鉴权的 OpenAPI 文档页（`/api/v1/docs`）与同源组件库（`#/ui-gallery`）。
- **会话令牌与防爆破**：主令牌仅在登录时换取固定有效期的内存会话令牌（默认 4h，到期自动登出，改密即刻吊销全量会话）；连续 3 次登录失败触发全局指数退避锁定（10 分钟起翻倍至 24 小时）。

### 🛠️ 其他实用功能

- **插件系统**：`atribot/plugins/` 启动自动扫描挂载，支持 `@Plugin.on_message / on_notice / on_request` 事件订阅与主管道中间件，支持 `PluginManager.reload_plugin` 显式热重载。
- **收发解耦防死锁**：平台连接层内置有界 `InboundPump`，网络读取循环只做同步投递、绝不阻塞等待业务，彻底根治单连接下长耗时业务与 OneBot `echo` 回包互锁超时。
- **子 Agent 与定时自触发**：`sub_agent` 支持将复杂调研/多步任务委派给独立上下文子代理；`schedule_self_trigger` 支持延迟或定时唤醒 Bot 主动发起新思考。
- **群管与趣味互动**：基于 **AC 自动机** 的毫秒级海量关键词匹配、入群/退群提醒、加群审批、消息贴表情镜像以及被戳反戳互动。

---

## 🚀 快速开始与部署指引

- **硬性前置**：**Python `>=3.14`**（若采用宿主机运行）、**PostgreSQL 16+**（需安装服务端扩展 `pgvector` 与 `pgroonga`）、可用模型 API，以及一个聊天协议前端（推荐 **LuckyLillia**，或直连 QQ 官方机器人 `qqbot`）。
- **平台建议**：官方支持 **Linux** 与 **Windows**。由于 Windows 原生安装两个 PostgreSQL 扩展较为繁琐，**强烈推荐直接使用 Docker Compose**（数据库与扩展开箱即用），或采用「Docker 仅跑数据库 + 宿主机 `uv` 跑 Bot」的组合方案。

### 极简启动

**方式 A：Docker Compose 一键部署（推荐）**

```bash
# 1. 准备配置文件与环境变量（按需填入模型 API Key、平台连接与面板高强度口令）
cp "assets/config copy.json" assets/config.json
cp "assets/supplier_config copy.json" assets/supplier_config.json
cp .env.docker.example .env

# 2. （可选）若启用默认 Docker 代码沙盒，先构建一次沙盒镜像
docker build -t atri-sandbox:latest -f atribot/LLMchat/sandbox/Dockerfile .

# 3. 启动 PostgreSQL(含 pgvector + pgroonga) 与 ATRI-bot
docker compose up -d --build
# 管理面板默认地址（仅绑定本机）：http://localhost:5308/
```

**方式 B：本地 `uv` 运行（推荐开发调试，数据库可复用 `docker compose up -d db`）**

```bash
# 必须在项目根目录下执行（Python >= 3.14）
uv sync
uv run main.py

# 运行测试套件
uv run python -m pytest tests/ -q
```

### 📚 部署与专题文档导航

完整的协议端对接、数据库建表、环境变量表、跨容器/WSL 路径映射与排障说明已独立成册，请按需查阅：

| 文档 | 适用场景与内容概要 |
|------|-------------------|
| 📘 **[完整部署与运行指南](./atribot/docs/deploy.md)**（[English](./atribot/docs/deploy.en.md)） | **主部署文档**：部署选型对比、LuckyLillia 对接、PostgreSQL 扩展与建库、Embedding/TTS/沙盒准备、Docker Compose 详解与 `path_mapping` 排障 |
| 🪟 **[Windows 部署指南](./atribot/docs/windows-deploy.md)** | Windows 三种运行路径对比、原生编译/安装 `pgvector` 与 `pgroonga`、「Docker 数据库 + 原生 Windows Bot」最佳实践 |
| ⚙️ **[配置文件详细说明](./assets/如何配置配置文件.md)** | `config.json` 与 `supplier_config.json` 全字段字典、缺省字段自动补全规则、WebUI 免重启热更新范围 |
| 🤖 **[QQ 官方机器人适配器（qqbot）](./atribot/docs/qqbot-adapter.md)** | 免第三方协议端直连 QQ 开放平台 API v2 的申请、配置、OpenID 映射与平台能力差异说明 |
| 🐳 **[代码沙盒 Dockerfile 教程](./atribot/docs/沙盒Dockerfile教程.md)** | `atri-sandbox` 镜像构建、预装科学计算库说明、自定义软件包扩展与常见问题 |
| 🔧 **[LLM 工具编写指南](./atribot/LLMchat/tools/README.md)** | 本地 Function Calling 工具目录约定、`message_data` 上下文注入、沙盒工具规范与热重载 |
| 🌐 **[Web 管理面板 API 与扩展指南](./atribot/web_panel/docs/api.md)** | 开放 HTTP / WebSocket 协议、登录与会话机制、curl 调用示例与扩展开发指南（[extension_guide.md](./atribot/web_panel/docs/extension_guide.md)） |

---
## 📂 项目结构

```text
ATRI-main/
├─main.py                       # 项目入口
├─pyproject.toml                # Python 项目依赖与构建配置
├─docker-compose.yml            # Docker Compose 启动配置
├─.env.docker.example           # Docker 环境变量示例
├─README.md / README.en.md      # 中英文说明文档
├─requirements-*.txt            # 各平台依赖导出文件
├─tests/                        # 🧪 单元测试与集成测试
├─assets/                       # ⚙️ 配置文件与示例
├─atribot/                      # 核心代码
│  ├─bot_framework.py           # Bot 初始化与服务装配入口
│  ├─commands/                  # 💻 群聊命令实现
│  │  ├─audio/                  # 音频与 TTS 相关命令
│  │  ├─bromidic/               # 图片处理 / Token 查询等杂项功能命令
│  │  ├─interior/               # 内部管理与状态查询命令
│  │  └─test/                   # 实验性 / 测试命令
│  ├─common_utils/              # 通用工具函数
│  │  ├─cluster_utils.py        # 图聚类与连通分量分析
│  │  ├─db_format.py            # 数据库格式化
│  │  ├─http_client.py          # 异步 HTTP 客户端（支持 network 热重建连接池）
│  │  ├─json_utils.py           # JSON 处理、容错修复与序列化
│  │  ├─message_utils.py        # 消息段与富文本处理工具
│  │  ├─music.py                # 音乐分享工具
│  │  ├─net_utils.py            # 网络出口、系统 DNS 自检与代理连接器
│  │  ├─request_header.py       # HTTP 请求头配置
│  │  ├─similarity.py           # 文本相似度计算
│  │  ├─text_sanitize.py        # 文本清洗与安全过滤
│  │  ├─timer.py                # 计时与限频工具
│  │  ├─validation.py           # 参数验证工具
│  │  └─file/                   # 文件、图片、音视频与文本处理
│  ├─core/                      # 核心架构
│  │  ├─atri_config.py          # 配置加载、自动补全与 on_change 热更新通知
│  │  ├─config_schema.py        # 配置 Schema 与默认值唯一来源 (ConfigSchema)
│  │  ├─logger.py               # 日志系统
│  │  ├─service_container.py    # 依赖注入容器 (DIContainer) 与 ServiceBase 生命周期
│  │  ├─time_trigger.py         # 定时任务调度器 (延迟 / 间隔 / Cron)
│  │  ├─cache/                  # 上下文缓存 (ChatManager)、生命周期与异步消息落库 (MessageStore)
│  │  ├─command/                # 命令解析系统、模块热重载 (CommandLoader) 与四级权限管理
│  │  ├─db/                     # PostgreSQL 异步连接池与数据访问
│  │  ├─event_bus/              # 事件总线（按 PostType + Rule 优先级分发监听器）
│  │  ├─pipeline/               # 中间件管道（含群白名单 WhitelistMiddleware）
│  │  ├─platform/               # 多平台适配层（inbound.py 收发解耦泵 / onebot / snowluma / qqbot）
│  │  └─type/                   # 核心类型定义（atriMessageEvent 信封 / 消息段 / LLM 消息字典）
│  ├─docs/                      # 部署指南、专题文档与架构笔记 (deploy.md / qqbot-adapter.md 等)
│  ├─LLMchat/                   # 🧠 LLM 聊天与 Agent 能力
│  │  ├─chat.py                 # 群聊/私聊对话主控、按步 Action 分发与备用模型回退
│  │  ├─context_hygiene.py      # 工具消息完整性清洗与跨轮边界 user 合并
│  │  ├─emoji_system.py         # 表情包管理与自然发送
│  │  ├─hooks.py                # LLM 生成生命周期钩子 (BaseLLMHooks)
│  │  ├─initiative_chat.py      # 主动融入群聊话题与关键词触发决策
│  │  ├─LLM_supervisor.py       # LLM 异步生成器流式调度与工具循环 (LLMCoordinator)
│  │  ├─media_context.py        # 模型多模态能力裁剪与工具媒体结果自动折叠
│  │  ├─media_processor.py      # 多模态消息转文本缓存
│  │  ├─message_sender.py       # AI 输出格式化（LaTeX/表情→图片 CQ）与降级发送
│  │  ├─prepare_model_prompt.py # 提示词构建与组装
│  │  ├─private_chat_trigger.py # 私聊触发白名单与消息聚合窗口
│  │  ├─turn_manager.py         # 聊天轮次串行化、软抢占与发送门 (ChatTurnManager)
│  │  ├─token/                  # Token 用量统计与持久化 (TokenManager)
│  │  ├─agent/                  # 子 Agent 运行器与消息上下文模型
│  │  ├─character_setting/      # 人设预设
│  │  ├─MCP/                    # MCP 协议客户端与统一工具执行引擎
│  │  │  ├─mcp_tool_manager.py  # MCP 服务连接、队列控制与断线重连
│  │  │  ├─tool_calls.py        # 本地/动态工具注册表、预设与 deferred 评分激活
│  │  │  ├─tool_executor.py     # 统一批量工具执行引擎（并发 / 信号量 / 后台）
│  │  │  └─tool_model.py        # 工具与 ToolSet 数据模型
│  │  ├─memory/                 # 记忆系统
│  │  │  ├─memory_system.py     # 记忆系统门面
│  │  │  ├─memory_extractor.py  # LLM 记忆提取与 add/update/overwrite/skip 归并决策
│  │  │  ├─memory_retriever.py  # pgvector + pgroonga 混合检索与 RRF 评分
│  │  │  ├─memory_consolidator.py # 连通图聚类合并去重与定时过期清理
│  │  │  ├─user_info_system.py  # 用户画像系统
│  │  │  └─prompts.py           # 记忆提示词模板
│  │  ├─model_api/              # OpenAI 兼容模型供应商接口与号池连接管理
│  │  ├─RAG/                    # 向量存储 (vector_store.py / MemoryCategory) 与重排
│  │  ├─sandbox/                # 代码沙盒多后端 (Docker / Local / E2B) 与工厂
│  │  ├─skills/                 # Agent Skills 解析、校验与按需加载
│  │  └─tools/                  # 本地 Function Calling 工具集（共 21 个内置工具）
│  │     ├─sandbox_tools/       # 沙盒 7 工具（Python/Shell 后台任务/文件收发/多模态读取）
│  │     ├─web_search/ & web_extract/       # 网页搜索与正文提取
│  │     ├─memory_search/ & memory_storage/ # 长期记忆检索与写入
│  │     ├─get_user_info/ & get_stranger_info/ # 画像与陌生人资料查询
│  │     ├─send_image_message/ & send_speech_message/ & send_cloud_music/ # 媒体发送
│  │     ├─set_group_ban/       # 群禁言管理
│  │     ├─schedule_self_trigger/ # 定时自触发思考
│  │     ├─sub_agent/           # 独立上下文子代理委派
│  │     ├─load_skill_prompt/   # Agent Skills 提示词加载
│  │     └─tool_search/         # deferred 延迟工具动态搜索与激活
│  ├─plugins/                   # 🔌 插件系统
│  │  ├─plugin.py               # Plugin 基类（事件 / 中间件装饰器）
│  │  ├─manager.py / loader.py / runtime.py / registry.py # 插件管理、加载（热重载）与运行时挂载
│  │  ├─emoji_like/             # 消息贴表情镜像
│  │  ├─group_manager/          # 群管理 + AC 自动机关键词回复 + 加群审批
│  │  └─poke_reaction/          # 戳一戳反馈
│  ├─log/                       # 运行时日志（每日轮转，保留 7 天）
│  └─web_panel/                 # 🖥️ Web 管理面板（热插拔扩展架构）
│     ├─app.py / server.py      # FastAPI 应用工厂与 uvicorn 启停
│     ├─core/                   # 统一响应/错误、会话鉴权、锁定、单一 WS 流、日志脱敏、OpenAPI
│     ├─extensions/             # PanelExtension 加载器/注册表/分发器/静态资源/插件桥接
│     ├─builtin/                # 内置扩展（dashboard / chat / config / memory / tools / ...）
│     ├─services/               # 无 FastAPI 依赖的共享业务层（如 chat_service）
│     ├─docs/                   # api.md（调用说明）与 extension_guide.md（扩展开发指南）
│     ├─templates/              # 外壳与 API 文档页面
│     └─static/{shell,sdk}/     # 前端外壳、SDK（api/router/stream）与 <atri-*> 组件库
├─docker/                       # 🐳 Docker 相关资源
│  ├─db/                        # 数据库初始化脚本 (info.sql) 与扩展镜像
│  └─python/                    # 应用容器构建与运行时配置生成脚本
├─document/                     # 🎨 运行时资源目录
│  ├─audio/                     # 音频与 TTS 参考素材
│  ├─file/                      # 通用文本 / 文件资源
│  ├─img/                       # 图片与表情包资源 (emojis/)
│  ├─video/                     # 视频资源
│  ├─work/                      # 本机沙盒（local 后端）默认工作区
│  └─temp/                      # 临时运行文件
```

---

## 🏗️ 架构设计

### 整体消息流

```
OneBot v11 协议端 (LuckyLillia / SnowLuma)  或  QQ 官方机器人网关 (qqbot)
      │  WebSocket / HTTP
      ▼
平台适配器 (OneBotAdapter / QQBotAdapter)
  └─ InboundPump 有界收发解耦泵 (读循环仅同步投递，防 echo 回包与长耗时业务死锁)
      │
      ▼
MessageQueue (全局消息队列)
      │
      ▼
Pipeline (WhitelistMiddleware 群白名单过滤 + 插件中间件 + ChatManager 上下文注入)
      │
      ▼
EventBus (按 PostType + Rule.order / priority 并发分发)
      │
      ├──► 消息存储监听          (priority=101，MessageStore：用户/群首见即写 + 消息有界批量落库)
      ├──► AtCommandRule 路由    (order=10, priority=10：@bot /cmd → CommandSystem，处理后阻断传播)
      ├──► 插件事件处理器        (Plugin.on_message / on_notice / on_request 等)
      └──► 聊天路由              (priority=100：群聊 initiativeChat / 私聊 privateChatTrigger → LLM 轮次调度)
```

群聊由 `GroupChat` 处理，私聊由 `PrivateChat` 处理；命令与聊天两条路由在 `bot_framework._register_at_routes()` 注册，白名单中间件与消息存储由 `_register_message_storage()` 接线（存储监听优先级 101 先于聊天路由 100 执行），插件处理器由 `PluginManager` 在启动时自动扫描并挂载。

**支撑系统**：除了消息主干，项目还包含以下核心支撑模块——

| 模块 | 说明 |
|------|------|
| `PlatformManager` | 多平台适配器管理器（支持 OneBot / SnowLuma / QQ 官方 `qqbot` 并存），持有 MessageQueue + Pipeline + EventBus，并在连接后自动获取 Bot 登录信息 |
| `atriConfig` & `ConfigSchema` | 类型化配置中心：启动时按 `ConfigSchema` 内存自动补全缺省键、检测未知拼写错误，并通过 `on_change` 驱动多模块 WebUI 热更新 |
| `ChatTurnManager` | 按会话上下文 key 串行化 LLM 轮次，提供新消息软抢占、增量上下文跨轮继承与 Epoch 发送门 |
| `SandBox` & `ShellJobManager` | Docker / Local / E2B 多后端代码沙盒，以及支持前台超时自动转后台、日志落盘与完成防抖通知的异步终端任务管理器 |
| `PluginManager` & `CommandLoader` | 插件与命令动态加载器，分别支持按模块热重载插件与 `/reload` 一键热重载全部群聊命令 |
| `TimeTriggerSupervisor` | 定时任务调度器，支持一次性延迟任务、固定间隔循环和 Cron 表达式 |
| `MediaProcessor` & `MessageSender` | 多模态输入转文本缓存，以及 AI 输出专用格式化（LaTeX 公式/表情标签→图片 CQ、失败自动降级纯文本） |
| `PermissionsManagement` | 四级权限校验（0 黑名单 → 1 普通用户 → 2 管理员 → 3 Root） |
| `web_panel/` Web 管理面板 | 同进程受控后台任务（默认绑定 `127.0.0.1`，根路径 `/`），热插拔扩展架构，提供配置热编辑、在线流式聊天、沙盒终端与受鉴权 OpenAPI 文档等能力 |

---

### 🧠 LLM 聊天调度与轮次抢占机制

LLM 聊天的核心链路位于 `atribot/LLMchat/`，围绕**异步流式生成器、按步即时分发、同会话软抢占与无损断点回退**构建。

<div align="center">
  <a href="./atribot/docs/llm_mermaid_flow.svg">
    <img src="./atribot/docs/llm_mermaid_flow.svg" alt="ATRI-bot 消息接入、LLM 轮次调度与记忆总结全景流程图" width="100%" />
  </a>
  <p><sub>💡 点击图片可查看无损矢量大图（涵盖消息管线分发、ChatTurnManager 软抢占、LLMCoordinator 流式循环与长期记忆沉淀）</sub></p>
</div>

```
用户消息 (MessageEventEnvelope)
      │
      ▼
chat.py → ChatTurnManager.submit(context_key)   ← 按 user:<uid> 或 group:<gid> 串行化并软抢占旧轮次
      │
      ├─① 构建只读历史 + 增量提示 (_build_increment_messages)
      │     ├─ 共享历史只读拼装：人设 / 群聊近期窗口 / 用户画像 / 近期记忆 / 表情包 / Skills / deferred 工具目录
      │     └─ 若上一轮在请求中被抢占：原样合并上一轮保留的多模态输入与已完成工具步骤 (merge_boundary_user_turns)
      │
      ├─② LLMCoordinator.run() 异步生成器循环 (支持 stream 流式增量)
      │     ├─ [检查点 A] 发起模型请求前校验 preempt 标志（被抢占则立即退出，节省 Token）
      │     ├─ 产出该步 StepSummary ──► chat.py 即时解析 JSON actions 并校验 Epoch 发送门：
      │     │     ├─ "speak"   → MessageSender 格式化（公式/表情/分段延迟发送）
      │     │     ├─ "update"  → UserSystem 异步更新用户画像
      │     │     └─ "silence" → 保持静默
      │     ├─ 若含 Function Calling：经 ToolCalls.executor.execute_batch() 批量执行工具
      │     │     ├─ 命中 tool_search → 动态评分并将匹配的 deferred 工具注入本轮 ToolSet
      │     │     └─ 整批结果原子写入本轮消息历史
      │     └─ [检查点 B] 工具整批写完后再次校验 preempt（保证绝不留下缺 tool 结果的半截 step）
      │
      └─③ 收尾提交 (_finish_turn)
            ├─ 若正常完成：发送门复核 → 折叠工具结果中的多模态 Base64 (collapse_tool_media) → 原子写回共享 Context
            ├─ 若超轮数或超 Token 预算：异步触发 summarize_context() 摘要压缩
            └─ 若被新消息抢占 (TurnPreempted)：不写回半成品，清洗尾部后将完整已完成步骤移交下一轮
```

**关键设计细节**：
- **逐步即时分发（Step-by-Step Action Dispatch）**：传统 Agent 往往要等所有工具循环彻底结束才一次性回复；ATRI 在每一轮模型输出结束产出 `StepSummary` 时（工具执行前）就立即解析并执行该步的 `actions` JSON（如先回一句「我帮你查一下」再跑沙盒或搜索），收尾时不再重复补发，仅在整轮无任何有效 JSON action 时以合并转发兜底。
- **软抢占与跨轮无损继承（Turn Preemption）**：同一会话有新消息到达时，旧轮次不会在工具写半截时被粗暴 `cancel()`（留有 8 秒宽限期 `PREEMPT_GRACE_SECONDS` 等待其在上述两个安全检查点退出）。`sanitize_tool_messages(drop_partial_tail=True)` 会剔除未配对的残缺尾步，而将旧轮次**原始多模态输入 + 已执行完的工具调用结果**原样传递给新轮次，新旧问题一次合流作答；同时 `ChatTurnManager.is_current(handle)` 作为**发送门**拦截旧轮次的任何迟到输出。
- **干净中断重试与续写式备用模型降级**：
  - *流式中断*：网络抖动导致流式半截断开时，**直接丢弃半截正文与半截 tool_calls** 整步重试（最多 3 次），防止半截脏文本污染临时上下文。
  - *备用模型接力*：主模型重试耗尽抛出携带快照的 `LLMSRequestFailed` 后，`_request_model_with_fallback_` 按 `config.model.standby_model` 依次切换备用模型，**直接从已完成的工具步骤之后继续推理**（无需重跑已成功的工具），并按目标备用模型的 `visual_sense` / `audio_sense` / `video_sense` 自动剥离或重建多模态输入。

---

### 💾 记忆系统设计

记忆系统由**短期滑动上下文（`ChatManager`）**与**长期混合向量记忆（`MemorySystem` + PostgreSQL）**协同组成：

#### 短期上下文：双阈值预算压缩与多模态治理
- **轮数 + Token 预算双控**：每个群或用户维护独立的 `ChatContext`。除传统的对话轮数上限（`ai_max_record` / `private_max_record`，设为 `-1` 可仅按 Token 控制）外，每次对话还会核算 `max_context_tokens`（默认 256k）与预留 `max_output_tokens`（默认 32k）预算，超限时自动调用 `MemorySystem.summarize_context()` 将早期对话压缩为摘要并衔接在上下文头部。
- **多模态配额与工具媒体折叠**：历史上下文按 `history_image_limit` / `history_audio_limit` / `history_video_limit` 控制携带的真实媒体数量（超出部分或遇非多模态模型时自动降级为 `MediaProcessor` 识别文本缓存 / 占位符）；工具（如 `read_multimodal_content`）返回的图像/音视频仅在当轮推理可见，落入共享历史时由 `collapse_tool_media()` 自动折叠为文字占位符，杜绝 Base64 撑爆上下文与数据库。

#### 长期向量记忆：归并决策提取与双路混合召回

对话积累或群聊话题触发后，并非简单「只增不改」地盲目堆砌向量，而是经过**检索对比 → LLM 归并决策 → 批量写库**的闭环（`extract_stored_group_message_advanced`）：

```
群聊/私聊消息片段
      │
      ▼
① LLM 初步事实提炼 (PURE_GROUP_FACT_RETRIEVAL_PROMPT / FACT_RETRIEVAL_PROMPT)
      │  输出候选条目：per-user 事件 + group_topic 群话题（含 category / importance / credibility / 发生时间）
      ▼
② 逐条混合检索相似旧记忆 (MemoryRetriever.hybrid_recall, Top-5 候选)
      │
      ▼
③ LLM 归并冲突决策 (GROUP_MEMORY_DECISION_PROMPT)
      ├─ "add"       → 全新事实，新增记忆节点
      ├─ "update"    → 与旧记忆连续或互补，融合扩展原记忆文本与权重
      ├─ "overwrite" → 状态已变更/旧信息过时，覆写目标 memory_id
      └─ "skip"      → 完全重复或无价值噪音，直接丢弃
      │
      ▼
④ RAGManager.calculate_embedding() (1024 维向量化) ──► PostgreSQL atri_memory 批量插入 / 更新
```

**8 种记忆分类（`MemoryCategory`）与差异化时间半衰期**：

| 分类 | 含义 | 时间半衰期 |
|------|------|-----------|
| `preference` | 用户偏好与习惯 | 90 天 |
| `fact` | 客观事实性记忆（默认） | 90 天 |
| `experience` | 个人经历与事件 | 60 天 |
| `emotion` | 情感状态与态度记忆 | 30 天 |
| `group_topic` | 群聊近期话题 / 群体梗 | 7 天 |
| `knowledge` | 通用知识库条目 | ~10 年 |
| `domain` | 领域专业知识 | ~10 年 |
| `guideline` | 行为准则与规范知识 | ~10 年 |

**混合召回（`hybrid_recall`）**：单条 CTE SQL 同时执行 **pgvector HNSW 余弦距离检索**与 **pgroonga 全文检索**各取 Top-40，经 RRF（Reciprocal Rank Fusion）融合后，叠加重要度、访问频次对数增益与分类差异化指数时间衰减（并支持按 `min_importance` / `min_credibility` 质量过滤）：

```
查询文本
    │
    ├─ pgvector 向量路     (HNSW 余弦距离，Top-40 候选)
    ├─ pgroonga 全文路     (多语种全文评分，Top-40 候选)
    │
    └─ RRF 排名融合
           + importance / 10.0     × 重要度权重
           + ln(1 + access_count)  × 访问热度权重
           + EXP(-λ × age_days)    × 时间衰减 (λ 由 category 半衰期决定)
           │
           └─► 返回 Top-N 高相关记忆（可选经 Reranker 重排序）
```

**后台定时聚类整理（`MemoryConsolidator`）**：
除写入时的实时归并决策外，系统启动时自动注册 24 小时周期维护任务（亦可通过门面手动调用 `cleanup_expired_memories()` / `consolidate_memories()`）：

```
24h 定时维护 / 手动触发
      │
      ├─① 过期清扫：按各分类半衰期与重要度阈值清理失去时效的陈旧群话题与碎片记忆
      │
      └─② 连通图聚类合并 (Cluster Utils)
             ├─ 基于 pgvector 检索高相似度记忆边，构建同类同用户连通分量簇 (Cluster)
             └─ 顺序安全交由 LLM 合并冲突与冗余描述 → 更新主节点向量并继承最高权重 → 批量删除冗余碎片
```

**用户画像（`UserSystem`）**：独立于事件记忆，为每位用户维护结构化 JSON 画像（称呼、关系定位、性格特征、近期关注话题、交互偏好等），嵌入每次对话系统提示词，并支持模型在对话中通过 `"update"` 决策实时演进。

---

## 🤝 参与贡献

欢迎提交 Issue、PR，或者直接提出改进建议。
无论是修 Bug、补文档、优化架构，还是扩展新能力，都非常欢迎。

## 📄 开源协议

本项目遵循 **MIT License** 协议。
详情请参阅 [LICENSE](./LICENSE) 文件。

---

<div align="center">
  
_私は、高性能ですから!_  
  
<img src="https://files.astrbot.app/watashiwa-koseino-desukara.gif" width="100"/>

❤️ ATRI-bot ❤️
</div>
