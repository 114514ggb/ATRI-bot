# ATRI Web 管理面板扩展开发指南

管理面板采用**与 builtin 完全一致的热插拔扩展架构**：所有内置功能（`dashboard`、`chat`、`config` 等）与第三方扩展都放在相同目录结构中，由同一个 `ExtensionLoader` 扫描、加载、卸载与热重载。

> ⚠️ **安全边界**：Python 面板扩展与 Bot 主进程**同权限运行**。仅安装你信任的扩展代码。

---

## 1. 目录结构

最小扩展只需三个文件（可直接复制内置模板 `atribot/web_panel/builtin/_template/`）：

```text
<ext_dir>/                     # 目录名 = 扩展 ID（小写字母开头，仅 a-z 0-9 _ -，不以 _ 开头）
  __init__.py
  extension.py                 # 声明 PanelExtension manifest
  static/
    index.js                   # 前端 ES module 视图入口（export default { mount, unmount }）
    style.css                  # 可选样式，通过 assetVersion 加载
```

放置位置二选一：

1. **builtin 内置**：`atribot/web_panel/builtin/<ext_id>/` — 默认启用。
2. **第三方扩展**：`config.file_path.plugins` 下的任意子目录（或由 `Plugin` 类声明 `panel = PanelExtension(...)` 随插件启用）— **默认禁用**，需在面板「扩展管理」页手动启用。

---

## 2. 后端：编写 `extension.py`

```python
from pathlib import Path
from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends

from atribot.web_panel.core.response import ok
from atribot.web_panel.extensions import (
    ExtensionContext,
    NavItem,
    PanelExtension,
    get_ext_context,
)

router = APIRouter()

@router.get("/hello")
async def get_hello(ctx: ExtensionContext = Depends(get_ext_context)) -> dict:
    return ok({"ext": ctx.ext_id, "greeting": ctx.settings.get("greeting", "你好")})


class MySettings(BaseModel):
    greeting: str = Field(default="你好，ATRI！", title="问候语")
    refresh_seconds: int = Field(default=30, ge=5, le=600, title="刷新间隔（秒）")


async def on_load(ctx: ExtensionContext) -> None:
    # 扩展启动钩子（可选）；通过 ctx.create_task() 创建的后台任务会在卸载时统一取消
    ctx.log.info("扩展已加载")

async def on_unload(ctx: ExtensionContext) -> None:
    ctx.log.info("扩展已卸载")


extension = PanelExtension(
    id="hello_ext",
    version="1.0.0",
    api_version="1",                        # 必须等于宿主 PANEL_API_VERSION，否则拒绝加载
    title="示例扩展",
    description="最小可运行扩展示例",
    author="ATRI",
    nav=[NavItem(view="hello-ext", title="示例扩展", group="扩展", order=500)],
    router=router,                          # 自动挂载到 /api/v1/ext/<id>/*
    static_dir=Path(__file__).resolve().parent / "static",
    entry="index.js",
    requires_services=[],                   # 缺失时状态标记为 unavailable 而非加载失败
    settings_schema=MySettings,             # 自动生成扩展设置页（Pydantic 或 JSON Schema 字典）
    on_load=on_load,
    on_unload=on_unload,
)
```

### 2.1 关键约定

- **路由路径**：扩展内根路由写 `@router.get("/")`（不要写 `""`），其余路径写相对路径，最终对外路径为 `/api/v1/ext/<ext_id>/<相对路径>`。
- **鉴权继承**：扩展子应用自动继承全局 `require_session`（所有路由默认需要 `Authorization: Bearer`）；仅需公开的端点可用 `@public` 标记。
- **响应格式**：成功一律 `return ok(data)`（或 `accepted(job)` / `ok(Page(...))`），错误统一抛 `ApiError(code, message, status, details=...)`。
- **依赖服务**：声明 `requires_services=["MemorySystem"]` 后，服务缺失时扩展状态为 `unavailable` 而不会报错。
- **持久化设置**：`ctx.settings` 自动补齐 `settings_schema` 默认值，经 `PUT /api/v1/extensions/<id>/settings` 校验并持久化到 `config.json`。
- **受控后台任务**：必须通过 `ctx.create_task(coro, name=...)` 创建，扩展卸载/热重载时会被自动取消。
- **推送实时数据**：`ctx.publish("topic_name", data)` 自动补全为 `ext.<ext_id>.topic_name` 主题。

### 2.2 `ExtensionContext` API

| 成员 | 说明 |
|---|---|
| `ctx.ext_id` | 当前扩展 ID |
| `ctx.log` | 带扩展前缀的 `Logger` |
| `ctx.settings` | `ExtensionSettings`：`.all()` / `.get(key, default)` / `.update(patch)` |
| `ctx.data` | 自由存放运行时态对象的字典（约定状态只放在 `ctx` 中，便于热重载清理） |
| `ctx.create_task(coro, name=...)` | 创建受控后台任务（异常自动记日志，卸载时取消） |
| `ctx.publish(topic, data)` | 向实时流发布消息（`ext.<id>.<topic>`） |
| `ctx.active_task_count` | 当前受控任务数 |

### 2.3 与 Bot 插件联动（可选）

插件类可直接声明面板扩展，随插件 `load_plugin` / `unload_plugin` / `reload_plugin` 自动注册与移除面板扩展（未启用的第三方扩展仍默认禁用）：

```python
from atribot.plugins.plugin import Plugin

class MyPlugin(Plugin):
    plugin_name = "my_plugin"
    panel = extension   # PanelExtension(...)
```

---

## 3. 前端：编写 `static/index.js`

前端使用**原生 ES module**，不引入构建工具。一次性引入面板 SDK（`/static/sdk/index.js`）：

```javascript
import { ui } from '/static/sdk/index.js';

const { el, toast } = ui;

export default {
  async mount(container, ctx) {
    // ctx 提供：
    //   ctx.extId / ctx.view / ctx.version / ctx.assetVersion
    //   ctx.api       -> 绑定 /ext/<extId> 的 HTTP 客户端（get/getPage/post/put/delete）
    //   ctx.panelApi  -> 绑定 /api/v1 的全局客户端
    //   ctx.stream    -> 绑定 ext.<extId>.* 主题的订阅器
    //   ctx.panelStream -> 全局 stream（可订阅 logs / jobs / chat.<id> 等）
    //   ctx.getSettings() / ctx.saveSettings(values)
    const status = el('div', { textContent: '加载中…' });
    const btn = el('atri-button', { textContent: '刷新', attrs: { variant: 'primary', size: 'sm' } });
    btn.addEventListener('click', async () => {
      try {
        const data = await ctx.api.get('/hello');
        status.textContent = data.greeting;
      } catch (err) {
        toast(err.message, { type: 'error' });
      }
    });
    container.append(el('atri-card', { attrs: { title: '示例扩展' } }, btn, status));

    // 供热刷新回填设置表单
    const settings = await ctx.getSettings();
    // settings.schema 为 JSON Schema（来自后端 settings_schema）
    // settings.values 为当前持久化值
  },
  unmount() {
    // 可选：清理定时器、取消 stream 订阅等（卸载/视图切换前自动调用）
  },
};
```

### 3.1 组件库与 SDK（`/static/sdk/index.js`）

- **组件**：`<atri-button>`、`<atri-input>`、`<atri-textarea>`、`<atri-select>`、`<atri-number>`、`<atri-slider>`、`<atri-checkbox>`、`<atri-switch>`、`<atri-radio-group>`、`<atri-tags-input>`、`<atri-file-upload>`、`<atri-form>`、`<atri-table>`、`<atri-dialog>`、`<atri-drawer>`、`<atri-tabs>`、`<atri-card>`、`<atri-toolbar>`、`<atri-empty>`、`<atri-spinner>`、`<atri-log-view>`、`<atri-code-editor>`、`<atri-json-editor>` 等（完整示例见开发模式下的 `#/ui-gallery` 页）。
- **反馈**：`toast()`、`confirm()`、`prompt()`。
- **表单生成器 `atri-form`**：把后端 `settings_schema`（Pydantic 或 JSON Schema）直接渲染为带校验与脏状态提示的表单，支持 `x-widget` 指定 `slider`/`radio`/`checkbox`/`textarea`/`code`/`json`。
- **安全净化**：组件默认一律用 `textContent` 渲染；确需挂载受限富文本时使用 SDK 的 `safe-html.js`（`setSafeHtml` / `sanitizeHtml` / `sanitizeToFragment`）。
- **实时流**：`ctx.stream.subscribe(topic, onEvent, onSnapshot)` 返回取消函数；复用单条 WebSocket，自动续订与指数退避重连。

### 3.2 样式

引入设计令牌变量（亮/暗主题自动跟随）：`/static/sdk/styles/tokens.css` 与 `/static/sdk/styles/components.css`。
前端扩展自己的 CSS 应通过带版本指纹的静态资源地址动态加载：

```javascript
const link = document.createElement('link');
link.rel = 'stylesheet';
link.href = `/static/ext/${ctx.extId}/${encodeURIComponent(ctx.assetVersion)}/style.css`;
document.head.append(link);
```

---

## 4. 加载、卸载与热重载

- **加载**：扫描目录 → 导入 → 校验 `api_version` 与 `requires_services` → 执行 `on_load` → 注册表状态 `loaded` → 推送 `ext.changed` 事件。
- **卸载**：状态切换 `draining`（新请求 503）→ 等待在途请求（超时兜底）→ 取消 `ctx.create_task()` 任务 → 执行 `on_unload` → 清理 `sys.modules` 子模块 → 移出注册表。
- **热重载**：完整卸载并重算资源指纹 `asset_version` 后重新加载；前端 `import()` 使用带指纹 URL 绕过浏览器 ES module 缓存，同时导航自动刷新、当前视图自动重新挂载。

### 相关管理接口

| 方法与路径 | 说明 |
|---|---|
| `GET /api/v1/extensions` | 扩展清单（状态、版本、导航项汇总） |
| `GET /api/v1/extensions/{id}` | 单个扩展明细与设置 |
| `POST /api/v1/extensions/{id}/enable` / `disable` | 启用 / 禁用（写入 `config.json`） |
| `POST /api/v1/extensions/{id}/reload` | 热重载 |
| `GET /api/v1/extensions/{id}/settings` / `PUT .../settings` | 读写扩展设置（按 schema 校验） |

---

## 5. 测试与调试

1. 复制模板目录：

```bash
cp -r atribot/web_panel/builtin/_template atribot/web_panel/builtin/my_ext
```

2. 将 `my_ext/extension.py` 的 `EXT_ID` 改为 `my_ext`（模板会按目录名自动推导，也可显式写死）。
3. 启动开发服务器验证：

```bash
uv run python -m atribot.web_panel.dev
# 浏览器打开 http://127.0.0.1:5125/ ，口令 dev-token
```

4. 在「扩展管理」页或 `GET /api/v1/extensions` 中确认状态为 `loaded`，并测试热重载。
5. 单元测试参考 `tests/test_web_panel_v2.py` 中的 `_make_builtin_panel()` 夹具与扩展加载/卸载/热重载集成测试。
