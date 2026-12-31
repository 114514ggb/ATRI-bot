"""M6.6 扩展运行时上下文（ctx.log / ctx.create_task / ctx.settings / ctx.publish）"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import logging
from typing import TYPE_CHECKING, Any, Coroutine, Dict, Optional, Set, TypeVar

from pydantic import BaseModel

from ..core.stream import StreamHub, valid_topic

if TYPE_CHECKING:
    from .spec import SettingsSchemaType

T = TypeVar("T")


class ExtensionSettings:
    """单个扩展的设置容器：基于 ``settings_schema`` 提供默认值补齐与校验更新"""

    def __init__(
        self,
        schema: Optional["SettingsSchemaType"] = None,
        initial: Optional[Dict[str, Any]] = None,
        *,
        on_update: Optional[Any] = None,
    ) -> None:
        self._schema = schema
        self._on_update = on_update
        self._values: Dict[str, Any] = self._validate_and_merge(initial or {})

    def _validate_and_merge(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        if self._schema is None:
            return deepcopy(raw)
        if isinstance(self._schema, type) and issubclass(self._schema, BaseModel):
            model = self._schema.model_validate(raw)
            return model.model_dump()
        if isinstance(self._schema, dict):
            defaults: Dict[str, Any] = {}
            props = self._schema.get("properties")
            if isinstance(props, dict):
                for key, prop in props.items():
                    if isinstance(prop, dict) and "default" in prop:
                        defaults[key] = deepcopy(prop["default"])
            defaults.update(deepcopy(raw))
            return defaults
        return deepcopy(raw)

    def all(self) -> Dict[str, Any]:
        return deepcopy(self._values)

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._values:
            return deepcopy(self._values[key])
        return default

    def update(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        merged = {**self._values, **patch}
        self._values = self._validate_and_merge(merged)
        snapshot = self.all()
        if callable(self._on_update):
            self._on_update(snapshot)
        return snapshot


class ExtensionContext:
    """注入给扩展 ``on_load(ctx)`` / ``on_unload(ctx)`` 与请求依赖的上下文

    扩展的运行态（连接、缓存、定时任务）应全部挂在本上下文上；
    通过 ``ctx.create_task()`` 创建的后台任务会在卸载时统一取消并回收。
    """

    def __init__(
        self,
        ext_id: str,
        *,
        hub: StreamHub,
        settings: Optional[ExtensionSettings] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.ext_id = ext_id
        self.log: logging.Logger = logger or logging.getLogger(f"atri-bot.WebPanel.ext.{ext_id}")
        self.settings: ExtensionSettings = settings or ExtensionSettings()
        self.data: Dict[str, Any] = {}
        """扩展自由存放运行态对象的字典"""
        self._hub = hub
        self._tasks: Set[asyncio.Task[Any]] = set()
        self._closing = False

    @property
    def active_task_count(self) -> int:
        return len(self._tasks)

    def create_task(
        self,
        coro: Coroutine[Any, Any, T],
        *,
        name: Optional[str] = None,
    ) -> asyncio.Task[T]:
        """创建受控后台任务：异常自动记录日志，扩展卸载时自动取消"""
        if self._closing:
            coro.close()
            raise RuntimeError(f"扩展 '{self.ext_id}' 正在卸载，禁止再创建后台任务")

        task_name = name or f"panel.ext.{self.ext_id}.task"
        task: asyncio.Task[T] = asyncio.create_task(coro, name=task_name)
        self._tasks.add(task)

        def _on_done(done: asyncio.Task[Any]) -> None:
            self._tasks.discard(done)
            if done.cancelled():
                return
            exc = done.exception()
            if exc is not None:
                self.log.exception("扩展 '%s' 后台任务 %s 异常退出", self.ext_id, task_name, exc_info=exc)

        task.add_done_callback(_on_done)
        return task

    def publish(self, topic: str, data: Any) -> None:
        """向面板实时流发布消息：传短名（如 ``tick``）自动补全为 ``ext.<ext_id>.tick``"""
        full_topic = topic if "." in topic else f"ext.{self.ext_id}.{topic}"
        if not valid_topic(full_topic):
            raise ValueError(f"非法流主题名: {full_topic!r}")
        self._hub.publish(full_topic, data)

    async def cancel_tasks(self, timeout: float = 5.0) -> None:
        """取消并等待该扩展创建的全部后台任务"""
        self._closing = True
        if not self._tasks:
            return
        pending = list(self._tasks)
        for task in pending:
            if not task.done():
                task.cancel()
        try:
            await asyncio.wait_for(
                asyncio.gather(*pending, return_exceptions=True),
                timeout=max(0.0, timeout),
            )
        except asyncio.TimeoutError:
            self.log.warning("扩展 '%s' 有 %d 个后台任务未在 %.1fs 内退出", self.ext_id, len(self._tasks), timeout)
        finally:
            self._tasks.clear()
