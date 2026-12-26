"""沙盒后端管理与全局环境切换命令（/env / /sandbox）"""

from atribot.core.command.async_permissions_management import PermissionsManagement
from atribot.core.command.command_parsing import CommandSystem
from atribot.core.service_container import container
from atribot.core.type.bot_types import MessageEventEnvelope
from atribot.LLMchat.sandbox.manager import SandboxManager

cmd_system: CommandSystem = container.get_by_type(CommandSystem)
perm_manager: PermissionsManagement = container.get_by_type(PermissionsManagement)
sandbox_mgr: SandboxManager = container.get_by_type(SandboxManager)


@cmd_system.register_command(
    name="env",
    description="查看、切换或启停全局沙盒后端（local / docker / e2b）",
    authority_level=1,
    aliases=["sandbox", "环境", "沙盒"],
    examples=[
        "/env list - 查看所有沙盒后端、运行状态与当前使用的 type",
        "/env info docker - 查看指定后端详细状态与能力标签",
        "/env use docker - 切换全局沙盒环境 sand_box.type (Root,可选 local/docker/e2b)",
        "/env start docker - 手动启动指定后端(Root)",
    ],
)
@cmd_system.argument(
    name="action",
    description="操作类型",
    required=False,
    choices=["list", "info", "use", "start", "stop", "restart"],
    type=str,
)
@cmd_system.argument(name="target", description="目标后端类型（如 local / docker / e2b）", required=False, type=str)
async def handle_env_command(
    message_data: MessageEventEnvelope,
    action: str | None = None,
    target: str | None = None,
) -> None:
    """处理 ``/env`` 命令，展示各沙盒后端状态或切换/启停全局后端。

    ``list`` 与 ``info`` 对普通用户开放；``use``、``start``、``stop``、``restart``
    校验 Root 权限并持久化全局变更。

    Args:
        message_data: 消息事件信封。
        action: 子命令名（默认 ``"list"``）。
        target: 目标沙盒后端标识（如 ``"local"`` / ``"docker"`` / ``"e2b"``）。

    Raises:
        PermissionError: 执行写操作时无法识别发送者身份或权限不足。
        ValueError: 缺少必要参数或传入未知子命令。
    """
    act = (action or "list").strip().lower()

    if act == "list":
        snap = await sandbox_mgr.all_status_snapshot()
        lines = [
            "📦 沙盒环境后端总览",
            f"当前使用(sand_box.type): {snap['type']}",
            "─" * 24,
        ]
        for env_info in snap["environments"]:
            btype = env_info["type"]
            if env_info["running"]:
                badge = "🟢运行中"
            else:
                badge = "💤待唤醒" if env_info["auto_start"] == "lazy" else "⚪已停止"
            star = " ⭐[当前使用]" if env_info["is_active"] else ""
            caps = ", ".join(env_info["capabilities_tags"]) or "无"
            jobs = env_info["running_jobs"]
            job_note = f" | 后台任务:{jobs}" if jobs else ""
            lines.append(
                f"• {btype} {badge}{star}{job_note}\n"
                f"  说明: {env_info['display']}\n"
                f"  工作区: {env_info['work_dir']} | 能力: [{caps}]"
            )

        await message_data.deliver_merge_text("\n".join(lines), source="沙盒后端列表")
        return

    if act == "info":
        btype = target or sandbox_mgr.active_type
        st = await sandbox_mgr.env_status_snapshot(btype)
        lines = [
            f"📦 沙盒后端详情: {st['type']}" + (" ⭐[当前使用]" if st["is_active"] else ""),
            f"显示名:   {st['display']}",
            f"运行环境: shell={st['shell_kind']}, python={st['python_bin']}",
            f"启动策略: {st['auto_start']} | 空闲休眠: {st['idle_ttl_seconds']}s",
            f"运行中:   {'是' if st['running'] else '否'}"
            + (f" (空闲 {st['idle_seconds']}s)" if st["idle_seconds"] is not None else "")
            + (f" | 已自动休眠 {st['hibernated_count']} 次" if st["hibernated_count"] else ""),
            f"后台命令: {st['running_jobs']} 个运行中",
            f"能力标签: {', '.join(st['capabilities_tags']) or '无'}",
        ]
        if st["installed_hint"]:
            lines.append(f"预装说明: {st['installed_hint']}")
        if st["rows"]:
            lines.append("─" * 20)
            for k, v in st["rows"]:
                lines.append(f"{k}: {v}")
        if st["last_error"]:
            lines.append(f"⚠️ 最近错误: {st['last_error']}")
        await message_data.deliver_merge_text("\n".join(lines), source=f"后端详情-{st['type']}")
        return

    if message_data.user_id is None:
        raise PermissionError("无法识别用户身份")

    perm_manager.has_permission(message_data.user_id, PermissionsManagement.PERM_LEVEL_ROOT)

    if act == "use":
        if not target:
            raise ValueError(f"请指定要切换的后端类型，可选: {', '.join(sandbox_mgr.env_ids())}")
        await sandbox_mgr.switch_type(target, persist=True)
        desc = sandbox_mgr.get_descriptor()
        await message_data.send(
            message_data.reply_text(f"✅ 全局沙盒环境已切换为 type='{desc.backend}' ({desc.display_name})")
        )
        return

    if act in ("start", "stop", "restart"):
        btype = target or sandbox_mgr.active_type
        if act == "start":
            inst = await sandbox_mgr.start_env(btype)
            msg = f"✅ 后端 '{inst.backend}' 已启动"
        elif act == "stop":
            stopped = await sandbox_mgr.stop_env(btype)
            msg = f"✅ 后端 '{btype}' 已停止" if stopped else f"ℹ️ 后端 '{btype}' 本就未在运行"
        else:
            inst = await sandbox_mgr.restart_env(btype)
            msg = f"✅ 后端 '{inst.backend}' 已重启"
        await message_data.send(message_data.reply_text(msg))
        return

    raise ValueError(f"未知操作 '{act}'")
