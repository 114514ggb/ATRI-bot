"""沙盒依赖工具的共享运行时：通过容器获取 SandboxManager、当前环境实例与不可变 EnvDescriptor"""

import uuid
from typing import TYPE_CHECKING

from atribot.core.service_container import container
from atribot.LLMchat.sandbox.manager import SandboxManager

if TYPE_CHECKING:
    from atribot.LLMchat.sandbox.sandbox_base import SandBoxBase
    from atribot.LLMchat.sandbox.spec import EnvDescriptor


def get_descriptor(env_id: str | None = None) -> EnvDescriptor:
    """获取指定环境（默认当前全局 ``active`` 环境）的不可变 ``EnvDescriptor``。

    若容器尚未注册 ``SandboxManager``（如单测仅注册了旧版单实例 ``SandBox``），
    自动按已有实例属性回退构建临时 ``EnvDescriptor``。

    Args:
        env_id: 目标环境标识，为 ``None`` 时取当前全局激活环境。

    Returns:
        对应的不可变 ``EnvDescriptor``；无可用环境时返回 ``UNAVAILABLE_ENV_DESCRIPTOR``。
    """
    if container.exists("SandboxManager"):
        return container.get_by_type(SandboxManager).get_descriptor(env_id)

    from atribot.LLMchat.sandbox.spec import (
        DEFAULT_BACKEND_CAPABILITIES,
        UNAVAILABLE_ENV_DESCRIPTOR,
        EnvDescriptor,
        detect_host_os_family,
        normalize_backend_type,
    )

    sb = get_sandbox()
    if sb is None:
        return UNAVAILABLE_ENV_DESCRIPTOR

    backend = normalize_backend_type(sb.backend)
    return EnvDescriptor(
        env_id=sb.env_id,
        backend=backend,
        display_name=sb.backend_display,
        os_family=detect_host_os_family() if backend == "local" else "posix",
        shell_kind=sb.shell_kind,
        work_dir=sb.work_dir,
        python_bin=sb.python_bin,
        capabilities=DEFAULT_BACKEND_CAPABILITIES.get(backend, frozenset()),
        available=True,
    )


def get_sandbox(env_id: str | None = None) -> SandBoxBase | None:
    """获取已构造的沙盒实例（轻量构造对象，不触发容器拉起或远端连接阻塞）。

    Args:
        env_id: 目标环境标识，为 ``None`` 时取当前全局激活环境。

    Returns:
        已构造的 ``SandBoxBase`` 实例；未配置或构造失败时返回 ``None``。
    """
    if container.exists("SandboxManager"):
        mgr = container.get_by_type(SandboxManager)
        inst = mgr.get_instance_if_created(env_id)
        if inst is not None:
            return inst
        slot = mgr.get_slot(env_id or mgr.active_env_id)
        if slot is not None and slot.profile.enabled:
            try:
                return mgr._ensure_instance_constructed(slot)
            except Exception:
                return None
        return None
    if container.exists("SandBox"):
        return container.get("SandBox")
    return None


def require_sandbox(env_id: str | None = None) -> "SandBoxBase":
    """获取沙盒实例，不可用时抛出明确 ``RuntimeError``。

    Args:
        env_id: 目标环境标识，为 ``None`` 时取当前全局激活环境。

    Returns:
        非空的 ``SandBoxBase`` 实例。

    Raises:
        RuntimeError: 沙盒未初始化或目标环境不可用时抛出。
    """
    sand_box = get_sandbox(env_id)
    if sand_box is None:
        raise RuntimeError(
            "沙盒未初始化或目标环境不可用，请检查 config.json 的 sand_box 配置"
        )
    return sand_box


def sandbox_ready(env_id: str | None = None) -> bool:
    """判断目标环境是否已配置且可用（含 ``lazy`` 待唤醒状态）。

    Args:
        env_id: 目标环境标识。

    Returns:
        环境启用且可用时返回 ``True``。
    """
    return get_descriptor(env_id).available


def work_dir(env_id: str | None = None) -> str:
    """返回目标环境的工作区根目录路径。"""
    return get_descriptor(env_id).work_dir


def new_run_id() -> str:
    """生成一次性临时运行目录使用的 32 位十六进制随机标识。"""
    return uuid.uuid4().hex