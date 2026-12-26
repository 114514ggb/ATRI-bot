"""实例绑定的工作区路径布局计算器（不再依赖全局单例沙盒）。

会话隔离目录规范：
- ``{work_dir}/groups/<群号>/data``     群聊持久化目录
- ``{work_dir}/groups/<群号>/tmp``      群聊临时运行目录（执行后清理）
- ``{work_dir}/private/<QQ号>/data``    私聊持久化目录
- ``{work_dir}/private/<QQ号>/tmp``     私聊临时运行目录（执行后清理）
- ``{work_dir}/shared``                 当前环境内的全局共享目录
"""
import posixpath
from dataclasses import dataclass

from atribot.LLMchat.sandbox.spec import DEFAULT_CONTAINER_WORK_DIR


@dataclass(frozen=True, slots=True)
class SessionWorkspaceInfo:
    """单个会话在指定环境中的工作区路径集合。

    Attributes:
        work_dir: 环境工作区根目录。
        data_dir: 当前会话的持久化数据目录。
        tmp_dir: 当前会话的临时运行目录。
        shared_dir: 当前环境内的跨会话共享目录。
        session_type: 会话类型（``"group"`` 或 ``"private"``）。
        session_id: 会话标识（群号字符串或用户 QQ 字符串）。
    """

    work_dir: str
    data_dir: str
    tmp_dir: str
    shared_dir: str
    session_type: str
    session_id: str

    def to_env_vars(self, env_id: str = "") -> dict[str, str]:
        """生成注入子进程或容器的会话环境变量字典。

        Args:
            env_id: 所属环境标识，非空时额外写入 ``SANDBOX_ENV_ID``。

        Returns:
            包含 ``SESSION_WORKSPACE``、``SHARED_DIR`` 等标准键的环境变量字典。
        """
        env = {
            "GROUP_ID": self.session_id,
            "GROUP_WORKSPACE": self.data_dir,
            "SESSION_TYPE": self.session_type,
            "SESSION_ID": self.session_id,
            "SESSION_WORKSPACE": self.data_dir,
            "SHARED_DIR": self.shared_dir,
        }
        if env_id:
            env["SANDBOX_ENV_ID"] = env_id
        return env


class WorkspaceLayout:
    """绑定具体 ``work_dir`` 的工作区路径布局器。"""

    def __init__(self, work_dir: str | None = None) -> None:
        """初始化工作区路径布局器并归一化路径分隔符。

        Args:
            work_dir: 环境工作区根目录，为空时默认使用 ``DEFAULT_CONTAINER_WORK_DIR``。
        """
        raw = (work_dir or DEFAULT_CONTAINER_WORK_DIR).strip().replace("\\", "/").rstrip("/")
        self.work_dir: str = raw or DEFAULT_CONTAINER_WORK_DIR

    def session_info(
        self,
        group_id: int | None,
        user_id: int | None = None,
    ) -> SessionWorkspaceInfo:
        """计算指定群聊或私聊会话的隔离目录信息。

        Args:
            group_id: 群号（非 ``None`` 时按群聊路由到 ``groups/<group_id>``）。
            user_id: 用户 QQ 号（私聊时路由到 ``private/<user_id>``）。

        Returns:
            该会话对应的 ``SessionWorkspaceInfo`` 路径集合。
        """
        if group_id is not None:
            session_type, session_id = "group", str(group_id)
            bucket = "groups"
        else:
            session_type = "private"
            session_id = str(user_id) if user_id is not None else "anonymous"
            bucket = "private"

        session_root = f"{self.work_dir}/{bucket}/{session_id}"
        return SessionWorkspaceInfo(
            work_dir=self.work_dir,
            data_dir=f"{session_root}/data",
            tmp_dir=f"{session_root}/tmp",
            shared_dir=f"{self.work_dir}/shared",
            session_type=session_type,
            session_id=session_id,
        )

    def resolve_path(
        self,
        path: str,
        group_id: int | None = None,
        user_id: int | None = None,
    ) -> str:
        """将用户或工具传入的路径解析为环境内绝对路径。

        相对路径自动拼接到当前会话的持久化目录 ``data_dir`` 下，并兼容 Windows 盘符路径与 ``file://`` 前缀。

        Args:
            path: 相对路径或环境内绝对路径。
            group_id: 群号（用于定位群聊会话目录）。
            user_id: 用户 QQ 号（用于定位私聊会话目录）。

        Returns:
            规范化后的环境内绝对路径（正斜杠分隔）。

        Raises:
            ValueError: 路径为空字符串时抛出。
        """
        normalized = path.strip().replace("\\", "/")
        if normalized.startswith("file://"):
            normalized = normalized[len("file://"):]
        if not normalized:
            raise ValueError("文件路径不能为空")

        is_windows_abs = len(normalized) >= 3 and normalized[1] == ":" and normalized[2] == "/"
        if not posixpath.isabs(normalized) and not is_windows_abs:
            base = self.session_info(group_id, user_id).data_dir
            normalized = f"{base}/{normalized}"
        return posixpath.normpath(normalized)
