import datetime
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from logging import Logger
from typing import Any, Awaitable, Callable, ClassVar, Coroutine, Dict, List, Sequence

from atribot.common_utils import (
    derive_chat_api_user_id,
    download_text,
    extract_json_from_text,
    url_to_audio_mp3,
    url_to_image_jpeg,
    url_to_video_mp4,
)
from atribot.core.atri_config import atriConfig
from atribot.core.cache.management_chat_example import ChatManager
from atribot.core.platform.onebot.message_event import OneBotMessageEvent
from atribot.core.platform.send_client import SendClientBase
from atribot.core.platform.synthetic_event import build_synthetic_event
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
from atribot.core.type.chat_target import ChatTarget
from atribot.core.type.context_types import Context, MessageBuilder
from atribot.core.type.llm_message_types import ChatMessageDict, ChatMessages
from atribot.core.type.onebot_event_types import TEXT_LENGTH_LIMIT
from atribot.LLMchat.agent.runners.response import (
    GenerationCompleted,
    StepSummary,
    TextDeltaChunk,
    ToolCallResultChunk,
    ToolCallStartChunk,
)
from atribot.LLMchat.emoji_system import EmojiCore
from atribot.LLMchat.increment_context import (
    IncrementContext,
    Notification,
    NotificationKind,
)
from atribot.LLMchat.LLM_supervisor import (
    GenerationRequestSimplify,
    GenerationResponse,
    LLMCoordinator,
    LLMSRequestFailed,
)
from atribot.LLMchat.MCP.tool_calls import ToolCalls
from atribot.LLMchat.MCP.tool_model import ToolSet
from atribot.LLMchat.media_capability import (
    MediaCapability,
    has_media_parts,
    strip_unsupported_media,
)
from atribot.LLMchat.media_context import collapse_tool_media
from atribot.LLMchat.media_processor import MediaProcessor
from atribot.LLMchat.memory.memory_system import MemorySystem
from atribot.LLMchat.memory.user_info_system import UserSystem
from atribot.LLMchat.message_sender import MessageSender
from atribot.LLMchat.model_api.ai_connection_manager import LLMConnectionManager
from atribot.LLMchat.prepare_model_prompt import build_prompt
from atribot.LLMchat.skills.skills_manager import SkillsManager
from atribot.LLMchat.token_manage import TokenManager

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

    dispatched: int = 0
    """已即时分发、对应 response.reply_text 前 N 项"""
    executed: bool = False
    """整次请求是否至少执行过一个有效 action"""


class ChatBasics(ABC):
    """聊天基类"""

    _model_scope: ClassVar[str] = "group_chat"
    """会话场景对应的 model.<scope> 覆盖段（子类覆盖）"""

    _scene_name: ClassVar[str] = "聊天"
    """日志与通知中使用的场景名（子类覆盖）"""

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

        self.decision_function:Dict[str,Coroutine[Dict]] = {
            "speak" : self.reply_conduct,
            "update" : self.update_conduct,
            "silence" : self.silence_conduct,
            # "use_tools" : self.use_tools_conduct,
        }

    def _prepare_round_toolset(self) -> ToolSet:
        """为当前对话轮次现取工具集合（不缓存模板快照）

        resolve_toolset 每次返回全新对象，可安全地被 enable_deferred_tools 修改；
        因此重载工具、预设增删、沙盒启停等变化下一轮即生效。

        Returns:
            本轮工具集合
        """
        return self.tool_calls.resolve_toolset(
            preset=self._tool_preset_name, chat_type=self._tool_chat_type
        )

    def _apply_model_config(self) -> bool:
        """按 `_model_scope` 读取供应商/模型并刷新请求模板

        热更新时若新配置指向未加载的供应商/模型（supplier_config.json 的改动需重启），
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
        self._on_model_config_applied()
        self.log.info(f"聊天模型已就绪（{self._model_scope}: {supplier_name} / {model_name}）")
        return True

    def _on_model_config_changed(self, _value: Any) -> None:
        """`model` 配置段变更回调：热切换模型与请求模板"""
        self._apply_model_config()

    def _on_model_config_applied(self) -> None:
        """模型配置生效后的子类扩展钩子"""

    @abstractmethod
    async def step(self) -> None:
        """主的聊天逻辑处理的全流程"""

    @abstractmethod
    async def prompt_structure(self) -> MessageBuilder:
        """模型的提示词构建"""

    @abstractmethod
    def _static_rules(self) -> str:
        """场景相关的纯静态决策规则"""

    @staticmethod
    def _store_response_messages(context: Context, messages: ChatMessages) -> None:
        """写回 assistant/tool 消息，并把工具媒体折叠为文字占位符。"""
        stored = (
            message
            for message in messages
            if message.get("role") in ("assistant", "tool")
        )
        context.extend(collapse_tool_media(list(stored)))

    @staticmethod
    def _format_stored_message(
        prompt: str,
        group_id: int | None = None,
        body: str = "",
        user_id: int | None = None,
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

    async def _resolve_increment_context(
        self, group_id: int | None, user_id: int | None
    ) -> IncrementContext:
        """获取本次输入使用的用户级增量上下文

        有 user_id 时始终使用 ``PrivateContext.increment_context``（即使用户
        当前在群里聊天，也保证同一用户最多一个增量上下文）；没有 user_id 的
        内部触发兜底到群级上下文。
        """
        if user_id is not None:
            private_context = await self.chat_manager.get_private_context(user_id)
            return private_context.increment_context
        if group_id is None:
            raise ValueError("既没有 user_id 也没有 group_id，无法定位增量上下文")
        group_context = await self.chat_manager.get_group_context(group_id)
        return group_context.increment_context

    async def _build_notify_message(
        self,
        payload: str | Sequence[MessageSegment],
        capability: MediaCapability,
    ) -> ChatMessageDict:
        """把通知负载渲染成一条 user 消息

        每次调用都新建 ``MessageBuilder``，因此同一份负载可按不同模型能力
        反复渲染；消息段的 ``text_description`` 缓存继续生效，不会重复调用
        识别模型。

        Args:
            payload: 纯文本，或 MessageSegment 序列（图片/音频/视频/文件等）
            capability: 目标模型的多模态能力

        Returns:
            ChatMessageDict: 可直接作为增量消息的 user 消息
        """
        builder = MessageBuilder("user")
        if isinstance(payload, str):
            builder.add_text(payload)
            return builder.build()

        builder.add_text("通知内容:\n")
        append_segments = self._make_segment_appender(
            builder,
            capability.visual_sense,
            capability.audio_sense,
            capability.video_sense,
        )
        await append_segments(list(payload))
        return builder.build()

    async def notify(
        self,
        target: ChatTarget,
        payload: str | Sequence[MessageSegment],
        *,
        send_client: SendClientBase,
        kind: NotificationKind = "tool",
        interrupt: bool = False,
        commit_text: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """把一条外部通知投递到 ``target`` 对应的增量上下文

        会话落点规则（与聊天入口一致）：

        - ``target.group_id`` 有值且没有 ``user_id``：群级增量上下文，写回群上下文；
        - ``target.group_id`` 与 ``user_id`` 都有：该用户的用户级增量上下文
          （即使在群里，同一用户也只有一个增量上下文）；
        - 只有 ``user_id``：该用户的私聊增量上下文；
        - 两者皆空：``ChatTarget`` 构造时已拒绝。

        ``interrupt=True`` 会取消正在运行的 run 并继承已有增量重新跑（用户新消息）；
        ``interrupt=False`` 时运行中的 run 在下一轮边界接管（drain），空闲时才另起一次 run。

        Args:
            target: 目标会话（群号/用户/来源平台）
            payload: 通知负载（纯文本或 MessageSegment 序列）
            send_client: 发送客户端，决定消息从哪个平台发出
            kind: 通知来源类型
            interrupt: 是否中断当前 run
            commit_text: 写回长期上下文的文本；None 时按 payload 自动生成
            metadata: 附加信息（shell_id / record_id 等）

        Returns:
            bool: 是否成功投递

        Raises:
            ValueError: 目标场景与服务不匹配（群目标投给 PrivateChat 等）
        """
        if target.scope != self._tool_chat_type:
            raise ValueError(
                f"{type(self).__name__} 无法处理 {target.scope} 目标: {target}"
            )

        capability = MediaCapability(
            visual_sense=self.visual_sense,
            audio_sense=self.audio_sense,
            video_sense=self.video_sense,
        )

        async def build(cap: MediaCapability) -> ChatMessageDict:
            return await self._build_notify_message(payload, cap)

        try:
            model_message = await build(capability)
        except Exception as e:
            self.log.exception(f"通知负载渲染失败，放弃投递: {e}")
            return False

        if commit_text is None:
            commit_text = payload if isinstance(payload, str) else "[通知内容含媒体]"

        event = build_synthetic_event(
            group_id=target.group_id,
            user_id=target.user_id,
            send_client=send_client,
            source=target.source,
            self_id=self.config.account.id,
        )

        notification = Notification(
            kind=kind,
            model_message=model_message,
            commit_message={
                "role": "user",
                "content": self._format_stored_message(
                    prompt=f"<{kind}_notification>",
                    group_id=target.group_id,
                    user_id=target.user_id if target.group_id else None,
                    body=commit_text,
                ),
            },
            interrupt=interrupt,
            metadata=metadata or {},
            build=build,
        )

        context = await self._resolve_increment_context(target.group_id, target.user_id)

        async def target_getter() -> Context:
            return await self._target_context(target.group_id, target.user_id)

        runner = ChatIncrementRunner(
            self,
            event=event,
            uid=uuid.uuid4().hex,
            scene=self._scene_name,
            target_getter=target_getter,
            token_user_id=target.user_id,
            token_group_id=target.group_id,
            api_user_id=self._resolve_api_user_id(target.group_id, target.user_id),
        )

        if interrupt:
            await context.submit(notification, runner)
        else:
            await context.notify(notification, runner)
        return True

    async def _target_context(
        self, group_id: int | None, user_id: int | None
    ) -> Context:
        """本次任务长期上下文的落点"""
        raise NotImplementedError

    def _resolve_api_user_id(
        self, group_id: int | None, user_id: int | None
    ) -> str | None:
        """按会话场景推导请求体中的 user_id"""
        return derive_chat_api_user_id(group_id, user_id, True)

    def _build_static_system_prompt(self) -> str:
        """构建追加在人设后的静态 system 文本

        不得包含时间/群号/用户等随请求变化的内容,否则提示词缓存失效;
        每次请求现算,保证技能/工具热重载后下一轮即生效
        """
        parts = [
            self.skills.prompt,
            self.tool_calls.get_deferred_tools_prompt(
                self._tool_preset_name, chat_type=self._tool_chat_type
            ),
            self._static_rules(),
        ]
        return "\n\n".join(p for p in parts if p)

    def _log_cache_usage(self, uid: str, response: GenerationResponse) -> None:
        """输出本轮提示词缓存命中情况"""
        usage = response.metadata or {}
        if prompt_tokens := usage.get("prompt_tokens"):
            details = usage.get("prompt_tokens_details") or {}
            cached = (
                details.get("cached_tokens")
                or usage.get("prompt_cache_hit_tokens")
                or usage.get("cache_read_input_tokens")
                or 0
            )
            self.log.info(
                f"[{uid}]提示词缓存命中 {cached}/{prompt_tokens} ({cached / prompt_tokens:.0%})"
            )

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

        支持两种响应结构:
        - {"actions": [{...}, ...]}: 逐个分发列表中的 action
        - {"decision": ...}: 整体作为单个 action 分发

        Returns:
            是否至少执行了一个有效 action
        """
        executed = False

        async def execute_action(action: dict) -> None:
            nonlocal executed
            if decision := action.get("decision"):

                if fun := self.decision_function.get(decision):

                    await fun(action, event)
                    executed = True

                else:
                    self.log.error(f"[{uid}]无效decision:{action}")

            else:
                self.log.error(f"[{uid}]返回json错误:{action}")

        for response_json in (extract_json_from_text(s) for s in texts if s != ""):

            if isinstance(response_json, dict):

                if response_list := response_json.get("actions"):

                    for action in response_list:

                        await execute_action(action)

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
        """单步完成即解析分发该步的 actions（失败不影响后续生成）"""
        if (
            not isinstance(summary.content, str)
            or not summary.content
            or event is None
        ):
            return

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
            dispatch_state.dispatched += 1

    async def _finalize_response_actions(
        self,
        response: GenerationResponse,
        event: MessageEventEnvelope,
        uid: str,
        dispatch_state: _ActionDispatchState | None = None,
    ) -> None:
        """分发尚未按步分发的剩余文本，整次请求无有效 action 时兜底"""
        executed = dispatch_state.executed if dispatch_state else False
        remaining = (
            response.reply_text[dispatch_state.dispatched:]
            if dispatch_state
            else response.reply_text
        )

        if remaining:
            executed = (
                await self._dispatch_response_texts(remaining, event, uid)
                or executed
            )

        if not executed:
            await self._send_unparseable_fallback(event, "".join(response.reply_text))

    async def _send_unparseable_fallback(
        self,
        event: MessageEventEnvelope,
        raw_text: str,
    ) -> None:
        """整轮响应无任何有效 action 时，向用户发送兜底提示

        群聊与私聊均使用合并转发消息，防止长消息刷屏
        """
        message = f"模型返回无法解析的格式:\n{raw_text}"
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
        request.messages = strip_unsupported_media(request.messages, primary)

        last_error: BaseException | None = None

        try:
            return await self._consume_generation(request, uid, scene, dispatch_state)

        except LLMSRequestFailed as e:
            last_error = e
            self.log.exception(f"[{uid}]{scene}调用工具中途出现了错误:{e}\n尝试备用api!")
            request.generation_response = e.get_response()

        except Exception as e:
            last_error = e
            self.log.exception(f"[{uid}]{scene}出现了错误:{e}\n尝试备用api!")

        increment_cache: dict[MediaCapability, ChatMessages] = {}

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
            payload_transform = None
            if request.increment_context is not None:
                # 共享增量上下文不能按备用能力重建整段提示（会丢失历史增量）；
                # 先让上下文按目标能力重渲染（真正调用识别模型），再对 payload
                # 剔除仍不支持的多模态片段作为兜底。
                if capability != primary:
                    try:
                        await request.increment_context.rerender(capability)
                    except Exception as e:
                        self.log.exception(f"[{uid}]增量上下文按备用能力重渲染失败: {e}")
                increment_messages = request.increment_messages
                history_messages = (
                    request.messages
                    if capability == primary
                    else strip_unsupported_media(request.messages, capability)
                )
                if capability != primary:
                    def payload_transform(
                        messages: ChatMessages,
                        cap: MediaCapability = capability,
                    ) -> ChatMessages:
                        return strip_unsupported_media(messages, cap)
                # 共享 history 已包含失败前的内容，不能再 restore 一次
                generation_response = None
            elif capability == primary:
                increment_messages = request.increment_messages
                history_messages = request.messages
            else:
                if not has_media_parts(request.increment_messages):
                    increment_messages = request.increment_messages
                elif rebuild is None:
                    increment_messages = strip_unsupported_media(
                        request.increment_messages, capability
                    )
                else:
                    increment_messages = increment_cache.get(capability)
                    if increment_messages is None:
                        try:
                            increment_messages = [(await rebuild(capability)).build()]
                        except Exception as e:
                            self.log.exception(f"[{uid}]按备用能力重建提示失败,跳过该候选:{e}")
                            continue
                        increment_cache[capability] = increment_messages

                history_messages = strip_unsupported_media(request.messages, capability)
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
                increment_messages=increment_messages,
                messages=history_messages,
                generation_response=generation_response,
                payload_transform=payload_transform,
                visual_sense=capability.visual_sense,
                audio_sense=capability.audio_sense,
                video_sense=capability.video_sense,
            )

            await self._on_fallback_model(uid, scene, parameter, last_error)

            try:
                return await self._consume_generation(new_request, uid, scene, dispatch_state)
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
    ) -> None:
        """为当前用户输入附加结构化的消息片段

        Returns:
            相关记忆片段文本(随请求变化,由调用方放入临时尾巴);无则为空字符串
        """
        role = event.event.sender.get("role")
        role_line = f"<group_role>{role}</group_role>" if role != "member" else ""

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

        message_builder.add_text(f"<current_user_info>{await self.user_system.get_user_info(event.user_id)}</current_user_info>")

        if (
            len(event.event.pure_text) >= 5
            and (memory := [
                (
                    f"user:{r[0]}",
                    f"group:{r[1]}",
                    datetime.datetime.fromtimestamp(r[2]).strftime("%Y-%m-%d %H:%M:%S"),
                    r[2],
                    f"可信度:{r[3]}",
                )
                for r in await self.memory_system.query_user_recently_memory(
                    user_id=event.user_id,
                    text=event.event.pure_text,
                    limit=10,
                )
            ])
        ):
            message_builder.add_text(f"以下是可能相关的最近记忆片段:<recent_memory_snippet>{memory}</recent_memory_snippet>")


class ChatIncrementRunner:
    """把一次增量 run 适配到具体聊天场景

    负责构建请求、调用模型、写回长期上下文和收尾统计；所有状态都放在
    用户级 :class:`IncrementContext` 里，runner 本身只持有本次输入的引用。
    """

    def __init__(
        self,
        chat: ChatBasics,
        *,
        event: MessageEventEnvelope,
        uid: str,
        scene: str,
        target_getter: Callable[[], Awaitable[Context]],
        token_user_id: int | None,
        token_group_id: int | None,
        api_user_id: str | None = None,
        input_status_user_id: int | None = None,
    ) -> None:
        self.chat = chat
        self.event = event
        self.uid = uid
        self.scene = scene
        self.target_getter = target_getter
        self.token_user_id = token_user_id
        self.token_group_id = token_group_id
        self.api_user_id = api_user_id
        self.input_status_user_id = input_status_user_id
        self.dispatch_state = _ActionDispatchState()

    # ------------------------------------------------------------------
    # IncrementRunner 协议
    # ------------------------------------------------------------------

    async def build_request(self, context: IncrementContext) -> GenerationRequestSimplify:
        target = await self.target_getter()
        target.static_prompt = self.chat._build_static_system_prompt()
        return replace(
            self.chat.template_request_simplify,
            increment_messages=context.model_messages,
            increment_context=context,
            messages=collapse_tool_media(target.get_messages()),
            message_data=self.event,
            tool_json=self.chat._prepare_round_toolset(),
            user_id=self.api_user_id,
        )

    async def execute(self, request: GenerationRequestSimplify) -> GenerationResponse:
        response = await self.chat._request_model_with_fallback_(
            request=request,
            rebuild=None,
            uid=self.uid,
            scene=self.scene,
            dispatch_state=self.dispatch_state,
        )
        self.chat.log.info(
            f"[{self.uid}]{self.scene}模型返回json_list:\n{''.join(response.reply_text)}"
        )
        self.chat._log_cache_usage(self.uid, response)
        await self.chat._finalize_response_actions(
            response, self.event, self.uid, self.dispatch_state
        )
        if response.reasoning_content:
            self.chat.log.info(
                f"[{self.uid}]推理内容:\n{''.join(response.reasoning_content)}"
            )
        return response

    async def commit(self, context: IncrementContext) -> None:
        target = await self.target_getter()
        messages = collapse_tool_media(context.build_commit_messages())
        if not messages:
            return
        async with target.async_lock:
            target.extend(messages)

    async def finalize(
        self, context: IncrementContext, response: GenerationResponse
    ) -> None:
        target = await self.target_getter()

        if total_tokens := response.metadata.get("total_tokens"):
            target.total_tokens = total_tokens
            try:
                await self.chat.token_manager.record_token_usage(
                    user_id=self.token_user_id,
                    group_id=self.token_group_id,
                    prompt_tokens=response.metadata.get("prompt_tokens", 0),
                    completion_tokens=response.metadata.get("completion_tokens", 0),
                    total_tokens=total_tokens,
                    model_name=response.model,
                )
            except Exception as e:
                self.chat.log.error(f"[{self.uid}]记录token使用失败: {e}")
        else:
            target.total_tokens = target.count_estimate_tokens()

        async with target.async_lock:
            truncated_context = target.record_validity_check()
        if truncated_context:
            try:
                if summarize_context := await self.chat.memory_system.summarize_context(
                    str(truncated_context)
                ):
                    async with target.async_lock:
                        target.messages.insert(
                            0,
                            {
                                "role": "assistant",
                                "content": summarize_context[:3000],
                            },
                        )
                    self.chat.log.info(
                        f"[{self.uid}]聊天上下文总结完成 user:{self.token_user_id} "
                        f"消息:{summarize_context}"
                    )
                else:
                    self.chat.log.info(
                        f"[{self.uid}]聊天上下文总结为none user:{self.token_user_id}"
                    )
            except Exception as e:
                self.chat.log.exception(f"[{self.uid}]聊天上下文信息总结出现了错误:{e}")

        if self.input_status_user_id is not None:
            try:
                await self.event.send_client.set_input_status(self.input_status_user_id, 0)
            except Exception as e:
                self.chat.log.debug(f"[{self.uid}]复位输入状态失败: {e}")

        self.chat.log.info(f"[{self.uid}]{self.scene}处理结束!")

    async def on_error(self, context: IncrementContext, error: BaseException) -> None:
        self.chat.log.exception(
            f"[{self.uid}]{self.scene}增量上下文运行失败: {error}"
        )
        if self.input_status_user_id is not None:
            try:
                await self.event.send_client.set_input_status(self.input_status_user_id, 0)
            except Exception:
                pass


class GroupChat(ChatBasics):
    """处理群聊天"""

    _model_scope = "group_chat"
    _scene_name = "群聊天"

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

    def _on_model_config_applied(self) -> None:
        """决定群聊取用的上下文与请求 user_id 维度"""
        self._user_global_context: bool = bool(self.config.model.connect.user_global_context)
        if self._user_global_context:
            self.get_context = lambda group_id,user_id : self.chat_manager.get_private_context(user_id)
        else:
            self.get_context = lambda group_id,user_id : self.chat_manager.get_group_context(group_id)

    async def _target_context(
        self, group_id: int | None, user_id: int | None
    ) -> Context:
        """群聊任务写回的长期上下文（尊重 user_global_context）"""
        if user_id is None:
            if group_id is None:
                raise ValueError("群聊通知缺少 group_id，无法定位长期上下文")
            return (await self.chat_manager.get_group_context(group_id)).chat_context
        return await self.get_chat_context(group_id=group_id, user_id=user_id)

    def _resolve_api_user_id(
        self, group_id: int | None, user_id: int | None
    ) -> str | None:
        return derive_chat_api_user_id(group_id, user_id, self._user_global_context)

    async def step(
        self,
        event: MessageEventEnvelope,
        prompt: str,
        group_id: int,
    ) -> None:
        """群聊天用的json处理版的加强版本,会携带消息中图片的位置信息"""
        
        user_id = event.user_id
        uid: str = uuid.uuid4().hex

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
        )

        context = await self._resolve_increment_context(group_id, user_id)

        notification = Notification(
            kind="user",
            model_message=message_builder.build(),
            commit_message={
                "role": "user",
                "content": self._format_stored_message(
                    prompt=prompt,
                    body=f"用户消息:{event.llm_formatted_message}",
                ),
            },
            interrupt=True,
        )

        async def target_getter() -> Context:
            return await self.get_chat_context(group_id=group_id, user_id=user_id)

        runner = ChatIncrementRunner(
            self,
            event=event,
            uid=uid,
            scene="群聊天",
            target_getter=target_getter,
            token_user_id=event.user_id,
            token_group_id=event.group_id,
            api_user_id=derive_chat_api_user_id(
                group_id, user_id, self._user_global_context
            ),
        )
        await context.submit(notification, runner)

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
        self.log.info(f"[{uid}]群LLM事件通知触发处理")

        group_id = event.group_id
        user_id = event.user_id or None

        prompt = custom_prompt
        if user_id:
            prompt += f"\n触发定时消息用户:<user_id>{user_id}</user_id>"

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
            builder.add_text(self.build_prompt.group_environment_block(group_id))
            if user_id:
                builder.add_text(
                    f"<current_user_info>{await self.user_system.get_user_info(user_id)}</current_user_info>"
                )
            builder.add_text(self.build_prompt.json_output_reminder())
            return builder

        primary_capability = MediaCapability(
            visual_sense=self.visual_sense,
            audio_sense=self.audio_sense,
            video_sense=self.video_sense,
        )
        message_builder = await build_message(primary_capability)

        context = await self._resolve_increment_context(group_id, user_id)

        if user_id:
            async def target_getter() -> Context:
                return await self.get_chat_context(group_id=group_id, user_id=user_id)
        else:
            async def target_getter() -> Context:
                return (await self.chat_manager.get_group_context(group_id)).chat_context

        notification = Notification(
            kind="internal",
            model_message=message_builder.build(),
            commit_message={
                "role": "user",
                "content": self._format_stored_message(
                    group_id=group_id, user_id=user_id, prompt=prompt
                ),
            },
            interrupt=False,
        )

        runner = ChatIncrementRunner(
            self,
            event=event,
            uid=uid,
            scene="群聊天",
            target_getter=target_getter,
            token_user_id=event.user_id,
            token_group_id=event.group_id,
            api_user_id=derive_chat_api_user_id(
                group_id, user_id, self._user_global_context
            ),
        )
        await context.notify(notification, runner)


    
    async def prompt_structure(
        self,
        event: MessageEventEnvelope,
        prompt: str,
        group_id: int,
        including_pictures: bool = False,
        including_audios: bool = False,
        including_videos: bool = False,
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
        )
        if emoji_prompt := self.emoji_core.prompt:
            message_builder.add_text(emoji_prompt)
        message_builder.add_text(f"<prompt>{prompt}</prompt>")
        message_builder.add_text(self.build_prompt.group_environment_block(group_id))
        message_builder.add_text(self.build_prompt.json_output_reminder())

        return message_builder

    def _static_rules(self) -> str:
        return self.build_prompt.group_static_rules()

    async def reply_conduct(self, response_json:Dict, event:MessageEventEnvelope)->None:
        
        self.log.info(f"LLM决定回复消息理由:{response_json.get("reason")}")
        group_id = event.group_id

        chat_text_list = response_json.get("content") or []
        if not chat_text_list:
            self.log.warning("LLM决定回复但content为空,忽略本次发言")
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

    async def get_chat_context(self, group_id:int, user_id:int)->Context:
        """获取需要的聊天

        Args:
            group_id (int): 群号
            user_id (int): 用户id

        Returns:
            Context: 上下文
        """
        return (await self.get_context(group_id,user_id)).chat_context
    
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
            chat_text_list (List[str]): 要解析发送的文本list
            group_id (int): 群号
            since_llm (float): 距离上一次llm发言时间
            message_id (int): 回复引用消息的id
            send_client: SendClientBase 发送客户端，必须传入
        """

        if not chat_text_list:
            return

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
    _scene_name = "私聊"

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

    async def _target_context(
        self, group_id: int | None, user_id: int | None
    ) -> Context:
        """私聊任务写回的长期上下文（始终按用户维度）"""
        if user_id is None:
            raise ValueError("私聊通知缺少 user_id，无法定位长期上下文")
        return (await self.chat_manager.get_private_context(user_id)).chat_context

    def _resolve_api_user_id(
        self, group_id: int | None, user_id: int | None
    ) -> str | None:
        return derive_chat_api_user_id(group_id, user_id, True)

    async def step(self, events: list[MessageEventEnvelope], prompt: str) -> None:
        """私聊 LLM 处理全流程

        Args:
            events: 聚合窗口输出的一批私聊消息(同一用户,按时间升序)
            prompt: 触发场景提示词
        """
        latest = events[-1]
        user_id = latest.user_id
        uid: str = uuid.uuid4().hex

        self.log.info(f"[{uid}]私聊LLM聊天json处理 user:{user_id} 共{len(events)}条消息")

        await latest.send_client.set_input_status(user_id,1)

        message_builder: MessageBuilder = await self.prompt_structure(
            events=events,
            prompt=prompt,
            user_id=user_id,
            including_pictures=self.visual_sense,
            including_audios=self.audio_sense,
            including_videos=self.video_sense,
        )

        private_context_obj = await self.chat_manager.get_private_context(user_id)
        context = private_context_obj.increment_context

        notification = Notification(
            kind="user",
            model_message=message_builder.build(),
            commit_message={
                "role": "user",
                "content": self._format_stored_message(
                    prompt=prompt,
                    body=self._format_private_batch_body(events),
                ),
            },
            interrupt=True,
        )

        async def target_getter() -> Context:
            return private_context_obj.chat_context

        runner = ChatIncrementRunner(
            self,
            event=latest,
            uid=uid,
            scene="私聊",
            target_getter=target_getter,
            token_user_id=latest.user_id,
            token_group_id=latest.group_id,
            input_status_user_id=user_id,
        )
        await context.submit(notification, runner)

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
        self.log.info(f"[{uid}]私聊内部触发思考处理")

        prompt = custom_prompt

        async def build_message() -> MessageBuilder:
            builder = MessageBuilder()
            
            if emoji_prompt := self.emoji_core.prompt:
                builder.add_text(emoji_prompt)
            builder.add_text(f"<prompt>{prompt}</prompt>")
            builder.add_text(self.build_prompt.private_environment_block(user_id))
            builder.add_text(
                f"<current_user_info>{await self.user_system.get_user_info(user_id)}</current_user_info>"
            )
            builder.add_text(self.build_prompt.json_output_reminder())
            return builder

        message_builder = await build_message()

        private_context_obj = await self.chat_manager.get_private_context(user_id)
        context = private_context_obj.increment_context

        async def target_getter() -> Context:
            return private_context_obj.chat_context

        notification = Notification(
            kind="internal",
            model_message=message_builder.build(),
            commit_message={
                "role": "user",
                "content": self._format_stored_message(prompt=prompt),
            },
            interrupt=False,
        )

        runner = ChatIncrementRunner(
            self,
            event=event,
            uid=uid,
            scene="私聊",
            target_getter=target_getter,
            token_user_id=user_id,
            token_group_id=event.group_id,
        )
        await context.notify(notification, runner)

    async def prompt_structure(
        self,
        events: list[MessageEventEnvelope],
        prompt: str,
        user_id: int,
        including_pictures: bool,
        including_audios: bool = False,
        including_videos: bool = False,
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

        message_builder.add_text(
            f"<current_user_info>{await self.user_system.get_user_info(user_id)}</current_user_info>"
        )
        
        #记忆检索
        combined_text = "".join(e.event.pure_text for e in events)
        if (
            len(combined_text) >= 5
            and (memory := [
                (
                    f"user:{r[0]}",
                    f"group:{r[1]}",
                    datetime.datetime.fromtimestamp(r[2]).strftime("%Y-%m-%d %H:%M:%S"),
                    r[2],
                    f"可信度:{r[3]}",
                )
                for r in await self.memory_system.query_user_recently_memory(
                    user_id=user_id,
                    text=combined_text[:100],
                    limit=10,
                )
            ])
        ):
            message_builder.add_text(
                f"以下是可能相关的最近记忆片段:<recent_memory_snippet>{memory}</recent_memory_snippet>"
            )

        if emoji_prompt := self.emoji_core.prompt:
            message_builder.add_text(emoji_prompt)
        message_builder.add_text(self.build_prompt.private_environment_block(user_id))
        message_builder.add_text(f"<prompt>{prompt}</prompt>")

        message_builder.add_text(self.build_prompt.json_output_reminder())

        return message_builder

    def _static_rules(self) -> str:
        return self.build_prompt.private_static_rules()

    async def reply_conduct(self, response_json: Dict, event: MessageEventEnvelope) -> None:
        """发送消息决定"""
        self.log.info(f"私聊LLM决定回复 理由:{response_json.get('reason')}")
        await self.send_reply_message_separator(
            chat_text_list=response_json.get("content", []),
            message_id=response_json.get("reply_message_id"),
            user_id=event.user_id,
            send_client=event.send_client,
        )

    async def send_reply_message_separator(
        self,
        chat_text_list: List[str],
        user_id: int,
        message_id: int = None,
        send_client:SendClientBase = None,
    ) -> None:
        """发送私聊文本消息，支持表情标签"""

        if not chat_text_list:
            return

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
