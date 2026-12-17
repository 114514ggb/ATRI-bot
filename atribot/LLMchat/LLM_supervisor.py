import asyncio
import json
import re
from dataclasses import dataclass, field
from logging import Logger
from typing import Any, AsyncGenerator

from mcp.types import BlobResourceContents, CallToolResult, TextResourceContents

from atribot.core.service_container import container
from atribot.core.type.bot_types import MessageEventEnvelope
from atribot.core.type.context_types import (
    Context,
    MessageBuilder,
    ToolSearchRequested,
)
from atribot.core.type.llm_message_types import (
    AssistantMessage,
    ChatContent,
    ChatMessages,
    ToolCallDict,
)
from atribot.LLMchat.agent.runners.response import (
    AgentEvent,
    GenerationCompleted,
    generation_completed,
    step_summary,
    tool_call_result,
)
from atribot.LLMchat.agent.runners.stream_events import StreamAccumulator
from atribot.LLMchat.context_hygiene import has_completed_steps, sanitize_tool_messages
from atribot.LLMchat.hooks import BaseLLMHooks, fire_hooks
from atribot.LLMchat.MCP.tool_calls import ToolCalls
from atribot.LLMchat.MCP.tool_model import ToolSet
from atribot.LLMchat.MCP.tool_repeat_guard import ToolRepeatGuard, append_hint_to_output
from atribot.LLMchat.media_context import summarize_tool_result
from atribot.LLMchat.media_processor import MediaProcessor
from atribot.LLMchat.model_api.ai_connection_manager import LLMConnectionManager
from atribot.LLMchat.model_api.llm_types import ChatCompletion, Usage
from atribot.LLMchat.model_api.model_api_basics import model_api_basics
from atribot.LLMchat.token.usage_utils import accumulate_usage, normalize_usage
from atribot.LLMchat.turn_manager import TurnPreempted

_MAX_TOOL_ROUNDS = 15
"""工具调用最大轮数，防止无限循环"""

_MAX_EMPTY_RETRIES = 3
"""空响应重试上限"""

_MAX_STREAM_RESUMES = 3
"""流式中断后整轮重试的上限"""

_TOOL_OUTPUT_LIMIT = 20000
"""工具返回结果的截断长度"""


@dataclass(slots=True)
class GenerationResponse():
    """响应后再更新状态"""

    model: str
    """响应模型名称"""
    messages: ChatMessages = field(default_factory=list)
    """新增上下文"""
    reply_text: list[str] = field(default_factory=list)
    """未合并模型回复的文本"""
    reasoning_content: list[str] = field(default_factory=list)
    """未合并的推理模型的思考过程"""
    metadata: Usage = field(default_factory=dict)
    """最近一轮的用量信息（兼容字段）"""
    total_usage: dict[str, Any] = field(default_factory=dict)
    """本次生成内所有已完成轮次的累计用量"""
    
    
@dataclass(slots=True)
class GenerationRequest():
    """请求响应"""
    
    model: str
    """模型名称"""
    new_message: str
    """最新一条需要回答的聊天内容"""
    messages: ChatMessages
    """聊天历史"""
    supplier_name: str = ""
    """供应商"""
    model_api: model_api_basics | None = None
    """模型的api实例"""
    prompt: str = ""
    """嵌入上下文的模型输出内容提示"""
    image_url_list: list[str] | None = None
    """如果有有的话会加入响应"""
    system_review: bool = False
    """prompt嵌入时是否单独使用system而不是采用直接拼接"""
    tool_json: ToolSet | None = None
    """可供模型调用工具集合"""
    parameter: dict[str, Any] | None = None
    """模型参数"""
    generation_response: GenerationResponse | None = None
    """
    从上次错误继承来未完成返回值\n
    如果是调用工具时出现api响应错误时重试的时候这个会有值\n
    如果是初始请求则为None
    """
    message_data: MessageEventEnvelope | None = None
    """触发此次请求的事件对象,工具调用时自动注入到声明了 message_data 参数的本地工具函数"""
    visual_sense: bool = False
    """当前模型是否支持图像输入，工具返回图片时决定直接传图还是降级为文字描述"""
    audio_sense: bool = False
    """当前模型是否支持音频输入，工具返回音频时决定直接传递还是降级转文字"""
    video_sense: bool = False
    """当前模型是否支持视频输入，回退到备用模型时据此重建请求负载"""
    user_id: str | None = None
    """请求体中的 user_id,用于供应商侧的内容安全 / KVCache / 调度隔离"""
    headers: dict[str, str] | None = None
    """自定义请求头（同名覆盖，值为 None/空串表示移除）"""
    hooks: list[BaseLLMHooks] = field(default_factory=list)
    """生命周期钩子(见 atribot.LLMchat.hooks.BaseLLMHooks)"""
    preempt: asyncio.Event | None = None
    """抢占标志：置位后本轮在下一个轮次边界退出"""

@dataclass(slots=True)
class GenerationRequestSimplify():
    """请求响应"""
    
    model: str
    """模型名称"""
    messages: ChatMessages
    """模型聊天的历史上下文"""
    supplier_name: str = ""
    """供应商"""
    increment_messages: ChatMessages | None = None
    """增量上下文""" 
    model_api: model_api_basics | None = None
    """模型的api实例"""
    tool_json: ToolSet | None = None
    """可供模型调用工具集合"""
    parameter: dict[str, Any] | None = None
    """模型参数"""
    generation_response: GenerationResponse | None = None
    """
    从上次错误继承来未完成返回值\n
    如果是调用工具时出现api响应错误时重试的时候这个会有值\n
    如果是初始请求则为None
    """
    message_data: MessageEventEnvelope | None = None
    """触发此次请求的事件对象,工具调用时自动注入到声明了 message_data 参数的本地工具函数"""
    visual_sense: bool = False
    """当前模型是否支持图像输入，工具返回图片时决定直接传图还是降级为文字描述"""
    audio_sense: bool = False
    """当前模型是否支持音频输入，工具返回音频时决定直接传递还是降级转文字"""
    video_sense: bool = False
    """当前模型是否支持视频输入，回退到备用模型时据此重建请求负载"""
    user_id: str | None = None
    """请求体中的 user_id,用于供应商侧的内容安全 / KVCache / 调度隔离"""
    headers: dict[str, str] | None = None
    """覆盖 supplier_config.json 的自定义请求头（同名覆盖，值为 None/空串表示移除）"""
    hooks: list[BaseLLMHooks] = field(default_factory=list)
    """生命周期钩子(见 atribot.LLMchat.hooks.BaseLLMHooks)"""
    preempt: asyncio.Event | None = None
    """抢占标志：置位后本轮在下一个轮次边界退出"""

class LLMSRequestFailed(Exception):
    """LLM请求失败异常
    
    可能是网络问题，也可能是请求参数问题
    """
    
    def __init__(
        self, 
        exception: Exception, 
        response: GenerationResponse | None = None,
        custom_message: str = ""
    ) -> None:
        """
        Args:
            exception: 原始异常对象
            response: 执行到一半的返回值
            custom_message: 自定义错误消息，如不提供则使用默认格式
        """
        self.response = response
        self.exception = exception
        self.custom_message = custom_message
        
        if custom_message:
            display_message = custom_message
        else:
            display_message = f"LLM请求失败: {str(exception)}"
            
        super().__init__(display_message)
    
    def __str__(self) -> str:
        """字符串表示，包含详细上下文信息"""
        base_message = super().__str__()
        return base_message
    
    @property
    def original_exception_type(self) -> str:
        """获取原始异常类型"""
        return type(self.exception).__name__
    
    def get_response(self) -> GenerationResponse|None:
        """获取中断的状态信息属性"""
        return self.response


class _RunState:
    """单次 run() 的局部状态

    ``LLMCoordinator`` 是容器单例且会被多会话并发调用，
    因此所有运行时状态必须放在每次调用新建的局部对象里。
    """

    def __init__(self, request: GenerationRequest | GenerationRequestSimplify) -> None:
        self.request = request
        self.history: Context = Context(messages=list(request.increment_messages or []))
        """新增的上下文"""
        self.reply_text: list[str] = []
        """每轮一段的回复文本"""
        self.reasoning_content: list[str] = []
        """每轮一段的思考过程"""
        self.metadata: dict[str, Any] = {}
        """最近一次用量信息"""
        self.total_usage: dict[str, Any] = {}
        """所有已完成轮次的累计用量"""
        if self.request.generation_response is not None:
            inherited = (
                self.request.generation_response.total_usage
                or self.request.generation_response.metadata
            )
            self.total_usage = normalize_usage(inherited)
        self.model_api: model_api_basics | None = None
        self.step_index: int = 0
        self.repeat_guard: ToolRepeatGuard = ToolRepeatGuard()
        self.round_assistant_message: AssistantMessage | None = None
        """当前轮的助手消息"""
        self.round_usage: dict[str, Any] = {}
        """当前轮的用量信息"""
        self.round_finish_reason: str | None = None
        """当前轮的结束原因"""

    def payload_messages(self) -> ChatMessages:
        """本轮实际要发送的增量消息"""
        return self.history.get_messages()

    def record_round(self, assistant_message: AssistantMessage) -> None:
        """记录一轮的文本/思考/用量"""
        if reasoning := assistant_message.get("reasoning_content"):
            self.reasoning_content.append(reasoning)
        if content := assistant_message.get("content"):
            self.reply_text.append(content)
        if self.round_usage:
            self.metadata = self.round_usage
            self.total_usage = accumulate_usage(self.total_usage, self.round_usage)

    def build_response(self) -> GenerationResponse:
        """构建最终响应"""
        return GenerationResponse(
            model=self.request.model,
            messages=self.history.messages,
            reply_text=self.reply_text,
            reasoning_content=self.reasoning_content,
            metadata=self.metadata,
            total_usage=self.total_usage,
        )

    def snapshot(self, accumulator: StreamAccumulator | None = None) -> GenerationResponse:
        """构建当前进度的响应副本(不改动自身状态)"""
        reply_text = list(self.reply_text)
        reasoning_content = list(self.reasoning_content)
        messages = list(self.history.messages)

        if accumulator is not None and accumulator.content:
            reply_text.append(accumulator.content)
            if accumulator.reasoning_content:
                reasoning_content.append(accumulator.reasoning_content)
            messages.append({"role": "assistant", "content": accumulator.content})

        return GenerationResponse(
            model=self.request.model,
            messages=messages,
            reply_text=reply_text,
            reasoning_content=reasoning_content,
            metadata=self.metadata,
            total_usage=self.total_usage,
        )


class LLMCoordinator():
    """获取LLM响应的主类,面向openAI的格式"""
    
    def __init__(self) -> None:
        self.supplier: LLMConnectionManager = container.get_by_type(LLMConnectionManager)
        self.tool_management: ToolCalls = container.get_by_type(ToolCalls)
        self.log: Logger = container.get_by_type(Logger).getChild("LLMCoord")
        self._media_processor: MediaProcessor = container.get_by_type(MediaProcessor)

    async def step(self, request: GenerationRequest) -> GenerationResponse:
        """``GenerationRequest`` 的兼容入口(非流式，返回完整响应)

        Args:
            request (GenerationRequest): 输入

        Returns:
            GenerationResponse: 输出
        """
        increase_context = self.get_init_context(request)
        return await self.collect(
            GenerationRequestSimplify(
                model=request.model,
                messages=request.messages,
                supplier_name=request.supplier_name,
                increment_messages=increase_context.messages,
                model_api=request.model_api,
                tool_json=request.tool_json,
                parameter=request.parameter,
                generation_response=request.generation_response,
                message_data=request.message_data,
                visual_sense=request.visual_sense,
                audio_sense=request.audio_sense,
                video_sense=request.video_sense,
                user_id=request.user_id,
                headers=request.headers,
                hooks=request.hooks,
            )
        )

    async def collect(
        self, request: GenerationRequest | GenerationRequestSimplify
    ) -> GenerationResponse:
        """消费 :meth:`run` 生成器并返回最终响应

        Args:
            request: 输入

        Returns:
            GenerationResponse: 输出
        """
        response: GenerationResponse | None = None
        async for event in self.run(request):
            if isinstance(event, GenerationCompleted):
                response = event.response

        if response is None:
            raise LLMSRequestFailed(
                RuntimeError("生成器未产出 GenerationCompleted"),
                None,
                custom_message="LLM 生成未产出最终响应",
            )
        return response

    async def run(
        self, request: GenerationRequest | GenerationRequestSimplify
    ) -> AsyncGenerator[AgentEvent, None]:
        """执行一次完整生成，按需实时产出中间事件

        - ``request.parameter['stream']`` 为真：逐 chunk 产出
          ``ReasoningDeltaChunk`` / ``TextDeltaChunk`` / ``ToolCallStartChunk`` /
          ``ToolCallResultChunk`` 等中间事件
        - 为假：不产出增量事件

        两种模式都会在每一轮结束后产出一条 ``StepSummary``（携带该轮完整正文），
        最终以 ``GenerationCompleted`` 结束。实例是容器单例，全部运行状态放在
        局部 ``_RunState`` 中，可被多会话并发调用。

        Raises:
            LLMSRequestFailed: 重试耗尽，异常内携带已产出的部分结果

        Yields:
            AgentEvent: 中间事件与最终的 GenerationCompleted
        """
        state = _RunState(request)

        await fire_hooks(request.hooks, self.log, "before_run", request)

        try:
            async for event in self._run_rounds(state):
                yield event
        except (TurnPreempted, LLMSRequestFailed):
            #抢占与请求失败都带上已产出的部分结果，交由上层决定是否续接
            raise
        except Exception as e:
            await fire_hooks(request.hooks, self.log, "on_error", request, e)
            raise LLMSRequestFailed(e, state.build_response()) from e

        response = state.build_response()
        await fire_hooks(request.hooks, self.log, "after_run", request, response)
        yield generation_completed(response)

    def _check_preempt(self, state: _RunState) -> None:
        """在轮次边界检查抢占标志

        Raises:
            TurnPreempted: 已被同一上下文的新轮次抢占，携带已产出的响应
        """
        preempt = state.request.preempt
        if preempt is not None and preempt.is_set():
            raise TurnPreempted(state.build_response())

    async def _run_rounds(
        self, state: _RunState
    ) -> AsyncGenerator[AgentEvent, None]:
        """按轮次推进：请求 -> 工具调用 -> 下一轮，直到模型不再调用工具"""
        request = state.request
        state.model_api = self._resolve_model_api(request)
        self._restore_resume(state)

        for round_index in range(_MAX_TOOL_ROUNDS):

            state.step_index = round_index
            
            self._check_preempt(state)

            await fire_hooks(
                request.hooks,
                self.log,
                "on_round_start",
                request,
                round_index,
                state.payload_messages(),
            )

            async for event in self._request_round(state):
                yield event

            assistant_message = state.round_assistant_message
            if assistant_message is None:
                raise LLMSRequestFailed(
                    RuntimeError("模型未返回有效的 assistant 消息"),
                    state.build_response(),
                )

            state.record_round(assistant_message)

            tool_calls = assistant_message.get("tool_calls")
            yield step_summary(
                content=assistant_message.get("content") or "",
                reasoning_content=assistant_message.get("reasoning_content"),
                tool_calls=tool_calls,
                usage=state.round_usage or None,
                finish_reason=state.round_finish_reason,
                step_index=round_index,
                is_final=not tool_calls,
            )

            if not tool_calls:
                self._check_preempt(state)
                state.history.add_assistant_message(
                    content=assistant_message.get("content") or "",
                    reasoning_content=assistant_message.get("reasoning_content"),
                    extra_content=assistant_message.get("extra_content"),
                )
                return

            state.history.add_assistant_tool_message(
                assistant_message.get("content"),
                tool_calls,
                reasoning_content=assistant_message.get("reasoning_content"),
            )

            async for event in self._execute_tools(state, tool_calls):
                yield event

            self._check_preempt(state)

        self.log.warning(f"工具调用达到上限 {_MAX_TOOL_ROUNDS} 轮,强制结束")

    async def _request_round(
        self, state: _RunState
    ) -> AsyncGenerator[AgentEvent, None]:
        """发起一轮请求，流式/非流式自动分发"""
        if (state.request.parameter or {}).get("stream"):
            async for event in self._stream_round(state):
                yield event
            return

        api_reply = await self._nonstream_round(state)
        choice = api_reply["choices"][0]
        state.round_assistant_message = choice["message"]
        state.round_usage = api_reply.get("usage") or {}
        state.round_finish_reason = choice.get("finish_reason")

    async def _stream_round(
        self, state: _RunState
    ) -> AsyncGenerator[AgentEvent, None]:
        """流式请求一轮，中断时丢弃半截输出并整轮重试

        中断时已流出的正文不保留、不作为下一轮的 assistant 前缀，
        否则残缺内容会留在本轮临时上下文里，后续新消息复用时会接在
        半截文本后面变成脏数据。
        """
        request = state.request
        accumulator = StreamAccumulator(step_index=state.step_index)
        resume_count = 0

        while True:
            payload = self._build_payload(request, state.payload_messages())
            payload["stream"] = True
            payload["model"] = request.model

            try:
                async for chunk in state.model_api.client_post_stream(
                    payload, headers=request.headers, user_id=request.user_id
                ):
                    for event in accumulator.feed(chunk):
                        yield event
                break

            except Exception as e:
                if dropped := accumulator.drop_incomplete_tool_calls():
                    self.log.warning(
                        f"流式中断,丢弃 {len(dropped)} 个未完成的工具调用(不执行也不重试)"
                    )

                if accumulator.content:
                    self.log.warning(
                        f"流式中断,丢弃已输出的 {len(accumulator.content)} 字半截正文"
                    )

                partial = state.snapshot(accumulator)
                await fire_hooks(
                    request.hooks, self.log, "on_stream_interrupt", request, e, partial
                )

                if resume_count >= _MAX_STREAM_RESUMES:
                    raise

                resume_count += 1
                await fire_hooks(
                    request.hooks, self.log, "on_retry", request, resume_count, e, partial
                )

                self.log.warning(f"流式请求失败,丢弃半截输出重新请求该轮(第 {resume_count} 次): {e}")
                accumulator = StreamAccumulator(step_index=state.step_index)
                continue

        if not accumulator.content and not accumulator.tool_calls:
            raise LLMSRequestFailed(
                ValueError(f"在{_MAX_EMPTY_RETRIES}次尝试后仍未能获取有效回复"),
                state.build_response(),
            )

        state.round_assistant_message = accumulator.to_assistant_message()
        state.round_usage = accumulator.usage or {}
        state.round_finish_reason = accumulator.finish_reason

    async def _nonstream_round(
        self, state: _RunState
    ) -> ChatCompletion:
        """非流式请求一轮(含空响应 / 请求异常重试)"""
        request = state.request
        messages = state.payload_messages()

        for attempt in range(_MAX_EMPTY_RETRIES):
            payload = self._build_payload(request, messages)

            try:
                if request.parameter:
                    api_reply: ChatCompletion = await state.model_api.generate_json_ample(
                        model=request.model,
                        remainder=payload,
                        headers=request.headers,
                        user_id=request.user_id,
                    )
                else:
                    api_reply = await state.model_api.generate_text_tools(
                        model=request.model,
                        messages=payload["messages"],
                        tools=payload.get("tools") or [],
                        user_id=request.user_id,
                        headers=request.headers,
                    )
            except Exception as e:
                if attempt >= _MAX_EMPTY_RETRIES - 1:
                    raise
                self.log.warning(
                    f"非流式请求失败,重建请求重试该步(第 {attempt + 1} 次): {e}"
                )
                await fire_hooks(
                    request.hooks,
                    self.log,
                    "on_retry",
                    request,
                    attempt + 1,
                    e,
                    state.build_response(),
                )
                continue

            self.log.debug(f"模型返回:{api_reply}")

            choices = (api_reply or {}).get("choices")
            if not choices:
                continue

            assistant_message: AssistantMessage = choices[0]["message"]
            if assistant_message.get("content") or assistant_message.get("tool_calls"):
                return api_reply

        raise LLMSRequestFailed(
            ValueError(f"在{_MAX_EMPTY_RETRIES}次尝试后仍未能获取有效回复"),
            state.build_response(),
        )

    async def _execute_tools(
        self, state: _RunState, tool_calls: list[ToolCallDict]
    ) -> AsyncGenerator[AgentEvent, None]:
        """执行一批工具调用，产出结果事件并把工具消息写入上下文

        写入 history 是一次性完成的（整批工具消息先落地再逐条 yield 事件），
        保证中断 / 取消时 history 里不会出现"assistant(tool_calls) 但只回了部分 tool"
        这种非法结构
        """
        request = state.request

        for tool_call in tool_calls:
            function = tool_call.get("function") or {}
            try:
                arguments = json.loads(function.get("arguments") or "{}")
            except (json.JSONDecodeError, TypeError):
                arguments = {}
            await fire_hooks(
                request.hooks,
                self.log,
                "on_tool_call",
                request,
                function.get("name", ""),
                arguments,
            )

        results = await self.tool_management.executor.execute_batch(
            tool_calls=tool_calls,
            get_func=self.tool_management.get_func,
            message_data=request.message_data,
        )

        # 恢复工具调用在原始请求中的顺序
        order = {
            (tool_call.get("id") or (tool_call.get("function") or {}).get("name", "")): index
            for index, tool_call in enumerate(tool_calls)
        }
        results.sort(key=lambda item: order.get(item.tool_call_id, len(order)))

        outputs: list[tuple[str, str, CallToolResult | Any, bool]] = []

        for result in results:
            tool_name = result.tool_name
            tool_call_id = result.tool_call_id

            if isinstance(result.exception, ToolSearchRequested):
                tool_output: CallToolResult | Any = self._handle_tool_search_request(
                    request, result.exception
                )
            elif isinstance(result.result, CallToolResult):
                tool_output = await self._format_mcp_result_rich(
                    result.result,
                    request.visual_sense,
                    request.audio_sense,
                    request.video_sense,
                )
            else:
                tool_output = str(result.result)

            tool_output = self._truncate_tool_output(tool_output)

            # 命中重复调用提示时直接追加到工具结果尾部
            if tool_name and (hint := state.repeat_guard.observe(tool_name)):
                tool_output = append_hint_to_output(tool_output, hint)
                self.log.info(f"检测到连续重复工具调用: {tool_name}")

            self.log.debug(f"工具调用输出:{summarize_tool_result(tool_output)}")
            await fire_hooks(
                request.hooks, self.log, "on_tool_return", request, tool_name, tool_output
            )

            outputs.append((tool_name, tool_call_id, tool_output, result.is_error))

        #整批写入 history：与本轮的 assistant(tool_calls) 必定成对
        for tool_name, tool_call_id, tool_output, _ in outputs:
            state.history.add_tool_message(tool_name, tool_call_id, tool_output)

        for tool_name, tool_call_id, tool_output, is_error in outputs:
            yield tool_call_result(
                tool_name=tool_name,
                tool_call_id=tool_call_id,
                result=tool_output,
                is_error=is_error,
                step_index=state.step_index,
            )

    @staticmethod
    def _truncate_tool_output(tool_output: CallToolResult | Any) -> CallToolResult | Any:
        """截断过长的工具返回结果"""
        if isinstance(tool_output, str):
            return tool_output[:_TOOL_OUTPUT_LIMIT]
        if isinstance(tool_output, list):
            for part in tool_output:
                if isinstance(part, dict) and part.get("type") == "text":
                    part["text"] = part["text"][:_TOOL_OUTPUT_LIMIT]
        return tool_output

    def _restore_resume(self, state: _RunState) -> None:
        """把上次中断留下的消息整段恢复到本轮

        直接复用 ``generation_response.messages``——上一轮实际发出请求时的
        user turn 加上已完成的 assistant/tool 步骤，中间不做任何挑选或重建，
        只做一次结构清洗（``sanitize_tool_messages``）：

        - 残缺的工具调用步骤整步丢弃（缺 ``tool`` 回执）
        - 末尾未完成的半截正文整条丢弃
        - ``user`` turn 原样保留

        因此不会另外拼一条 user 消息，也就不会出现连续两个 user，或
        "继承来的回答所针对的提问"与"本轮提问"对不上的情况。
        一个已完成步骤都没有时按全新请求处理。
        """
        generation_response = state.request.generation_response
        if generation_response is None:
            return

        restored = sanitize_tool_messages(
            list(generation_response.messages),
            self.log,
            drop_partial_tail=True,
        )
        if not has_completed_steps(restored):
            #没有可继承的步骤：按全新请求走完整提示
            return

        if not any(message.get("role") == "user" for message in restored):
            #兜底：保证消息列表不以 assistant 开头
            restored = [*(state.request.increment_messages or []), *restored]

        self.log.debug(f"从中断继续请求: 继承 {len(restored)} 条消息")
        state.history.messages = list(restored)

    def _resolve_model_api(
        self, request: GenerationRequest | GenerationRequestSimplify
    ) -> model_api_basics:
        """获取本次请求使用的模型 api 实例"""
        if request.model_api is not None:
            return request.model_api

        candidates = self.supplier.get_filtration_connection(
            supplier_name=request.supplier_name,
            model_name=request.model,
        )
        if not candidates:
            raise ValueError(
                f"未找到可用的模型连接(supplier={request.supplier_name!r}, "
                f"model={request.model!r})"
            )

        # get_filtration_connection 返回的是连接对象列表，兼容两种形态
        candidate = candidates[0]
        return getattr(candidate, "connection_object", None) or candidate

    def _build_payload(
        self,
        request: GenerationRequest | GenerationRequestSimplify,
        messages: ChatMessages,
        extra_messages: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """拼装请求体(不含 model 与 stream 标记)"""
        tools = (
            self.tool_management.get_openai(toolset=request.tool_json)
            if request.tool_json is not None
            else None
        )

        merged: list[Any] = [*(request.messages or []), *messages]
        if extra_messages:
            merged.extend(extra_messages)

        payload: dict[str, Any] = {"messages": merged}
        if tools is not None:
            payload["tools"] = tools
        if request.parameter:
            payload.update(request.parameter)
        if request.user_id:
            payload["user_id"] = request.user_id
        return payload

    def _handle_tool_search_request(
        self,
        request: GenerationRequest | GenerationRequestSimplify,
        search_req: ToolSearchRequested,
    ) -> str:
        """处理 tool_search 的发现请求：搜索待发现工具并启用至本轮 request.tool_json

        命中工具加入本轮 request.tool_json 后，后续 API 请求(get_chat_json 每次
        重新读取 request.tool_json)会自动携带其完整 schema,因此 LLM 可在本轮内直接调用。

        Args:
            request: 当前请求（其 tool_json 为本轮独立副本）
            search_req: tool_search 抛出的发现请求

        Returns:
            给 LLM 的回执文本
        """

        try:
            matched = self.tool_management.enable_deferred_tools(
                preset_name=request.tool_json.name,
                query=search_req.query,
                limit=search_req.limit,
                target_toolset=request.tool_json,
                chat_type=request.message_data.chat_scope if request.message_data else None
            )
        except Exception as e:
            self.log.exception(f"tool_search 处理失败: {e}")
            return f"tool_search 处理失败: {e}"

        if not matched:
            return (
                f"未在待发现工具中找到匹配 '{search_req.query}' 的工具。"
                "可尝试其他关键词，或查看<带发现执行工具>列表中的工具名。"
            )

        lines = [
            f"找到 {len(matched)} 个匹配工具，已临时加入本轮可用工具"
            "（仅本轮有效，下一轮对话自动还原）:"
        ]
        lines += [f"- {t.name}: {t.description}" for t in matched]
        lines.append("如需使用，请直接调用对应工具。")
        return "\n".join(lines)

    @staticmethod
    def get_init_context(request: GenerationRequest) -> Context:
        """获取初始上下文"""
        increase_context = Context()
            
        if request.system_review:
            increase_context.add_system_message(request.prompt)
            base_message = request.new_message
        else:
            base_message = request.prompt + request.new_message

        if request.image_url_list:
            increase_context.add_img_message("user", base_message, request.image_url_list)
        else:
            increase_context.add_user_message(base_message)
        
        return increase_context

    
    async def _format_mcp_result_rich(
        self,
        result: CallToolResult,
        visual_sense: bool,
        audio_sense: bool = False,
        video_sense: bool = False,
    ) -> ChatContent:
        """将 MCP 工具执行结果格式化，支持全类型 ContentBlock 多模态处理

        Args:
            result: MCP 工具返回值
            visual_sense: 当前模型是否支持图像输入
            audio_sense: 当前模型是否支持音频输入
            video_sense: 当前模型是否支持视频输入

        Returns:
            纯文本(str) 或 多模态内容列表(list)
        """
        builder = MessageBuilder("tool")
        builder.add_text(f"[{'ERROR' if result.is_error else 'SUCCESS'}]")

        for block in result.content: 
            if block.type == "text":#TextContent
                builder.add_text(block.text)

            elif block.type == "image":#ImageContent
                await self._handle_image_block(block.data, block.mime_type, visual_sense, builder)

            elif block.type == "audio":#AudioContent
                await self._handle_audio_block(block.data, block.mime_type, audio_sense, builder)

            elif block.type == "resource":  # EmbeddedResource
                res = block.resource
                uri = str(getattr(res, "uri", "unknown"))
                mime = str(getattr(res, "mime_type", "") or "")
                if isinstance(res, TextResourceContents) and res.text:
                    header = f"[Resource: {uri}]" + (f" ({mime})" if mime else "")
                    builder.add_text(f"{header}\n{res.text}")
                else:
                    # BlobResourceContents
                    blob = str(getattr(res, "blob", "") or "") if isinstance(res, BlobResourceContents) else ""
                    if not mime:
                        mime = "application/octet-stream"
                    if blob and mime.startswith("image/"):
                        await self._handle_image_block(blob, mime, visual_sense, builder, label=f"Resource({uri})")
                    elif blob and mime.startswith("audio/"):
                        await self._handle_audio_block(blob, mime, audio_sense, builder, label=f"Resource({uri})")
                    elif blob and mime.startswith("video/"):
                        await self._handle_video_block(blob, mime, video_sense, builder, label=f"Resource({uri})")
                    else:
                        builder.add_text(f"[Resource: {uri} - {mime}]")

            elif block.type == "resource_link":  # ResourceLink
                uri = str(getattr(block, "uri", "unknown"))
                name = str(getattr(block, "name", "") or "")
                description = str(getattr(block, "description", "") or "")
                mime = str(getattr(block, "mime_type", "") or "")
                display = name or uri
                lines = [f"[ResourceLink:{display}]"]
                if name and uri != name:
                    lines.append(f"URI:{uri}")
                if description:
                    lines.append(f"描述:{description}")
                if mime:
                    lines.append(f"类型:{mime}")
                builder.add_text("\n".join(lines))

        return builder.build_content()

    async def _handle_image_block(
        self,
        data: str,
        mime: str,
        visual_sense: bool,
        builder: MessageBuilder,
        label: str = "",
    ) -> None:
        """处理一块图片数据:visual_sense 时直传，否则降级为文字描述"""
        if visual_sense:
            builder.add_image_base64(data, mime)
        else:
            tag = f"图片{f'({label})' if label else ''}"
            try:
                desc = await self._media_processor.image_to_text(f"data:{mime};base64,{data}")
                builder.add_text(f"[{tag}描述: {desc}]")
            except Exception as e:
                self.log.warning(f"工具返回{tag}降级描述失败: {e}")
                builder.add_text(f"[{tag}: {mime}]")

    async def _handle_audio_block(
        self,
        data: str,
        mime: str,
        audio_sense: bool,
        builder: MessageBuilder,
        label: str = "",
    ) -> None:
        """处理一块音频数据"""
        if audio_sense:
            fmt = mime.split("/")[-1] if "/" in mime else mime
            builder.add_audio(data, fmt)
        else:
            tag = f"音频{f'({label})' if label else ''}"
            try:
                desc = await self._media_processor.audio_to_text(f"data:{mime};base64,{data}")
                builder.add_text(f"[{tag}转文字:{desc}]")
            except Exception as e:
                self.log.warning(f"工具返回{tag}降级转文字失败:{e}")
                builder.add_text(f"[{tag}:{mime}]")

    async def _handle_video_block(
        self,
        data: str,
        mime: str,
        video_sense: bool,
        builder: MessageBuilder,
        label: str = "",
    ) -> None:
        """处理一块视频数据：支持时直传，否则调用配置的视频识别模型转文本。"""
        if video_sense:
            builder.add_video_base64(data, mime)
        else:
            tag = f"视频{f'({label})' if label else ''}"
            try:
                desc = await self._media_processor.video_to_text(f"data:{mime};base64,{data}")
                builder.add_text(f"[{tag}转文字:{desc}]")
            except Exception as e:
                self.log.warning(f"工具返回{tag}降级转文字失败:{e}")
                builder.add_text(f"[{tag}:{mime}]")

    @staticmethod
    def format_mcp_result(result: CallToolResult) -> str:
        """将 MCP 工具执行结果格式化为纯文本字符串（文本降级版本）

        Args:
            result: MCP 工具执行结果

        Returns:
            包含格式化状态和内容的字符串
        """
        parts = [f"[{'ERROR' if result.is_error else 'SUCCESS'}]"]

        for block in result.content:
            if block.type == "text":
                parts.append(block.text)

            elif block.type in ("image", "audio"):
                parts.append(f"[{block.type.capitalize()}: {block.mime_type}]")

            elif block.type == "resource":
                res = block.resource
                uri = getattr(res, "uri", "unknown")
                if hasattr(res, "text") and res.text:
                    parts.append(f"[Resource: {uri}]\n{res.text}")
                else:
                    mime = getattr(res, "mime_type", "application/octet-stream")
                    parts.append(f"[Resource: {uri} - {mime}]")

            elif block.type == "resource_link":
                parts.append(f"[Link: {getattr(block, 'uri', 'unknown')}]")

        return "\n".join(parts)
    

    @staticmethod
    def extract_thought(text: str) -> tuple[str, str]:
        """
        提取字符串中被<thought></thought>标签包裹的内容，并返回去掉标签后的文本
        
        Args:
            text: 输入的文本字符串
            
        Returns:
            tuple: (thought_content, cleaned_text)
                - thought_content: 提取的thought内容，没有则返回空字符串
                - cleaned_text: 去掉<thought></thought>标签后的文本
        """
        if match:= re.search(r'<thought>(.*?)</thought>', text, re.DOTALL):
            thought_content = match.group(1)
            cleaned_text = re.sub(r'<thought>.*?</thought>', '', text, flags=re.DOTALL)
            return thought_content, cleaned_text
        else:
            return "", text
    
    async def get_chat_json(
        self,
        request: GenerationRequest | GenerationRequestSimplify, 
        messages: ChatMessages, 
        model_api: model_api_basics
    ) -> ChatCompletion:
        """发起一次非流式 api 请求(兼容入口)

        流式请求请直接使用 :meth:`run` 生成器。

        Args:
            request (GenerationRequest | GenerationRequestSimplify): 请求体
            messages (ChatMessages): 消息的新增部分
            model_api (model_api_basics): 模型 api 实例

        Returns:
            ChatCompletion: 请求回的json
        """
        payload = self._build_payload(request, messages)

        if request.parameter:
            return await model_api.generate_json_ample(
                model = request.model,
                remainder = payload,
                headers = request.headers,
                user_id = request.user_id,
            )

        return await model_api.generate_text_tools(
            model = request.model,
            messages = payload["messages"],
            tools = payload.get("tools") or [],
            user_id = request.user_id,
            headers = request.headers,
        )