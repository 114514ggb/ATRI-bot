from enum import StrEnum


class RunFinishReason(StrEnum):
    """Agent 多步运行结束原因通用枚举（继承 ``StrEnum``，序列化与字符串比较无缝兼容）"""

    COMPLETED = "completed"
    """正常完成"""
    MAX_TURNS = "max_turns"
    """达到最大步数/轮数限制"""
    ERROR = "error"
    """运行出错终止"""
    STOPPED = "stopped"
    """用户或外部主动停止"""

    @property
    def label(self) -> str:
        return _RUN_FINISH_REASON_LABELS.get(self, self.value)


_RUN_FINISH_REASON_LABELS: dict[RunFinishReason, str] = {
    RunFinishReason.COMPLETED: "正常完成",
    RunFinishReason.MAX_TURNS: "达到最大轮次",
    RunFinishReason.ERROR: "运行出错",
    RunFinishReason.STOPPED: "已手动停止",
}


class TaskExecutionStatus(StrEnum):
    """后台任务 / 终端作业 / 子代理执行的通用生命周期状态枚举"""

    RUNNING = "running"
    """运行中"""
    COMPLETED = "completed"
    """执行成功完成"""
    FAILED = "failed"
    """执行失败"""
    TIMEOUT = "timeout"
    """执行超时终止"""
    CANCELLED = "cancelled"
    """任务被取消"""
    KILLED = "killed"
    """进程被强制终止"""

    @property
    def label(self) -> str:
        """面向通知与日志的人类可读中文标签"""
        return _TASK_STATUS_LABELS.get(self, self.value)

    @property
    def is_running(self) -> bool:
        return self is TaskExecutionStatus.RUNNING

    @property
    def is_notifiable_terminal(self) -> bool:
        """是否为应当触发完成回流通知的终态（排除主动取消与强制 kill）"""
        return self in (
            TaskExecutionStatus.COMPLETED,
            TaskExecutionStatus.FAILED,
            TaskExecutionStatus.TIMEOUT,
        )


_TASK_STATUS_LABELS: dict[TaskExecutionStatus, str] = {
    TaskExecutionStatus.RUNNING: "运行中",
    TaskExecutionStatus.COMPLETED: "完成",
    TaskExecutionStatus.FAILED: "失败",
    TaskExecutionStatus.TIMEOUT: "超时终止",
    TaskExecutionStatus.CANCELLED: "已取消",
    TaskExecutionStatus.KILLED: "已强制终止",
}


class ToolCallsStopIteration(Exception):
    """结束工具调用异常"""
    def __init__(self, message: str = ""):
        if message:
            super().__init__(f"'tool_calls_end': {message}")
        else:
            super().__init__("end tool call")


class ToolSearchRequested(Exception):
    """tool_search 工具抛出的约定错误：请求发现并启用待发现工具

    Attributes:
        query: 搜索关键词
        limit: 最多启用工具数量
    """

    def __init__(self, query: str, limit: int = 5) -> None:
        self.query = query
        self.limit = limit
        super().__init__(f"tool_search 请求发现工具: query={query}, limit={limit}")
