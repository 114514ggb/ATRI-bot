import asyncio
import json
import logging
import sys
import uuid
from asyncio import CancelledError, Event, Task, create_task, gather, sleep
from collections.abc import Awaitable, Callable
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

import uvicorn
import websockets
from websockets.datastructures import Headers
from websockets.legacy.client import WebSocketClientProtocol
from websockets.legacy.server import Serve, WebSocketServerProtocol
from websockets.legacy.server import WebSocketServer as WSServer
from websockets.protocol import State

from atribot.common_utils.net_utils import try_bind_port
from atribot.core.platform.inbound import InboundPump


class _DuplexRPC:
    """双工 RPC 通道的公共部件:echo 解复用 + 入站投递

    OneBot 的 action 回包（``echo``）与事件共用同一条 socket,回包只能由读取
    循环读取。因此读取循环必须保持“只读”：不能 ``await`` 业务逻辑，否则 sink
    调用 API 等待 echo 时会与读取循环互相等待，直到 echo 超时

    本基类只负责两件事,socket 读取循环与连接管理由子类提供：

    1. ``_resolve_echo()``：把带 echo 的帧回填给等待中的 future(只能在 reader 调用）；
    2. ``_handle_frame()``：把事件帧交给 :class:`InboundPump`，由独立 worker 执行 sink。
    """

    def __init__(self, *, log: logging.Logger, echo_timeout: float, pump_name: str) -> None:
        self.log = log
        self.echo_timeout = echo_timeout
        self.pending_requests: dict[str, asyncio.Future] = {}
        self._pump = InboundPump(log=log, name=pump_name)

    def set_event_sink(self, sink: Callable[[Any], Awaitable[None]]) -> None:
        """注册事件接收器"""
        self._pump.set_sink(sink)

    def clear_event_sink(self) -> None:
        """移除事件接收器"""
        self._pump.clear_sink()

    def pump_stats(self) -> dict[str, Any]:
        """入站泵的运行状态快照"""
        return self._pump.stats()

    def _resolve_echo(self, data: dict) -> bool:
        """回填等待中的 echo future,返回 True 表示该帧是 RPC 回包"""
        echo_id = data.get("echo")
        if not echo_id:
            return False
        future = self.pending_requests.pop(echo_id, None)
        if future is not None and not future.done():
            future.set_result(data)
        return True

    def _ignore_payload(self, data: dict) -> bool:
        """子类可覆写：返回 True 表示该帧不是业务事件，直接忽略"""
        return False

    def _handle_frame(self, raw: str | bytes) -> None:
        """处理一条原始帧"""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            self.log.error("JSON 解析错误: %s", e)
            return
        if not isinstance(data, dict):
            return
        if self._resolve_echo(data):
            return
        if self._ignore_payload(data):
            return
        self._pump.submit(data)

    @property
    def is_running(self) -> bool:
        return self._running

    async def wait_for_connection(self, timeout: Optional[float] = None) -> bool:
        """等待连接建立

        Args:
            timeout: 超时时间(秒)，None 表示无限等待

        Returns:
            是否在超时前成功连接
        """
        try:
            if timeout is not None:
                await asyncio.wait_for(self._connected.wait(), timeout=timeout)
            else:
                await self._connected.wait()
            return True
        except asyncio.TimeoutError:
            return False

    async def send(self, data: dict, with_echo: bool = False) -> Optional[dict]:
        """发送 action 报文

        Args:
            data: 要发送的数据字典
            with_echo: 是否等待并返回 echo 响应

        Returns:
            echo 响应字典(with_echo=True 时），否则 None

        Raises:
            ConnectionError: 连接未建立（立即失败，不再等 echo 超时）
            TimeoutError: 等待 echo 超时
        """
        websocket = getattr(self, "websocket", None)
        if websocket is None:
            raise ConnectionError("WebSocket 未连接，无法发送")

        if not with_echo:
            await websocket.send(json.dumps(data))
            return None

        echo_id = str(uuid.uuid4())
        data["echo"] = echo_id
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self.pending_requests[echo_id] = future
        try:
            await websocket.send(json.dumps(data))
            return await asyncio.wait_for(future, timeout=self.echo_timeout)
        except asyncio.TimeoutError:
            raise TimeoutError(f"等待 echo 响应超时 ({self.echo_timeout}秒)") from None
        finally:
            self.pending_requests.pop(echo_id, None)


class OneBotWSClient(_DuplexRPC):
    """OneBot WebSocket 正向连接客户端"""

    def __init__(
        self,
        url: str = "127.0.0.1:8080",
        access_token: Optional[str] = None,
        max_retries: int = 120,
        retry_delay: float = 1.0,
        echo_timeout: float = 15.0,
        log: logging.Logger | None = None,
        path: Optional[str] = None,
    ):
        super().__init__(
            log=log or logging.getLogger("OneBotWSClient"),
            echo_timeout=echo_timeout,
            pump_name="OneBot.inbound",
        )
        self.url = url
        self.access_token = access_token
        self.path = path
        self.max_retries = max_retries
        self.retry_delay = retry_delay

        # 连接状态
        self.websocket: Optional[WebSocketClientProtocol] = None
        self._running = False
        self._connected = Event()
        self._retry_count = 0

        # 任务管理
        self._tasks: list[Task] = []

    def _build_uri(self) -> str:
        """构建 WebSocket URI

        `path` 为 None 时沿用 NapCat 的默认路径逻辑；指定后使用自定义路径
        （SnowLuma 默认路径为 `/`）。
        """
        protocol = "ws://"
        if self.path is not None:
            path = "/" + self.path.strip("/")
            uri = f"{protocol}{self.url}{path}"
            if self.access_token:
                sep = "&" if "?" in uri else "?"
                uri = f"{uri}{sep}access_token={self.access_token}"
        elif self.access_token:
            uri = f"{protocol}{self.url}/websocket?access_token={self.access_token}"
        else:
            uri = f"{protocol}{self.url}/"
        self.log.info("目标 URI: %s", uri.replace(self.access_token or "", "***") if self.access_token else uri)
        return uri

    async def _connect(self) -> None:
        """连接到 WebSocket 服务器"""
        self.log.info("正在尝试连接 %s ...", self.url)
        while self._retry_count < self.max_retries and self._running:
            try:
                self.websocket = await websockets.connect(
                    self._build_uri(),
                    ping_interval=20,
                    ping_timeout=10,
                    close_timeout=10,
                )
                self.log.info("WebSocket 连接成功: %s (耗时 %.1fs)", self.url, self._retry_count * self.retry_delay)
                self._retry_count = 0
                self._connected.set()
                return
            except Exception as e:
                self._retry_count += 1
                self._connected.clear()
                if self._retry_count >= self.max_retries:
                    self.log.error(
                        "连接失败，已达最大重试次数 %d 次: %s",
                        self.max_retries, e,
                    )
                    raise
                self.log.warning(
                    "连接失败 (第%d次): %s| %.1f秒后重试...",
                    self._retry_count, e, self.retry_delay,
                )
                await sleep(self.retry_delay)

    async def start(self) -> None:
        """启动客户端"""
        if self._running:
            return
        self._running = True

        try:
            await self._connect()
        except Exception:
            self._running = False
            raise
        self._pump.start()

        self._tasks = [
            create_task(self._receive_messages(), name="OneBot.ws_client.receive"),
        ]

        try:
            await gather(*self._tasks, return_exceptions=False)
        except CancelledError:
            pass
        except Exception as e:
            self.log.exception("事件循环异常: %s", e)
        finally:
            self._running = False

    async def _receive_messages(self) -> None:
        """读取帧：echo 回填 future，事件交给 InboundPump（不在本协程里等业务）"""
        while self._running:
            try:
                if not self.websocket:
                    await self._connected.wait()
                    continue
                raw = await self.websocket.recv()
            except websockets.exceptions.ConnectionClosed as e:
                self._connected.clear()
                if e.code == 1005:
                    self.log.info("WebSocket 连接正常关闭 (code=1005)")
                else:
                    self.log.warning("WebSocket 连接异常关闭: code=%s %s", e.code, e)
                await self._on_connection_closed(e)
                continue
            except CancelledError:
                raise
            except Exception as e:
                self.log.error("接收消息时发生错误: %s", e)
                await self._on_receive_error(e)
                continue
            self._handle_frame(raw)

    async def _on_connection_closed(self, exc: Exception) -> None:
        """连接断开后的默认处理：立即重连（子类可覆写为退避重连）"""
        if not self._running:
            return
        self.log.info("正在重新连接...")
        await self._connect()
        self.log.info("重新连接成功")

    async def _on_receive_error(self, exc: Exception) -> None:
        """接收异常后的默认处理：等待 retry_delay 后重连"""
        if not self._running:
            return
        self._connected.clear()
        self.log.info("将在 %.1f 秒后重试...", self.retry_delay)
        await sleep(self.retry_delay)
        await self._connect()

    async def close(self) -> None:
        """优雅关闭连接"""
        self._running = False
        self._connected.clear()

        # 取消所有任务
        for task in self._tasks:
            if not task.done():
                task.cancel()
        if self._tasks:
            await gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

        await self._pump.stop()

        # 关闭 WebSocket 连接
        if self.websocket:
            await self.websocket.close()
            self.websocket = None

        # 清理资源
        for future in self.pending_requests.values():
            if not future.done():
                future.cancel()
        self.pending_requests.clear()

        self.log.info("WebSocket 客户端已关闭")

    @property
    def retry_count(self) -> int:
        """累计重连尝试次数（连接成功后清零）"""
        return self._retry_count

    @property
    def is_connected(self) -> bool:
        """检查是否已连接"""
        if self.websocket is None:
            return False
        state = getattr(self.websocket, "state", None)
        if state is not None:
            return state is State.OPEN
        return not self.websocket.closed


class OneBotWSServer(_DuplexRPC):
    """OneBot WebSocket 反向连接服务端"""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8080,
        access_token: Optional[str] = None,
        echo_timeout: float = 15.0,
        log: logging.Logger | None = None,
    ):
        super().__init__(
            log=log or logging.getLogger("OneBotWSServer"),
            echo_timeout=echo_timeout,
            pump_name="OneBot.inbound.server",
        )
        self.host = host
        self.port = port
        self.access_token = access_token

        # 连接状态
        self.websocket: Optional[WebSocketServerProtocol] = None
        self._running = False
        self._connected = Event()
        self._server: Optional[WSServer] = None
        self._closed = Event()

    def _verify_token(self, path: str, headers: Headers) -> bool:
        """验证访问令牌（Header 或 URL 参数）"""
        if not self.access_token:
            return True

        # Header: Authorization: Bearer <token>
        if auth_header := headers.get("Authorization"):
            parts = auth_header.split()
            if len(parts) == 2 and parts[0].lower() == "bearer":
                input_token = parts[1]
            else:
                input_token = auth_header
            self.log.debug("检测到 Header 认证信息: %s", input_token)
            if input_token == self.access_token:
                return True

        # URL 参数: ?access_token=<token>
        query = urlparse(path).query
        params = parse_qs(query)
        for key in ("access_token", "token"):
            if key in params and params[key][0] == self.access_token:
                return True

        return False

    async def _handle_client(self, websocket: WebSocketServerProtocol, path: str) -> None:
        """处理客户端连接"""
        if not self._verify_token(path, websocket.request_headers):
            self.log.warning("客户端连接被拒绝: 无效的 access_token")
            await websocket.close(1008, "Invalid access token")
            return

        # 如果已有连接，断开旧连接
        if self.websocket and self.websocket.open:
            self.log.info("断开旧连接，接受新连接")
            await self.websocket.close()

        self.websocket = websocket
        self._connected.set()
        self.log.info("客户端已连接: %s", websocket.remote_address)

        try:
            async for message in websocket:
                self._handle_frame(message)
        except Exception as e:
            self.log.error("连接处理异常: %s", e)
        finally:
            # 分发队列属于服务端生命周期，不能因单个客户端断开而停止
            if self.websocket == websocket:
                self.websocket = None
                self._connected.clear()
                self.log.info("客户端已断开连接")

    async def start(self) -> None:
        """启动服务端（阻塞直到 close() 被调用）"""
        if self._running:
            return
        self._running = True
        self._closed.clear()

        self._server = await Serve(
            self._handle_client,
            self.host,
            self.port,
            ping_interval=20,
            ping_timeout=10,
            close_timeout=10,
        )
        self.log.info("WebSocket 服务器已启动: ws://%s:%d", self.host, self.port)
        self._pump.start()

        try:
            await self._closed.wait()
        except CancelledError:
            pass
        finally:
            self._running = False

    async def close(self) -> None:
        """优雅关闭服务器"""
        self._running = False
        self._connected.clear()
        self._closed.set()
        await self._pump.stop()

        # 关闭客户端连接
        if self.websocket and self.websocket.open:
            await self.websocket.close()
            self.websocket = None

        # 关闭服务器
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

        # 清理未完成的 echo
        for future in self.pending_requests.values():
            if not future.done():
                future.cancel()
        self.pending_requests.clear()

        self.log.info("WebSocket 服务器已关闭")

    @property
    def is_connected(self) -> bool:
        """检查客户端是否已连接"""
        return self.websocket is not None and self.websocket.open


class OneBotHttpServer:
    """OneBot HTTP 服务端"""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8080,
        access_token: Optional[str] = None,
        log: logging.Logger | None = None,
    ):
        self.host = host
        self.port = port
        self.access_token = access_token
        self.log = log or logging.getLogger("OneBotHttpServer")

        self._sink: Callable[[dict], Awaitable[None]] | None = None
        self._running = False
        self._uvicorn_server = None

    def set_event_sink(self, sink: Callable[[dict], Awaitable[None]]) -> None:
        """注册事件接收器

        HTTP 上报没有共享读循环，不存在 echo 死锁，因此直接在本请求内执行 sink，
        保留“处理完再回 200”的语义。
        """
        self._sink = sink

    def clear_event_sink(self) -> None:
        """移除事件接收器"""
        self._sink = None

    def pump_stats(self) -> dict[str, Any]:
        """HTTP 模式不使用入站泵，返回空统计以保持接口一致"""
        return {}

    async def start(self) -> None:
        """启动 HTTP 服务器，监听 POST / 接收事件"""
        if self._running:
            return
        self._running = True

        from fastapi import FastAPI, Request
        from fastapi.responses import JSONResponse

        app = FastAPI()

        @app.post("/")
        async def handle_event(request: Request):
            if self.access_token:
                auth = request.headers.get("Authorization", "")
                if auth != f"Bearer {self.access_token}":
                    self.log.warning("HTTP 请求认证失败")
                    return JSONResponse(status_code=401, content={"error": "Unauthorized"})

            try:
                data = await request.json()
            except Exception as e:
                self.log.warning("JSON 解析失败: %s", e)
                return JSONResponse(status_code=400, content={"error": "Invalid JSON"})

            sink = self._sink
            if sink is not None:
                try:
                    await sink(data)
                except Exception:
                    self.log.exception("HTTP 事件处理失败")

            return {"status": "ok"}

        sock = try_bind_port(self.host, self.port)
        if sock is None:
            self.log.error("HTTP 服务器端口 %s:%d 已被占用，进程退出", self.host, self.port)
            sys.exit(3)

        cfg = uvicorn.Config(
            app,
            host=self.host,
            port=self.port,
            log_level="warning",
        )
        self._uvicorn_server = uvicorn.Server(cfg)
        self.log.info("HTTP 服务器已启动: http://%s:%d", self.host, self.port)
        try:
            await self._uvicorn_server.serve(sockets=[sock])
        finally:
            self._running = False

    async def send(self, data: dict, with_echo: bool = False) -> dict | None:
        """HTTP 模式下 send 应由 OneBotSendClient 的 HTTP POST 完成

        Args:
            data: 发送数据
            with_echo: 是否等待回显

        Returns:
            None(HTTP 连接不处理直接发送）
        """
        self.log.warning(
            "OneBotHttpServer.send() 不应直接调用，请使用 OneBotSendClient"
        )
        return None

    async def close(self) -> None:
        """优雅关闭 HTTP 服务器"""
        self._running = False
        if self._uvicorn_server:
            self._uvicorn_server.should_exit = True
            self._uvicorn_server = None
        self._sink = None
        self.log.info("HTTP 服务器已关闭")

    @property
    def is_running(self) -> bool:
        """检查是否正在运行"""
        return self._running

    @property
    def is_connected(self) -> bool:
        """HTTP 模式没有长连接，事件服务器运行中即视为已连接"""
        return self._running
