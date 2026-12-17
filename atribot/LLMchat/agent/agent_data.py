from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List

from atribot.LLMchat.agent.context.context import AgentContext

if TYPE_CHECKING:
    from atribot.LLMchat.agent.hooks import BaseAgentHooks


@dataclass
class AgentData:
    """Agent 运行时的数据与配置载体

    承载了单次/多轮对话模型执行时所需的所有基础状态及配置

    Attributes:
        context (AgentContext): Agent 的对话上下文
        model_name (str): 驱动此 Agent 的模型名称
        supplier (str): 提供大模型的服务商名称
        tools (List[str]): 提供给 Agent 调用的工具名称列表
        tool_preset (str | None): 工具预设名(如 ``agency_Agent``)，优先于 tools,
            同时作为待发现(deferred)工具名单的查找锚点
        kwargs (Dict[str, Any]): 额外运行时控制参数
        hooks (List[BaseAgentHooks]): 挂载到此 Agent 的生命周期钩子列表
        user_id (str | None): 请求体中的 user_id（供应商侧隔离），为 None 时不携带
        headers (Dict[str, Any]): 覆盖供应商配置的自定义请求头
    """

    context: AgentContext
    model_name: str
    supplier: str
    tools: List[str] = field(default_factory=list)
    tool_preset: str | None = None
    kwargs: Dict[str, Any] = field(
        default_factory=lambda:{
            "temperature":0.0,
            "top_p":0.90,
            "max_tokens": 65536,
            "stream":False,
            "tool_choice": "auto"
        }
    )
    headers: Dict[str, Any] = field(default_factory=dict)
    """自定义请求头（同名覆盖，值为 None/空串表示移除）"""
    hooks: List[BaseAgentHooks] = field(default_factory=list)
    user_id: str | None = None
