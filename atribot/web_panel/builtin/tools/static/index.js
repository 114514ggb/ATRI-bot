// M7.9b 函数工具页：工具清单表格 + atri-form 自动生成测试调用抽屉 + 工具预设（常驻 / 发现 / MCP 引用）可视化编辑器
import { ui } from '/static/sdk/index.js';

const { el, toast, confirm, prompt, deepClone } = ui;

const TOOL_SEARCH_NAME = 'tool_search';
const MCP_SERVER_KEY_PREFIX = '__mcp_server__:';

function ensureStylesheet(ctx) {
  const id = 'atri-ext-tools-style';
  if (document.getElementById(id)) return;
  const ver = encodeURIComponent(ctx?.assetVersion || ctx?.version || '1.0.0');
  const link = document.createElement('link');
  link.id = id;
  link.rel = 'stylesheet';
  link.href = `/static/ext/tools/${ver}/style.css`;
  document.head.append(link);
}

function normalizePresetEntry(raw) {
  // 返回 { unlimited: bool, defaultTools: string[], defaultMcp: string[], deferredTools: string[], deferredMcp: string[], listOnly: bool }
  // tool_search 由「发现工具是否非空」自动派生，不保存在可见工具列表里
  if (raw === null) {
    return { unlimited: true, listOnly: false, defaultTools: [], defaultMcp: [], deferredTools: [], deferredMcp: [] };
  }
  const parseArr = (arr) => {
    const tools = [];
    const mcp = [];
    for (const item of Array.isArray(arr) ? arr : []) {
      if (typeof item === 'string') {
        if (item !== TOOL_SEARCH_NAME) tools.push(item);
      } else if (item && typeof item === 'object' && Array.isArray(item.mcp)) {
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
  const cleanTools = (tools) => [...new Set(tools)].filter((name) => name && name !== TOOL_SEARCH_NAME);
  const cleanMcp = (mcp) => [...new Set(mcp)].filter((name) => name);
  const defaultTools = cleanTools(state.defaultTools);
  const deferredTools = cleanTools(state.deferredTools);
  const defaultMcp = cleanMcp(state.defaultMcp);
  const deferredMcp = cleanMcp(state.deferredMcp);
  const hasDeferred = deferredTools.length > 0 || deferredMcp.length > 0;
  // 发现工具非空时必须保留 tool_search；为空时移除，保持配置校验可通过
  if (hasDeferred && !defaultTools.includes(TOOL_SEARCH_NAME)) defaultTools.push(TOOL_SEARCH_NAME);

  const buildArr = (tools, mcp) => {
    const out = [...tools];
    out.push({ mcp: [...mcp] });
    return out;
  };
  const defArr = buildArr(defaultTools, defaultMcp);
  if (state.listOnly && !hasDeferred) return defArr;
  return {
    default: defArr,
    deferred: buildArr(deferredTools, deferredMcp),
  };
}

function mcpServerItemKey(server) {
  return `${MCP_SERVER_KEY_PREFIX}${server}`;
}

function normalizeToolItem(tool, flags = {}) {
  const source = tool.source === 'mcp' ? 'mcp' : 'local';
  const description = tool.description || '';
  const parameters = tool.parameters && typeof tool.parameters === 'object' ? tool.parameters : null;
  let paramsText = '';
  if (parameters) {
    try {
      paramsText = JSON.stringify(parameters);
    } catch {
      paramsText = '';
    }
  }
  return {
    kind: 'tool',
    key: tool.name,
    name: tool.name,
    description,
    source,
    mcpServer: source === 'mcp' ? tool.mcp_server || '' : '',
    chat_scope: ['group', 'private'].includes(tool.chat_scope) ? tool.chat_scope : 'both',
    parameters,
    paramNames: parameters?.properties && typeof parameters.properties === 'object'
      ? Object.keys(parameters.properties)
      : [],
    active: tool.active !== false,
    missing: Boolean(flags.missing),
    search: `${tool.name}\n${description}\n${paramsText}`.toLowerCase(),
  };
}

function buildToolCatalog(allTools, knownLocalTools, knownMcpServers, st) {
  const items = [];
  const seen = new Set();
  const addTool = (tool, flags) => {
    if (!tool?.name || tool.name === TOOL_SEARCH_NAME || seen.has(tool.name)) return;
    seen.add(tool.name);
    items.push(normalizeToolItem(tool, flags));
  };

  for (const tool of allTools) addTool(tool);
  for (const name of knownLocalTools) {
    addTool({ name, description: '', source: 'local', active: true }, { missing: true });
  }
  for (const name of [...(st?.defaultTools || []), ...(st?.deferredTools || [])]) {
    if (name === TOOL_SEARCH_NAME) continue;
    addTool({ name, description: '', source: 'local', active: true }, { missing: true });
  }

  const loadedMcpServers = new Set(
    items.filter((item) => item.source === 'mcp' && item.mcpServer).map((item) => item.mcpServer),
  );
  const serverNames = new Set([
    ...knownMcpServers,
    ...(st?.defaultMcp || []),
    ...(st?.deferredMcp || []),
  ]);
  for (const server of serverNames) {
    if (!server || loadedMcpServers.has(server)) continue;
    const key = mcpServerItemKey(server);
    if (seen.has(key)) continue;
    seen.add(key);
    const description = 'MCP 服务（当前未加载其工具，勾选后按服务名整批引用）';
    items.push({
      kind: 'mcpServer',
      key,
      name: server,
      description,
      source: 'mcp',
      mcpServer: server,
      chat_scope: 'both',
      parameters: null,
      paramNames: [],
      active: true,
      missing: false,
      search: `${server}\n${description}`.toLowerCase(),
    });
  }
  return items;
}

function selectedKeysForGroup(st, group, catalog) {
  const toolsKey = group === 'default' ? 'defaultTools' : 'deferredTools';
  const mcpKey = group === 'default' ? 'defaultMcp' : 'deferredMcp';
  const selected = new Set();
  for (const name of st[toolsKey] || []) {
    if (name !== TOOL_SEARCH_NAME) selected.add(name);
  }
  const loadedByServer = new Map();
  for (const item of catalog) {
    if (item.kind !== 'tool' || item.source !== 'mcp' || !item.mcpServer) continue;
    if (!loadedByServer.has(item.mcpServer)) loadedByServer.set(item.mcpServer, []);
    loadedByServer.get(item.mcpServer).push(item.name);
  }
  for (const server of st[mcpKey] || []) {
    const names = loadedByServer.get(server);
    if (names && names.length) {
      for (const name of names) selected.add(name);
    } else {
      selected.add(mcpServerItemKey(server));
    }
  }
  return selected;
}

function expandServerRefToTools(st, group, server, catalog) {
  const toolsKey = group === 'default' ? 'defaultTools' : 'deferredTools';
  const mcpKey = group === 'default' ? 'defaultMcp' : 'deferredMcp';
  if (!(st[mcpKey] || []).includes(server)) return;
  st[mcpKey] = st[mcpKey].filter((name) => name !== server);
  const names = catalog
    .filter((item) => item.kind === 'tool' && item.source === 'mcp' && item.mcpServer === server)
    .map((item) => item.name);
  for (const name of names) {
    if (name !== TOOL_SEARCH_NAME && !st[toolsKey].includes(name)) st[toolsKey].push(name);
  }
}

function removeToolFromGroup(st, group, name, mcpServer, catalog) {
  const toolsKey = group === 'default' ? 'defaultTools' : 'deferredTools';
  const mcpKey = group === 'default' ? 'defaultMcp' : 'deferredMcp';
  st[toolsKey] = st[toolsKey].filter((toolName) => toolName !== name);
  if (mcpServer && (st[mcpKey] || []).includes(mcpServer)) {
    expandServerRefToTools(st, group, mcpServer, catalog);
    st[toolsKey] = st[toolsKey].filter((toolName) => toolName !== name);
  }
}

function addToolToGroup(st, group, name) {
  if (!name || name === TOOL_SEARCH_NAME) return;
  const toolsKey = group === 'default' ? 'defaultTools' : 'deferredTools';
  if (!st[toolsKey].includes(name)) st[toolsKey].push(name);
}

function toggleCatalogItem(st, group, item, catalog) {
  const otherGroup = group === 'default' ? 'deferred' : 'default';
  if (item.kind === 'mcpServer') {
    const server = item.mcpServer;
    const mcpKey = group === 'default' ? 'defaultMcp' : 'deferredMcp';
    const otherMcpKey = otherGroup === 'default' ? 'defaultMcp' : 'deferredMcp';
    if ((st[mcpKey] || []).includes(server)) {
      st[mcpKey] = st[mcpKey].filter((name) => name !== server);
      return;
    }
    st[otherMcpKey] = (st[otherMcpKey] || []).filter((name) => name !== server);
    st[mcpKey] = [...new Set([...(st[mcpKey] || []), server])];
    return;
  }

  const currentSelected = selectedKeysForGroup(st, group, catalog);
  const otherSelected = selectedKeysForGroup(st, otherGroup, catalog);
  if (currentSelected.has(item.name)) {
    removeToolFromGroup(st, group, item.name, item.mcpServer, catalog);
    return;
  }
  if (otherSelected.has(item.name)) {
    removeToolFromGroup(st, otherGroup, item.name, item.mcpServer, catalog);
  }
  addToolToGroup(st, group, item.name);
  if (group === 'deferred') st.listOnly = false;
}

function collectSelectedItems(st, group, catalog) {
  const toolsKey = group === 'default' ? 'defaultTools' : 'deferredTools';
  const mcpKey = group === 'default' ? 'defaultMcp' : 'deferredMcp';
  const byKey = new Map(catalog.map((item) => [item.key, item]));
  const result = [];
  const seen = new Set();

  for (const name of st[toolsKey] || []) {
    if (name === TOOL_SEARCH_NAME) continue;
    const item = byKey.get(name) || normalizeToolItem({ name, description: '', source: 'local' }, { missing: true });
    if (seen.has(item.key)) continue;
    seen.add(item.key);
    result.push(item);
  }

  for (const server of st[mcpKey] || []) {
    const serverTools = catalog.filter(
      (item) => item.kind === 'tool' && item.source === 'mcp' && item.mcpServer === server,
    );
    if (serverTools.length) {
      for (const item of serverTools) {
        if (seen.has(item.key)) continue;
        seen.add(item.key);
        result.push(item);
      }
    } else {
      const key = mcpServerItemKey(server);
      const item = byKey.get(key);
      if (item && !seen.has(key)) {
        seen.add(key);
        result.push(item);
      }
    }
  }
  return result;
}

function hasDeferredContent(st) {
  return (st.deferredTools || []).some((name) => name !== TOOL_SEARCH_NAME)
    || (st.deferredMcp || []).some(Boolean);
}

function groupLabel(group) {
  return group === 'default' ? '常驻工具' : '发现工具';
}

function scopeBadge(scope) {
  if (scope === 'group') return el('span', { className: 'ft-badge is-group', textContent: '仅群聊' });
  if (scope === 'private') return el('span', { className: 'ft-badge is-private', textContent: '仅私聊' });
  return null;
}

export default {
  async mount(container, ctx) {
    ensureStylesheet(ctx);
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
      attrs: { 'row-key': 'name', 'client-pager': '', 'page-size': '20', 'empty-text': '暂无工具' },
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
        if (Object.keys(presetsObj).length) {
          renderPresetSidebar();
          renderPresetDetail();
        }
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

    const getCatalogFor = (st) => buildToolCatalog(allTools, knownLocalTools, knownMcpServers, st);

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
        let subText = '不限制（全部工具）';
        if (!st.unlimited) {
          const catalog = getCatalogFor(st);
          const defCount = selectedKeysForGroup(st, 'default', catalog).size
            + (hasDeferredContent(st) ? 1 : 0);
          const deferredCount = selectedKeysForGroup(st, 'deferred', catalog).size;
          subText = `常驻 ${defCount} · 发现 ${deferredCount}`;
        }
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

      const commitState = () => {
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
          style: 'font-size:12px;color:var(--muted);line-height:1.6;',
          textContent:
            '点击下方卡片在弹窗中选择工具。发现工具非空时，常驻工具会自动包含不可移除的「给模型用来发现的工具」(tool_search)；发现工具为空时自动移除。',
        });
        bodyItems.push(hint);

        const catalog = getCatalogFor(st);

        const removeSelected = (group, item) => {
          if (item.kind === 'mcpServer') {
            const mcpKey = group === 'default' ? 'defaultMcp' : 'deferredMcp';
            st[mcpKey] = (st[mcpKey] || []).filter((server) => server !== item.mcpServer);
          } else {
            removeToolFromGroup(st, group, item.name, item.mcpServer, getCatalogFor(st));
          }
          commitState();
        };

        const buildSelectedRow = (group, item, label) => {
          const badges = el(
            'div',
            { className: 'ft-badges' },
            item.kind === 'mcpServer'
              ? el('span', { className: 'ft-badge is-mcp', textContent: 'MCP 服务' })
              : el('span', {
                  className: `ft-badge ${item.source === 'mcp' ? 'is-mcp' : 'is-local'}`,
                  textContent: item.source === 'mcp' ? `MCP${item.mcpServer ? ` · ${item.mcpServer}` : ''}` : '本地',
                }),
            scopeBadge(item.chat_scope),
            item.missing ? el('span', { className: 'ft-badge is-inactive', textContent: '未加载' }) : null,
            item.kind === 'tool' && !item.active
              ? el('span', { className: 'ft-badge is-inactive', textContent: '未启用' })
              : null,
          );
          const removeBtn = el('button', {
            type: 'button',
            className: 'ft-remove-btn',
            textContent: '×',
            attrs: { title: `从${label}移除`, 'aria-label': `移除 ${item.name}` },
            on: {
              click: (ev) => {
                ev.stopPropagation();
                removeSelected(group, item);
              },
            },
          });
          return el(
            'div',
            { className: 'ft-selected-row' },
            el(
              'div',
              { className: 'ft-selected-main' },
              el(
                'div',
                { className: 'ft-selected-line' },
                el('code', { className: 'ft-tool-name', textContent: item.name }),
                badges,
              ),
              el('div', {
                className: 'ft-selected-desc',
                textContent: item.description || (item.missing ? '当前未加载或不在工具列表中' : '（无描述）'),
              }),
            ),
            removeBtn,
          );
        };

        const buildGroupCard = (group, title, subtitle) => {
          const items = collectSelectedItems(st, group, catalog);
          const lockedToolSearch = group === 'default' && hasDeferredContent(st);
          const listEl = el('div', { className: 'ft-group-list' });

          if (lockedToolSearch) {
            listEl.append(
              el(
                'div',
                { className: 'ft-selected-row is-locked' },
                el(
                  'div',
                  { className: 'ft-selected-main' },
                  el(
                    'div',
                    { className: 'ft-selected-line' },
                    el('strong', { className: 'ft-tool-display', textContent: '给模型用来发现的工具' }),
                    el('code', { className: 'ft-tool-name', textContent: TOOL_SEARCH_NAME }),
                    el('span', { className: 'ft-badge is-auto', textContent: '自动 · 不可更改' }),
                  ),
                  el('div', {
                    className: 'ft-selected-desc',
                    textContent: '发现工具非空时自动加入常驻工具，供模型检索并启用发现工具；发现工具为空时会自动移除。',
                  }),
                ),
              ),
            );
          }

          for (const item of items) {
            listEl.append(buildSelectedRow(group, item, title));
          }

          if (!lockedToolSearch && !items.length) {
            listEl.append(
              el('div', {
                className: 'ft-group-empty',
                textContent: group === 'default' ? '暂无常驻工具，点击添加' : '暂无发现工具，点击添加',
              }),
            );
          }

          const count = items.length + (lockedToolSearch ? 1 : 0);
          const card = el(
            'div',
            {
              className: 'ft-group-card',
              attrs: { role: 'button', tabindex: '0' },
              dataset: { group },
              on: {
                click: () => openToolGroupPicker(st, group, commitState),
                keydown: (ev) => {
                  if (ev.target.closest?.('.ft-remove-btn')) return;
                  if (ev.key === 'Enter' || ev.key === ' ') {
                    ev.preventDefault();
                    openToolGroupPicker(st, group, commitState);
                  }
                },
              },
            },
            el(
              'div',
              { className: 'ft-group-head' },
              el(
                'div',
                { className: 'ft-group-headtext' },
                el(
                  'div',
                  { className: 'ft-group-title-line' },
                  el('span', { className: 'ft-group-title', textContent: title }),
                  el('span', { className: 'ft-group-count', textContent: String(count) }),
                ),
                el('div', { className: 'ft-group-sub', textContent: subtitle }),
              ),
              el('span', { className: 'ft-group-edit', textContent: '点击编辑 ›' }),
            ),
            listEl,
          );
          return card;
        };

        const groups = el(
          'div',
          { className: 'ft-groups' },
          buildGroupCard(
            'default',
            '常驻工具',
            '默认直接暴露给模型，可随时调用；点击卡片添加或取消',
          ),
          buildGroupCard(
            'deferred',
            '发现工具',
            '不直接暴露，模型通过「给模型用来发现的工具」按需检索并临时启用；点击卡片添加或取消',
          ),
        );
        bodyItems.push(groups);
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

    // -------- 工具选择弹窗（本地 / MCP 分组，点击勾选） --------
    let pickerState = null;
    let pickerSearchKw = '';

    const pickerSearchInput = el('atri-input', {
      placeholder: '按名称 / 介绍 / 参数搜索工具…',
      style: 'flex:1;min-width:240px;',
    });
    const pickerSummary = el('span', { className: 'ft-pick-summary' });
    const pickerHint = el('div', { className: 'ft-pick-hint' });
    const pickerSections = el('div', { className: 'ft-pick-sections' });
    const pickerCloseBtn = el('atri-button', {
      textContent: '完成',
      attrs: { variant: 'primary' },
      on: { click: () => pickerDialog.close() },
    });
    const pickerDialog = el(
      'atri-dialog',
      { attrs: { title: '选择工具' }, width: '920px' },
      el(
        'div',
        { style: 'display:flex;flex-direction:column;gap:10px;' },
        el('div', { className: 'ft-pick-toolbar' }, pickerSearchInput, pickerSummary),
        pickerHint,
        pickerSections,
      ),
      el('div', { slot: 'footer', style: 'display:flex;justify-content:flex-end;gap:8px;' }, pickerCloseBtn),
    );
    pickerDialog.addEventListener('close', () => {
      pickerState = null;
    });
    pickerSearchInput.addEventListener('input', (ev) => {
      pickerSearchKw = ev.detail?.value ?? pickerSearchInput.value ?? '';
      renderPickerSections();
    });

    const handlePickerToggle = (item) => {
      if (!pickerState) return;
      const { st, group } = pickerState;
      toggleCatalogItem(st, group, item, pickerState.catalog);
      pickerState.catalog = getCatalogFor(st);
      if (pickerState.commit) pickerState.commit();
      renderPickerSections();
    };

    const renderPickerSections = () => {
      if (!pickerState) return;
      const { st, group, catalog } = pickerState;
      const otherGroup = group === 'default' ? 'deferred' : 'default';
      const currentSelected = selectedKeysForGroup(st, group, catalog);
      const otherSelected = selectedKeysForGroup(st, otherGroup, catalog);
      const query = pickerSearchKw.trim().toLowerCase();
      const matches = (item) => !query || item.search.includes(query);
      const rankOf = (item) => (currentSelected.has(item.key) ? 0 : otherSelected.has(item.key) ? 2 : 1);
      const compareByName = (a, b) => a.name.localeCompare(b.name, 'zh-CN', { numeric: true });

      const localItems = catalog
        .filter((item) => item.source === 'local' && matches(item))
        .sort((a, b) => rankOf(a) - rankOf(b) || compareByName(a, b));
      const mcpItems = catalog
        .filter((item) => item.source === 'mcp' && matches(item))
        .sort(
          (a, b) =>
            rankOf(a) - rankOf(b) ||
            String(a.mcpServer || '').localeCompare(String(b.mcpServer || ''), 'zh-CN', { numeric: true }) ||
            compareByName(a, b),
        );

      pickerSummary.textContent = `${groupLabel(group)}已选 ${currentSelected.size} 个 · 匹配 ${localItems.length + mcpItems.length} 个`;

      const buildRow = (item) => {
        const isCurrent = currentSelected.has(item.key);
        const isOther = !isCurrent && otherSelected.has(item.key);
        const tags = [];
        if (isCurrent) tags.push(el('span', { className: 'ft-badge is-current', textContent: `已在${groupLabel(group)}` }));
        if (isOther) {
          tags.push(
            el('span', {
              className: 'ft-badge is-other',
              textContent: `已在${groupLabel(otherGroup)} · 点击移入${groupLabel(group)}`,
            }),
          );
        }
        if (item.kind === 'mcpServer') {
          tags.push(el('span', { className: 'ft-badge is-mcp', textContent: 'MCP 服务' }));
        } else if (item.source === 'mcp') {
          tags.push(
            el('span', {
              className: 'ft-badge is-mcp',
              textContent: `MCP${item.mcpServer ? ` · ${item.mcpServer}` : ''}`,
            }),
          );
        }
        if (item.missing) tags.push(el('span', { className: 'ft-badge is-inactive', textContent: '未加载' }));
        if (item.kind === 'tool' && !item.active) {
          tags.push(el('span', { className: 'ft-badge is-inactive', textContent: '未启用' }));
        }
        return el(
          'button',
          {
            type: 'button',
            className: `ft-pick-row${isCurrent ? ' is-current' : ''}${isOther ? ' is-other' : ''}`,
            dataset: { toolKey: item.key },
            on: { click: () => handlePickerToggle(item) },
          },
          el('span', {
            className: 'ft-pick-check',
            attrs: { 'aria-hidden': 'true' },
            textContent: isCurrent ? '✓' : isOther ? '↔' : '',
          }),
          el(
            'div',
            { className: 'ft-pick-main' },
            el(
              'div',
              { className: 'ft-pick-line' },
              el('code', { className: 'ft-tool-name', textContent: item.name }),
              el('div', { className: 'ft-badges' }, scopeBadge(item.chat_scope), ...tags),
            ),
            el('div', {
              className: 'ft-pick-desc',
              textContent: item.description || (item.missing ? '当前未加载或不在工具列表中' : '（无描述）'),
            }),
            item.paramNames?.length
              ? el('div', { className: 'ft-pick-params', textContent: `参数：${item.paramNames.join('、')}` })
              : null,
          ),
        );
      };

      const buildSection = (title, items) =>
        el(
          'section',
          { className: 'ft-pick-section' },
          el(
            'div',
            { className: 'ft-pick-section-head' },
            el('span', { className: 'ft-pick-section-title', textContent: title }),
            el('span', { className: 'ft-pick-section-count', textContent: `${items.length}` }),
          ),
          items.length
            ? el('div', { className: 'ft-pick-list' }, ...items.map(buildRow))
            : el('div', {
                className: 'ft-pick-empty',
                textContent: query ? '没有匹配的工具' : '暂无可选工具',
              }),
        );

      pickerSections.replaceChildren(
        buildSection('本地工具', localItems),
        buildSection('MCP 工具', mcpItems),
      );
    };

    const openToolGroupPicker = (st, group, commit) => {
      pickerSearchKw = '';
      pickerSearchInput.value = '';
      pickerState = { st, group, catalog: getCatalogFor(st), commit };
      pickerDialog.title = `选择${groupLabel(group)} · ${selectedPresetName}`;
      pickerHint.textContent =
        group === 'default'
          ? '点击工具加入或取消常驻工具。已在发现工具中的工具排在最后，点击可移入常驻工具；tool_search 由系统自动管理。'
          : '点击工具加入或取消发现工具。已在常驻工具中的工具排在最后，点击可移入发现工具；发现工具非空时会在常驻工具中自动加入不可更改的 tool_search。';
      renderPickerSections();
      pickerDialog.show();
    };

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

    container.append(tabs, testDrawer, pickerDialog);
    await Promise.all([loadTools(), loadPresets()]);
  },
};
