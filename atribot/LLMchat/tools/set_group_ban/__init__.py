from atribot.core.type.bot_types import atriMessageEvent

tool_json = {
    "name": "set_group_ban",
    "description": "尝试禁言群里的一个user,不能禁言群主或是管理员而且你必须要是群管理员才能使用",
    "chat_scope": "group",
    "properties": {
        "user_id": {
            "type": "string",
            "description": "用户的id即qq号",
        },
        "duration": {
            "type": "integer",
            "description": "禁言时间单位秒,取值范围0~2591999,0就是解禁",
        },
    },
    "required": ["user_id", "duration"],
}


async def main(user_id:int, duration:int, message_data: atriMessageEvent):
    return (f"执行禁言返回值:{await message_data.send_client.set_group_ban(
        message_data.group_id,
        user_id,
        duration
    )}")

