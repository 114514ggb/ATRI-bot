// 组件展示页（M5.14：完整覆盖 M5.1–M5.13 全部组件）
import { el, toast, confirm, prompt, setSafeHtml } from '/static/sdk/ui/index.js';

function section(title, ...children) {
  return el('section', { className: 'gallery-section' }, el('h3', { textContent: title }), ...children);
}

export const galleryView = {
  title: '组件',
  mount(container) {
    const output = el('pre', { className: 'gallery-output', textContent: '提交结果会显示在这里' });

    const buttons = el('div', { className: 'gallery-row' });
    for (const variant of ['default', 'primary', 'danger', 'ghost']) {
      buttons.append(el('atri-button', { textContent: variant, attrs: { variant } }));
    }
    buttons.append(
      el('atri-button', { textContent: 'disabled', attrs: { disabled: true } }),
      el('atri-button', { textContent: 'loading', attrs: { loading: true, variant: 'primary' } }),
      el('atri-button', { textContent: 'small', attrs: { size: 'sm' } }),
    );

    const form = el('form', { className: 'gallery-form' },
      el('atri-input', { attrs: { name: 'name', label: '名称', placeholder: '必填', required: true, hint: '回车可直接提交' } }),
      el('atri-input', { attrs: { name: 'secret', label: '密码', type: 'password' } }),
      el('atri-input', { attrs: { name: 'off', label: '禁用', value: '只读内容', disabled: true } }),
      el('atri-textarea', { attrs: { name: 'note', label: '备注', rows: 2, autosize: true, maxlength: 200 } }),
      el('atri-checkbox', { attrs: { name: 'agree', label: '同意条款', required: true } }),
      el('atri-checkbox', { attrs: { name: 'off_cb', label: '禁用且勾选', checked: true, disabled: true } }),
      el('atri-switch', { attrs: { name: 'notify', label: '开启通知', value: 'yes', checked: true } }),
      el('atri-radio-group', {
        options: [{ value: 'a', label: '选项 A' }, { value: 'b', label: '选项 B' }, { value: 'c', label: '不可选', disabled: true }],
        attrs: { name: 'mode', label: '模式', value: 'a', required: true },
      }),
      el('atri-select', {
        options: ['gpt', 'claude', { value: 'x', label: '不可用', disabled: true }],
        attrs: { name: 'model', label: '模型', placeholder: '请选择', required: true },
      }),
      el('atri-number', { attrs: { name: 'count', label: '数量', min: 1, max: 10, step: 1, value: 3, hint: '1–10 的整数' } }),
      el('atri-slider', { attrs: { name: 'temp', label: '温度', min: 0, max: 2, step: 0.1, value: 0.7, 'show-value': true } }),
      el('atri-tags-input', {
        attrs: { name: 'tags', label: '标签', value: '["bot","atri"]', placeholder: '回车或逗号添加', max: 5, hint: '最多 5 个' },
      }),
      el('atri-file-upload', {
        attrs: { name: 'attachments', label: '附件', multiple: true, 'max-files': 3, hint: '可多选或拖拽，最多 3 个' },
      }),
      el('div', { className: 'gallery-row' },
        el('atri-button', { textContent: '提交', attrs: { type: 'submit', variant: 'primary' } }),
        el('atri-button', { textContent: '重置', attrs: { type: 'reset' } }),
      ),
    );
    form.addEventListener('submit', (ev) => {
      ev.preventDefault();
      const fd = new FormData(form);
      const data = {};
      for (const key of new Set(fd.keys())) {
        const vals = fd.getAll(key).map((v) => (v instanceof File ? `${v.name} (${v.size}B)` : v));
        data[key] = vals.length > 1 ? vals : vals[0];
      }
      output.textContent = JSON.stringify(data, null, 2);
    });
    form.addEventListener('invalid', () => { output.textContent = '表单校验未通过'; }, true);

    const states = el('div', { className: 'gallery-form' },
      el('atri-input', { attrs: { label: '错误态示例（独立展示，不阻塞上方表单）', value: 'abc', invalid: '格式不正确' } }),
    );

    const fbOutput = el('pre', { className: 'gallery-output', textContent: '弹窗/确认结果会显示在这里' });
    const demoDialog = el('atri-dialog', { attrs: { title: '示例对话框', width: '440px' } },
      el('p', { textContent: '支持 Esc、点击遮罩、右上角按钮关闭，焦点在弹窗内循环。' }),
      el('div', { className: 'atri-overlay-actions', attrs: { slot: 'footer' } },
        el('atri-button', { textContent: '取消', on: { click: () => demoDialog.close('cancel') } }),
        el('atri-button', { textContent: '知道了', attrs: { variant: 'primary' }, on: { click: () => demoDialog.close('ok') } }),
      ),
    );
    demoDialog.addEventListener('close', (ev) => {
      fbOutput.textContent = `dialog close: ${ev.detail.returnValue}`;
    });

    const demoDrawer = el('atri-drawer', { attrs: { title: '侧边抽屉', placement: 'right', width: '360px' } },
      el('p', { textContent: '右侧滑出抽屉，可用于详情或编辑侧栏。' }),
      el('atri-input', { attrs: { label: '抽屉内输入', placeholder: '测试焦点切换' } }),
      el('div', { className: 'atri-overlay-actions', attrs: { slot: 'footer' } },
        el('atri-button', { textContent: '关闭', on: { click: () => demoDrawer.close('done') } }),
      ),
    );
    demoDrawer.addEventListener('close', (ev) => {
      fbOutput.textContent = `drawer close: ${ev.detail.returnValue}`;
    });

    const feedbackRow = el('div', { className: 'gallery-row' },
      el('atri-button', { textContent: 'Toast 信息', on: { click: () => toast('这是一条通知') } }),
      el('atri-button', { textContent: 'Toast 成功', on: { click: () => toast('保存成功', 'success') } }),
      el('atri-button', { textContent: 'Toast 警告', on: { click: () => toast('请注意配额', 'warning') } }),
      el('atri-button', { textContent: 'Toast 错误', attrs: { variant: 'danger' }, on: { click: () => toast('请求失败', 'error') } }),
      el('atri-button', {
        textContent: 'Confirm 确认',
        on: {
          click: async () => {
            const ok = await confirm({ title: '危险操作', message: '确定要执行删除吗？', danger: true, confirmText: '删除' });
            fbOutput.textContent = `confirm: ${ok}`;
          },
        },
      }),
      el('atri-button', {
        textContent: 'Prompt 输入',
        on: {
          click: async () => {
            const val = await prompt({ title: '重命名', label: '新名称', defaultValue: 'ATRI', required: true });
            fbOutput.textContent = `prompt: ${JSON.stringify(val)}`;
          },
        },
      }),
      el('atri-button', { textContent: '打开 Dialog', attrs: { variant: 'primary' }, on: { click: () => demoDialog.show() } }),
      el('atri-button', { textContent: '打开 Drawer', on: { click: () => demoDrawer.show() } }),
    );

    const layoutDemo = el('div', { style: 'display:grid;gap:12px;max-width:640px' },
      el('atri-toolbar', {},
        el('atri-input', { attrs: { placeholder: '搜索关键字…' } }),
        el('atri-button', { textContent: '筛选' }),
        el('atri-button', { textContent: '新建', attrs: { variant: 'primary', slot: 'end' } }),
      ),
      el('atri-card', { attrs: { title: '服务概览', subtitle: '支持 header actions 与 footer 插槽' } },
        el('atri-button', { textContent: '刷新', attrs: { size: 'sm', slot: 'actions' }, on: { click: () => toast('已刷新', 'success') } }),
        el('atri-tabs', {
          tabs: [
            { value: 'overview', label: '概览' },
            { value: 'empty', label: '空状态' },
            { value: 'loading', label: '加载中' },
            { value: 'locked', label: '禁用页签', disabled: true },
          ],
          attrs: { value: 'overview' },
        },
          el('div', { dataset: { tab: 'overview' }, textContent: '当前处于「概览」面板，支持方向键 Left/Right/Home/End 切换。' }),
          el('div', { dataset: { tab: 'empty' } },
            el('atri-empty', { attrs: { title: '还没有记录', description: '点击下方按钮创建第一条数据' } },
              el('atri-button', { textContent: '立即创建', attrs: { size: 'sm', variant: 'primary' } }),
            ),
          ),
          el('div', { dataset: { tab: 'loading' } },
            el('div', { className: 'gallery-row' },
              el('atri-spinner', { attrs: { size: 'sm' } }),
              el('atri-spinner', { attrs: { label: '加载数据中…' } }),
              el('atri-spinner', { attrs: { size: 'lg' } }),
            ),
          ),
        ),
        el('span', { textContent: '底部状态栏', attrs: { slot: 'footer' }, style: 'font-size:12px;color:var(--muted);margin-right:auto' }),
        el('atri-button', { textContent: '详情', attrs: { size: 'sm', variant: 'ghost', slot: 'footer' } }),
      ),
    );

    // M5.8 数据表格（排序、多选、模拟游标分页 loader）
    const mockDataset = [
      { id: 'm-1', category: 'fact', content: '用户喜欢草莓蛋糕', importance: 8, hits: 24 },
      { id: 'm-2', category: 'preference', content: '习惯深色主题与等宽字体', importance: 7, hits: 15 },
      { id: 'm-3', category: 'knowledge', content: 'PostgreSQL HNSW 向量维度 1024', importance: 9, hits: 42 },
      { id: 'm-4', category: 'experience', content: '上周完成了 WebSocket 通道改造', importance: 6, hits: 9 },
      { id: 'm-5', category: 'guideline', content: '所有异步 IO 必须走 async/await', importance: 10, hits: 63 },
      { id: 'm-6', category: 'emotion', content: '调试通过时心情愉快', importance: 5, hits: 4 },
      { id: 'm-7', category: 'domain', content: 'OneBot v11 echo 与事件共用连接', importance: 9, hits: 31 },
    ];
    const tableOut = el('pre', { className: 'gallery-output', textContent: '选择或翻页结果会显示在这里' });
    const demoTable = el('atri-table', {
      columns: [
        { key: 'id', label: 'ID', width: '72px' },
        { key: 'category', label: '分类', sortable: true },
        { key: 'content', label: '内容摘要' },
        { key: 'importance', label: '重要度', sortable: true, align: 'right' },
        { key: 'hits', label: '命中', sortable: true, align: 'right' },
      ],
      attrs: { selectable: 'multiple', 'page-size': 3, 'sort-by': 'importance', 'sort-dir': 'desc' },
      loader: async ({ cursor, limit, sortBy, sortDir }) => {
        const sorted = [...mockDataset].sort((a, b) => {
          if (!sortBy) return 0;
          const sign = sortDir === 'desc' ? -1 : 1;
          return sign * (a[sortBy] > b[sortBy] ? 1 : a[sortBy] < b[sortBy] ? -1 : 0);
        });
        const start = cursor ? Number(cursor) : 0;
        const slice = sorted.slice(start, start + limit);
        const next = start + limit < sorted.length ? String(start + limit) : null;
        return { data: slice, meta: { page: { next_cursor: next, limit, total: sorted.length } } };
      },
    });
    demoTable.addEventListener('select', (ev) => {
      tableOut.textContent = `已选 ${ev.detail.keys.length} 项: ${JSON.stringify(ev.detail.keys)}`;
    });
    queueMicrotask(() => demoTable.reload());

    // M5.9 JSON 编辑器 & 代码编辑器
    const jsonEditor = el('atri-json-editor', {
      value: JSON.stringify({ supplier: 'openai', temperature: 0.7, stream: true, tags: ['atri', 'v2'] }, null, 2),
      attrs: { label: 'JSON 配置编辑器（实时语法校验 + Tab 缩进）', rows: 6 },
    });
    const codeEditor = el('atri-code-editor', {
      value: '# Python 沙盒片段\nasync def greet(name: str) -> str:\n  return f"Hello, {name}!"',
      attrs: { label: '代码编辑器（行号 + 词法着色）', language: 'python', rows: 4 },
    });
    const editorBlock = el('div', { className: 'gallery-form' },
      jsonEditor,
      el('div', { className: 'gallery-row' },
        el('atri-button', {
          textContent: '格式化 JSON',
          attrs: { size: 'sm' },
          on: { click: () => toast(jsonEditor.format() ? '已格式化' : 'JSON 语法错误，无法格式化') },
        }),
      ),
      codeEditor,
    );

    // M5.10 虚拟滚动日志视图（1000 条本地演示）
    const demoLog = el('atri-log-view', { attrs: { 'max-lines': 2000 } });
    const levels = ['INFO', 'INFO', 'DEBUG', 'WARNING', 'ERROR'];
    queueMicrotask(() => {
      demoLog.setEntries(
        Array.from({ length: 1000 }, (_, i) => ({
          time: `18:${String(Math.floor(i / 60) % 60).padStart(2, '0')}:${String(i % 60).padStart(2, '0')}`,
          level: levels[i % levels.length],
          name: 'atri-bot.Gallery',
          message: `虚拟滚动日志示例行 #${i + 1} — 仅渲染可视窗口 DOM 节点`,
        })),
      );
    });

    // M5.11 safe-html 白名单净化演示
    const dirtyHtml = '<b>加粗安全文本</b> · <code>inline_code()</code> · ' +
      '<a href="https://example.com" target="_blank">外链自动补 rel</a> · ' +
      '<a href="javascript:alert(1)">危险协议被剥离</a>' +
      '<img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt="1x1" onerror="alert(1)"><script>window.__xss=1</script>';
    const safeBox = el('div', { className: 'gallery-output' });
    setSafeHtml(safeBox, dirtyHtml);

    // M5.12 & M5.13 JSON Schema 表单生成器（校验、默认值、脏数据提示）
    const schemaFormOut = el('pre', { className: 'gallery-output', textContent: 'Schema 表单输出会显示在这里' });
    const demoSchema = {
      type: 'object',
      required: ['botName', 'maxRecord', 'supplier'],
      properties: {
        botName: { type: 'string', title: '机器人名称', default: 'ATRI', minLength: 2, maxLength: 20, description: '2–20 个字符' },
        supplier: {
          type: 'string',
          title: '模型供应商',
          enum: ['openai', 'anthropic', 'deepseek'],
          enumNames: ['OpenAI', 'Anthropic Claude', 'DeepSeek'],
          default: 'deepseek',
        },
        maxRecord: { type: 'integer', title: '上下文条数', default: 20, minimum: 1, maximum: 100 },
        temperature: { type: 'number', title: '采样温度', default: 0.6, minimum: 0, maximum: 2, multipleOf: 0.1, 'x-widget': 'slider' },
        enableRag: { type: 'boolean', title: '启用记忆检索 (RAG)', default: true },
        keywords: { type: 'array', title: '触发关键词', items: { type: 'string' }, default: ['哈基莉', 'ATRI'], maxItems: 5 },
        network: {
          type: 'object',
          title: '网络与代理设置',
          description: '嵌套 object 自动渲染为分组',
          properties: {
            dnsMode: { type: 'string', title: 'DNS 模式', enum: ['system', 'custom'], default: 'system', 'x-widget': 'radio' },
            proxy: { type: 'string', title: 'HTTP 代理', default: '', 'x-placeholder': '例如 http://127.0.0.1:7890' },
          },
        },
      },
    };
    const schemaForm = el('atri-form', {
      schema: demoSchema,
      attrs: { 'show-dirty-banner': true, 'submit-text': '校验并保存', 'reset-text': '重置' },
    });
    schemaForm.addEventListener('change', (ev) => {
      schemaFormOut.textContent = `dirty=${ev.detail.dirty} (${ev.detail.diffs.length} 处更改)`;
    });
    schemaForm.addEventListener('submit', (ev) => {
      schemaForm.markSaved();
      schemaFormOut.textContent = `已保存:\n${JSON.stringify(ev.detail.value, null, 2)}`;
      toast('Schema 表单校验通过并已重置脏标记', 'success');
    });
    schemaForm.addEventListener('invalid', (ev) => {
      schemaFormOut.textContent = `校验失败:\n${JSON.stringify(ev.detail.errors, null, 2)}`;
    });

    container.append(
      section('atri-button', buttons),
      section('表单组件', form, output),
      section('反馈与浮层（toast / confirm / prompt / dialog / drawer）', feedbackRow, fbOutput, demoDialog, demoDrawer),
      section('布局与状态（toolbar / card / tabs / empty / spinner）', layoutDemo),
      section('数据表格 atri-table（排序 / 多选 / 游标分页）', el('div', { style: 'max-width:760px;display:grid;gap:8px' }, demoTable, tableOut)),
      section('代码与 JSON 编辑器（atri-json-editor / atri-code-editor）', editorBlock),
      section('虚拟滚动日志（atri-log-view · 1000 行）', el('div', { style: 'max-width:760px' }, demoLog)),
      section('HTML 白名单净化（safe-html.js）', el('div', { style: 'max-width:760px' }, safeBox)),
      section('JSON Schema 表单生成器（atri-form · 默认值 / 校验 / 脏数据提示）', el('div', { className: 'gallery-form' }, schemaForm, schemaFormOut)),
      section('状态展示', states),
    );
  },
};
