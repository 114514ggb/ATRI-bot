"""配置段的 schema 定义（类型 + 默认值）

本模块的 dataclass 字段是配置默认值的唯一来源：`atri_config.CONFIG_DEFAULTS` 由
`ConfigSchema` 的字段自动生成，运行期再按它把缺失的段/键补进 `ConfigObject`（dict 子类）。
因此这里同时承担 IDE 补全/类型检查（`config.model.connect.supplier`）与默认值定义。

新增配置项：在对应 dataclass 上加字段（默认值写在这里），再给 `atriConfig` 补类型注解。
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Union


class FreeForm(dict):
    """自由形态默认值：允许任意子键，未知键检查跳过，键值原样透传给下游"""


WhitelistIds = List[Union[int, str]]
"""白名单条目：QQ 号为整数，QQ 官方机器人可直接写 openid 字符串"""


@dataclass(slots=True)
class ModelEndpointConfig:
    """模型端点：供应商 + 模型名"""

    supplier: str = ""
    """供应商名（supplier_config.json 中的 ``name``）"""
    model_name: str = ""
    """模型名（供应商 ``models`` 的 key）"""


@dataclass(slots=True)
class ModelConnectConfig(ModelEndpointConfig):
    """主聊天模型端点"""

    user_global_context: bool = True
    """群聊内每人使用独立上下文；False 表示全群共享"""


@dataclass(slots=True)
class ModelMemoryConfig:
    """记忆系统使用的小模型"""

    summarize_model: ModelEndpointConfig = field(default_factory=ModelEndpointConfig)
    """记忆摘要模型"""


@dataclass(slots=True)
class ModelRAGConfig:
    """记忆检索（RAG）配置"""

    enable: bool = True
    dimensions: int = 1024
    """向量维度（需与嵌入模型一致）"""
    use_embedding_model: ModelEndpointConfig = field(default_factory=ModelEndpointConfig)
    """嵌入模型"""
    use_reranker_model: ModelEndpointConfig = field(default_factory=ModelEndpointConfig)
    """重排序模型"""
    vector_database: Dict[str, Any] = field(default_factory=FreeForm)
    """向量库扩展参数"""


@dataclass(slots=True)
class SubAgentRuntimeConfig:
    """``model.sub_agent`` 段：子代理并行度、轮次与后台通知控制参数"""

    max_concurrent_global: int = 8
    """全局同时运行的子代理数量上限"""
    max_concurrent_per_session: int = 4
    """单会话同时运行的子代理数量上限"""
    default_max_turns: int = 20
    """单个子代理默认最大执行轮数"""
    task_timeout_seconds: int = 300
    """单个子代理执行的超时时间（秒，0 表示不限）"""
    notify_debounce_ms: int = 500
    """同会话后台任务完成统一通知的防抖合并窗口（毫秒）"""


@dataclass(slots=True)
class ModelConfig:
    """``model`` 段"""

    connect: ModelConnectConfig = field(default_factory=ModelConnectConfig)
    """主聊天模型"""
    group_chat: ModelEndpointConfig = field(default_factory=ModelEndpointConfig)
    """群聊模型（留空回退 ``connect``）"""
    private_chat: ModelEndpointConfig = field(default_factory=ModelEndpointConfig)
    """私聊模型（留空回退 ``connect``）"""
    chat_parameter: Dict[str, Any] = field(default_factory=FreeForm)
    """请求参数：键值原样并入请求体，空表示走内置默认参数"""
    detection_image: ModelEndpointConfig = field(default_factory=ModelEndpointConfig)
    """图片识别模型"""
    detection_audio: ModelEndpointConfig = field(default_factory=ModelEndpointConfig)
    """音频识别模型"""
    detection_video: ModelEndpointConfig = field(default_factory=ModelEndpointConfig)
    """视频识别模型"""
    tavily_search_API_key: str = ""
    standby_model: List[Dict[str, Any]] = field(default_factory=list)
    """备用模型列表，每项含 ``supplier`` / ``model_name``"""
    memory: ModelMemoryConfig = field(default_factory=ModelMemoryConfig)
    """记忆系统模型"""
    agency_Agent: ModelEndpointConfig = field(default_factory=ModelEndpointConfig)
    """子代理模型（留空回退 ``memory.summarize_model``）"""
    sub_agent: SubAgentRuntimeConfig = field(default_factory=SubAgentRuntimeConfig)
    """子代理并行度与后台运行控制参数"""
    RAG: ModelRAGConfig = field(default_factory=ModelRAGConfig)
    """记忆检索配置"""


@dataclass(slots=True)
class AIChatConfig:
    """``ai_chat`` 段：人设与上下文窗口"""

    playRole: str = "none"
    """默认人设（character_setting 目录下的文件名）"""
    ai_max_record: int = 10
    """上下文保留的对话轮数（-1 表示不限制条数，仅按 Token 预算触发压缩）"""
    group_max_record: int = 20
    """群消息缓存条数"""
    private_max_record: int = 20
    """私聊上下文轮数（-1 表示不限制条数，仅按 Token 预算触发压缩）"""
    max_context_tokens: int = 262144
    """总上下文 Token 保守预算上限（默认 256k = 262144）"""
    max_output_tokens: int = 32768
    """单次输出预留的最大 Token 长度（默认 32k = 32768）"""
    history_image_limit: int = 2
    """历史上下文发送的真实图片数量上限；支持图像的模型只接收这么多张，
    其余仅保留 CQ 占位；不支持图像的模型全部转文字描述（-1 不限制）"""
    history_audio_limit: int = 1
    """同上，音频"""
    history_video_limit: int = 1
    """同上，视频"""


@dataclass(slots=True)
class SandboxShellJobsConfig:
    """``sand_box.shell_jobs`` 段：通用终端命令与后台任务控制参数"""

    default_timeout_ms: int = 120000
    """前台默认等待时长（毫秒），超时自动转后台不杀进程"""
    max_timeout_ms: int = 600000
    """前台等待上限（毫秒）"""
    max_concurrent_jobs: int = 10
    """同时运行的后台命令数量上限"""
    max_tail_chars: int = 4000
    """单任务尾部输出内存缓冲上限（字符）"""
    log_retention_count: int = 50
    """保留的近期已结束任务记录数上限"""
    notify_debounce_ms: int = 500
    """同会话后台任务完成通知的防抖合并窗口（毫秒）"""


@dataclass(slots=True)
class LocalSandboxConfig:
    """``sand_box.local`` 段：本机直执行后端参数"""

    display: str = ""
    enabled: bool = True
    work_dir: str = ""
    """工作区根目录，留空时默认 document/work"""
    shell: str = ""
    """显式指定的 shell 程序路径（如 powershell/cmd/bash），留空自动探测"""
    python_bin: str = ""
    """显式指定的 Python 解释器路径，留空使用当前运行环境"""
    auto_start: str = "lazy"
    """启动策略：lazy（首次调用启动）/ eager（随 Bot 启动）/ manual（仅手动）"""
    installed_hint: str = ""
    """注入给 LLM 的环境预装依赖提示词，留空使用默认说明"""
    runtime_notes: str = ""
    capabilities: List[str] = field(default_factory=list)
    """自定义能力标签列表（留空则按后端默认能力集）"""
    tools: Dict[str, bool] = field(default_factory=FreeForm)
    tool_prompts: Dict[str, Any] = field(default_factory=FreeForm)


@dataclass(slots=True)
class DockerSandboxConfig:
    """``sand_box.docker`` 段：Docker 容器隔离后端参数"""

    display: str = ""
    enabled: bool = True
    image: str = "python:3.12-slim"
    """Docker 镜像名（推荐使用项目 Dockerfile 构建的 atri-sandbox:latest）"""
    work_dir: str = "/workspace"
    """容器内工作区根目录"""
    container_name: str = ""
    """固定容器名称，留空自动生成"""
    mem_limit: str = "1024m"
    """容器内存上限"""
    cpu_period: int = 100000
    cpu_quota: int = 100000
    pids_limit: int = 64
    network_mode: str = "bridge"
    cleanup_stale_on_start: bool = True
    """启动前是否自动清理上次遗留的沙盒容器"""
    python_bin: str = "python3"
    auto_start: str = "lazy"
    """启动策略：lazy（首次调用拉起）/ eager（随 Bot 预启动）/ manual（仅手动）"""
    idle_ttl_seconds: int = 0
    """单独覆盖该后端的空闲休眠秒数（0 表示沿用顶层 sand_box.idle_ttl_seconds）"""
    installed_hint: str = ""
    """注入给 LLM 的环境预装依赖提示词，留空使用默认说明"""
    runtime_notes: str = ""
    capabilities: List[str] = field(default_factory=list)
    """自定义能力标签列表（留空则按后端默认能力集）"""
    tools: Dict[str, bool] = field(default_factory=FreeForm)
    tool_prompts: Dict[str, Any] = field(default_factory=FreeForm)


@dataclass(slots=True)
class E2BSandboxConfig:
    """``sand_box.e2b`` 段：E2B 云端沙盒后端参数"""

    display: str = ""
    enabled: bool = True
    template: str = "code-interpreter-v1"
    """E2B 云端环境模板"""
    api_key: str = ""
    """E2B API 密钥（留空时读取环境变量 E2B_API_KEY）"""
    work_dir: str = "/home/user"
    """云端实例工作区根目录"""
    python_bin: str = "python3"
    auto_start: str = "lazy"
    idle_ttl_seconds: int = 0
    """单独覆盖该后端的空闲休眠秒数（0 表示沿用顶层 sand_box.idle_ttl_seconds）"""
    installed_hint: str = ""
    runtime_notes: str = ""
    capabilities: List[str] = field(default_factory=list)
    tools: Dict[str, bool] = field(default_factory=FreeForm)
    tool_prompts: Dict[str, Any] = field(default_factory=FreeForm)


@dataclass(slots=True)
class SandboxConfig:
    """``sand_box`` 段：按 ``type`` 直接指定当前全局环境 + 各后端独立固定配置子块"""

    type: str = "docker"
    """当前全局使用的沙盒后端类型:docker / local / e2b(或自定义注册后端)"""
    idle_ttl_seconds: int = 1800
    """容器/云沙盒空闲自动休眠秒数(0 表示不自动休眠）"""
    local: LocalSandboxConfig = field(default_factory=LocalSandboxConfig)
    """本机直执行后端配置"""
    docker: DockerSandboxConfig = field(default_factory=DockerSandboxConfig)
    """Docker 容器后端配置"""
    e2b: E2BSandboxConfig = field(default_factory=E2BSandboxConfig)
    """E2B 云端沙盒后端配置"""
    backends: Dict[str, Any] = field(default_factory=FreeForm)
    """可选:第三方自定义注册后端(register_backend)的扩展配置块"""
    tool_prompts: Dict[str, Any] = field(default_factory=FreeForm)
    """全局按工具名覆盖/追加工具描述"""
    tools: Dict[str, bool] = field(default_factory=FreeForm)
    """全局按工具名显式启用/禁用"""
    shell_jobs: SandboxShellJobsConfig = field(default_factory=SandboxShellJobsConfig)
    """通用终端与后台任务参数"""


@dataclass(slots=True)
class DatabaseConfig:
    """``database`` 段：PostgreSQL 连接参数"""

    host: str = "127.0.0.1"
    port: int = 5432
    user: str = "postgres"
    password: str = ""
    database: str = "atri"


@dataclass(slots=True)
class WebPanelConfig:
    """``web_panel`` 段：Web 管理面板"""

    enable: bool = True
    host: str = "127.0.0.1"
    """监听地址（Docker 部署需改为 0.0.0.0）"""
    port: int = 5125
    access_token: str = ""
    """主令牌；留空回退环境变量 ATRI_PANEL_TOKEN"""
    session_ttl_hours: int = 4
    """登录会话有效期（1-24 小时）"""
    mask_secrets: bool = True
    """配置接口是否对密钥打码"""
    block_weak_token: bool = False
    """是否硬性拒绝弱主令牌登录"""
    db_console_readonly: bool = False
    """SQL 控制台是否只允许查询语句"""
    v2: bool = True
    """默认启用新版管理面板（atribot/web_panel_v2，替换旧面板、同端口；设为 false 可临时切回旧面板）"""
    extensions: Dict[str, Dict[str, Any]] = field(default_factory=FreeForm)
    """面板扩展状态与设置：``{ext_id: {"enabled": bool, "settings": {...}}}``"""


@dataclass(slots=True)
class TTSConfig:
    """``tts`` 段：语音合成"""

    api_url: str = "http://127.0.0.1:9880"
    """GPT-SoVITS 接口地址"""
    emotions: Dict[str, Dict[str, Any]] = field(default_factory=FreeForm)
    """情感 → 参考音频参数；留空回退内置三情感"""


@dataclass(slots=True)
class ConfigSchema:
    """所有顶层配置段的默认值（`CONFIG_DEFAULTS` 的生成来源）"""

    root_user_id: int | None = None
    """Root 用户 QQ 号（无视名单限制）"""
    model: ModelConfig = field(default_factory=ModelConfig)
    ai_chat: AIChatConfig = field(default_factory=AIChatConfig)
    sand_box: SandboxConfig = field(default_factory=SandboxConfig)
    tool_presets: Dict[str, Any] = field(default_factory=FreeForm)
    """值为工具名列表，或 ``{"default": [...], "deferred": [...]}``"""
    group_white_list: WhitelistIds = field(default_factory=list)
    """接收消息处理的群白名单"""
    group_initiative_chat_white_list: WhitelistIds = field(default_factory=list)
    """允许主动发起对话的群"""
    group_information_extraction: WhitelistIds = field(default_factory=list)
    """自动提取话题的群"""
    private_chat_white_list: WhitelistIds = field(default_factory=list)
    """可触发 LLM 私聊的用户"""
    initiative_chat_keyword_trigger: List[str] | None = None
    """None 表示未配置（回退内置关键词），[] 表示关闭关键词触发"""
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    web_panel: WebPanelConfig = field(default_factory=WebPanelConfig)
    tts: TTSConfig = field(default_factory=TTSConfig)
