// M7.9b 函数工具页：工具清单表格 + atri-form 自动生成测试调用抽屉 + 工具预设（default / deferred / MCP 服务引用）可视化编辑器
import { ui } from '/static/sdk/index.js';

const { el, toast, confirm, prompt, deepClone } = ui;

function normalizePresetEntry(raw) {
  // 返回 { unlimited: bool, defaultTools: string[], defaultMcp: string[], deferredTools: string[], deferredMcp: string[], listOnly: bool }
  if (raw === null) {
    return { unlimited: true, listOnly: false, defaultTools: [], defaultMcp: [], deferredTools: [], deferredMcp: [] };
  }
  const parseArr = (arr) => {
    const tools = [];
    const mcp = [];
    for (const item of Array.isArray(arr) ? arr : []) {
      if (typeof item === 'string') tools.push(item);
      else if (item && typeof item === 'object' && Array.isArray(item.mcp)) {
        for (const s of item.mcp) if (typeof s === 'string' && s.trim()) mcp.push(s.trim());
      }
    }
    return [tools, mcp];
  };

  if (Array.isArray(raw)) {
    const [dt, dm] = parseArr(raw);
    return { unlimited: false, listOnly: true, defaultTools: dt, defaultMcp: dm, deferredTools: [], deferredMcp: [] };
  }
  const obj = raw && typeof raw === 'object' ? raw : {};
  const [dt, dm] = parseArr(obj.default);
  const [ft, fm] = parseArr(obj.deferred);
  return { unlimited: false, listOnly: false, defaultTools: dt, defaultMcp: dm, deferredTools: ft, deferredMcp: fm };
}

function serializePresetEntry(state) {
  if (state.unlimited) return null;
  const buildArr = (tools, mcp) => {
    const out = [...new Set(tools)];
    out.push({ mcp: [...new Set(mcp)] });
    return out;
  };
  const defArr = buildArr(state.defaultTools, state.defaultMcp);
  const hasDef = state.deferredTools.length > 0 || state.deferredMcp.length > 0;
  if (state.listOnly && !hasDef) {
    return defArr;
  }
  return {
    default: defArr,
    deferred: buildArr(state.deferredTools, state.deferredMcp),
  };
}

export default {
  async mount(container, ctx) {
    let allTools = [];
    let runtimeAvailable = false;
    let searchKw = '';
    let sourceFilter = '';

    // -------- Tab 1: 工具清单与测试调用 --------
    const searchInput = el('atri-input', {
      attrs: { placeholder: '搜索工具名称或描述…' },
      style: 'min-width:240px;',
    });
    const sourceSelect = el('atri-select', {
      options: [
        { value: '', label: '全部来源' },
        { value: 'local', label: '本地工具 (Local)' },
        { value: 'mcp', label: 'MCP 远程工具' },
      ],
      value: '',
      style: 'min-width:160px;',
    });
    const reloadToolsBtn = el('atri-button', {
      textContent: '热重载本地工具',
      attrs: { size: 'sm' },
    });
    const refreshListBtn = el('atri-button', {
      textContent: '刷新列表',
      attrs: { size: 'sm', variant: 'primary' },
    });

    const summaryBar = el('div', { style: 'font-size:12px;color:var(--muted);' });

    // 测试抽屉
    const testDrawer = el('atri-drawer', {
      attrs: { title: '工具测试调用', width: '560px' },
    });
    const testBody = el('div', { style: 'display:flex;flex-direction:column;gap:14px;' });
    const runTestBtn = el('atri-button', {
      textContent: '执行调用',
      attrs: { variant: 'primary' },
    });
    const closeTestBtn = el('atri-button', {
      textContent: '关闭',
      on: { click: () => testDrawer.close() },
    });
    testDrawer.append(
      testBody,
      el('div', { slot: 'footer', style: 'display:flex;justify-content:flex-end;gap:8px;' }, closeTestBtn, runTestBtn),
    );

    let activeTestTool = null;
    let activeTestForm = null;
    let activeTestJsonEditor = null;
    let testResultPre = null;

    const openTestDrawer = (tool) => {
      activeTestTool = tool;
      testDrawer.title = `测试调用：${tool.name}`;
      testBody.replaceChildren();

      const descEl = el('div', {
        style: 'font-size:12px;color:var(--muted);line-height:1.5;white-space:pre-wrap;',
        textContent: tool.description || '无工具描述',
      });
      testBody.append(descEl);

      const schema = tool.parameters && typeof tool.parameters === 'object'
        ? tool.parameters
        : { type: 'object', properties: {} };
      const hasProps = schema.properties && Object.keys(schema.properties).length > 0;

      activeTestForm = null;
      activeTestJsonEditor = null;

      if (hasProps) {
        activeTestForm = el('atri-form', { schema });
        testBody.append(
          el('div', { style: 'font-weight:600;font-size:13px;', textContent: '参数表单（由工具 JSON Schema 自动生成）' }),
          activeTestForm,
        );
      } else {
        activeTestJsonEditor = el('atri-json-editor', {
          value: '{}',
          attrs: { rows: 6, label: '调用参数 (JSON)' },
        });
        testBody.append(activeTestJsonEditor);
      }

      testResultPre = el('pre', {
        style:
          'margin:0;padding:10px;border-radius:var(--radius);border:1px solid var(--border);background:var(--surface-2);font-size:12px;max-height:280px;overflow:auto;white-space:pre-wrap;word-break:break-word;',
        textContent: '点击下方「执行调用」查看返回结果…',
      });
      testBody.append(el('div', { style: 'font-weight:600;font-size:13px;', textContent: '执行输出' }), testResultPre);
      testDrawer.show();
    };

    runTestBtn.addEventListener('click', async () => {
      if (!activeTestTool) return;
      let args = {};
      if (activeTestForm) {
        if (!activeTestForm.validate()) {
          toast('请检查参数表单中标红的必填或格式错误项', { type: 'error' });
          return;
        }
        args = deepClone(activeTestForm.value || {});
        // 清理非必填的空串/null，避免传给不接受空串的工具
        const reqSet = new Set(activeTestTool.parameters?.required || []);
        for (const [k, v] of Object.entries(args)) {
          if (!reqSet.has(k) && (v === null || v === undefined || v === '')) {
            delete args[k];
          }
        }
      } else if (activeTestJsonEditor) {
        if (!activeTestJsonEditor.isValidJson) {
          toast('参数 JSON 语法错误', { type: 'error' });
          return;
        }
        args = activeTestJsonEditor.parsedValue || {};
      }

      runTestBtn.loading = true;
      testResultPre.textContent = '正在执行（最长等待 60s）…';
      try {
        const res = await ctx.api.post('/test', { name: activeTestTool.name, arguments: args });
        const header = res.ok ? `✓ 成功 (${res.duration_ms} ms)` : `✗ 失败 (${res.duration_ms} ms)`;
        const payload = res.ok
          ? typeof res.result === 'string'
            ? res.result
            : JSON.stringify(res.result, null, 2)
          : res.error;
        testResultPre.textContent = `${header}\n\n${payload ?? 'null'}`;
      } catch (err) {
        testResultPre.textContent = `请求错误：${err.message || err}`;
      } finally {
        runTestBtn.loading = false;
      }
    });

    const table = el('atri-table', {
      columns: [
        {
          key: 'name',
          title: '工具名',
          width: '200px',
          sortable: true,
          render: (v, row) =>
            el(
              'div',
              { style: 'display:flex;flex-direction:column;gap:2px;' },
              el('code', { style: 'font-weight:600;', textContent: String(v || '') }),
              row.chat_scope
                ? el('span', { style: 'font-size:11px;color:var(--muted);', textContent: `仅限: ${row.chat_scope}` })
                : null,
            ),
        },
        {
          key: 'source',
          title: '来源',
          width: '140px',
          render: (v, row) =>
            el('span', {
              className: 'ext-badge',
              attrs: { 'data-status': v === 'mcp' ? 'unavailable' : 'loaded' },
              textContent: v === 'mcp' ? `MCP · ${row.mcp_server || ''}` : '本地工具',
            }),
        },
        {
          key: 'active',
          title: '状态与特性',
          width: '150px',
          render: (v, row) => {
            const wrap = el('div', { style: 'display:flex;flex-wrap:wrap;gap:4px;' });
            wrap.append(
              el('span', {
                className: 'ext-badge',
                attrs: { 'data-status': v ? 'loaded' : 'disabled' },
                textContent: v ? '启用' : '未启用',
              }),
            );
            if (row.concurrent) wrap.append(el('span', { className: 'atri-tag-chip', textContent: '并发' }));
            if (row.background) wrap.append(el('span', { className: 'atri-tag-chip', textContent: '后台' }));
            return wrap;
          },
        },
        {
          key: 'description',
          title: '功能说明',
          render: (v) =>
            el('div', {
              style: 'font-size:12px;max-width:480px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;',
              textContent: String(v || '').trim() || '—',
            }),
        },
        {
          key: 'presets',
          title: '所属预设',
          width: '180px',
          render: (v) => {
            const entries = Object.entries(v || {});
            if (!entries.length) return el('span', { style: 'color:var(--muted);font-size:12px;', textContent: '—' });
            return el(
              'div',
              { style: 'display:flex;flex-wrap:wrap;gap:4px;' },
              ...entries.map(([pName, grp]) =>
                el('span', {
                  className: 'atri-tag-chip',
                  textContent: grp === 'deferred' ? `${pName} (待发现)` : pName,
                }),
              ),
            );
          },
        },
        {
          key: 'actions',
          title: '操作',
          width: '100px',
          align: 'right',
          render: (_v, row) =>
            el('atri-button', {
              textContent: row.testable ? '测试' : '需会话',
              attrs: {
                size: 'sm',
                ...(row.testable ? { variant: 'primary' } : {}),
                ...(row.testable_reason ? { title: row.testable_reason } : {}),
              },
              disabled: !row.testable,
              on: { click: () => openTestDrawer(row) },
            }),
        },
      ],
    });

    const applyFilter = () => {
      const kw = searchKw.trim().toLowerCase();
      const filtered = allTools.filter((t) => {
        if (sourceFilter && t.source !== sourceFilter) return false;
        if (kw && !t.name.toLowerCase().includes(kw) && !String(t.description || '').toLowerCase().includes(kw)) {
          return false;
        }
        return true;
      });
      table.rows = filtered;
      summaryBar.textContent = runtimeAvailable
        ? `共 ${allTools.length} 个已注册工具，当前筛选显示 ${filtered.length} 个`
        : 'ToolCalls 服务未在当前进程启动（独立开发模式），以下列表为空；仍可在「工具预设」页编辑配置文件预设。';
    };

    const loadTools = async () => {
      refreshListBtn.loading = true;
      table.loading = true;
      try {
        const resp = await ctx.api.get('/');
        runtimeAvailable = Boolean(resp?.available);
        allTools = Array.isArray(resp?.tools) ? resp.tools : [];
        applyFilter();
      } catch (err) {
        toast(err.message || '加载工具列表失败', { type: 'error' });
      } finally {
        refreshListBtn.loading = false;
        table.loading = false;
      }
    };

    searchInput.addEventListener('input', (ev) => {
      searchKw = ev.detail?.value ?? searchInput.value ?? '';
      applyFilter();
    });
    sourceSelect.addEventListener('change', (ev) => {
      sourceFilter = ev.detail?.value ?? sourceSelect.value ?? '';
      applyFilter();
    });
    refreshListBtn.addEventListener('click', loadTools);
    reloadToolsBtn.addEventListener('click', async () => {
      reloadToolsBtn.loading = true;
      try {
        const res = await ctx.api.post('/refresh');
        const cnt = (res?.changed_tools || []).length;
        toast(`本地工具已重载（变更 ${cnt} 项）`, { type: 'success' });
        await loadTools();
      } catch (err) {
        toast(err.message || '重载失败', { type: 'error' });
      } finally {
        reloadToolsBtn.loading = false;
      }
    });

    const listPane = el(
      'div',
      { dataset: { tab: 'list' }, style: 'display:flex;flex-direction:column;gap:var(--space);margin-top:var(--space);' },
      el(
        'atri-card',
        {},
        el(
          'atri-toolbar',
          {},
          el('div', { style: 'display:flex;gap:10px;align-items:center;flex-wrap:wrap;' }, searchInput, sourceSelect, summaryBar),
          el('div', { slot: 'end', style: 'display:flex;gap:8px;' }, reloadToolsBtn, refreshListBtn),
        ),
        el('div', { style: 'margin-top:var(--space);' }, table),
      ),
    );

    // -------- Tab 2: 工具预设可视化编辑 --------
    let presetsObj = {};
    let baselinePresets = {};
    let knownLocalTools = [];
    let knownMcpServers = [];
    let selectedPresetName = '';

    const presetListEl = el('div', { style: 'display:flex;flex-direction:column;gap:6px;' });
    const presetDetailEl = el('div', {});
    const addPresetBtn = el('atri-button', { textContent: '新建预设', attrs: { size: 'sm' } });
    const savePresetsBtn = el('atri-button', {
      textContent: '保存全部预设',
      attrs: { size: 'sm', variant: 'primary' },
      disabled: true,
    });
    const reloadPresetsBtn = el('atri-button', { textContent: '重新读取', attrs: { size: 'sm' } });

    const updatePresetsDirty = () => {
      const dirty = JSON.stringify(presetsObj) !== JSON.stringify(baselinePresets);
      savePresetsBtn.disabled = !dirty;
    };

    const renderPresetSidebar = () => {
      presetListEl.replaceChildren();
      const names = Object.keys(presetsObj);
      if (!names.length) {
        presetListEl.append(el('atri-empty', { attrs: { title: '暂无预设' } }));
        return;
      }
      if (!selectedPresetName || !(selectedPresetName in presetsObj)) {
        selectedPresetName = names[0];
      }
      for (const name of names) {
        const active = name === selectedPresetName;
        const st = normalizePresetEntry(presetsObj[name]);
        const subText = st.unlimited
          ? '不限制（全部工具）'
          : `默认 ${st.defaultTools.length} · 待发现 ${st.deferredTools.length}`;
        presetListEl.append(
          el(
            'button',
            {
              type: 'button',
              style: `display:flex;flex-direction:column;gap:2px;text-align:left;padding:8px 10px;border-radius:var(--radius);border:1px solid ${
                active ? 'var(--primary)' : 'var(--border)'
              };background:${active ? 'var(--surface-2)' : 'var(--surface)'};color:var(--text);cursor:pointer;font:inherit;`,
              on: {
                click: () => {
                  selectedPresetName = name;
                  renderPresetSidebar();
                  renderPresetDetail();
                },
              },
            },
            el('span', { style: 'font-weight:600;', textContent: name }),
            el('span', { style: 'font-size:12px;color:var(--muted);', textContent: subText }),
          ),
        );
      }
    };

    const renderPresetDetail = () => {
      presetDetailEl.replaceChildren();
      if (!selectedPresetName || !(selectedPresetName in presetsObj)) {
        presetDetailEl.append(el('atri-card', {}, el('atri-empty', { attrs: { title: '请选择一个预设' } })));
        return;
      }

      const st = normalizePresetEntry(presetsObj[selectedPresetName]);
      const allKnownTools = [
        ...new Set([
          ...knownLocalTools,
          ...allTools.filter((t) => t.source === 'local').map((t) => t.name),
          ...st.defaultTools,
          ...st.deferredTools,
        ]),
      ].sort();
      const allMcp = [...new Set([...knownMcpServers, ...st.defaultMcp, ...st.deferredMcp])].sort();

      const commitState = () => {
        // 自动配对 tool_search：有 deferred 内容时自动把 tool_search 放入 default；无 deferred 时移除多余的 tool_search
        const hasDeferred = st.deferredTools.length > 0 || st.deferredMcp.length > 0;
        if (hasDeferred && !st.defaultTools.includes('tool_search')) {
          st.defaultTools.push('tool_search');
        } else if (!hasDeferred && st.defaultTools.includes('tool_search')) {
          st.defaultTools = st.defaultTools.filter((x) => x !== 'tool_search');
        }
        presetsObj[selectedPresetName] = serializePresetEntry(st);
        renderPresetSidebar();
        renderPresetDetail();
        updatePresetsDirty();
      };

      const unlimitedSwitch = el('atri-switch', {
        checked: st.unlimited,
        attrs: { label: '不限制工具（null = 允许使用全部已激活工具）' },
      });
      unlimitedSwitch.addEventListener('change', (ev) => {
        st.unlimited = Boolean(ev.detail?.checked ?? unlimitedSwitch.checked);
        commitState();
      });

      const delPresetBtn = el('atri-button', {
        textContent: '删除该预设',
        attrs: { size: 'sm', variant: 'danger' },
        on: {
          click: async () => {
            const okDel = await confirm({
              title: '删除工具预设',
              message: `确定删除预设「${selectedPresetName}」吗？`,
              confirmText: '删除',
              danger: true,
            });
            if (!okDel) return;
            delete presetsObj[selectedPresetName];
            selectedPresetName = Object.keys(presetsObj)[0] || '';
            renderPresetSidebar();
            renderPresetDetail();
            updatePresetsDirty();
          },
        },
      });

      const bodyItems = [unlimitedSwitch];

      if (!st.unlimited) {
        const hint = el('div', {
          style: 'font-size:12px;color:var(--muted);',
          textContent:
            '为每个工具选择分组：「禁用」、「默认启用 (default)」或「待发现 (deferred，由模型按需通过 tool_search 动态启用；系统会自动同步 tool_search 开关)」。',
        });
        bodyItems.push(hint);

        const grid = el('div', {
          style: 'display:grid;grid-template-columns:repeat(auto-fill, minmax(260px, 1fr));gap:8px;',
        });

        for (const tName of allKnownTools) {
          if (tName === 'tool_search') continue; // 自动管理
          const curGroup = st.defaultTools.includes(tName)
            ? 'default'
            : st.deferredTools.includes(tName)
              ? 'deferred'
              : 'off';

          const sel = el('atri-select', {
            options: [
              { value: 'off', label: '禁用' },
              { value: 'default', label: '默认 (default)' },
              { value: 'deferred', label: '待发现 (deferred)' },
            ],
            value: curGroup,
            style: 'width:135px;',
          });
          sel.addEventListener('change', (ev) => {
            const val = ev.detail?.value || sel.value;
            st.defaultTools = st.defaultTools.filter((x) => x !== tName);
            st.deferredTools = st.deferredTools.filter((x) => x !== tName);
            if (val === 'default') st.defaultTools.push(tName);
            else if (val === 'deferred') {
              st.listOnly = false;
              st.deferredTools.push(tName);
            }
            commitState();
          });

          grid.append(
            el(
              'div',
              {
                style: `display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 10px;border:1px solid ${
                  curGroup !== 'off' ? 'var(--primary)' : 'var(--border)'
                };border-radius:var(--radius);`,
              },
              el('code', { style: 'font-size:12px;overflow:hidden;text-overflow:ellipsis;', textContent: tName }),
              sel,
            ),
          );
        }
        bodyItems.push(el('div', { style: 'font-weight:600;margin-top:6px;', textContent: '本地内置工具' }), grid);

        // MCP 服务分组（支持标签输入 + 已知服务选择）
        const defMcpTags = el('atri-tags-input', {
          value: [...st.defaultMcp],
          attrs: {
            label: `默认启用的 MCP 服务名${allMcp.length ? `（已知：${allMcp.join(', ')}）` : ''}`,
          },
        });
        defMcpTags.addEventListener('change', () => {
          st.defaultMcp = Array.isArray(defMcpTags.value) ? [...defMcpTags.value] : [];
          st.deferredMcp = st.deferredMcp.filter((s) => !st.defaultMcp.includes(s));
          commitState();
        });

        const deferMcpTags = el('atri-tags-input', {
          value: [...st.deferredMcp],
          attrs: {
            label: '待发现 (deferred) 的 MCP 服务名',
          },
        });
        deferMcpTags.addEventListener('change', () => {
          st.deferredMcp = Array.isArray(deferMcpTags.value) ? [...deferMcpTags.value] : [];
          if (st.deferredMcp.length > 0) st.listOnly = false;
          st.defaultMcp = st.defaultMcp.filter((s) => !st.deferredMcp.includes(s));
          commitState();
        });

        bodyItems.push(defMcpTags, deferMcpTags);
      }

      presetDetailEl.append(
        el(
          'atri-card',
          { attrs: { title: `预设详情：${selectedPresetName}` } },
          el('div', { slot: 'actions' }, delPresetBtn),
          el('div', { style: 'display:flex;flex-direction:column;gap:12px;' }, ...bodyItems),
        ),
      );
    };

    const loadPresets = async () => {
      reloadPresetsBtn.loading = true;
      try {
        const resp = await ctx.api.get('/presets');
        presetsObj = deepClone(resp?.presets || {});
        baselinePresets = deepClone(presetsObj);
        knownLocalTools = Array.isArray(resp?.local_tools) ? resp.local_tools : [];
        knownMcpServers = Array.isArray(resp?.mcp_servers) ? resp.mcp_servers : [];
        renderPresetSidebar();
        renderPresetDetail();
        updatePresetsDirty();
      } catch (err) {
        toast(err.message || '加载工具预设失败', { type: 'error' });
      } finally {
        reloadPresetsBtn.loading = false;
      }
    };

    addPresetBtn.addEventListener('click', async () => {
      const name = await prompt({
        title: '新建工具预设',
        message: '请输入新预设名（如 group_chat / private_chat / webui）：',
        required: true,
      });
      if (!name || !name.trim()) return;
      const clean = name.trim();
      if (clean in presetsObj) {
        toast('该预设已存在', { type: 'warning' });
        return;
      }
      presetsObj[clean] = { default: [{ mcp: [] }], deferred: [{ mcp: [] }] };
      selectedPresetName = clean;
      renderPresetSidebar();
      renderPresetDetail();
      updatePresetsDirty();
    });

    reloadPresetsBtn.addEventListener('click', loadPresets);
    savePresetsBtn.addEventListener('click', async () => {
      savePresetsBtn.loading = true;
      try {
        const res = await ctx.api.put('/presets', { presets: presetsObj });
        toast(
          res?.hot_reloaded ? '工具预设已保存并实时热重载生效' : '工具预设已写入 config.json 并备份 .bak',
          { type: 'success' },
        );
        await Promise.all([loadPresets(), loadTools()]);
      } catch (err) {
        toast(err.message || '保存预设失败', { type: 'error' });
      } finally {
        savePresetsBtn.loading = false;
      }
    });

    const presetsPane = el(
      'div',
      {
        dataset: { tab: 'presets' },
        hidden: true,
        style: 'display:flex;flex-direction:column;gap:var(--space);margin-top:var(--space);',
      },
      el(
        'atri-card',
        {},
        el(
          'atri-toolbar',
          {},
          el('span', { style: 'font-size:13px;color:var(--muted);', textContent: '配置 config.json 中的 tool_presets（保存后自动通知 ToolCalls 热刷新）' }),
          el('div', { slot: 'end', style: 'display:flex;gap:8px;' }, addPresetBtn, reloadPresetsBtn, savePresetsBtn),
        ),
      ),
      el(
        'div',
        { style: 'display:grid;grid-template-columns:240px minmax(0, 1fr);gap:var(--space);align-items:start;' },
        el('atri-card', { attrs: { title: '预设场景' } }, presetListEl),
        presetDetailEl,
      ),
    );

    const tabs = el(
      'atri-tabs',
      {
        tabs: [
          { value: 'list', label: '已注册工具与测试' },
          { value: 'presets', label: '工具预设编辑 (tool_presets)' },
        ],
        value: 'list',
      },
      listPane,
      presetsPane,
    );

    container.append(tabs, testDrawer);
    await Promise.all([loadTools(), loadPresets()]);
  },
};
