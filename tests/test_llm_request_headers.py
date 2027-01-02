"""LLM 自定义请求头与 user_id 派生会话 UUID 的测试"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import aiohttp
import pytest
from fastapi import HTTPException
from yarl import URL

from atribot.common_utils.api_identity import session_uuid_for_user
from atribot.common_utils.llm_request_headers import (
    resolve_request_body,
    resolve_request_headers,
)
from atribot.LLMchat.model_api.ai_connection_manager import ai_api_connection
from atribot.LLMchat.model_api.llm_api_account_pool import ai_api_account_pool
from atribot.LLMchat.model_api.universal_async_llm_api import universal_ai_api
from atribot.web_panel.builtin.supplier.service import validate_supplier_config as _validate_supplier_config
from atribot.web_panel.core.errors import ApiError


def test_session_uuid_is_stable_uuid4_per_user() -> None:
    first = session_uuid_for_user("u_123456789")
    again = session_uuid_for_user("u_123456789")
    other = session_uuid_for_user("u_987654321")

    assert first == again
    assert first != other
    parsed = UUID(first)
    assert parsed.version == 4
    assert parsed.variant == UUID("00000000-0000-4000-8000-000000000000").variant


def test_resolve_headers_expands_placeholders_and_skips_without_user() -> None:
    headers = {
        "x-opencode-session": "{{session_uuid}}",
        "X-User": "{{user_id}}",
        "X-Static": "yes",
        "X-Empty": "",
        "X-None": None,
    }
    resolved = resolve_request_headers(headers, user_id="u_42")
    assert resolved == {
        "x-opencode-session": session_uuid_for_user("u_42"),
        "X-User": "u_42",
        "X-Static": "yes",
    }

    without_user = resolve_request_headers(headers)
    assert without_user == {"X-Static": "yes"}


def test_resolve_headers_overrides_and_removal_are_case_insensitive() -> None:
    headers = {"X-Api-Key": "from-config", "X-Session": "{{session_uuid}}"}
    resolved = resolve_request_headers(
        headers,
        user_id="u_1",
        overrides={"x-api-key": "from-call", "X-SESSION": None, "X-Extra": "1"},
    )
    assert resolved == {"x-api-key": "from-call", "X-Extra": "1"}


@pytest.mark.asyncio
async def test_universal_api_sends_resolved_headers_per_request() -> None:
    api = universal_ai_api(api_key="k", base_url="http://example.test/v1")
    api.extra_headers = {"x-opencode-session": "{{session_uuid}}"}

    seen: list[Any] = []

    class _Response:
        status = 200

        async def json(self) -> dict[str, Any]:
            return {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}

        async def __aenter__(self) -> "_Response":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

    class _Session:
        def post(self, url: str, **kwargs: Any) -> _Response:
            seen.append(kwargs.get("headers"))
            return _Response()

    api.client = _Session()  # type: ignore[assignment]

    await api.generate_text_tools(
        model="m",
        messages=[],
        tools=[],
        user_id="u_7",
        headers={"x-opencode-session": "override", "X-Call": "1"},
    )
    assert seen[-1] == {"x-opencode-session": "override", "X-Call": "1"}

    await api.generate_json_ample(model="m", remainder={"messages": []}, user_id="u_7")
    assert seen[-1] == {"x-opencode-session": session_uuid_for_user("u_7")}


def test_account_pool_keeps_rotating_authorization_with_custom_headers() -> None:
    from itertools import cycle

    pool = ai_api_account_pool(api_key_pool=["sk-1", "sk-2"], base_url="http://x")
    pool._headers_cycle = cycle(["sk-1", "sk-2"])
    pool.extra_headers = {"x-opencode-session": "{{session_uuid}}"}

    first = pool.build_request_headers("u_1", {"Authorization": "Bearer hacked"})
    second = pool.build_request_headers("u_1")
    assert first == {
        "x-opencode-session": session_uuid_for_user("u_1"),
        "Authorization": "Bearer sk-1",
    }
    assert second["Authorization"] == "Bearer sk-2"


def test_connection_carries_configured_headers_to_api_object() -> None:
    api = universal_ai_api(api_key="k", base_url="http://x")
    connection = ai_api_connection(
        name="s",
        base_url="http://x",
        api_key="k",
        headers={"x-opencode-session": "{{session_uuid}}"},
        connection_object=api,
    )
    assert connection.headers == {"x-opencode-session": "{{session_uuid}}"}
    assert api.extra_headers == connection.headers


def test_supplier_config_validation_accepts_headers_and_rejects_bad_shape() -> None:
    base = {
        "name": "s",
        "base_url": "http://x",
        "api_key": "k",
        "models": {},
    }
    _validate_supplier_config({"api": [{**base, "headers": {"x-opencode-session": "{{session_uuid}}"}}]})
    _validate_supplier_config(
        {
            "api": [
                {
                    **base,
                    "extra_body": {
                        "user_id": "{{user_id}}",
                        "provider_options": {"session": "{{session_uuid}}", "cache": True},
                    },
                }
            ]
        }
    )

    with pytest.raises(ApiError):
        _validate_supplier_config({"api": [{**base, "headers": ["bad"]}]})
    with pytest.raises(ApiError):
        _validate_supplier_config({"api": [{**base, "headers": {"": "v"}}]})
    with pytest.raises(ApiError):
        _validate_supplier_config({"api": [{**base, "headers": {"X": {"nested": 1}}}]})
    with pytest.raises(ApiError):
        _validate_supplier_config({"api": [{**base, "extra_body": ["bad"]}]})
    with pytest.raises(ApiError):
        _validate_supplier_config({"api": [{**base, "extra_body": {"  ": "v"}}]})


def test_resolve_body_expands_placeholders_and_skips_missing_user() -> None:
    extra_body = {
        "user_id": "{{user_id}}",
        "user": "{{session_uuid}}",
        "static_flag": True,
        "static_num": 42,
        "empty_str": "",
        "none_val": None,
        "nested": {
            "session": "{{session_uuid}}",
            "tag": "chat",
        },
        "nested_only_placeholder": {
            "uid": "{{user_id}}",
        },
        "items": ["{{user_id}}", "fixed"],
    }

    resolved = resolve_request_body(extra_body, user_id="u_99")
    assert resolved == {
        "user_id": "u_99",
        "user": session_uuid_for_user("u_99"),
        "static_flag": True,
        "static_num": 42,
        "nested": {
            "session": session_uuid_for_user("u_99"),
            "tag": "chat",
        },
        "nested_only_placeholder": {
            "uid": "u_99",
        },
        "items": ["u_99", "fixed"],
    }

    without_user = resolve_request_body(extra_body)
    assert without_user == {
        "static_flag": True,
        "static_num": 42,
        "nested": {"tag": "chat"},
        "items": ["fixed"],
    }


@pytest.mark.asyncio
async def test_universal_api_omits_user_id_by_default_and_merges_extra_body_for_chat_only() -> None:
    api = universal_ai_api(api_key="k", base_url="http://example.test/v1")

    seen_bodies: list[dict[str, Any]] = []

    class _Response:
        status = 200

        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload
            self.content = self._iter_sse()

        async def _iter_sse(self):
            yield b'data: {"choices":[{"delta":{"content":"hi"}}]}\n'
            yield b"data: [DONE]\n"

        async def json(self) -> dict[str, Any]:
            if "input" in self._payload:
                return {"data": [{"embedding": [0.1, 0.2]}]}
            return {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}

        async def __aenter__(self) -> "_Response":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

    class _Session:
        def post(self, url: str, **kwargs: Any) -> _Response:
            body = dict(kwargs.get("json") or {})
            seen_bodies.append(body)
            return _Response(body)

    api.client = _Session()  # type: ignore[assignment]

    # 1. 未配置 extra_body 时：即使传了 user_id，请求体默认也不带 user_id
    await api.generate_text_tools(model="m", messages=[], tools=[], user_id="u_7")
    assert "user_id" not in seen_bodies[-1]

    await api.generate_text_lightweight(model="m", messages=[], user_id="u_7")
    assert "user_id" not in seen_bodies[-1]

    await api.generate_json_ample(model="m", remainder={"messages": []}, user_id="u_7")
    assert "user_id" not in seen_bodies[-1]

    await api.generate_json_ample_stream(model="m", remainder={"messages": []}, user_id="u_7")
    assert "user_id" not in seen_bodies[-1]

    # 2. 配置 extra_body 后：聊天请求注入解析后的字段，且不会覆盖 model 等显式字段
    connection = ai_api_connection(
        name="s",
        base_url="http://example.test/v1",
        api_key="k",
        extra_body={
            "user_id": "{{user_id}}",
            "session": "{{session_uuid}}",
            "model": "should-not-override",
        },
        connection_object=api,
    )
    assert api.extra_body == connection.extra_body

    await api.generate_json_ample(model="real-model", remainder={"messages": []}, user_id="u_7")
    assert seen_bodies[-1]["user_id"] == "u_7"
    assert seen_bodies[-1]["session"] == session_uuid_for_user("u_7")
    assert seen_bodies[-1]["model"] == "real-model"

    await api.generate_json_ample_stream(model="real-model", remainder={"messages": []}, user_id="u_7")
    assert seen_bodies[-1]["user_id"] == "u_7"
    assert seen_bodies[-1]["session"] == session_uuid_for_user("u_7")
    assert seen_bodies[-1]["model"] == "real-model"

    # 3. 向量嵌入请求不注入 extra_body
    vec = await api.generate_embedding_vector(model="embed-m", input="hello", user_id="u_7")
    assert vec == [0.1, 0.2]
    assert "user_id" not in seen_bodies[-1]
    assert "session" not in seen_bodies[-1]


@pytest.mark.asyncio
async def test_account_pool_blocks_400_immediately_and_rotates_key_on_401() -> None:
    req_info = aiohttp.RequestInfo(
        url=URL("http://example.test/v1/chat/completions"),
        method="POST",
        headers={},  # type: ignore[arg-type]
        real_url=URL("http://example.test/v1/chat/completions"),
    )
    pool = ai_api_account_pool(
        api_key_pool=["sk-bad", "sk-good"],
        base_url="http://example.test/v1/chat/completions",
    )

    used_auth: list[str] = []
    next_statuses: list[int] = []

    class _MockResp:
        def __init__(self, status: int) -> None:
            self.status = status
            self.content = self._iter_sse()

        async def _iter_sse(self):
            yield b'data: {"choices":[{"delta":{"content":"ok"}}]}\n'
            yield b"data: [DONE]\n"

        async def json(self) -> dict[str, Any]:
            if self.status != 200:
                return {"error": "err"}
            return {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}

        async def text(self) -> str:
            return '{"error": "err"}'

        def raise_for_status(self) -> None:
            if self.status >= 400:
                raise aiohttp.ClientResponseError(
                    req_info, (), status=self.status, message="HTTP Error"
                )

        async def __aenter__(self) -> "_MockResp":
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

    class _MockSession:
        def post(self, url: str, **kwargs: Any) -> _MockResp:
            headers = kwargs.get("headers") or {}
            used_auth.append(headers.get("Authorization", ""))
            return _MockResp(next_statuses.pop(0))

    pool.client = _MockSession()  # type: ignore[assignment]

    # 1) 流式 400（请求体非法）：立即阻断不重试
    next_statuses[:] = [400, 200]
    used_auth.clear()
    with pytest.raises(aiohttp.ClientResponseError) as exc_400:
        async for _ in pool.client_post_stream({"model": "m", "messages": []}):
            pass
    assert exc_400.value.status == 400
    assert len(used_auth) == 1

    # 2) 多 Key 号池遇到 401（单个 Key 失效）：自动轮换到下一张 Key 重试成功（流式 & 非流式一致）
    next_statuses[:] = [401, 200]
    used_auth.clear()
    chunks = [c async for c in pool.client_post_stream({"model": "m", "messages": []})]
    assert len(chunks) == 1
    assert len(used_auth) == 2
    assert used_auth[0] != used_auth[1]

    next_statuses[:] = [401, 200]
    used_auth.clear()
    reply = await pool.generate_json_ample("m", {"messages": []})
    assert reply["choices"][0]["message"]["content"] == "ok"
    assert len(used_auth) == 2
    assert used_auth[0] != used_auth[1]


class _RecordingApi:
    """记录记忆模块传入的 headers / user_id / payload 的假模型 API"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def generate_json_ample(
        self,
        model: str,
        remainder: dict[str, Any],
        headers: Any = None,
        user_id: Any = None,
    ) -> dict[str, Any]:
        self.calls.append(
            {"model": model, "payload": remainder, "headers": headers, "user_id": user_id}
        )
        return {
            "choices": [
                {
                    "message": {
                        "content": '{"summarize": "ok", "facts": ["fact-1"], '
                        '"memories": [], "group_topic": {}}'
                    }
                }
            ]
        }


class _FakeVectorStore:
    def __init__(self) -> None:
        self.stored: list[Any] = []

    async def batch_add_memories(self, args: Any) -> None:
        self.stored.extend(args)

    async def batch_update_memories(self, args: Any) -> None:
        return None


class _RecordingRag:
    """记录 calculate_embedding 传入的 headers / user_id"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.vector_store = _FakeVectorStore()

    async def calculate_embedding(
        self,
        document: Any,
        *,
        headers: Any = None,
        user_id: Any = None,
    ) -> list[float]:
        self.calls.append({"document": document, "headers": headers, "user_id": user_id})
        return [0.1, 0.2]


@pytest.mark.asyncio
async def test_memory_extractor_uses_prompt_scoped_user_id() -> None:
    from atribot.common_utils import (
        MEMORY_API_USER_ID,
        MEMORY_CONSOLIDATION_API_USER_ID,
        MEMORY_GROUP_API_USER_ID,
        MEMORY_GROUP_DECISION_API_USER_ID,
        MEMORY_PRIVATE_API_USER_ID,
        MEMORY_SUMMARIZE_API_USER_ID,
    )
    from atribot.LLMchat.memory.memory_extractor import MemoryExtractor
    from atribot.LLMchat.memory.prompts import (
        FACT_RETRIEVAL_PROMPT,
        GROUP_MEMORY_DECISION_PROMPT,
        MEMORY_CONSOLIDATION_PROMPT,
        PURE_GROUP_FACT_RETRIEVAL_PROMPT,
        SUMMARIZE_CONTEXT_SYSTEM_PROMPT,
    )

    api = _RecordingApi()
    rag = _RecordingRag()
    extractor = MemoryExtractor(
        supplier=api,  # type: ignore[arg-type]
        model_name="m",
        rag=rag,  # type: ignore[arg-type]
        retriever=object(),  # type: ignore[arg-type]
        request_concurrency_limit=1,
    )

    overrides = {"x-call": "1"}
    result = await extractor.summarize_context("ctx", headers=overrides)
    assert result == "ok"
    assert api.calls[-1]["headers"] == overrides
    assert api.calls[-1]["user_id"] == MEMORY_SUMMARIZE_API_USER_ID

    await extractor.extract_and_summarize_facts("m")
    assert api.calls[-1]["user_id"] == MEMORY_PRIVATE_API_USER_ID

    await extractor.extract_and_summarize_group_facts("m", bot_id=1)
    assert api.calls[-1]["user_id"] == MEMORY_GROUP_API_USER_ID

    await extractor.request_return_json_content("m", GROUP_MEMORY_DECISION_PROMPT)
    assert api.calls[-1]["user_id"] == MEMORY_GROUP_DECISION_API_USER_ID

    await extractor.merge_cluster_event_with_llm("fact", [])
    assert api.calls[-1]["user_id"] == MEMORY_CONSOLIDATION_API_USER_ID

    await extractor.request_return_json_content("m", "unrelated")
    assert api.calls[-1]["user_id"] == MEMORY_API_USER_ID

    await extractor.extract_stored_message([], 123)
    assert extractor.rag.calls[-1]["user_id"] == MEMORY_API_USER_ID
    assert api.calls[-1]["user_id"] == MEMORY_PRIVATE_API_USER_ID

    assert extractor._api_user_id_for_prompt(FACT_RETRIEVAL_PROMPT) == MEMORY_PRIVATE_API_USER_ID
    assert extractor._api_user_id_for_prompt(PURE_GROUP_FACT_RETRIEVAL_PROMPT) == MEMORY_GROUP_API_USER_ID
    assert extractor._api_user_id_for_prompt(SUMMARIZE_CONTEXT_SYSTEM_PROMPT) == MEMORY_SUMMARIZE_API_USER_ID
    assert extractor._api_user_id_for_prompt(MEMORY_CONSOLIDATION_PROMPT) == MEMORY_CONSOLIDATION_API_USER_ID


@pytest.mark.asyncio
async def test_memory_group_extraction_uses_group_prompt_ids() -> None:
    from atribot.common_utils import MEMORY_GROUP_API_USER_ID
    from atribot.LLMchat.memory.memory_extractor import MemoryExtractor

    api = _RecordingApi()
    rag = _RecordingRag()
    extractor = MemoryExtractor(
        supplier=api,  # type: ignore[arg-type]
        model_name="m",
        rag=rag,  # type: ignore[arg-type]
        retriever=object(),  # type: ignore[arg-type]
        request_concurrency_limit=1,
    )

    await extractor.extract_stored_group_message_advanced(
        "messages", bot_id=1, group_id=456, headers={"x": "1"}
    )
    assert api.calls
    assert api.calls[-1]["user_id"] == MEMORY_GROUP_API_USER_ID
    assert {call["headers"].get("x") for call in api.calls} == {"1"}


@pytest.mark.asyncio
async def test_rag_calculate_embedding_forwards_headers_and_user_id() -> None:
    from atribot.LLMchat.RAG.rag import RAGManager

    rag = RAGManager.__new__(RAGManager)
    rag.embedding_model = "embed"
    rag.dimensions = 4
    recorded: list[dict[str, Any]] = []

    class _EmbeddingApi:
        async def generate_embedding_vector(self, **kwargs: Any) -> list[float]:
            recorded.append(kwargs)
            return [0.5]

    rag.embedding_api = _EmbeddingApi()  # type: ignore[assignment]

    result = await rag.calculate_embedding(
        "hello", headers={"x": "1"}, user_id="u_5"
    )
    assert result == [0.5]
    assert recorded[-1]["headers"] == {"x": "1"}
    assert recorded[-1]["user_id"] == "u_5"
