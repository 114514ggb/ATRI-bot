"""LLM API 请求侧 user_id 的生成规则

user_id 用于供应商侧的账号级隔离（内容安全 / KVCache / 调度），
只使用字母、数字与下划线，满足常见供应商的字符集与 512 字节长度限制。
"""

from hashlib import sha256
from uuid import UUID, uuid4

PRIVATE_USER_PREFIX = "u_"
"""私聊的前缀"""

GROUP_USER_PREFIX = "group_"
"""群聊共享上下文时的前缀"""

SUB_AGENT_ID_BASE = "atri"
"""拿不到父对话 user_id 时子代理的回退基名"""

SUB_AGENT_ID_RANDOM_LENGTH = 8
"""子代理随机后缀长度"""

_SESSION_UUID_NAMESPACE = b"atri-bot:session-isolation:"
"""会话隔离 UUID 的哈希命名空间（改动会改变所有既有会话标识）"""

MEMORY_API_USER_ID = "memory"
"""记忆模块默认的请求侧 user_id（不按用户/群隔离）"""

MEMORY_PRIVATE_API_USER_ID = "memory_private"
"""私聊记忆提取提示词使用的请求侧 user_id"""

MEMORY_GROUP_API_USER_ID = "memory_group"
"""群聊记忆提取提示词使用的请求侧 user_id"""

MEMORY_GROUP_DECISION_API_USER_ID = "memory_group_decision"
"""群聊记忆更新决策提示词使用的请求侧 user_id"""

MEMORY_SUMMARIZE_API_USER_ID = "memory_summarize"
"""上下文总结提示词使用的请求侧 user_id"""

MEMORY_CONSOLIDATION_API_USER_ID = "memory_consolidate"
"""记忆合并整理提示词使用的请求侧 user_id"""


def private_api_user_id(user_id: int | str) -> str:
    """私聊维度的 user_id

    Args:
        user_id: 用户 QQ 号（或 WebUI 面板的虚拟用户号）

    Returns:
        str: 形如 ``u_123456789``
    """
    return f"{PRIVATE_USER_PREFIX}{user_id}"


def group_api_user_id(group_id: int | str) -> str:
    """群聊维度的 user_id

    Args:
        group_id: 群号

    Returns:
        str: 形如 ``group_123456789``
    """
    return f"{GROUP_USER_PREFIX}{group_id}"


def derive_chat_api_user_id(
    group_id: int | None,
    user_id: int | str | None,
    user_global_context: bool,
) -> str | None:
    """按会话场景与上下文模式推导聊天请求的 user_id

    与 `ChatManager` 取上下文的规则保持一致：私聊与 `user_global_context=True`
    的群聊使用各自的私聊上下文，此时按用户隔离；共享群聊上下文时按群隔离。

    Args:
        group_id: 群号，私聊为 None
        user_id: 触发消息的用户，未知时为 None
        user_global_context: 群聊是否使用每人独立上下文

    Returns:
        str | None: 推导出的 user_id；群聊共享上下文但缺少群号时返回 None
    """
    if user_id is None:
        return group_api_user_id(group_id) if group_id is not None else None
    if group_id is None or user_global_context:
        return private_api_user_id(user_id)
    return group_api_user_id(group_id)


def sub_agent_api_user_id(parent_user_id: str | None) -> str:
    """子代理请求的 user_id：父对话 id 加随机后缀，与父对话隔离

    Args:
        parent_user_id: 父对话的 user_id

    Returns:
        str: 形如 ``u_123456789_sub_ab12cd34``
    """
    base = parent_user_id or SUB_AGENT_ID_BASE
    suffix = uuid4().hex[:SUB_AGENT_ID_RANDOM_LENGTH]
    return f"{base}_sub_{suffix}"


def session_uuid_for_user(user_id: str | int) -> str:
    """由 user_id 派生固定不变的 UUID v4 格式会话标识

    用于需要按会话隔离缓存/上下文的供应商请求头（例如 ``x-opencode-session``）：
    同一 user_id 每次得到相同的 UUID，不同 user_id 相互隔离；
    格式满足 RFC 4122 的 version 4 / variant 位。

    Args:
        user_id: 已推导好的请求侧 user_id（如 ``u_123456789``）

    Returns:
        str: 形如 ``xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx``
    """
    digest = bytearray(
        sha256(_SESSION_UUID_NAMESPACE + str(user_id).encode("utf-8")).digest()[:16]
    )
    digest[6] = (digest[6] & 0x0F) | 0x40
    digest[8] = (digest[8] & 0x3F) | 0x80
    return str(UUID(bytes=bytes(digest)))
