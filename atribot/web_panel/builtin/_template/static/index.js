// M6.15 扩展前端入口模板：只使用原生 ES module 与面板 SDK 组件，DOM 只用 textContent
import { ui } from '/static/sdk/index.js';

const { el, toast } = ui;

export default {
  async mount(container, ctx) {
    const statusText = el('div', { className: 'gallery-output', textContent: '加载中…' });
    const refreshBtn = el('atri-button', {
      textContent: '调用扩展接口',
      attrs: { variant: 'primary', size: 'sm' },
    });

    const loadHello = async () => {
      refreshBtn.loading = true;
      try {
        const data = await ctx.api.get('/hello');
        statusText.textContent =
          `${data.greeting}（扩展: ${data.ext_id}，调用次数: ${data.calls}，刷新间隔: ${data.refresh_seconds}s）`;
      } catch (err) {
        toast(err.message || '请求失败', { type: 'error' });
      } finally {
        refreshBtn.loading = false;
      }
    };
    refreshBtn.addEventListener('click', loadHello);

    const helloCard = el(
      'atri-card',
      { attrs: { title: '扩展接口演示', subtitle: `/api/v1/ext/${ctx.extId}/hello` } },
      el('div', { slot: 'actions' }, refreshBtn),
      statusText,
    );

    const form = el('atri-form', {
      attrs: { 'show-dirty-banner': '', 'submit-text': '保存设置', 'reset-text': '重置' },
    });
    const settingsCard = el(
      'atri-card',
      { attrs: { title: '扩展设置', subtitle: '由后端 settings_schema 自动生成表单' } },
      form,
    );

    form.addEventListener('submit', async (ev) => {
      try {
        await ctx.saveSettings(ev.detail.value);
        form.markSaved();
        toast('设置已保存', { type: 'success' });
        await loadHello();
      } catch (err) {
        toast(err.message || '保存设置失败', { type: 'error' });
      }
    });

    const wrap = el('div', { style: 'display: grid; gap: var(--space); max-width: 720px;' }, helloCard, settingsCard);
    container.append(wrap);

    const settingsPayload = await ctx.getSettings();
    if (settingsPayload?.schema) {
      form.schema = settingsPayload.schema;
      form.value = settingsPayload.values || {};
      form.markSaved();
    }
    await loadHello();
  },
  unmount() {},
};
