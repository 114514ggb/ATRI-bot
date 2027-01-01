// M7.9b 函数工具页：工具清单 + 测试调用 + 工具预设（常驻 / 发现 / MCP 引用）可视化编辑器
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
  const sourceDetail = tool.source_detail || tool.sourceDetail || '';
  const mcpServer = source === 'mcp' ? tool.mcp_server || tool.mcpServer || '' : '';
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
    sourceDetail,
    mcpServer,
    mcp_server: mcpServer,
    chat_scope: ['group', 'private', 'both'].includes(tool.chat_scope) ? tool.chat_scope : 'both',
    parameters,
    paramNames:
      parameters?.properties && typeof parameters.properties === 'object'
        ? Object.keys(parameters.properties)
        : [],
    active: tool.active !== false,
    concurrent: Boolean(tool.concurrent),
    background: Boolean(tool.background),
    testable: tool.testable !== false,
    testable_reason: tool.testable_reason || '',
    presets: tool.presets && typeof tool.presets === 'object' ? tool.presets : {},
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
    items.filter((item) => item.source === 'mcp' && item.mcpServer).map((item) => item.mcpServer)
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
      sourceDetail: `MCP 服务: ${server}`,
      mcpServer: server,
      chat_scope: 'both',
      parameters: null,
      paramNames: [],
      active: true,
      concurrent: false,
      background: false,
      testable: false,
      testable_reason: 'MCP 服务未加载工具',
      presets: {},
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
      (item) => item.kind === 'tool' && item.source === 'mcp' && item.mcpServer === server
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
  return (
    (st.deferredTools || []).some((name) => name !== TOOL_SEARCH_NAME) ||
    (st.deferredMcp || []).some(Boolean)
  );
}

function groupLabel(group) {
  return group === 'default' ? '常驻工具' : '发现工具';
}

function scopeLabel(scope) {
  if (scope === 'group') return '仅群聊';
  if (scope === 'private') return '仅私聊';
  return '通用';
}

function scopeBadge(scope) {
  if (scope === 'group') return el('span', { className: 'ft-badge is-group', textContent: '仅群聊' });
  if (scope === 'private') return el('span', { className: 'ft-badge is-private', textContent: '仅私聊' });
  return el('span', { className: 'ft-badge is-scope', textContent: '通用' });
}

export default {
  async mount(container, ctx) {
    ensureStylesheet(ctx);
    let allTools = [];
    let runtimeAvailable = false;
    let searchKw = '';
    let sourceFilter = '';

    // -------- 顶部总览 --------
    const statToolsValue = el('span', { className: 'tp-stat-value', textContent: '—' });
    const statToolsSub = el('span', { className: 'tp-stat-sub', textContent: '尚未加载' });
    const statLocalValue = el('span', { className: 'tp-stat-value', textContent: '—' });
    const statMcpValue = el('span', { className: 'tp-stat-value', textContent: '—' });
    const statMcpSub = el('span', { className: 'tp-stat-sub', textContent: '—' });
    const statPresetValue = el('span', { className: 'tp-stat-value', textContent: '—' });
    const runtimeBadge = el('span', { className: 'tp-runtime-badge', textContent: '加载中…' });

    const makeStatCard = (label, valueEl, subEl, extra = null) =>
      el(
        'div',
        { className: 'tp-stat-card' },
        el('div', { className: 'tp-stat-label', textContent: label }),
        el('div', { className: 'tp-stat-value-line' }, valueEl, extra),
        subEl ? el('div', { className: 'tp-stat-sub-wrap' }, subEl) : null
      );

    const heroEl = el(
      'div',
      { className: 'tp-hero' },
      el(
        'div',
        { className: 'tp-hero-head' },
        el(
          'div',
          {},
          el('h2', { className: 'tp-hero-title', textContent: '工具管理' }),
          el('p', {
            className: 'tp-hero-sub',
            textContent: '查看模型可用的工具并在线测试；在「场景预设」中决定每类对话可以使用哪些工具。',
          })
        ),
        runtimeBadge
      ),
      el(
        'div',
        { className: 'tp-stats' },
        makeStatCard('已注册工具', statToolsValue, statToolsSub),
        makeStatCard('本地工具', statLocalValue, null),
        makeStatCard('MCP 工具', statMcpValue, statMcpSub),
        makeStatCard('场景预设', statPresetValue, null)
      )
    );

    // -------- Tab 1: 工具清单与测试调用 --------
    const searchInput = el('atri-input', {
      attrs: { placeholder: '搜索工具名、描述或参数…' },
      style: 'min-width:240px;flex:1;max-width:360px;',
    });
    const sourceSelect = el('atri-select', {
      options: [
        { value: '', label: '全部来源' },
        { value: 'local', label: '本地工具' },
        { value: 'mcp', label: 'MCP 远程工具' },
      ],
      value: '',
      style: 'min-width:150px;',
    });
    const reloadToolsBtn = el('atri-button', {
      textContent: '热重载本地工具',
      attrs: { size: 'sm' },
    });
    const refreshListBtn = el('atri-button', {
      textContent: '刷新列表',
      attrs: { size: 'sm', variant: 'primary' },
    });

    const summaryBar = el('div', { className: 'tp-summary' });
    const unavailableHint = el('div', { className: 'tp-unavailable', hidden: true });

    // 测试抽屉
    const testDrawer = el('atri-drawer', {
      className: 'tp-test-drawer',
      attrs: { title: '工具测试调用' },
    });
    const testBody = el('div', { className: 'tp-test-body' });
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
      el('div', { slot: 'footer', className: 'tp-drawer-footer' }, closeTestBtn, runTestBtn)
    );

    let activeTestTool = null;
    let activeTestForm = null;
    let activeTestJsonEditor = null;
    let testResultPre = null;
    let testResultStatusEl = null;
    const testCopyResultBtn = el('atri-button', {
      textContent: '复制结果',
      attrs: { size: 'sm' },
    });
    testCopyResultBtn.addEventListener('click', async () => {
      const text = testResultPre?.textContent || '';
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        toast('已复制执行结果', { type: 'success' });
      } catch {
        toast('复制失败', { type: 'error' });
      }
    });

    const addBadge = (parent, text, cls = '') => {
      if (text) parent.append(el('span', { className: `ft-badge${cls ? ` ${cls}` : ''}`, textContent: text }));
    };

    const openTestDrawer = (tool) => {
      activeTestTool = tool;
      testDrawer.title = `测试调用：${tool.name}`;
      testBody.replaceChildren();

      const badges = el('div', { className: 'ft-badges' });
      addBadge(badges, tool.source === 'mcp' ? `MCP${tool.mcpServer ? ` · ${tool.mcpServer}` : ''}` : '本地工具', tool.source === 'mcp' ? 'is-mcp' : 'is-local');
      addBadge(badges, scopeLabel(tool.chat_scope), tool.chat_scope === 'group' ? 'is-group' : tool.chat_scope === 'private' ? 'is-private' : 'is-scope');
      if (tool.concurrent) addBadge(badges, '支持并发');
      if (tool.background) addBadge(badges, '后台执行');
      if (!tool.active) addBadge(badges, '未启用', 'is-inactive');

      testBody.append(
        el(
          'div',
          { className: 'tp-test-head' },
          el('div', { className: 'tp-test-title-line' }, el('code', { className: 'tp-tool-code', textContent: tool.name }), badges),
          el('p', {
            className: 'tp-test-desc',
            textContent: tool.description || '该工具暂无描述信息',
          })
        )
      );

      const schema = tool.parameters && typeof tool.parameters === 'object' ? tool.parameters : { type: 'object', properties: {} };
      const hasProps = schema.properties && Object.keys(schema.properties).length > 0;

      activeTestForm = null;
      activeTestJsonEditor = null;

      if (hasProps) {
        activeTestForm = el('atri-form', { schema });
        testBody.append(
          el('div', { className: 'tp-section-title', textContent: '调用参数' }),
          el('div', { className: 'tp-form-hint', textContent: '根据工具参数定义自动生成；带 * 的为必填项。' }),
          activeTestForm
        );
      } else {
        activeTestJsonEditor = el('atri-json-editor', {
          value: '{}',
          attrs: { rows: 6, label: '调用参数 (JSON)' },
        });
        testBody.append(
          el('div', { className: 'tp-section-title', textContent: '调用参数' }),
          activeTestJsonEditor
        );
      }

      testResultStatusEl = el('span', { className: 'tp-result-status', textContent: '尚未执行' });
      testResultPre = el('pre', {
        className: 'tp-result-pre',
        textContent: '点击右上角「执行调用」后，返回结果会显示在这里。',
      });
      testBody.append(
        el(
          'div',
          { className: 'tp-result-head' },
          el('div', { className: 'tp-section-title', textContent: '执行输出' }),
          el('div', { className: 'tp-result-tools' }, testResultStatusEl, testCopyResultBtn)
        ),
        testResultPre
      );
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
      if (testResultStatusEl) {
        testResultStatusEl.className = 'tp-result-status is-running';
        testResultStatusEl.textContent = '执行中…';
      }
      testResultPre.textContent = '正在执行（最长等待 60s）…';
      try {
        const res = await ctx.api.post('/test', { name: activeTestTool.name, arguments: args });
        const header = res.ok ? `成功 · ${res.duration_ms} ms` : `失败 · ${res.duration_ms} ms`;
        if (testResultStatusEl) {
          testResultStatusEl.className = `tp-result-status ${res.ok ? 'is-ok' : 'is-err'}`;
          testResultStatusEl.textContent = header;
        }
        const payload = res.ok
          ? typeof res.result === 'string'
            ? res.result
            : JSON.stringify(res.result, null, 2)
          : res.error;
        testResultPre.className = `tp-result-pre${res.ok ? '' : ' is-err'}`;
        testResultPre.textContent = payload ?? 'null';
      } catch (err) {
        if (testResultStatusEl) {
          testResultStatusEl.className = 'tp-result-status is-err';
          testResultStatusEl.textContent = '请求错误';
        }
        testResultPre.className = 'tp-result-pre is-err';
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
          label: '工具与说明',
          sortable: true,
          render: (v, row) =>
            el(
              'div',
              { className: 'tp-tool-cell' },
              el(
                'div',
                { className: 'tp-tool-name-line' },
                el('code', { className: 'tp-tool-code', textContent: String(v || '') }),
                row.missing ? el('span', { className: 'ft-badge is-inactive', textContent: '未加载' }) : null,
                row.active === false ? el('span', { className: 'ft-badge is-inactive', textContent: '未启用' }) : null
              ),
              el('div', {
                className: 'tp-tool-desc',
                title: row.description || '',
                textContent: String(row.description || '').trim() || '—',
              })
            ),
        },
        {
          key: 'source',
          label: '来源',
          width: '160px',
          render: (_v, row) =>
            el('span', {
              className: `ft-badge ${row.source === 'mcp' ? 'is-mcp' : 'is-local'}`,
              attrs: { title: row.sourceDetail || '' },
              textContent: row.source === 'mcp' ? `MCP${row.mcpServer ? ` · ${row.mcpServer}` : ''}` : '本地工具',
            }),
        },
        {
          key: 'chat_scope',
          label: '适用范围',
          width: '180px',
          render: (_v, row) => {
            const wrap = el('div', { className: 'tp-badge-wrap' }, scopeBadge(row.chat_scope));
            if (row.concurrent) wrap.append(el('span', { className: 'ft-badge is-plain', textContent: '并发' }));
            if (row.background) wrap.append(el('span', { className: 'ft-badge is-plain', textContent: '后台' }));
            return wrap;
          },
        },
        {
          key: 'active',
          label: '状态',
          width: '92px',
          render: (v) =>
            el('span', {
              className: 'ft-badge',
              attrs: { 'data-status': v ? 'loaded' : 'disabled' },
              textContent: v ? '已启用' : '已停用',
            }),
        },
        {
          key: 'presets',
          label: '使用于预设',
          width: '190px',
          render: (v) => {
            const entries = Object.entries(v || {});
            if (!entries.length) {
              return el('span', { className: 'tp-muted-dash', textContent: '未在预设中使用' });
            }
            return el(
              'div',
              { className: 'tp-badge-wrap' },
              ...entries.map(([pName, grp]) =>
                el('span', {
                  className: `ft-badge ${grp === 'deferred' ? 'is-other' : 'is-current'}`,
                  textContent: grp === 'deferred' ? `${pName} · 发现` : `${pName} · 常驻`,
                })
              )
            );
          },
        },
        {
          key: 'actions',
          label: '操作',
          width: '106px',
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
        if (
          kw &&
          !t.name.toLowerCase().includes(kw) &&
          !String(t.description || '').toLowerCase().includes(kw) &&
          !t.search.includes(kw)
        ) {
          return false;
        }
        return true;
      });
      table.rows = filtered;
      summaryBar.textContent = runtimeAvailable
        ? `共 ${allTools.length} 个已注册工具，当前显示 ${filtered.length} 个`
        : '当前运行环境未启动 ToolCalls 服务，工具列表为空。仍可前往「场景预设」编辑预设配置。';
      renderStats();
    };

    const renderStats = () => {
      const localCount = allTools.filter((t) => t.source !== 'mcp').length;
      const mcpTools = allTools.filter((t) => t.source === 'mcp');
      const mcpServerNames = new Set(mcpTools.map((t) => t.mcpServer || t.mcp_server).filter(Boolean));
      statToolsValue.textContent = String(allTools.length);
      statToolsSub.textContent = runtimeAvailable ? `已注册 · 当前筛选 ${table.rows?.length ?? 0}` : 'ToolCalls 未启动';
      statLocalValue.textContent = String(localCount);
      statMcpValue.textContent = String(mcpTools.length);
      statMcpSub.textContent = `${mcpServerNames.size} 个 MCP 服务`;
      statPresetValue.textContent = String(Object.keys(presetsObj).length);
      runtimeBadge.textContent = runtimeAvailable ? '运行时可用' : '独立开发模式';
      runtimeBadge.className = `tp-runtime-badge ${runtimeAvailable ? 'is-ok' : 'is-warn'}`;
      unavailableHint.hidden = runtimeAvailable;
    };

    const loadTools = async () => {
      refreshListBtn.loading = true;
      table.loading = true;
      try {
        const resp = await ctx.api.get('/');
        runtimeAvailable = Boolean(resp?.available);
        allTools = Array.isArray(resp?.tools) ? resp.tools.map((t) => normalizeToolItem(t)) : [];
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

    unavailableHint.append(
      el('strong', { textContent: '提示：' }),
      el('span', {
        textContent:
          '独立开发模式下没有运行完整的机器人服务，因此看不到工具清单。部署运行后即可查看、测试并热重载本地工具；工具预设编辑仍然可用。',
      })
    );

    const listPane = el(
      'div',
      { dataset: { tab: 'list' }, className: 'tp-pane' },
      unavailableHint,
      el(
        'atri-card',
        {},
        el(
          'atri-toolbar',
          { className: 'tp-toolbar' },
          el('div', { className: 'tp-toolbar-left' }, searchInput, sourceSelect),
          el('div', { slot: 'end', className: 'tp-toolbar-right' }, reloadToolsBtn, refreshListBtn)
        ),
        el('div', { className: 'tp-summary-row' }, summaryBar),
        el('div', { className: 'tp-table-wrap' }, table)
      )
    );

    // -------- Tab 2: 工具预设可视化编辑 --------
    let presetsObj = {};
    let baselinePresets = {};
    let knownLocalTools = [];
    let knownMcpServers = [];
    let selectedPresetName = '';

    const presetListEl = el('div', { className: 'tp-preset-list' });
    const presetDetailEl = el('div', { className: 'tp-preset-detail' });
    const addPresetBtn = el('atri-button', { textContent: '新建预设', attrs: { size: 'sm' } });
    const savePresetsBtn = el('atri-button', {
      textContent: '保存全部预设',
      attrs: { size: 'sm', variant: 'primary' },
      disabled: true,
    });
    const reloadPresetsBtn = el('atri-button', { textContent: '重新读取', attrs: { size: 'sm' } });
    const presetDirtyBadge = el('span', { className: 'tp-dirty-badge', textContent: '有未保存更改', hidden: true });

    const getCatalogFor = (st) => buildToolCatalog(allTools, knownLocalTools, knownMcpServers, st);

    const updatePresetsDirty = () => {
      const dirty = JSON.stringify(presetsObj) !== JSON.stringify(baselinePresets);
      savePresetsBtn.disabled = !dirty;
      presetDirtyBadge.hidden = !dirty;
    };

    const renderPresetSidebar = () => {
      presetListEl.replaceChildren();
      const names = Object.keys(presetsObj);
      if (!names.length) {
        presetListEl.append(
          el('div', { className: 'tp-preset-empty', textContent: '还没有场景预设，点击右上角「新建预设」创建。' })
        );
        return;
      }
      if (!selectedPresetName || !(selectedPresetName in presetsObj)) {
        selectedPresetName = names[0];
      }
      for (const name of names) {
        const active = name === selectedPresetName;
        const st = normalizePresetEntry(presetsObj[name]);
        let subText = '不限制（使用全部工具）';
        if (!st.unlimited) {
          const catalog = getCatalogFor(st);
          const defCount =
            selectedKeysForGroup(st, 'default', catalog).size + (hasDeferredContent(st) ? 1 : 0);
          const deferredCount = selectedKeysForGroup(st, 'deferred', catalog).size;
          subText = `常驻 ${defCount} 个 · 发现 ${deferredCount} 个`;
        }
        presetListEl.append(
          el(
            'button',
            {
              type: 'button',
              className: `tp-preset-item${active ? ' is-active' : ''}`,
              on: {
                click: () => {
                  selectedPresetName = name;
                  renderPresetSidebar();
                  renderPresetDetail();
                },
              },
            },
            el(
              'span',
              { className: 'tp-preset-item-main' },
              el('span', { className: 'tp-preset-name', textContent: name }),
              el('span', { className: 'tp-preset-meta', textContent: subText })
            ),
            el('span', { className: 'tp-preset-arrow', textContent: '›' })
          )
        );
      }
    };

    const renderPresetDetail = () => {
      presetDetailEl.replaceChildren();
      if (!selectedPresetName || !(selectedPresetName in presetsObj)) {
        presetDetailEl.append(
          el(
            'div',
            { className: 'tp-detail-empty' },
            el('div', { className: 'tp-detail-empty-title', textContent: '请选择一个场景预设' }),
            el('div', { className: 'tp-detail-empty-sub', textContent: '左侧选择一个预设查看并编辑其可用工具。' })
          )
        );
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
        attrs: { label: '', 'aria-label': '不限制工具（使用全部已启用工具）' },
      });
      unlimitedSwitch.addEventListener('change', (ev) => {
        st.unlimited = Boolean(ev.detail?.checked ?? unlimitedSwitch.checked);
        commitState();
      });

      const delPresetBtn = el('atri-button', {
        textContent: '删除预设',
        attrs: { size: 'sm', variant: 'danger' },
        on: {
          click: async () => {
            const okDel = await confirm({
              title: '删除工具预设',
              message: `确定删除预设「${selectedPresetName}」吗？此操作在保存前不会写入配置文件。`,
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

      const catalog = getCatalogFor(st);
      const defCount = selectedKeysForGroup(st, 'default', catalog).size + (hasDeferredContent(st) ? 1 : 0);
      const deferredCount = selectedKeysForGroup(st, 'deferred', catalog).size;

      const head = el(
        'div',
        { className: 'tp-detail-head' },
        el(
          'div',
          { className: 'tp-detail-headmain' },
          el(
            'div',
            { className: 'tp-detail-title-line' },
            el('span', { className: 'tp-detail-title', textContent: selectedPresetName }),
            el('span', {
              className: 'ft-badge is-local',
              textContent: st.unlimited ? '不限制工具' : `${defCount} 常驻 · ${deferredCount} 发现`,
            })
          ),
          el('div', {
            className: 'tp-detail-sub',
            textContent: '对应 config.json 的 tool_presets；保存后会自动通知 ToolCalls 热刷新。',
          })
        ),
        delPresetBtn
      );

      const modeCard = el(
        'div',
        { className: `tp-mode-card${st.unlimited ? ' is-on' : ''}` },
        el(
          'div',
          { className: 'tp-mode-text' },
          el('div', { className: 'tp-mode-title', textContent: '不限制工具' }),
          el('div', {
            className: 'tp-mode-desc',
            textContent: '开启后该场景可以使用全部已启用的工具；关闭后可在下方按「常驻 / 发现」精确配置。',
          })
        ),
        unlimitedSwitch
      );

      const bodyItems = [head, modeCard];

      if (!st.unlimited) {
        const makeSelectedRow = (group, item) => {
          const badges = el('div', { className: 'ft-badges' });
          if (item.kind === 'mcpServer') {
            badges.append(el('span', { className: 'ft-badge is-mcp', textContent: 'MCP 服务' }));
          } else {
            badges.append(
              el('span', {
                className: `ft-badge ${item.source === 'mcp' ? 'is-mcp' : 'is-local'}`,
                textContent: item.source === 'mcp' ? `MCP${item.mcpServer ? ` · ${item.mcpServer}` : ''}` : '本地',
              })
            );
          }
          badges.append(scopeBadge(item.chat_scope));
          if (item.missing) badges.append(el('span', { className: 'ft-badge is-inactive', textContent: '未加载' }));
          if (item.kind === 'tool' && !item.active) {
            badges.append(el('span', { className: 'ft-badge is-inactive', textContent: '未启用' }));
          }
          if (item.concurrent) badges.append(el('span', { className: 'ft-badge is-plain', textContent: '并发' }));
          if (item.background) badges.append(el('span', { className: 'ft-badge is-plain', textContent: '后台' }));

          const removeBtn = el(
            'button',
            {
              type: 'button',
              className: 'ft-remove-btn',
              attrs: { title: `从${groupLabel(group)}移除`, 'aria-label': `移除 ${item.name}` },
              on: {
                click: (ev) => {
                  ev.stopPropagation();
                  if (item.kind === 'mcpServer') {
                    const mcpKey = group === 'default' ? 'defaultMcp' : 'deferredMcp';
                    st[mcpKey] = (st[mcpKey] || []).filter((server) => server !== item.mcpServer);
                  } else {
                    removeToolFromGroup(st, group, item.name, item.mcpServer, catalog);
                  }
                  commitState();
                },
              },
            },
            '×'
          );

          return el(
            'div',
            { className: 'tp-selected-row' },
            el(
              'div',
              { className: 'tp-selected-main' },
              el(
                'div',
                { className: 'tp-selected-line' },
                el('code', { className: 'ft-tool-name', textContent: item.name }),
                badges
              ),
              el('div', {
                className: 'tp-selected-desc',
                textContent: item.description || (item.missing ? '当前未加载或不在工具列表中' : '（无描述）'),
              })
            ),
            removeBtn
          );
        };

        const buildGroupCard = (group, title, subtitle) => {
          const items = collectSelectedItems(st, group, catalog);
          const lockedToolSearch = group === 'default' && hasDeferredContent(st);
          const listEl = el('div', { className: 'tp-group-list' });

          if (lockedToolSearch) {
            listEl.append(
              el(
                'div',
                { className: 'tp-selected-row is-locked' },
                el(
                  'div',
                  { className: 'tp-selected-main' },
                  el(
                    'div',
                    { className: 'tp-selected-line' },
                    el('span', { className: 'tp-lock-icon', textContent: '🔒' }),
                    el('strong', { className: 'ft-tool-display', textContent: '给模型用来发现的工具' }),
                    el('code', { className: 'ft-tool-name', textContent: TOOL_SEARCH_NAME }),
                    el('span', { className: 'ft-badge is-auto', textContent: '自动管理' })
                  ),
                  el('div', {
                    className: 'tp-selected-desc',
                    textContent: '发现工具非空时自动加入常驻工具，模型可借此检索并临时启用发现工具；发现工具清空后自动移除。',
                  })
                )
              )
            );
          }

          for (const item of items) listEl.append(makeSelectedRow(group, item));

          if (!lockedToolSearch && !items.length) {
            listEl.append(
              el('div', {
                className: 'tp-group-empty',
                textContent: `还没有${title}，点击右上角「添加工具」开始选择。`,
              })
            );
          }

          const count = items.length + (lockedToolSearch ? 1 : 0);
          const addBtn = el(
            'button',
            {
              type: 'button',
              className: 'tp-add-btn',
              on: { click: () => openToolGroupPicker(st, group, commitState) },
            },
            '+ 添加工具'
          );

          return el(
            'section',
            { className: 'tp-group-card', dataset: { group } },
            el(
              'div',
              { className: 'tp-group-head' },
              el(
                'div',
                { className: 'tp-group-headtext' },
                el(
                  'div',
                  { className: 'tp-group-title-line' },
                  el('span', { className: 'tp-group-title', textContent: title }),
                  el('span', { className: 'tp-group-count', textContent: String(count) })
                ),
                el('div', { className: 'tp-group-sub', textContent: subtitle })
              ),
              addBtn
            ),
            listEl
          );
        };

        const groups = el(
          'div',
          { className: 'tp-groups' },
          buildGroupCard(
            'default',
            '常驻工具',
            '直接提供给模型，随时可以调用。适合高频、基础能力。'
          ),
          buildGroupCard(
            'deferred',
            '发现工具',
            '不直接提供给模型，由模型通过「给模型用来发现的工具」按需检索启用。适合低频或数量很多的工具。'
          )
        );
        bodyItems.push(groups);
      } else {
        bodyItems.push(
          el('div', {
            className: 'tp-unlimited-note',
            textContent: '当前预设为「不限制」：模型可以使用全部已启用工具，无需逐个添加。',
          })
        );
      }

      presetDetailEl.append(el('div', { className: 'tp-detail-body' }, ...bodyItems));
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
        renderStats();
      } catch (err) {
        toast(err.message || '加载工具预设失败', { type: 'error' });
        renderPresetSidebar();
        renderPresetDetail();
        updatePresetsDirty();
        renderStats();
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
          { type: 'success' }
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
      placeholder: '按名称 / 说明 / 参数搜索工具…',
      style: 'flex:1;min-width:220px;',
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
      { className: 'tp-picker-dialog', attrs: { title: '选择工具' } },
      el(
        'div',
        { className: 'ft-pick-wrap' },
        el('div', { className: 'ft-pick-toolbar' }, pickerSearchInput, pickerSummary),
        pickerHint,
        pickerSections
      ),
      el('div', { slot: 'footer', className: 'tp-drawer-footer' }, pickerCloseBtn)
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
            compareByName(a, b)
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
            })
          );
        }
        if (item.kind === 'mcpServer') {
          tags.push(el('span', { className: 'ft-badge is-mcp', textContent: 'MCP 服务' }));
        } else if (item.source === 'mcp') {
          tags.push(
            el('span', {
              className: 'ft-badge is-mcp',
              textContent: `MCP${item.mcpServer ? ` · ${item.mcpServer}` : ''}`,
            })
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
              el('div', { className: 'ft-badges' }, scopeBadge(item.chat_scope), ...tags)
            ),
            el('div', {
              className: 'ft-pick-desc',
              textContent: item.description || (item.missing ? '当前未加载或不在工具列表中' : '（无描述）'),
            }),
            item.paramNames?.length
              ? el('div', { className: 'ft-pick-params', textContent: `参数：${item.paramNames.join('、')}` })
              : null
          )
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
            el('span', { className: 'ft-pick-section-count', textContent: `${items.length}` })
          ),
          items.length
            ? el('div', { className: 'ft-pick-list' }, ...items.map(buildRow))
            : el('div', {
                className: 'ft-pick-empty',
                textContent: query ? '没有匹配的工具' : '暂无可选工具',
              })
        );

      pickerSections.replaceChildren(
        buildSection('本地工具', localItems),
        buildSection('MCP 工具', mcpItems)
      );
    };

    const openToolGroupPicker = (st, group, commit) => {
      pickerSearchKw = '';
      pickerSearchInput.value = '';
      pickerState = { st, group, catalog: getCatalogFor(st), commit };
      pickerDialog.title = `选择${groupLabel(group)} · ${selectedPresetName}`;
      pickerHint.textContent =
        group === 'default'
          ? '点击工具即可加入或取消「常驻工具」。已在发现工具中的工具排在最后，点击可将其移入常驻工具；tool_search 由系统自动管理。'
          : '点击工具即可加入或取消「发现工具」。已在常驻工具中的工具排在最后，点击可将其移入发现工具；发现工具非空时会自动在常驻工具中加入 tool_search。';
      renderPickerSections();
      pickerDialog.show();
    };

    const presetsPane = el(
      'div',
      { dataset: { tab: 'presets' }, hidden: true, className: 'tp-pane' },
      el(
        'div',
        { className: 'tp-preset-topbar' },
        el(
          'div',
          { className: 'tp-preset-intro' },
          el('div', { className: 'tp-preset-intro-title', textContent: '场景预设' }),
          el('div', {
            className: 'tp-preset-intro-sub',
            textContent: '每个预设对应一类对话场景。编辑左侧预设，在右侧配置该场景可用的工具，最后点击「保存全部预设」生效。',
          })
        ),
        el(
          'div',
          { className: 'tp-preset-actions' },
          presetDirtyBadge,
          reloadPresetsBtn,
          addPresetBtn,
          savePresetsBtn
        )
      ),
      el(
        'div',
        { className: 'tp-preset-layout' },
        el(
          'atri-card',
          { attrs: { title: '预设列表' }, className: 'tp-preset-sidecard' },
          presetListEl
        ),
        el(
          'div',
          { className: 'tp-preset-detailcard' },
          presetDetailEl
        )
      )
    );

    const tabs = el(
      'atri-tabs',
      {
        tabs: [
          { value: 'list', label: '工具列表' },
          { value: 'presets', label: '场景预设' },
        ],
        value: 'list',
        className: 'tp-tabs',
      },
      listPane,
      presetsPane
    );

    container.append(heroEl, tabs, testDrawer, pickerDialog);
    await Promise.all([loadTools(), loadPresets()]);
    renderStats();
  },
};
