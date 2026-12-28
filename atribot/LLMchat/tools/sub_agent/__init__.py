"""支持后台标准协议的并行子代理工具（sub_agent）

继承通用后台工具标准基类 :class:`BackgroundTool`：
- **默认后台异步执行（``background=True``）**：调用后立刻返回生成的任务 ID、当前会话并行状态与通知策略提示；
  也可显式传 ``background=False`` 在前台阻塞等待结果
- **高并行支持**：
  - 主模型可在同一轮多次并发调用 ``sub_agent``；
  - 也可通过 ``tasks`` 字符串列表在单次调用中启动单个或批量并行启动多个独立子代理任务
- **默认统一通知 & 可选单项立即通知**：
  - 默认 ``immediate_notify=False``：若当前会话同时有多个子代理（或其他统一通知后台任务）正在运行，
    或在某个子代理运行中途又创建了新的子代理，系统会自动等待该会话所有活跃任务**全部完成**后一次性合并汇总通知；
  - 显式设 ``immediate_notify=True``：本次创建的子代理一完成立即单独回调通知当前会话
- **严格并发数量保护**：
  - 全局最大并行数 ``model.sub_agent.max_concurrent_global``（默认 8）；
  - 单会话最大并行数 ``model.sub_agent.max_concurrent_per_session``（默认 4）；
  - 超出上限时在事件循环内原子拒绝并给出可用槽位提示
"""
import inspect
import logging
from logging import Logger
from typing import Any

from atribot.common_utils import derive_chat_api_user_id, sub_agent_api_user_id
from atribot.core.atri_config import atriConfig
from atribot.core.config_schema import SubAgentRuntimeConfig
from atribot.core.service_container import container
from atribot.core.type.bot_types import atriMessageEvent
from atribot.core.type.context_types import RunFinishReason, TaskExecutionStatus
from atribot.LLMchat.agent.agent_data import AgentData
from atribot.LLMchat.agent.context.context import AgentContext
from atribot.LLMchat.agent.context.summarize_compression import SummaryCompressionStrategy
from atribot.LLMchat.agent.context.tool_truncate_compression import ToolTruncateCompressionStrategy
from atribot.LLMchat.agent.runners.response import AgentEventType, RunSummary
from atribot.LLMchat.agent.runners.subagent.sub_agent_runner import SubAgentRunner
from atribot.LLMchat.MCP.background_tool import (
    BackgroundJob,
    BackgroundJobSpec,
    BackgroundTaskCoordinator,
    BackgroundTool,
    ConcurrencyQuota,
)
from atribot.LLMchat.MCP.tool_calls import ToolCalls
from atribot.LLMchat.skills.skills_manager import SkillsManager

SUB_AGENT_SYSTEM_PROMPT: str = (
    "你是助手的子代理，负责独立、高效地执行主助手委派给你的具体子任务\n"
    "\n"
    "## 行为准则\n"
    "1. 专注于被分配的子任务，不要偏离主题或做无关操作（可能同时有其他并行子代理在处理相邻任务）\n"
    "2. 充分利用你可以调用的工具来收集信息、执行操作、验证结果\n"
    "3. 遇到不确定的情况时，基于已有信息做出最佳判断，不要向用户反复确认\n"
    "4. 任务完成后，给出简洁明了的结论或摘要，包含关键发现、数据与结果\n"
    "\n"
    "## 输出要求\n"
    "- 完成后输出任务的核心结论，结构清晰易读，便于主助手直接汇总\n"
    "- 如果任务无法完成，说明原因并给出已获取的部分信息\n"
    "- 不要在无关细节上过度展开，保持回复精炼\n"
)


def _get_logger() -> Logger:
    try:
        return container.get_by_type(Logger).getChild("SubAgentTool")
    except Exception:
        return logging.getLogger("atri-bot.SubAgentTool")


def _get_runtime_cfg() -> SubAgentRuntimeConfig:
    if container.exists("config"):
        cfg = container.get("config")
        if isinstance(cfg, atriConfig):
            return cfg.model.sub_agent
        # 兼容单测中构造的不含 sub_agent 段的 SimpleNamespace 桩对象
        model_sec = cfg.model if hasattr(cfg, "model") else None
        if model_sec is not None and hasattr(model_sec, "sub_agent"):
            return model_sec.sub_agent
    return SubAgentRuntimeConfig()


class SubAgentTool(BackgroundTool):
    """继承 :class:`BackgroundTool` 标准的并行子代理工具实现"""

    PROPERTIES: dict[str, Any] = {
        "tasks": {
            "type": "array",
            "description": (
                "要委托给子代理并行执行的任务描述列表（单个任务也请放入列表，每个元素为一个独立子任务的详细描述字符串；"
                "应包含任务目标、具体要求与约束条件、期望的输出格式，如需处理文件请指明文件名）"
            ),
            "items": {"type": "string"},
            "minItems": 1,
        },
    }

    DESCRIPTION: str = (
        "委托一个或多个复杂、多步骤的独立子任务给子代理并行执行"
        "子代理拥有独立的上下文、工具集和 LLM 交互循环，可进行深度检索、资料搜集、代码分析或多步推理"
        "默认在后台异步运行(调用后立刻返回已启动回执与 job_id):"
        "若同时启动多个子代理、或在子代理运行期间又创建新的子代理，默认会等待当前会话所有活跃子代理全部完成后统一合并通知；"
        "也可将 immediate_notify 设为 true 让该子代理完成后立即单独通知，或将 background 设为 false 在前台同步等待结果"
    )

    def __init__(self, coordinator: BackgroundTaskCoordinator | None = None) -> None:
        super().__init__(
            name="sub_agent",
            tool_display_name="子代理(sub_agent)",
            id_prefix="sa",
            description=self.DESCRIPTION,
            properties=self.PROPERTIES,
            required=["tasks"],
            default_background=True,
            allow_foreground=True,
            allow_immediate_notify_override=True,
            concurrent=True,
            coordinator=coordinator,
        )

    def get_concurrency_quota(self) -> ConcurrencyQuota:
        rt = _get_runtime_cfg()
        return ConcurrencyQuota(
            max_global=rt.max_concurrent_global,
            max_per_session=rt.max_concurrent_per_session,
        )

    def get_notify_debounce_seconds(self) -> float:
        rt = _get_runtime_cfg()
        return max(0.0, rt.notify_debounce_ms / 1000.0)

    @staticmethod
    def _parse_task_items(tasks: list[Any] | None = None) -> list[str] | str:
        if not isinstance(tasks, list) or not tasks:
            return "子代理执行失败: tasks 参数必须是非空字符串数组"

        items: list[str] = []
        for idx, entry in enumerate(tasks, 1):
            if not isinstance(entry, str):
                return f"子代理执行失败: tasks 第 {idx} 项必须是任务描述字符串"
            t_str = entry.strip()
            if not t_str:
                return f"子代理执行失败: tasks 第 {idx} 项的任务描述不能为空"
            items.append(t_str)

        return items

    @staticmethod
    def _resolve_model_and_preset(log: Logger) -> tuple[str, str, str | None, bool] | str:
        """解析子代理使用的 (model_name, supplier_name, tool_preset, user_global_context)"""
        if not container.exists("config"):
            return "子代理执行失败: 系统配置服务未初始化"

        config: atriConfig = container.get("config")
        agency_cfg = config.model.agency_Agent
        if agency_cfg.model_name:
            model_name = agency_cfg.model_name
            supplier_name = agency_cfg.supplier
        else:
            summarize_cfg = config.model.memory.summarize_model
            model_name = summarize_cfg.model_name
            supplier_name = summarize_cfg.supplier
            log.info(f"未配置 model.agency_Agent, 回退到 summarize_model 模型: {model_name}")

        if not model_name:
            return "子代理执行失败: 配置中未找到有效的模型名称"

        if "agency_Agent" in config.tool_presets:
            tool_preset: str | None = "agency_Agent"
        else:
            log.warning("config.json 中未配置 agency_Agent 工具预设，子代理将无工具可用")
            tool_preset = None

        return (
            model_name,
            supplier_name,
            tool_preset,
            bool(config.model.connect.user_global_context),
        )

    async def prepare_jobs(
        self,
        *,
        message_data: atriMessageEvent,
        tasks: list[Any] | None = None,
        **_: Any,
    ) -> list[BackgroundJobSpec] | str:
        parsed = self._parse_task_items(tasks=tasks)
        if isinstance(parsed, str):
            return parsed

        log = _get_logger()
        resolved = self._resolve_model_and_preset(log)
        if isinstance(resolved, str):
            return resolved
        model_name, supplier_name, tool_preset, user_global_context = resolved

        rt = _get_runtime_cfg()
        effective_turns = max(1, rt.default_max_turns)
        effective_timeout = float(rt.task_timeout_seconds) if rt.task_timeout_seconds > 0 else None

        multi = len(parsed) > 1
        specs: list[BackgroundJobSpec] = []
        for idx, task_str in enumerate(parsed, 1):
            label = f"子任务#{idx}" if multi else ""

            def _make_coro(t_text: str):
                async def _exec(job: BackgroundJob) -> str:
                    return await self._execute_single_sub_agent(
                        job=job,
                        task_text=t_text,
                        message_data=message_data,
                        model_name=model_name,
                        supplier_name=supplier_name,
                        tool_preset=tool_preset,
                        user_global_context=user_global_context,
                        max_turns=effective_turns,
                        log=log,
                    )

                return _exec

            specs.append(
                BackgroundJobSpec(
                    coro_factory=_make_coro(task_str),
                    label=label,
                    summary=task_str,
                    timeout_seconds=effective_timeout,
                    metadata={
                        "max_turns": effective_turns,
                        "model_name": model_name,
                        "supplier_name": supplier_name,
                    },
                )
            )
        return specs

    async def on_jobs_started(
        self,
        jobs: list[BackgroundJob],
        *,
        message_data: atriMessageEvent,
        background: bool,
        immediate_notify: bool,
    ) -> None:
        if message_data is None or not hasattr(message_data, "deliver_merge_text"):
            return

        mode_str = (
            "后台运行（单个完成立即通知）"
            if (background and immediate_notify)
            else ("后台运行（全部完成统一汇总通知）" if background else "前台等待执行")
        )
        if len(jobs) == 1:
            j = jobs[0]
            card_msg = f"模式: {mode_str}\n任务:\n[{j.job_id}]\n{j.summary}"
            source_title = "子代理正在执行任务"
        else:
            parts = [f"模式: {mode_str}（并行启动 {len(jobs)} 个子代理）"]
            for idx, j in enumerate(jobs, 1):
                head = f"{idx}. [{j.job_id}]" + (f" {j.label}" if j.label else "")
                parts.append(f"{head}\n{j.summary}")
            card_msg = "\n\n".join(parts)
            source_title = f"并行启动 {len(jobs)} 个子代理任务"

        maybe_coro = message_data.deliver_merge_text(message=card_msg, source=source_title)
        if inspect.isawaitable(maybe_coro):
            await maybe_coro

    def format_job_notify_block(self, job: BackgroundJob) -> str:
        status_label = job.status.label
        title = f" [{job.label}]" if job.label else ""
        steps_used = job.metadata.get("steps_used")
        step_info = f"，轮数 {steps_used}" if steps_used is not None else ""
        task_preview = (job.summary or "").strip().replace("\n", " ")
        if len(task_preview) > 140:
            task_preview = task_preview[:140] + "..."

        body = (job.result_text or job.error_text or "子代理未产出有效结果").strip()
        return (
            f"### 子代理 `{job.job_id}`{title}\n"
            f"- 状态: {status_label}（耗时 {job.duration_seconds:.1f}s{step_info}）\n"
            f"- 委派任务: {task_preview}\n"
            f"- 返回结论:\n{body}"
        )

    async def _execute_single_sub_agent(
        self,
        *,
        job: BackgroundJob,
        task_text: str,
        message_data: atriMessageEvent,
        model_name: str,
        supplier_name: str,
        tool_preset: str | None,
        user_global_context: bool,
        max_turns: int,
        log: Logger,
    ) -> str:
        log.info(
            f"子代理启动 [{job.job_id}] label={job.label!r}: model={model_name}, "
            f"supplier={supplier_name}, tool_preset={tool_preset}, max_turns={max_turns}"
        )

        group_id = getattr(message_data, "group_id", None)
        user_id = getattr(message_data, "user_id", None)
        chat_scope = getattr(message_data, "chat_scope", None) or (
            "group" if group_id is not None else "private"
        )

        context = AgentContext(
            compression_strategies=[
                ToolTruncateCompressionStrategy(),
                SummaryCompressionStrategy(),
            ]
        )
        if message_data is None:
            environment_line = "当前环境是无特定聊天会话的独立后台/前台任务模式"
        elif group_id is not None:
            environment_line = f"当前环境是群聊,群号是:{group_id}"
        else:
            environment_line = f"当前环境是与用户 {user_id} 的一对一私聊"

        system_prompt = SUB_AGENT_SYSTEM_PROMPT + environment_line
        try:
            skills_prompt = container.get_by_type(SkillsManager).prompt
            if skills_prompt:
                system_prompt += f"\n\n{skills_prompt}"
        except Exception:
            pass

        if tool_preset and container.exists("ToolCalls"):
            try:
                tool_calls_mgr = container.get_by_type(ToolCalls)
                deferred_prompt = tool_calls_mgr.get_deferred_tools_prompt(
                    tool_preset,
                    chat_type=chat_scope if message_data is not None else None,
                )
                if deferred_prompt:
                    system_prompt += f"\n{deferred_prompt}"
            except Exception:
                pass

        context.play_role = system_prompt
        context.add_user_message(content=task_text)

        parent_api_user_id = derive_chat_api_user_id(
            group_id,
            user_id,
            user_global_context,
        )

        agent_data = AgentData(
            context=context,
            model_name=model_name,
            supplier=supplier_name,
            tool_preset=tool_preset,
            kwargs={
                "temperature": 0.3,
                "top_p": 0.90,
                "max_tokens": 32768,
                "tool_choice": "auto",
            },
            user_id=sub_agent_api_user_id(parent_api_user_id),
        )

        runner = SubAgentRunner(agent_data=agent_data, message_data=message_data)

        final_summary: RunSummary | None = None
        partial_summary: RunSummary | None = None
        error_message: str | None = None
        steps_seen = 0

        try:
            async for event in runner.run(max_turns=max_turns):
                etype_name = getattr(event.event_type, "name", "")
                if etype_name == AgentEventType.STEP_SUMMARY.name:
                    steps_seen += 1
                elif etype_name == AgentEventType.RUN_SUMMARY.name:
                    final_summary = event
                elif etype_name == AgentEventType.ERROR.name:
                    error_message = getattr(event, "error_message", str(event))
                    if getattr(event, "partial_summary", None) is not None:
                        partial_summary = event.partial_summary
                    log.error(f"子代理 [{job.job_id}] 运行出错: {error_message}")
        except Exception as exc:
            job.metadata["steps_used"] = steps_seen
            job.status = TaskExecutionStatus.FAILED
            log.exception(f"子代理 [{job.job_id}] 执行异常: {exc}")
            return f"子代理执行失败: {type(exc).__name__}: {exc}"

        job.metadata["steps_used"] = steps_seen

        summary = final_summary if final_summary is not None else partial_summary
        content_text = (summary.total_content or "").strip() if summary is not None else ""
        finish_reason = summary.finish_reason if summary is not None else None

        if error_message or finish_reason == RunFinishReason.ERROR:
            job.status = TaskExecutionStatus.FAILED
            err_desc = error_message or "执行过程中遇到错误"
            if content_text:
                return f"子代理执行中途出错: {err_desc}\n\n[出错前已获取的部分结果]\n{content_text}"
            return f"子代理执行失败: {err_desc}"

        if finish_reason == RunFinishReason.MAX_TURNS:
            if content_text:
                return f"{content_text}\n\n[子代理达到最大轮次 {max_turns}，以上为当前进度下的部分结果]"
            return (
                f"子代理达到最大轮次 ({max_turns})，未能产出最终文本结论"
                f"（已完成 {steps_seen} 轮工具交互，建议拆分任务为更细的子任务）"
            )

        if content_text:
            return content_text

        return "子代理执行完成，但未产出有效结果"


sub_agent_tool = SubAgentTool()
tool = sub_agent_tool
ToolCalls.register_tool_instance(sub_agent_tool)
