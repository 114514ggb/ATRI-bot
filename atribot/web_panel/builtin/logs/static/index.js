// M7.5 日志页面：使用 atri-tabs 提供「实时日志流」与「历史日志查询」（支持日志文件选择、级别/关键字检索与向前翻阅更早日志）
import { ui } from '/static/sdk/index.js';

const { el, toast } = ui;

function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

export default {
  async mount(container, ctx) {
    let olderCursor = '';
    let loadedItems = [];

    // Tab 1: 实时流
    const liveLogView = el('atri-log-view', {
      attrs: { topic: 'logs', 'max-lines': '5000' },
    });
    const livePane = el(
      'div',
      {
        dataset: { tab: 'live', label: '实时日志流' },
        style: 'display:flex;flex-direction:column;min-height:0;',
      },
      liveLogView,
    );

    // Tab 2: 历史文件检索
    const fileSelect = el('atri-select', {
      style: 'min-width:240px;',
    });
    fileSelect.options = [{ value: '@memory', label: '内存最近缓冲 (@memory)' }];
    fileSelect.value = '@memory';

    const levelSelect = el('atri-select', {
      attrs: { placeholder: '全部级别' },
      style: 'width:130px;',
    });
    levelSelect.options = [
      { value: 'INFO', label: 'INFO+' },
      { value: 'WARNING', label: 'WARNING+' },
      { value: 'ERROR', label: 'ERROR+' },
    ];

    const searchInput = el('atri-input', {
      attrs: { placeholder: '服务端检索关键字…' },
      style: 'min-width:200px;',
    });

    const queryBtn = el('atri-button', {
      textContent: '查询最新',
      attrs: { size: 'sm', variant: 'primary' },
    });

    const olderBtn = el('atri-button', {
      textContent: '加载更早日志',
      attrs: { size: 'sm' },
      disabled: true,
    });

    const refreshFilesBtn = el('atri-button', {
      textContent: '刷新文件',
      attrs: { size: 'sm' },
    });

    const historyLogView = el('atri-log-view', {
      attrs: { 'max-lines': '10000' },
    });

    const historyToolbar = el(
      'atri-toolbar',
      {},
      fileSelect,
      levelSelect,
      searchInput,
      queryBtn,
      olderBtn,
      el('div', { slot: 'end' }, refreshFilesBtn),
    );

    const historyPane = el(
      'div',
      {
        dataset: { tab: 'history', label: '历史日志查询' },
        hidden: true,
        style: 'display:flex;flex-direction:column;gap:var(--space);min-height:0;',
      },
      historyToolbar,
      historyLogView,
    );

    const tabs = el(
      'atri-tabs',
      { className: 'atri-logs-page', attrs: { value: 'live' } },
      livePane,
      historyPane,
    );

    const loadFiles = async () => {
      refreshFilesBtn.loading = true;
      try {
        const data = await ctx.api.get('/files');
        const files = Array.isArray(data?.items) ? data.items : [];
        const opts = [{ value: '@memory', label: '内存最近缓冲 (@memory)' }];
        for (const f of files) {
          const tag = f.is_current ? ' [当前]' : '';
          opts.push({
            value: f.name,
            label: `${f.name}${tag} (${formatBytes(f.size)})`,
          });
        }
        const prev = fileSelect.value;
        fileSelect.options = opts;
        if (opts.some((o) => o.value === prev)) {
          fileSelect.value = prev;
        } else if (files.length > 0) {
          fileSelect.value = files[0].name;
        } else {
          fileSelect.value = '@memory';
        }
      } catch (err) {
        toast(err.message || '读取日志文件列表失败', { type: 'error' });
      } finally {
        refreshFilesBtn.loading = false;
      }
    };

    const loadHistory = async ({ prependOlder = false } = {}) => {
      const targetBtn = prependOlder ? olderBtn : queryBtn;
      targetBtn.loading = true;
      try {
        const qs = new URLSearchParams({ limit: '300' });
        const file = (fileSelect.value || '@memory').trim();
        qs.set('file', file);
        const lv = (levelSelect.value || '').trim();
        if (lv) qs.set('level', lv);
        const kw = (searchInput.value || '').trim();
        if (kw) qs.set('search', kw);
        if (prependOlder && olderCursor) qs.set('cursor', olderCursor);

        const res = await ctx.api.getPage(`/history?${qs.toString()}`);
        const batch = Array.isArray(res?.data) ? res.data : [];
        olderCursor = res?.meta?.page?.next_cursor || '';
        olderBtn.disabled = !olderCursor;

        if (prependOlder) {
          loadedItems = [...batch, ...loadedItems];
        } else {
          loadedItems = batch;
        }
        historyLogView.setEntries(loadedItems);
      } catch (err) {
        toast(err.message || '查询历史日志失败', { type: 'error' });
      } finally {
        targetBtn.loading = false;
      }
    };

    queryBtn.addEventListener('click', () => loadHistory({ prependOlder: false }));
    olderBtn.addEventListener('click', () => loadHistory({ prependOlder: true }));
    fileSelect.addEventListener('change', () => loadHistory({ prependOlder: false }));
    levelSelect.addEventListener('change', () => loadHistory({ prependOlder: false }));
    refreshFilesBtn.addEventListener('click', loadFiles);

    tabs.addEventListener('change', async (ev) => {
      if (ev.detail?.value === 'history' && loadedItems.length === 0) {
        await loadFiles();
        await loadHistory({ prependOlder: false });
      }
    });

    container.append(tabs);
  },
};
