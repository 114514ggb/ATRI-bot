"""tests 共享夹具

只放跨文件复用的东西：

- ``media_cache_dir`` / ``small_media_cache``：把媒体缓存目录重定向到 ``tmp_path``
- ``integration`` marker 注册（离线链路集成测试）
"""

from __future__ import annotations

from pathlib import Path

import pytest

from atribot.common_utils.file import media_cache as mc


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "integration: 离线链路集成测试（假适配器 + 假 LLM + 假 DB，不依赖外部服务）",
    )


@pytest.fixture
def media_cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把媒体缓存目录指向临时目录，测试结束自动还原"""
    monkeypatch.setattr(mc, "_cache_dir", tmp_path)
    return tmp_path


@pytest.fixture
def small_media_cache(media_cache_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """媒体缓存目录指向临时目录，并把单文件体积上限压到 1KB"""
    monkeypatch.setattr(mc, "MAX_FILE_BYTES", 1024)
    return media_cache_dir
