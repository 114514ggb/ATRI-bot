"""生图接口手动测试脚本（运行命令: uv run test_image_gen.py）。

直接修改下方「配置参数区」后执行即可：
- 支持传入本地参考图列表（``IMAGE_PATHS``）与远程参考图 URL 列表（``IMAGE_URLS``）；
- 自动将接口返回的 Base64 图片或远程图片 URL 下载并保存到本地目录（``OUTPUT_DIR``）。
"""

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

from atribot.LLMchat.model_api.llm_types import GeneratedImageItem, ImageApiStyle
from atribot.LLMchat.model_api.universal_async_llm_api import universal_ai_api

# =========================================================================== #
# 1. 配置参数区（请在此填入你的测试参数）
# =========================================================================== #

# 接口完整地址：
# - 文生图示例: "https://api.openai.com/v1/images/generations"
# - 图生图/编辑示例: "https://api.openai.com/v1/images/edits"
# - 对话生图示例: "https://your-relay.example.com/v1/chat/completions"
API_URL: str = "https://api-direct.zaxpris.com:28028/v1/images/edits"

# API 密钥
API_KEY: str = "sk-zd2YNPkCETZDhnU0fVkWoEdbaxxhP5VXlny5MVKk7Kemeqk1"

# 生图模型名称
MODEL: str = "AIS/gemini-nano-banana-3"

# 必填：生图 / 修图提示词
# PROMPT: str = """
# 将第2张参考图中的角色的形象，替换为第1张参考图中的女孩。
# 角色的脸头发头饰衣服等特征于第1张参考图的人物一致，但是动作参考第2张图，有多视角人物的是第1张参考图
# 注意事项:重点在于精准复刻原图的"动作骨架"，只是换了“皮囊”,而且人物绘画风格也要做响应的转换，和替换前的原图一致,
# 黑色发饰不是蝴蝶结
# """
PROMPT: str = """
修复手数量错误的问题，还有金色的花纹要对称有美感的那种。眼睛换成红色.
"""

# 本地参考图路径列表（不传参考图时留空列表 [] 即可）
IMAGE_PATHS: list[str] = [
    # r"D:\图片\参考图\Q版本三视图.jpg",
    # r"D:\桌面\亚托莉_ATRI_常服三视图_领口修正版.png",
    # r"D:\图片\参考图\bot三视图.jpg",
    r"G:\ComfyUI-aki-v3.2\ComfyUI\output\2026-12-31\34915783117100_底图_00001_.png",
]

# 远程参考图 HTTP(S) URL 列表（不传时留空列表 []）
IMAGE_URLS: list[str] = []

# 可选：对话上下文（仅在 API_URL 为 /chat/completions 或 API_STYLE="openai_chat" 时生效）
MESSAGES: list[dict[str, Any]] | None = None

# 协议风格："auto"（按 API_URL 自动匹配）| "openai_generations" | "openai_edits" | "openai_chat"
API_STYLE: ImageApiStyle = "openai_edits"

# 可选生图参数（不需要的保持 None，避免上游不支持该字段报错）
N: int | None = 1
SIZE: str | None = "2048x2048"  # 例如 "1024x1024"、"1536x1024"、"auto"
"""
比例	1K 常用尺寸	2K 常用尺寸	4K 常用尺寸	8K 常用尺寸
1:1	1024x1024	2048x2048	4096x4096 (或短边基准 2160x2160)	8192x8192
16:9	1280x720 / 1024x576	2560x1440 / 2048x1152	3840x2160 / 4096x2304	7680x4320 / 8192x4608
9:16	720x1280 / 576x1024	1440x2560 / 1152x2048	2160x3840 / 2304x4096	4320x7680 / 4608x8192
4:3	1024x768 / 1152x896	2048x1536	3840x2880 / 4096x3072	7680x5760 / 8192x6144
3:4	768x1024 / 896x1152	1536x2048	2880x3840 / 3072x4096	5760x7680 / 6144x8192
3:2	1152x768 / 1024x683	2160x1440 / 2048x1365	3840x2560 / 4096x2731	7680x5120 / 8192x5461
"""


QUALITY: str | None = None  # 例如 "high"、"medium"、"low"、"hd"、"standard"
OUTPUT_FORMAT: str | None = None  # 例如 "png"、"jpeg"、"webp"
RESPONSE_FORMAT: str | None = None  # 例如 "b64_json" 或 "url"（gpt-image-1 请保持 None）
MULTIPART_IMAGE_FIELD: str = "image"  # 多图编辑表单字段名："image" 或 "image[]"
EXTRA_BODY: dict[str, Any] | None = None  # 额外透传字段

# 生成图片保存到的本地文件夹路径
OUTPUT_DIR: Path = Path(r"D:\桌面")


# =========================================================================== #
# 2. 执行与落盘逻辑
# =========================================================================== #

_MIME_EXT_MAP: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/svg+xml": ".svg",
}


async def _save_generated_item(
    item: GeneratedImageItem,
    output_dir: Path,
    index: int,
    timestamp: str,
) -> Path:
    """将单张生成结果（Base64 或远程 URL）保存为本地图片文件。

    Args:
        item: 单张生成图片条目。
        output_dir: 本地输出目录。
        index: 图片序号（从 1 开始）。
        timestamp: 时间戳前缀。

    Returns:
        Path: 保存成功后的本地文件绝对路径。

    Raises:
        ValueError: 条目既无 Base64 数据也无下载 URL 时抛出。
    """
    from atribot.common_utils.net_utils import create_session, resolve_proxy

    output_dir.mkdir(parents=True, exist_ok=True)
    ext = _MIME_EXT_MAP.get(item.mime_type.lower(), ".png")
    target_path = output_dir / f"gen_{timestamp}_{index}{ext}"

    raw_bytes = item.to_bytes()
    if raw_bytes is None:
        if not item.url:
            raise ValueError(f"第 {index} 张图片既没有 b64_json 也没有 url")
        # 使用不带 API Authorization 头的干净会话下载 CDN 图片，防止对象存储拒绝 Bearer 头
        async with create_session() as download_session:
            async with download_session.get(
                item.url, proxy=resolve_proxy(item.url)
            ) as resp:
                resp.raise_for_status()
                raw_bytes = await resp.read()

    target_path.write_bytes(raw_bytes)
    return target_path


async def main() -> None:
    """发起生图请求并将返回的所有图片保存到本地目录。"""
    api = await universal_ai_api.create(
        api_key=API_KEY,
        base_url=API_URL,
    )
    try:
        print(f"正在请求接口: {API_URL}")
        print(f"模型: {MODEL} | 本地参考图: {len(IMAGE_PATHS)} 张 | URL 参考图: {len(IMAGE_URLS)} 张")

        result = await api.generate_image(
            model=MODEL,
            prompt=PROMPT,
            image_paths=IMAGE_PATHS or None,
            image_urls=IMAGE_URLS or None,
            messages=MESSAGES,
            api_style=API_STYLE,
            n=N,
            size=SIZE,
            quality=QUALITY,
            output_format=OUTPUT_FORMAT,
            response_format=RESPONSE_FORMAT,
            multipart_image_field=MULTIPART_IMAGE_FIELD,  # type: ignore[arg-type]
            extra_body=EXTRA_BODY,
        )

        if result.text:
            print(f"\n模型返回文本:\n{result.text}")
        if result.usage:
            print(f"\nToken 用量: {result.usage}")

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        saved_paths: list[Path] = []
        for idx, item in enumerate(result.images, start=1):
            saved = await _save_generated_item(item, OUTPUT_DIR, idx, timestamp)
            saved_paths.append(saved)
            print(f"[{idx}/{len(result.images)}] 已保存 ({item.mime_type}): {saved}")
            if item.revised_prompt:
                print(f"    修订提示词: {item.revised_prompt}")

        print(f"\n完成，共保存 {len(saved_paths)} 张图片到: {OUTPUT_DIR}")
    finally:
        await api.close()


if __name__ == "__main__":
    asyncio.run(main())
