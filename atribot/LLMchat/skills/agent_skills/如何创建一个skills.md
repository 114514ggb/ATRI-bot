Skill 的核心结构
Skills 的核心就是：一个文件夹 + 一个 SKILL.md 文件。

SKILL.md 文件包含：

元数据（至少要有名称和描述）
告诉 AI 如何完成某一特定任务的指令


一个 Skill 本质上就是一个 Markdown 文件（文件名固定为 SKILL.md）

my-skill/
└── SKILL.md   （唯一必需）
SKILL.md 基本模板:

---
name: pdf-processing
description: 从 PDF 中提取文本和表格，填写表单，并合并文档
---

# PDF 处理

## 使用场景
当需要对 PDF 文件进行操作时使用，例如：

- 提取 PDF 文本或表格数据
- 填写 PDF 表单
- 合并多个 PDF 文件

## 提取文本
- 使用 `pdfplumber` 提取文本型 PDF 内容  
- 扫描版 PDF 需配合 OCR 工具  

## 填写表单
- 读取 PDF 表单字段  
- 按输入数据填充并生成新文件  
最小必填示例:

---
name: skill-name
description: 说明该 Skill 的功能以及适用场景
---
含可选字段示例:

---
name: pdf-processing
description: 从 PDF 中提取文本和表格，填写表单，并合并文档
license: Apache-2.0
metadata:
  author: example-org
  version: "1.0"
---
字段	必需	说明
name	是	Skill 名称，最长 64 字符，只能使用小写字母、数字和 -，且不能以 - 开头或结尾
description	是	功能与使用场景说明，最长 1024 字符，不能为空
license	否	许可证名称或指向随 Skill 附带的许可证文件
compatibility	否	环境与依赖说明（产品、系统包、网络权限等），最长 500 字符
metadata	否	自定义键值对，用于扩展元数据（如作者、版本号）
allowed-tools	否	允许使用的工具列表（空格分隔，实验性功能）
如果你需要一些参考资料，参考实例，执行脚本，可以使用更复制 Skill 的目录结构：

my-skill/
├── SKILL.md      # 必需：指令 + 元数据
├── scripts/      # 可选：可执行代码
├── references/   # 可选：文档资料
└── assets/       # 可选：模板、资源

技能如何工作
技能采用三层渐进式加载（Progressive Disclosure）来高效管理上下文并与沙盒执行环境联动：

1. **目录发现（Tier 1）**：启动时，系统提示词中的 `<available_skills>` 只向 AI 暴露每个技能的 `name` 和 `description`，保护长对话 Prompt 缓存命中率，不额外消耗 Token。
2. **激活与环境路径披露（Tier 2）**：当任务匹配某个技能描述时，AI 调用 `load_skill_prompt(skill_name="...")`，系统会立即返回剥离 YAML 头后的 `SKILL.md` 正文、**该技能在当前激活执行环境中的真实文件夹路径 (`skill_dir`)** 以及 **目录下的附属文件树清单 (`<skill_files>`)**。
3. **跨环境脚本与资源执行（Tier 3）**：
   - **本机直执行 (`sand_box.type = "local"`)**：`skill_dir` 直接指向宿主机上的 `agent_skills/<skill-name>` 目录；
   - **容器与云端隔离沙盒 (`docker` / `e2b`)**：沙盒启动时会自动将全部技能打包同步至 `{work_dir}/skills/<skill-name>`（例如 Docker 默认 `/workspace/skills/<skill-name>`，目录保持可读写修改权限）；
   - AI 在 `SKILL.md` 中编写的 `scripts/xxx.py`、`references/doc.md`、`assets/template.json` 等相对路径，均可直接结合 `skill_dir` 通过 `run_command` / `run_python_code` 在命令行中读取、修改或执行（脚本源码无需塞进对话上下文，只把执行输出返回给模型）；纯文本参考资料也可以通过 `load_skill_prompt(skill_name="...", relative_path="references/...")` 免容器快捷直读。
   - **适用范围**：群聊、私聊、`sub_agent` 子代理与 WebUI 聊天页均已统一接入该能力。