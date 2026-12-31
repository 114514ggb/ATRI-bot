"""登录 / 注销 / 当前会话"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Request
from pydantic import BaseModel

from .deps import bearer_token, get_state, public
from .errors import ApiError
from .response import ok

log = logging.getLogger("atri-bot.WebPanel")

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginBody(BaseModel):
    token: str


def _locked_error(remaining: float) -> ApiError:
    seconds = int(remaining) + 1
    return ApiError(
        "auth.locked",
        f"尝试次数过多，请 {seconds} 秒后重试",
        429,
        details={"retry_after": seconds},
        headers={"Retry-After": str(seconds)},
    )


@router.post("/login")
@public
async def login(body: LoginBody, request: Request) -> dict:
    state = get_state(request)
    if not state.master_token():
        raise ApiError("auth.not_configured", "面板未配置访问口令（web_panel.access_token 或 ATRI_PANEL_TOKEN）", 503)

    ip = request.client.host if request.client else "?"
    remaining = state.guard.lock_remaining(ip)
    if remaining is not None:
        raise _locked_error(remaining)

    if not state.verify_master(body.token):
        locked = state.guard.register_failure(ip)
        if state.fail_delay > 0:
            await asyncio.sleep(state.fail_delay)
        if locked is not None:
            log.warning("面板登录连续失败（%s），已锁定 %d 秒", ip, int(locked))
            raise _locked_error(locked)
        left = state.guard.failures_left(ip)
        log.warning("面板登录失败（%s），剩余尝试次数 %d", ip, left)
        raise ApiError("auth.invalid", f"口令错误（还可尝试 {left} 次）", 401, details={"attempts_left": left})

    state.guard.reset(ip)
    ttl = state.ttl_seconds()
    token = state.sessions.create(ttl)
    log.info("面板登录成功（%s），会话有效期 %d 分钟", ip, ttl // 60)
    return ok({"token": token, "expires_in": ttl})


@router.post("/logout")
async def logout(request: Request) -> dict:
    get_state(request).sessions.revoke(bearer_token(request))
    return ok(None)


@router.get("/me")
async def me(request: Request) -> dict:
    remaining = get_state(request).sessions.remaining(bearer_token(request)) or 0.0
    return ok({"expires_in": int(remaining)})
