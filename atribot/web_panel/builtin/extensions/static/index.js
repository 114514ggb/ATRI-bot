// M6.16 扩展管理页：列表（atri-table）、状态徽标、启用/禁用/热重载、扩展设置抽屉（atri-form）
import { ui } from '/static/sdk/index.js';

const { el, toast, confirm } = ui;

const STATUS_LABELS = {
  loaded: '已加载',
  disabled: '已禁用',
  failed: '加载失败',
  unavailable: '缺少依赖',
  draining: '排空中',
};

const ORIGIN_LABELS = {
  builtin: '内置',
  plugin: '第三方插件',
  manual: '手动注册',
};

export default {
  async mount(container, ctx) {
    let allItems = [];
    let keyword = '';
    let originFilter = '';
    let unsub = null;

    const notice = el('div', {
      className: 'ext-notice',
      textContent:
        '安全提示：Python 面板扩展与机器人主进程拥有相同系统权限，第三方扩展默认禁用，请仅启用你信任的代码。',
    });

    const searchInput = el('atri-input', {
      attrs: { placeholder: '搜索名称 / ID / 描述…' },
      style: 'min-width: 220px;',
    });
    const originSelect = el('atri-select', {
      attrs: { placeholder: '全部来源' },
      style: 'min-width: 140px;',
    });
    originSelect.options = [
      { value: 'builtin', label: '内置扩展' },
      { value: 'plugin', label: '第三方插件' },
      { value: 'manual', label: '手动注册' },
    ];
    const refreshBtn = el('atri-button', {
      textContent: '刷新列表',
      attrs: { size: 'sm' },
    });

    const toolbar = el(
      'atri-toolbar',
      {},
      searchInput,
      originSelect,
      el('div', { slot: 'end' }, refreshBtn),
    );

    const table = el('atri-table', {
      attrs: { 'row-key': 'id', 'empty-text': '暂无扩展', 'client-pager': '', 'page-size': '20' },
    });

    // 设置抽屉
    const drawer = el('atri-drawer', {
      attrs: { title: '扩展设置', width: '460px' },
    });
    const settingsForm = el('atri-form', {
      attrs: { 'show-dirty-banner': '', 'submit-text': '保存设置', 'reset-text': '重置' },
    });
    drawer.append(settingsForm);
    let editingExtId = null;

    const openSettings = async (row) => {
      try {
        const data = await ctx.panelApi.get(`/extensions/${encodeURIComponent(row.id)}/settings`);
        if (!data?.has_settings || !data?.schema) {
          toast('该扩展没有可配置的设置项', { type: 'info' });
          return;
        }
        editingExtId = row.id;
        drawer.title = `扩展设置 · ${row.title}`;
        settingsForm.schema = data.schema;
        settingsForm.value = data.values || {};
        settingsForm.markSaved();
        drawer.show();
      } catch (err) {
        toast(err.message || '加载设置失败', { type: 'error' });
      }
    };

    settingsForm.addEventListener('submit', async (ev) => {
      if (!editingExtId) return;
      try {
        await ctx.panelApi.put(`/extensions/${encodeURIComponent(editingExtId)}/settings`, {
          values: ev.detail.value,
        });
        settingsForm.markSaved();
        toast('扩展设置已保存', { type: 'success' });
        drawer.close();
      } catch (err) {
        toast(err.message || '保存失败', { type: 'error' });
      }
    });

    const runAction = async (btn, fn, okMsg) => {
      btn.loading = true;
      try {
        await fn();
        if (okMsg) toast(okMsg, { type: 'success' });
        await loadList();
      } catch (err) {
        toast(err.message || '操作失败', { type: 'error' });
      } finally {
        btn.loading = false;
      }
    };

    table.columns = [
      {
        key: 'title',
        label: '扩展',
        sortable: true,
        render: (_v, row) => {
          const box = el('div', { style: 'display:flex;flex-direction:column;gap:2px;' });
          const head = el('div', { style: 'display:flex;align-items:center;gap:6px;font-weight:500;' },
            el('span', { textContent: row.title || row.id }),
            el('span', { style: 'font-size:12px;color:var(--muted);font-weight:400;', textContent: `(${row.id})` }),
          );
          box.append(head);
          if (row.description) {
            box.append(el('div', { style: 'font-size:12px;color:var(--muted);', textContent: row.description }));
          }
          if (row.error) {
            box.append(el('div', { style: 'font-size:12px;color:var(--danger);', textContent: `错误：${row.error}` }));
          }
          return box;
        },
      },
      {
        key: 'origin',
        label: '来源',
        sortable: true,
        width: '110px',
        render: (val) => ORIGIN_LABELS[val] || val || '-',
      },
      {
        key: 'version',
        label: '版本',
        width: '140px',
        render: (_v, row) => row.asset_version || row.version || '-',
      },
      {
        key: 'status',
        label: '状态',
        sortable: true,
        width: '110px',
        render: (val) =>
          el('span', {
            className: 'ext-badge',
            attrs: { 'data-status': val || 'disabled' },
            textContent: STATUS_LABELS[val] || val || '未知',
          }),
      },
      {
        key: 'actions',
        label: '操作',
        align: 'right',
        width: '240px',
        render: (_v, row) => {
          const bar = el('div', { style: 'display:inline-flex;gap:6px;flex-wrap:wrap;justify-content:flex-end;' });

          if (!row.enabled || row.status === 'disabled') {
            const enableBtn = el('atri-button', {
              textContent: '启用',
              attrs: { size: 'sm', variant: 'primary' },
            });
            enableBtn.addEventListener('click', async () => {
              if (row.origin !== 'builtin') {
                const okConfirm = await confirm({
                  title: '启用第三方扩展',
                  message: `确定启用第三方扩展「${row.title || row.id}」吗？该扩展将在主进程内执行 Python 代码。`,
                  confirmText: '确认启用',
                });
                if (!okConfirm) return;
              }
              await runAction(
                enableBtn,
                () => ctx.panelApi.post(`/extensions/${encodeURIComponent(row.id)}/enable`),
                `已启用 ${row.title || row.id}`,
              );
            });
            bar.append(enableBtn);
          } else {
            const reloadBtn = el('atri-button', {
              textContent: '重载',
              attrs: { size: 'sm' },
            });
            reloadBtn.addEventListener('click', () =>
              runAction(
                reloadBtn,
                () => ctx.panelApi.post(`/extensions/${encodeURIComponent(row.id)}/reload`),
                `已重载 ${row.title || row.id}`,
              ),
            );
            bar.append(reloadBtn);

            if (row.id !== 'extensions') {
              const disableBtn = el('atri-button', {
                textContent: '禁用',
                attrs: { size: 'sm', variant: 'danger' },
              });
              disableBtn.addEventListener('click', () =>
                runAction(
                  disableBtn,
                  () => ctx.panelApi.post(`/extensions/${encodeURIComponent(row.id)}/disable`),
                  `已禁用 ${row.title || row.id}`,
                ),
              );
              bar.append(disableBtn);
            }
          }

          if (row.has_settings) {
            const setBtn = el('atri-button', {
              textContent: '设置',
              attrs: { size: 'sm' },
            });
            setBtn.addEventListener('click', () => openSettings(row));
            bar.append(setBtn);
          }
          return bar;
        },
      },
    ];

    const applyFilter = () => {
      const kw = keyword.trim().toLowerCase();
      table.rows = allItems.filter((item) => {
        if (originFilter && item.origin !== originFilter) return false;
        if (!kw) return true;
        return (
          String(item.id || '').toLowerCase().includes(kw) ||
          String(item.title || '').toLowerCase().includes(kw) ||
          String(item.description || '').toLowerCase().includes(kw)
        );
      });
    };

    const loadList = async () => {
      table.loading = true;
      try {
        const res = await ctx.panelApi.get('/extensions');
        allItems = Array.isArray(res?.extensions) ? res.extensions : [];
        applyFilter();
      } catch (err) {
        toast(err.message || '加载扩展列表失败', { type: 'error' });
      } finally {
        table.loading = false;
      }
    };

    searchInput.addEventListener('input', (ev) => {
      keyword = ev.detail?.value ?? searchInput.value ?? '';
      applyFilter();
    });
    originSelect.addEventListener('change', (ev) => {
      originFilter = ev.detail?.value ?? originSelect.value ?? '';
      applyFilter();
    });
    refreshBtn.addEventListener('click', loadList);

    const card = el(
      'atri-card',
      { attrs: { title: '已安装的面板扩展', 'no-padding': '' } },
      el('div', { style: 'padding: var(--space); border-bottom: 1px solid var(--border);' }, toolbar),
      table,
    );

    const rootWrap = el('div', { style: 'display:grid;gap:var(--space);' }, notice, card, drawer);
    container.append(rootWrap);

    unsub = ctx.panelStream.subscribe('ext.changed', (evt) => {
      // 当管理页自身被重载时外壳会卸载重建；其他扩展变化则即时刷新表格
      if (evt?.ext_id !== ctx.extId) {
        loadList();
      }
    });

    await loadList();

    return () => {
      unsub?.();
      unsub = null;
    };
  },
};
