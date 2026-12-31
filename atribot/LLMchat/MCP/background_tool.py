"""通用后台工具标准体系(BackgroundTool + BackgroundTaskCoordinator)

为所有支持后台执行的工具提供统一的继承标准与会话级调度协调：
1. **标准契约(BackgroundTool)**：
   - 继承自 :class:`LocalTool`，对外自动注入标准参数 ``background``(是否后台执行)
     与 ``immediate_notify``(是否单个完成后立即通知，默认 ``False`` 统一通知)
   - 后台模式下：完成参数校验与并发槽位预占后**立即返回“已提交运行”标准提示**，
     后台协程结束后自动交由 :class:`BackgroundTaskCoordinator` 回流通知原会话
   - 前台模式下(``background=False``)：同样受并发上限保护，等待执行完成后直接返回结果
2. **统一通知屏障 & 单项立即通知(BackgroundTaskCoordinator)**：
   - **默认统一通知(``immediate_notify=False``)**：跟踪同一会话(``session_key``)下
     所有活跃的非立即通知后台任务若某任务运行期间又新建了新的后台任务，自动等待该会话下
     全部活跃任务都结束后(叠加短防抖窗口)一次性合并为一条汇总消息通知主模型
   - **单项立即通知(``immediate_notify=True``)**：该任务一结束立即单独触发会话通知，
     不等待其他仍在运行的任务，也不阻塞同会话其他任务的统一通知屏障
3. **严格并发数量限制**：
   - 支持按工具/类别配置全局最大并行数与单会话最大并行数；在事件循环内同步原子预占，
     超出上限时立即拒绝(支持多任务整批原子校验与预占)
4. **跨端回流通知**：
   - QQ 群聊 / 私聊：调用 ``GroupChat`` / ``PrivateChat`` 的 ``trigger_internal_thought()``
   - WebUI 聊天面板(``source == "webui"``)：自动写入对应 ``ChatSession`` 并触发新一轮回复
"""
import asyncio
import logging
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal

from mcp.types import CallToolResult

from atribot.core.service_container import container
from atribot.core.type.bot_types import atriMessageEvent
from atribot.core.type.context_types import TaskExecutionStatus
from atribot.LLMchat.MCP.tool_model import LocalTool


def resolve_chat_service(chat_scope: str) -> Any | None:
    """从容器解析当前会话范围对应的聊天服务（``PrivateChat`` 或 ``GroupChat``）"""
    try:
        from atribot.LLMchat.chat import GroupChat, PrivateChat

        cls = PrivateChat if chat_scope == "private" else GroupChat
        return container.get_by_type(cls)
    except Exception:
        return None


def _get_logger() -> logging.Logger:
    try:
        return container.get_by_type(logging.Logger).getChild("BackgroundTool")
    except Exception:
        return logging.getLogger("atri-bot.BackgroundTool")


_TRUE_STRINGS = frozenset({"true", "1", "yes", "on"})
_FALSE_STRINGS = frozenset({"false", "0", "no", "off", ""})


def _coerce_bool(value: Any, default: bool) -> bool:
    """将模型可能传入的布尔/字符串/数值安全解析为 bool"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in _TRUE_STRINGS:
            return True
        if lowered in _FALSE_STRINGS:
            return False
    return default


def _extract_call_tool_result_text(result: CallToolResult) -> str:
    """从 MCP CallToolResult 提取可读文本摘要（保留非文本块的占位说明）"""
    parts: list[str] = []
    for block in getattr(result, "content", None) or ():
        btype = getattr(block, "type", "")
        if btype == "text":
            txt = getattr(block, "text", "")
            if txt:
                parts.append(str(txt))
        elif btype:
            mime = getattr(block, "mimeType", "") or ""
            parts.append(f"[{btype}{f':{mime}' if mime else ''}]")
    return "\n".join(parts).strip() or "(无文本输出)"


@dataclass(slots=True, frozen=True)
class ConcurrencyQuota:
    """单个工具类别的并发配额配置"""

    max_global: int = 8
    """全局同时运行的最大任务数(<=0 表示不限制)"""
    max_per_session: int = 4
    """单个会话同时运行的最大任务数(<=0 表示不限制)"""


class ConcurrencyLimitExceeded(RuntimeError):
    """当后台/并行任务数量达到全局或会话上限时抛出"""

    def __init__(
        self,
        *,
        category: str,
        scope: Literal["global", "session"],
        requested: int,
        running: int,
        limit: int,
    ) -> None:
        self.category = category
        self.scope = scope
        self.requested = requested
        self.running = running
        self.limit = limit
        self.available = max(0, limit - running)
        scope_text = "当前会话" if scope == "session" else "全局"
        super().__init__(
            f"{scope_text}并行 [{category}] 任务数不足：当前运行 {running}/{limit}，"
            f"剩余可用槽位 {self.available}，本次请求 {requested} 个"
            "请等待正在运行的任务完成通知后再提交，或减少单次并行数量"
        )


def _resolve_webui_chat_engine(session_id: int | None = None) -> Any | None:
    """解析当前活跃的 WebUI 聊天引擎模块（优先匹配持有该活动会话或已启用 v2 面板的引擎，兼容旧 web_panel）"""
    v2_engine: Any | None = None
    v1_engine: Any | None = None
    try:
        from atribot.web_panel_v2.services import chat_service as _v2

        v2_engine = _v2
    except Exception:
        pass
    try:
        from atribot.web_panel.routes import chat_engine as _v1

        v1_engine = _v1
    except Exception:
        pass

    if session_id is not None:
        if v2_engine is not None and v2_engine.registry.get(session_id) is not None:
            return v2_engine
        if v1_engine is not None and v1_engine.registry.get(session_id) is not None:
            return v1_engine

    if v2_engine is not None and getattr(v2_engine, "has_active_hub", lambda: False)():
        return v2_engine
    try:
        cfg = container.get("config")
        if bool(getattr(getattr(cfg, "web_panel", None), "v2", True)) and v2_engine is not None:
            return v2_engine
    except Exception:
        pass
    return v2_engine or v1_engine


@dataclass(slots=True)
class BackgroundOrigin:
    """触发后台任务的会话来源快照，用于完成后回流通知"""

    event: atriMessageEvent | Any
    chat_scope: str = "group"
    group_id: int | None = None
    user_id: int | None = None
    source: str = ""
    webui_generation_id: str = ""
    chat_resolver: Callable[[str], Any | None] | None = None

    @classmethod
    def from_message_data(cls, message_data: atriMessageEvent | Any) -> BackgroundOrigin:
        """从聊天事件信封提取会话来源"""
        if message_data is None:
            return cls(
                event=None,
                chat_scope="private",
                group_id=None,
                user_id=None,
                source="",
            )

        group_id = getattr(message_data, "group_id", None)
        user_id = getattr(message_data, "user_id", None)
        raw_scope = getattr(message_data, "chat_scope", None)
        chat_scope = raw_scope if raw_scope in ("group", "private") else (
            "group" if group_id else "private"
        )
        source = getattr(message_data, "source", "") or ""
        webui_gen_id = str(getattr(message_data, "webui_generation_id", "") or "")
        if not webui_gen_id and hasattr(message_data, "get_extra"):
            try:
                webui_gen_id = str(message_data.get_extra("webui_generation_id", "") or "")
            except Exception:
                webui_gen_id = ""
        if not webui_gen_id and source == "webui" and isinstance(user_id, int) and not isinstance(user_id, bool):
            try:
                chat_engine = _resolve_webui_chat_engine(user_id)
                if chat_engine is not None:
                    live_sess = chat_engine.registry.get(user_id)
                    if live_sess is not None:
                        webui_gen_id = getattr(live_sess, "generation_id", "") or ""
            except Exception:
                pass

        return cls(
            event=message_data,
            chat_scope=chat_scope,
            group_id=group_id,
            user_id=user_id,
            source=source,
            webui_generation_id=webui_gen_id,
        )

    @property
    def session_key(self) -> str:
        """计算会话聚合键(优先与 ChatManager.context_key 对齐，无容器时安全回退)"""
        if self.source == "webui":
            return f"webui:{self.user_id}"

        try:
            from atribot.core.cache.management_chat_example import ChatManager

            if container.exists("ChatManager"):
                cm = container.get_by_type(ChatManager)
                effective_gid = self.group_id if (self.chat_scope == "group" and self.group_id) else None
                return cm.context_key(group_id=effective_gid, user_id=self.user_id)
        except Exception:
            pass

        if self.chat_scope == "group" and self.group_id:
            return f"group:{self.group_id}:user:{self.user_id}"
        return f"private:{self.user_id}"


@dataclass(slots=True)
class BackgroundJobSpec:
    """单个待提交后台任务的执行描述"""

    coro_factory: Callable[[BackgroundJob], Awaitable[str | CallToolResult]]
    """接收分配好的 BackgroundJob,返回最终文本或 CallToolResult 结果的异步工厂"""
    label: str = ""
    """任务简短标签(用于启动回执与完成汇总展示)"""
    summary: str = ""
    """任务内容摘要(如委派的任务原文片段或命令字符串)"""
    timeout_seconds: float | None = None
    """单任务超时秒数(None 或 <=0 表示不设超时)"""
    metadata: dict[str, Any] = field(default_factory=dict)
    """工具附加元数据"""


@dataclass
class BackgroundJob:
    """单个后台任务的运行期状态与结果"""

    job_id: str
    category: str
    tool_display_name: str
    origin: BackgroundOrigin
    label: str = ""
    summary: str = ""
    immediate_notify: bool = False
    notify_on_complete: bool = True
    timeout_seconds: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    status: TaskExecutionStatus = TaskExecutionStatus.RUNNING
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None
    result_text: str = ""
    raw_result: Any = None
    error_text: str | None = None
    notified: bool = False
    task: asyncio.Task[Any] | None = None
    format_block: Callable[[BackgroundJob], str] | None = None

    @property
    def duration_seconds(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return max(0.0, end - self.started_at)

    def render_default_notify_block(self) -> str:
        """使用默认模板渲染该任务在完成通知中的文本块"""
        status_label = TaskExecutionStatus(self.status).label
        title = f" ({self.label})" if self.label else ""
        header = (
            f"### [{self.tool_display_name}] 任务 `{self.job_id}`{title}\n"
            f"- 状态: {status_label}(耗时 {self.duration_seconds:.1f}s)"
        )
        if self.summary:
            preview = self.summary.strip().replace("\n", " ")
            if len(preview) > 120:
                preview = preview[:120] + "..."
            header += f"\n- 任务摘要: {preview}"

        body = (self.result_text or self.error_text or "(无输出)").strip()
        return f"{header}\n- 执行结果:\n{body}"

    def render_notify_block(self) -> str:
        """渲染该任务在完成通知中的文本块"""
        if self.format_block is not None:
            return self.format_block(self)
        return self.render_default_notify_block()


class BackgroundTaskCoordinator:
    """全局后台工具调度与会话通知协调中心

    核心职责：
    1. 维护每个工具类别的全局与会话级运行计数，提供多任务原子预检与并发上限拒绝
    2. 维护每个 ``session_key`` 的“统一通知屏障”：
       - 只要该会话仍有 ``immediate_notify=False`` 且 ``notify_on_complete=True``
         的任务处于 ``running`` 状态，先完成的同组任务就会暂存在 ``_completed_buffers`` 中；
       - 若运行期间同会话又启动了新的统一通知任务，屏障计数自动递增，继续等待新任务一并完成；
       - 当该会话所有统一通知活跃任务全部归零后，经过短防抖窗口一次性合并通知原会话
    3. 对于 ``immediate_notify=True`` 的任务，完成即刻单独回流通知，既不等待其他活跃任务，
       也不阻塞其他统一通知任务的完成屏障
    """

    DEFAULT_DEBOUNCE_SECONDS = 0.5
    DEFAULT_RETENTION_COUNT = 100

    def __init__(
        self,
        *,
        default_debounce_seconds: float = DEFAULT_DEBOUNCE_SECONDS,
        retention_count: int = DEFAULT_RETENTION_COUNT,
        chat_resolver: Callable[[str], Any | None] | None = None,
    ) -> None:
        self._log = _get_logger()
        self._default_debounce_seconds = max(0.0, float(default_debounce_seconds))
        self._retention_count = max(10, int(retention_count))
        self._chat_resolver = chat_resolver

        self._jobs: dict[str, BackgroundJob] = {}
        self._order: list[str] = []

        # 并发活跃集合: category -> set[job_id], (category, session_key) -> set[job_id]
        self._active_by_category: dict[str, set[str]] = {}
        self._active_by_cat_session: dict[tuple[str, str], set[str]] = {}

        # 统一通知屏障: session_key -> 仍在运行的非立即通知任务 job_id 集合
        self._barrier_active_by_session: dict[str, set[str]] = {}
        # 外部后台任务活跃跟踪(含立即通知与统一通知): session_key -> set[external_id]
        self._external_active_by_session: dict[str, set[str]] = {}
        # 统一通知待发送缓冲: session_key -> 已完成但等待屏障清空的 BackgroundJob 列表
        self._completed_buffers: dict[str, list[BackgroundJob]] = {}
        # 会话级防抖定时器: session_key -> asyncio.Task
        self._flush_timers: dict[str, asyncio.Task[None]] = {}
        # WebUI 会话待注入队列与串行泵: session_id -> list[(generation_id, prompt)]
        self._webui_pending: dict[int, list[tuple[str, str]]] = {}
        self._webui_pumps: dict[int, asyncio.Task[None]] = {}
        # 在途异步通知/钩子任务集合(便于 cleanup 统一回收)
        self._dispatch_tasks: set[asyncio.Task[Any]] = set()
        self._closing = False

    def track_background_task(self, coro: Awaitable[Any], *, name: str) -> asyncio.Task[Any]:
        """创建并跟踪辅助后台协程（如启动卡片发送、通知派发），确保 cleanup 时可统一取消"""
        task = asyncio.create_task(coro, name=name)
        self._dispatch_tasks.add(task)
        task.add_done_callback(self._dispatch_tasks.discard)
        return task

    def running_count(
        self,
        category: str | None = None,
        session_key: str | None = None,
    ) -> int:
        """查询当前正在运行的任务数量"""
        if category is not None and session_key is not None:
            return len(self._active_by_cat_session.get((category, session_key), ()))
        if category is not None:
            return len(self._active_by_category.get(category, ()))
        if session_key is not None:
            return sum(
                1
                for j in self._jobs.values()
                if j.status is TaskExecutionStatus.RUNNING and j.origin.session_key == session_key
            )
        return sum(1 for j in self._jobs.values() if j.status is TaskExecutionStatus.RUNNING)

    def session_active_count(self, session_key: str) -> int:
        """查询指定会话当前仍在运行的全部后台任务总数(含 immediate_notify 任务与外部终端任务)"""
        internal_ids = {
            j.job_id
            for j in self._jobs.values()
            if j.status is TaskExecutionStatus.RUNNING
            and j.notify_on_complete
            and j.origin.session_key == session_key
        }
        external_ids = set(self._external_active_by_session.get(session_key, ())) | set(
            self._barrier_active_by_session.get(session_key, ())
        )
        return len(internal_ids | external_ids)

    def active_barrier_count(self, session_key: str) -> int:
        """查询指定会话当前处于统一通知屏障中的运行任务数"""
        return len(self._barrier_active_by_session.get(session_key, ()))

    def pending_buffer_count(self, session_key: str) -> int:
        """查询指定会话已完成、正在等待统一通知合并发送的任务数"""
        return len(self._completed_buffers.get(session_key, ()))

    def check_quota(
        self,
        category: str,
        session_key: str,
        quota: ConcurrencyQuota | None,
        count: int = 1,
    ) -> None:
        """原子检查全局与单会话剩余并发槽位，不足时抛 :class:`ConcurrencyLimitExceeded`"""
        if quota is None or count <= 0:
            return
        if quota.max_per_session > 0:
            sess_running = self.running_count(category, session_key)
            if sess_running + count > quota.max_per_session:
                raise ConcurrencyLimitExceeded(
                    category=category,
                    scope="session",
                    requested=count,
                    running=sess_running,
                    limit=quota.max_per_session,
                )
        if quota.max_global > 0:
            glob_running = self.running_count(category)
            if glob_running + count > quota.max_global:
                raise ConcurrencyLimitExceeded(
                    category=category,
                    scope="global",
                    requested=count,
                    running=glob_running,
                    limit=quota.max_global,
                )

    # ---------- 任务提交与生命周期 ----------

    def submit_batch(
        self,
        *,
        category: str,
        tool_display_name: str,
        origin: BackgroundOrigin,
        specs: list[BackgroundJobSpec],
        quota: ConcurrencyQuota | None = None,
        background: bool = True,
        immediate_notify: bool = False,
        debounce_seconds: float | None = None,
        id_prefix: str = "bg",
        format_block: Callable[[BackgroundJob], str] | None = None,
    ) -> list[BackgroundJob]:
        """原子预占并发配额并批量启动一组任务(同步方法，期间无 await，杜绝并发竞态超卖)

        Args:
            category: 并发配额分类标识(通常为工具名，如 ``"sub_agent"``)
            tool_display_name: 通知标题中的工具显示名
            origin: 触发会话来源
            specs: 待并行启动的任务描述列表
            quota: 全局与会话级并发上限配置
            background: 为 ``True`` 时任务完成后触发回流通知；为 ``False`` 时由调用方前台等待结果、不额外回流通知
            immediate_notify: 后台模式下为 ``True`` 表示单个完成立即通知；为 ``False`` 表示默认等当前会话全部统一通知任务完成后合并通知
            debounce_seconds: 覆盖统一通知的防抖窗口秒数
            id_prefix: 生成 ``job_id`` 的前缀
            format_block: 自定义单任务通知块渲染器

        Returns:
            已启动的 ``BackgroundJob`` 列表(每个 job 的 ``task`` 均已创建)
        """
        if not specs:
            return []

        session_key = origin.session_key
        self.check_quota(category, session_key, quota, count=len(specs))

        # 若新加入了默认统一通知任务，立刻取消该会话可能正在倒计时的防抖通知定时器，
        # 确保之前刚完成但尚未发出的结果与本次新任务合并到全部完成后统一通知！
        if background and not immediate_notify:
            self._cancel_flush_timer(session_key)

        effective_debounce = (
            self._default_debounce_seconds
            if debounce_seconds is None
            else max(0.0, float(debounce_seconds))
        )

        jobs: list[BackgroundJob] = []
        for spec in specs:
            job_id = f"{id_prefix}_{uuid.uuid4().hex[:8]}"
            job = BackgroundJob(
                job_id=job_id,
                category=category,
                tool_display_name=tool_display_name,
                origin=origin,
                label=spec.label,
                summary=spec.summary,
                immediate_notify=bool(immediate_notify),
                notify_on_complete=bool(background),
                timeout_seconds=spec.timeout_seconds,
                metadata=dict(spec.metadata),
                format_block=format_block,
            )
            self._register_active(job)
            job.task = asyncio.create_task(
                self._run_job(job, spec.coro_factory, effective_debounce),
                name=f"bg-job-{job_id}",
            )
            jobs.append(job)

        self._prune_finished()
        return jobs

    async def wait_jobs(self, jobs: list[BackgroundJob]) -> list[BackgroundJob]:
        """前台等待一组已提交的任务全部完成并返回它们"""
        tasks = [j.task for j in jobs if j.task is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        return jobs

    def register_external_barrier(
        self,
        session_key: str,
        external_id: str,
        *,
        immediate_notify: bool = False,
    ) -> None:
        """供外部后台任务管理器(如 ShellJobManager)登记活跃后台任务与可选统一通知屏障"""
        self._external_active_by_session.setdefault(session_key, set()).add(external_id)
        if not immediate_notify:
            self._cancel_flush_timer(session_key)
            self._barrier_active_by_session.setdefault(session_key, set()).add(external_id)

    def release_external_barrier(
        self,
        session_key: str,
        external_id: str,
        completed_job: BackgroundJob | None = None,
        *,
        immediate_notify: bool = False,
        debounce_seconds: float | None = None,
    ) -> None:
        """供外部后台任务管理器释放屏障并投递已完成结果到统一通知协调流"""
        if ext_set := self._external_active_by_session.get(session_key):
            ext_set.discard(external_id)
            if not ext_set:
                self._external_active_by_session.pop(session_key, None)

        active_set = self._barrier_active_by_session.get(session_key)
        if active_set is not None:
            active_set.discard(external_id)
            if not active_set:
                self._barrier_active_by_session.pop(session_key, None)

        if self._closing:
            return

        effective_debounce = (
            self._default_debounce_seconds
            if debounce_seconds is None
            else max(0.0, float(debounce_seconds))
        )

        if completed_job is not None:
            completed_job.notified = True
            if immediate_notify:
                self._spawn_immediate_notify(completed_job)
            else:
                self._completed_buffers.setdefault(session_key, []).append(completed_job)

        if not self._barrier_active_by_session.get(session_key) and self._completed_buffers.get(session_key):
            self._schedule_unified_flush(session_key, effective_debounce)

    def get_job(self, job_id: str) -> BackgroundJob | None:
        return self._jobs.get(job_id)

    def list_jobs(
        self,
        *,
        category: str | None = None,
        session_key: str | None = None,
        include_finished: bool = True,
    ) -> list[BackgroundJob]:
        jobs = [self._jobs[jid] for jid in reversed(self._order) if jid in self._jobs]
        if category is not None:
            jobs = [j for j in jobs if j.category == category]
        if session_key is not None:
            jobs = [j for j in jobs if j.origin.session_key == session_key]
        if not include_finished:
            jobs = [j for j in jobs if j.status is TaskExecutionStatus.RUNNING]
        return jobs

    def _register_active(self, job: BackgroundJob) -> None:
        session_key = job.origin.session_key
        self._jobs[job.job_id] = job
        self._order.append(job.job_id)
        self._active_by_category.setdefault(job.category, set()).add(job.job_id)
        self._active_by_cat_session.setdefault((job.category, session_key), set()).add(job.job_id)
        if job.notify_on_complete and not job.immediate_notify:
            self._barrier_active_by_session.setdefault(session_key, set()).add(job.job_id)

    def _unregister_active(self, job: BackgroundJob) -> None:
        session_key = job.origin.session_key
        if cat_set := self._active_by_category.get(job.category):
            cat_set.discard(job.job_id)
            if not cat_set:
                self._active_by_category.pop(job.category, None)

        cat_sess_key = (job.category, session_key)
        if cs_set := self._active_by_cat_session.get(cat_sess_key):
            cs_set.discard(job.job_id)
            if not cs_set:
                self._active_by_cat_session.pop(cat_sess_key, None)

        if bar_set := self._barrier_active_by_session.get(session_key):
            bar_set.discard(job.job_id)
            if not bar_set:
                self._barrier_active_by_session.pop(session_key, None)

    async def _run_job(
        self,
        job: BackgroundJob,
        coro_factory: Callable[[BackgroundJob], Awaitable[str | CallToolResult]],
        debounce_seconds: float,
    ) -> str | CallToolResult:
        try:
            coro = coro_factory(job)
            if job.timeout_seconds is not None and job.timeout_seconds > 0:
                result = await asyncio.wait_for(coro, timeout=job.timeout_seconds)
            else:
                result = await coro
            job.raw_result = result
            if isinstance(result, CallToolResult):
                job.result_text = _extract_call_tool_result_text(result)
                if getattr(result, "isError", False) and job.status is TaskExecutionStatus.RUNNING:
                    job.status = TaskExecutionStatus.FAILED
            else:
                job.result_text = "" if result is None else str(result)
            if job.status is TaskExecutionStatus.RUNNING:
                job.status = TaskExecutionStatus.COMPLETED
            return result if isinstance(result, CallToolResult) else job.result_text
        except asyncio.TimeoutError:
            job.status = TaskExecutionStatus.TIMEOUT
            timeout_val = float(job.timeout_seconds or 0.0)
            job.error_text = f"执行超时(超过 {timeout_val:.0f}s 上限，已自动终止)"
            job.result_text = job.error_text
            self._log.warning(f"后台任务 {job.job_id} ({job.category}) 超时终止")
            return job.result_text
        except asyncio.CancelledError:
            job.status = TaskExecutionStatus.CANCELLED
            job.error_text = "任务已被取消"
            job.result_text = job.error_text
            raise
        except Exception as exc:
            job.status = TaskExecutionStatus.FAILED
            job.error_text = f"{type(exc).__name__}: {exc}"
            job.result_text = f"执行异常: {job.error_text}"
            self._log.exception(f"后台任务 {job.job_id} ({job.category}) 执行异常: {exc}")
            return job.result_text
        finally:
            job.finished_at = time.monotonic()
            self._unregister_active(job)
            self._prune_finished()
            if (
                not self._closing
                and job.notify_on_complete
                and not job.notified
                and job.status.is_notifiable_terminal
            ):
                job.notified = True
                self._on_job_completed_for_notify(job, debounce_seconds)

    def _on_job_completed_for_notify(self, job: BackgroundJob, debounce_seconds: float) -> None:
        session_key = job.origin.session_key
        if job.immediate_notify:
            self._spawn_immediate_notify(job)
            return

        self._completed_buffers.setdefault(session_key, []).append(job)
        # 只有当该会话下所有非立即通知的活跃任务全部完成时，才启动防抖合并派发
        if not self._barrier_active_by_session.get(session_key):
            self._schedule_unified_flush(session_key, debounce_seconds)

    def _spawn_immediate_notify(self, job: BackgroundJob) -> None:
        async def _delayed_immediate() -> None:
            # 让出当前事件循环轮次，确保提交该任务的 execute_batch 先拿到启动回执写回上下文
            await asyncio.sleep(0)
            if self._closing:
                return
            await self._dispatch_jobs_notify([job], mode="immediate")

        self.track_background_task(
            _delayed_immediate(),
            name=f"bg-imm-notify-{job.job_id}",
        )

    def _cancel_flush_timer(self, session_key: str) -> None:
        timer = self._flush_timers.pop(session_key, None)
        if timer is not None and not timer.done():
            timer.cancel()

    def _schedule_unified_flush(self, session_key: str, debounce_seconds: float) -> None:
        self._cancel_flush_timer(session_key)
        self._flush_timers[session_key] = asyncio.create_task(
            self._flush_unified_after(session_key, debounce_seconds),
            name=f"bg-unified-notify-{session_key}",
        )

    async def _flush_unified_after(self, session_key: str, delay: float) -> None:
        current = asyncio.current_task()
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            else:
                # 即使 delay=0 也至少让出一个 tick，防止完成回流早于工具启动回执返回
                await asyncio.sleep(0)
            # 防抖睡眠期间如果该会话又启动了新的统一通知任务，继续等待新任务完成！
            if self._closing or self._barrier_active_by_session.get(session_key):
                return
            jobs = self._completed_buffers.pop(session_key, [])
            if self._flush_timers.get(session_key) is current:
                self._flush_timers.pop(session_key, None)
            if not jobs:
                return
            if current is not None:
                self._dispatch_tasks.add(current)
            try:
                await self._dispatch_jobs_notify(jobs, mode="unified")
            finally:
                if current is not None:
                    self._dispatch_tasks.discard(current)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._log.error(f"后台任务统一通知派发失败({session_key}): {exc}", exc_info=True)

    @staticmethod
    def build_notify_prompt(
        jobs: list[BackgroundJob],
        *,
        mode: Literal["unified", "immediate"] = "unified",
        remaining_active: int = 0,
    ) -> str:
        """将单个或一批完成的后台任务格式化为回流给主模型的提示词"""
        blocks = [job.render_notify_block() for job in jobs]
        joined = "\n\n".join(blocks)
        if mode == "immediate":
            header = "[后台任务单条立即完成通知]"
            tail_hint = (
                f"\n(注：当前会话仍有 {remaining_active} 个后台任务正在运行，完成后将继续通知)"
                if remaining_active > 0
                else ""
            )
        else:
            count = len(jobs)
            header = (
                f"[后台并行任务全部完成汇总通知(共 {count} 项)]"
                if count > 1
                else "[后台任务已完成]"
            )
            tail_hint = ""

        return (
            f"{header}\n\n"
            f"{joined}"
            f"{tail_hint}\n\n"
            "请结合上述后台任务执行结果，向用户给出清晰完整的回复、推进下一步操作，或在无需打扰时保持静默"
        )

    async def _dispatch_jobs_notify(
        self,
        jobs: list[BackgroundJob],
        *,
        mode: Literal["unified", "immediate"],
    ) -> None:
        if not jobs:
            return
        origin: BackgroundOrigin | None = None
        for j in reversed(jobs):
            if j.origin.event is not None or j.origin.source == "webui":
                origin = j.origin
                break
        if origin is None:
            return

        remaining = self.session_active_count(origin.session_key)
        prompt = self.build_notify_prompt(jobs, mode=mode, remaining_active=remaining)
        await self.deliver_session_notification(origin, prompt)

    async def deliver_session_notification(
        self,
        origin: BackgroundOrigin,
        prompt: str,
    ) -> None:
        """把格式化好的后台完成通知回流到原会话(自动识别 WebUI 与 QQ 群/私聊)"""
        if origin.source == "webui":
            raw_uid = origin.user_id
            session_id: int | None = None
            if isinstance(raw_uid, int) and not isinstance(raw_uid, bool):
                session_id = raw_uid
            elif isinstance(raw_uid, str) and raw_uid.strip().isdigit():
                session_id = int(raw_uid.strip())
            if session_id is not None:
                await self._deliver_webui_notification(
                    session_id,
                    prompt,
                    generation_id=origin.webui_generation_id,
                )
            return

        if origin.event is None:
            return

        if self._chat_resolver is not None:
            chat = self._chat_resolver(origin.chat_scope)
        elif origin.chat_resolver is not None:
            chat = origin.chat_resolver(origin.chat_scope)
        else:
            chat = resolve_chat_service(origin.chat_scope)

        if chat is None:
            self._log.warning(
                f"未找到会话服务(scope={origin.chat_scope})，跳过后台任务完成通知({origin.session_key})"
            )
            return
        try:
            await chat.trigger_internal_thought(prompt, origin.event)
        except Exception as exc:
            self._log.error(f"后台任务回流 trigger_internal_thought 执行失败: {exc}", exc_info=True)

    def _resolve_chat_service(self, chat_scope: str) -> Any | None:
        if self._chat_resolver is not None:
            return self._chat_resolver(chat_scope)
        return resolve_chat_service(chat_scope)

    async def _deliver_webui_notification(
        self,
        session_id: int,
        prompt: str,
        *,
        generation_id: str = "",
    ) -> None:
        """向 WebUI 聊天会话投递后台任务完成通知并驱动新一轮回复"""
        if self._closing:
            return
        self._webui_pending.setdefault(session_id, []).append((generation_id, prompt))
        existing_pump = self._webui_pumps.get(session_id)
        if existing_pump is not None and not existing_pump.done():
            return

        task = asyncio.create_task(
            self._pump_webui_session(session_id),
            name=f"bg-webui-pump-{session_id}",
        )
        self._webui_pumps[session_id] = task

    async def _pump_webui_session(self, session_id: int) -> None:
        try:
            chat_engine = _resolve_webui_chat_engine(session_id)
            if chat_engine is None:
                self._webui_pending.pop(session_id, None)
                return

            while items := self._webui_pending.get(session_id):
                chat_engine = _resolve_webui_chat_engine(session_id) or chat_engine
                session = chat_engine.registry.get(session_id)
                if session is None:
                    try:
                        session = await chat_engine.registry.get_or_load(session_id)
                    except Exception:
                        self._webui_pending.pop(session_id, None)
                        return

                current_gen_id = getattr(session, "generation_id", "") or ""
                # 剔除属于已删除旧代际会话的残留通知，防止最小空闲 session_id 复用后跨会话串台
                valid_items = [
                    (gen_id, text)
                    for gen_id, text in items
                    if not gen_id or not current_gen_id or gen_id == current_gen_id
                ]
                if len(valid_items) != len(items):
                    items[:] = valid_items
                if not items:
                    self._webui_pending.pop(session_id, None)
                    return

                # 若 WebUI 当前正在跑一轮生成，等待其跑完后再把后台完成通知续接进去
                while session.running and session.task is not None:
                    await asyncio.gather(session.task, return_exceptions=True)

                # 等待期间会话可能已被删除或重建为新代际，重新复验
                live_now = chat_engine.registry.get(session_id)
                if live_now is not session:
                    if live_now is None:
                        self._webui_pending.pop(session_id, None)
                        return
                    session = live_now
                    current_gen_id = getattr(session, "generation_id", "") or ""

                items = self._webui_pending.get(session_id) or []
                valid_batch = [
                    text
                    for gen_id, text in items
                    if not gen_id or not current_gen_id or gen_id == current_gen_id
                ]
                if not valid_batch:
                    self._webui_pending.pop(session_id, None)
                    return

                snapshot_len = len(items)
                merged_text = "\n\n---\n\n".join(valid_batch)

                settings = dict(session.last_settings or {})
                if not settings.get("supplier") or not settings.get("model"):
                    try:
                        cfg = container.get("config")
                        settings.setdefault("supplier", cfg.model.connect.supplier)
                        settings.setdefault("model", cfg.model.connect.model_name)
                    except Exception:
                        pass

                start_bg_fn = getattr(chat_engine, "start_background_notification_turn", None)
                if start_bg_fn is not None:
                    started = await start_bg_fn(
                        session=session,
                        text=merged_text,
                        settings=settings,
                    )
                else:
                    started = await chat_engine.start_turn(
                        session=session,
                        text=merged_text,
                        file_ids=[],
                        settings=settings,
                        nonce=f"bg_{uuid.uuid4().hex[:8]}",
                    )

                if not started:
                    # 发生 busy 竞态（例如用户同轮结束瞬间恰好发送了新消息）：保留队列不丢弃，等待新轮次结束后重试
                    if session.running and session.task is not None:
                        await asyncio.gather(session.task, return_exceptions=True)
                    else:
                        await asyncio.sleep(0.05)
                    continue

                # 确认成功启动新一轮后，才消费本次已投递的快照前缀（保留期间可能新追加的条目）
                latest_list = self._webui_pending.get(session_id)
                if latest_list is not None:
                    del latest_list[:snapshot_len]
                    if not latest_list:
                        self._webui_pending.pop(session_id, None)

                if session.task is not None:
                    await asyncio.gather(session.task, return_exceptions=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._log.error(f"WebUI 会话 #{session_id} 后台通知回流失败: {exc}", exc_info=True)
        finally:
            if self._webui_pumps.get(session_id) is asyncio.current_task():
                self._webui_pumps.pop(session_id, None)

    def cancel_session_jobs(
        self,
        session_key: str,
        *,
        webui_session_id: int | None = None,
    ) -> int:
        """取消并清理指定会话关联的全部运行中后台任务、防抖定时器与待发通知缓冲"""
        self._cancel_flush_timer(session_key)
        self._completed_buffers.pop(session_key, None)
        self._barrier_active_by_session.pop(session_key, None)
        self._external_active_by_session.pop(session_key, None)

        if webui_session_id is not None:
            self._webui_pending.pop(webui_session_id, None)
            pump = self._webui_pumps.pop(webui_session_id, None)
            if pump is not None and not pump.done():
                pump.cancel()

        cancelled = 0
        for job in list(self._jobs.values()):
            if job.status is TaskExecutionStatus.RUNNING and job.origin.session_key == session_key:
                job.status = TaskExecutionStatus.CANCELLED
                job.notify_on_complete = False
                self._unregister_active(job)
                if job.task is not None and not job.task.done():
                    job.task.cancel()
                cancelled += 1
        return cancelled

    def _prune_finished(self) -> None:
        finished_ids = [
            jid for jid in self._order
            if jid in self._jobs and self._jobs[jid].status is not TaskExecutionStatus.RUNNING
        ]
        while len(finished_ids) > self._retention_count:
            oldest = finished_ids.pop(0)
            self._jobs.pop(oldest, None)
            if oldest in self._order:
                self._order.remove(oldest)

    async def cleanup(self) -> None:
        """优雅停机：取消全部防抖定时器、在途后台任务与通知派发协程"""
        self._closing = True

        for timer in list(self._flush_timers.values()):
            timer.cancel()
        self._flush_timers.clear()
        self._completed_buffers.clear()
        self._barrier_active_by_session.clear()
        self._external_active_by_session.clear()

        for pump in list(self._webui_pumps.values()):
            pump.cancel()
        self._webui_pumps.clear()
        self._webui_pending.clear()

        running_tasks: list[asyncio.Task[Any]] = []
        for job in list(self._jobs.values()):
            if job.status is TaskExecutionStatus.RUNNING:
                job.status = TaskExecutionStatus.CANCELLED
                job.notify_on_complete = False
                if job.task is not None and not job.task.done():
                    job.task.cancel()
                    running_tasks.append(job.task)

        for dt in list(self._dispatch_tasks):
            if not dt.done():
                dt.cancel()
                running_tasks.append(dt)
        self._dispatch_tasks.clear()

        if running_tasks:
            await asyncio.gather(*running_tasks, return_exceptions=True)

        self._active_by_category.clear()
        self._active_by_cat_session.clear()


def get_background_coordinator() -> BackgroundTaskCoordinator:
    """惰性获取或向容器注册全局 :class:`BackgroundTaskCoordinator` 单例"""
    try:
        return container.get_by_type(BackgroundTaskCoordinator)
    except Exception:
        coord = BackgroundTaskCoordinator()
        container.register("BackgroundTaskCoordinator", coord, cleanup=coord.cleanup)
        return coord


class BackgroundTool(LocalTool, ABC):
    """支持后台执行的工具统一继承标准基类

    任何需要“**调用后立刻返回已执行回执、后台并行运行、完成后统一/立即通知原会话**”的工具，
    只需继承本类并实现 :meth:`prepare_jobs`(以及可选覆写回执/通知渲染钩子)：

    标准能力(由基类统一提供)：
    - 自动向参数 JSON Schema 注入标准控制字段 ``background`` 与 ``immediate_notify``
      (子类也可自定义默认值或固定纯后台)
    - 自动提取 ``BackgroundOrigin``、查询 ``get_concurrency_quota()`` 并通过
      ``BackgroundTaskCoordinator`` 进行无竞态并发上限校验与超限拒绝
    - ``background=True`` 时：提交任务后**立即返回标准运行提示文本**(包含 ``job_id``、
      当前会话活跃任务数以及“统一通知 / 完即通知”说明)，完成后异步回流通知
    - ``background=False`` 时：前台等待本次提交的任务全部完成后直接返回格式化结果
    """

    STANDARD_BACKGROUND_PROP: dict[str, Any] = {
        "type": "boolean",
        "description": (
            "是否在后台异步执行默认 true(调用后立刻返回已启动回执，不阻塞当前回复，"
            "任务完成后自动回流通知当前会话)；设为 false 时前台等待完成后直接返回结果"
        ),
        "default": True,
    }

    STANDARD_IMMEDIATE_NOTIFY_PROP: dict[str, Any] = {
        "type": "boolean",
        "description": (
            "后台模式下是否在该任务完成时立即单独通知默认 false(统一通知：若当前会话同时有多个"
            "后台任务运行，或运行期间又新建了其他后台任务，会等全部完成后合并为一条通知统一汇报)；"
            "设为 true 时本次任务一完成就立刻单独通知"
        ),
        "default": False,
    }

    def __init__(
        self,
        *,
        name: str,
        description: str,
        properties: dict[str, Any],
        required: list[str] | None = None,
        tool_display_name: str | None = None,
        id_prefix: str = "bg",
        default_background: bool = True,
        allow_foreground: bool = True,
        allow_immediate_notify_override: bool = True,
        concurrent: bool = True,
        active: bool = True,
        chat_scope: str = "both",
        coordinator: BackgroundTaskCoordinator | None = None,
    ) -> None:
        merged_props = dict(properties)
        if allow_foreground and "background" not in merged_props:
            prop = dict(self.STANDARD_BACKGROUND_PROP)
            prop["default"] = default_background
            if not default_background:
                prop["description"] = (
                    "是否在后台异步执行默认 false(前台等待结果)；"
                    "设为 true 时调用后立刻返回已启动回执，完成后自动通知当前会话"
                )
            merged_props["background"] = prop

        if allow_immediate_notify_override and "immediate_notify" not in merged_props:
            merged_props["immediate_notify"] = dict(self.STANDARD_IMMEDIATE_NOTIFY_PROP)

        parameters: dict[str, Any] = {
            "type": "object",
            "properties": merged_props,
        }
        if required:
            parameters["required"] = list(required)

        self.tool_display_name: str = tool_display_name or name
        self.id_prefix: str = id_prefix
        self.default_background: bool = default_background
        self.allow_foreground: bool = allow_foreground
        self.allow_immediate_notify_override: bool = allow_immediate_notify_override
        self._injected_coordinator: BackgroundTaskCoordinator | None = coordinator

        super().__init__(
            name=name,
            description=description,
            handler=self._dispatch_entry,
            parameters=parameters,
            concurrent=concurrent,
            background=True,
            active=active,
            chat_scope=chat_scope,
            handler_module_path=self.__class__.__module__,
        )

    @property
    def coordinator(self) -> BackgroundTaskCoordinator:
        """获取绑定的后台任务协调器(测试可注入，生产环境走容器单例)"""
        if self._injected_coordinator is not None:
            return self._injected_coordinator
        return get_background_coordinator()

    @property
    def quota_category(self) -> str:
        """并发配额分类名，默认等于工具名 ``self.name``"""
        return self.name

    def get_concurrency_quota(self) -> ConcurrencyQuota | None:
        """返回当前并发配额限制(子类可动态从配置读取；返回 ``None`` 表示不限制)"""
        return ConcurrencyQuota()

    def get_notify_debounce_seconds(self) -> float | None:
        """返回同会话统一通知防抖秒数(``None`` 使用协调器默认值)"""
        return None

    @abstractmethod
    async def prepare_jobs(
        self,
        *,
        message_data: atriMessageEvent,
        **kwargs: Any,
    ) -> list[BackgroundJobSpec] | str:
        """校验工具参数并构建待运行的任务规格列表

        Args:
            message_data: 触发本次调用的消息上下文信封
            **kwargs: 除 ``background`` / ``immediate_notify`` 外的工具业务参数

        Returns:
            - ``list[BackgroundJobSpec]``：待提交后台/并行执行的 1 个或多个任务规格；
            - ``str``：参数校验失败或无需启动任务时直接返回给模型的提示文本
        """
        ...

    async def on_jobs_started(
        self,
        jobs: list[BackgroundJob],
        *,
        message_data: atriMessageEvent,
        background: bool,
        immediate_notify: bool,
    ) -> None:
        """任务成功通过配额预占并启动后的可选钩子(例如向聊天界面发送合并转发启动卡片)"""
        return None

    def format_job_notify_block(self, job: BackgroundJob) -> str:
        """自定义单个任务在完成通知中的文本块(子类可覆写)"""
        return job.render_default_notify_block()

    def format_launch_receipt(
        self,
        jobs: list[BackgroundJob],
        *,
        immediate_notify: bool,
        coordinator: BackgroundTaskCoordinator,
    ) -> str:
        """标准后台启动回执：立刻告知主模型已执行、分配的 ID、当前并行状态与通知策略"""
        session_key = jobs[0].origin.session_key
        barrier_active = coordinator.active_barrier_count(session_key)
        cat_session_running = coordinator.running_count(self.quota_category, session_key)
        cat_global_running = coordinator.running_count(self.quota_category)
        quota = self.get_concurrency_quota()

        lines: list[str] = []
        if len(jobs) == 1:
            j = jobs[0]
            label_part = f"({j.label})" if j.label else ""
            lines.append(
                f"[后台任务已启动] 工具={self.name}, job_id={j.job_id}{label_part}"
            )
        else:
            lines.append(
                f"[后台并行任务已批量启动] 工具={self.name}, 本次启动 {len(jobs)} 个任务："
            )
            for idx, j in enumerate(jobs, 1):
                label_part = f" [{j.label}]" if j.label else ""
                summary_preview = (j.summary or "").strip().replace("\n", " ")
                if len(summary_preview) > 60:
                    summary_preview = summary_preview[:60] + "..."
                suffix = f" — {summary_preview}" if summary_preview else ""
                lines.append(f"  {idx}. job_id={j.job_id}{label_part}{suffix}")

        if quota is not None:
            sess_cap = f"{cat_session_running}/{quota.max_per_session}" if quota.max_per_session > 0 else str(cat_session_running)
            glob_cap = f"{cat_global_running}/{quota.max_global}" if quota.max_global > 0 else str(cat_global_running)
            lines.append(f"当前并行状态: 本会话运行中 {sess_cap}，全局运行中 {glob_cap}")

        if immediate_notify:
            lines.append(
                "通知模式: 立即通知(immediate_notify=true,每个任务完成后将立即单独回调通知当前会话)"
            )
        else:
            lines.append(
                f"通知模式: 统一汇总通知(当前会话共有 {barrier_active} 个待汇总后台任务在运行；"
                "若运行期间继续创建新的统一通知任务，系统会自动等待全部运行完成后一次性合并汇报)"
            )
        lines.append("当前工具调用已立即返回，请先正常结束本轮或处理其他非依赖事项，无需重复轮询")
        return "\n".join(lines)

    def format_foreground_result(self, jobs: list[BackgroundJob]) -> str | CallToolResult:
        """``background=False`` 前台等待完成时的标准返回文本或结构化 CallToolResult"""
        if len(jobs) == 1:
            job = jobs[0]
            if isinstance(job.raw_result, CallToolResult):
                return job.raw_result
            if job.status is TaskExecutionStatus.COMPLETED:
                return job.result_text
            return f"[{self.tool_display_name}执行{job.status.label}] {job.result_text or job.error_text or ''}".strip()

        blocks = [self.format_job_notify_block(j) for j in jobs]
        return f"[{self.tool_display_name} 前台并行执行完成(共 {len(jobs)} 项)]\n\n" + "\n\n".join(blocks)

    async def _dispatch_entry(
        self,
        message_data: atriMessageEvent,
        **kwargs: Any,
    ) -> str | CallToolResult:
        """绑定给 ``LocalTool.handler`` 的统一入口(签名含 ``message_data`` 以兼容上下文自动注入)"""
        raw_bg = kwargs.pop("background", self.default_background)
        background = _coerce_bool(raw_bg, self.default_background) if self.allow_foreground else True

        raw_imm = kwargs.pop("immediate_notify", False)
        immediate_notify = _coerce_bool(raw_imm, False) if self.allow_immediate_notify_override else False

        if message_data is None and background:
            return (
                f"[{self.name} 执行失败] 后台模式依赖聊天会话上下文(message_data)以在完成后回流通知，"
                "无会话环境下请显式传 background=false 使用前台模式"
            )

        prepared = await self.prepare_jobs(message_data=message_data, **kwargs)
        if isinstance(prepared, str):
            return prepared
        if not prepared:
            return f"[{self.name} 执行失败] 未生成任何可执行的任务"

        origin = BackgroundOrigin.from_message_data(message_data)
        coord = self.coordinator
        try:
            jobs = coord.submit_batch(
                category=self.quota_category,
                tool_display_name=self.tool_display_name,
                origin=origin,
                specs=prepared,
                quota=self.get_concurrency_quota(),
                background=background,
                immediate_notify=immediate_notify,
                debounce_seconds=self.get_notify_debounce_seconds(),
                id_prefix=self.id_prefix,
                format_block=self.format_job_notify_block,
            )
        except ConcurrencyLimitExceeded as exc:
            return f"[{self.name} 并行受限] {exc}"

        async def _safe_run_started_hook() -> None:
            try:
                await self.on_jobs_started(
                    jobs,
                    message_data=message_data,
                    background=background,
                    immediate_notify=immediate_notify,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                coord._log.warning(f"{self.name}.on_jobs_started 钩子执行异常(不影响主任务): {exc}")

        if background:
            # 后台模式下启动钩子（如发送合并转发启动卡片）异步非阻塞派发，
            # 保证工具调用真正立即返回回执，杜绝因发卡慢导致完成通知先于工具回执返回引发自我抢占
            coord.track_background_task(
                _safe_run_started_hook(),
                name=f"bg-started-hook-{self.name}-{jobs[0].job_id}",
            )
            return self.format_launch_receipt(
                jobs,
                immediate_notify=immediate_notify,
                coordinator=coord,
            )

        await _safe_run_started_hook()
        await coord.wait_jobs(jobs)
        return self.format_foreground_result(jobs)
