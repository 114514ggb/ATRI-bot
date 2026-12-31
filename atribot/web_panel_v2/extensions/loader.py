"""M6.5–M6.8 面板扩展加载器：扫描发现、导入校验、生命周期执行、排空卸载与热重载"""

from __future__ import annotations

from dataclasses import dataclass
import importlib
import importlib.util
import inspect
import logging
from pathlib import Path
import sys
import types
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence, Union

from .context import ExtensionContext, ExtensionSettings
from .dispatcher import build_extension_sub_app
from .registry import ExtensionOrigin, ExtensionRecord, ExtensionStatus, compute_asset_tag
from .spec import PANEL_API_VERSION, ExtensionSpecError, PanelExtension
from .state_store import (
    ExtensionStateBackend,
    MemoryExtensionStateBackend,
    resolve_extension_enabled,
)

if TYPE_CHECKING:
    from ..core.deps import PanelState

log = logging.getLogger("atri-bot.WebPanel.Loader")

_DYNAMIC_PKG_ROOT = "_atri_panel_ext"


def _default_service_checker(service: Union[str, type]) -> bool:
    """检查依赖服务在全局 DI 容器中是否可用"""
    from atribot.core.service_container import container

    if isinstance(service, str):
        return container.exists(service)
    try:
        container.get_by_type(service)
        return True
    except Exception:
        return False


async def _invoke_hook(hook: Callable[[ExtensionContext], Any], ctx: ExtensionContext) -> None:
    result = hook(ctx)
    if inspect.isawaitable(result):
        await result


@dataclass(slots=True)
class DiscoveredExtension:
    """磁盘扫描发现的扩展源码位置"""

    ext_id: str
    origin: ExtensionOrigin
    source_dir: Path
    entry_file: Path
    module_name: str


class ExtensionLoader:
    """负责扩展的扫描、加载、卸载（draining → 取消任务 → on_unload → 清 sys.modules）与热重载"""

    def __init__(
        self,
        state: "PanelState",
        *,
        builtin_dir: Optional[Path] = None,
        plugin_dirs: Optional[Sequence[Path]] = None,
        service_checker: Callable[[Union[str, type]], bool] = _default_service_checker,
        state_backend: Optional[ExtensionStateBackend] = None,
        drain_timeout: float = 5.0,
        supported_api_version: str = PANEL_API_VERSION,
    ) -> None:
        self._state = state
        self._builtin_dir = (
            Path(builtin_dir)
            if builtin_dir is not None
            else Path(__file__).resolve().parent.parent / "builtin"
        )
        self._plugin_dirs: List[Path] = (
            [Path(p) for p in plugin_dirs]
            if plugin_dirs is not None
            else self._default_plugin_dirs()
        )
        self._service_checker = service_checker
        self._state_backend: ExtensionStateBackend = (
            state_backend
            if state_backend is not None
            else (state.ext_state or MemoryExtensionStateBackend())
        )
        self._drain_timeout = drain_timeout
        self._supported_api_version = supported_api_version
        self._sources: Dict[str, DiscoveredExtension] = {}
        self._plugin_specs: Dict[str, PanelExtension] = {}
        self._settings_store: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _default_plugin_dirs() -> List[Path]:
        from atribot.core.atri_config import atriConfig
        from atribot.core.service_container import container

        try:
            plugins_path = Path(container.get_by_type(atriConfig).file_path.plugins)
            return [plugins_path] if plugins_path.is_dir() else []
        except Exception:
            return []

    @property
    def state_backend(self) -> ExtensionStateBackend:
        return self._state_backend

    def is_enabled(self, ext_id: str, origin: ExtensionOrigin = ExtensionOrigin.MANUAL) -> bool:
        """查询扩展是否已启用（builtin 默认启用，第三方默认禁用）"""
        return resolve_extension_enabled(self._state_backend, ext_id, origin)

    @property
    def discovered_sources(self) -> Dict[str, DiscoveredExtension]:
        return dict(self._sources)

    def add_plugin_dir(self, directory: Path) -> None:
        path = Path(directory)
        if path not in self._plugin_dirs:
            self._plugin_dirs.append(path)

    def set_initial_settings(self, ext_id: str, values: Dict[str, Any]) -> None:
        clean = dict(values)
        self._settings_store[ext_id] = clean
        self._state_backend.set_settings(ext_id, clean)

    def _resolve_initial_settings(self, ext_id: str) -> Dict[str, Any]:
        persisted = self._state_backend.get_settings(ext_id) or {}
        in_mem = self._settings_store.get(ext_id) or {}
        return {**persisted, **in_mem}

    def summarize(self, rec: ExtensionRecord) -> Dict[str, Any]:
        return rec.to_summary(enabled=self.is_enabled(rec.ext_id, rec.origin))

    # --- 扫描发现 ---------------------------------------------------------

    def discover(self) -> List[DiscoveredExtension]:
        """扫描 ``builtin/`` 与所有外部扩展目录（跳过 ``_`` 开头的目录如 ``_template``）"""
        found: List[DiscoveredExtension] = []
        found.extend(self._scan_root(self._builtin_dir, ExtensionOrigin.BUILTIN))
        for pdir in self._plugin_dirs:
            found.extend(self._scan_root(pdir, ExtensionOrigin.PLUGIN))
        return found

    def _scan_root(self, root: Path, origin: ExtensionOrigin) -> List[DiscoveredExtension]:
        items: List[DiscoveredExtension] = []
        if not root.is_dir():
            return items

        for child in sorted(root.iterdir(), key=lambda p: p.name):
            if not child.is_dir() or child.name.startswith("_") or child.name.startswith("."):
                continue
            entry_file = self._locate_entry_file(child, origin)
            if entry_file is None:
                continue
            ext_id = child.name
            module_name = self._module_name_for(ext_id, origin, entry_file)
            disc = DiscoveredExtension(
                ext_id=ext_id,
                origin=origin,
                source_dir=child,
                entry_file=entry_file,
                module_name=module_name,
            )
            self._sources[ext_id] = disc
            items.append(disc)
        return items

    @staticmethod
    def _locate_entry_file(folder: Path, origin: ExtensionOrigin) -> Optional[Path]:
        ext_py = folder / "extension.py"
        if ext_py.is_file():
            return ext_py
        panel_ext_py = folder / "panel" / "extension.py"
        if panel_ext_py.is_file():
            return panel_ext_py
        if origin == ExtensionOrigin.BUILTIN and (folder / "__init__.py").is_file():
            return folder / "__init__.py"
        return None

    def _module_name_for(self, ext_id: str, origin: ExtensionOrigin, entry_file: Path) -> str:
        default_builtin = Path(__file__).resolve().parent.parent / "builtin"
        try:
            if origin == ExtensionOrigin.BUILTIN and self._builtin_dir.resolve() == default_builtin.resolve():
                if entry_file.name == "__init__.py":
                    return f"atribot.web_panel_v2.builtin.{ext_id}"
                return f"atribot.web_panel_v2.builtin.{ext_id}.extension"
        except OSError:
            pass
        safe_pkg = ext_id.replace("-", "_")
        sub_pkg = f"{_DYNAMIC_PKG_ROOT}.{origin.value}_{safe_pkg}"
        if entry_file.name == "__init__.py":
            return sub_pkg
        return f"{sub_pkg}.{entry_file.stem}"

    # --- 模块导入与清理 ---------------------------------------------------

    @staticmethod
    def _clear_bytecode_cache(folder: Optional[Path]) -> None:
        """清除扩展源码目录下的 ``__pycache__/*.pyc``，防止同一秒内修改源码并热重载时命中同 mtime+size 的旧字节码"""
        if folder is None or not folder.is_dir():
            return
        for cache_dir in folder.rglob("__pycache__"):
            if not cache_dir.is_dir():
                continue
            for pyc in cache_dir.glob("*.pyc"):
                try:
                    pyc.unlink()
                except OSError:
                    pass

    def _import_extension_module(self, disc: DiscoveredExtension) -> types.ModuleType:
        self._clear_bytecode_cache(disc.source_dir)
        importlib.invalidate_caches()
        if disc.module_name.startswith("atribot."):
            return importlib.import_module(disc.module_name)

        # 为外部目录动态构建带 __path__ 的父包，保证扩展内部相对导入（from .routes import ...）正常工作
        parts = disc.module_name.split(".")
        pkg_root_name = parts[0]
        if pkg_root_name not in sys.modules:
            root_mod = types.ModuleType(pkg_root_name)
            root_mod.__path__ = []  # type: ignore[attr-defined]
            sys.modules[pkg_root_name] = root_mod

        pkg_dir = disc.entry_file.parent
        if len(parts) >= 2:
            ext_pkg_name = ".".join(parts[:2])
            if ext_pkg_name not in sys.modules or disc.entry_file.name != "__init__.py":
                pkg_init = pkg_dir / "__init__.py"
                if pkg_init.is_file() and disc.entry_file.name != "__init__.py":
                    init_spec = importlib.util.spec_from_file_location(
                        ext_pkg_name,
                        pkg_init,
                        submodule_search_locations=[str(pkg_dir)],
                    )
                    if init_spec and init_spec.loader:
                        pkg_mod = importlib.util.module_from_spec(init_spec)
                        sys.modules[ext_pkg_name] = pkg_mod
                        init_spec.loader.exec_module(pkg_mod)
                elif ext_pkg_name not in sys.modules:
                    pkg_mod = types.ModuleType(ext_pkg_name)
                    pkg_mod.__path__ = [str(pkg_dir)]  # type: ignore[attr-defined]
                    sys.modules[ext_pkg_name] = pkg_mod

        locations = [str(pkg_dir)] if disc.entry_file.name == "__init__.py" else None
        spec = importlib.util.spec_from_file_location(
            disc.module_name,
            disc.entry_file,
            submodule_search_locations=locations,
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"无法为扩展文件创建模块加载器: {disc.entry_file}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[disc.module_name] = module
        spec.loader.exec_module(module)
        return module

    @staticmethod
    def _purge_modules(module_name: str) -> List[str]:
        """从 ``sys.modules`` 彻底清除扩展包及其子模块"""
        if not module_name:
            return []
        parts = module_name.split(".")
        if module_name.startswith(f"{_DYNAMIC_PKG_ROOT}.") and len(parts) >= 2:
            pkg_prefix = ".".join(parts[:2])
        elif ".builtin." in module_name and len(parts) >= 4:
            pkg_prefix = ".".join(parts[:4])
        else:
            pkg_prefix = module_name

        removed: List[str] = []
        for key in sorted(list(sys.modules.keys()), reverse=True):
            if key == pkg_prefix or key.startswith(f"{pkg_prefix}."):
                sys.modules.pop(key, None)
                removed.append(key)
        importlib.invalidate_caches()
        return removed

    @staticmethod
    def _extract_spec(module: types.ModuleType, expected_id: str) -> PanelExtension:
        candidate = getattr(module, "extension", None) or getattr(module, "EXTENSION", None)
        if candidate is None:
            factory = getattr(module, "create_extension", None)
            if callable(factory):
                candidate = factory()
        if not isinstance(candidate, PanelExtension):
            raise ExtensionSpecError(
                f"模块 '{module.__name__}' 未导出 PanelExtension 实例（变量名应为 extension 或 create_extension()）"
            )
        if candidate.id != expected_id:
            raise ExtensionSpecError(
                f"扩展目录名 '{expected_id}' 与 PanelExtension.id '{candidate.id}' 不一致"
            )
        return candidate

    # --- 加载 / 注册 ------------------------------------------------------

    async def load_all(self, *, enabled_predicate: Optional[Callable[[DiscoveredExtension], bool]] = None) -> List[ExtensionRecord]:
        """扫描并加载全部已发现扩展；单个坏扩展记为 ``FAILED``，不阻断其他扩展

        未传入 ``enabled_predicate`` 时使用持久化配置（builtin 默认启用，第三方默认禁用）。
        此外同步当前已加载 ``PluginManager`` 中附带 ``panel`` 属性的插件扩展。
        """
        predicate = enabled_predicate or (lambda d: self.is_enabled(d.ext_id, d.origin))
        discovered = self.discover()
        results: List[ExtensionRecord] = []
        for disc in discovered:
            if not predicate(disc):
                rec = ExtensionRecord(
                    ext_id=disc.ext_id,
                    origin=disc.origin,
                    status=ExtensionStatus.DISABLED,
                    module_name=disc.module_name,
                    source_dir=disc.source_dir,
                )
                self._state.extensions.put(rec)
                results.append(rec)
                continue
            rec = await self.load_from_source(disc)
            results.append(rec)

        for rec in await self.sync_loaded_plugins():
            results.append(rec)
        return results

    async def sync_loaded_plugins(self) -> List[ExtensionRecord]:
        """发现并接入当前 ``PluginManager`` 中已加载且声明了 ``panel`` 的插件"""
        from atribot.core.service_container import container

        try:
            from atribot.plugins.manager import PluginManager

            pm = container.get_by_type(PluginManager)
        except Exception:
            return []

        synced: List[ExtensionRecord] = []
        for plugin in list(pm.loaded_plugins.values()):
            panel = getattr(plugin, "panel", None)
            if isinstance(panel, PanelExtension) and panel.id not in self._state.extensions:
                rec = await self.register_plugin_panel(plugin)
                if rec is not None:
                    synced.append(rec)
        return synced

    async def register_plugin_panel(self, plugin: Any) -> Optional[ExtensionRecord]:
        """由 ``PluginManager`` 在插件加载时调用：接入 ``plugin.panel``（遵循第三方启用状态）"""
        panel = getattr(plugin, "panel", None)
        if not isinstance(panel, PanelExtension):
            return None

        self._plugin_specs[panel.id] = panel
        mod = sys.modules.get(plugin.__class__.__module__)
        mod_file = getattr(mod, "__file__", None) if mod is not None else None
        src_dir = Path(mod_file).resolve().parent if mod_file else None

        if not self.is_enabled(panel.id, ExtensionOrigin.PLUGIN):
            rec = ExtensionRecord(
                ext_id=panel.id,
                origin=ExtensionOrigin.PLUGIN,
                status=ExtensionStatus.DISABLED,
                spec=panel,
                source_dir=src_dir,
            )
            self._state.extensions.put(rec)
            self._notify_changed("disabled", panel.id)
            return rec

        # 不绑定 plugin 自身的 module_name，避免面板侧单独禁用/重载时清空 Bot 插件的 sys.modules
        return await self.load_spec(
            panel,
            origin=ExtensionOrigin.PLUGIN,
            module_name="",
            source_dir=src_dir,
        )

    async def unregister_plugin_panel(self, plugin: Any) -> bool:
        """由 ``PluginManager`` 在插件卸载时调用：移除对应的面板扩展"""
        panel = getattr(plugin, "panel", None)
        if not isinstance(panel, PanelExtension):
            return False
        self._plugin_specs.pop(panel.id, None)
        return await self.unload(panel.id, keep_disabled=False)

    async def enable(self, ext_id: str) -> ExtensionRecord:
        """启用扩展并写入持久化配置；若当前未加载则立即加载"""
        self._state_backend.set_enabled(ext_id, True)
        existing = self._state.extensions.get(ext_id)
        if existing is not None and existing.status == ExtensionStatus.LOADED:
            self._notify_changed("enabled", ext_id)
            return existing

        if ext_id in self._plugin_specs:
            return await self.load_spec(
                self._plugin_specs[ext_id],
                origin=ExtensionOrigin.PLUGIN,
                module_name="",
                source_dir=existing.source_dir if existing else None,
            )

        if existing is not None and existing.spec is not None and ext_id not in self._sources:
            return await self.load_spec(
                existing.spec,
                origin=existing.origin,
                module_name=existing.module_name,
                source_dir=existing.source_dir,
            )

        return await self.load_by_id(ext_id)

    async def disable(self, ext_id: str) -> ExtensionRecord:
        """禁用扩展并写入持久化配置；保留注册表中的 ``DISABLED`` 记录供管理页展示"""
        rec = self._state.extensions.get(ext_id)
        disc = self._sources.get(ext_id)
        if rec is None and disc is None and ext_id not in self._plugin_specs:
            self.discover()
            disc = self._sources.get(ext_id)
        if rec is None and disc is None and ext_id not in self._plugin_specs:
            raise KeyError(f"未找到扩展: {ext_id}")

        self._state_backend.set_enabled(ext_id, False)
        if rec is not None and rec.status != ExtensionStatus.DISABLED:
            await self.unload(ext_id, keep_disabled=True)
            out = self._state.extensions.get(ext_id)
            assert out is not None
            return out

        if rec is None:
            origin = disc.origin if disc is not None else ExtensionOrigin.PLUGIN
            rec = ExtensionRecord(
                ext_id=ext_id,
                origin=origin,
                status=ExtensionStatus.DISABLED,
                spec=self._plugin_specs.get(ext_id),
                module_name=disc.module_name if disc else "",
                source_dir=disc.source_dir if disc else None,
            )
            self._state.extensions.put(rec)
        else:
            rec.status = ExtensionStatus.DISABLED
            rec.error = ""
        self._notify_changed("disabled", ext_id)
        return rec

    def get_settings_payload(self, ext_id: str) -> Dict[str, Any]:
        """读取扩展的设置 JSON Schema 与当前生效值（即便处于禁用状态也可读取已保存值）"""
        rec = self._state.extensions.get(ext_id)
        if rec is None:
            raise KeyError(f"未找到扩展: {ext_id}")
        schema_json = rec.spec.settings_json_schema() if rec.spec is not None else None
        if rec.context is not None:
            values = rec.context.settings.all()
        else:
            temp = ExtensionSettings(
                rec.spec.settings_schema if rec.spec is not None else None,
                self._resolve_initial_settings(ext_id),
            )
            values = temp.all()
        return {
            "id": ext_id,
            "has_settings": bool(rec.spec and rec.spec.settings_schema is not None),
            "schema": schema_json,
            "values": values,
        }

    def update_settings(self, ext_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        """校验并更新扩展设置，同时持久化到状态后端"""
        rec = self._state.extensions.get(ext_id)
        if rec is None:
            raise KeyError(f"未找到扩展: {ext_id}")
        if rec.context is not None:
            updated = rec.context.settings.update(patch)
        else:
            temp = ExtensionSettings(
                rec.spec.settings_schema if rec.spec is not None else None,
                self._resolve_initial_settings(ext_id),
            )
            updated = temp.update(patch)
        self._settings_store[ext_id] = dict(updated)
        self._state_backend.set_settings(ext_id, updated)
        self._notify_changed("settings_updated", ext_id)
        return updated

    async def load_by_id(self, ext_id: str) -> ExtensionRecord:
        disc = self._sources.get(ext_id)
        if disc is None:
            self.discover()
            disc = self._sources.get(ext_id)
        if disc is None:
            raise KeyError(f"未找到扩展源码目录: {ext_id}")
        return await self.load_from_source(disc)

    async def load_from_source(self, disc: DiscoveredExtension) -> ExtensionRecord:
        """从磁盘导入并激活单个扩展；任何错误捕获为 ``FAILED`` / ``UNAVAILABLE`` 记录"""
        self._sources[disc.ext_id] = disc
        try:
            module = self._import_extension_module(disc)
            spec = self._extract_spec(module, disc.ext_id)
        except Exception as exc:
            log.exception("导入扩展 '%s' 失败", disc.ext_id, exc_info=exc)
            self._purge_modules(disc.module_name)
            rec = ExtensionRecord(
                ext_id=disc.ext_id,
                origin=disc.origin,
                status=ExtensionStatus.FAILED,
                module_name=disc.module_name,
                source_dir=disc.source_dir,
                error=str(exc),
            )
            self._state.extensions.put(rec)
            self._notify_changed("failed", disc.ext_id)
            return rec

        return await self.load_spec(
            spec,
            origin=disc.origin,
            module_name=disc.module_name,
            source_dir=disc.source_dir,
        )

    async def load_spec(
        self,
        spec: PanelExtension,
        *,
        origin: ExtensionOrigin = ExtensionOrigin.MANUAL,
        module_name: str = "",
        source_dir: Optional[Path] = None,
    ) -> ExtensionRecord:
        """直接校验并激活一个 ``PanelExtension`` 对象（便于测试与 ``Plugin.panel`` 联动）"""
        # 1. api_version 兼容性检查
        try:
            spec.check_api_version(self._supported_api_version)
        except ExtensionSpecError as exc:
            log.warning("拒绝加载扩展 '%s': %s", spec.id, exc)
            if module_name:
                self._purge_modules(module_name)
            rec = ExtensionRecord(
                ext_id=spec.id,
                origin=origin,
                status=ExtensionStatus.FAILED,
                spec=spec,
                module_name=module_name,
                source_dir=source_dir,
                error=str(exc),
            )
            self._state.extensions.put(rec)
            self._notify_changed("failed", spec.id)
            return rec

        # 2. requires_services 依赖检查
        missing: List[str] = []
        for req in spec.requires_services:
            if not self._service_checker(req):
                missing.append(req if isinstance(req, str) else req.__name__)
        if missing:
            msg = f"缺少依赖服务: {', '.join(missing)}"
            log.warning("扩展 '%s' 暂不可用: %s", spec.id, msg)
            rec = ExtensionRecord(
                ext_id=spec.id,
                origin=origin,
                status=ExtensionStatus.UNAVAILABLE,
                spec=spec,
                module_name=module_name,
                source_dir=source_dir,
                error=msg,
                missing_services=missing,
            )
            self._state.extensions.put(rec)
            self._notify_changed("unavailable", spec.id)
            return rec

        # 3. 创建上下文 + 调用 on_load
        try:
            def _persist_settings(vals: Dict[str, Any]) -> None:
                self._settings_store[spec.id] = dict(vals)
                self._state_backend.set_settings(spec.id, vals)

            settings = ExtensionSettings(
                spec.settings_schema,
                self._resolve_initial_settings(spec.id),
                on_update=_persist_settings,
            )
            ctx = ExtensionContext(
                spec.id,
                hub=self._state.hub,
                settings=settings,
            )
            if spec.on_load is not None:
                await _invoke_hook(spec.on_load, ctx)
        except Exception as exc:
            log.exception("扩展 '%s' on_load 初始化失败", spec.id, exc_info=exc)
            if "ctx" in locals():
                await ctx.cancel_tasks(timeout=self._drain_timeout)
            if module_name:
                self._purge_modules(module_name)
            rec = ExtensionRecord(
                ext_id=spec.id,
                origin=origin,
                status=ExtensionStatus.FAILED,
                spec=spec,
                module_name=module_name,
                source_dir=source_dir,
                error=str(exc),
            )
            self._state.extensions.put(rec)
            self._notify_changed("failed", spec.id)
            return rec

        # 4. 构建子应用并注册上线
        try:
            sub_app = (
                build_extension_sub_app(
                    spec.router,
                    panel_state=self._state,
                    ext_context=ctx,
                    ext_id=spec.id,
                )
                if spec.router is not None
                else None
            )
        except Exception as exc:
            await ctx.cancel_tasks(timeout=self._drain_timeout)
            log.exception("扩展 '%s' 构建路由子应用失败", spec.id)
            rec = ExtensionRecord(
                ext_id=spec.id,
                origin=origin,
                status=ExtensionStatus.FAILED,
                spec=spec,
                module_name=module_name,
                source_dir=source_dir,
                error=f"router build failed: {exc}",
            )
            self._state.extensions.put(rec)
            self._notify_changed("failed", spec.id)
            return rec
        asset_version = compute_asset_tag(spec.version, spec.static_dir, source_dir)
        rec = ExtensionRecord(
            ext_id=spec.id,
            origin=origin,
            status=ExtensionStatus.LOADED,
            spec=spec,
            sub_app=sub_app,
            context=ctx,
            module_name=module_name,
            source_dir=source_dir,
            asset_version=asset_version,
        )
        self._state.extensions.put(rec)
        log.info("面板扩展已加载: %s v%s (%s)", spec.id, spec.version, asset_version)
        self._notify_changed("loaded", spec.id)
        return rec

    # --- 卸载与热重载 -----------------------------------------------------

    async def unload(
        self,
        ext_id: str,
        *,
        keep_disabled: bool = False,
        drain_timeout: Optional[float] = None,
    ) -> bool:
        """卸载扩展：draining → 等待在途请求 → 取消 ctx 任务 → on_unload → 清 sys.modules → 移除/禁用"""
        rec = self._state.extensions.get(ext_id)
        if rec is None:
            return False

        timeout = self._drain_timeout if drain_timeout is None else drain_timeout
        if rec.status == ExtensionStatus.LOADED:
            rec.status = ExtensionStatus.DRAINING
            drained = await rec.wait_drained(timeout=timeout)
            if not drained:
                log.warning(
                    "扩展 '%s' 排空在途请求超时 (%.1fs)，仍有 %d 个请求在途，强制继续卸载",
                    ext_id,
                    timeout,
                    rec.inflight,
                )

        if rec.context is not None:
            # 保留当前内存设置以便热重载后延续
            self._settings_store[ext_id] = rec.context.settings.all()
            await rec.context.cancel_tasks(timeout=timeout)
            if rec.spec is not None and rec.spec.on_unload is not None:
                try:
                    await _invoke_hook(rec.spec.on_unload, rec.context)
                except Exception as exc:
                    log.exception("扩展 '%s' on_unload 执行异常", ext_id, exc_info=exc)

        if rec.module_name:
            self._purge_modules(rec.module_name)

        if keep_disabled:
            disabled_rec = ExtensionRecord(
                ext_id=ext_id,
                origin=rec.origin,
                status=ExtensionStatus.DISABLED,
                spec=rec.spec,
                module_name=rec.module_name,
                source_dir=rec.source_dir,
            )
            self._state.extensions.put(disabled_rec)
        else:
            self._state.extensions.remove(ext_id)

        log.info("面板扩展已卸载: %s", ext_id)
        self._notify_changed("disabled" if keep_disabled else "unloaded", ext_id)
        return True

    async def unload_all(self) -> None:
        for rec in list(self._state.extensions.list_all()):
            await self.unload(rec.ext_id)

    async def reload(
        self,
        ext_id: str,
        *,
        new_spec: Optional[PanelExtension] = None,
    ) -> ExtensionRecord:
        """热重载扩展：先完整排空卸载并清理 ``sys.modules``，再重新从磁盘导入（或加载 ``new_spec``）"""
        existing = self._state.extensions.get(ext_id)
        origin = existing.origin if existing is not None else ExtensionOrigin.MANUAL
        source_dir = existing.source_dir if existing is not None else None
        module_name = existing.module_name if existing is not None else ""
        prior_spec = existing.spec if existing is not None else None

        if existing is not None:
            await self.unload(ext_id, keep_disabled=False)

        if new_spec is not None:
            return await self.load_spec(
                new_spec,
                origin=origin,
                module_name=module_name,
                source_dir=source_dir,
            )

        if ext_id in self._plugin_specs:
            return await self.load_spec(
                self._plugin_specs[ext_id],
                origin=ExtensionOrigin.PLUGIN,
                module_name="",
                source_dir=source_dir,
            )

        disc = self._sources.get(ext_id)
        if disc is None:
            self.discover()
            disc = self._sources.get(ext_id)
        if disc is not None:
            return await self.load_from_source(disc)

        if prior_spec is not None and not module_name:
            return await self.load_spec(
                prior_spec,
                origin=origin,
                module_name="",
                source_dir=source_dir,
            )
        raise KeyError(f"无法热重载扩展 '{ext_id}'：未找到对应的源码目录")

    def _notify_changed(self, action: str, ext_id: str) -> None:
        rec = self._state.extensions.get(ext_id)
        self._state.hub.publish(
            "ext.changed",
            {
                "action": action,
                "ext_id": ext_id,
                "extension": self.summarize(rec) if rec is not None else None,
            },
        )
