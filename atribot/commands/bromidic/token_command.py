import asyncio
from base64 import b64encode
from logging import Logger

from atribot.commands.bromidic.token_report import get_theme, render_report
from atribot.commands.bromidic.token_report.data import build_report
from atribot.core.cache.management_chat_example import ChatManager
from atribot.core.command.command_parsing import CommandSystem
from atribot.core.service_container import container
from atribot.core.type.bot_types import MessageEventEnvelope
from atribot.LLMchat.token.token_manage import TokenManager

cmd_system: CommandSystem = container.get("CommandSystem")
log: Logger = container.get_by_type(Logger).getChild("TokenCmd")
token_manager: TokenManager = container.get("TokenManager")
chat_manager: ChatManager = container.get("ChatManager")
config = container.get("config")

PERIOD_DAYS = 30
MODEL_BREAKDOWN_DAYS = 7


async def _active_role(event: MessageEventEnvelope) -> str:
    """沿用 /chat role 的作用域。查询对象不改变发起人使用的角色。"""
    if event.group_id is None or config.model.connect.user_global_context:
        context = event.get_extra("private_context") or await chat_manager.get_private_context(event.user_id)
    else:
        context = event.get_extra("group_context") or await chat_manager.get_group_context(event.group_id)
    return context.chat_context.play_role


@cmd_system.register_command(
    name="token",
    description="查看本人、指定群或用户的 Token 消耗统计图",
    authority_level=1,
    aliases=["tokens"],
    examples=["/token", "/token --group 123456", "/token --user 123456"],
)
@cmd_system.option(name="group", short="g", long="--group", description="查询指定群内近期汇总记录", type=int, required=False)
@cmd_system.option(name="user", short="u", long="--user", description="查询指定用户记录", type=int, required=False)
async def main(message_data: MessageEventEnvelope, group: int | None, user: int | None) -> None:
    try:
        role = await _active_role(message_data)
        theme = get_theme(role)

        if group is not None:
            target_kind, target_id = "群", group
            target_user = None
        else:
            target_user = user if user is not None else message_data.user_id
            target_kind, target_id = "用户", target_user

        period_stats = await token_manager.get_period_token_statistics(
            user_id=target_user,
            group_id=group,
            days=PERIOD_DAYS,
        )
        model_stats = await token_manager.get_model_token_breakdown(
            user_id=target_user,
            group_id=group,
            days=MODEL_BREAKDOWN_DAYS,
        )

        report = build_report(period_stats, model_stats)
        png = await asyncio.to_thread(render_report, theme, target_kind, target_id, report)
        image = message_data.image("base64://" + b64encode(png).decode("ascii"))
        response = await message_data.send(image)
        if response is None or response.get("status") == "failed":
            log.warning("Token 统计图发送失败")
            await message_data.send(message_data.text("Token 统计图发送失败，请稍后重试。"))
    except Exception:
        log.exception("查询或发送 Token 统计图失败")
        await message_data.send(message_data.text("暂时无法获取 Token 统计图，请稍后重试。"))
