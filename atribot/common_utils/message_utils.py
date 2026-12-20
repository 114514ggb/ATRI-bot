import datetime
import json
import re
from typing import Any, Iterable, Mapping


def construction_message_dict(template: list[dict], url_prefix: str = "") -> list[dict]:
    """
    将包含image和text的字典转换为指定格式的消息列表（按原始键顺序）
    
    Args:
        template (dict): 包含"image"和/或"text"键的字典
        url_prefix (str): 图片文件路径的前缀,会统一加在所有前面\n
            本地路径:"file://D:/a.jpg"\n
            网络路径:"http://123456.com/a.jpg"\n
            base64编码:"base64://xxx"
            
    Returns:
        list[dict]: 转换后的消息字典列表
    
    Example:
        input: [{"image":"ATRI_思考.jpg"},{"text":"是思考啊"}]
        output: [
            {"type": "image", "data": {"file": "path/ATRI_思考.jpg"}},
            {"type": "text", "data": {"text": "是思考啊"}}
        ]
    """
    result = []
    
    for item in template:
        for key, value in item.items():
            if not value:
                continue
            
            if key == "image":
                image_path = url_prefix + value if url_prefix else value
                result.append({
                    "type": "image",
                    "data": {
                        "file": image_path
                    }
                })
            elif key == "text":
                result.append({
                    "type": "text",
                    "data": {
                        "text": value
                    }
                })
    
    return result


def format_duration(seconds: int) -> str:
    """将秒数转换为易读的时间格式
    
    Args:
        seconds (int): 秒数
        
    Returns:
        str: 格式化后的时间字符串，如 "1天2小时3分钟4秒"
    """
    if seconds == 0:
        return "0秒"

    units = [
        (86400, "天"),
        (3600, "小时"),
        (60, "分钟"),
        (1, "秒"),
    ]

    parts: list[str] = []
    remaining = seconds

    for unit_seconds, unit_name in units:
        if remaining >= unit_seconds:
            count = remaining // unit_seconds
            remaining %= unit_seconds
            parts.append(f"{count}{unit_name}")

    return "".join(parts)


def parse_time_to_timestamp(time_str: str, is_end_time: bool = False) -> int | None:
    """
    将日期时间字符串转换为时间戳。

    支持 'YYYY-MM-DD' 或 'YYYY-MM-DD HH:MM:SS' 格式的输入。
    对于结束时间且输入仅为日期格式时，会自动设置为当天的 23:59:59。

    Args:
        time_str: 日期时间字符串，例如 '2024-01-01' 或 '2024-01-01 12:30:45'
        is_end_time: 是否为结束时间标志。当为 True 且输入仅为日期时，
                    时间会被设置为当天的最后一秒。

    Returns:
        对应的 Unix 时间戳（整数）。如果输入为空或格式不匹配则返回 None。
    """
    if not time_str:
        return None
    
    formats = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d"]
    for fmt in formats:
        try:
            dt = datetime.datetime.strptime(time_str, fmt)
            if is_end_time and fmt == "%Y-%m-%d":
                dt = dt.replace(hour=23, minute=59, second=59)
            return int(dt.timestamp())
        except ValueError:
            continue
    return None

IMAGE_TOKEN_ESTIMATE = 765
IMAGE_LOW_DETAIL_TOKEN_ESTIMATE = 85
AUDIO_TOKEN_ESTIMATE = 500
VIDEO_TOKEN_ESTIMATE = 2000
FILE_TOKEN_ESTIMATE = 512

_DATA_URI_BASE64_RE = re.compile(
    r"data:(?P<mime>[\w.+-]+/[\w.+-]+);base64,(?P<payload>[A-Za-z0-9+/=\s]{64,})"
)
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]")


def _estimate_base64_media_tokens(mime: str, payload_len: int) -> int:
    """按 MIME 与 base64 长度折算内联媒体 Token,避免把二进制载荷按英文字符暴算"""
    lowered = mime.lower()
    if lowered.startswith("image/"):
        return IMAGE_TOKEN_ESTIMATE
    if lowered.startswith("audio/"):
        # 约 16KB/s MP3 音频 ≈ 22KB base64/s，每秒音频保守计 ~32 tokens
        approx_seconds = max(1, payload_len // 22000)
        return max(AUDIO_TOKEN_ESTIMATE, min(approx_seconds * 32, 16384))
    if lowered.startswith("video/"):
        # 视频按体积分档，封顶 32768
        approx_mb = max(1, payload_len // (1024 * 1024))
        return max(VIDEO_TOKEN_ESTIMATE, min(approx_mb * 1024, 32768))
    return FILE_TOKEN_ESTIMATE


def _estimate_plain_text_tokens(text: str) -> int:
    """估算不含 base64 data URI 的纯文本 Token 数"""
    if not text:
        return 0
    cjk_count = len(_CJK_RE.findall(text))
    other_count = len(text) - cjk_count
    # CJK 单字约 0.65 token，ASCII/代码/XML标签平均约 0.30 token（~3.3 chars/token）
    return max(1, int(cjk_count * 0.65 + other_count * 0.30))


def estimate_tokens(text: str) -> int:
    """估算文本的 Token 数（自动剔除内联 base64 data URI 并折算媒体开销）

    Args:
        text: 待估算的文本字符串

    Returns:
        int: 估算的 Token 数量
    """
    if not text:
        return 0

    if "base64," not in text:
        return _estimate_plain_text_tokens(text)

    media_tokens = 0
    plain_chunks: list[str] = []
    cursor = 0
    for match in _DATA_URI_BASE64_RE.finditer(text):
        if match.start() > cursor:
            plain_chunks.append(text[cursor:match.start()])
        media_tokens += _estimate_base64_media_tokens(
            match.group("mime"),
            len(match.group("payload")),
        )
        cursor = match.end()

    if cursor == 0:
        return _estimate_plain_text_tokens(text)

    if cursor < len(text):
        plain_chunks.append(text[cursor:])

    plain_text = "".join(plain_chunks)
    return media_tokens + _estimate_plain_text_tokens(plain_text)


def _estimate_content_part_tokens(item: Mapping[str, Any]) -> int:
    """估算单个多模态 content 片段的 Token 数"""
    part_type = item.get("type")
    if part_type == "text":
        return estimate_tokens(str(item.get("text") or ""))
    if part_type == "image_url":
        image_info = item.get("image_url")
        if isinstance(image_info, Mapping) and image_info.get("detail") == "low":
            return IMAGE_LOW_DETAIL_TOKEN_ESTIMATE
        return IMAGE_TOKEN_ESTIMATE
    if part_type == "input_audio":
        audio_info = item.get("input_audio")
        if isinstance(audio_info, Mapping):
            data = audio_info.get("data")
            if isinstance(data, str) and data:
                return _estimate_base64_media_tokens("audio/mpeg", len(data))
        return AUDIO_TOKEN_ESTIMATE
    if part_type == "video_url":
        video_info = item.get("video_url")
        if isinstance(video_info, Mapping):
            url = video_info.get("url")
            if isinstance(url, str) and "base64," in url:
                _, payload = url.split("base64,", 1)
                return _estimate_base64_media_tokens("video/mp4", len(payload))
        return VIDEO_TOKEN_ESTIMATE
    if part_type == "file":
        return FILE_TOKEN_ESTIMATE
    return estimate_tokens(str(item))


def _estimate_tool_calls_tokens(tool_calls: Any) -> int:
    """按结构化字段估算 assistant.tool_calls 的 Token 开销"""
    if not isinstance(tool_calls, Iterable) or isinstance(tool_calls, (str, bytes)):
        return estimate_tokens(str(tool_calls))

    tokens = 0
    for call in tool_calls:
        tokens += 8  # 每个 tool_call 的结构包装开销
        if not isinstance(call, Mapping):
            tokens += estimate_tokens(str(call))
            continue
        if call_id := call.get("id"):
            tokens += estimate_tokens(str(call_id))
        function = call.get("function")
        if isinstance(function, Mapping):
            if name := function.get("name"):
                tokens += estimate_tokens(str(name))
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                tokens += estimate_tokens(arguments)
            elif arguments is not None:
                tokens += estimate_tokens(json.dumps(arguments, ensure_ascii=False))
    return tokens


def estimate_message_tokens(msg: Mapping[str, Any]) -> int:
    """估算单条 OpenAI 格式消息的 Token 数

    Args:
        msg: 单条 OpenAI 兼容的消息字典

    Returns:
        int: 估算的 Token 数量（含角色、内容、工具调用及思考过程开销）
    """
    total_tokens = 5  # 消息角色与分隔开销

    content = msg.get("content")
    if content:
        if isinstance(content, str):
            total_tokens += estimate_tokens(content)
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, Mapping):
                    total_tokens += _estimate_content_part_tokens(item)
                else:
                    total_tokens += estimate_tokens(str(item))
        else:
            total_tokens += estimate_tokens(str(content))

    if tool_calls := msg.get("tool_calls"):
        total_tokens += _estimate_tool_calls_tokens(tool_calls)

    if reasoning := msg.get("reasoning_content"):
        if isinstance(reasoning, str):
            total_tokens += estimate_tokens(reasoning)

    if name := msg.get("name"):
        total_tokens += estimate_tokens(str(name))

    if tool_call_id := msg.get("tool_call_id"):
        total_tokens += estimate_tokens(str(tool_call_id))

    return int(total_tokens)


def count_estimate_tokens(messages: Iterable[Mapping[str, Any]] | None) -> int:
    """获取消息列表的上下文 Token 估算值（保守估计，覆盖文本、多模态、tool_calls 与内联 base64）

    Args:
        messages: OpenAI 消息字典的可迭代序列或 ``None``

    Returns:
        int: 消息列表的估算总 Token 数
    """
    if not messages:
        return 0
    return sum(
        estimate_message_tokens(msg)
        for msg in messages
        if isinstance(msg, Mapping)
    )


def estimate_tools_tokens(tools: Iterable[Mapping[str, Any]] | None) -> int:
    """估算发往模型的 OpenAI tools JSON Schema 列表所占用的 Token 数

    Args:
        tools: OpenAI 工具定义字典序列或 ``None``

    Returns:
        int: 工具定义估算 Token 总数
    """
    if not tools:
        return 0
    tool_list = list(tools)
    if not tool_list:
        return 0
    try:
        serialized = json.dumps(tool_list, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        serialized = str(tool_list)
    # 每项工具定义另有函数签名框架固定开销
    return estimate_tokens(serialized) + len(tool_list) * 8