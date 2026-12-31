"""M7.3 长期记忆 HTTP 路由"""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from atribot.web_panel_v2.core.jobs import accepted
from atribot.web_panel_v2.core.response import ok

from . import service

router = APIRouter()


class MemoryUpdateBody(BaseModel):
    event: Optional[str] = None
    category: Optional[str] = None
    importance: Optional[int] = Field(default=None, ge=1, le=10)
    credibility: Optional[int] = Field(default=None, ge=1, le=10)


class BatchDeleteBody(BaseModel):
    ids: List[int] = Field(default_factory=list, max_length=500)


class ConsolidateBody(BaseModel):
    cleanup_expired: bool = True
    threshold: float = Field(default=0.15, ge=0.0, le=2.0)
    recent_days: int = Field(default=7, ge=1, le=365)
    use_llm_merge: bool = False
    min_cluster_size: int = Field(default=2, ge=2, le=50)


@router.get("/categories")
async def get_categories() -> dict:
    return ok({"items": list(service.MEMORY_CATEGORIES)})


@router.get("/")
async def list_memories(
    cursor: Optional[str] = None,
    limit: int = Query(default=30, ge=1, le=200),
    category: Optional[str] = None,
    user_id: Optional[int] = None,
    group_id: Optional[int] = None,
    search: Optional[str] = None,
) -> dict:
    page = await service.query_memories_page(
        cursor=cursor,
        limit=limit,
        category=category,
        user_id=user_id,
        group_id=group_id,
        search=search,
    )
    return ok(page)


@router.put("/{memory_id}")
async def update_memory(memory_id: int, body: MemoryUpdateBody) -> dict:
    return ok(
        await service.update_memory_item(
            memory_id,
            event=body.event,
            category=body.category,
            importance=body.importance,
            credibility=body.credibility,
        )
    )


@router.delete("/{memory_id}")
async def delete_memory(memory_id: int) -> dict:
    return ok(await service.delete_memory_item(memory_id))


@router.post("/batch-delete")
async def batch_delete(body: BatchDeleteBody) -> dict:
    return ok(await service.batch_delete_items(body.ids))


@router.post("/consolidate")
async def submit_consolidate(body: ConsolidateBody, request: Request) -> JSONResponse:
    # 提交前先同步校验 MemorySystem 是否就绪，避免不可用时仍返回 202
    service.require_memory_system_for_job()
    jobs = request.app.state.panel.jobs
    job = jobs.submit(
        "memory.consolidate",
        lambda jctx: service.run_consolidate_job(
            jctx,
            cleanup_expired=body.cleanup_expired,
            threshold=body.threshold,
            recent_days=body.recent_days,
            use_llm_merge=body.use_llm_merge,
            min_cluster_size=body.min_cluster_size,
        ),
    )
    return accepted(job)
