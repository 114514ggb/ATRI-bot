"""后台任务（job）：长操作 ``POST`` 返回 202 + job_id，``GET /jobs/{id}`` 查询，进度推到 ``jobs`` 主题"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .errors import ApiError
from .response import ok
from .stream import StreamHub

log = logging.getLogger("atri-bot.WebPanel")

JOBS_TOPIC = "jobs"
MAX_FINISHED_JOBS = 200

JobStatus = Literal["pending", "running", "succeeded", "failed", "cancelled"]
FINISHED: tuple[str, ...] = ("succeeded", "failed", "cancelled")


@dataclass
class Job:
    id: str
    kind: str
    status: JobStatus = "pending"
    progress: Optional[float] = None
    message: str = ""
    result: Any = None
    error: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status,
            "progress": self.progress,
            "message": self.message,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
        }


class JobContext:
    """交给任务函数，用来上报进度"""

    def __init__(self, manager: "JobManager", job: Job) -> None:
        self._manager = manager
        self.job = job

    def progress(self, value: Optional[float] = None, message: str = "") -> None:
        if value is not None:
            self.job.progress = max(0.0, min(1.0, float(value)))
        if message:
            self.job.message = message
        self._manager._publish(self.job)


JobFunc = Callable[[JobContext], Awaitable[Any]]


class JobManager:
    def __init__(self, hub: StreamHub, max_finished: int = MAX_FINISHED_JOBS) -> None:
        self.hub = hub
        self.max_finished = max_finished
        self._jobs: "OrderedDict[str, Job]" = OrderedDict()
        self._tasks: Dict[str, asyncio.Task] = {}

    def submit(self, kind: str, func: JobFunc) -> Job:
        """必须在事件循环内调用；任务异常记为 failed，不向外抛"""
        job = Job(id=secrets.token_hex(8), kind=kind)
        self._jobs[job.id] = job
        self._tasks[job.id] = asyncio.create_task(self._run(job, func), name=f"panel.job.{kind}")
        self._publish(job)
        return job

    async def _run(self, job: Job, func: JobFunc) -> None:
        job.status = "running"
        self._publish(job)
        try:
            job.result = await func(JobContext(self, job))
            job.status = "succeeded"
            job.progress = 1.0
        except asyncio.CancelledError:
            job.status = "cancelled"
        except Exception as exc:
            log.exception("面板后台任务失败: %s (%s)", job.kind, job.id)
            job.status = "failed"
            job.error = str(exc) or type(exc).__name__
        finally:
            job.finished_at = time.time()
            self._tasks.pop(job.id, None)
            self._publish(job)
            self._trim()

    def get(self, job_id: str) -> Optional[Job]:
        return self._jobs.get(job_id)

    def list(self) -> List[Job]:
        return list(reversed(self._jobs.values()))

    def cancel(self, job_id: str) -> bool:
        task = self._tasks.get(job_id)
        if task is None:
            return False
        task.cancel()
        return True

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _publish(self, job: Job) -> None:
        self.hub.publish(JOBS_TOPIC, job.to_dict())

    def _trim(self) -> None:
        finished = [j.id for j in self._jobs.values() if j.status in FINISHED]
        for job_id in finished[: max(0, len(finished) - self.max_finished)]:
            del self._jobs[job_id]


def accepted(job: Job) -> JSONResponse:
    """长操作接口的标准返回：202 + ``{"data": job}``"""
    return JSONResponse(ok(job.to_dict()), status_code=202)


router = APIRouter(prefix="/jobs", tags=["jobs"])


def _jobs(request: Request) -> JobManager:
    return request.app.state.panel.jobs


def _require(request: Request, job_id: str) -> Job:
    job = _jobs(request).get(job_id)
    if job is None:
        raise ApiError("jobs.not_found", "任务不存在或已过期", 404)
    return job


@router.get("")
async def list_jobs(request: Request) -> dict:
    return ok([job.to_dict() for job in _jobs(request).list()])


@router.get("/{job_id}")
async def get_job(job_id: str, request: Request) -> dict:
    return ok(_require(request, job_id).to_dict())


@router.delete("/{job_id}")
async def cancel_job(job_id: str, request: Request) -> dict:
    job = _require(request, job_id)
    if not _jobs(request).cancel(job_id):
        raise ApiError("jobs.finished", "任务已结束，无法取消", 409)
    return ok(job.to_dict())
