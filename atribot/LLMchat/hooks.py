"""LLM 请求生命周期钩子

与 :class:`atribot.LLMchat.agent.hooks.BaseAgentHooks` 同构，用于在
``LLMCoordinator.run()`` 的各个阶段插入扩展逻辑（观测、指标、UI 推送等）。

所有钩子都是可选的空实现，只需覆写关心的方法；
钩子内部抛出的异常会被记录日志并忽略，不会影响主流程。
"""
import inspect
from logging import Logger
from typing import TYPE_CHECKING, Any, Dict

if TYPE_CHECKING:
    from atribot.LLMchat.LLM_supervisor import (
        GenerationRequest,
        GenerationRequestSimplify,
        GenerationResponse,
    )


class BaseLLMHooks:
    """LLM 请求生命周期钩子基类"""

    async def before_run(
        self,
        request: GenerationRequest | GenerationRequestSimplify,
    ) -> None:
        """在一次完整生成开始前触发"""

    async def after_run(
        self,
        request: GenerationRequest | GenerationRequestSimplify,
        response: GenerationResponse,
    ) -> None:
        """在一次完整生成正常结束后触发"""

    async def on_round_start(
        self,
        request: GenerationRequest | GenerationRequestSimplify,
        round_index: int,
        messages: Any,
    ) -> None:
        """每轮 API 请求发出前触发(含工具调用后的后续轮次)"""

    async def on_retry(
        self,
        request: GenerationRequest | GenerationRequestSimplify,
        attempt: int,
        error: Exception,
        partial: GenerationResponse | None,
    ) -> None:
        """发生重试时触发(空响应重试 / 流式中断续写)"""

    async def on_stream_interrupt(
        self,
        request: GenerationRequest | GenerationRequestSimplify,
        error: Exception,
        partial: GenerationResponse | None,
    ) -> None:
        """流式传输中途中断、决定续写前触发"""

    async def on_tool_call(
        self,
        request: GenerationRequest | GenerationRequestSimplify,
        tool_name: str,
        arguments: Dict[str, Any],
    ) -> None:
        """工具执行前触发"""

    async def on_tool_return(
        self,
        request: GenerationRequest | GenerationRequestSimplify,
        tool_name: str,
        result: Any,
    ) -> None:
        """工具执行结束后触发"""

    async def on_error(
        self,
        request: GenerationRequest | GenerationRequestSimplify,
        error: Exception,
    ) -> None:
        """不可恢复错误抛出前触发"""


async def fire_hooks(
    hooks: Any,
    log: Logger,
    hook_name: str,
    *args: Any,
    **kwargs: Any,
) -> None:
    """依次调用全部钩子的指定方法，异常只记录日志

    Args:
        hooks: 钩子列表(可为 None)
        log: 记录钩子异常用的日志器
        hook_name: 钩子方法名
        *args: 透传给钩子的位置参数
        **kwargs: 透传给钩子的关键字参数
    """
    for hook in hooks or ():
        callback = getattr(hook, hook_name, None)
        if callback is None:
            continue
        try:
            result = callback(*args, **kwargs)
            if inspect.isawaitable(result):
                await result
        except Exception as e:
            log.warning(
                f"LLM 钩子 {type(hook).__name__}.{hook_name} 执行失败: {e}",
                exc_info=True,
            )
