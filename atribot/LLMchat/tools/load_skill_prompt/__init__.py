import logging
from logging import Logger

from atribot.core.service_container import container
from atribot.LLMchat.skills.skills_manager import SkillsManager

tool_json = {
    "name": "load_skill_prompt",
    "description": (
        "根据技能名称激活并加载 <available_skills> 中对应 skill 的完整指令、当前执行环境下的真实技能目录路径(skill_dir)及附属文件清单"
        "也可传入 relative_path 直接读取该技能目录下某个相对路径文本文件的内容"
        "激活技能后，若技能包含 scripts/、references/ 或 assets/ 等文件，可直接基于返回的 skill_dir 使用 run_command 或 run_python_code 读取、修改或执行"
    ),
    "properties": {
        "skill_name": {
            "type": "string",
            "description": "要加载的 skill 名称(对应 <available_skills> 中的 name)",
        },
        "relative_path": {
            "type": "string",
            "description": (
                "可选。要直接读取文本内容的技能内相对文件路径，例如 `references/guide.md` 或 `scripts/example.py`"
                "不填时默认激活该技能并返回 SKILL.md 正文、当前环境目录路径与附属文件树清单"
            ),
        },
    },
    "required": ["skill_name"],
}


def _get_logger() -> Logger:
    try:
        return container.get_by_type(Logger).getChild("SkillPrompt")
    except Exception:
        return logging.getLogger("atri-bot.SkillPrompt")


async def main(skill_name: str, relative_path: str | None = None) -> str:
    log = _get_logger()
    try:
        skills_manager = container.get_by_type(SkillsManager)
    except Exception as exc:
        log.warning(f"SkillsManager 服务未就绪: {exc}")
        return f"加载技能内容失败: SkillsManager 服务未初始化 ({exc})"

    try:
        if relative_path:
            content = skills_manager.get_skill_relative_file_content(
                skill_name=skill_name,
                relative_path=relative_path,
                max_length=10000,
            )
            env_file_path = skills_manager.resolve_skill_env_file_path(
                skill_name=skill_name,
                relative_path=relative_path,
            )
            location_hint = f"\n当前环境文件路径: {env_file_path}" if env_file_path else ""
            return (
                f"已加载技能 `{skill_name}` 下文件 `{relative_path}` 的文本内容:{location_hint}\n\n"
                f"{content}"
            )

        activated = skills_manager.render_activated_skill(skill_name)
    except ValueError as exc:
        log.warning(
            f"加载技能内容失败: skill_name={skill_name}, relative_path={relative_path}, error: {exc}"
        )
        return f"加载技能内容失败: {exc}"

    return f"已激活技能 `{skill_name}`:\n\n{activated}"