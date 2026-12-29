import time
import uuid
from abc import ABC, abstractmethod
from contextlib import suppress
from dataclasses import dataclass, replace
from logging import Logger
from typing import Any, Awaitable, Callable, ClassVar, Coroutine, Dict, List

from atribot.common_utils import (
    derive_chat_api_user_id,
    download_text,
    estimate_tools_tokens,
    extract_json_from_text,
    format_memory_records,
    private_api_user_id,
    url_to_audio_mp3,
    url_to_image_jpeg,
    url_to_video_mp4,
)
from atribot.core.atri_config import atriConfig
from atribot.core.cache.management_chat_example import ChatManager
from atribot.core.platform.onebot.message_event import OneBotMessageEvent
from atribot.core.platform.send_client import SendClientBase
from atribot.core.type.bot_types import MessageEventEnvelope
from atribot.core.type.chat_message_types import (
    FileMessageSegment,
    FileSegment,
    ImageSegment,
    MessageSegment,
    RecordSegment,
    ReplySegment,
    VideoSegment,
)
from atribot.core.type.onebot_event_types import TEXT_LENGTH_LIMIT
from atribot.LLMchat.agent.context.context import ChatContext
from atribot.LLMchat.agent.message import (
    AssistantMessage as AgentAssistantMessage,
)
from atribot.LLMchat.agent.message import (
    MessageBuilder,
    UserMessage,
)
from atribot.LLMchat.agent.message import (
    ToolMessage as AgentToolMessage,
)
from atribot.LLMchat.agent.runners.response import (
    GenerationCompleted,
    StepSummary,
    TextDeltaChunk,
    ToolCallResultChunk,
    ToolCallStartChunk,
)

# from atribot.LLMchat.context_debug import log_context_messages
from atribot.LLMchat.context_hygiene import merge_boundary_user_turns
from atribot.LLMchat.emoji_system import EmojiCore
from atribot.LLMchat.LLM_supervisor import (
    GenerationRequestSimplify,
    GenerationResponse,
    LLMCoordinator,
    LLMSRequestFailed,
)
from atribot.LLMchat.MCP.tool_calls import ToolCalls
from atribot.LLMchat.MCP.tool_model import ToolSet
from atribot.LLMchat.media_context import (
    MediaCapability,
    collapse_tool_media,
    has_media_parts,
    strip_unsupported_media,
)
from atribot.LLMchat.media_processor import MediaProcessor
from atribot.LLMchat.memory.memory_system import MemorySystem
from atribot.LLMchat.memory.user_info_system import UserSystem
from atribot.LLMchat.message_sender import MessageSender
from atribot.LLMchat.model_api.ai_connection_manager import LLMConnectionManager
from atribot.LLMchat.prepare_model_prompt import build_prompt
from atribot.LLMchat.skills.skills_manager import SkillsManager
from atribot.LLMchat.token.token_manage import TokenManager
from atribot.LLMchat.turn_manager import (
    TurnHandle,
    TurnPhase,
    TurnPreempted,
)

TEXT_EXTENSIONS = {
    # 纯文本
    'txt', 'text', 'log', 'md', 'markdown', 'rst',
    # 配置文件
    'json', 'xml', 'yaml', 'yml', 'toml', 'ini', 'cfg', 'conf', 'properties',
    # 数据文件
    'csv', 'tsv', 'jsonl',
    # 文档
    'html', 'htm', 'css',
    # 编程语言
    'py', 'js', 'java', 'c', 'cpp', 'php', 'rb', 'kt', 'sh', 'bash', 'bat', 'cmd', 'ps1', 'sql',
}
IMAGE_EXTENSIONS = {
    'jpg', 'jpeg', 'png', 'gif', 'psd',
}

MESSAGE_DELAY = 1.5  # 多条消息间隔时间
MAX_SINGLE_MESSAGE_LENGTH = 4  # 分条发送长度阈值
LLM_COOLDOWN_THRESHOLD = 5 #间隔时间,防止多条消息同时发送
STRING_LENGTH_LIMIT = 500 #字符串长度限制

@dataclass(slots=True)
class _ActionDispatchState:
    """按步分发 action 的进度（单次聊天调用内使用）"""

    executed: bool = False
    """整次请求是否至少执行过一个有效 action"""
    turn: TurnHandle | None = None
    """本轮句柄，用于发送门校验"""


class ChatBasics(ABC):
    """聊天基类"""

    _model_scope: ClassVar[str] = "group_chat"
    """会话场景对应的 model.<scope> 覆盖段（子类覆盖）"""

    def __init__(
        self,
        llm_supervisor: LLMCoordinator,
        media_processor: MediaProcessor,
        llm_supplier: LLMConnectionManager,
        memory_system: MemorySystem,
        token_manager: TokenManager,
        chat_manager: ChatManager,
        skills_manager: SkillsManager,
        user_system: UserSystem,
        emoji_core: EmojiCore,
        message_sender: MessageSender,
        tool_calls_mgr: ToolCalls,
        config: atriConfig,
        log: Logger,
    ):
        self.model_api_supervisor: LLMCoordinator = llm_supervisor
        self.media_processor = media_processor
        self.supplier: LLMConnectionManager = llm_supplier
        self.memory_system = memory_system
        self.token_manager = token_manager
        self.chat_manager = chat_manager
        self.skills: SkillsManager = skills_manager
        self.user_system = user_system
        self.emoji_core: EmojiCore = emoji_core
        self.message_sender: MessageSender = message_sender
        self.tool_calls: ToolCalls = tool_calls_mgr
        self.config: atriConfig = config
        self.log: Logger = log
        self.build_prompt = build_prompt()

        self._tool_preset_name: str
        """工具预设名"""
        self._tool_chat_type: str
        """会话场景"""
        self._cached_toolset_template: ToolSet | None = None
        """当前预设与会话场景下的工具集模板缓存"""
        self._cached_tool_names: tuple[str, ...] = ()
        """模板工具集的名称元组快照"""
        self._cached_tools_offset: int = 0
        """模板工具集对应的 Token 估算值缓存"""

        self.model_api = None
        """当前生效的模型 API 实例"""
        self.model_name: str = ""
        """当前生效的模型名"""
        self.model_supplier_name: str = ""
        """当前生效的供应商名"""
        self.visual_sense: bool = False
        self.audio_sense: bool = False
        self.video_sense: bool = False
        self.emoji_file_dict: Dict = self.emoji_core.emoji_file_dict
        self.api_order: list[dict[str, str]] = []
        """备用api调用list"""
        self.template_request_simplify: GenerationRequestSimplify
        """构建请求缓存"""

        self._apply_model_config()
        self.config.on_change("model", self._on_model_config_changed)
        self.tool_calls.on_tools_changed(self._invalidate_toolset_cache)

        self.decision_function:Dict[str,Coroutine[Dict]] = {
            "speak" : self.reply_conduct,
            "update" : self.update_conduct,
            "silence" : self.silence_conduct,
            # "use_tools" : self.use_tools_conduct,
        }

    def _invalidate_toolset_cache(self) -> None:
        """工具、预设或全局沙盒环境变更时清空模板缓存，下一轮自动重建"""
        self._cached_toolset_template = None
        self._cached_tool_names = ()
        self._cached_tools_offset = 0

    def _ensure_toolset_cache(self) -> tuple[ToolSet, tuple[str, ...], int]:
        """获取或构建当前全局环境下的工具集模板与默认 Token 偏移缓存。"""
        if self._cached_toolset_template is None:
            template = self.tool_calls.resolve_toolset(
                preset=self._tool_preset_name,
                chat_type=self._tool_chat_type,
            )
            tools = self.tool_calls.get_openai(toolset=template) or []
            self._cached_toolset_template = template
            self._cached_tool_names = tuple(template.names())
            self._cached_tools_offset = estimate_tools_tokens(tools)
        return self._cached_toolset_template, self._cached_tool_names, self._cached_tools_offset

    def _estimate_toolset_tokens(self, round_toolset: ToolSet) -> int:
        """获取工具集的 Token 估算值（未发生 tool_search 增补时直接 O(1) 命中缓存）"""
        _, cached_names, cached_offset = self._ensure_toolset_cache()
        if tuple(round_toolset.names()) == cached_names:
            return cached_offset
        tools = self.tool_calls.get_openai(toolset=round_toolset) or []
        return estimate_tools_tokens(tools)

    def _prepare_round_toolset(self) -> ToolSet:
        """为当前对话轮次返回工具集合独立副本"""
        template, _, _ = self._ensure_toolset_cache()
        return template.copy()

    def _apply_model_config(self) -> bool:
        """按 `_model_scope` 读取供应商/模型并刷新请求模板

        热更新时若新配置指向未加载的供应商/模型(supplier_config.json 的改动需重启），
        只告警并保留当前生效的模型，避免聊天直接失败。

        Returns:
            bool: 是否成功切换到配置中的模型
        """
        supplier_name, model_name = self.config.get_chat_model(self._model_scope)
        connection = self.supplier.connections.get(supplier_name) if supplier_name else None
        model_info = connection.model_dict.get(model_name) if connection is not None else None
        if connection is None or model_info is None:
            message = (
                f"模型配置不可用（{self._model_scope}: supplier={supplier_name!r}, "
                f"model={model_name!r}），请检查 config.model 与 supplier_config.json"
            )
            if not self.model_name:
                raise ValueError(message)
            self.log.warning(f"{message}，继续使用当前模型 {self.model_name}")
            return False

        self.model_supplier_name = supplier_name
        self.model_name = model_name
        self.model_api = connection.connection_object
        self.visual_sense = bool(model_info.get("visual_sense", False))
        self.audio_sense = bool(model_info.get("audio_sense", False))
        self.video_sense = bool(model_info.get("video_sense", False))
        self.api_order = list(self.config.model.standby_model)
        self.template_request_simplify = GenerationRequestSimplify(
            model_api=self.model_api,
            model=model_name,
            supplier_name=supplier_name,
            parameter=self.config.model.chat_parameter,
            messages=None,
            visual_sense=self.visual_sense,
            audio_sense=self.audio_sense,
            video_sense=self.video_sense,
        )
        self.log.info(f"聊天模型已就绪（{self._model_scope}: {supplier_name} / {model_name}）")
        return True

    def _on_model_config_changed(self, _value: Any) -> None:
        """`model` 配置段变更回调：热切换模型与请求模板"""
        self._apply_model_config()

    @abstractmethod
    async def step(self) -> None:
        """主的聊天逻辑处理的全流程"""

    @abstractmethod
    async def prompt_structure(self) -> MessageBuilder:
        """模型的提示词构建"""

    @abstractmethod
    def _static_rules(self) -> str:
        """场景相关的纯静态决策规则"""

    def _render_stored_user_message(self, handle: TurnHandle) -> str:
        """把本轮累积的写回内容渲染成一条共享上下文 user 消息"""
        return handle.user_message

    def _build_increment_messages(
        self,
        inherited: ChatContext | None,
        prompt: MessageBuilder | ChatContext,
        uid: str,
    ) -> ChatContext:
        """把继承的增量上下文与本轮提示合成本轮的 ``increment_messages``（``ChatContext``）

        被抢占轮次的增量上下文原样排在前（多模态内容不改写），本轮提示接在
        最后；接缝处两条都是 ``UserMessage`` 时合并成一条，避免连续两个 user。

        Args:
            inherited: 从被抢占轮次继承的增量上下文
            prompt: 本轮提示（``MessageBuilder`` 或 ``ChatContext``）
            uid: 本轮唯一标识

        Returns:
            ChatContext: 本轮独占的增量上下文实例
        """
        if isinstance(prompt, MessageBuilder):
            prompt_ctx = ChatContext()
            prompt.build_and_add(prompt_ctx)
        else:
            prompt_ctx = prompt.copy()

        if not inherited or not len(inherited):
            return prompt_ctx
        self.log.info(f"[{uid}]继承上一轮增量消息 {len(inherited)} 条")
        return merge_boundary_user_turns(inherited, prompt_ctx)

    async def _build_turn_request(
        self,
        *,
        shared_context: ChatContext,
        increment_messages: ChatContext,
        event: MessageEventEnvelope,
        round_toolset: ToolSet,
        handle: TurnHandle,
        api_user_id: str | None = None,
    ) -> GenerationRequestSimplify:
        """统一构造请求对象：``messages`` 与 ``increment_messages`` 均为 ``ChatContext``

        Args:
            shared_context: 共享聊天历史上下文
            increment_messages: 本轮独占的增量上下文
            event: 触发本轮的消息事件信封
            round_toolset: 本轮可用工具集合
            handle: 本轮执行句柄
            api_user_id: 可选的供应商侧用户隔离标识

        Returns:
            GenerationRequestSimplify: 可直接交由 ``LLMCoordinator`` 执行的请求对象
        """
        static_prompt = self._build_static_system_prompt()
        tools_offset = self._estimate_toolset_tokens(round_toolset)
        async with shared_context.async_lock:
            shared_context.static_prompt = static_prompt
            shared_context.token_offset = tools_offset
        return replace(
            self.template_request_simplify,
            increment_messages=increment_messages,
            messages=shared_context,
            message_data=event,
            tool_json=round_toolset,
            user_id=api_user_id,
            preempt=handle.preempt,
        )

    async def _commit_turn(
        self,
        shared: ChatContext,
        *,
        user_message: str,
        response: GenerationResponse,
        turn: TurnHandle | None = None,
        round_toolset: ToolSet | None = None,
    ) -> None:
        """把本轮增量合并回共享上下文，并更新上次 API 总 Token（无 API 值时使用估算 + 工具修正值）

        Args:
            shared: 共享上下文
            user_message: 跨轮累积的纯文本 user 消息
            response: 本轮响应
            turn: 本轮句柄，被抢占的轮次不写回
            round_toolset: 本轮请求使用的工具集（无 API 值时作为估算修正量）
        """
        stored_user = UserMessage(content=user_message)
        stored_steps = collapse_tool_media([
            msg
            for msg in response.messages
            if isinstance(msg, (AgentAssistantMessage, AgentToolMessage))
        ])

        async with shared.async_lock:
            if not self.chat_manager.turns.is_current(turn):
                #等待锁期间可能已被同上下文的新消息抢占，交回增量给下一轮
                self.log.info(
                    f"轮次在提交前被抢占，保留 {len(response.messages)} 条增量消息交给下一轮"
                )
                raise TurnPreempted(response)
            shared.append(stored_user)
            shared.extend(stored_steps)
            if round_toolset is not None:
                shared.token_offset = self._estimate_toolset_tokens(round_toolset)
            shared.update_api_tokens(response.metadata)

    async def _finish_turn(
        self,
        handle: TurnHandle,
        *,
        shared_context: ChatContext,
        response: GenerationResponse,
        event: MessageEventEnvelope,
        uid: str,
        dispatch_state: _ActionDispatchState,
        done_label: str,
        request: GenerationRequestSimplify | None = None,
    ) -> None:
        """轮次收尾：发送门校验 → 兜底分发 → 写回上下文并校准参考 Token → 记账

        Args:
            handle: 本轮句柄
            shared_context: 共享上下文
            response: 本轮响应
            event: 触发本轮的事件（记账用其 user_id/group_id）
            uid: 本轮唯一标识
            dispatch_state: 按步分发进度
            done_label: 结束日志的文案
            request: 本轮使用的请求对象（用于校准参考 Token）
        """
        if not self.chat_manager.turns.is_current(handle):
            self.log.info(f"[{uid}]轮次已被抢占，增量消息交给下一轮")
            raise TurnPreempted(response)

        handle.phase = TurnPhase.FINISHING
        await self._finalize_response_actions(response, event, uid, dispatch_state)
        await self._commit_turn(
            shared_context,
            user_message=self._render_stored_user_message(handle),
            response=response,
            turn=handle,
            round_toolset=request.tool_json if request is not None else None,
        )

        if response.reasoning_content:
            self.log.info(f"[{uid}]推理内容:\n{''.join(response.reasoning_content)}")

        self.log.info(f"[{uid}]{done_label}")

        user_id = event.user_id
        group_id = event.group_id
        await self._after_turn_usage(
            response=response,
            uid=uid,
            user_id=user_id,
            group_id=group_id,
        )

    async def _after_turn_usage(
        self,
        *,
        response: GenerationResponse,
        uid: str,
        user_id: int | None,
        group_id: int | None,
    ) -> None:
        """轮次收尾：记录 token 用量与缓存命中（上下文检查与总结压缩统一在每次请求前完成）"""
        usage = response.metadata or {}
        total_usage = response.total_usage or usage
        if prompt_tokens := total_usage.get("prompt_tokens"):
            self.log.info(
                f"[{uid}]提示词缓存命中 {total_usage.get('cache_hit_tokens', 0)}/{prompt_tokens}"
            )

        if any(total_usage.get(key) for key in ("prompt_tokens", "completion_tokens", "cache_hit_tokens")):
            try:
                await self.token_manager.record_token_usage(
                    user_id=user_id,
                    group_id=group_id,
                    prompt_tokens=total_usage.get("prompt_tokens", 0),
                    completion_tokens=total_usage.get("completion_tokens", 0),
                    cache_hit_tokens=total_usage.get("cache_hit_tokens", 0),
                    model_name=response.model,
                )
            except Exception as e:
                self.log.error(f"[{uid}]记录token使用失败: {e}")

    @staticmethod
    def _format_stored_message(
        prompt: str,
        group_id: int | None = None,
        user_id: int | None = None,
        body: str = "",
    ) -> str:
        """构造写入历史的精简 user 消息,带上群号/用户等状态以便后续回看时定位来源

        发送给模型的是完整提示词,这里只保留触发原因与消息本体,不重复存储每轮都重新构造的内容
        """
        attrs = ""
        if group_id:
            attrs += f" group_id=\"{group_id}\""
        if user_id:
            attrs += f" user_id=\"{user_id}\""
        text = f"<context{attrs}><prompt>{prompt}</prompt></context>"
        return f"{text}\n{body}" if body else text

    def _build_static_system_prompt(self) -> str:
        """构建追加在人设后的静态 system 文本"""
        parts = [
            self.skills.prompt,
            self.tool_calls.get_deferred_tools_prompt(
                self._tool_preset_name,
                chat_type=self._tool_chat_type,
            ),
            self._static_rules(),
        ]
        return "\n\n".join(p for p in parts if p)

    @abstractmethod
    async def send_reply_message_separator(self) -> None:
        """模型响应结束最终回复的阶段"""

    @abstractmethod
    async def trigger_internal_thought(
        self,
        custom_prompt: str,
        event: MessageEventEnvelope,
    ) -> None:
        """系统内部触发思考的入口"""

    async def reply_conduct(self, response_json: Dict, event: MessageEventEnvelope):
        """发送消息"""
        ...
    
    async def use_tools_conduct(self, response_json:Dict, event:MessageEventEnvelope)->None:
        self.log.info(f"LLM决定调用工具理由:{response_json.get("reason")}")

    async def update_conduct(self, response_json: Dict, event: MessageEventEnvelope) -> None:
        """更新用户信息（通用）"""
        self.log.info(f"LLM决定更新用户信息理由:{response_json.get('reason')}")

        if user_id := response_json.get("user_id"):
            user_id = int(user_id)
        else:
            user_id = event.user_id

        update_field = response_json.get("update_field")
        
        if isinstance(update_field, dict):
            if await self.user_system.update_user_info(
                user_id=user_id,
                current_info=await self.user_system.get_user_info(user_id),
                new_info_json=update_field,
            ):
                self.log.info(f"用户信息更新成功!user_id:{user_id}")
            else:
                self.log.info(f"用户信息无变化无需更新!user_id:{user_id}")
        else:
            self.log.warning(
                f"忽略无效的 update_field(期望 dict,实际 {type(update_field).__name__}):"
                f" user_id={user_id} value={update_field}"
            )
            return

    async def silence_conduct(self, response_json: Dict, event: MessageEventEnvelope) -> None:
        """保持沉默（通用）"""
        self.log.info(f"LLM决定静默理由:{response_json.get('reason')}")

    async def _dispatch_response_texts(
        self,
        texts: List[str],
        event: MessageEventEnvelope,
        uid: str,
    ) -> bool:
        """解析并分发若干段模型输出中的 action 决策

        支持响应结构:
        - {"actions": [{...}, ...]}: 逐个分发列表中的 action（若 actions 为单个 dict 自动包装）
        - {"decision": ...}: 整体作为单个 action 分发

        Returns:
            是否至少执行了一个有效 action
        """
        executed = False

        async def execute_action(action: Any) -> None:
            nonlocal executed
            if not isinstance(action, dict):
                self.log.warning(f"[{uid}]忽略非字典类型的action元素:{type(action).__name__}={action!r}")
                return
            decision = action.get("decision")
            if isinstance(decision, str):
                decision = decision.strip()
            if decision:

                if fun := self.decision_function.get(decision):

                    await fun(action, event)
                    executed = True

                else:
                    self.log.error(f"[{uid}]无效decision:{action}")

            else:
                self.log.error(f"[{uid}]返回json错误:{action}")

        for response_json in (extract_json_from_text(s) for s in texts if s != ""):

            if isinstance(response_json, dict):

                if "actions" in response_json:
                    raw_actions = response_json.get("actions")
                    if isinstance(raw_actions, dict):
                        await execute_action(raw_actions)
                    elif isinstance(raw_actions, list):
                        for action in raw_actions:
                            await execute_action(action)
                    elif raw_actions:
                        self.log.error(f"[{uid}]actions字段类型无效:{type(raw_actions).__name__}")
                else:
                    await execute_action(response_json)

            elif response_json:
                self.log.error(f"[{uid}]返回json解析不正确:{type(response_json)}")

        return executed

    async def _on_step_summary(
        self,
        summary: StepSummary,
        uid: str,
        event: MessageEventEnvelope | None,
        dispatch_state: _ActionDispatchState | None,
    ) -> None:
        """单步完成即解析分发该步的 actions(失败不影响后续生成）"""
        if (
            not summary.content
            or event is None
        ):
            return

        turn = dispatch_state.turn if dispatch_state is not None else None
        if not self.chat_manager.turns.is_current(turn):
            #发送门：本轮已被同上下文的新消息抢占，旧轮次的后续步骤不再对外发送
            self.log.info(f"[{uid}]第{summary.step_index}步属于被抢占的轮次，跳过发送")
            return

        if summary.is_final and turn is not None:
            turn.phase = TurnPhase.FINISHING

        event.set_extra("chat_turn", turn)

        executed = False
        try:
            executed = await self._dispatch_response_texts(
                [summary.content], event, uid
            )
        except Exception as e:
            self.log.exception(
                f"[{uid}]第{summary.step_index}步 action 分发失败: {e}"
            )

        if dispatch_state is not None:
            dispatch_state.executed = dispatch_state.executed or executed

    async def _finalize_response_actions(
        self,
        response: GenerationResponse,
        event: MessageEventEnvelope,
        uid: str,
        dispatch_state: _ActionDispatchState | None = None,
    ) -> None:
        """收尾提示：无任何有效 action 时发送兜底原文"""
        if not self.chat_manager.turns.is_current(
            dispatch_state.turn if dispatch_state else None
        ):
            return

        if not (dispatch_state and dispatch_state.executed):
            await self._send_unparseable_fallback(uid, event, "".join(response.reply_text))

    async def _send_unparseable_fallback(
        self,
        uid: str,
        event: MessageEventEnvelope,
        raw_text: str,
    ) -> None:
        """整轮响应无任何有效 action 时，向用户发送兜底提示

        群聊与私聊均使用合并转发消息，防止长消息刷屏
        """
        message = f"uid:{uid}\n模型返回无法解析的格式:\n{raw_text}"
        try:
            if event.group_id:
                await event.send_client.send_group_merge_text(
                    group_id=event.group_id,
                    message=message,
                    source="模型返回无法解析的格式",
                )
            else:
                await event.send_client.send_private_merge_text(
                    qq_id=event.user_id,
                    message=message,
                    source="模型返回无法解析的格式",
                )
        except Exception as e:
            self.log.error(f"发送'模型返回无法解析的格式'兜底消息失败: {e}")

    async def _request_model_with_fallback_(
        self,
        request: GenerationRequestSimplify,
        rebuild: Callable[[MediaCapability], Awaitable[MessageBuilder]] | None,
        uid: str,
        scene: str = "群聊天",
        dispatch_state: _ActionDispatchState | None = None,
    ) -> GenerationResponse:
        """尝试模型请求,失败时按备用模型的多模态能力重建负载后降级重试

        增量提示只在包含多模态片段时才需要按目标模型能力重建;
        历史消息中目标模型不支持的片段在构建请求时替换为占位文本。

        Args:
            request (GenerationRequestSimplify): 请求体
            rebuild: 按目标模型能力重建增量提示负载; 增量不含媒体时可为 None
            uid (str): 唯一响应的标识
            scene (str): 日志中的场景名
            dispatch_state: 按步分发进度,跨备用模型尝试共享以避免重复发送

        Returns:
            GenerationResponse: 回复
        """
        primary = MediaCapability(
            visual_sense=request.visual_sense,
            audio_sense=request.audio_sense,
            video_sense=request.video_sense,
        )
        initial_increment_snapshot = request.increment_messages.copy()

        last_error: BaseException | None = None

        try:
            return await self._consume_generation(request, uid, scene, dispatch_state)

        except TurnPreempted:
            self.log.info(f"[{uid}]{scene}轮次被抢占，放弃本轮")
            raise

        except LLMSRequestFailed as e:
            last_error = e
            self.log.exception(f"[{uid}]{scene}请求中途出现了错误:{e}\n尝试备用api!")
            request.generation_response = e.get_response()

        except Exception as e:
            last_error = e
            self.log.exception(f"[{uid}]{scene}出现了错误:{e}\n尝试备用api!")

        increment_cache: dict[MediaCapability, ChatContext] = {}

        request.model_api = None
        request.parameter = { #一个绝大多数模型可用的通用配置
            "temperature":0.1,
            "top_p":0.9,
            "max_tokens": 8192,
            "tool_choice": "auto"
        }

        for parameter in self.api_order:

            supplier = parameter["supplier"]
            model_name = parameter["model_name"]
            self.log.info(f"[{uid}]{scene}正在使用备用api,来自{parameter}")

            try:
                model_info = self.supplier.get_model_information(supplier, model_name)
            except (KeyError, AttributeError) as e:
                self.log.warning(f"[{uid}]备用api{parameter}不可用,跳过: {e}")
                continue

            capability = MediaCapability.from_model_info(model_info)
            self.log.info(
                f"[{uid}]备用api能力 visual_sense={capability.visual_sense} "
                f"audio_sense={capability.audio_sense} video_sense={capability.video_sense}"
            )

            generation_response = request.generation_response
            if capability == primary:
                increment_ctx = initial_increment_snapshot.copy()
            else:
                if not has_media_parts(initial_increment_snapshot):
                    increment_ctx = initial_increment_snapshot.copy()
                elif rebuild is None:
                    increment_ctx = strip_unsupported_media(
                        initial_increment_snapshot, capability
                    )
                else:
                    cached_ctx = increment_cache.get(capability)
                    if cached_ctx is None:
                        try:
                            rebuilt_ctx = ChatContext()
                            (await rebuild(capability)).build_and_add(rebuilt_ctx)
                        except Exception as e:
                            self.log.exception(f"[{uid}]按备用能力重建提示失败,跳过该候选:{e}")
                            continue
                        increment_cache[capability] = rebuilt_ctx
                        cached_ctx = rebuilt_ctx
                    increment_ctx = cached_ctx.copy()

                if generation_response is not None:
                    generation_response = replace(
                        generation_response,
                        messages=strip_unsupported_media(
                            generation_response.messages, capability
                        ),
                    )

            new_request = replace(
                request,
                model=model_name,
                supplier_name=supplier,
                model_api=None,
                increment_messages=increment_ctx,
                messages=request.messages,
                generation_response=generation_response,
                visual_sense=capability.visual_sense,
                audio_sense=capability.audio_sense,
                video_sense=capability.video_sense,
            )

            await self._on_fallback_model(uid, scene, parameter, last_error)

            try:
                return await self._consume_generation(new_request, uid, scene, dispatch_state)
            except TurnPreempted:
                self.log.info(f"[{uid}]{scene}轮次被抢占，放弃本轮")
                raise
            except LLMSRequestFailed as e:
                last_error = e
                self.log.error(f"[{uid}]备用api{parameter}出现了错误!:{e}")
                if e.get_response() is not None:
                    #后续候选接着本次最进度续写，而不是回到最初的部分结果
                    request.generation_response = e.get_response()
            except Exception as e:
                last_error = e
                self.log.error(f"[{uid}]备用api{parameter}出现了错误!:{e}")

        self.log.error(f"[{uid}]{scene}所有备用api出现错误!")
        raise ValueError(f"[{uid}]{scene}所有备用api出现错误!出现这个错误请联系管理员！不要再尝试使用了")

    async def _consume_generation(
        self,
        request: GenerationRequestSimplify,
        uid: str,
        scene: str = "群聊天",
        dispatch_state: _ActionDispatchState | None = None,
    ) -> GenerationResponse:
        """消费 LLM 生成器：实时处理中间事件并返回最终响应

        Raises:
            LLMSRequestFailed: 生成失败(异常内可能携带已产出的部分结果)
        """
        response: GenerationResponse | None = None

        async for event in self.model_api_supervisor.run(request):
            if isinstance(event, GenerationCompleted):
                response = event.response
                continue
            await self._on_generation_event(
                event,
                uid,
                scene,
                (request.parameter or {}).get("stream"),
                request.message_data,
                dispatch_state,
            )

        if response is None:
            raise LLMSRequestFailed(
                RuntimeError("生成器未产出 GenerationCompleted"),
                None,
                custom_message=f"[{uid}]{scene}模型未返回有效响应",
            )
        return response

    async def _on_generation_event(
        self,
        event: Any,
        uid: str,
        scene: str,
        stream_enabled: bool,
        message_event: MessageEventEnvelope | None = None,
        dispatch_state: _ActionDispatchState | None = None,
    ) -> None:
        """中间事件分发入口(子类可覆写做进度展示 / 流式发送)"""
        if isinstance(event, StepSummary):
            await self._on_step_summary(event, uid, message_event, dispatch_state)
        elif isinstance(event, TextDeltaChunk):
            await self._on_text_delta(event.delta, uid, scene, stream_enabled)
        elif isinstance(event, ToolCallStartChunk):
            await self._on_tool_call_start(event.tool_name, event.tool_call_id, uid, scene)
        elif isinstance(event, ToolCallResultChunk):
            await self._on_tool_call_result(
                event.tool_name, event.tool_call_id, event.is_error, uid, scene
            )
        else:
            pass
            # self.log.debug(f"[{uid}]{scene}生成事件:{event.to_dict()}")

    async def _on_text_delta(
        self,
        delta: str,
        uid: str,
        scene: str,
        stream_enabled: bool,
    ) -> None:
        """文本增量钩子 —— 平台增量发送的接入点"""
        if not stream_enabled:
            return
        # TODO(stream): 平台声明支持增量发送后，在此调用 _send_incremental_delta

    async def _on_tool_call_start(
        self,
        tool_name: str,
        tool_call_id: str,
        uid: str,
        scene: str,
    ) -> None:
        """工具调用开始钩子"""
        self.log.debug(f"[{uid}]{scene}工具调用开始:{tool_name}({tool_call_id})")

    async def _on_tool_call_result(
        self,
        tool_name: str,
        tool_call_id: str,
        is_error: bool,
        uid: str,
        scene: str,
    ) -> None:
        """工具调用结果钩子"""
        self.log.debug(
            f"[{uid}]{scene}工具调用结束:{tool_name}({tool_call_id}) error={is_error}"
        )

    def _supports_incremental_send(self, send_client: SendClientBase | None) -> bool:
        """平台是否支持增量流式发送(由 SendClientBase.supports_streaming 声明)"""
        return bool(getattr(send_client, "supports_streaming", False))

    async def _send_incremental_delta(
        self,
        send_client: SendClientBase,
        delta: str,
        *,
        group_id: int | None = None,
        user_id: int | None = None,
    ) -> None:
        """增量发送钩子

        目前没有平台声明 ``supports_streaming``，这里留作扩展点。
        """
        # TODO(stream): 实现平台增量发送(见 SendClientBase.send_stream_delta)
        raise NotImplementedError("当前平台不支持增量流式发送")

    async def _on_fallback_model(
        self,
        uid: str,
        scene: str,
        parameter: dict[str, str],
        error: BaseException | None,
    ) -> None:
        """切换到备用模型时的钩子(可用于指标 / 告警 / UI 提示)"""
        self.log.info(
            f"[{uid}]{scene}切换到备用模型 {parameter.get('supplier')}/"
            f"{parameter.get('model_name')}(前一次错误: {error})"
        )

    def _make_segment_appender(
        self,
        message_builder: MessageBuilder,
        including_pictures: bool,
        including_audios: bool = False,
        including_videos: bool = False,
    ) -> Callable[[List[MessageSegment]], Awaitable[None]]:
        """构建消息片段追加器

        Returns:
            异步片段追加函数,按模型感知能力把图片/音频/视频
            附加为原始内容或文字描述
        """
        if including_pictures:
            async def dispose_img(message: ImageSegment):
                try:
                    result = await url_to_image_jpeg(
                        message.url,
                        file_name=message.file_name,
                        expected_size=message.file_size or None,
                    )
                    message_builder.add_image_base64(result.data, result.mime)
                except Exception as e:
                    self.log.warning(f"图片处理失败 url={message.url}: {e}")
                    message_builder.add_text(f"[CQ:image,summary=图片出现问题,url={message.url}]")
        else:
            async def dispose_img(message: ImageSegment):
                if message.text_description:
                    desc = message.text_description
                else:
                    desc = await self.media_processor.image_to_text(
                        message.url,
                        file_name=message.file_name,
                    )
                    message.text_description = desc
                    self.log.info(f"图像识别文本结果:{desc}")
                message_builder.add_text(f"[CQ:image,summary:{desc},url={message.url}]")

        if including_audios:
            async def dispose_audio(segment: RecordSegment) -> None:
                audio_url = segment.url or segment.file.file
                try:
                    result = await url_to_audio_mp3(
                        audio_url,
                        file_name=segment.file_name,
                    )
                    message_builder.add_audio(result.data, result.fmt)
                except Exception as e:
                    self.log.warning(f"音频下载失败，降级为文本识别: {e}")
                    if segment.text_description:
                        desc = segment.text_description
                    else:
                        desc = await self.media_processor.audio_to_text(audio_url)
                        segment.text_description = desc
                    self.log.info(f"音频识别文本结果:{desc}")
                    message_builder.add_text(f"[CQ:record,summary:{desc},url={segment.url}]")
        else:
            async def dispose_audio(segment: RecordSegment) -> None:
                audio_url = segment.url or segment.file.file
                if segment.text_description:
                    desc = segment.text_description
                else:
                    desc = await self.media_processor.audio_to_text(audio_url)
                    segment.text_description = desc
                    self.log.info(f"音频识别文本结果:{desc}")
                message_builder.add_text(f"[CQ:record,summary:{desc},url={segment.url}]")

        if including_videos:
            async def dispose_video(segment: VideoSegment) -> None:
                video_url = segment.url or segment.file.file
                try:
                    result = await url_to_video_mp4(video_url, segment.file_name)
                    message_builder.add_video_base64(result.data, result.mime)
                except Exception as e:
                    self.log.warning(f"视频处理失败 url={video_url}: {e}")
                    message_builder.add_text(f"[CQ:video,summary:错误内容,url={segment.url}]")
        else:
            async def dispose_video(segment: VideoSegment) -> None:
                video_url = segment.url or segment.file.file
                if segment.text_description:
                    desc = segment.text_description
                else:
                    desc = await self.media_processor.video_to_text(video_url)
                    segment.text_description = desc
                    self.log.info(f"视频识别文本结果:{desc}")
                message_builder.add_text(f"[CQ:video,summary:{desc},url={segment.url}]")

        async def append_segments(segments:List[MessageSegment]) -> None:
            for segment in segments:
                if isinstance(segment, FileMessageSegment):
                    if isinstance(segment, ImageSegment):
                        await dispose_img(segment)
                        continue
                    if isinstance(segment, VideoSegment):
                        await dispose_video(segment)
                        continue
                    if isinstance(segment, RecordSegment):
                        await dispose_audio(segment)
                        continue
                    if isinstance(segment, FileSegment):
                        if segment.file_name and (
                            file_extension := segment.file_name.split('.')[-1].lower()
                        ):
                            if file_extension in IMAGE_EXTENSIONS:
                                await dispose_img(segment)
                                continue
                            elif file_extension in TEXT_EXTENSIONS and segment.url:
                                message_builder.add_text(
                                    f"[CQ:file,file={segment.file_name},content={await download_text(segment.url)}]"
                                )
                                continue

                message_builder.add_text(segment.__str__())

        return append_segments

    async def _append_event_segments(
        self,
        event: MessageEventEnvelope,
        message_builder: MessageBuilder,
        append_segments: Callable[[List[MessageSegment]], Awaitable[None]],
    ) -> None:
        """附加单条消息的片段内容(含引用消息段处理)"""
        Segment = event.event.segments[0]

        quote_message = None

        if isinstance(Segment, ReplySegment):
            if quote_message := await event.send_client.get_msg_details(Segment.message_id):
                message_builder.add_text("<引用消息段>")
                quoted_event = quote_message.event
                quoted_sender = quoted_event.sender or {}
                message_builder.add_text(
                    f"<quoted_message user_id=\"{quoted_event.user_id}\" "
                    f"nickname=\"{quoted_sender.get('nickname', '')}\" "
                    f"time=\"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(quoted_event.time))}\" "
                    f"message_id=\"{quoted_event.message_id}\">"
                )
            else:
                message_builder.add_text("<引用消息段>[引用消息解析失败]</引用消息段>")

        if quote_message:
            await append_segments(quote_message.event.segments)
            message_builder.add_text("</quoted_message></引用消息段>")
            await append_segments(event.event.segments[1:])
        else:
            await append_segments(event.event.segments)

    async def append_message_segments_prompt(
        self,
        event: MessageEventEnvelope,
        message_builder: MessageBuilder,
        including_pictures: bool,
        including_audios: bool = False,
        including_videos: bool = False,
        concise: bool = False,
    ) -> None:
        """为当前用户输入附加结构化的消息片段

        Args:
            concise: 继承上一轮增量上下文时使用的精简模式，
                跳过已存在于上一条 user 消息中的用户信息与最近记忆
        """
        role = event.event.sender.get("role")
        role_line = "" if concise else (f"<group_role>{role}</group_role>" if role != "member" else "")

        if concise:
            message_builder.add_text(
                f"<MESSAGE>"
                f"<user_id>{event.user_id}</user_id>"
                f"<nick_name>{event.event.sender['nickname']}</nick_name>"
                f"<time>{time.strftime('%Y-%m-%d %H:%M:%S')}</time>\n"
                f"<message_id>{event.event.message_id}</message_id>"
                "<user_message>"
            )
        else:
            message_builder.add_text(
                f"最新用户消息:\n<MESSAGE>"
                f"<user_id>{event.user_id}</user_id>"
                f"<nick_name>{event.event.sender['nickname']}</nick_name>"
                f"{role_line}"
                f"<time>{time.strftime('%Y-%m-%d %H:%M:%S')}</time>\n"
                f"<message_id>{event.event.message_id}</message_id>"
                "<user_message>"
            )

        await self._append_event_segments(
            event,
            message_builder,
            self._make_segment_appender(message_builder, including_pictures, including_audios, including_videos),
        )

        message_builder.add_text("</user_message></MESSAGE>")

        if concise:
            return

        message_builder.add_text(f"<current_user_info>{await self.user_system.get_user_info(event.user_id)}</current_user_info>")
        await self._append_recent_memory_snippet(
            message_builder, user_id=event.user_id, text=event.event.pure_text
        )

    async def _append_recent_memory_snippet(
        self,
        message_builder: MessageBuilder,
        *,
        user_id: int | None,
        text: str,
        query_slice: int | None = None,
    ) -> None:
        """当输入纯文本达到长度阈值时，检索用户近期相关记忆并追加到消息构建器。

        Args:
            message_builder: 当前轮次的 LLM 消息构建器实例。
            user_id: 当前发言用户的 QQ 号；为 ``None`` 时跳过检索。
            text: 用于判断长度阈值并参与向量检索的纯文本内容。
            query_slice: 可选，传入时仅截取 ``text[:query_slice]`` 作为检索查询词。
        """
        if len(text) < 5 or user_id is None:
            return
        query_text = text[:query_slice] if query_slice is not None else text
        if recent_memories := await self.memory_system.query_user_recently_memory(
            user_id=user_id,
            text=query_text,
            limit=10,
        ):
            message_builder.add_text(
                f"以下是可能相关的最近记忆片段:<recent_memory_snippet>{format_memory_records(recent_memories)}</recent_memory_snippet>"
            )


class GroupChat(ChatBasics):
    """处理群聊天"""

    _model_scope = "group_chat"

    def __init__(
        self,
        llm_supervisor: LLMCoordinator,
        media_processor: MediaProcessor,
        llm_supplier: LLMConnectionManager,
        memory_system: MemorySystem,
        token_manager: TokenManager,
        chat_manager: ChatManager,
        skills_manager: SkillsManager,
        user_system: UserSystem,
        emoji_core: EmojiCore,
        message_sender: MessageSender,
        tool_calls_mgr: ToolCalls,
        config: atriConfig,
        log: Logger,
    ):
        super().__init__(
            llm_supervisor=llm_supervisor,
            media_processor=media_processor,
            llm_supplier=llm_supplier,
            memory_system=memory_system,
            token_manager=token_manager,
            chat_manager=chat_manager,
            skills_manager=skills_manager,
            user_system=user_system,
            emoji_core=emoji_core,
            message_sender=message_sender,
            tool_calls_mgr=tool_calls_mgr,
            config=config,
            log=log,
        )
        self._tool_preset_name = "group_chat"
        self._tool_chat_type = "group"


    async def step(
        self,
        event: MessageEventEnvelope,
        prompt: str,
        group_id: int,
        on_accepted: Callable[[], Awaitable[None]] | None = None,
    ) -> bool:
        """群聊天用的json处理版的加强版本,会携带消息中图片的位置信息

        同一上下文的新消息会抢占本轮：旧轮次在轮次边界退出并放弃提交，
        已完成的步骤通过 ``TurnHandle.incremental_messages`` 交给后面接管的那一轮。
        连续性抢占上限由 ``turns.submit(enforce_preempt_limit=True)`` 在锁内判定，
        达到上限时本轮不执行并返回 False。

        Args:
            event: 触发本轮的消息事件
            prompt: 触发提示词
            group_id: 群号
            on_accepted: 轮次成功提交后的回调(在等待本轮结束前执行)

        Returns:
            本轮是否被接受执行
        """
        user_id = event.user_id
        uid: str = uuid.uuid4().hex
        conversation_key = self.chat_manager.context_key(group_id=group_id, user_id=user_id)
        turn = await self.chat_manager.turns.submit(
            conversation_key,
            lambda handle: self._run_group_turn(
                handle, event, prompt, group_id, user_id, uid
            ),
            enforce_preempt_limit=True,
        )
        if turn is None:
            return False
        if on_accepted is not None:
            await on_accepted()
        await self.chat_manager.turns.wait_idle(turn)
        return True

    async def _run_group_turn(
        self,
        handle: TurnHandle,
        event: MessageEventEnvelope,
        prompt: str,
        group_id: int,
        user_id: int,
        uid: str,
    ) -> None:
        """群聊单轮执行体"""
        self.log.info(f"[{uid}]群LLM聊天json处理")

        await event.send_client.set_msg_emoji_like(
            message_id = event.event.message_id,
            # emoji_id = 183 #表情:我最可爱
            emoji_id = 66 #爱心❤
        )

        message_builder: MessageBuilder = await self.prompt_structure(
            event=event,
            prompt=prompt,
            group_id=group_id,
            including_pictures=self.visual_sense,
            including_audios=self.audio_sense,
            including_videos=self.video_sense,
            concise=bool(handle.incremental_messages),
        )
        
        round_toolset = self._prepare_round_toolset()
        
        shared_context: ChatContext = await self.get_chat_context(
            group_id = group_id,
            user_id = user_id
        )#以前决策的上下文(只读)

        handle.add_group_message({
            "group_id": group_id,
            "prompt": prompt,
            "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(event.event.time)),
            "message_id": event.event.message_id,
            "user_id": event.user_id,
            "nickname": event.event.sender.get("nickname", ""),
            "sender_card": event.event.sender.get("card", ""),
            "sender_role": event.event.sender.get("role", "member"),
            "content": event.event.cq_code[:TEXT_LENGTH_LIMIT],
            "receive_time": event.receive_time,
        })
        increment_messages = self._build_increment_messages(
            handle.incremental_messages, message_builder, uid
        )
        handle.phase = TurnPhase.REQUESTING
        
        request = await self._build_turn_request(
            shared_context=shared_context,
            increment_messages=increment_messages,
            event=event,
            round_toolset=round_toolset,
            handle=handle,
            api_user_id=derive_chat_api_user_id(
                group_id, user_id, self.chat_manager.user_global_context
            ),
        )
        
        dispatch_state = _ActionDispatchState(turn=handle)

        response = await self._request_model_with_fallback_(
            request = request, 
            rebuild = lambda capability: self.prompt_structure(
                event=event,
                prompt=prompt,
                group_id=group_id,
                including_pictures=capability.visual_sense,
                including_audios=capability.audio_sense,
                including_videos=capability.video_sense,
                concise=bool(handle.incremental_messages),
            ),
            uid = uid,
            dispatch_state = dispatch_state,
        )

        self.log.info(f"[{uid}]模型返回json_list:\n{"".join(response.reply_text)}")

        await self._finish_turn(
            handle,
            shared_context=shared_context,
            response=response,
            event=event,
            uid=uid,
            dispatch_state=dispatch_state,
            done_label="结束json处理!",
            request=request,
        )

    async def trigger_internal_thought(
        self,
        custom_prompt: str,
        event: OneBotMessageEvent,    
    ) -> None:
        """系统内部触发思考的入口

        Args:
            custom_prompt: 触发提示词
            event: OneBotMessageEvent
            send_client: 发送客户端，必须传入
        """
        uid: str = uuid.uuid4().hex
        group_id = event.group_id
        user_id = event.user_id or None
        conversation_key = self.chat_manager.context_key(
            group_id=group_id, user_id=user_id
        )
        turn = await self.chat_manager.turns.submit(
            conversation_key,
            lambda handle: self._run_internal_thought(
                handle, custom_prompt, event, group_id, user_id, uid
            ),
        )
        assert turn is not None
        await self.chat_manager.turns.wait_idle(turn)

    async def _run_internal_thought(
        self,
        handle: TurnHandle,
        custom_prompt: str,
        event: OneBotMessageEvent,
        group_id: int,
        user_id: int | None,
        uid: str,
    ) -> None:
        """内部触发思考的单轮执行体（由 ChatTurnManager 调度）"""
        self.log.info(f"[{uid}]群LLM事件通知触发处理")

        prompt = custom_prompt
        if user_id:
            prompt += f"\n触发定时消息用户:<user_id>{user_id}</user_id>"

        concise = bool(handle.incremental_messages)

        async def build_message(capability: MediaCapability) -> MessageBuilder:
            builder = MessageBuilder()
            await self.chat_manager.add_group_messages_builder(
                group_id=group_id,
                builder=builder,
                including_pictures=capability.visual_sense,
                including_audios=capability.audio_sense,
                including_videos=capability.video_sense,
            )
            
            if emoji_prompt := self.emoji_core.prompt:
                builder.add_text(emoji_prompt)
            builder.add_text(f"<prompt>{prompt}</prompt>")
            if not concise:
                builder.add_text(self.build_prompt.group_environment_block(group_id))
            if user_id and not concise:
                builder.add_text(
                    f"<current_user_info>{await self.user_system.get_user_info(user_id)}</current_user_info>"
                )
            builder.add_text(self.build_prompt.json_output_reminder(concise=concise))
            return builder

        primary_capability = MediaCapability(
            visual_sense=self.visual_sense,
            audio_sense=self.audio_sense,
            video_sense=self.video_sense,
        )
        message_builder = await build_message(primary_capability)

        if user_id:
            #如果一个user触发了定时，那么应该在他的上下文消息里
            shared_context = await self.get_chat_context(
                group_id = group_id,
                user_id = user_id
            )
        else:
            shared_context = (await self.chat_manager.get_group_context(group_id)).chat_context

        round_toolset = self._prepare_round_toolset()

        stored_user_message = self._format_stored_message(
            group_id=group_id, user_id=user_id, prompt=prompt
        )
        handle.add_user_message(stored_user_message)
        increment_messages = self._build_increment_messages(
            handle.incremental_messages, message_builder, uid
        )
        handle.phase = TurnPhase.REQUESTING

        request = await self._build_turn_request(
            shared_context=shared_context,
            increment_messages=increment_messages,
            event=event,
            round_toolset=round_toolset,
            handle=handle,
            api_user_id=derive_chat_api_user_id(
                group_id, user_id, self.chat_manager.user_global_context
            ),
        )
        
        dispatch_state = _ActionDispatchState(turn=handle)

        response = await self._request_model_with_fallback_(
            request = request, 
            rebuild = build_message,
            uid = uid,
            dispatch_state = dispatch_state,
        )

        self.log.info(f"[{uid}]模型返回json_list:\n{"".join(response.reply_text)}")

        await self._finish_turn(
            handle,
            shared_context=shared_context,
            response=response,
            event=event,
            uid=uid,
            dispatch_state=dispatch_state,
            done_label="结束json处理!",
            request=request,
        )

    
    async def prompt_structure(
        self,
        event: MessageEventEnvelope,
        prompt: str,
        group_id: int,
        including_pictures: bool = False,
        including_audios: bool = False,
        including_videos: bool = False,
        concise: bool = False,
    ) -> MessageBuilder:
        """构建提示结构


        Args:
            event: 当前传入的聊天消息事件
            prompt: 主要的决策提示文本
            group_id: 当前群组ID
            user_id: 当前用户ID
            including_pictures: 目标模型是否能够接收图像
            including_audios: 目标模型是否能够接收音频
            including_videos: 目标模型是否能够接收视频
            concise: 继承上一轮增量上下文时为 True,精简重复信息

        Returns:
            MessageBuilder: 包含组装好的提示负载的构建器
        """
        message_builder = MessageBuilder()

        await self.chat_manager.add_group_messages_builder(
            group_id=group_id,
            builder=message_builder,
            including_pictures=including_pictures,
            including_audios=including_audios,
            including_videos=including_videos,
        )
        await self.append_message_segments_prompt(
            event,
            message_builder,
            including_pictures,
            including_audios,
            including_videos,
            concise=concise,
        )
        if emoji_prompt := self.emoji_core.prompt:
            message_builder.add_text(emoji_prompt)
        message_builder.add_text(f"<prompt>{prompt}</prompt>")
        if not concise:
            message_builder.add_text(self.build_prompt.group_environment_block(group_id))
        message_builder.add_text(self.build_prompt.json_output_reminder(concise=concise))

        return message_builder

    def _static_rules(self) -> str:
        return self.build_prompt.group_static_rules()

    @staticmethod
    def _format_group_stored_items(items: list[dict[str, Any]]) -> str:
        """把本轮（含被抢占继承的）群聊消息渲染成聚合后的写回文本

        相同 prompt 的连续消息合并到同一个 <MESSAGE> 批次中，避免每条消息
        都重复携带一份 <context><prompt>...</prompt></context>。
        """
        sections: list[str] = []
        index = 0
        total = len(items)

        while index < total:
            prompt = items[index].get("prompt", "")
            batch: list[dict[str, Any]] = []
            while (
                index < total
                and items[index].get("prompt", "") == prompt
            ):
                batch.append(items[index])
                index += 1

            first = batch[0]
            latest = batch[-1]
            attrs = ""
            if group_id := first.get("group_id"):
                attrs += f" group_id=\"{group_id}\""
            if user_id := latest.get("user_id"):
                attrs += f" user_id=\"{user_id}\""
            lines = [
                f"<context{attrs}><prompt>{prompt}</prompt></context>",
                f"<MESSAGE count=\"{len(batch)}\""
                f" user_id=\"{latest.get('user_id')}\""
                f" nickname=\"{latest.get('nickname')}\""
                f" sender_card=\"{latest.get('sender_card', '')}\""
                f" sender_role=\"{latest.get('sender_role', 'member')}\">",
            ]
            prev_receive: float | None = None
            for order, entry in enumerate(batch, start=1):
                interval = ""
                receive_time = entry.get("receive_time")
                if prev_receive is not None and receive_time is not None:
                    interval = f" interval=\"{receive_time - prev_receive:.1f}秒\""
                lines.append(
                    f"<user_message order=\"{order}\" time=\"{entry.get('time', '')}\""
                    f" message_id=\"{entry.get('message_id', '')}\"{interval}>"
                    f"{entry.get('content', '')}</user_message>"
                )
                prev_receive = receive_time
            lines.append("</MESSAGE>")
            sections.append("\n".join(lines))

        return "\n\n".join(sections)

    def _render_stored_user_message(self, handle: TurnHandle) -> str:
        """群聊写回：聚合继承的同 prompt 消息，文本条目保持原样"""
        texts: list[str] = []
        group_items: list[dict[str, Any]] = []
        for item in handle.stored_items:
            if item.get("type") == "group_message":
                group_items.append(item)
            elif item.get("type") == "text":
                texts.append(str(item.get("content", "")))
        if not texts and not group_items:
            return handle.user_message
        if group_items:
            texts.append(self._format_group_stored_items(group_items))
        return "\n\n".join(p for p in texts if p)

    async def reply_conduct(self, response_json:Dict, event:MessageEventEnvelope)->None:
        
        self.log.info(f"LLM决定回复消息理由:{response_json.get("reason")}")
        group_id = event.group_id

        chat_text_list = response_json.get("content") or []
        if isinstance(chat_text_list, str):
            chat_text_list = [chat_text_list]
        if not chat_text_list:
            self.log.warning("LLM决定回复但content为空,忽略本次发言")
            return

        #发送门：本轮已被同上下文的新消息抢占，旧轮次不再发言
        if not self.chat_manager.turns.is_current(event.get_extra("chat_turn")):
            self.log.info("本轮已被同上下文的新消息抢占，跳过发送")
            return

        chat_condition =await self.chat_manager.get_group_LLM_decision_parameters(group_id)
        
        since = chat_condition.claim_speak_slot()

        await self.send_reply_message_separator(
            chat_text_list = chat_text_list,
            message_id = response_json.get("reply_message_id"),
            group_id = group_id,
            since_llm = since,
            send_client=event.send_client,
        )

    async def get_chat_context(self, group_id:int, user_id:int)->ChatContext:
        """获取群聊场景应使用的共享上下文

        与 ``ChatManager.context_key`` 同口径：``user_global_context`` 为真时
        群聊复用该用户的私聊上下文，否则用群聊独占上下文。
        """
        if self.chat_manager.user_global_context:
            return (await self.chat_manager.get_private_context(user_id)).chat_context
        return (await self.chat_manager.get_group_context(group_id)).chat_context
    
    async def send_reply_message_separator(
        self,
        chat_text_list: List[str] | str,
        group_id: int,
        since_llm: float,
        message_id: int = None,
        send_client:SendClientBase = None,
    ) -> None:
        """发送群文本消息，支持表情标签

        Args:
            chat_text_list (List[str] | str): 要解析发送的文本list
            group_id (int): 群号
            since_llm (float): 距离上一次llm发言时间
            message_id (int): 回复引用消息的id
            send_client: SendClientBase 发送客户端，必须传入
        """

        if not chat_text_list:
            return
        if isinstance(chat_text_list, str):
            chat_text_list = [chat_text_list]

        if (
            since_llm >= LLM_COOLDOWN_THRESHOLD
            and len(chat_text_list) <= MAX_SINGLE_MESSAGE_LENGTH
            and len("".join(chat_text_list)) <= STRING_LENGTH_LIMIT
            # or MESSAGE_DELIMITER in chat_text
        ):
            #分条发送
            await self.message_sender.send_group_text_list(
                send_client=send_client,
                group_id=group_id,
                text_list=chat_text_list,
                delay=MESSAGE_DELAY,
            )
        else:
            #合并发送
            text = chat_text_list if isinstance(chat_text_list, str) else "\n".join(chat_text_list)
            await self.message_sender.send_group_text(
                send_client=send_client,
                group_id=group_id,
                text=text,
                reply_id=message_id,
            )


class PrivateChat(ChatBasics):
    """处理私聊天"""

    _model_scope = "private_chat"

    def __init__(
        self,
        llm_supervisor: LLMCoordinator,
        media_processor: MediaProcessor,
        llm_supplier: LLMConnectionManager,
        memory_system: MemorySystem,
        token_manager: TokenManager,
        chat_manager: ChatManager,
        skills_manager: SkillsManager,
        user_system: UserSystem,
        emoji_core: EmojiCore,
        message_sender: MessageSender,
        tool_calls_mgr: ToolCalls,
        config: atriConfig,
        log: Logger,
    ):
        super().__init__(
            llm_supervisor=llm_supervisor,
            media_processor=media_processor,
            llm_supplier=llm_supplier,
            memory_system=memory_system,
            token_manager=token_manager,
            chat_manager=chat_manager,
            skills_manager=skills_manager,
            user_system=user_system,
            emoji_core=emoji_core,
            message_sender=message_sender,
            tool_calls_mgr=tool_calls_mgr,
            config=config,
            log=log,
        )

        self._tool_preset_name = "private_chat"
        self._tool_chat_type = "private"

    async def step(self, events: list[MessageEventEnvelope], prompt: str) -> None:
        """私聊 LLM 处理全流程

        同一用户的新消息会抢占本轮：旧轮次在轮次边界退出并放弃提交，
        已完成的步骤通过 ``TurnHandle.incremental_messages`` 交给后面接管的那一轮。

        Args:
            events: 聚合窗口输出的一批私聊消息(同一用户,按时间升序)
            prompt: 触发场景提示词
        """
        latest = events[-1]
        user_id = latest.user_id
        uid: str = uuid.uuid4().hex
        conversation_key = self.chat_manager.context_key(user_id=user_id)
        turn = await self.chat_manager.turns.submit(
            conversation_key,
            lambda handle: self._run_private_turn(handle, events, prompt, uid),
        )
        assert turn is not None
        await self.chat_manager.turns.wait_idle(turn)

    async def _run_private_turn(
        self,
        handle: TurnHandle,
        events: list[MessageEventEnvelope],
        prompt: str,
        uid: str,
    ) -> None:
        """私聊单轮执行体"""
        latest = events[-1]
        user_id = latest.user_id

        self.log.info(f"[{uid}]私聊LLM聊天json处理 user:{user_id} 共{len(events)}条消息")

        await latest.send_client.set_input_status(user_id,1)
        try:
            await self._generate_private_turn(handle, events, prompt, uid, user_id)
        finally:
            if not handle.preempted:
                with suppress(Exception):
                    await latest.send_client.set_input_status(user_id, 0)

    async def _generate_private_turn(
        self,
        handle: TurnHandle,
        events: list[MessageEventEnvelope],
        prompt: str,
        uid: str,
        user_id: int,
    ) -> None:
        """私聊单轮的模型调用与上下文提交"""
        latest = events[-1]

        message_builder: MessageBuilder = await self.prompt_structure(
            events=events,
            prompt=prompt,
            user_id=user_id,
            including_pictures=self.visual_sense,
            including_audios=self.audio_sense,
            including_videos=self.video_sense,
            concise=bool(handle.incremental_messages),
        )

        private_context_obj = await self.chat_manager.get_private_context(user_id)
        shared_context: ChatContext = private_context_obj.chat_context

        round_toolset = self._prepare_round_toolset()

        stored_user_message = self._format_stored_message(
            prompt=prompt,
            body=self._format_private_batch_body(events),
        )
        handle.add_user_message(stored_user_message)
        increment_messages = self._build_increment_messages(
            handle.incremental_messages, message_builder, uid
        )
        handle.phase = TurnPhase.REQUESTING

        request = await self._build_turn_request(
            shared_context=shared_context,
            increment_messages=increment_messages,
            event=latest,
            round_toolset=round_toolset,
            handle=handle,
            api_user_id=private_api_user_id(user_id),
        )

        dispatch_state = _ActionDispatchState(turn=handle)

        response = await self._request_model_with_fallback_(
            request=request,
            rebuild=lambda capability: self.prompt_structure(
                events=events,
                prompt=prompt,
                user_id=user_id,
                including_pictures=capability.visual_sense,
                including_audios=capability.audio_sense,
                including_videos=capability.video_sense,
                concise=bool(handle.incremental_messages),
            ),
            uid=uid,
            scene="私聊",
            dispatch_state=dispatch_state,
        )

        self.log.info(f"[{uid}]私聊模型返回json_list:\n{''.join(response.reply_text)}")

        await self._finish_turn(
            handle,
            shared_context=shared_context,
            response=response,
            event=latest,
            uid=uid,
            dispatch_state=dispatch_state,
            done_label="私聊json处理结束!",
            request=request,
        )

    @staticmethod
    def _format_private_batch_body(events: list[MessageEventEnvelope]) -> str:
        """把一批私聊消息格式化为落库文本"""
        latest = events[-1]
        parts = [
            f"<MESSAGE count=\"{len(events)}\""
            f" user_id=\"{latest.user_id}\" nickname=\"{latest.event.sender['nickname']}\">"
        ]
        prev_receive: float | None = None
        for idx, event in enumerate(events):
            interval = "" if prev_receive is None else f" interval=\"{event.receive_time - prev_receive:.1f}秒\""
            parts.append(
                f"<user_message order=\"{idx + 1}\"{interval}>{event.event.cq_code[:TEXT_LENGTH_LIMIT]}</user_message>"
            )
            prev_receive = event.receive_time
        parts.append("</MESSAGE>")
        return "".join(parts)

    async def trigger_internal_thought(
        self,
        custom_prompt: str,
        event: MessageEventEnvelope,
    ) -> None:
        """系统内部触发思考的入口(定时自触发等场景)"""
        uid: str = uuid.uuid4().hex
        user_id = event.user_id
        conversation_key = self.chat_manager.context_key(user_id=user_id)
        turn = await self.chat_manager.turns.submit(
            conversation_key,
            lambda handle: self._run_private_internal_thought(
                handle, custom_prompt, event, uid
            ),
        )
        assert turn is not None
        await self.chat_manager.turns.wait_idle(turn)

    async def _run_private_internal_thought(
        self,
        handle: TurnHandle,
        custom_prompt: str,
        event: MessageEventEnvelope,
        uid: str,
    ) -> None:
        """私聊内部触发思考的单轮执行体"""
        user_id = event.user_id
        self.log.info(f"[{uid}]私聊内部触发思考处理")

        prompt = custom_prompt

        concise = bool(handle.incremental_messages)

        async def build_message() -> MessageBuilder:
            builder = MessageBuilder()
            
            if emoji_prompt := self.emoji_core.prompt:
                builder.add_text(emoji_prompt)
            builder.add_text(f"<prompt>{prompt}</prompt>")
            builder.add_text(self.build_prompt.private_environment_block(user_id, concise=concise))
            if not concise:
                builder.add_text(
                    f"<current_user_info>{await self.user_system.get_user_info(user_id)}</current_user_info>"
                )
            builder.add_text(self.build_prompt.json_output_reminder(concise=concise))
            return builder

        message_builder = await build_message()

        private_context_obj = await self.chat_manager.get_private_context(user_id)
        shared_context: ChatContext = private_context_obj.chat_context

        round_toolset = self._prepare_round_toolset()

        stored_user_message = self._format_stored_message(prompt=prompt)
        handle.add_user_message(stored_user_message)
        increment_messages = self._build_increment_messages(
            handle.incremental_messages, message_builder, uid
        )
        handle.phase = TurnPhase.REQUESTING

        request = await self._build_turn_request(
            shared_context=shared_context,
            increment_messages=increment_messages,
            event=event,
            round_toolset=round_toolset,
            handle=handle,
            api_user_id=private_api_user_id(user_id),
        )

        dispatch_state = _ActionDispatchState(turn=handle)

        response = await self._request_model_with_fallback_(
            request=request,
            rebuild=None,
            uid=uid,
            scene="私聊",
            dispatch_state=dispatch_state,
        )

        self.log.info(f"[{uid}]私聊内部触发模型返回json_list:\n{''.join(response.reply_text)}")

        await self._finish_turn(
            handle,
            shared_context=shared_context,
            response=response,
            event=event,
            uid=uid,
            dispatch_state=dispatch_state,
            done_label="私聊内部触发思考结束!",
            request=request,
        )

    async def prompt_structure(
        self,
        events: list[MessageEventEnvelope],
        prompt: str,
        user_id: int,
        including_pictures: bool,
        including_audios: bool = False,
        including_videos: bool = False,
        concise: bool = False,
    ) -> MessageBuilder:
        """构建私聊提示结构(批次)

        用户级信息只出现一次;每条消息带序号/自身时间/与上一条的
        间隔标记,内容走多模态降级处理;记忆检索用整批拼接文本
        """
        message_builder = MessageBuilder()
        latest = events[-1]
        append_segments = self._make_segment_appender(
            message_builder,
            including_pictures,
            including_audios,
            including_videos,
        )
        
        message_builder.add_text(
            f"最新一批用户消息:\n<MESSAGE>"
            f"<user_id>{user_id}</user_id>"
            f"<nick_name>{latest.event.sender['nickname']}</nick_name>"
            f"<time>{time.strftime('%Y-%m-%d %H:%M:%S')}</time>\n"
        )

        for event in events:
            attrs = (
                f" time=\"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(event.event.time))}\""
                f" message_id=\"{event.event.message_id}\""
            )
            message_builder.add_text(f"<user_message{attrs}>")
            await self._append_event_segments(event, message_builder, append_segments)
            message_builder.add_text("</user_message>")

        message_builder.add_text("</MESSAGE>")

        if not concise:
            message_builder.add_text(
                f"<current_user_info>{await self.user_system.get_user_info(user_id)}</current_user_info>"
            )
        
            #记忆检索
            combined_text = "".join(e.event.pure_text for e in events)
            await self._append_recent_memory_snippet(
                message_builder, user_id=user_id, text=combined_text, query_slice=100
            )

        if emoji_prompt := self.emoji_core.prompt:
            message_builder.add_text(emoji_prompt)
        message_builder.add_text(self.build_prompt.private_environment_block(user_id, concise=concise))
        message_builder.add_text(f"<prompt>{prompt}</prompt>")

        message_builder.add_text(self.build_prompt.json_output_reminder(concise=concise))

        return message_builder

    def _static_rules(self) -> str:
        return self.build_prompt.private_static_rules()

    async def reply_conduct(self, response_json: Dict, event: MessageEventEnvelope) -> None:
        """发送消息决定"""
        self.log.info(f"私聊LLM决定回复 理由:{response_json.get('reason')}")

        if not self.chat_manager.turns.is_current(event.get_extra("chat_turn")):
            # self.log.info("本轮已被同一用户的新消息抢占，跳过发送")
            return

        chat_text_list = response_json.get("content") or []
        if isinstance(chat_text_list, str):
            chat_text_list = [chat_text_list]

        await self.send_reply_message_separator(
            chat_text_list=chat_text_list,
            message_id=response_json.get("reply_message_id"),
            user_id=event.user_id,
            send_client=event.send_client,
        )

    async def send_reply_message_separator(
        self,
        chat_text_list: List[str] | str,
        user_id: int,
        message_id: int = None,
        send_client:SendClientBase = None,
    ) -> None:
        """发送私聊文本消息，支持表情标签"""

        if not chat_text_list:
            return
        if isinstance(chat_text_list, str):
            chat_text_list = [chat_text_list]

        if (
            len(chat_text_list) <= MAX_SINGLE_MESSAGE_LENGTH
            and len("".join(chat_text_list)) <= STRING_LENGTH_LIMIT
        ):
            await self.message_sender.send_private_text_list(
                send_client=send_client,
                user_id=user_id,
                text_list=chat_text_list,
                reply_id=message_id,
                delay=MESSAGE_DELAY,
            )
        else:
            await self.message_sender.send_private_text(
                send_client=send_client,
                user_id=user_id,
                text="\n".join(chat_text_list),
                reply_id=message_id,
            )
