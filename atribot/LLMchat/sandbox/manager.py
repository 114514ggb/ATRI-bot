"""全局统一沙盒后端运行时管理器（SandboxManager）。

核心职责：
1. 按 ``sand_box.type`` 直接指定当前全局使用的后端类型（``local`` / ``docker`` / ``e2b`` 或自定义注册后端），
   每种后端的参数保存在独立固定配置子块（``sand_box.local`` / ``sand_box.docker`` / ``sand_box.e2b``），切换不丢配置；
2. 生命周期控制：支持 ``lazy``（首次调用才拉起）、``eager``（启动即拉起）、``manual``（仅手动拉起），
   以及 ``idle_ttl_seconds`` 空闲自动休眠回收（带活跃 ShellJob 与面板终端引用计数保护）；
3. ``EnvDescriptor`` 快照管理与 ``on_env_changed(backend | None)`` 回调广播：
   后端休眠/唤醒前后保持相同的静态 ``EnvDescriptor``，切换 ``type`` 时直接复用对应后端的提示词与 Schema 缓存；
4. 切换 ``type`` 与修改后端配置在线持久化到 ``config.json``（自动备份 ``.bak``）。
"""
import asyncio
import json
import shutil
import time
from dataclasses import dataclass, field, replace
from logging import Logger
from pathlib import Path
from typing import Any, Callable, Mapping

from atribot.core.atri_config import atriConfig
from atribot.core.service_container import ServiceBase, container
from atribot.LLMchat.sandbox.factory import create_sandbox
from atribot.LLMchat.sandbox.sandbox_base import ExecutionEnvironment
from atribot.LLMchat.sandbox.spec import (
    _BUILTIN_BACKENDS,
    UNAVAILABLE_ENV_DESCRIPTOR,
    EnvDescriptor,
    EnvProfileConfig,
    NormalizedSandboxConfig,
    normalize_backend_type,
    normalize_sandbox_config,
)
from atribot.LLMchat.skills.skills_manager import SkillsManager

EnvChangeCallback = Callable[[str | None], None]
"""环境变更回调：入参为发生变更的 env_id；为 None 时表示全局路由或批量变更。"""

_IDLE_SWEEP_INTERVAL = 30.0
"""后台空闲 TTL 巡检间隔（秒）"""


@dataclass
class ManagedEnvSlot:
    """单个环境槽位的运行时状态。

    Attributes:
        env_id: 环境槽位唯一标识。
        profile: 该后端的标准化配置对象。
        descriptor: 当前生效的不可变环境描述符快照。
        instance: 已实例化的后端执行环境对象（按需懒构造，未构造时为 ``None``）。
        lock: 保护该环境启停互斥的协程锁。
        pin_count: 外部活跃引用计数（大于 0 时禁止空闲 TTL 回收）。
        last_error: 最近一次启动或执行异常的错误信息。
        hibernated_count: 因空闲超时被自动休眠的累计次数。
    """

    env_id: str
    profile: EnvProfileConfig
    descriptor: EnvDescriptor
    instance: ExecutionEnvironment | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pin_count: int = 0
    last_error: str | None = None
    hibernated_count: int = 0


class SandboxManager(ServiceBase):
    """多环境沙盒生命周期与路由管理器。"""

    @classmethod
    def factory(cls, config: atriConfig) -> SandboxManager:
        """由依赖注入容器构造 ``SandboxManager`` 实例。

        Args:
            config: 全局配置实例。

        Returns:
            初始化配置后的 ``SandboxManager`` 实例。
        """
        return cls(config=config)

    def __init__(
        self,
        config: atriConfig | None = None,
        *,
        raw_sandbox_config: Mapping[str, Any] | None = None,
        document_root: Path | str | None = None,
    ) -> None:
        """初始化沙盒管理器并加载归一化后的多后端配置槽位。

        Args:
            config: 全局 ``atriConfig`` 实例（存在时自动订阅 ``sand_box`` 段热更新）。
            raw_sandbox_config: 显式传入的沙盒配置映射（单测独立构造时优先使用）。
            document_root: 显式指定的 ``document`` 根目录（优先于 ``config.file_path.document_root``）。
        """
        self.log: Logger = container.get_by_type(Logger).getChild("SandboxManager")
        self._config: atriConfig | None = config
        self._explicit_doc_root = Path(document_root) if document_root else None
        self._persist_lock = asyncio.Lock()
        self._listeners: list[EnvChangeCallback] = []
        self._sweep_task: asyncio.Task[None] | None = None
        self._applying_self_persist = False

        self._slots: dict[str, ManagedEnvSlot] = {}
        self._active_type: str = "docker"
        self._idle_ttl_seconds: int = 1800
        self._global_tools: dict[str, bool] = {}
        self._global_tool_prompts: dict[str, Any] = {}

        initial_raw = (
            raw_sandbox_config
            if raw_sandbox_config is not None
            else (config.sand_box if config is not None else {})
        )
        self._load_normalized(normalize_sandbox_config(initial_raw))

        if self._config is not None:
            self._config.on_change("sand_box", self._on_config_section_changed)

    @property
    def document_root(self) -> Path | None:
        if self._explicit_doc_root is not None:
            return self._explicit_doc_root
        if self._config is not None:
            return self._config.file_path.document_root
        return None

    async def initialize(self) -> None:
        """若当前选中的后端配置为 eager 则预启动，并拉起空闲 TTL 回收巡检协程。"""
        self._start_idle_sweeper()
        active_slot = self._slots.get(self._active_type)
        if active_slot is not None and active_slot.profile.enabled and active_slot.profile.auto_start == "eager":
            try:
                await self.start_env(self._active_type)
            except Exception as exc:
                self.log.warning(f"后端 '{self._active_type}' 预启动失败（将退化为按需重试）: {exc}")
        self._sync_legacy_container_alias()

    async def cleanup(self) -> None:
        """优雅关闭巡检任务并并发停止所有运行中的环境。"""
        if self._sweep_task is not None and not self._sweep_task.done():
            self._sweep_task.cancel()
            try:
                await self._sweep_task
            except asyncio.CancelledError:
                pass
        self._sweep_task = None

        running_slots = [
            s for s in self._slots.values() if s.instance is not None and s.instance.is_running
        ]
        if running_slots:
            await asyncio.gather(
                *(self._stop_slot_instance(s) for s in running_slots),
                return_exceptions=True,
            )

    def _load_normalized(self, norm: NormalizedSandboxConfig) -> None:
        self._active_type = norm.active_type
        self._idle_ttl_seconds = norm.idle_ttl_seconds
        self._global_tools = norm.global_tools
        self._global_tool_prompts = norm.global_tool_prompts

        doc_root = self.document_root
        new_slots: dict[str, ManagedEnvSlot] = {}
        for bname, prof in norm.backends.items():
            desc = prof.build_static_descriptor(
                document_root=doc_root,
                global_tools=self._global_tools,
                global_tool_prompts=self._global_tool_prompts,
            )
            new_slots[bname] = ManagedEnvSlot(
                env_id=bname,
                profile=prof,
                descriptor=desc,
            )
        self._slots = new_slots

    async def _on_config_section_changed(self, raw_section: Any) -> None:
        """响应 config.on_change('sand_box') 热更新：差异比对并按需重启变更的后端。"""
        if self._applying_self_persist:
            return
        await self.reload_from_dict(raw_section or {})

    async def reload_from_dict(self, raw_section: Mapping[str, Any]) -> list[str]:
        """按新配置字典增量更新各后端槽位，仅对参数实质变化的后端停止重建。

        Args:
            raw_section: 最新的 ``sand_box`` 配置字典。

        Returns:
            本次描述符或底层配置发生实质变更的 ``env_id`` 列表。
        """
        norm = normalize_sandbox_config(raw_section)
        active_changed = self._active_type != norm.active_type

        self._active_type = norm.active_type
        self._idle_ttl_seconds = norm.idle_ttl_seconds
        self._global_tools = norm.global_tools
        self._global_tool_prompts = norm.global_tool_prompts

        doc_root = self.document_root
        changed_envs: list[str] = []

        removed_ids = [eid for eid in list(self._slots) if eid not in norm.backends]
        for eid in removed_ids:
            slot = self._slots.pop(eid)
            await self._kill_jobs_for_env(eid)
            await self._stop_slot_instance(slot)
            changed_envs.append(eid)

        for eid, new_prof in norm.backends.items():
            new_desc = new_prof.build_static_descriptor(
                document_root=doc_root,
                global_tools=self._global_tools,
                global_tool_prompts=self._global_tool_prompts,
            )
            existing = self._slots.get(eid)
            if existing is None:
                self._slots[eid] = ManagedEnvSlot(
                    env_id=eid,
                    profile=new_prof,
                    descriptor=new_desc,
                )
                changed_envs.append(eid)
                continue

            old_backend_cfg = existing.profile.to_backend_config(doc_root)
            new_backend_cfg = new_prof.to_backend_config(doc_root)
            desc_changed = existing.descriptor != new_desc
            backend_changed = old_backend_cfg != new_backend_cfg or (not new_prof.enabled)

            existing.profile = new_prof
            existing.descriptor = new_desc

            if backend_changed and existing.instance is not None:
                was_running = existing.instance.is_running
                await self._kill_jobs_for_env(eid)
                await self._stop_slot_instance(existing)
                existing.instance = None
                if was_running and eid == self._active_type and new_prof.enabled and new_prof.auto_start == "eager":
                    try:
                        await self.start_env(eid)
                    except Exception as exc:
                        self.log.warning(f"热更新后重启后端 '{eid}' 失败: {exc}")

            if desc_changed or backend_changed:
                changed_envs.append(eid)

        self._sync_legacy_container_alias()

        if active_changed or removed_ids:
            self._emit_env_changed(None)
        else:
            for eid in changed_envs:
                self._emit_env_changed(eid)

        return changed_envs

    def on_env_changed(self, callback: EnvChangeCallback) -> Callable[[], None]:
        """订阅环境描述符或全局激活环境变更事件。

        Args:
            callback: 接收 ``env_id | None`` 的同步回调函数（``None`` 表示全局路由变更）。

        Returns:
            调用即可取消订阅的无参函数。
        """
        if callback not in self._listeners:
            self._listeners.append(callback)

        def _unsub() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return _unsub

    def _emit_env_changed(self, env_id: str | None) -> None:
        for cb in list(self._listeners):
            try:
                cb(env_id)
            except Exception as exc:
                self.log.error(f"on_env_changed 回调异常 ({cb!r}): {exc}", exc_info=True)

    @property
    def active_type(self) -> str:
        return self._active_type

    @property
    def active_env_id(self) -> str:
        return self._active_type

    def env_ids(self, *, only_enabled: bool = False) -> list[str]:
        if only_enabled:
            return [eid for eid, s in self._slots.items() if s.profile.enabled]
        return list(self._slots.keys())

    def has_env(self, env_id: str) -> bool:
        return normalize_backend_type(env_id) in self._slots

    def get_slot(self, env_id: str) -> ManagedEnvSlot | None:
        return self._slots.get(normalize_backend_type(env_id))

    def resolve_env_id(self, env_id: str | None = None) -> str:
        """解析目标后端名（支持传入 'none' 等别名，默认返回当前全局 ``sand_box.type``）。"""
        target = normalize_backend_type(env_id) if (env_id and env_id.strip()) else self._active_type
        slot = self._slots.get(target)
        if slot is not None and slot.profile.enabled:
            return target
        enabled = self.env_ids(only_enabled=True)
        return enabled[0] if enabled else self._active_type

    def get_descriptor(self, env_id: str | None = None) -> EnvDescriptor:
        """获取指定环境（默认全局激活环境）的不可变 EnvDescriptor"""
        target = env_id or self.resolve_env_id()
        slot = self._slots.get(target)
        if slot is None:
            return UNAVAILABLE_ENV_DESCRIPTOR
        return slot.descriptor

    def get_instance_if_created(self, env_id: str | None = None) -> ExecutionEnvironment | None:
        """仅返回已实例化的环境对象"""
        target = env_id or self.resolve_env_id()
        slot = self._slots.get(target)
        return slot.instance if slot is not None else None

    def _ensure_instance_constructed(self, slot: ManagedEnvSlot) -> ExecutionEnvironment:
        """按槽位配置实例化后端对象（不启动），同步可能更精确的 shell_kind / work_dir 到描述符。"""
        if slot.instance is not None:
            return slot.instance

        backend_cfg = slot.profile.to_backend_config(self.document_root)
        inst = create_sandbox(backend_cfg)
        slot.instance = inst

        if (
            inst.shell_kind != slot.descriptor.shell_kind
            or inst.work_dir != slot.descriptor.work_dir
            or inst.python_bin != slot.descriptor.python_bin
        ):
            new_desc = replace(
                slot.descriptor,
                shell_kind=inst.shell_kind,
                work_dir=inst.work_dir,
                python_bin=inst.python_bin,
            )
            if new_desc != slot.descriptor:
                slot.descriptor = new_desc
                self._emit_env_changed(slot.env_id)

        if slot.env_id == self._active_type:
            self._sync_legacy_container_alias()
        return inst

    async def acquire(
        self,
        env_id: str | None = None,
        *,
        auto_start: bool = True,
        force_start: bool = False,
    ) -> ExecutionEnvironment:
        """获取目标后端实例；未运行时按策略加锁启动并刷新活跃时间戳。

        Args:
            env_id: 目标环境标识，为 ``None`` 时取当前全局 ``active_type``。
            auto_start: 未运行时是否自动拉起（受 ``profile.auto_start == "manual"`` 约束）。
            force_start: 是否忽略 ``manual`` 限制强制启动（显式 ``/env start`` 或面板启动时使用）。

        Returns:
            已就绪的 ``ExecutionEnvironment`` 实例。

        Raises:
            KeyError: 目标环境标识未注册。
            RuntimeError: 目标环境已被禁用，或处于 ``manual`` 模式且未传 ``force_start=True``。
        """
        target_id = normalize_backend_type(env_id) if (env_id and env_id.strip()) else self._active_type
        slot = self._slots.get(target_id)
        if slot is None:
            raise KeyError(f"未知的沙盒后端类型 '{target_id}'（可选: {', '.join(self._slots)}）")
        if not slot.profile.enabled:
            raise RuntimeError(f"沙盒后端 '{target_id}' 已被禁用")

        async with slot.lock:
            inst = self._ensure_instance_constructed(slot)
            if (auto_start or force_start) and not inst.is_running:
                if not force_start and slot.profile.auto_start == "manual":
                    raise RuntimeError(
                        f"沙盒后端 '{target_id}' 配置为手动启动模式(auto_start=manual)，"
                        f"请先通过 /env start {target_id} 或 Web 管理面板启动。"
                    )
                try:
                    await inst.start()
                    slot.last_error = None
                except Exception as exc:
                    slot.last_error = str(exc)
                    raise
                if not slot.descriptor.is_local:
                    await self._sync_skills_to_instance(inst)
            inst.touch()
            if force_start:
                self._sync_legacy_container_alias()
            return inst

    async def _sync_skills_to_instance(
        self,
        inst: ExecutionEnvironment,
        *,
        skills_manager: SkillsManager | None = None,
    ) -> bool:
        """将宿主机已加载的 Agent Skills 一次性打包同步到非 local 沙盒的 ``{work_dir}/skills`` 目录。

        同步后的文件保持可读写修改权限；失败时仅记录告警，不阻断沙盒本身的使用。
        """
        mgr = skills_manager
        if mgr is None:
            try:
                mgr = container.get_by_type(SkillsManager)
            except Exception:
                return False

        use_gzip = normalize_backend_type(inst.backend) != "docker"
        try:
            archive_bytes = mgr.build_skills_tar_bytes(gzipped=use_gzip)
        except Exception as exc:
            self.log.warning(f"构建 skills 归档流失败，跳过同步到 '{inst.env_id}': {exc}")
            return False

        if not archive_bytes:
            return False

        dest_dir = SkillsManager.sandbox_skills_root(inst.work_dir)
        try:
            await inst.sync_tar_archive(archive_bytes, dest_dir, gzipped=use_gzip)
            self.log.info(
                f"已将 {len(mgr.skills_dict)} 个 Agent Skills 同步至沙盒 '{inst.env_id}' ({dest_dir})"
            )
            return True
        except Exception as exc:
            self.log.warning(
                f"同步 Agent Skills 到沙盒 '{inst.env_id}' ({dest_dir}) 失败: {exc}"
            )
            return False

    async def sync_skills_to_running_envs(
        self,
        *,
        skills_manager: SkillsManager | None = None,
    ) -> int:
        """向当前所有已处于运行态的非 local 沙盒同步一次技能目录（供 eager 预启动后或热刷新调用）。

        Returns:
            成功完成同步的环境数量。
        """
        synced = 0
        for slot in self._slots.values():
            if slot.descriptor.is_local:
                continue
            inst = slot.instance
            if inst is not None and inst.is_running:
                if await self._sync_skills_to_instance(inst, skills_manager=skills_manager):
                    synced += 1
        return synced

    async def start_env(self, env_id: str | None = None) -> ExecutionEnvironment:
        """显式启动指定后端（忽略 ``auto_start=manual`` 限制）。

        Args:
            env_id: 目标后端标识，为 ``None`` 时启动当前全局激活后端。

        Returns:
            已启动的 ``ExecutionEnvironment`` 实例。
        """
        return await self.acquire(env_id, force_start=True)

    async def stop_env(self, env_id: str | None = None, *, hibernate: bool = False) -> bool:
        """停止指定后端，并在非休眠模式下终止归属于该后端的后台命令任务。

        Args:
            env_id: 目标后端标识，为 ``None`` 时停止当前全局激活后端。
            hibernate: 是否为空闲 TTL 自动休眠触发（为 ``True`` 时累加休眠计数并打印休眠日志）。

        Returns:
            实际执行了停止动作返回 ``True``；本就未运行时返回 ``False``。

        Raises:
            KeyError: 目标后端标识不存在时抛出。
        """
        target_id = normalize_backend_type(env_id) if (env_id and env_id.strip()) else self._active_type
        slot = self._slots.get(target_id)
        if slot is None:
            raise KeyError(f"未知的沙盒后端类型 '{target_id}'")

        async with slot.lock:
            if slot.instance is None or not slot.instance.is_running:
                return False
            if not hibernate:
                await self._kill_jobs_for_env(target_id)
            await self._stop_slot_instance(slot)
            if hibernate:
                slot.hibernated_count += 1
                self.log.info(
                    f"环境 '{target_id}' 空闲超时({slot.profile.idle_ttl_seconds}s)，已自动休眠释放资源"
                )
            return True

    async def restart_env(self, env_id: str | None = None) -> ExecutionEnvironment:
        """重启指定后端。"""
        target_id = normalize_backend_type(env_id) if (env_id and env_id.strip()) else self._active_type
        await self.stop_env(target_id, hibernate=False)
        return await self.start_env(target_id)

    def pin_env(self, env_id: str) -> Callable[[], None]:
        """增加后端的活跃占用计数，防止执行中途或面板终端连接期间被 Idle TTL 休眠。

        Args:
            env_id: 目标后端标识。

        Returns:
            幂等的释放回调 ``unpin()``，应在 ``finally`` 块中调用。
        """
        norm_id = normalize_backend_type(env_id)
        slot = self._slots.get(norm_id)
        if slot is not None:
            slot.pin_count += 1
            if slot.instance is not None:
                slot.instance.touch()
        released = False

        def _unpin() -> None:
            nonlocal released
            if released:
                return
            released = True
            target = self._slots.get(norm_id)
            if target is not None and target.pin_count > 0:
                target.pin_count -= 1
                if target.instance is not None:
                    target.instance.touch()

        return _unpin

    async def _stop_slot_instance(self, slot: ManagedEnvSlot) -> None:
        if slot.instance is None:
            return
        try:
            await slot.instance.stop()
        except Exception as exc:
            self.log.warning(f"停止环境 '{slot.env_id}' 时出现异常: {exc}")

    async def _kill_jobs_for_env(self, env_id: str) -> None:
        try:
            from atribot.LLMchat.tools.sandbox_tools.shell_jobs import get_shell_job_manager

            if container.exists("ShellJobManager"):
                get_shell_job_manager().kill_jobs_by_env(env_id)
        except Exception:
            pass

    def _running_jobs_for_env(self, env_id: str) -> int:
        try:
            from atribot.LLMchat.tools.sandbox_tools.shell_jobs import get_shell_job_manager

            if container.exists("ShellJobManager"):
                return get_shell_job_manager().running_count(env_id=env_id)
        except Exception:
            pass
        return 0

    def _start_idle_sweeper(self) -> None:
        if self._sweep_task is not None and not self._sweep_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            self._sweep_task = loop.create_task(
                self._idle_sweep_loop(),
                name="SandboxManager.idle_sweeper",
            )
        except RuntimeError:
            pass

    async def _idle_sweep_loop(self) -> None:
        while True:
            await asyncio.sleep(_IDLE_SWEEP_INTERVAL)
            await self.sweep_idle_environments()

    async def sweep_idle_environments(self, *, now: float | None = None) -> list[str]:
        """执行一次空闲环境检查，将超时且无活跃任务的环境休眠。

        Returns:
            本次被休眠的 env_id 列表
        """
        current = time.monotonic() if now is None else now
        hibernated: list[str] = []
        for env_id, slot in list(self._slots.items()):
            ttl = slot.profile.idle_ttl_seconds
            inst = slot.instance
            if ttl <= 0 or inst is None or not inst.is_running:
                continue
            # Local 无隔离后端只是目录标记，不占容器/云实例开销，无需休眠打断状态
            if inst.backend in ("no-sandbox", "local"):
                continue
            if slot.pin_count > 0 or slot.lock.locked():
                continue
            if self._running_jobs_for_env(env_id) > 0:
                inst.touch()
                continue
            if (current - inst.last_active_at) >= ttl:
                try:
                    stopped = await self.stop_env(env_id, hibernate=True)
                    if stopped:
                        hibernated.append(env_id)
                except Exception as exc:
                    self.log.warning(f"空闲回收环境 '{env_id}' 失败: {exc}")
        return hibernated

    async def switch_type(self, backend_type: str, *, persist: bool = True) -> None:
        """切换全局使用的沙盒后端 ``sand_box.type``（如传 ``"none"`` 会自动归一为 ``"local"``）。

        Args:
            backend_type: 目标后端类型名称。
            persist: 是否同步写回 ``config.json`` 并备份 ``.bak``。

        Raises:
            KeyError: 目标后端类型未知。
            ValueError: 目标后端处于禁用状态。
        """
        norm_type = normalize_backend_type(backend_type)
        slot = self._slots.get(norm_type)
        if slot is None:
            raise KeyError(f"未知的沙盒后端类型 '{backend_type}'（可选: {', '.join(self._slots)}）")
        if not slot.profile.enabled:
            raise ValueError(f"后端 '{norm_type}' 处于禁用状态，无法设为当前环境")
        if self._active_type == norm_type and not persist:
            return
        self._active_type = norm_type
        self._sync_legacy_container_alias()
        if persist:
            await self._persist_to_config()
        self._emit_env_changed(None)

    async def update_backend_config(
        self,
        backend_type: str,
        backend_data: Mapping[str, Any],
        *,
        persist: bool = True,
    ) -> EnvDescriptor:
        """在线更新指定后端的配置子块；若该后端正在运行且底层参数改变则自动停止旧实例。

        Args:
            backend_type: 要更新的后端类型标识。
            backend_data: 新的后端子块配置字段映射。
            persist: 是否将更新写回 ``config.json``。

        Returns:
            更新后该后端对应的最新 ``EnvDescriptor``。

        Raises:
            ValueError: ``backend_type`` 为空时抛出。
        """
        clean_id = normalize_backend_type(backend_type)
        if not clean_id:
            raise ValueError("backend_type 不能为空")

        merged = dict(backend_data)
        merged["backend"] = clean_id

        prof = EnvProfileConfig.from_dict(
            clean_id,
            merged,
            default_idle_ttl=self._idle_ttl_seconds,
        )
        doc_root = self.document_root
        new_desc = prof.build_static_descriptor(
            document_root=doc_root,
            global_tools=self._global_tools,
            global_tool_prompts=self._global_tool_prompts,
        )

        existing = self._slots.get(clean_id)
        if existing is not None:
            old_cfg = existing.profile.to_backend_config(doc_root)
            new_cfg = prof.to_backend_config(doc_root)
            existing.profile = prof
            existing.descriptor = new_desc
            if (old_cfg != new_cfg or not prof.enabled) and existing.instance is not None:
                await self._kill_jobs_for_env(clean_id)
                await self._stop_slot_instance(existing)
                existing.instance = None
        else:
            self._slots[clean_id] = ManagedEnvSlot(
                env_id=clean_id,
                profile=prof,
                descriptor=new_desc,
            )

        if persist:
            await self._persist_to_config()
        self._sync_legacy_container_alias()
        self._emit_env_changed(clean_id)
        return new_desc

    async def _persist_to_config(self) -> None:
        """将当前 ``sand_box.type`` 及各后端独立配置子块写回 config.json（同时清理旧版混乱字段）。"""
        if self._config is None:
            return
        path = Path(self._config.config_file_path)
        if not path.is_file():
            return

        async with self._persist_lock:
            def _write_sync() -> dict[str, Any]:
                with open(path, "r", encoding="utf-8") as f:
                    data: dict[str, Any] = json.load(f)
                old_sb = data.get("sand_box") or {}

                sb_sec: dict[str, Any] = {
                    "type": self._active_type,
                    "idle_ttl_seconds": self._idle_ttl_seconds,
                }
                extra_backends: dict[str, Any] = {}
                for bname, slot in self._slots.items():
                    block = slot.profile.to_backend_block_dict(self._idle_ttl_seconds)
                    if bname in _BUILTIN_BACKENDS:
                        sb_sec[bname] = block
                    else:
                        extra_backends[bname] = block
                if extra_backends:
                    sb_sec["backends"] = extra_backends

                sb_sec["tool_prompts"] = old_sb.get("tool_prompts") or self._global_tool_prompts or {}
                sb_sec["tools"] = old_sb.get("tools") or self._global_tools or {}
                if "shell_jobs" in old_sb:
                    sb_sec["shell_jobs"] = old_sb["shell_jobs"]

                data["sand_box"] = sb_sec

                shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=4)
                return sb_sec

            await asyncio.to_thread(_write_sync)
            try:
                self._applying_self_persist = True
                self._config.reload_section("sand_box")
            except Exception as exc:
                self.log.warning(f"同步内存 sand_box 配置段失败: {exc}")
            finally:
                self._applying_self_persist = False

    async def env_status_snapshot(self, env_id: str) -> dict[str, Any]:
        """采集单个后端的完整运行状态快照（供 Web 面板与 ``/env info`` 命令展示）。

        Args:
            env_id: 目标后端标识。

        Returns:
            包含运行标记、空闲时长、后台任务数、能力标签、配置块及状态行列表的字典。

        Raises:
            KeyError: 目标后端不存在时抛出。
        """
        norm_id = normalize_backend_type(env_id)
        slot = self._slots.get(norm_id)
        if slot is None:
            raise KeyError(f"后端 '{env_id}' 不存在")

        desc = slot.descriptor
        inst = slot.instance
        running = bool(inst is not None and inst.is_running)
        caps = (
            inst.panel_capabilities()
            if inst is not None
            else {
                "start_stop": True,
                "terminal": desc.backend in ("docker", "local") and desc.shell_kind != "powershell",
                "metrics": desc.backend == "docker",
            }
        )
        rows: list[tuple[str, str]] = []
        if inst is not None:
            try:
                st = await inst.panel_status()
                running = bool(st.get("running", running))
                rows = list(st.get("rows") or [])
            except Exception as exc:
                rows = [("状态查询失败", str(exc))]
        else:
            rows = [
                ("运行阶段", "待唤醒（按需懒启动）" if slot.profile.auto_start == "lazy" else "未启动"),
                ("后端类型", desc.backend),
                ("工作目录", desc.work_dir),
            ]
            if desc.backend == "docker":
                rows.insert(1, ("镜像", slot.profile.image))
            elif desc.backend == "e2b":
                rows.insert(1, ("云端模板", slot.profile.template))

        idle_sec = (
            round(max(0.0, time.monotonic() - inst.last_active_at), 1)
            if (inst is not None and running)
            else None
        )

        return {
            "env_id": norm_id,
            "type": desc.backend,
            "backend": desc.backend,
            "is_active": norm_id == self._active_type,
            "enabled": slot.profile.enabled,
            "auto_start": slot.profile.auto_start,
            "idle_ttl_seconds": slot.profile.idle_ttl_seconds,
            "idle_seconds": idle_sec,
            "hibernated_count": slot.hibernated_count,
            "pin_count": slot.pin_count,
            "running_jobs": self._running_jobs_for_env(norm_id),
            "instantiated": inst is not None,
            "running": running,
            "display": desc.display_name,
            "work_dir": desc.work_dir,
            "shell_kind": desc.shell_kind,
            "python_bin": desc.python_bin,
            "capabilities_tags": sorted(desc.capabilities),
            "installed_hint": desc.installed_hint,
            "capabilities": caps,
            "rows": rows,
            "last_error": slot.last_error,
            "config": slot.profile.to_backend_block_dict(self._idle_ttl_seconds),
        }

    async def all_status_snapshot(self) -> dict[str, Any]:
        """采集全部可用后端的总览状态快照。

        Returns:
            包含全局 ``type``、``idle_ttl_seconds`` 及所有后端 ``environments`` 快照列表的字典。
        """
        envs = []
        for eid in self._slots:
            envs.append(await self.env_status_snapshot(eid))
        return {
            "type": self._active_type,
            "active": self._active_type,
            "idle_ttl_seconds": self._idle_ttl_seconds,
            "environments": envs,
        }

    def _sync_legacy_container_alias(self) -> None:
        """把当前 type 后端实例（若尚未实例化则按需轻量构造对象但不强制 start）同步到
        container['SandBox']，保障任何直接读取 container.get('SandBox') 的旧插件不断裂。
        """
        slot = self._slots.get(self._active_type)
        if slot is None or not slot.profile.enabled:
            if container.exists("SandBox"):
                container.unregister("SandBox")
            return
        try:
            inst = self._ensure_instance_constructed(slot)
            if container.exists("SandBox"):
                container.unregister("SandBox")
            container.register("SandBox", inst)
        except Exception as exc:
            self.log.debug(f"跳过旧版 SandBox 容器别名构造 ({self._active_type}): {exc}")
