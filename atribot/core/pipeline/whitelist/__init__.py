from logging import Logger
from typing import TYPE_CHECKING, ClassVar

from atribot.core.atri_config import atriConfig
from atribot.core.cache.message_store import MessageStore
from atribot.core.pipeline.middleware import PipelineMiddleware
from atribot.core.service_container import container

if TYPE_CHECKING:
    from atribot.core.type.bot_types import atriMessageEvent


class WhitelistMiddleware(PipelineMiddleware):
    """群白名单预处理中间件

    检查消息来源群是否在白名单中，非白名单群的消息会被丢弃
    但 root_user_id 可以绕过白名单限制（用于调试/管理）
    """

    name: ClassVar[str] = "whitelist"

    def __init__(self, message_store: MessageStore) -> None:
        self._store = message_store
        """消息落库缓冲器（非白名单群的消息也要入库）"""
        self._log: Logger = container.get_by_type(Logger).getChild("Whitelist")
        self._group_white_list: list = []
        self._root_user_id: int | str = 0

    async def initialize(self) -> None:
        """初始化时取一次配置，并订阅白名单/root 的变更"""
        config: atriConfig = container.get_by_type(atriConfig)
        self._group_white_list = config.group_white_list
        self._root_user_id = config.root_user_id
        config.on_change("group_white_list", self._apply_group_white_list)
        config.on_change("root_user_id", self._apply_root_user_id)

    def _apply_group_white_list(self, group_ids: list) -> None:
        self._group_white_list = group_ids

    def _apply_root_user_id(self, root_user_id: int | str) -> None:
        self._root_user_id = root_user_id

    async def process(self, msg: atriMessageEvent) -> atriMessageEvent | None:
        """处理消息：白名单检查

        Args:
            msg: 待处理的消息信封

        Returns:
            msg  — 在白名单中或无需检查（私聊/通知/root,继续传递
            None — 不在白名单中，丢弃消息
        """
        if msg.group_id is None:
            return msg

        group_openid = msg.get_platform_openid("group")
        user_openid = msg.get_platform_openid("user")

        if (
            msg.group_id in self._group_white_list
            or (group_openid is not None and group_openid in self._group_white_list)
            or msg.user_id == self._root_user_id
            or (user_openid is not None and user_openid == self._root_user_id)
        ):
            self._log.debug("群相关事件:%s",msg.event.primeval)
            return msg

        await self._store.store(msg)#不在也存吧

        return None
