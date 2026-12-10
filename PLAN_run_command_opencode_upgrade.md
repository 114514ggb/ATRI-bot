# `run_command` 全面升级计划（对齐 opencode shell）

> 状态：设计草案，**尚未实现**  
> 范围：`atribot/LLMchat/tools/sandbox_tools/`、`atribot/LLMchat/sandbox/`  
> 关联文档：`PLAN_increment_context_single_instance.md`（增量上下文与通知）  
> 目标：把当前“阻塞式一次性执行”的 `run_command` 升级为 opencode shell 风格：**立即返回 / 超时转后台 / 输出落盘 / shell_id / 完成通知 / 可查询可终止**。

---

## 0. 结论摘要

1. 参数改为四个：`command`、`workdir`、`timeout`、`background`。
2. 不再用 `mkdir + cd` 拼命令，工作目录通过进程/容器的 `cwd/workdir` 传入。
3. 新增沙盒统一接口 `start_command_stream()`，返回一个 `CommandHandle`：
   - 可 `wait()`
   - 可 `kill()`
   - 输出通过回调实时流出
4. 新增 `ShellJobManager`：
   - 维护 `shell_id -> ShellJob`
   - 输出实时写日志、维护尾部缓冲
   - 前台只等待 `timeout`，超时**不杀进程**，转为后台
   - `background=true` 立即返回
   - 完成后把结果交给增量上下文（见第二份文档）
5. 新增两个工具：
   - `check_command(shell_id)`：查看状态与最新输出
   - `kill_command(shell_id)`：终止命令及子进程
6. 不做 `path` 兼容，旧参数直接移除。
7. 第一版后台任务在 Bot 进程内管理；第二阶段再做“Bot 重启后仍可查询”的持久化/脱离进程方案。

---

## 1. 现状

### 1.1 工具入口

`atribot/LLMchat/tools/sandbox_tools/tools.py`

- 参数 Schema：`_RUN_COMMAND_PROPERTIES`（约 41-54 行）
  - `command`: string
  - `path`: string，工作目录，默认会话持久化目录
  - `timeout`: integer，**秒**，默认 30，最大 300
- Handler：`run_command()`（约 118-149 行）
  1. 取沙盒
  2. 默认 `path = session_workspace(group_id, user_id)`
  3. 拼 `mkdir -p path` / `cd path && command`
  4. `await sand_box.run_command(full_cmd, timeout=timeout)` **阻塞到结束**
  5. 返回 `[成功/失败(exit_code)] + 输出末尾 3000 字符`
- 注册：`SANDBOX_TOOL_SPECS`（约 212-223 行）

### 1.2 描述

`atribot/LLMchat/tools/sandbox_tools/env.py`

- `_build_run_command()`（约 148-157 行）
  - 文案里写的是“不填 path 时……”
  - 描述的是阻塞式执行，没有后台、日志、shell_id 概念。

### 1.3 三个后端

| 后端 | 文件 | 当前行为 |
|---|---|---|
| 本机直执行 | `sandbox/no_sandbox.py` | `asyncio.create_subprocess_*` + 管道收集；超时 `taskkill /T` / `killpg` 杀进程树 |
| Docker | `sandbox/docker_sandbox.py` | `docker exec` + 容器内 `timeout`；阻塞；超时杀进程 |
| E2B | `sandbox/E2B_sandbox.py` | `commands.run(command, timeout=...)`；阻塞 |

共同点：

- 输出先收在内存里，命令结束后一次性返回。
- 超时直接杀进程，不存在“超时转后台”。
- 没有 `shell_id`、没有日志文件、没有完成通知。
- 没有查询/终止接口。

### 1.4 已有的流式能力

代码里其实已经有一套流式执行基础设施，只是目前只给 Web 面板终端用：

- `atribot/LLMchat/sandbox/stream_exec.py`
  - `LocalCommandStream`：本地命令流式句柄，带哨兵回传 cwd/退出码、超时强杀。
- `NoSandbox.panel_exec_stream()`（约 571-580 行）
- `DockerSandbox.panel_exec_stream()` / `_DockerExecHandle`（约 814-939 行）

这套东西可以复用/抽成通用 `CommandHandle`，避免再写一套。

### 1.5 相关内部调用

`run_command` 这个后端方法还被以下逻辑使用：

- `run_python_code` 的脚本执行：`sandbox_tools/execution.py`
- `send_file` / `add_file` 的辅助命令
- Docker 的 tmux 会话

所以升级时要区分：

- **工具层的 `run_command`**：可以自由改参数、改行为。
- **后端层的 `run_command()`**：内部调用还在用，不能直接改语义；可以保留，新的工具走新的 `start_command_stream()`。

---

## 2. 与 opencode shell 的差距

| 能力 | opencode | 当前 ATRI |
|---|---|---|
| 参数 | `command` / `workdir` / `timeout` / `background` | `command` / `path` / `timeout` |
| 每次新进程 | 是 | 是（但用 shell 拼接 `cd`） |
| PTY | 无，stdin/stdout 都是管道 | 无，但 stdin 是 DEVNULL/PIPE 取决于后端 |
| 输出 | 边跑边落盘 | 结束后一次性返回 |
| 超时 | 前台超时后转后台 | 直接杀进程 |
| 返回 shellID | 有 | 无 |
| 后台任务 | `background=true` 立即返回 | 无 |
| 完成通知 | 有 | 无 |
| 查询/终止 | 有 shell 状态机制 | 无 |
| 日志 | 完整输出留在文件 | 只在内存，超长截断 |

---

## 3. 目标行为

### 3.1 参数

```json
{
  "command": "string，要执行的 Shell 命令",
  "workdir": "string，工作目录；不填默认当前会话持久化目录",
  "timeout": "integer，毫秒；默认 120000；仅表示前台等待时长",
  "background": "boolean，默认 false；true 时立即返回 shell_id"
}
```

说明：

- `workdir` 必须是沙盒内/本机可访问的绝对路径；不存在时由工具自动创建。
- `timeout` 推荐用**毫秒**，与 opencode 对齐。内部沙盒接口用秒，转换在工具层完成。
  - 如果担心与 `run_python_code` 的“秒”混淆，可以改成秒并把默认值定为 120；这一点在实现前最终确认。
- `timeout` **只控制前台等待**，不再杀进程：
  - 前台命令超过 `timeout` 后，工具返回 `shell_id`，命令继续跑。
  - 需要强杀时由模型调用 `kill_command(shell_id)`。
  - 后台任务另有一个可配置的 `max_lifetime_ms` 兜底（默认比如 1 小时），防止永久挂死。
- `background=true`：启动后立即返回，不等待。
- 没有 PTY，`stdin` 固定关闭（等价 `/dev/null`）。交互式命令会读到 EOF 或一直等待，工具描述要明确提醒。

### 3.2 返回格式

前台完成：

```text
[status=completed exit_code=0 shell_id=sh_a1b2c3d4 duration=1.23s]
...输出末尾 3000 字符...
[log] /path/to/temp/shell_logs/private_123/sh_a1b2c3d4.out
```

前台超时转后台：

```text
[status=running shell_id=sh_a1b2c3d4 reason=timeout waited=120.0s]
命令仍在后台执行，未终止。
...当前输出末尾...
[log] /path/to/temp/shell_logs/private_123/sh_a1b2c3d4.out
可用 check_command(shell_id="sh_a1b2c3d4") 查看进度，kill_command 终止。
```

`background=true`：

```text
[status=running shell_id=sh_a1b2c3d4 reason=background]
命令已在后台启动。
[log] ...
```

### 3.3 状态机

```text
                 start
                   │
                   ▼
               ┌─────────┐
               │ running │
               └────┬────┘
                    │
      ┌─────────────┼─────────────┐
      │             │             │
      ▼             ▼             ▼
 completed       failed        killed
 (exit_code)    (exit_code)   (SIGKILL/taskkill)
```

“前台等待超时”不是进程状态，只是 `wait_state=timed_out`：

- `process_state` 仍然是 `running`
- 工具返回 shell_id
- 后续完成时再通知

### 3.4 典型时序

**A. 短命令，前台**

```text
模型 -> run_command(background=false, timeout=120000)
工具 -> 启动进程
工具 -> 等待 0.8s
进程 -> 退出
工具 -> 返回结果 + 尾部输出
模型 -> 直接看到结果
```

**B. 长命令，前台超时转后台**

```text
模型 -> run_command(background=false, timeout=5000)
工具 -> 等待 5s
工具 -> 超时，但不动进程
工具 -> 返回 shell_id + “仍在运行”
模型 -> 可以继续聊天，或调用 check_command
进程 -> 20s 后完成
ShellJobManager -> 把结果交给增量上下文
增量上下文 -> 如果本轮已结束，起一次通知 run
```

**C. 后台命令，运行期间本轮还活着**

```text
模型 -> run_command(background=true) -> shell_id
模型 -> 继续生成/调用其他工具
进程 -> 3s 后完成
ShellJobManager -> 通知增量上下文
增量上下文 -> 本轮 next round 前 drain，把 <shell_notification> 加进上下文
模型 -> 同一轮内看到结果，决定是否回复
```

**D. 后台命令，本轮已经结束**

```text
模型 -> run_command(background=true) -> shell_id
模型 -> 本轮最终回复结束
进程 -> 60s 后完成
ShellJobManager -> 通知增量上下文
增量上下文 -> idle，起一次通知 run
模型 -> 看到结果，决定是否回复/沉默
```

这就是“快命令不需要额外内部思考，慢命令才需要”的实现基础。

---

## 4. 总体架构

```text
LLM tool call
    │
    ▼
run_command()  ──────────────┐
    │                        │
    ▼                        │
ShellJobManager              │
    │                        │
    ├─ 创建 ShellJob          │
    ├─ 启动 job task          │
    │      │                 │
    │      ▼                 │
    │  SandBox.start_command_stream()
    │      │                 │
    │      ├─ NoSandbox: LocalCommandHandle
    │      ├─ Docker: DockerCommandHandle
    │      └─ E2B: E2BCommandHandle
    │      │
    │      ├─ on_output(chunk) -> 日志文件 + 尾部缓冲
    │      └─ wait() -> ExecutionResult
    │
    ├─ 前台：wait_for(shield(job.task), timeout)
    │      ├─ 完成 -> 返回结果
    │      └─ 超时 -> 返回 shell_id，任务继续
    │
    ├─ 后台：立即返回 shell_id
    │
    └─ 完成/被杀 -> ShellResultNotification
                         │
                         ▼
              UserIncrementContextManager
                         │
                         ▼
              用户级唯一增量上下文（第二份文档）
```

---

## 5. 沙盒后端改造

### 5.1 新增 `CommandHandle`

建议放到 `atribot/LLMchat/sandbox/command_handle.py`（新文件）或 `sandbox_base.py`。

```python
class CommandHandle(Protocol):
    shell_id: str
    pid: int | None

    async def wait(self) -> ExecutionResult:
        """等待命令结束并返回结果。不带超时；超时由调用方控制。"""

    def kill(self) -> None:
        """强制终止命令及其子进程。"""

    @property
    def returncode(self) -> int | None:
        """已结束时返回退出码，运行中返回 None。"""
```

`ExecutionResult` 继续复用现有结构：

```python
@dataclass(slots=True)
class ExecutionResult:
    stdout: str
    stderr: str
    exit_code: int
    text: str
    files: list[GeneratedFile] = ...
```

### 5.2 `SandBoxBase` 新增接口

```python
async def start_command_stream(
    self,
    command: str,
    *,
    workdir: str | None = None,
    on_output: Callable[[str], Awaitable[None]] | None = None,
) -> CommandHandle:
    """启动一条命令并流式回调输出，不负责超时/杀进程。

    Args:
        command: 要执行的 Shell 命令
        workdir: 工作目录，None 使用后端默认工作区
        on_output: 可见输出回调（stdout + stderr 合并，已解码）

    Returns:
        CommandHandle
    """
```

默认实现：

```python
raise NotImplementedError(f"{self.backend} 未实现 start_command_stream")
```

现有 `run_command()` **保留**，内部调用继续使用。后续可以把它实现成：

```python
async def run_command(self, command, timeout=30):
    handle = await self.start_command_stream(command)
    try:
        return await asyncio.wait_for(handle.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        handle.kill()
        return ExecutionResult(..., exit_code=124, text="Execution timed out")
```

这样旧语义不变，新工具走新接口。

### 5.3 `NoSandbox`

新增 `LocalCommandHandle`，可以从现有 `LocalCommandStream` 简化而来：

- 启动：
  - `cmd`：`create_subprocess_shell(command, ...)`（避免 MSVC 引号问题）
  - 其他：`create_subprocess_exec(*self._shell_args, command, ...)`
  - `cwd=workdir`
  - `stdin=DEVNULL`
  - `stdout=PIPE`
  - `stderr=STDOUT`
  - `**_spawn_kwargs()`（Windows `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`；POSIX `start_new_session=True`）
- 输出泵：
  - `StreamDecoder` 处理 UTF-8 / GBK / 中文分块
  - 每块调用 `await on_output(text)`
  - 同时累积到 `stdout`（用于 `wait()` 的 `ExecutionResult`）
- `wait()`：`await proc.wait()`，返回 `ExecutionResult`
- `kill()`：复用 `_kill_process_tree(proc)`
- 不使用哨兵，不需要 `cd`；`cwd` 直接传。
- 超时/杀进程完全由 `ShellJobManager` 决定。

注意：

- `LocalCommandStream` 里的哨兵是给面板终端回传 cwd/exit code 的；新工具不需要 cwd 回传，所以可以去掉哨兵，避免命令被改写。
- 如果以后面板终端也切到新 handle，可以保留哨兵作为可选参数。

### 5.4 `DockerSandbox`

新增 `DockerCommandHandle`，参考现有 `_DockerExecHandle`，但去掉哨兵和 `timeout` 包装：

- 创建 exec：
  ```python
  exec_data = api.exec_create(
      container.id,
      ["/bin/sh", "-c", command],
      workdir=workdir or self.work_dir,
      stdout=True,
      stderr=True,
  )
  exec_id = exec_data["Id"]
  stream = api.exec_start(exec_id, stream=True, demux=True)
  ```
- 线程泵：
  - 参考 `_DockerExecHandle._pump_thread`
  - 每个 chunk 解码后调用 `on_output`
- `wait()`：
  - 流结束后 `api.exec_inspect(exec_id)` 取 `ExitCode`
  - 返回 `ExecutionResult`
- `kill()`：
  - `exec_inspect` 取 `Pid`
  - `container.exec_run(["kill", "-9", f"-{pid}"])`，失败再 `kill -9 pid`
- `cwd` 直接传 `workdir`，不需要 `cd` 前缀。
- 容器停止/重启时，handle 的 `wait()` 要能返回错误，不能永久挂住。

### 5.5 `E2BSandbox`

新增 `E2BCommandHandle`：

- 启动：
  ```python
  process = await sandbox.commands.run(
      command,
      background=True,
      on_stdout=on_stdout,
      on_stderr=on_stderr,
      cwd=workdir,   # 如果 SDK 支持；不支持则用安全的 cd 前缀
  )
  ```
- `on_stdout/on_stderr` 解码后调用 `on_output`，并累积。
- `wait()`：`await process.wait()`，取 `exit_code`。
- `kill()`：`await process.kill()`。
- E2B 的 `commands.run` 是否支持 `cwd` 需要按当前 SDK 版本确认；不支持时：
  - 用 `shlex.quote` 拼 `cd <workdir> && <command>`；
  - 但注意这又回到 shell 拼接，需保证 workdir 是内部生成的合法路径。

### 5.6 与现有 `panel_exec_stream` 的关系

第一阶段可以不改 `panel_exec_stream`，只新增 `start_command_stream`。  
第二阶段可以把两者统一：

- `panel_exec_stream` = `start_command_stream` + 哨兵/终端会话状态；
- 减少 `LocalCommandStream` 与 `DockerCommandHandle` 的重复代码。

---

## 6. `ShellJobManager`

建议放在 `atribot/LLMchat/tools/sandbox_tools/shell_jobs.py`（新文件），由工具层持有，避免污染沙盒后端。

### 6.1 数据结构

```python
@dataclass
class ShellOrigin:
    user_id: int | None
    group_id: int | None
    chat_scope: str                 # "group" / "private"
    source: str                     # 平台来源
    send_client: Any                # 发送客户端
    message_data: Any               # 触发工具时的事件快照
    session_key: str                # 用于并发限制/日志目录

@dataclass
class ShellJob:
    shell_id: str
    command: str
    workdir: str
    log_path: str
    origin: ShellOrigin
    started_at: float
    finished_at: float | None = None
    process_state: str = "running"  # running / completed / failed / killed
    wait_state: str = "waiting"     # waiting / completed / timed_out
    exit_code: int | None = None
    pid: int | None = None
    truncated: bool = False
    task: asyncio.Task | None = None
    handle: CommandHandle | None = None
    tail: deque[str] = field(default_factory=lambda: deque(maxlen=...))
    notified: bool = False
```

### 6.2 生命周期

`start()`：

1. 校验并发数（见 6.5）。
2. 生成 `shell_id = "sh_" + uuid4().hex[:8]`。
3. 计算日志路径（见 6.6）。
4. 创建 `ShellJob`。
5. `job.task = asyncio.create_task(self._run(job))`。
6. 如果 `background=True`：立即返回 `job`。
7. 否则：
   - `await asyncio.wait_for(asyncio.shield(job.task), timeout=timeout_s)`
   - 完成：返回 job（completed/failed）
   - 超时：`job.wait_state = "timed_out"`，返回 job（process 仍 running）
   - **注意用 `shield`**：前台等待超时不能取消 job task。

`_run(job)`：

```python
handle = await sandbox.start_command_stream(
    job.command,
    workdir=job.workdir,
    on_output=job.append_output,
)
job.handle = handle
job.pid = handle.pid
try:
    result = await handle.wait()
except asyncio.CancelledError:
    job.process_state = "killed"
    raise
except Exception as e:
    job.process_state = "failed"
    job.exit_code = -1
    job.error = str(e)
finally:
    job.finished_at = time.time()
    await job.close_log()
    await self._notify(job)
```

`_notify(job)`：

- 只通知一次（`job.notified`）。
- 如果 `job.process_state == "killed"` 且是模型主动 `kill_command`，可以选择只更新状态、不发模型通知；配置决定。
- 构造 `ShellResultNotification`，交给增量上下文（第二份文档）。
- 如果增量上下文不可用，fallback 到 `message_data.deliver_merge_text`。

### 6.3 前台超时转后台

关键点：

- `timeout` 不是进程生命周期，只是等待时长。
- 超时后：
  - `job.wait_state = "timed_out"`
  - 不调用 `kill()`
  - 返回 shell_id
  - job task 继续跑
- 这样才符合“超时后命令转后台”。

### 6.4 查询 / 终止 / 列表

`check(shell_id, tail_chars=3000)`：

- 找到 job：
  - `process_state`
  - `exit_code`
  - `started_at` / `duration`
  - `log_path`
  - 最新尾部输出（从 `job.tail` 或读日志末尾）
- 找不到 job：
  - 可能是 Bot 重启后的旧 job
  - 尝试读日志/状态文件，返回 `unknown`，并提示“进程状态未知，日志仍可查看”。
- 返回文本，不抛异常。

`kill(shell_id)`：

- 找到 job：
  - 调用 `job.handle.kill()`
  - `await job.task`（带短超时）
  - `process_state = "killed"`
  - 返回状态
- 找不到：返回错误文本。

`list(origin)`：

- 可选工具 `list_commands`，列出当前用户/会话的 active/finished job。
- 第一版可以先不做，只靠 `check_command`。

### 6.5 并发限制与清理

- 每个用户/会话最多 `max_jobs_per_user`（建议 3）。
- 全局最多 `max_jobs_total`（建议 16）。
- 超过时返回：
  ```text
  [error] 当前后台命令过多（3/3），请先 check_command / kill_command 结束旧任务。
  ```
- 已完成的 job 保留一段时间（如 10 分钟）供 `check_command` 查询，然后清理内存。
- Bot 退出时：
  - `ShellJobManager.shutdown()`：取消所有 job task，调用 `handle.kill()`，避免孤儿进程。
  - 日志保留。

### 6.6 日志与编码

- 日志目录建议：
  ```text
  {config.file_path.temp}/shell_logs/{session_key}/{shell_id}.out
  ```
  - `session_key` 例如 `private_123456` / `group_789012`。
  - 这样不同用户/群不会互相覆盖。
- 日志写入：
  - `on_output` 收到的已是解码后的文本。
  - 用追加模式写 UTF-8。
  - 每块 `flush()`，保证“边跑边落盘”。
  - 同时更新 `job.tail`（保留最后 `max(3000, tail_chars)` 字符）。
- 日志上限：
  - `max_log_bytes` 默认 10 MB。
  - 超过后停止写文件，设置 `truncated=True`，继续更新尾部缓冲。
  - 文件末尾追加：
    ```text
    [atri] 输出超过 10 MB，后续内容未写入日志。
    ```
- 编码：
  - 复用 `stream_exec.StreamDecoder`（UTF-8 优先，回退 GBK）。
- 沙盒内可读性：
  - 本机 no-sandbox：日志路径就是本机路径，模型可用 `run_command` 直接 `type`/`cat`。
  - Docker/E2B：日志在 Bot 宿主机；模型通过 `check_command` 读取。工具描述要说明这一点。
  - 第二阶段可以把完整日志上传到沙盒工作区，方便模型直接读文件。

---

## 7. 工具层

### 7.1 `run_command` Schema

`_RUN_COMMAND_PROPERTIES` 改为：

```python
_RUN_COMMAND_PROPERTIES = {
    "command": {
        "type": "string",
        "description": "要执行的 Shell 命令。没有 PTY，stdin 已关闭；交互式命令会读到 EOF。",
    },
    "workdir": {
        "type": "string",
        "description": (
            "执行命令的工作目录（沙盒内/本机绝对路径）。"
            "不填时默认使用当前会话持久化目录；不存在时自动创建。"
        ),
    },
    "timeout": {
        "type": "integer",
        "description": (
            "前台等待毫秒数，默认 120000。"
            "超时后命令不会终止，而是转为后台并返回 shell_id。"
        ),
        "default": 120000,
        "minimum": 1000,
        "maximum": 3600000,
    },
    "background": {
        "type": "boolean",
        "description": (
            "是否立即返回。true 时启动后立刻返回 shell_id；"
            "短命令请用 false，长命令才用 true。"
        ),
        "default": False,
    },
}
```

### 7.2 `run_command` Handler

```python
async def run_command(
    command: str,
    message_data: atriMessageEvent,
    workdir: str | None = None,
    timeout: int = 120000,
    background: bool = False,
) -> str:
    sand_box = require_sandbox()
    if not sand_box.is_running:
        await sand_box.start()

    workdir = workdir or session_workspace(message_data.group_id, message_data.user_id)
    await ensure_workdir(sand_box, workdir)

    origin = ShellOrigin(
        user_id=message_data.user_id,
        group_id=message_data.group_id,
        chat_scope=message_data.chat_scope,
        source=message_data.source,
        send_client=message_data.send_client,
        message_data=message_data,
        session_key=session_key(message_data),
    )
    job = await get_shell_job_manager().start(
        command=command,
        workdir=workdir,
        timeout_ms=timeout,
        background=background,
        origin=origin,
    )
    return format_shell_result(job, tail_chars=MAX_OUTPUT_CHARS)
```

`ensure_workdir`：

- 本机：`os.makedirs(workdir, exist_ok=True)`
- Docker/E2B：`sandbox.run_command(f"mkdir -p {shlex.quote(workdir)}", timeout=10)`
- 或者新增 `SandBoxBase.ensure_dir(path)`，更干净。

`format_shell_result`：

- 根据 `job.process_state` / `wait_state` 生成第 3.2 节的文本。
- 尾部输出做 `MAX_OUTPUT_CHARS` 截断。
- 始终返回 `log_path`。
- 如果 `wait_state=timed_out`，明确提示“未终止，仍在后台运行”。

### 7.3 `check_command`

Schema：

```python
_CHECK_COMMAND_PROPERTIES = {
    "shell_id": {
        "type": "string",
        "description": "run_command 返回的 shell_id",
    },
    "tail_chars": {
        "type": "integer",
        "description": "返回输出末尾字符数，默认 3000，最大 20000",
        "default": 3000,
        "minimum": 100,
        "maximum": 20000,
    },
}
```

Handler：

```python
async def check_command(
    shell_id: str,
    message_data: atriMessageEvent,
    tail_chars: int = 3000,
) -> str:
    return await get_shell_job_manager().check(
        shell_id,
        tail_chars=tail_chars,
        origin=origin_from(message_data),
    )
```

返回：

```text
[status=running shell_id=sh_xxx duration=12.3s]
...tail...
[log] ...
可用 kill_command(shell_id="sh_xxx") 终止。
```

```text
[status=completed exit_code=0 shell_id=sh_xxx duration=12.3s]
...tail...
[log] ...
```

### 7.4 `kill_command`

Schema：

```python
_KILL_COMMAND_PROPERTIES = {
    "shell_id": {"type": "string", "description": "要终止的 shell_id"},
}
```

Handler：

```python
async def kill_command(shell_id: str, message_data: atriMessageEvent) -> str:
    return await get_shell_job_manager().kill(
        shell_id,
        origin=origin_from(message_data),
    )
```

返回：

```text
[status=killed shell_id=sh_xxx]
已终止命令及其子进程。
```

### 7.5 `list_commands`（可选）

第一版可不做。若做：

```text
[active]
sh_a1 running 00:12 cpu... command...
sh_b2 completed exit=0 00:03 ...
```

### 7.6 描述文案（`env.py`）

更新 `_build_run_command()`：

```text
执行 Shell 命令（每次调用都是全新进程，没有 PTY，stdin 已关闭）。
{runtime_desc}，{shell_hint}。
{workspace_desc}。
workdir 不填时默认在会话持久化目录执行。
timeout 是前台等待毫秒数：超时后命令不会终止，会转为后台并返回 shell_id。
background=true 时立即返回 shell_id；短命令请用 false，长命令才用 true。
输出超过限制时只返回末尾部分，完整内容在日志文件；可用 check_command 查看、kill_command 终止。
```

新增 `_build_check_command()` / `_build_kill_command()`，加入 `_BUILDERS`。

### 7.7 注册与 `required`

`SANDBOX_TOOL_SPECS` 增加：

```python
("check_command", check_command, _CHECK_COMMAND_PROPERTIES, {"required": ["shell_id"]}),
("kill_command", kill_command, _KILL_COMMAND_PROPERTIES, {"required": ["shell_id"]}),
```

顺手修正：

- 目前 `build_tool_json()` 把 `required` 放进 `tool_json`，但 `ToolCalls._load_sandbox_tools()` 调用 `add_func()` 时只传了 `properties`，没有传 `required`。
- 结果：所有沙盒工具的 schema 里其实没有 `required`。
- 建议在 `add_func()` 增加 `required: list[str] | None` 参数，或让 `build_tool_json()` 返回完整 parameters，`_load_sandbox_tools()` 原样传入。

---

## 8. 完成通知

### 8.1 `ShellResultNotification`

```python
@dataclass
class ShellResultNotification:
    notification_id: str
    shell_id: str
    command: str
    workdir: str
    process_state: str       # completed / failed / killed
    exit_code: int | None
    duration: float
    log_path: str
    output_tail: str
    origin: ShellOrigin
```

转成模型可读文本：

```text
<shell_notification shell_id="sh_xxx" status="completed" exit_code="0" duration="12.3s">
<command>...</command>
<workdir>...</workdir>
<output>
...末尾 3000 字符...
</output>
<log>...</log>
</shell_notification>
```

提示词：

```text
这是后台 Shell 命令完成通知，不是用户新消息。
请判断：是否需要告知用户结果、继续执行后续操作，或保持沉默。
```

### 8.2 fast path / slow path

- **前台命令**：结果直接作为 `tool` 输出返回，不产生通知。
- **后台命令 + 本轮仍 active**：
  - `ShellJobManager` 把通知放进用户增量上下文的 `pending_notifications`。
  - `LLMCoordinator` 在下一轮模型请求前、或最终返回前 `drain`，把通知作为一条 `user` 消息加入上下文。
  - 同一轮内继续一次模型请求，不额外开“内部思考”。
- **后台命令 + 本轮已结束**：
  - 增量上下文 idle。
  - `notify()` 启动一次通知 run（这就是“内部思考”）。
  - 只有这种情况才需要额外模型调用。
- **快命令**：
  - 模型应该用 `background=false`，结果当场返回。
  - 如果模型误用 `background=true`，但命令在本轮结束前完成，也会被 drain 进本轮，不会额外起 run。
- **防抖**：
  - idle 通知 run 前等待 `notify_debounce_ms`（建议 500-1000ms），合并多个同时完成的后台任务。
  - 避免一个命令一条消息、连续触发多次模型调用。

### 8.3 与增量上下文的接口

`ShellJobManager` 不直接操作 `ChatManager`，而是调用一个明确的接口：

```python
class ShellResultSink(Protocol):
    async def notify_shell_result(
        self,
        origin: ShellOrigin,
        notification: ShellResultNotification,
    ) -> None:
        ...
```

实现放在第二份文档的 `UserIncrementContextManager` 中。

如果用户/会话上下文不可用：

- fallback 到 `message_data.deliver_merge_text(...)`，只发聊天通知；
- 记录日志，不抛异常。

---

## 9. 配置项

建议在 `sand_box` 下增加：

```json
{
  "sand_box": {
    "shell": {
      "max_jobs_per_user": 3,
      "max_jobs_total": 16,
      "max_log_bytes": 10485760,
      "max_lifetime_ms": 3600000,
      "notify_on_done": true,
      "notify_debounce_ms": 800,
      "default_timeout_ms": 120000
    }
  }
}
```

说明：

- `max_lifetime_ms`：后台任务最长运行时间，超时强杀并通知；`0` 表示不限制。
- `notify_on_done`：后台任务完成是否通知模型；关闭时只写日志。
- `notify_debounce_ms`：空闲通知 run 的防抖窗口。
- `max_log_bytes`：单个任务日志上限。
- 这些配置通过 `atribot/core/atri_config.py` 的 `sand_box` 配置块读取；不在模块导入期读取，避免工具加载失败。

---

## 10. 实施阶段

### Phase 1：后端流式句柄

- 新增 `CommandHandle` / `start_command_stream`。
- 实现 `NoSandbox`、`DockerSandbox`、`E2BSandbox`。
- 统一输出解码（`StreamDecoder`）。
- 单元测试：启动、流式输出、wait、kill。
- 不改工具层，不影响现有行为。

### Phase 2：`ShellJobManager` + 工具层

- 新增 `ShellJob` / `ShellJobManager`。
- 改 `run_command` 参数与 handler。
- 新增 `check_command` / `kill_command`。
- 更新描述、注册、`required`。
- 单元测试 + 本机手动测试。
- 此时尚未接入增量上下文，完成后可以先 fallback 发聊天通知。

### Phase 3：通知接入

- 依赖第二份文档的 `UserIncrementContextManager`。
- 实现 `ShellResultSink`。
- 实现 fast path drain / slow path notify。
- 集成测试：快命令、慢命令、超时转后台、用户中断。

### Phase 4：收尾

- `panel_exec_stream` 与新 handle 统一（可选）。
- Bot 重启后的日志/状态恢复（可选）。
- 日志上传到沙盒工作区（可选）。
- 文档更新（`tools/README.md`、配置说明）。

---

## 11. 测试计划

### 11.1 单元测试

`tests/test_shell_jobs.py`：

- `start(background=True)` 立即返回，状态 running。
- `start(background=False)` 短命令返回 completed。
- `start(background=False)` 超时返回 running，且 job task 未取消。
- `check` 返回 running/completed/killed 状态和尾部输出。
- `kill` 后状态 killed，进程被终止。
- 并发限制：超过 `max_jobs_per_user` 返回错误。
- 日志上限：大输出触发 truncated，尾部仍可读。
- 编码：UTF-8 / GBK 分块不乱码。
- `shutdown` 终止所有 job。

`tests/test_run_command_tool.py`：

- Schema 包含 `command/workdir/timeout/background`，不包含 `path`。
- `workdir` 传入正确。
- 前台完成返回 exit_code + tail + log。
- 前台超时返回 shell_id + running。
- `background=true` 返回 shell_id。
- `check_command` / `kill_command` 正常。

### 11.2 集成测试

- 使用 `tests/support/bot_env.py` 的假沙盒或真实 `NoSandbox`。
- 快命令：`echo hello`。
- 慢命令：`ping -n 5 127.0.0.1`（Windows）或 `sleep 5`（POSIX）。
- 超时转后台：`timeout=1000`，命令 3 秒。
- 大输出：循环打印。
- 工作目录：不存在时自动创建；在指定目录写文件。
- 用户中断：前台等待期间取消工具调用，确认 job 仍在跑。

### 11.3 手动验证

Windows 本机 no-sandbox：

- cmd
- PowerShell
- Git Bash（若存在）

Docker：

- 容器内 `/bin/sh`
- 工作目录 `/workspace/...`
- kill 进程组

E2B：

- `commands.run(background=True)` 的输出回调
- kill

---

## 12. 风险与开放问题

### 风险

1. **E2B API 差异**：`commands.run` 的 `cwd`、`background`、回调参数在不同 SDK 版本可能不同，需要按当前依赖版本适配。
2. **Docker exec 线程泵**：容器停止/daemon 卡死时，`wait()` 可能挂住；需要超时/异常兜底。
3. **PowerShell 输出编码**：中文 Windows 下可能是 GBK/UTF-16，`StreamDecoder` 需要覆盖。
4. **进程泄漏**：Bot 退出、任务取消、kill 失败都可能留下子进程；需要 `atexit` / shutdown 清理。
5. **日志路径**：Docker/E2B 的日志在宿主机，模型不能直接用 `run_command` 读；需要 `check_command` 或上传到沙盒。
6. **工具取消**：LLM run 被用户中断时，前台 `run_command` 的等待协程会被取消；必须用 `shield` 保护 job task，让命令继续后台跑。
7. **超时语义变化**：旧 `run_command` 超时杀进程；新工具超时不杀。内部调用仍用旧后端方法，避免影响 `run_python_code`。
8. **单位混淆**：`timeout` 毫秒 vs 其他工具秒。描述必须写清楚，必要时改回秒。

### 开放问题

1. `timeout` 最终用毫秒还是秒？
2. 日志放宿主机 `temp/shell_logs` 还是沙盒工作区？
3. 是否需要 `list_commands`？
4. 后台任务是否需要 Bot 重启后仍可查询（Phase 4）？
5. 是否需要 `max_lifetime_ms` 强制杀后台任务？
6. `kill_command` 是否需要发完成通知，还是只更新状态？

---

## 13. 文件清单

### 新增

- `atribot/LLMchat/sandbox/command_handle.py`（可选，放 `CommandHandle`）
- `atribot/LLMchat/tools/sandbox_tools/shell_jobs.py`（`ShellJobManager`、`ShellJob`、`ShellOrigin`）
- `tests/test_shell_jobs.py`
- `tests/test_run_command_tool.py`

### 修改

- `atribot/LLMchat/sandbox/sandbox_base.py`
- `atribot/LLMchat/sandbox/no_sandbox.py`
- `atribot/LLMchat/sandbox/docker_sandbox.py`
- `atribot/LLMchat/sandbox/E2B_sandbox.py`
- `atribot/LLMchat/tools/sandbox_tools/tools.py`
- `atribot/LLMchat/tools/sandbox_tools/env.py`
- `atribot/LLMchat/tools/sandbox_tools/__init__.py`
- `atribot/LLMchat/MCP/tool_calls.py`（`required` 传递，可选）
- `atribot/LLMchat/tools/README.md`（说明）
- `assets/如何配置配置文件.md` / `.py`（新增 `sand_box.shell` 配置说明）

### 不改

- `atribot/LLMchat/tools/sandbox_tools/execution.py` 的 `run_python_code` 逻辑（继续用旧 `run_command`）。
- `atribot/LLMchat/tools/sandbox_tools/workspace.py` 的会话目录规则（复用）。
- `atribot/LLMchat/sandbox/stream_exec.py`（第一阶段复用 `StreamDecoder`，不重写）。
