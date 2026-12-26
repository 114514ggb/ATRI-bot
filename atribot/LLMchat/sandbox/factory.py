"""根据沙盒配置构建 ExecutionEnvironment 实例，并提供可插件化扩展的后端注册表。

新增后端时可通过 ``register_backend("name", builder)`` 登记（默认内置 docker / local / e2b，
保持 import 惰性，避免可选依赖拖垮启动）。
"""

from typing import Callable

from atribot.LLMchat.sandbox.sandbox_base import ExecutionEnvironment, SandBoxBase
from atribot.LLMchat.sandbox.spec import normalize_backend_type

BackendFactory = Callable[[dict], ExecutionEnvironment]

_BACKEND_REGISTRY: dict[str, BackendFactory] = {}


def register_backend(name: str, factory: BackendFactory | None = None):
    """注册一个新的执行环境后端工厂（可作装饰器或直接调用）。

    Args:
        name: 后端类型标识（如 ``"ssh"``、``"podman"``），内部自动归一化小写。
        factory: 接收配置字典并返回 ``ExecutionEnvironment`` 实例的工厂函数；
            为 ``None`` 时返回装饰器。

    Returns:
        已注册的工厂函数或用于装饰工厂函数的装饰器。
    """
    key = normalize_backend_type(name)

    def _decorator(fn: BackendFactory) -> BackendFactory:
        _BACKEND_REGISTRY[key] = fn
        return fn

    if factory is not None:
        return _decorator(factory)
    return _decorator


def registered_backends() -> list[str]:
    """返回所有已知沙盒后端标识的有序列表。

    Returns:
        包含内置后端（``docker`` / ``local`` / ``e2b``）与自定义注册后端的名称列表。
    """
    builtins = {"docker", "local", "e2b"}
    return sorted(builtins | set(_BACKEND_REGISTRY))


def create_sandbox(config: dict | None) -> SandBoxBase:
    """按 ``backend`` / ``type`` 构建（但不启动）执行环境实例。

    Args:
        config: 传递给具体后端构造器的标准化配置字典。

    Returns:
        未启动的 ``ExecutionEnvironment``（``SandBoxBase``）子类实例。

    Raises:
        ValueError: 后端类型未在内置或自定义注册表中找到时抛出。
    """
    cfg = dict(config or {})
    sandbox_type = normalize_backend_type(cfg.get("backend") or cfg.get("type"))

    custom_factory = _BACKEND_REGISTRY.get(sandbox_type)
    if custom_factory is not None:
        return custom_factory(cfg)

    if sandbox_type == "local":
        from atribot.LLMchat.sandbox.no_sandbox import NoSandbox

        return NoSandbox(config=cfg)
    if sandbox_type == "e2b":
        from atribot.LLMchat.sandbox.E2B_sandbox import E2BSandbox

        return E2BSandbox(config=cfg)
    if sandbox_type == "docker":
        from atribot.LLMchat.sandbox.docker_sandbox import DockerSandbox

        return DockerSandbox(config=cfg)

    raise ValueError(
        f"未知的沙盒后端类型 '{sandbox_type}'，已注册后端: {', '.join(registered_backends())}"
    )
