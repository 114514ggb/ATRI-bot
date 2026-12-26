import html
import io
import os
import posixpath
import tarfile
import time
from logging import Logger
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from atribot.core.atri_config import atriConfig
from atribot.core.service_container import ServiceBase, container

from .models import SkillProperties
from .parser import find_skill_md
from .validator import load_validated_properties

if TYPE_CHECKING:
    from atribot.LLMchat.sandbox.spec import EnvDescriptor

_IGNORED_DIR_NAMES: frozenset[str] = frozenset({
    "__pycache__",
    ".git",
    ".hg",
    ".svn",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
})
_IGNORED_FILE_NAMES: frozenset[str] = frozenset({
    ".DS_Store",
    "Thumbs.db",
})
_IGNORED_SUFFIXES: tuple[str, ...] = (".pyc", ".pyo")
_SCRIPT_SUFFIXES: tuple[str, ...] = (".sh", ".bash", ".py", ".pl", ".rb")
SANDBOX_SKILLS_SUBDIR: str = "skills"


def _is_ignored_part(part: str, *, is_dir: bool) -> bool:
    if is_dir:
        return part in _IGNORED_DIR_NAMES
    if part in _IGNORED_FILE_NAMES:
        return True
    return part.lower().endswith(_IGNORED_SUFFIXES)


def _iter_skill_files(skill_root: Path, *, include_skill_md: bool) -> list[tuple[str, Path]]:
    """枚举单个技能目录下的有效文件，返回按 POSIX 相对路径排序的 ``(rel_posix, full_path)`` 列表。"""
    resolved_root = skill_root.resolve()
    entries: list[tuple[str, Path]] = []

    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames if not _is_ignored_part(d, is_dir=True)
        )
        current_dir = Path(dirpath)
        for fname in sorted(filenames):
            if _is_ignored_part(fname, is_dir=False):
                continue
            full_path = current_dir / fname
            if not full_path.is_file() or full_path.is_symlink():
                continue
            rel_posix = full_path.relative_to(resolved_root).as_posix()
            if not include_skill_md and rel_posix.lower() == "skill.md":
                continue
            entries.append((rel_posix, full_path))

    entries.sort(key=lambda item: item[0])
    return entries


def _current_env_descriptor() -> EnvDescriptor:
    """惰性查询当前激活的执行环境描述符；容器未注册沙盒服务时返回不可用描述符。"""
    from atribot.LLMchat.sandbox.spec import UNAVAILABLE_ENV_DESCRIPTOR

    try:
        from atribot.LLMchat.tools.sandbox_tools import runtime

        return runtime.get_descriptor()
    except Exception:
        return UNAVAILABLE_ENV_DESCRIPTOR


class SkillsManager(ServiceBase):
    """用于管理和加载 Agent 技能"""
    
    prompt: str
    """Skills提示词缓存"""
    skills_dict: dict[str, SkillProperties]
    """skills的缓存字典, key: skill_name, value: SkillProperties对象"""
    
    
    def __init__(self, skill_dir: Path | str = Path(__file__).parent / "agent_skills"):
        try:
            self.log: Logger = container.get_by_type(Logger).getChild("Skills")
        except Exception:
            import logging

            self.log = logging.getLogger("atri-bot.Skills")
        self.log.info("正在初始化SkillsManager!")
        self.prompt = ""
        self.initialize_skills(skill_dir)

    @classmethod
    def factory(cls, config: atriConfig) -> "SkillsManager":
        return cls(skill_dir=config.file_path.agent_skills)

    async def initialize(self) -> None:
        """若部分非 local 沙盒在 SkillsManager 解析前已 eager 启动，补偿同步一次技能目录。"""
        if not self.skills_dict:
            return
        try:
            from atribot.LLMchat.sandbox.manager import SandboxManager

            mgr = container.get_by_type(SandboxManager)
        except ValueError:
            return
        except Exception as exc:
            self.log.warning(f"向已运行沙盒补偿同步 skills 失败: {exc}")
            return
        try:
            await mgr.sync_skills_to_running_envs(skills_manager=self)
        except Exception as exc:
            self.log.warning(f"向已运行沙盒补偿同步 skills 失败: {exc}")

    def initialize_skills(self, skill_dir: Path | str) -> None:
        """加载一个目录下的skills
        
        流程:
        1. 遍历目录下的一级文件夹
        2. 调用 validate 验证
        3. 验证通过则调用 read_properties 读取
        4. 存入 skills_dict
        5. 生成 prompt
        """
        base_path = Path(skill_dir)
        self.skill_dir = base_path
        self.skills_dict = {}

        if not base_path.exists() or not base_path.is_dir():
            self.prompt = self.get_prompt()
            return

        for item in sorted(base_path.iterdir(), key=lambda p: p.name):
            if item.is_dir():
                try:
                    props = load_validated_properties(item)
                
                    self.skills_dict[props.name] = props
                except Exception as e:
                    self.log.error(f"有agent_skills导入失败,{item}:{e}")
                    continue

        self.prompt = self.get_prompt()
        
        
    def get_prompt(self) -> str:
        """生成用于包含在代理提示词中的 <available_skills> XML 块。

        采用三层渐进式披露：目录层仅暴露名称与描述（不内联宿主机路径），
        既保护长对话 System Prompt KV Cache 命中率，也避免沙盒热切换后历史提示词路径过期；
        具体环境内的真实技能目录路径与附属文件树在调用 load_skill_prompt 激活时动态返回。

        Returns:
            包含 <available_skills> 块的 XML 字符串。
        """
        if not self.skills_dict:
            return "<available_skills>\n</available_skills>"

        lines = ["<available_skills>"]

        for props in self.skills_dict.values():

            lines.append("<skill>")
            lines.append("<name>")
            lines.append(html.escape(props.name))
            lines.append("</name>")
            lines.append("<description>")
            lines.append(html.escape(props.description))
            lines.append("</description>")
            lines.append("</skill>")

        lines.append("</available_skills>")

        return "\n".join(lines)
    
    def _require_skill(self, skill_name: str) -> SkillProperties:
        skill = self.skills_dict.get(skill_name)
        if skill is None:
            raise ValueError(f"尝试获取了不存在的skill_key:{skill_name}")
        return skill

    def _normalize_skill_relative_path(self, skill_name: str, relative_path: str) -> str:
        """校验并归一化技能目录内的相对路径，禁止空路径、根路径或 ``..`` 越界。"""
        raw = relative_path.strip().replace("\\", "/")
        parts: list[str] = []
        for part in raw.split("/"):
            if not part or part == ".":
                continue
            if part == ".." or ":" in part:
                raise ValueError(f"技能'{skill_name}'的相对路径非法:{relative_path}")
            parts.append(part)
        if not parts:
            raise ValueError(f"技能'{skill_name}'的相对路径非法:{relative_path}")
        return "/".join(parts)

    def get_skill_md_prompt(self, skill_name: str) -> str:
        """获取一个skill内的完整提示词

        Args:
            skill_name (str): 名称

        Returns:
            str: 内容
        """
        skill = self._require_skill(skill_name)
        
        if skill_path := find_skill_md(skill_dir=skill.path):
            try:
                return skill_path.read_text(encoding='utf-8').split("---", 2)[2].strip()
            except Exception:
                raise ValueError(f"读取{skill_name}的skill.md时候文件内容不符合格式要求")
        else:
            raise ValueError(f"在获取{skill_name}的skill.md时候文件不存在")

    def list_skill_supporting_files(
        self,
        skill_name: str,
        *,
        max_files: int | None = 50,
    ) -> tuple[list[str], int]:
        """列出指定技能目录下除顶层 SKILL.md 外的附属文件相对路径列表。

        Args:
            skill_name: 技能名称。
            max_files: 最多返回的文件条数，``None`` 表示不限制。

        Returns:
            ``(截断后的 POSIX 相对路径列表, 附属文件总数)`` 二元组。

        Raises:
            ValueError: 当 ``skill_name`` 不存在时抛出。
        """
        skill = self._require_skill(skill_name)
        files = [rel for rel, _ in _iter_skill_files(skill.path, include_skill_md=False)]
        total = len(files)
        if max_files is not None and total > max_files:
            return files[:max_files], total
        return files, total

    @staticmethod
    def sandbox_skills_root(work_dir: str) -> str:
        """计算容器/云端沙盒中同步技能的根目录（``{work_dir}/skills``）。"""
        base = (work_dir or "/workspace").strip().replace("\\", "/").rstrip("/") or "/workspace"
        return posixpath.join(base, SANDBOX_SKILLS_SUBDIR)

    def resolve_skill_env_dir(
        self,
        skill_name: str,
        descriptor: "EnvDescriptor | None" = None,
    ) -> str | None:
        """解析指定技能在目标执行环境中的真实文件夹路径。

        - ``local`` 环境：直接返回宿主机上该技能文件夹的真实路径（Windows cmd/powershell 用原生路径，其余用正斜杠）
        - ``docker`` / ``e2b`` 等容器或远程沙盒：返回同步进工作区后的 ``{work_dir}/skills/<skill_name>``
        - 沙盒未启用或不可用：返回 ``None``。

        Args:
            skill_name: 技能名称。
            descriptor: 目标环境描述符，为 ``None`` 时自动查询当前全局激活环境。

        Returns:
            环境内可直接通过命令行或代码访问的技能目录路径；环境不可用时返回 ``None``。

        Raises:
            ValueError: 当 ``skill_name`` 不存在时抛出。
        """
        skill = self._require_skill(skill_name)

        desc = descriptor if descriptor is not None else _current_env_descriptor()
        if not desc.available:
            return None

        if desc.is_local:
            resolved = skill.path.resolve()
            if desc.os_family == "windows" and desc.shell_kind in ("cmd", "powershell"):
                return str(resolved)
            return resolved.as_posix()

        return posixpath.join(self.sandbox_skills_root(desc.work_dir), skill.name)

    def resolve_skill_env_file_path(
        self,
        skill_name: str,
        relative_path: str,
        descriptor: "EnvDescriptor | None" = None,
    ) -> str | None:
        """解析技能内某个相对路径文件在当前执行环境中的完整路径。

        Raises:
            ValueError: 当 ``skill_name`` 不存在或 ``relative_path`` 非法/包含路径越界时抛出。
        """
        self._require_skill(skill_name)
        norm_rel = self._normalize_skill_relative_path(skill_name, relative_path)
        desc = descriptor if descriptor is not None else _current_env_descriptor()
        base_dir = self.resolve_skill_env_dir(skill_name, descriptor=desc)
        if base_dir is None:
            return None
        if desc.is_local and desc.os_family == "windows" and desc.shell_kind in ("cmd", "powershell"):
            return str(Path(base_dir) / Path(norm_rel))
        return posixpath.join(base_dir, norm_rel)

    def render_activated_skill(
        self,
        skill_name: str,
        descriptor: "EnvDescriptor | None" = None,
        *,
        max_listed_files: int = 50,
    ) -> str:
        """渲染激活技能后返回给 LLM 的完整结构化文本（含正文、当前环境路径与附属文件树）。

        Args:
            skill_name: 要激活的技能名称。
            descriptor: 目标环境描述符，为 ``None`` 时自动读取当前激活环境。
            max_listed_files: 附属文件列表最多展示的文件数。

        Returns:
            包裹在 ``<skill_content>`` 中的结构化技能指令与环境目录信息。
        """
        body = self.get_skill_md_prompt(skill_name)
        desc = descriptor if descriptor is not None else _current_env_descriptor()
        skill_dir = self.resolve_skill_env_dir(skill_name, descriptor=desc)
        supporting_files, total_files = self.list_skill_supporting_files(
            skill_name,
            max_files=max_listed_files,
        )

        lines = [
            f'<skill_content name="{html.escape(skill_name)}">',
            body,
            "",
            "<skill_environment>",
        ]

        if skill_dir is not None:
            lines.append(f"当前执行环境: {desc.backend} ({desc.display_name})")
            lines.append(f"技能目录路径(skill_dir): {skill_dir}")
            if desc.is_local:
                lines.append(
                    "说明: 当前为本机直执行环境，该路径即为本机真实技能目录。"
                    "文档中提及的相对路径均相对于该 skill_dir,可直接通过 run_command / run_python_code 读取或执行其中的脚本与资源。"
                )
            else:
                lines.append(
                    f"说明: 该技能目录已自动导入当前沙盒工作区 ({skill_dir}) 且支持读写修改。"
                    "文档中提及的相对路径均相对于该 skill_dir,可直接通过 run_command / run_python_code 在命令行中查看、修改或运行其中的脚本与资源。"
                )
        else:
            lines.append("当前执行环境: 无可用沙盒执行环境")
            lines.append(
                "说明: 当前无法通过命令行直接运行技能脚本；如需查看技能目录下的参考文档或脚本文本，"
                "请继续调用 load_skill_prompt 并传入 relative_path 参数。"
            )
        lines.append("</skill_environment>")

        if supporting_files:
            lines.append("<skill_files>")
            for rel_file in supporting_files:
                lines.append(f"- {rel_file}")
            if total_files > len(supporting_files):
                lines.append(f"... (共 {total_files} 个附属文件，仅列出前 {len(supporting_files)} 个)")
            lines.append("</skill_files>")

        lines.append("</skill_content>")
        return "\n".join(lines)

    def build_skills_tar_bytes(self, *, gzipped: bool = False) -> bytes | None:
        """将当前全部已加载的技能目录打包为内存 Tar（或 ``.tar.gz``）归档字节流。

        归档内部结构为 ``<skill_name>/<relative_path>``，目录权限 ``0o755``，
        脚本文件权限 ``0o755``（可读写可执行），普通文件权限 ``0o644``（可读写可修改）。

        Args:
            gzipped: 为 ``True`` 时使用 ``w:gz`` 压缩（适合跨网络上传到云沙盒），
                为 ``False`` 时输出原始 ``.tar`` 流（适合本地 Docker ``put_archive``）。

        Returns:
            打包后的字节数据；若无已加载技能则返回 ``None``。
        """
        if not self.skills_dict:
            return None

        buf = io.BytesIO()
        mode = "w:gz" if gzipped else "w"
        now = int(time.time())
        added_any = False

        with tarfile.open(fileobj=buf, mode=mode) as tar:
            for skill_name, props in sorted(self.skills_dict.items()):
                skill_root = props.path.resolve()
                if not skill_root.is_dir():
                    continue

                seen_dirs: set[str] = set()

                def _ensure_dir_entry(arc_dir: str) -> None:
                    if not arc_dir or arc_dir in seen_dirs:
                        return
                    parent = posixpath.dirname(arc_dir)
                    if parent and parent != arc_dir:
                        _ensure_dir_entry(parent)
                    dinfo = tarfile.TarInfo(name=arc_dir)
                    dinfo.type = tarfile.DIRTYPE
                    dinfo.mode = 0o755
                    dinfo.mtime = now
                    tar.addfile(dinfo)
                    seen_dirs.add(arc_dir)

                _ensure_dir_entry(skill_name)
                for rel_posix, full_path in _iter_skill_files(skill_root, include_skill_md=True):
                    arc_name = f"{skill_name}/{rel_posix}"
                    _ensure_dir_entry(posixpath.dirname(arc_name))
                    data = full_path.read_bytes()
                    if rel_posix.lower().endswith(_SCRIPT_SUFFIXES) and b"\r\n" in data and b"\x00" not in data:
                        data = data.replace(b"\r\n", b"\n")
                    finfo = tarfile.TarInfo(name=arc_name)
                    finfo.size = len(data)
                    finfo.mtime = int(full_path.stat().st_mtime)
                    is_exec = rel_posix.startswith("scripts/") or rel_posix.lower().endswith(_SCRIPT_SUFFIXES)
                    finfo.mode = 0o755 if is_exec else 0o644
                    tar.addfile(finfo, io.BytesIO(data))
                    added_any = True

        if not added_any:
            return None
        return buf.getvalue()
    
    def get_skill_document_path(self, skill_name:str, relative_path:str)->Path:
        """
        获取指定技能文档的完整路径
        
        根据技能名称从技能字典中查找对应的技能对象，并将技能的根路径
        与提供的相对路径拼接，返回完整的文件路径
        
        Args:
            skill_name (str): 技能名称，用于在 skills_dict 中查找对应的技能对象
            relative_path (str): 相对于技能根目录的文件路径（如 "docs/readme.md")
            
        Returns:
            Path: 拼接后的完整文件路径(pathlib.Path 对象）
            
        Raises:
            ValueError: 当指定的 skill_name 不存在于 skills_dict 中，
                    或当拼接后的文件路径不存在时抛出
                    
        Example:
            >>> path = get_skill_document_path("translation", "config.yaml")
            >>> print(path)
            PosixPath('/path/to/skills/translation/config.yaml')
        """
        skill = self._require_skill(skill_name)
        
        skill_root = skill.path.resolve()
        path = (skill.path / relative_path).resolve()

        if skill_root not in path.parents and path != skill_root:
            raise ValueError(f"技能'{skill_name}'的相对路径非法:{relative_path}")

        if path.exists():
            return path
        
        raise ValueError(f"技能'{skill_name}'中不存在文件路径:{relative_path}")

    def get_skill_relative_file_content(
        self,
        skill_name: str,
        relative_path: str,
        max_length: Optional[int] = None,
    ) -> str:
        """按文本格式读取技能目录下某个相对路径文件的内容。

        Args:
            skill_name (str): 技能名称。
            relative_path (str): 相对于技能根目录的文件路径。
            max_length (Optional[int], optional): 返回字符串最大长度，None 表示不截断。

        Returns:
            str: 读取到的文本内容。

        Raises:
            ValueError: 当技能不存在、路径非法、目标不是文件或读取失败时抛出。
        """
        path = self.get_skill_document_path(skill_name, relative_path)

        if not path.is_file():
            raise ValueError(f"技能'{skill_name}'中的路径不是文件:{relative_path}")

        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"技能'{skill_name}'中的文件不是有效的 UTF-8 文本: {relative_path}")
        except Exception as exc:
            raise ValueError(f"读取技能'{skill_name}'的文件失败:{relative_path},error: {exc}")

        if max_length is not None and len(content) > max_length:
            return content[:max_length]

        return content
            