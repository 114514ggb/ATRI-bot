// M7.2 人设管理页：左侧人设列表（搜索、新建、标记默认），右侧在线代码编辑器（未保存脏状态保护、设默认、保存、删除）
import { ui } from '/static/sdk/index.js';

const { el, toast, confirm, prompt } = ui;

function formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  return `${(n / 1024).toFixed(1)} KB`;
}

export default {
  async mount(container, ctx) {
    let items = [];
    let defaultKey = '';
    let currentKey = '';
    let savedContent = '';
    let dirty = false;
    let searchKw = '';

    const searchInput = el('atri-input', {
      attrs: { placeholder: '搜索人设…' },
    });
    const newBtn = el('atri-button', {
      textContent: '新建',
      attrs: { size: 'sm', variant: 'primary' },
    });
    const reloadBtn = el('atri-button', {
      textContent: '刷新',
      attrs: { size: 'sm' },
    });

    const listEl = el('div', {
      style:
        'display:flex;flex-direction:column;gap:4px;max-height:calc(100vh - 230px);overflow:auto;',
    });

    const leftCard = el(
      'atri-card',
      { attrs: { title: '人设列表' } },
      el('div', { slot: 'actions', style: 'display:flex;gap:6px;' }, reloadBtn, newBtn),
      el('div', { style: 'display:flex;flex-direction:column;gap:10px;' }, searchInput, listEl),
    );

    const titleBadge = el('span', {
      style: 'font-weight:600;font-size:15px;',
      textContent: '未选择人设',
    });
    const dirtyTag = el('span', {
      className: 'ext-badge',
      attrs: { 'data-status': 'unavailable' },
      hidden: true,
      textContent: '未保存修改',
    });
    const defaultTag = el('span', {
      className: 'ext-badge',
      attrs: { 'data-status': 'loaded' },
      hidden: true,
      textContent: '默认人设',
    });

    const setDefaultBtn = el('atri-button', {
      textContent: '设为默认',
      attrs: { size: 'sm' },
      disabled: true,
    });
    const deleteBtn = el('atri-button', {
      textContent: '删除',
      attrs: { size: 'sm', variant: 'danger' },
      disabled: true,
    });
    const saveBtn = el('atri-button', {
      textContent: '保存 (Ctrl+S)',
      attrs: { size: 'sm', variant: 'primary' },
      disabled: true,
    });

    const editor = el('atri-code-editor', {
      attrs: { placeholder: '请从左侧选择或新建一个人设…' },
      style: 'min-height:calc(100vh - 250px);',
      disabled: true,
    });

    const rightCard = el(
      'atri-card',
      {},
      el(
        'atri-toolbar',
        {},
        el('div', { style: 'display:flex;align-items:center;gap:8px;' }, titleBadge, defaultTag, dirtyTag),
        el('div', { slot: 'end', style: 'display:flex;gap:8px;' }, setDefaultBtn, deleteBtn, saveBtn),
      ),
      el('div', { style: 'margin-top:var(--space);' }, editor),
    );

    const updateButtons = () => {
      const hasSel = Boolean(currentKey);
      const isDef = hasSel && currentKey === defaultKey;
      editor.disabled = !hasSel;
      dirtyTag.hidden = !dirty;
      defaultTag.hidden = !isDef;
      saveBtn.disabled = !hasSel || !dirty;
      setDefaultBtn.disabled = !hasSel || isDef;
      deleteBtn.disabled = !hasSel || isDef;
    };

    const confirmDiscardIfDirty = async () => {
      if (!dirty) return true;
      return confirm({
        title: '放弃未保存更改',
        message: `人设「${currentKey}」还有未保存的内容，切换后将丢失，是否继续？`,
        confirmText: '放弃更改',
        danger: true,
      });
    };

    const renderList = () => {
      listEl.replaceChildren();
      const kw = searchKw.trim().toLowerCase();
      const filtered = items.filter((it) => !kw || String(it.key).toLowerCase().includes(kw));
      if (filtered.length === 0) {
        listEl.append(
          el('atri-empty', {
            attrs: { title: items.length ? '无匹配人设' : '暂无人设文件' },
          }),
        );
        return;
      }
      for (const item of filtered) {
        const active = item.key === currentKey;
        const row = el(
          'button',
          {
            type: 'button',
            style: `display:flex;flex-direction:column;align-items:stretch;gap:2px;text-align:left;padding:8px 10px;border-radius:var(--radius);border:1px solid ${
              active ? 'var(--primary)' : 'var(--border)'
            };background:${active ? 'var(--surface-2)' : 'var(--surface)'};cursor:pointer;`,
            on: { click: () => selectPersona(item.key) },
          },
          el(
            'div',
            { style: 'display:flex;align-items:center;justify-content:space-between;gap:6px;' },
            el('span', { style: 'font-weight:500;', textContent: item.key }),
            item.key === defaultKey
              ? el('span', {
                  className: 'ext-badge',
                  attrs: { 'data-status': 'loaded' },
                  textContent: '默认',
                })
              : el('span'),
          ),
          el('div', {
            style: 'font-size:12px;color:var(--muted);',
            textContent: `${formatBytes(item.size)}${item.mtime ? ` · ${item.mtime}` : ''}`,
          }),
        );
        listEl.append(row);
      }
    };

    const selectPersona = async (key, { skipDirtyCheck = false } = {}) => {
      if (!key) return;
      if (key === currentKey && !skipDirtyCheck) return;
      if (!skipDirtyCheck && !(await confirmDiscardIfDirty())) return;
      try {
        const data = await ctx.api.get(`/${encodeURIComponent(key)}`);
        currentKey = data.key;
        savedContent = data.content ?? '';
        editor.value = savedContent;
        dirty = false;
        titleBadge.textContent = currentKey;
        updateButtons();
        renderList();
      } catch (err) {
        toast(err.message || '读取人设失败', { type: 'error' });
      }
    };

    const loadList = async ({ selectFirst = false } = {}) => {
      reloadBtn.loading = true;
      try {
        const data = await ctx.api.get('');
        items = Array.isArray(data?.items) ? data.items : [];
        defaultKey = data?.default || '';
        renderList();
        updateButtons();

        if (selectFirst && !currentKey && items.length > 0) {
          const target = items.find((it) => it.key === defaultKey) || items[0];
          await selectPersona(target.key, { skipDirtyCheck: true });
        }
      } catch (err) {
        toast(err.message || '加载人设列表失败', { type: 'error' });
      } finally {
        reloadBtn.loading = false;
      }
    };

    const doSave = async () => {
      if (!currentKey || !dirty) return;
      saveBtn.loading = true;
      try {
        const content = editor.value ?? '';
        await ctx.api.put(`/${encodeURIComponent(currentKey)}`, { content });
        savedContent = content;
        dirty = false;
        updateButtons();
        toast(`已保存「${currentKey}」`, { type: 'success' });
        await loadList();
      } catch (err) {
        toast(err.message || '保存失败', { type: 'error' });
      } finally {
        saveBtn.loading = false;
      }
    };

    editor.addEventListener('input', () => {
      if (!currentKey) return;
      dirty = (editor.value ?? '') !== savedContent;
      updateButtons();
    });

    const onKeyDown = (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
        if (currentKey) {
          ev.preventDefault();
          doSave();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);

    saveBtn.addEventListener('click', doSave);
    reloadBtn.addEventListener('click', () => loadList());
    searchInput.addEventListener('input', (ev) => {
      searchKw = ev.detail?.value ?? searchInput.value ?? '';
      renderList();
    });

    newBtn.addEventListener('click', async () => {
      if (!(await confirmDiscardIfDirty())) return;
      const name = await prompt({
        title: '新建人设',
        message: '请输入新人设名称（对应 <名称>.txt，支持中英文、数字、-_.）：',
        placeholder: '例如 ATRI_custom',
        required: true,
        validate: (v) =>
          /^[\w\u4e00-\u9fff\-. ]+$/.test(v.trim()) && !v.trim().startsWith('.')
            ? ''
            : '名称仅允许中文、字母、数字、-_. 和空格，且不能以 . 开头',
      });
      if (!name) return;
      const clean = name.trim();
      try {
        await ctx.api.post('', { key: clean, content: '' });
        toast(`已创建人设「${clean}」`, { type: 'success' });
        await loadList();
        await selectPersona(clean, { skipDirtyCheck: true });
      } catch (err) {
        toast(err.message || '创建失败', { type: 'error' });
      }
    });

    setDefaultBtn.addEventListener('click', async () => {
      if (!currentKey || currentKey === defaultKey) return;
      setDefaultBtn.loading = true;
      try {
        const res = await ctx.api.post('/default', { key: currentKey });
        defaultKey = res?.default || currentKey;
        toast(`已将「${currentKey}」设为默认人设`, { type: 'success' });
        updateButtons();
        renderList();
      } catch (err) {
        toast(err.message || '切换默认人设失败', { type: 'error' });
      } finally {
        setDefaultBtn.loading = false;
      }
    });

    deleteBtn.addEventListener('click', async () => {
      if (!currentKey) return;
      const okDel = await confirm({
        title: '删除人设',
        message: `确定删除人设「${currentKey}」吗？（删除前会自动备份为 .txt.bak）`,
        confirmText: '确认删除',
        danger: true,
      });
      if (!okDel) return;
      deleteBtn.loading = true;
      try {
        const deleting = currentKey;
        await ctx.api.delete(`/${encodeURIComponent(deleting)}`);
        toast(`已删除「${deleting}」`, { type: 'success' });
        currentKey = '';
        savedContent = '';
        editor.value = '';
        dirty = false;
        titleBadge.textContent = '未选择人设';
        await loadList({ selectFirst: true });
        updateButtons();
      } catch (err) {
        toast(err.message || '删除失败', { type: 'error' });
      } finally {
        deleteBtn.loading = false;
      }
    });

    const layout = el(
      'div',
      {
        style: 'display:grid;grid-template-columns:280px minmax(0, 1fr);gap:var(--space);align-items:start;',
      },
      leftCard,
      rightCard,
    );
    container.append(layout);

    await loadList({ selectFirst: true });

    return () => {
      window.removeEventListener('keydown', onKeyDown);
    };
  },
};
