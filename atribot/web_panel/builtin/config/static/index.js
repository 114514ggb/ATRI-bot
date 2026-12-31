// M7.6b 系统配置页：由后端 ConfigSchema 生成 JSON Schema，按分节使用 atri-form 渲染；同时支持原始 JSON 模式与一键回滚 .bak
import { ui } from '/static/sdk/index.js';

const { el, toast, confirm, deepClone } = ui;

export default {
  async mount(container, ctx) {
    let sections = [];
    let activeSectionId = '';
    let activeMode = 'form'; // 'form' | 'json'
    let fullData = {};
    let baselineData = {};
    let configMeta = { path: '', masked: false, has_backup: false, valid: true };
    const formsBySection = new Map();

    const pathHint = el('span', { style: 'font-size:12px;color:var(--muted);' });
    const dirtyBadge = el('span', {
      className: 'ext-badge',
      attrs: { 'data-status': 'unavailable' },
      hidden: true,
      textContent: '有未保存更改',
    });

    const modeTabs = el('atri-tabs', {
      tabs: [
        { value: 'form', label: '结构化表单' },
        { value: 'json', label: '原始 JSON' },
      ],
      value: 'form',
    });

    const reloadBtn = el('atri-button', { textContent: '重新读取', attrs: { size: 'sm' } });
    const rollbackBtn = el('atri-button', {
      textContent: '回滚 .bak',
      attrs: { size: 'sm' },
      disabled: true,
    });
    const resetBtn = el('atri-button', {
      textContent: '还原更改',
      attrs: { size: 'sm' },
      disabled: true,
    });
    const saveBtn = el('atri-button', {
      textContent: '保存配置 (Ctrl+S)',
      attrs: { size: 'sm', variant: 'primary' },
      disabled: true,
    });

    const sectionListEl = el('div', {
      style: 'display:flex;flex-direction:column;gap:4px;',
    });
    const sectionHeaderTitle = el('div', { style: 'font-weight:600;font-size:15px;' });
    const sectionHeaderDesc = el('div', { style: 'font-size:12px;color:var(--muted);margin-top:2px;' });
    const formMount = el('div', { style: 'margin-top:var(--space);' });

    const rawEditor = el('atri-json-editor', {
      attrs: { rows: 28, label: 'config.json 完整内容（__KEEP__ 哨兵保存时自动还原真实密钥）' },
    });
    const formatJsonBtn = el('atri-button', {
      textContent: '格式化 JSON',
      attrs: { size: 'sm' },
      on: { click: () => rawEditor.format() },
    });
    const jsonPane = el(
      'div',
      { hidden: true, style: 'display:flex;flex-direction:column;gap:10px;' },
      el('div', { style: 'display:flex;justify-content:flex-end;' }, formatJsonBtn),
      rawEditor,
    );

    const formPane = el(
      'div',
      {
        style: 'display:grid;grid-template-columns:220px minmax(0, 1fr);gap:var(--space);align-items:start;',
      },
      el('atri-card', { attrs: { title: '配置分组' } }, sectionListEl),
      el('atri-card', {}, el('div', {}, sectionHeaderTitle, sectionHeaderDesc), formMount),
    );

    const extractSectionValue = (sec, sourceObj) => {
      if (sec.mode === 'root_fields') {
        const sub = {};
        for (const key of Object.keys(sec.schema?.properties || {})) {
          if (sourceObj[key] !== undefined) sub[key] = deepClone(sourceObj[key]);
        }
        return sub;
      }
      return deepClone(sourceObj[sec.id] ?? {});
    };

    const mergeSectionValueIntoFull = (sec, secVal) => {
      if (!secVal || typeof secVal !== 'object') return;
      if (sec.mode === 'root_fields') {
        for (const key of Object.keys(sec.schema?.properties || {})) {
          fullData[key] = deepClone(secVal[key]);
        }
      } else {
        fullData[sec.id] = deepClone(secVal);
      }
    };

    const computeDirty = () => {
      if (activeMode === 'json') {
        if (!rawEditor.isValidJson) return true;
        return JSON.stringify(rawEditor.parsedValue) !== JSON.stringify(baselineData);
      }
      return JSON.stringify(fullData) !== JSON.stringify(baselineData);
    };

    const updateToolbarState = () => {
      const isDirty = computeDirty();
      dirtyBadge.hidden = !isDirty;
      resetBtn.disabled = !isDirty;
      saveBtn.disabled = !isDirty || (activeMode === 'json' && !rawEditor.isValidJson);
      rollbackBtn.disabled = !configMeta.has_backup;
      pathHint.textContent = `${configMeta.path || 'config.json'}${configMeta.masked ? ' · 密钥已打码保护' : ''}`;
      renderSectionNav();
    };

    const isSectionDirty = (sec) => {
      const cur = extractSectionValue(sec, fullData);
      const base = extractSectionValue(sec, baselineData);
      return JSON.stringify(cur) !== JSON.stringify(base);
    };

    const renderSectionNav = () => {
      sectionListEl.replaceChildren();
      for (const sec of sections) {
        const active = sec.id === activeSectionId;
        const secDirty = isSectionDirty(sec);
        const btn = el(
          'button',
          {
            type: 'button',
            style: `display:flex;align-items:center;justify-content:space-between;gap:6px;text-align:left;padding:8px 10px;border-radius:var(--radius);border:1px solid ${
              active ? 'var(--primary)' : 'var(--border)'
            };background:${active ? 'var(--surface-2)' : 'var(--surface)'};color:var(--text);cursor:pointer;font:inherit;`,
            on: { click: () => selectSection(sec.id) },
          },
          el('span', { style: active ? 'font-weight:600;' : '', textContent: sec.title }),
          secDirty
            ? el('span', {
                className: 'ext-badge',
                attrs: { 'data-status': 'unavailable' },
                textContent: '已改',
              })
            : el('span'),
        );
        sectionListEl.append(btn);
      }
    };

    const ensureSectionForm = (sec) => {
      let form = formsBySection.get(sec.id);
      if (!form) {
        form = el('atri-form', {
          schema: sec.schema,
          value: extractSectionValue(sec, fullData),
        });
        form.addEventListener('change', (ev) => {
          mergeSectionValueIntoFull(sec, ev.detail?.value ?? form.value);
          updateToolbarState();
        });
        formsBySection.set(sec.id, form);
      }
      return form;
    };

    const selectSection = (secId) => {
      const sec = sections.find((s) => s.id === secId) || sections[0];
      if (!sec) return;
      activeSectionId = sec.id;
      sectionHeaderTitle.textContent = sec.title;
      sectionHeaderDesc.textContent = sec.description || '';
      formMount.replaceChildren(ensureSectionForm(sec));
      renderSectionNav();
    };

    const rebuildAllFormsFromFullData = () => {
      formsBySection.clear();
      if (sections.length > 0) {
        selectSection(activeSectionId || sections[0].id);
      }
    };

    const loadAll = async () => {
      reloadBtn.loading = true;
      try {
        const [schemaBundle, cfgResp] = await Promise.all([
          ctx.api.get('/schema'),
          ctx.api.get('/'),
        ]);
        sections = Array.isArray(schemaBundle?.sections) ? schemaBundle.sections : [];
        configMeta = {
          path: cfgResp?.path || '',
          masked: Boolean(cfgResp?.masked),
          has_backup: Boolean(cfgResp?.has_backup),
          valid: Boolean(cfgResp?.valid),
        };
        fullData = deepClone(cfgResp?.data || {});
        baselineData = deepClone(fullData);
        rawEditor.value = cfgResp?.content || JSON.stringify(fullData, null, 4);

        if (!configMeta.valid) {
          modeTabs.value = 'json';
          switchMode('json');
          toast('当前磁盘配置文件 JSON 无法解析，已自动切到原始 JSON 修复模式', { type: 'warning' });
        } else {
          rebuildAllFormsFromFullData();
        }
        updateToolbarState();
      } catch (err) {
        toast(err.message || '加载系统配置失败', { type: 'error' });
      } finally {
        reloadBtn.loading = false;
      }
    };

    const switchMode = (nextMode) => {
      if (nextMode === activeMode) return;
      if (nextMode === 'json') {
        rawEditor.value = JSON.stringify(fullData, null, 4);
      } else {
        if (!rawEditor.isValidJson) {
          toast('当前 JSON 存在语法错误，请先修正后再切回表单模式', { type: 'error' });
          modeTabs.value = 'json';
          return;
        }
        fullData = deepClone(rawEditor.parsedValue || {});
        rebuildAllFormsFromFullData();
      }
      activeMode = nextMode;
      formPane.hidden = activeMode !== 'form';
      jsonPane.hidden = activeMode !== 'json';
      updateToolbarState();
    };

    modeTabs.addEventListener('change', (ev) => {
      switchMode(ev.detail?.value || modeTabs.value);
    });

    rawEditor.addEventListener('input', () => updateToolbarState());
    rawEditor.addEventListener('change', () => updateToolbarState());

    resetBtn.addEventListener('click', () => {
      fullData = deepClone(baselineData);
      rawEditor.value = JSON.stringify(fullData, null, 4);
      rebuildAllFormsFromFullData();
      updateToolbarState();
      toast('已还原全部未保存更改', { type: 'info' });
    });

    reloadBtn.addEventListener('click', async () => {
      if (computeDirty()) {
        const okDiscard = await confirm({
          title: '重新读取配置',
          message: '当前有未保存的配置修改，重新读取将丢失这些更改，是否继续？',
          confirmText: '重新读取',
          danger: true,
        });
        if (!okDiscard) return;
      }
      await loadAll();
    });

    const doSave = async () => {
      if (!computeDirty()) return;
      if (activeMode === 'form') {
        for (const sec of sections) {
          const form = formsBySection.get(sec.id);
          if (form && !form.validate()) {
            selectSection(sec.id);
            toast(`分组「${sec.title}」中存在校验未通过的字段，请检查`, { type: 'error' });
            return;
          }
        }
      } else if (!rawEditor.isValidJson) {
        toast('JSON 语法不正确，无法保存', { type: 'error' });
        return;
      }

      saveBtn.loading = true;
      try {
        const payload =
          activeMode === 'json' ? { content: rawEditor.value } : { data: fullData };
        const res = await ctx.api.put('/', payload);
        const reloaded = Array.isArray(res?.hot_reloaded) ? res.hot_reloaded : [];
        const suffix = reloaded.length
          ? `（已热重载：${reloaded.join(', ')}）`
          : '（部分底层连接配置需重启 Bot 生效）';
        toast(`系统配置已保存并备份 .bak ${suffix}`, { type: 'success' });
        await loadAll();
      } catch (err) {
        toast(err.message || '保存系统配置失败', { type: 'error' });
      } finally {
        saveBtn.loading = false;
      }
    };

    saveBtn.addEventListener('click', doSave);

    rollbackBtn.addEventListener('click', async () => {
      const okRb = await confirm({
        title: '回滚到上一版备份 (.bak)',
        message: '将使用 config.json.bak 替换当前配置（当前内容也会交换进 .bak，可再次回滚撤销），确定继续？',
        confirmText: '确认回滚',
        danger: true,
      });
      if (!okRb) return;
      rollbackBtn.loading = true;
      try {
        const res = await ctx.api.post('/rollback');
        const reloaded = Array.isArray(res?.hot_reloaded) ? res.hot_reloaded : [];
        toast(
          `已回滚到备份配置${reloaded.length ? `（已热重载：${reloaded.join(', ')}）` : ''}`,
          { type: 'success' },
        );
        await loadAll();
      } catch (err) {
        toast(err.message || '回滚失败', { type: 'error' });
      } finally {
        rollbackBtn.loading = false;
      }
    });

    const onKeyDown = (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
        ev.preventDefault();
        doSave();
      }
    };
    window.addEventListener('keydown', onKeyDown);

    const topCard = el(
      'atri-card',
      {},
      el(
        'atri-toolbar',
        {},
        el('div', { style: 'display:flex;align-items:center;gap:12px;flex-wrap:wrap;' }, modeTabs, pathHint, dirtyBadge),
        el('div', { slot: 'end', style: 'display:flex;gap:8px;flex-wrap:wrap;' }, reloadBtn, rollbackBtn, resetBtn, saveBtn),
      ),
    );

    const wrapper = el(
      'div',
      { style: 'display:flex;flex-direction:column;gap:var(--space);' },
      topCard,
      formPane,
      jsonPane,
    );
    container.append(wrapper);

    await loadAll();

    return () => {
      window.removeEventListener('keydown', onKeyDown);
    };
  },
};
