"""沙盒依赖工具的共享包与统一功能包定义

本包**不是**一个工具目录(不导出 ``main``/``tool_json``，目录扫描器不会把它
注册为工具)，而是 7 个沙盒依赖工具(``run_python_code`` / ``run_command`` /
``check_command`` / ``kill_command`` / ``send_file`` / ``add_file`` /
``read_multimodal_content``)的统一实现：

- :mod:`feature_base`：``SandboxFeature`` 扩展契约、``BoundEnvTool`` 与 ``EnvToolCache`` 缓存
- :mod:`builtin_features`：三大内置环境功能包(Shell / Python / WorkspaceFiles)定义与注册
- :mod:`runtime`：``SandboxManager``、环境实例与不可变 ``EnvDescriptor`` 的惰性获取
- :mod:`env`：供管理面板展示当前环境状态与工具启用表的查询辅助函数
- :mod:`execution`：沙盒内会话级 Python 代码执行引擎与上下文附件收集
- :mod:`shell_jobs`：通用流式终端后台任务管理器(``ShellJobManager``)
- :mod:`media_read`：工作区媒体读取、格式归一与 MCP 多模态结果构建
- :mod:`tools`：沙盒工具直接调用便捷入口

工具注册由 ``ToolCalls._load_sandbox_tools`` 统一同步进全局注册表。
"""

from atribot.LLMchat.tools.sandbox_tools.builtin_features import MAX_OUTPUT_CHARS
from atribot.LLMchat.tools.sandbox_tools.env import (
    SANDBOX_TOOL_NAMES,
    env_facts,
    sandbox_active,
)
from atribot.LLMchat.tools.sandbox_tools.feature_base import (
    BoundEnvTool,
    EnvToolCache,
    EnvToolSpec,
    SandboxFeature,
    env_tool_cache,
    feature_registry,
    register_sandbox_feature,
)
from atribot.LLMchat.tools.sandbox_tools.runtime import (
    get_descriptor,
    get_sandbox,
    new_run_id,
    require_sandbox,
    sandbox_ready,
    work_dir,
)
from atribot.LLMchat.tools.sandbox_tools.shell_jobs import (
    ShellJob,
    ShellJobManager,
    ShellOrigin,
    get_shell_job_manager,
)
from atribot.LLMchat.tools.sandbox_tools.tools import (
    add_file,
    check_command,
    kill_command,
    read_multimodal_content,
    run_command,
    run_python_code,
    send_file,
)

__all__ = [
    "BoundEnvTool",
    "EnvToolCache",
    "EnvToolSpec",
    "MAX_OUTPUT_CHARS",
    "SANDBOX_TOOL_NAMES",
    "SandboxFeature",
    "ShellJob",
    "ShellJobManager",
    "ShellOrigin",
    "add_file",
    "check_command",
    "env_facts",
    "env_tool_cache",
    "feature_registry",
    "get_descriptor",
    "get_sandbox",
    "get_shell_job_manager",
    "kill_command",
    "new_run_id",
    "read_multimodal_content",
    "register_sandbox_feature",
    "require_sandbox",
    "run_command",
    "run_python_code",
    "sandbox_active",
    "sandbox_ready",
    "send_file",
    "work_dir",
]