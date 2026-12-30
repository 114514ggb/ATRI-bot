from collections.abc import Mapping
from itertools import cycle
from typing import Any, Dict, List

import aiohttp

from atribot.common_utils.net_utils import (
    create_session,
    create_tcp_connector,
)
from atribot.LLMchat.model_api.universal_async_llm_api import universal_ai_api


class ai_api_account_pool(universal_ai_api):
    """异步号池API"""

    def __init__(
        self,
        api_key_pool: List[str] | None = None,
        base_url: str = "https://api.deepseek.com/chat/completions",
        tools: list | None = None,
        extra_headers: Mapping[str, Any] | None = None,
        extra_body: Mapping[str, Any] | None = None,
    ):
        super().__init__(
            base_url=base_url,
            tools=tools,
            extra_headers=extra_headers,
            extra_body=extra_body,
        )

        self._pool_size = len(api_key_pool) if api_key_pool else 0
        self._headers_cycle = cycle(api_key_pool if api_key_pool else [])

        self.client: aiohttp.ClientSession | None = None

    @staticmethod
    def _is_non_retryable_pool_status(status: int, pool_size: int) -> bool:
        """号池请求是否应立即阻断：参数/路由类 4xx 直接阻断；多 Key 时允许 401/403 轮换 Key 重试"""
        if not (400 <= status < 500):
            return False
        if status in (408, 429):
            return False
        if pool_size > 1 and status in (401, 403):
            return False
        return True

    def _is_non_retryable_status(self, status: int) -> bool:
        return self._is_non_retryable_pool_status(status, self._pool_size)

    def build_request_headers(
        self,
        user_id: str | int | None = None,
        headers: Mapping[str, Any] | None = None,
    ) -> Dict[str, str]:
        """构建带号池轮询 Bearer 鉴权与自定义占位符解析的请求头。

        Args:
            user_id: 请求侧 user_id，用于解析自定义头占位符。
            headers: 本次请求覆盖的自定义请求头。

        Returns:
            Dict[str, str]: 包含当前轮询 ``Authorization: Bearer`` 的完整额外请求头字典。
        """
        build = super().build_request_headers(
            user_id,
            {**(headers or {}), "Authorization": None},
        )
        build["Authorization"] = f"Bearer {next(self._headers_cycle)}"
        return build

    async def initialize(self):
        """异步初始化方法"""
        if self.client is None:
            self.client = create_session(
                connector=create_tcp_connector(
                    limit=100,                  # 最大连接数
                    limit_per_host=5,           # 单主机保持连接数
                    force_close=False,          # 允许keepalive
                    enable_cleanup_closed=True, # 自动清理关闭连接
                    keepalive_timeout=20,       # keepalive超时
                ),
                timeout=aiohttp.ClientTimeout(total=180, connect=20),  # 细分连接超时和总超时
                headers={
                    "Accept": "application/json",
                    "User-Agent": "ATRI-bot/1.0 (+https://github.com/114514ggb/ATRI)",
                },
            )
        return self