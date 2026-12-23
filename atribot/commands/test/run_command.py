import textwrap

from atribot.core.atri_config import atriConfig
from atribot.core.command.command_parsing import CommandSystem
from atribot.core.db.async_postgresql import AsyncPostgreSQL
from atribot.core.service_container import container
from atribot.core.type.bot_types import MessageEventEnvelope
from atribot.core.type.chat_message_types import File, GroupMessage, PrivateMessage

cmd_system: CommandSystem = container.get("CommandSystem")
db: AsyncPostgreSQL = container.get("database")


@cmd_system.register_command(
    name='run',
    description='执行异步Python代码',
    examples=[
        "/run await message_data.send_client.send_group_msg(984466158, 'test')",
    ],
    authority_level=3
)
async def run_async_code(message_data: MessageEventEnvelope):
    """
    异步执行代码的测试命令
    """
    
    PrivateMessage
    GroupMessage
    File 
    atriConfig
    
    # config = container.get("config")

    #执行mcp工具
    # from atribot.LLMchat.MCP.tool_calls import ToolCalls
    # send_message = message_data.send_client
    # tool_management = container.get_by_type(ToolCalls)
    # tool_name = "memory_storage"
    # tool_input = """{"user_id": 2631018780,"content_text": "","category": "fact","importance": 8,"credibility": 10}"""
    # tool_output= await tool_management.calls(tool_name, tool_input, message_data)
    # await send_message.send_group_msg(message_data.group_id, str(tool_output))
    
    # send_message = message_data.send_client
    # ReplySegment = message_data.event.segments[0]
    # data = await send_message.async_send("get_msg", {"message_id": ReplySegment.message_id})
    # await send_message.send_group(GroupMessage(group_id=message_data.group_id).add_text(str(data)))
    
    # await send_message.send(GroupMessage(group_id=1020279799).add_image(File.from_local_path("/home/atri/图片/谁是废物.png")))
    # await send_message.send_group_msg(984466158, '你好')
    # await send_message.send_group(GroupMessage(group_id=message_data.group_id).add_text('消息'))
    # await send_message.send_group_msg(984466158,'[CQ:json,data={ "app": "com.tencent.map"&#44; "config": { "autoSize": 1&#44; "forward": 1&#44; "height": "60"&#44; "type": "normal"&#44; "width": "666" }&#44; "desc": ""&#44; "meta": { "Location.Search": { "address": "你已被群主强奸"&#44; "enum_relation_type": 1&#44; "from": "plusPanel"&#44; "from_account": 2147483647&#44; "id": ""&#44; "lat": "1"&#44; "lng": "1"&#44; "name": "你已被群主强奸"&#44; "uint64_peer_account": "chaijun" } }&#44; "prompt": "你已被移除群聊"&#44; "ver": "1.1.2.21"&#44; "view": "LocationShare" }]')
    # await send_message.send_group(GroupMessage(group_id=message_data.group_id).add_text(str(container.get("ChatManager").get_private_context(168238719).chat_context)))
    # await send_message.send_group(GroupMessage(group_id=message_data.group_id).add_record(File.from_local_path("/home/atri/音乐/Boblues Remix.mp3")))
    # await send_message.send(PrivateMessage(user_id=1317196420).add_record(File.from_local_path("/home/atri/音乐/彩叶.mp3")))
    
    # from atribot.core.cache.management_chat_example import ChatManager
    # context = await container.get_by_type(ChatManager).get_private_context(1317196420)
    # text = context.chat_context.__str__()
    # await send_message.send_group(GroupMessage(group_id=message_data.group_id).add_node(text))
    # with open("./log.txt", "a", encoding="utf-8") as f:
    #     print(text,file=f)
    
    # from atribot.common_utils import format_memory_records
    # sql="""
    # SELECT
    #     column_name,
    #     data_type,
    #     is_nullable,
    #     column_default
    # FROM information_schema.columns
    # WHERE table_name = 'chat_context'
    # ORDER BY ordinal_position;
    # """
    # async with db:
    #     record = await db.execute_SQL(sql)

    # # text = format_memory_records(record)
    # send_message = message_data.send_client
    # await send_message.send_group(GroupMessage(group_id=message_data.group_id).add_node(str(record)))
    # from atribot.LLMchat.message_sender import MessageSender
    # message_sender = container.get_by_type(MessageSender)
    # await message_sender.send_group_text(
    #     send_client=message_data.send_client,
    #     group_id=119036027,
    #     text=r"公式是：$$\sum_{n=1}^{\infty} \frac{1}{n^2} = \frac{\pi^2}{6}$$这个就是",
    # )

    # import time
    # from atribot.core.platform.onebot.message_event import OneBotMessageEvent
    # from atribot.core.type.onebot_event_types import OneBotEvent
    # from atribot.LLMchat.chat import PrivateChat

    # target_qq = 2631018780  
    # raw_event = OneBotEvent.from_dict({
    #     "post_type": "message",
    #     "message_type": "private",
    #     "sub_type": "friend",
    #     "time": int(time.time()),
    #     "self_id": message_data.event.self_id,
    #     "user_id": target_qq,
    #     "message_id": 0,
    #     "raw_message": "",
    #     "message": [],
    #     "sender": {"user_id": target_qq, "nickname": ""},
    # })
    # target_event = OneBotMessageEvent(
    #     event=raw_event,
    #     send_client=message_data.send_client,
    #     source=message_data.source,
    # )

    # private_chat = container.get_by_type(PrivateChat)
    # await private_chat.trigger_internal_thought(
    #     custom_prompt="今天是这位朋友的生日(qq他自己写的不知道是不是真实的)，但是还是请以你平时的语气主动向他/她送上真诚可爱的生日祝福。",
    #     event=target_event,
    # )

    parts = message_data.event.pure_text.strip().split(None, 1)
    code = parts[1].strip() if len(parts) > 1 else ""
    if not code:
        raise ValueError("请在 /run 后面提供要执行的代码")

    src = f"""
async def function(message_data,container):
{textwrap.indent(code, "  ")}
"""
    locs = {}
    exec(src, globals(), locs)
    await locs["function"](message_data, container)
