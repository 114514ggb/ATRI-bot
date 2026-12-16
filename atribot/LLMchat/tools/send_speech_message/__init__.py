from atribot.commands.audio.TTS import TTSService
from atribot.core.type.bot_types import atriMessageEvent

tts_main = TTSService()

# 情感枚举以 config.tts.emotions 为准（未配置时 TTSService 回退内置三情感）
_SUPPORTED_EMOTIONS = tts_main.get_supported_emotions()
_DEFAULT_EMOTION = _SUPPORTED_EMOTIONS[0] if _SUPPORTED_EMOTIONS else "高兴"

tool_json = {
    "name": "send_speech_message",
    "description": "在你想发语音或是有人让你说话（发声的那种）的时候使用,将文本内容转换为语音消息并进行发送,要避免输入符号等不可读文本",
    "properties": {
        "text": {
            "type": "string",
            "description": "需转换为语音的文本内容（支持中文/日语）可以混合语言,不要加入英文字母",
        },
        "emotion": {
            "type": "string",
            "enum": _SUPPORTED_EMOTIONS,
            "description": "音频的情感",
            "default": _DEFAULT_EMOTION
        },
        "speed": {
            "type": "number",
            "description": "语速,取值范围0.6~1.65",
            "default": 0.9
        }
    },
    "required": ["text"],
}

async def main(text: str, message_data: atriMessageEvent, emotion: str = _DEFAULT_EMOTION, speed: float | str = 0.9) -> str:
    """发送语音消息"""
    try:
        speed = float(speed)
    except (TypeError, ValueError) as e:
        raise ValueError(f"语速参数无效,需为 0.6~1.65 的数字,当前值: {speed!r}") from e

    audio_path = await tts_main.get_tts_path(
        text = text,
        emotion = emotion,
        speed = speed
    )
    await message_data.deliver_audio(audio_path, default=True, local_Path_type=True)

    return f"已发送语音：{text}"