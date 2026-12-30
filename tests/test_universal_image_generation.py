"""universal_ai_api / ai_api_account_pool OpenAI 兼容生图接口单元测试"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from yarl import URL

from atribot.LLMchat.model_api import image_generation
from atribot.LLMchat.model_api.llm_api_account_pool import ai_api_account_pool
from atribot.LLMchat.model_api.llm_types import ImageGenerationResult
from atribot.LLMchat.model_api.universal_async_llm_api import universal_ai_api

# 最小合法 PNG / JPEG 魔数测试字节
_TINY_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
_TINY_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
_TINY_PNG_B64 = base64.b64encode(_TINY_PNG).decode("ascii")
_TINY_JPEG_B64 = base64.b64encode(_TINY_JPEG).decode("ascii")


class _MockResponse:
    def __init__(self, payload: dict[str, Any], status: int = 200) -> None:
        self.status = status
        self._payload = payload

    async def json(self) -> dict[str, Any]:
        return self._payload

    async def text(self) -> str:
        import json

        return json.dumps(self._payload)

    def raise_for_status(self) -> None:
        if self.status >= 400:
            req_info = aiohttp.RequestInfo(
                url=URL("http://example.test/image"),
                method="POST",
                headers={},  # type: ignore[arg-type]
                real_url=URL("http://example.test/image"),
            )
            raise aiohttp.ClientResponseError(
                req_info, (), status=self.status, message="HTTP Error"
            )

    async def __aenter__(self) -> "_MockResponse":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


class _RecordingSession:
    def __init__(self, responses: list[_MockResponse]) -> None:
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses)

    def post(self, url: str, **kwargs: Any) -> _MockResponse:
        self.calls.append({"url": url, **kwargs})
        if len(self._responses) > 1:
            return self._responses.pop(0)
        return self._responses[0]


@pytest.mark.asyncio
async def test_prompt_is_mandatory_and_rejects_blank() -> None:
    api = universal_ai_api(
        api_key="sk-test",
        base_url="https://api.openai.com/v1/images/generations",
    )
    api.client = _RecordingSession([_MockResponse({})])  # type: ignore[assignment]

    with pytest.raises(ValueError, match="prompt"):
        await api.generate_image(model="gpt-image-1", prompt="   ")


@pytest.mark.asyncio
async def test_image_paths_and_image_urls_strict_parameter_separation(
    tmp_path: Path,
) -> None:
    local_img = tmp_path / "ref.png"
    local_img.write_bytes(_TINY_PNG)

    api = universal_ai_api(
        api_key="sk-test",
        base_url="https://api.openai.com/v1/images/edits",
    )
    api.client = _RecordingSession([_MockResponse({})])  # type: ignore[assignment]

    # 把 URL 误传给 image_paths 应报错
    with pytest.raises(ValueError, match="image_paths"):
        await api.generate_image(
            model="gpt-image-1",
            prompt="edit",
            image_paths=["https://example.com/a.png"],
        )

    # 把本地路径误传给 image_urls 应报错
    with pytest.raises(ValueError, match="image_urls"):
        await api.generate_image(
            model="gpt-image-1",
            prompt="edit",
            image_urls=[str(local_img)],
        )


@pytest.mark.asyncio
async def test_openai_generations_omits_default_response_format_and_parses_result() -> None:
    api = universal_ai_api(
        api_key="sk-test",
        base_url="https://api.openai.com/v1/images/generations",
        extra_body={"chat_only_field": "should_not_leak"},
    )
    session = _RecordingSession(
        [
            _MockResponse(
                {
                    "created": 1700000000,
                    "data": [
                        {
                            "b64_json": _TINY_PNG_B64,
                            "revised_prompt": "a wizard orange cat",
                        }
                    ],
                    "output_format": "png",
                    "usage": {"total_tokens": 120},
                }
            )
        ]
    )
    api.client = session  # type: ignore[assignment]

    result = await api.generate_image(
        model="gpt-image-1",
        prompt="一只巫师橘猫",
        size="1024x1024",
        quality="high",
        output_format="png",
    )

    assert isinstance(result, ImageGenerationResult)
    assert bool(result) is True
    assert len(result.images) == 1
    assert result.first is not None
    assert result.first.b64_json == _TINY_PNG_B64
    assert result.first.mime_type == "image/png"
    assert result.first.revised_prompt == "a wizard orange cat"
    assert result.first.to_bytes() == _TINY_PNG
    assert result.first.data_uri == f"data:image/png;base64,{_TINY_PNG_B64}"
    assert result.b64_list == [_TINY_PNG_B64]
    assert result.usage == {"total_tokens": 120}

    sent = session.calls[-1]
    assert sent["url"] == "https://api.openai.com/v1/images/generations"
    assert sent["json"] == {
        "model": "gpt-image-1",
        "prompt": "一只巫师橘猫",
        "n": 1,
        "size": "1024x1024",
        "quality": "high",
        "output_format": "png",
    }
    assert "response_format" not in sent["json"]
    assert "chat_only_field" not in sent["json"]


@pytest.mark.asyncio
async def test_openai_edits_multipart_combines_image_paths_and_image_urls_with_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_png = tmp_path / "ref1.png"
    local_png.write_bytes(_TINY_PNG)
    local_jpg = tmp_path / "ref2.jpg"
    local_jpg.write_bytes(_TINY_JPEG)
    mask_file = tmp_path / "mask.png"
    mask_file.write_bytes(_TINY_PNG)

    downloaded_urls: list[str] = []

    async def _fake_download_binary(
        url: str,
        *,
        max_bytes: int = 30 * 1024 * 1024,
        session: Any = None,
    ) -> bytes:
        downloaded_urls.append(url)
        return _TINY_PNG

    monkeypatch.setattr(
        image_generation,
        "_download_remote_image_bytes",
        _fake_download_binary,
    )

    api = universal_ai_api(
        api_key="sk-edit",
        base_url="https://api.openai.com/v1/images/edits",
    )
    # 第一次 502 触发重试，验证 FormData 在重试时会重新构建而不会报已消费错误
    session = _RecordingSession(
        [
            _MockResponse({"error": "bad gateway"}, status=502),
            _MockResponse({"created": 1, "data": [{"url": "https://cdn.example/out.webp"}]}),
        ]
    )
    api.client = session  # type: ignore[assignment]

    result = await api.generate_image(
        model="gpt-image-1",
        prompt="把本地两张图和远程图合成",
        image_paths=[local_png, f"file://{local_jpg}"],
        image_urls=["https://example.com/remote_ref.png"],
        mask_path=mask_file,
        input_fidelity="high",
        multipart_image_field="image[]",
        max_attempts=2,
    )

    assert downloaded_urls == ["https://example.com/remote_ref.png"]
    assert len(session.calls) == 2
    assert session.calls[0]["data"] is not session.calls[1]["data"]
    assert isinstance(session.calls[1]["data"], aiohttp.FormData)

    fields = session.calls[1]["data"]._fields
    field_names = [f[0]["name"] for f in fields]
    assert field_names.count("image[]") == 3
    assert "mask" in field_names
    assert "model" in field_names
    assert "prompt" in field_names
    assert "input_fidelity" in field_names

    assert result.url_list == ["https://cdn.example/out.webp"]
    assert result.first is not None
    assert result.first.mime_type == "image/webp"


@pytest.mark.asyncio
async def test_openai_chat_context_and_two_reference_lists_without_extracting_from_context(
    tmp_path: Path,
) -> None:
    local_ref = tmp_path / "local_style.png"
    local_ref.write_bytes(_TINY_PNG)

    api = universal_ai_api(
        api_key="sk-relay",
        base_url="https://relay.example.com/v1/chat/completions",
    )
    md_reply = (
        "已按上下文修改完成：\n"
        "![preview](https://img.example.com/generated/cat_wings.png)\n"
        f"备用内联: data:image/jpeg;base64,{_TINY_JPEG_B64}"
    )
    session = _RecordingSession(
        [
            _MockResponse(
                {
                    "id": "chatcmpl-1",
                    "model": "gpt-4o-image",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": md_reply},
                            "finish_reason": "stop",
                        }
                    ],
                }
            )
        ]
    )
    api.client = session  # type: ignore[assignment]

    history = [
        {"role": "system", "content": "你是一名插画师"},
        {"role": "user", "content": "先画一只趴着的白猫"},
        {"role": "assistant", "content": "好的，已生成白猫草稿"},
    ]
    result = await api.generate_image(
        model="gpt-4o-image",
        prompt="参考本地图与远程图的配色与翅膀加上去",
        messages=history,  # type: ignore[arg-type]
        image_paths=[str(local_ref)],
        image_urls=["https://example.com/wing_ref.png"],
    )

    sent_body = session.calls[-1]["json"]
    assert session.calls[-1]["url"] == "https://relay.example.com/v1/chat/completions"
    assert sent_body["messages"][:3] == history
    last_msg = sent_body["messages"][3]
    assert last_msg["role"] == "user"
    assert last_msg["content"] == [
        {"type": "text", "text": "参考本地图与远程图的配色与翅膀加上去"},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_TINY_PNG_B64}"}},
        {"type": "image_url", "image_url": {"url": "https://example.com/wing_ref.png"}},
    ]

    assert len(result.images) == 2
    assert result.b64_list == [_TINY_JPEG_B64]
    assert result.url_list == ["https://img.example.com/generated/cat_wings.png"]
    assert "已按上下文修改完成" in result.text


@pytest.mark.asyncio
async def test_account_pool_rotates_bearer_key_on_401_for_json_and_multipart(
    tmp_path: Path,
) -> None:
    local_ref = tmp_path / "edit.png"
    local_ref.write_bytes(_TINY_PNG)

    pool = ai_api_account_pool(
        api_key_pool=["sk-bad", "sk-good"],
        base_url="https://api.openai.com/v1/images/generations",
    )
    gen_session = _RecordingSession(
        [
            _MockResponse({"error": "invalid api key"}, status=401),
            _MockResponse({"data": [{"b64_json": _TINY_PNG_B64}]}),
        ]
    )
    pool.client = gen_session  # type: ignore[assignment]

    res = await pool.generate_image(model="gpt-image-1", prompt="draw a cat")
    assert res.b64_list == [_TINY_PNG_B64]
    assert len(gen_session.calls) == 2
    assert gen_session.calls[0]["headers"]["Authorization"] == "Bearer sk-bad"
    assert gen_session.calls[1]["headers"]["Authorization"] == "Bearer sk-good"

    # 验证显式 url 覆盖到 /v1/images/edits 时 multipart 遇到 401 也能轮换 Key 重试
    edit_session = _RecordingSession(
        [
            _MockResponse({"error": "unauthorized"}, status=401),
            _MockResponse({"data": [{"b64_json": _TINY_JPEG_B64}]}),
        ]
    )
    pool.client = edit_session  # type: ignore[assignment]
    edit_res = await pool.generate_image(
        model="gpt-image-1",
        prompt="edit this",
        image_paths=[local_ref],
        url="https://api.openai.com/v1/images/edits",
    )
    assert edit_res.b64_list == [_TINY_JPEG_B64]
    assert len(edit_session.calls) == 2
    assert edit_session.calls[0]["headers"]["Authorization"] == "Bearer sk-bad"
    assert edit_session.calls[1]["headers"]["Authorization"] == "Bearer sk-good"


def test_load_local_image_file_supports_windows_and_standard_file_uris(
    tmp_path: Path,
) -> None:
    sub_dir = tmp_path / "dir with space"
    sub_dir.mkdir()
    img_file = sub_dir / "ref.png"
    img_file.write_bytes(_TINY_PNG)

    standard_uri = img_file.as_uri()  # Windows 下形如 file:///C:/.../dir%20with%20space/ref.png
    loaded = image_generation.load_local_image_file(standard_uri)
    assert loaded.data == _TINY_PNG
    assert loaded.mime_type == "image/png"
    assert loaded.filename == "ref.png"


@pytest.mark.asyncio
async def test_download_remote_image_propagates_http_client_error_without_duplicate_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from atribot.common_utils.http_client import HTTPClient
    from atribot.core.service_container import container

    calls = 0

    class _FailingHttpClient:
        async def get_bytes(self, url: str, max_bytes: int | None = None) -> bytes:
            nonlocal calls
            calls += 1
            raise ValueError("下载失败，状态码: 404")

    fake_http = _FailingHttpClient()
    monkeypatch.setattr(container, "exists", lambda name: name == "HTTPClient")
    monkeypatch.setattr(
        container,
        "get_by_type",
        lambda cls: fake_http if cls is HTTPClient else None,
    )

    def _should_not_create_temp_session(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("HTTPClient 已存在且报错时不应再建临时会话重复下载")

    monkeypatch.setattr(image_generation, "create_session", _should_not_create_temp_session)

    with pytest.raises(ValueError, match="404"):
        await image_generation.load_remote_image_url(
            "https://example.com/missing.png", require_bytes=True
        )
    assert calls == 1


@pytest.mark.asyncio
async def test_non_200_2xx_response_succeeds_without_api_error_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    api = universal_ai_api(
        api_key="sk-test",
        base_url="https://api.openai.com/v1/images/generations",
    )
    api.client = _RecordingSession(  # type: ignore[assignment]
        [_MockResponse({"data": [{"b64_json": _TINY_PNG_B64}]}, status=201)]
    )

    res = await api.generate_image(model="gpt-image-1", prompt="cat")
    assert res.first is not None
    assert res.first.as_source() == f"data:image/png;base64,{_TINY_PNG_B64}"
    assert "API Error" not in caplog.text
