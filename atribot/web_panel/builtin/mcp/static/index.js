// M7.8 MCP 服务页：实时连接状态概览 + 单服务热启停/重启 + stdio/url 可视化表单编辑与原始 JSON 双模式
import { ui } from '/static/sdk/index.js';

const { el, toast, confirm, prompt, deepClone } = ui;

const STDIO_SCHEMA = {
  type: 'object',
  properties: {
    active: { type: 'boolean', title: '默认启动 (active)', default: true },
    command: { type: 'string', title: '启动命令 (command)', description: '例如 uvx / npx / python' },
    args: {
      type: 'array',
      title: '参数列表 (args)',
      items: { type: 'string' },
      default: [],
    },
    cwd: { type: 'string', title: '工作目录 (cwd，可选)', default: '' },
    env: {
      type: 'object',
      title: '环境变量 env (JSON，__KEEP__ 表示保留原值)',
      'x-widget': 'json',
      default: {},
    },
  },
  required: ['command'],
};

const REMOTE_SCHEMA = {
  type: 'object',
  properties: {
    active: { type: 'boolean', title: '默认启动 (active)', default: true },
    url: { type: 'string', title: '远程地址 (url)', description: 'http:// 或 https:// 开头' },
    transport: {
      type: 'string',
      title: '传输协议 (transport)',
      enum: ['sse', 'streamable_http'],
      default: 'sse',
    },
    headers: {
      type: 'object',
      title: '请求头 headers (JSON，__KEEP__ 表示保留原值)',
      'x-widget': 'json',
      default: {},
    },
  },
  required: ['url'],
};

export default {
  async mount(container, ctx) {
    let data = { mcpServers: {} };
    let baseline = { mcpServers: {} };
    let runtime = { available: false, preset_referenced: [], servers: {} };
    let selectedName = '';
    let activeMode = 'visual';
    let meta = { path: '', masked: false, has_backup: false };

    const modeTabs = el('atri-tabs', {
      tabs: [
        { value: 'visual', label: '可视化管理' },
        { value: 'json', label: '原始 JSON' },
      ],
      value: 'visual',
    });
    const pathHint = el('span', { style: 'font-size:12px;color:var(--muted);' });
    const dirtyBadge = el('span', {
      className: 'ext-badge',
      attrs: { 'data-status': 'unavailable' },
      hidden: true,
      textContent: '有未保存更改',
    });

    const refreshBtn = el('atri-button', { textContent: '刷新状态', attrs: { size: 'sm' } });
    const rollbackBtn = el('atri-button', { textContent: '回滚 .bak', attrs: { size: 'sm' }, disabled: true });
    const saveBtn = el('atri-button', {
      textContent: '保存并热同步',
      attrs: { size: 'sm', variant: 'primary' },
      disabled: true,
    });

    const addServerBtn = el('atri-button', {
      textContent: '新增服务',
      attrs: { size: 'sm', variant: 'primary' },
    });
    const listEl = el('div', { style: 'display:flex;flex-direction:column;gap:6px;' });
    const detailMount = el('div', {});

    const rawEditor = el('atri-json-editor', {
      attrs: { rows: 26, label: 'mcp_server.json（env/headers 中 __KEEP__ 保存时自动还原旧值）' },
    });
    const jsonPane = el('div', { hidden: true }, rawEditor);

    const visualPane = el(
      'div',
      { style: 'display:grid;grid-template-columns:270px minmax(0, 1fr);gap:var(--space);align-items:start;' },
      el('atri-card', { attrs: { title: 'MCP 服务列表' } }, el('div', { slot: 'actions' }, addServerBtn), listEl),
      detailMount,
    );

    const isDirty = () => {
      if (activeMode === 'json') {
        if (!rawEditor.isValidJson) return true;
        return JSON.stringify(rawEditor.parsedValue) !== JSON.stringify(baseline);
      }
      return JSON.stringify(data) !== JSON.stringify(baseline);
    };

    const updateToolbar = () => {
      const dirty = isDirty();
      dirtyBadge.hidden = !dirty;
      saveBtn.disabled = !dirty || (activeMode === 'json' && !rawEditor.isValidJson);
      rollbackBtn.disabled = !meta.has_backup;
      pathHint.textContent = `${meta.path || 'mcp_server.json'}${
        runtime.available ? ' · 运行时在线' : ' · 运行时未启动'
      }`;
    };

    const stateBadgeInfo = (name, srvCfg) => {
      const rt = runtime.servers?.[name];
      if (rt?.state === 'running') return ['loaded', `运行中 (${rt.tool_count} 工具)`];
      if (rt?.state === 'connecting') return ['unavailable', '连接中…'];
      if (srvCfg?.active === false) return ['disabled', '已停用'];
      return ['disabled', runtime.available ? '未连接' : '离线'];
    };

    const renderList = () => {
      listEl.replaceChildren();
      const servers = data.mcpServers || {};
      const names = Object.keys(servers);
      if (names.length === 0) {
        listEl.append(el('atri-empty', { attrs: { title: '暂无 MCP 服务' } }));
        return;
      }
      if (!selectedName || !servers[selectedName]) selectedName = names[0];

      for (const name of names) {
        const srv = servers[name] || {};
        const active = name === selectedName;
        const [badgeStatus, badgeText] = stateBadgeInfo(name, srv);
        const kindLabel = 'url' in srv ? `远程 (${srv.transport || 'sse'})` : `本地 (${srv.command || 'stdio'})`;
        const referenced = (runtime.preset_referenced || []).includes(name);

        const itemBtn = el(
          'button',
          {
            type: 'button',
            style: `display:flex;flex-direction:column;gap:4px;text-align:left;padding:8px 10px;border-radius:var(--radius);border:1px solid ${
              active ? 'var(--primary)' : 'var(--border)'
            };background:${active ? 'var(--surface-2)' : 'var(--surface)'};color:var(--text);cursor:pointer;font:inherit;`,
            on: {
              click: () => {
                selectedName = name;
                renderList();
                renderDetail();
              },
            },
          },
          el(
            'div',
            { style: 'display:flex;justify-content:space-between;align-items:center;gap:6px;' },
            el('span', { style: 'font-weight:600;', textContent: name }),
            el('span', { className: 'ext-badge', attrs: { 'data-status': badgeStatus }, textContent: badgeText }),
          ),
          el('div', {
            style: 'font-size:12px;color:var(--muted);',
            textContent: `${kindLabel}${referenced ? ' · 预设已引用' : ''}`,
          }),
        );
        listEl.append(itemBtn);
      }
    };

    const runControl = async (name, action) => {
      try {
        await ctx.api.post(`/servers/${encodeURIComponent(name)}/${action}`);
        toast(`已向 MCP 队列投递 ${action} 指令（${name}）`, { type: 'success' });
        setTimeout(async () => {
          try {
            runtime = await ctx.api.get('/runtime');
            renderList();
            renderDetail();
          } catch {
            // ignore
          }
        }, 800);
      } catch (err) {
        toast(err.message || '操作失败', { type: 'error' });
      }
    };

    const renderDetail = () => {
      detailMount.replaceChildren();
      const servers = data.mcpServers || {};
      const srv = servers[selectedName];
      if (!selectedName || !srv) {
        detailMount.append(el('atri-card', {}, el('atri-empty', { attrs: { title: '请选择或新增一个 MCP 服务' } })));
        return;
      }

      const isRemote = 'url' in srv;
      const rt = runtime.servers?.[selectedName];

      const startBtn = el('atri-button', {
        textContent: rt?.state === 'running' ? '重连/重启' : '立即启动',
        attrs: { size: 'sm' },
        disabled: !runtime.available || isDirty(),
        on: { click: () => runControl(selectedName, 'restart') },
      });
      const stopBtn = el('atri-button', {
        textContent: '停止连接',
        attrs: { size: 'sm' },
        disabled: !runtime.available || !rt || rt.state === 'stopped',
        on: { click: () => runControl(selectedName, 'stop') },
      });
      const renameBtn = el('atri-button', {
        textContent: '重命名',
        attrs: { size: 'sm' },
        on: {
          click: async () => {
            const nextName = await prompt({
              title: '重命名 MCP 服务',
              message: '请输入新服务名：',
              defaultValue: selectedName,
              required: true,
            });
            if (!nextName || !nextName.trim() || nextName.trim() === selectedName) return;
            const clean = nextName.trim();
            if (servers[clean]) {
              toast('该服务名已存在', { type: 'error' });
              return;
            }
            const cloned = deepClone(srv);
            if (!cloned.__prev_name__) cloned.__prev_name__ = selectedName;
            delete servers[selectedName];
            servers[clean] = cloned;
            selectedName = clean;
            renderList();
            renderDetail();
            updateToolbar();
          },
        },
      });
      const delBtn = el('atri-button', {
        textContent: '删除',
        attrs: { size: 'sm', variant: 'danger' },
        on: {
          click: async () => {
            const okDel = await confirm({
              title: '删除 MCP 服务',
              message: `确定移除服务「${selectedName}」吗？（保存后将自动断开该服务连接）`,
              confirmText: '移除',
              danger: true,
            });
            if (!okDel) return;
            delete servers[selectedName];
            selectedName = Object.keys(servers)[0] || '';
            renderList();
            renderDetail();
            updateToolbar();
          },
        },
      });

      const typeRadio = el('atri-radio-group', {
        options: [
          { value: 'stdio', label: '本地进程 (stdio: command + args)' },
          { value: 'remote', label: '远程服务 (SSE / Streamable HTTP)' },
        ],
        value: isRemote ? 'remote' : 'stdio',
        attrs: { label: '连接类型', direction: 'row' },
      });

      typeRadio.addEventListener('change', (ev) => {
        const nextKind = ev.detail?.value || typeRadio.value;
        const keepActive = srv.active !== false;
        if (nextKind === 'remote') {
          servers[selectedName] = { active: keepActive, url: 'http://127.0.0.1:8000/sse', transport: 'sse', headers: {} };
        } else {
          servers[selectedName] = { active: keepActive, command: 'uvx', args: [], env: {} };
        }
        renderList();
        renderDetail();
        updateToolbar();
      });

      const form = el('atri-form', {
        schema: isRemote ? REMOTE_SCHEMA : STDIO_SCHEMA,
        value: isRemote
          ? {
              active: srv.active !== false,
              url: srv.url || '',
              transport: srv.transport || 'sse',
              headers: srv.headers || {},
            }
          : {
              active: srv.active !== false,
              command: srv.command || '',
              args: Array.isArray(srv.args) ? srv.args : [],
              cwd: srv.cwd || '',
              env: srv.env || {},
            },
      });

      form.addEventListener('change', (ev) => {
        const v = ev.detail?.value ?? form.value;
        const prevTag = srv.__prev_name__;
        if (isRemote) {
          const updated = {
            active: Boolean(v.active),
            url: v.url || '',
            transport: v.transport || 'sse',
          };
          if (v.headers && Object.keys(v.headers).length > 0) updated.headers = v.headers;
          if (prevTag) updated.__prev_name__ = prevTag;
          servers[selectedName] = updated;
        } else {
          const updated = {
            active: Boolean(v.active),
            command: v.command || '',
            args: Array.isArray(v.args) ? v.args : [],
          };
          if (v.cwd) updated.cwd = v.cwd;
          if (v.env && Object.keys(v.env).length > 0) updated.env = v.env;
          if (prevTag) updated.__prev_name__ = prevTag;
          servers[selectedName] = updated;
        }
        renderList();
        updateToolbar();
      });

      const toolsBox =
        rt?.tools && rt.tools.length > 0
          ? el(
              'div',
              {
                style:
                  'padding:10px;border:1px solid var(--border);border-radius:var(--radius);background:var(--surface-2);font-size:12px;',
              },
              el('div', { style: 'font-weight:600;margin-bottom:6px;', textContent: `已发现工具 (${rt.tools.length})` }),
              el(
                'div',
                { style: 'display:flex;flex-wrap:wrap;gap:6px;' },
                ...rt.tools.map((t) => el('code', { className: 'atri-tag-chip', textContent: t })),
              ),
            )
          : null;

      detailMount.append(
        el(
          'atri-card',
          { attrs: { title: `服务详情：${selectedName}` } },
          el('div', { slot: 'actions', style: 'display:flex;gap:6px;flex-wrap:wrap;' }, startBtn, stopBtn, renameBtn, delBtn),
          el('div', { style: 'display:flex;flex-direction:column;gap:14px;' }, toolsBox, typeRadio, form),
        ),
      );
    };

    const loadAll = async () => {
      refreshBtn.loading = true;
      try {
        const resp = await ctx.api.get('/');
        meta = {
          path: resp?.path || '',
          masked: Boolean(resp?.masked),
          has_backup: Boolean(resp?.has_backup),
        };
        runtime = resp?.runtime || { available: false, preset_referenced: [], servers: {} };
        data = deepClone(resp?.data || { mcpServers: {} });
        if (!data.mcpServers || typeof data.mcpServers !== 'object') data.mcpServers = {};
        baseline = deepClone(data);
        rawEditor.value = resp?.content || JSON.stringify(data, null, 4);
        renderList();
        renderDetail();
        updateToolbar();
      } catch (err) {
        toast(err.message || '加载 MCP 配置失败', { type: 'error' });
      } finally {
        refreshBtn.loading = false;
      }
    };

    addServerBtn.addEventListener('click', async () => {
      const name = await prompt({
        title: '新增 MCP 服务',
        message: '请输入新 MCP 服务标识名：',
        placeholder: '例如 fetch-mcp',
        required: true,
      });
      if (!name || !name.trim()) return;
      const clean = name.trim();
      data.mcpServers = data.mcpServers || {};
      if (data.mcpServers[clean]) {
        toast('该服务名已存在', { type: 'warning' });
        return;
      }
      data.mcpServers[clean] = { active: true, command: 'uvx', args: [], env: {} };
      selectedName = clean;
      renderList();
      renderDetail();
      updateToolbar();
    });

    modeTabs.addEventListener('change', (ev) => {
      const next = ev.detail?.value || modeTabs.value;
      if (next === activeMode) return;
      if (next === 'json') {
        rawEditor.value = JSON.stringify(data, null, 4);
      } else {
        if (!rawEditor.isValidJson) {
          toast('JSON 语法有误，请先修正后再切回可视化模式', { type: 'error' });
          modeTabs.value = 'json';
          return;
        }
        data = deepClone(rawEditor.parsedValue || { mcpServers: {} });
        if (!data.mcpServers || typeof data.mcpServers !== 'object') data.mcpServers = {};
        renderList();
        renderDetail();
      }
      activeMode = next;
      visualPane.hidden = activeMode !== 'visual';
      jsonPane.hidden = activeMode !== 'json';
      updateToolbar();
    });

    rawEditor.addEventListener('input', updateToolbar);
    rawEditor.addEventListener('change', updateToolbar);
    refreshBtn.addEventListener('click', loadAll);

    saveBtn.addEventListener('click', async () => {
      if (!isDirty()) return;
      saveBtn.loading = true;
      try {
        const body = activeMode === 'json' ? { content: rawEditor.value } : { data };
        const res = await ctx.api.put('/', body);
        toast(
          res?.hot_reloaded ? 'MCP 配置已保存并投递后台热同步' : 'MCP 配置已保存并备份 .bak（重启后生效）',
          { type: 'success' },
        );
        await loadAll();
      } catch (err) {
        toast(err.message || '保存失败', { type: 'error' });
      } finally {
        saveBtn.loading = false;
      }
    });

    rollbackBtn.addEventListener('click', async () => {
      const okRb = await confirm({
        title: '回滚 MCP 配置',
        message: '将与 mcp_server.json.bak 互换恢复上一版本，确定继续？',
        confirmText: '确认回滚',
        danger: true,
      });
      if (!okRb) return;
      rollbackBtn.loading = true;
      try {
        await ctx.api.post('/rollback');
        toast('已回滚 MCP 配置', { type: 'success' });
        await loadAll();
      } catch (err) {
        toast(err.message || '回滚失败', { type: 'error' });
      } finally {
        rollbackBtn.loading = false;
      }
    });

    const topBar = el(
      'atri-card',
      {},
      el(
        'atri-toolbar',
        {},
        el('div', { style: 'display:flex;align-items:center;gap:12px;flex-wrap:wrap;' }, modeTabs, pathHint, dirtyBadge),
        el('div', { slot: 'end', style: 'display:flex;gap:8px;' }, refreshBtn, rollbackBtn, saveBtn),
      ),
    );

    container.append(
      el('div', { style: 'display:flex;flex-direction:column;gap:var(--space);' }, topBar, visualPane, jsonPane),
    );
    await loadAll();
  },
};
