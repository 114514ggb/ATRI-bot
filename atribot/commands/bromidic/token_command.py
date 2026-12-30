import traceback
from logging import Logger

from atribot.core.command.command_parsing import CommandSystem
from atribot.core.service_container import container
from atribot.core.type.bot_types import MessageEventEnvelope
from atribot.LLMchat.token.token_manage import TokenManager

cmd_system: CommandSystem = container.get("CommandSystem")
log: Logger = container.get_by_type(Logger).getChild("TokenCmd")
token_manager:TokenManager = container.get("TokenManager")

PERIOD_DAYS = 30
MODEL_BREAKDOWN_DAYS = 7
MAX_MODEL_ROWS = 8


def format_token_count(value: int | None) -> str:
    return f"{int(value or 0):,}"


@cmd_system.register_command(
    name="token",
    description="查询当前所在群或个人的近期 Token 消耗统计",
    authority_level=1,
    aliases=["tokens"],
    examples=["/token", "/token --group 123456", "/token --user 123456"]
)
@cmd_system.option(name="group", short="g", long="--group", description="查询指定群内近期汇总记录", type=int, required=False)
@cmd_system.option(name="user", short="u", long="--user", description="查询指定用户记录", type=int, required=False)
async def main(message_data: MessageEventEnvelope, group: int | None, user: int | None) -> None:
    try:
        target_group = None
        target_user = None
        target_name = ""

        if group is not None:
            target_group = group
            target_name = f"群({group})"
        elif user is not None:
            target_user = user
            target_name = f"用户({user})"
        else:
            target_user = message_data.user_id
            target_name = f"用户({message_data.user_id})"

        period_stats = await token_manager.get_period_token_statistics(
            user_id=target_user,
            group_id=target_group,
            days=PERIOD_DAYS,
        )
        model_stats = await token_manager.get_model_token_breakdown(
            user_id=target_user,
            group_id=target_group,
            days=MODEL_BREAKDOWN_DAYS,
        )

        prompt_tokens = int(period_stats.get('prompt_tokens', 0) or 0)
        cache_hit_tokens = int(period_stats.get('cache_hit_tokens', 0) or 0)
        hit_percent = cache_hit_tokens / prompt_tokens * 100 if prompt_tokens else 0

        reply_lines = [
            "📊 Token 消耗统计",
            f"对象：{target_name}",
            "",
            f"[最近 {PERIOD_DAYS} 天汇总]",
            f"总计：{format_token_count(period_stats.get('total_tokens', 0))} Tokens",
            f"输入：{format_token_count(prompt_tokens)} Tokens（缓存命中 {format_token_count(cache_hit_tokens)}，占输入 {hit_percent:.1f}%）",
            f"输出：{format_token_count(period_stats.get('completion_tokens', 0))} Tokens",
            "",
            f"[最近 {MODEL_BREAKDOWN_DAYS} 天模型排行（按总量）]",
        ]

        if model_stats:
            for index, row in enumerate(model_stats[:MAX_MODEL_ROWS], start=1):
                rank = int(row['rank'] or index)
                percent = float(row['percent'] or 0)
                reply_lines.append(
                    f"{rank}. {row['model']}：{format_token_count(row['total_tokens'])} Tokens（{percent:.1f}%）"
                )
                reply_lines.append(
                    f"   输入 {format_token_count(row['prompt_tokens'])} / "
                    f"输出 {format_token_count(row['completion_tokens'])} / "
                    f"缓存命中 {format_token_count(row['cache_hit_tokens'])}"
                )

            hidden_count = len(model_stats) - MAX_MODEL_ROWS
            if hidden_count > 0:
                reply_lines.append(f"- 其余 {hidden_count} 个模型未展示")
        else:
            reply_lines.append("- 暂无记录")

        reply = "\n".join(reply_lines)

        if message_data.group_id:
            await message_data.send_client.send_group_merge_text(
                group_id=message_data.group_id,
                message=reply,
                source="查询token统计",
            )
        else:
            await message_data.send_client.send_private_merge_text(
                qq_id=message_data.user_id,
                message=reply,
                source="查询token统计",
            )

    except Exception as e:
        log.error(f"查询Token消耗失败: {e}\n{traceback.format_exc()}")
