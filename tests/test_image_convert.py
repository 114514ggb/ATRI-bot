"""图片统一转码(convert_to_jpeg / compress_image / url_to_image_jpeg)测试

覆盖:任意格式强制转 JPEG、动画 GIF 取首帧、RGBA 透明白底合成、
完全损坏数据抛出异常且不入缓存、尾部截断图片容忍处理、截断重试逻辑。
"""

import base64
import io
import os
import threading

import pytest
from PIL import Image, ImageFile

from atribot.common_utils.file import media_cache as mc
from atribot.common_utils.file.image_utils import (
    _assert_image_complete,
    compress_image,
    convert_to_jpeg,
    url_to_image_jpeg,
)
from atribot.core.type.chat_message_types import File


def _jpeg_bytes(color: str = "red", size: int = 64) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (size, size), color=color).save(buf, format="JPEG")
    return buf.getvalue()


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color="green").save(buf, format="PNG")
    return buf.getvalue()


def _rgba_transparent_png_bytes() -> bytes:
    """全透明的 RGBA PNG(如带透明通道的表情包)"""
    buf = io.BytesIO()
    Image.new("RGBA", (64, 64), (255, 0, 0, 0)).save(buf, format="PNG")
    return buf.getvalue()


def _animated_gif_bytes() -> bytes:
    """两帧动画 GIF"""
    buf = io.BytesIO()
    frames = [Image.new("RGB", (32, 32), c) for c in ("red", "blue")]
    frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=100,
        loop=0,
    )
    return buf.getvalue()


def _corrupt_bytes() -> bytes:
    """带 JPEG 魔数但内容完全损坏的数据（非截断,无法解码）"""
    return b"\xff\xd8\xff\xe0" + b"this-is-not-a-real-image" * 4


def _truncated_jpeg_bytes(missing: int = 20) -> bytes:
    """尾部截断的有效 JPEG（模拟 QQ CDN 下载不完整,仅缺尾部少量字节）"""
    return _jpeg_bytes(size=128)[:-missing]


def test_convert_to_jpeg_output_is_valid_jpeg():
    """JPEG/PNG/动画GIF 输入统一输出可被 PIL 打开的标准 JPEG"""
    for raw in (_jpeg_bytes(), _png_bytes(), _animated_gif_bytes()):
        result = convert_to_jpeg(raw, max_size_kb=1024)
        with Image.open(io.BytesIO(result)) as img:
            assert img.format == "JPEG"
            img.verify()

    # compress_image 同样不吃透传:PNG 输入压缩后输出标准 JPEG
    raw = _png_bytes()
    compressed = compress_image(raw, 1024)
    assert compressed != raw
    with Image.open(io.BytesIO(compressed)) as img:
        assert img.format == "JPEG"


def test_convert_to_jpeg_animated_gif_takes_first_frame():
    """动画 GIF 转码后为单帧静态图"""
    result = convert_to_jpeg(_animated_gif_bytes())
    with Image.open(io.BytesIO(result)) as img:
        assert img.format == "JPEG"
        assert getattr(img, "is_animated", False) is False
        assert getattr(img, "n_frames", 1) == 1


def test_convert_to_jpeg_rgba_uses_white_background():
    """RGBA 透明图合成白底,避免转 RGB 变黑"""
    result = convert_to_jpeg(_rgba_transparent_png_bytes())
    with Image.open(io.BytesIO(result)) as img:
        img.load()
        pixel = img.convert("RGB").getpixel((0, 0))
        assert pixel == (255, 255, 255)


def test_convert_to_jpeg_corrupt_raises():
    """完全损坏/非图片数据抛出异常"""
    with pytest.raises(Exception):
        convert_to_jpeg(_corrupt_bytes(), max_size_kb=1024)
    with pytest.raises(Exception):
        convert_to_jpeg(b"")
    with pytest.raises(Exception):
        convert_to_jpeg(b"not an image at all")


def test_convert_to_jpeg_truncated_raises():
    """尾部截断的 JPEG 抛出 OSError('truncated'),而非静默灰色填充,供上层重试"""
    with pytest.raises(OSError) as excinfo:
        convert_to_jpeg(_truncated_jpeg_bytes(), max_size_kb=1024)
    assert "truncated" in str(excinfo.value).lower()


def test_compress_image_raises_on_corrupt():
    """compress_image 对损坏/截断数据抛 OSError,不静默回退为灰色填充"""
    with pytest.raises(OSError):
        compress_image(_corrupt_bytes(), 1024)


@pytest.fixture
def image_cache_dir(media_cache_dir):
    """注入临时缓存目录（实现见 tests/conftest.py）"""
    return media_cache_dir


@pytest.mark.asyncio
async def test_url_to_image_jpeg_png_to_jpeg_and_cached(image_cache_dir):
    """PNG 本地文件 → 统一 JPEG,且第二次命中缓存"""
    path = image_cache_dir / "pic.png"
    path.write_bytes(_png_bytes())
    source = File.from_local_path(str(path))

    first = await url_to_image_jpeg(source, file_name="pic.png")
    second = await url_to_image_jpeg(source, file_name="pic.png")

    assert first.fmt == "jpeg"
    assert first.mime == "image/jpeg"
    assert first.data == second.data
    # 磁盘上只有 1 个缓存条目,说明第二次未重新下载/转码
    assert len(list(image_cache_dir.glob("*.bin"))) == 1


@pytest.mark.asyncio
async def test_url_to_image_jpeg_corrupt_not_cached(image_cache_dir):
    """完全损坏图片抛出异常且不写入磁盘缓存"""
    path = image_cache_dir / "broken.jpg"
    path.write_bytes(_corrupt_bytes())
    source = File.from_local_path(str(path))

    with pytest.raises(Exception):
        await url_to_image_jpeg(source, file_name="broken.jpg")

    assert len(list(image_cache_dir.glob("*.bin"))) == 0


@pytest.mark.asyncio
async def test_url_to_image_jpeg_retries_on_truncated(image_cache_dir, monkeypatch):
    """截断图片触发重试:第一次 OSError('truncated'),第二次成功"""
    from atribot.common_utils.file import image_utils

    # 准备一个有效 JPEG 本地文件
    path = image_cache_dir / "pic.jpg"
    path.write_bytes(_jpeg_bytes(size=128))
    source = File.from_local_path(str(path))

    call_count = 0
    real_convert = image_utils.convert_to_jpeg

    def flaky_convert(data, max_size_kb=None, **kw):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise OSError("image file is truncated (17 bytes not processed)")
        return real_convert(data, max_size_kb=max_size_kb)

    monkeypatch.setattr(image_utils, "convert_to_jpeg", flaky_convert)

    result = await url_to_image_jpeg(source, file_name="retry.jpg")
    assert result.fmt == "jpeg"
    assert result.mime == "image/jpeg"
    assert call_count == 2  # 第一次失败,重试成功


@pytest.mark.asyncio
async def test_url_to_image_jpeg_declared_size_string_matches_no_warning(
    image_cache_dir, monkeypatch
):
    """消息声明的 file_size 是字符串且与实际字节数一致时不应告警

    OneBot 实现常把 file_size 发成 ``"67512"`` 这类字符串,若直接与
    ``len(data)`` 比较会恒不相等,产生"声明=67512 实际=67512"的假告警。
    """
    from atribot.common_utils.file import image_utils

    data = _jpeg_bytes(size=128)
    path = image_cache_dir / "pic.jpg"
    path.write_bytes(data)
    source = File.from_local_path(str(path))

    warnings: list[str] = []

    class _FakeLogger:
        def getChild(self, name: str) -> "_FakeLogger":
            return self

        def warning(self, msg: str, *args) -> None:
            warnings.append(msg % args)

    class _FakeContainer:
        def get_by_type(self, _cls) -> _FakeLogger:
            return _FakeLogger()

    monkeypatch.setattr(image_utils, "container", _FakeContainer())

    await url_to_image_jpeg(
        source, file_name="pic.jpg", expected_size=str(len(data))
    )

    assert warnings == []


def test_convert_to_jpeg_never_touches_global_lenient_flag():
    """转码不再修改 ImageFile.LOAD_TRUNCATED_IMAGES(并发下会被别的线程还原)"""
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False
    convert_to_jpeg(_jpeg_bytes(), max_size_kb=1024)
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False


def test_convert_to_jpeg_rejects_truncated_when_pil_lenient(monkeypatch):
    """即使外部把 PIL 设为宽容解码,截断图也必须被容器级校验拒绝"""
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", True)
    with pytest.raises(OSError) as excinfo:
        convert_to_jpeg(_truncated_jpeg_bytes(), max_size_kb=1024)
    assert "truncated" in str(excinfo.value).lower()


def test_assert_image_complete_detects_missing_eoi():
    """缺少 JPEG 结束标记(典型下载截断)会被识别"""
    raw = _jpeg_bytes(size=512)
    assert raw.endswith(b"\xff\xd9")
    with pytest.raises(OSError):
        _assert_image_complete(raw[:-2])


def test_assert_image_complete_accepts_complete_formats():
    """完整 JPEG/PNG/GIF 不被误判"""
    _assert_image_complete(_jpeg_bytes())
    _assert_image_complete(_png_bytes())
    _assert_image_complete(_animated_gif_bytes())


def test_convert_to_jpeg_downscales_long_side_proportionally():
    """最长边超限时等比例缩小(不裁剪)"""
    buf = io.BytesIO()
    Image.new("RGB", (4000, 1000), color="white").save(buf, format="PNG")

    result = convert_to_jpeg(buf.getvalue(), max_size_kb=None, max_side=1000)

    with Image.open(io.BytesIO(result)) as img:
        assert img.size == (1000, 250)


def test_convert_to_jpeg_tiny_budget_returns_valid_jpeg():
    """体积上限极小、缩到下限时也不能返回空字节"""
    noise = bytes(range(256)) * (800 * 600 * 3 // 256)
    buf = io.BytesIO()
    Image.frombytes("RGB", (800, 600), noise).save(buf, format="PNG")

    result = convert_to_jpeg(buf.getvalue(), max_size_kb=1)

    assert result
    with Image.open(io.BytesIO(result)) as img:
        img.verify()


def test_truncated_rejected_under_concurrent_conversions():
    """并发转码时截断图仍必须全部被拒绝"""
    good = _jpeg_bytes(size=256)
    bad = _truncated_jpeg_bytes()
    truncated_errors: list[str] = []
    unexpected: list[Exception] = []

    def convert(raw: bytes) -> None:
        try:
            convert_to_jpeg(raw, max_size_kb=1024)
        except OSError as exc:
            truncated_errors.append(str(exc))
        except Exception as exc:  # pragma: no cover - 不应发生
            unexpected.append(exc)

    threads = [threading.Thread(target=convert, args=(bad,)) for _ in range(6)]
    threads += [threading.Thread(target=convert, args=(good,)) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert unexpected == []
    assert len(truncated_errors) == 6
    assert ImageFile.LOAD_TRUNCATED_IMAGES is False


@pytest.mark.asyncio
async def test_url_to_image_jpeg_rebuilds_corrupt_cached_entry(image_cache_dir):
    """命中历史残缺缓存条目时丢弃并从源重新下载/转码"""
    path = image_cache_dir / "pic.jpg"
    path.write_bytes(_jpeg_bytes(size=128))
    source = File.from_local_path(str(path))
    key = mc.make_cache_key("image", source.file, "pic.jpg", "kb=2048;side=2048")
    await mc.cache_put(key, _truncated_jpeg_bytes(), "jpeg", "image/jpeg", True)

    result = await url_to_image_jpeg(source, file_name="pic.jpg")

    decoded = base64.b64decode(result.data)
    _assert_image_complete(decoded)
    with Image.open(io.BytesIO(decoded)) as img:
        img.load()


# ---------- 媒体缓存（缓存键稳定性 / 自愈 / 体积上限 / 淘汰） ----------


def test_make_cache_key_stable_for_same_file_name():
    """同一 file_name 时,URL 签名(query)变化不影响缓存键"""
    k1 = mc.make_cache_key("image", "http://a/b.jpg?sig=1", "abc.image", "kb=1024")
    k2 = mc.make_cache_key("image", "http://a/b.jpg?sig=2", "abc.image", "kb=1024")
    assert k1 == k2


def test_make_cache_key_isolates_dimensions():
    """缓存键对 params / kind / URL 路径任一维度不同都不同"""
    base = mc.make_cache_key("image", "src", "abc.image", "kb=1024")
    assert base != mc.make_cache_key("image", "src", "abc.image", "kb=512")
    assert base != mc.make_cache_key("audio", "src", "abc.image", "kb=1024")
    assert mc.make_cache_key(
        "image", "https://cdn.example.com/a/1-0.jpg?sig=1", None, "kb=1024"
    ) != mc.make_cache_key(
        "image", "https://cdn.example.com/b/2-0.jpg?sig=2", None, "kb=1024"
    )


def test_make_cache_key_stable_url_without_file_name():
    """无 file_name 时回退 URL 路径(去掉 query),QQ CDN 签名变化不影响键"""
    k1 = mc.make_cache_key("image", "https://cdn.example.com/x/abc-123-0.jpg?sig=aaa", None, "kb=1024")
    k2 = mc.make_cache_key("image", "https://cdn.example.com/x/abc-123-0.jpg?sig=bbb", None, "kb=1024")
    assert k1 == k2


@pytest.mark.asyncio
async def test_cache_put_get_roundtrip(media_cache_dir):
    raw = b"\x00\x01\x02data"
    await mc.cache_put("abc", raw, fmt="jpeg", mime="image/jpeg", converted=True)

    entry = await mc.cache_get("abc")
    assert entry is not None
    assert entry.data == raw
    assert entry.fmt == "jpeg"
    assert entry.mime == "image/jpeg"
    assert entry.converted is True
    assert entry.to_base64() == base64.b64encode(raw).decode()


@pytest.mark.asyncio
async def test_cache_get_cleans_orphan_data(media_cache_dir):
    """有数据无 meta 的孤儿条目(崩溃残留)被清除"""
    data_path = media_cache_dir / "orphan.bin"
    data_path.write_bytes(b"data-without-meta")

    assert await mc.cache_get("orphan") is None
    assert not data_path.exists()


@pytest.mark.asyncio
async def test_cache_get_validator_drops_invalid_entry(media_cache_dir):
    """validator 校验失败(如历史半截图片)时删除条目并返回 None"""
    await mc.cache_put("bad-image", b"not-a-complete-image", fmt="jpeg", mime="image/jpeg", converted=True)

    def reject(_data: bytes) -> None:
        raise OSError("图片数据不完整(truncated)")

    assert await mc.cache_get("bad-image", validator=reject) is None
    assert not (media_cache_dir / "bad-image.bin").exists()
    assert not (media_cache_dir / "bad-image.json").exists()


@pytest.mark.asyncio
async def test_cache_get_validator_accepts_valid_entry(media_cache_dir):
    """validator 通过时正常返回条目"""
    await mc.cache_put("ok-image", b"complete", fmt="jpeg", mime="image/jpeg", converted=True)

    entry = await mc.cache_get("ok-image", validator=lambda data: None)
    assert entry is not None
    assert entry.data == b"complete"


@pytest.mark.asyncio
async def test_cache_put_skips_oversize(small_media_cache):
    """超过单文件体积上限不写入"""
    await mc.cache_put("big", b"x" * (mc.MAX_FILE_BYTES + 1), fmt="video/mp4", mime="video/mp4", converted=True)
    assert await mc.cache_get("big") is None
    assert not (small_media_cache / "big.bin").exists()


@pytest.mark.asyncio
async def test_enforce_cache_limit_evicts_oldest(small_media_cache):
    """文件数超过上限时按 mtime 淘汰最旧条目(连同 meta)"""
    for i in range(5):
        await mc.cache_put(f"key-{i}", bytes([i]) * 100, fmt="jpeg", mime="image/jpeg", converted=True)

    # 显式设置递增的 mtime，key-0 最旧
    for i in range(5):
        os.utime(small_media_cache / f"key-{i}.bin", (i, i))

    mc.enforce_cache_limit(3)

    remaining = sorted(p.stem for p in small_media_cache.glob("*.bin"))
    assert remaining == ["key-2", "key-3", "key-4"]
