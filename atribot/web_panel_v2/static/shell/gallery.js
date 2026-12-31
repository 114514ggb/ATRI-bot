// 组件展示页（M5.14 起逐步补充）
import { el, toast, confirm, prompt } from '/static/sdk/ui/index.js';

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

    container.append(
      section('atri-button', buttons),
      section('表单组件', form, output),
      section('反馈与浮层（toast / confirm / prompt / dialog / drawer）', feedbackRow, fbOutput, demoDialog, demoDrawer),
      section('布局与状态（toolbar / card / tabs / empty / spinner）', layoutDemo),
      section('状态展示', states),
    );
  },
};
