/* 视图：MCP 配置（mcp_server.json，表单 + 源码双模式，支持服务启停与运行时热生效） */

import { api } from '../api.js';
import { icon, toast, escapeHtml, confirmDialog } from '../ui.js';
import { createJsonEditor } from '../components/json-editor.js';
import * as kit from '../components/editor-kit.js';

let original = null; // 服务器上的内容（diff 基准）
let formBase = null; // 表单渲染基础（源码→表单时更新）
let runtimeInfo = { available: false, preset_referenced: [], servers: {} };
let pathLabel = '';
let editor = null;
let saveBar = null;
let mode = 'form';
let cardExtras = new Map(); // cardId -> 原始条目对象（用于无损保留未知扩展字段）
let nextCardSeq = 1;
let refreshTimers = [];

/* 表单显式接管的字段，合并时由表单最新值覆盖，其余未知字段原样保留 */
const MANAGED_STDIO_KEYS = ['command', 'args', 'cwd', 'env'];
const MANAGED_REMOTE_KEYS = ['url', 'transport', 'headers', 'timeout', 'sse_read_timeout'];

function clearRefreshTimers() {
  refreshTimers.forEach((t) => clearTimeout(t));
  refreshTimers = [];
}

function stripInternalMeta(payload) {
  const clean = kit.deepClone(payload);
  if (clean && clean.mcpServers && typeof clean.mcpServers === 'object') {
    for (const srv of Object.values(clean.mcpServers)) {
      if (srv && typeof srv === 'object') delete srv.__prev_name__;
    }
  }
  return clean;
}

function isRemoteServer(srv) {
  if (!srv || typeof srv !== 'object') return false;
  return Object.prototype.hasOwnProperty.call(srv, 'url') && !srv.command;
}

/* ---------- 运行态徽章与概览 ---------- */

function renderRuntimeBadges(name, active) {
  const badges = [];
  const presetRefs = runtimeInfo.preset_referenced || [];
  const inPreset = name && presetRefs.includes(name);

  if (runtimeInfo.available) {
    const st = (runtimeInfo.servers || {})[name];
    const state = st?.state || 'stopped';
    if (state === 'running') {
      badges.push(`<span class="badge green"><span class="dot green"></span>已连接 · ${st.tool_count || 0} 个工具</span>`);
    } else if (state === 'connecting') {
      badges.push(`<span class="badge orange"><span class="dot yellow"></span>连接中 / 未就绪</span>`);
    } else {
      badges.push(`<span class="badge gray">未运行</span>`);
    }
  } else {
    badges.push(`<span class="badge gray">${active ? '已启用（待启动）' : '已停用'}</span>`);
  }

  if (inPreset) {
    badges.push(`<span class="badge teal" title="该服务在主配置 tool_presets 的 {&quot;mcp&quot;: [...]} 中被引用，即使此处关闭也会按需拉起">预设引用</span>`);
  }
  return badges.join('');
}

function renderRuntimeDetail(name) {
  if (!runtimeInfo.available || !name) return '';
  const st = (runtimeInfo.servers || {})[name];
  if (!st || !Array.isArray(st.tools) || !st.tools.length) return '';
  const chips = st.tools.map((t) => `<span class="badge blue mono">${escapeHtml(t)}</span>`).join('');
  return `<div class="mcp-tools-preview"><span class="muted">已注册工具：</span>${chips}</div>`;
}

function renderSummaryBar() {
  const serversObj = (formBase && formBase.mcpServers) || {};
  const total = Object.keys(serversObj).length;
  const enabledCount = Object.values(serversObj).filter((s) => s && s.active !== false).length;
  const runningEntries = Object.values(runtimeInfo.servers || {}).filter((s) => s.state === 'running');
  const totalTools = runningEntries.reduce((acc, s) => acc + (s.tool_count || 0), 0);

  return `
    <div class="mcp-summary-bar" id="mcp-summary-bar">
      ${icon('plug')}
      <span>共 <b>${total}</b> 个 MCP 服务（配置启用 <b>${enabledCount}</b> 个）</span>
      ${runtimeInfo.available
        ? `<span class="badge green">在线 ${runningEntries.length} 个服务 · ${totalTools} 个工具</span>`
        : `<span class="badge gray">运行时未就绪（保存仅写盘）</span>`}
      <span class="muted small">切换启停或修改参数后，点击顶部「保存」即可写入文件并即时生效</span>
      <span style="flex:1"></span>
      <button class="btn sm ghost" id="btn-mcp-refresh-status">${icon('refresh')} 刷新连接状态</button>
    </div>`;
}

/* ---------- 表单控件渲染 ---------- */

function renderKvRow(kind, key, value, isSecret = false) {
  const keyPlaceholder = kind === 'env' ? '变量名，如 TAVILY_API_KEY' : '请求头名，如 Authorization';
  const valPlaceholder = kind === 'env' ? '变量值' : '请求头值，如 Bearer xxx';
  return `<div class="kv-row mcp-kv-row" data-kv-kind="${kind}">
    <div class="kv-line">
      <input class="input mono kv-key" data-mcp="${kind}-key" value="${escapeHtml(String(key ?? ''))}" placeholder="${keyPlaceholder}" spellcheck="false" autocomplete="off">
      <div class="kv-value">
        <input class="input mono" type="${isSecret ? 'password' : 'text'}" data-mcp="${kind}-val" value="${escapeHtml(String(value ?? ''))}" placeholder="${valPlaceholder}" spellcheck="false" autocomplete="new-password">
      </div>
      <button class="icon-btn del" data-mcp="del-kv" title="删除该项">${icon('trash')}</button>
    </div>
  </div>`;
}

function renderFieldsForType(connType, srv) {
  if (connType === 'remote') {
    const transport = srv.transport === 'streamable_http' ? 'streamable_http' : 'sse';
    const timeoutVal = srv.timeout !== undefined && srv.timeout !== null ? srv.timeout : '';
    const sseReadVal = srv.sse_read_timeout !== undefined && srv.sse_read_timeout !== null ? srv.sse_read_timeout : '';
    const headerRows = Object.entries(srv.headers || {})
      .map(([k, v]) => renderKvRow('header', k, v, true))
      .join('');
    return `
      <div class="field-grid">
        <div class="field span-2">
          <div class="field-label">远程地址 url</div>
          <input class="input mono" data-mcp="url" value="${escapeHtml(srv.url || '')}" placeholder="https://example.com/mcp 或 http://127.0.0.1:8000/sse">
          <p class="field-desc">远程 MCP 服务端点 URL（启用状态下必填，需以 http:// 或 https:// 开头）</p>
        </div>
        <div class="field">
          <div class="field-label">传输协议 transport</div>
          <select class="select" data-mcp="transport">
            <option value="sse" ${transport === 'sse' ? 'selected' : ''}>sse（默认 Server-Sent Events）</option>
            <option value="streamable_http" ${transport === 'streamable_http' ? 'selected' : ''}>streamable_http（Streamable HTTP）</option>
          </select>
        </div>
        <div class="field">
          <div class="field-label">连接超时 timeout <span class="muted small">（秒，可选）</span></div>
          <input class="input mono" type="number" min="1" step="1" data-mcp="timeout" value="${escapeHtml(String(timeoutVal))}" placeholder="默认 SSE 5s / HTTP 30s">
        </div>
        <div class="field">
          <div class="field-label">读取超时 sse_read_timeout <span class="muted small">（秒，可选）</span></div>
          <input class="input mono" type="number" min="1" step="1" data-mcp="sse_read_timeout" value="${escapeHtml(String(sseReadVal))}" placeholder="默认 300">
        </div>
      </div>
      <div class="field" style="margin-bottom:4px">
        <div class="field-label">自定义请求头 headers <span class="muted small">（可选，非空值在开启密钥打码时会保护为 __KEEP__）</span></div>
        <div class="sortable-list" data-mcp="headers-list">
          ${headerRows || '<p class="muted kv-empty" style="margin:2px 0 10px">未配置自定义请求头</p>'}
        </div>
        <div style="margin-top:10px"><button class="btn sm" data-mcp="add-header">${icon('plus')} 添加请求头</button></div>
      </div>`;
  }

  const args = Array.isArray(srv.args) ? srv.args : [];
  const envRows = Object.entries(srv.env || {})
    .map(([k, v]) => renderKvRow('env', k, v, true))
    .join('');
  return `
    <div class="field-grid">
      <div class="field">
        <div class="field-label">启动命令 command</div>
        <input class="input mono" data-mcp="command" value="${escapeHtml(srv.command || '')}" placeholder="如 npx、uvx、uv、python">
        <p class="field-desc">本机可执行程序名称或绝对路径</p>
      </div>
      <div class="field">
        <div class="field-label">工作目录 cwd <span class="muted small">（可选）</span></div>
        <input class="input mono" data-mcp="cwd" value="${escapeHtml(srv.cwd || '')}" placeholder="留空使用默认工作目录">
      </div>
      <div class="field span-2">
        <div class="field-label">命令参数 args <span class="muted small">（输入单个参数后按回车添加）</span></div>
        <div class="chips" data-mcp="args-chips">
          ${args.map((a) => `<span class="chip" data-val="${escapeHtml(String(a))}">${escapeHtml(String(a))}<button type="button" data-del>${icon('x')}</button></span>`).join('')}
          <input placeholder="如 -y 或 @modelcontextprotocol/server-sequential-thinking，回车添加">
        </div>
      </div>
    </div>
    <div class="field" style="margin-bottom:4px">
      <div class="field-label">环境变量 env <span class="muted small">（可选，非空值在开启密钥打码时会保护为 __KEEP__）</span></div>
      <div class="sortable-list" data-mcp="env-list">
        ${envRows || '<p class="muted kv-empty" style="margin:2px 0 10px">未配置环境变量</p>'}
      </div>
      <div style="margin-top:10px"><button class="btn sm" data-mcp="add-env">${icon('plus')} 添加环境变量</button></div>
    </div>`;
}

function renderServerCard(name, srv, idx, origName = name) {
  const cardId = `mcp_c_${nextCardSeq++}`;
  cardExtras.set(cardId, kit.deepClone(srv || {}));

  const active = srv?.active !== false;
  const connType = isRemoteServer(srv) ? 'remote' : 'stdio';

  return `
    <div class="config-section mcp-card ${active ? '' : 'is-inactive'}" data-card-id="${cardId}" data-orig-name="${escapeHtml(origName || '')}" style="animation-delay:${Math.min(idx * 50, 280)}ms">
      <div class="mcp-card-head">
        <div class="mcp-card-title">
          ${icon('layers')}
          <input class="input mcp-name-input" data-mcp="name" value="${escapeHtml(name)}" placeholder="MCP 服务名称" spellcheck="false">
          <span class="js-mcp-badges" style="display:inline-flex;gap:6px;flex-wrap:wrap">${renderRuntimeBadges(origName || name, active)}</span>
        </div>
        <div class="mcp-card-actions">
          <label class="mcp-active-label" title="开启或停用此 MCP 服务（保存后生效）">
            <span class="js-active-text">${active ? '已启用' : '已停用'}</span>
            <span class="toggle">
              <input type="checkbox" data-mcp="active" ${active ? 'checked' : ''}>
              <span class="track"></span><span class="thumb"></span>
            </span>
          </label>
          <button class="icon-btn" data-mcp="copy" title="复制该服务">${icon('copy')}</button>
          <button class="icon-btn del" data-mcp="del" title="删除该服务">${icon('trash')}</button>
        </div>
      </div>

      <div class="js-mcp-runtime-detail">${renderRuntimeDetail(origName || name)}</div>

      <div style="margin:10px 0 16px;display:flex;align-items:center;gap:12px;flex-wrap:wrap">
        <span class="small muted" style="font-weight:600">连接方式</span>
        <div class="seg">
          <button type="button" data-conntype="stdio" class="${connType === 'stdio' ? 'active' : ''}">本地进程 (stdio)</button>
          <button type="button" data-conntype="remote" class="${connType === 'remote' ? 'active' : ''}">远程服务 (SSE / HTTP)</button>
        </div>
      </div>

      <div class="js-mcp-type-fields" data-cur-type="${connType}">
        ${renderFieldsForType(connType, srv || {})}
      </div>
    </div>`;
}

function renderForm(section) {
  cardExtras.clear();
  const entries = Object.entries((formBase && formBase.mcpServers) || {});
  const summaryBox = section.querySelector('#mcp-summary-wrap');
  if (summaryBox) summaryBox.innerHTML = renderSummaryBar();

  const list = section.querySelector('#mcp-sections');
  const cards = entries.map(([name, srv], i) => renderServerCard(name, srv || {}, i, name)).join('');
  const emptyHint = entries.length
    ? ''
    : `<div class="card"><div class="empty-state">${icon('layers')}<div class="empty-state-title">尚未配置任何 MCP 服务</div><div>点击下方按钮添加本地 stdio 进程或远程 SSE / Streamable HTTP 服务，也可切换到「源码模式」直接粘贴 JSON。</div></div></div>`;

  list.innerHTML = `
    ${cards || emptyHint}
    <div class="mcp-add-bar">
      <button class="btn" id="btn-add-mcp-stdio">${icon('plus')} 添加本地进程服务 (stdio)</button>
      <button class="btn" id="btn-add-mcp-remote">${icon('plus')} 添加远程服务 (SSE / HTTP)</button>
    </div>`;

  bindForm(section);
}

/* ---------- 仅刷新运行态徽章（不打断表单编辑态） ---------- */

async function refreshRuntimeOnly(section, silent = false) {
  try {
    const res = await api.get('/mcp_config');
    if (res.runtime) runtimeInfo = res.runtime;
  } catch (e) {
    if (!silent) toast(`刷新状态失败：${e.message}`, 'error');
    return;
  }

  const summaryWrap = section.querySelector('#mcp-summary-wrap');
  if (summaryWrap) summaryWrap.innerHTML = renderSummaryBar();

  section.querySelectorAll('.mcp-card').forEach((card) => {
    const name = card.querySelector('[data-mcp="name"]')?.value.trim() || card.dataset.origName || '';
    const lookup = card.dataset.origName || name;
    const active = !!card.querySelector('[data-mcp="active"]')?.checked;
    const badgeEl = card.querySelector('.js-mcp-badges');
    if (badgeEl) badgeEl.innerHTML = renderRuntimeBadges(lookup, active);
    const detailEl = card.querySelector('.js-mcp-runtime-detail');
    if (detailEl) detailEl.innerHTML = renderRuntimeDetail(lookup);
  });
}

/* ---------- 事件绑定 ---------- */

function addChipFromInput(inputEl) {
  const val = inputEl.value.trim();
  if (!val) return false;
  const chip = document.createElement('span');
  chip.className = 'chip';
  chip.dataset.val = val;
  chip.innerHTML = `${escapeHtml(val)}<button type="button" data-del>${icon('x')}</button>`;
  inputEl.closest('.chips').insertBefore(chip, inputEl);
  inputEl.value = '';
  return true;
}

function bindForm(section) {
  if (section.dataset.mcpBound) return;
  section.dataset.mcpBound = '1';

  section.addEventListener('click', (e) => {
    if (e.target.closest('#btn-mcp-refresh-status')) {
      refreshRuntimeOnly(section, false).then(() => toast('已刷新 MCP 运行状态', 'info', 2000));
      return;
    }

    /* 连接方式切换 */
    const typeBtn = e.target.closest('[data-conntype]');
    if (typeBtn) {
      const card = typeBtn.closest('.mcp-card');
      const nextType = typeBtn.dataset.conntype;
      const fieldsBox = card.querySelector('.js-mcp-type-fields');
      if (fieldsBox.dataset.curType === nextType) return;

      /* 先把当前已填字段记入 extras，切回来还能恢复草稿 */
      const curSnap = readCardConfig(card, { keepBothTypes: true });
      cardExtras.set(card.dataset.cardId, curSnap);

      typeBtn.parentElement.querySelectorAll('button').forEach((b) => b.classList.remove('active'));
      typeBtn.classList.add('active');
      fieldsBox.dataset.curType = nextType;
      fieldsBox.innerHTML = renderFieldsForType(nextType, curSnap);
      refreshDirty();
      return;
    }

    /* 删除参数 chip */
    const delChip = e.target.closest('.chip [data-del]');
    if (delChip) {
      delChip.closest('.chip').remove();
      refreshDirty();
      return;
    }

    /* 点击 chips 空白处聚焦输入框 */
    const chipsBox = e.target.closest('[data-mcp="args-chips"]');
    if (chipsBox && e.target === chipsBox) {
      chipsBox.querySelector('input')?.focus();
      return;
    }

    /* 添加环境变量 / 请求头 */
    const addEnv = e.target.closest('[data-mcp="add-env"]');
    if (addEnv) {
      const list = addEnv.closest('.mcp-card').querySelector('[data-mcp="env-list"]');
      list.querySelector('.kv-empty')?.remove();
      const tmp = document.createElement('div');
      tmp.innerHTML = renderKvRow('env', '', '', true);
      const row = tmp.firstElementChild;
      list.appendChild(row);
      row.querySelector('[data-mcp="env-key"]').focus();
      refreshDirty();
      return;
    }

    const addHeader = e.target.closest('[data-mcp="add-header"]');
    if (addHeader) {
      const list = addHeader.closest('.mcp-card').querySelector('[data-mcp="headers-list"]');
      list.querySelector('.kv-empty')?.remove();
      const tmp = document.createElement('div');
      tmp.innerHTML = renderKvRow('header', '', '', true);
      const row = tmp.firstElementChild;
      list.appendChild(row);
      row.querySelector('[data-mcp="header-key"]').focus();
      refreshDirty();
      return;
    }

    /* 删除 KV 行 */
    const delKv = e.target.closest('[data-mcp="del-kv"]');
    if (delKv) {
      const row = delKv.closest('.mcp-kv-row');
      const kind = row.dataset.kvKind;
      const list = row.parentElement;
      row.remove();
      if (!list.querySelector('.mcp-kv-row')) {
        list.innerHTML = `<p class="muted kv-empty" style="margin:2px 0 10px">${kind === 'env' ? '未配置环境变量' : '未配置自定义请求头'}</p>`;
      }
      refreshDirty();
      return;
    }

    /* 复制服务卡片 */
    const copyBtn = e.target.closest('[data-mcp="copy"]');
    if (copyBtn) {
      const card = copyBtn.closest('.mcp-card');
      const baseName = card.querySelector('[data-mcp="name"]').value.trim() || 'mcp-server';
      const cfg = readCardConfig(card);
      /* 复制出的新服务不应继承 __KEEP__ 占位符（除非以原名作为 __prev_name__ 还原） */
      const newName = uniqueCardName(section, `${baseName}-copy`);
      const tmp = document.createElement('div');
      tmp.innerHTML = renderServerCard(newName, cfg, section.querySelectorAll('.mcp-card').length, card.dataset.origName || '');
      const newCard = tmp.firstElementChild;
      section.querySelector('.mcp-add-bar').before(newCard);
      newCard.scrollIntoView({ behavior: 'smooth', block: 'center' });
      toast('已复制 MCP 服务（点击保存后生效）', 'info');
      refreshDirty();
      return;
    }

    /* 删除服务卡片 */
    const delBtn = e.target.closest('[data-mcp="del"]');
    if (delBtn) {
      const card = delBtn.closest('.mcp-card');
      const name = card.querySelector('[data-mcp="name"]').value.trim() || '未命名服务';
      confirmDialog({
        title: '删除 MCP 服务',
        message: `确定从配置中移除 <b>${escapeHtml(name)}</b> 吗？（点击顶部保存后正式生效并断开连接）`,
        danger: true,
        confirmText: '移除',
      }).then((ok) => {
        if (!ok) return;
        cardExtras.delete(card.dataset.cardId);
        card.remove();
        refreshDirty();
      });
      return;
    }

    /* 新增本地进程服务 */
    if (e.target.closest('#btn-add-mcp-stdio')) {
      section.querySelector('#mcp-sections > .card')?.remove();
      const newName = uniqueCardName(section, 'new-mcp-server');
      const tmp = document.createElement('div');
      tmp.innerHTML = renderServerCard(newName, { command: 'npx', args: ['-y'], active: true }, section.querySelectorAll('.mcp-card').length, '');
      const newCard = tmp.firstElementChild;
      section.querySelector('.mcp-add-bar').before(newCard);
      newCard.scrollIntoView({ behavior: 'smooth', block: 'center' });
      newCard.querySelector('[data-mcp="name"]').select();
      refreshDirty();
      return;
    }

    /* 新增远程服务 */
    if (e.target.closest('#btn-add-mcp-remote')) {
      section.querySelector('#mcp-sections > .card')?.remove();
      const newName = uniqueCardName(section, 'new-remote-mcp');
      const tmp = document.createElement('div');
      tmp.innerHTML = renderServerCard(newName, { url: '', transport: 'sse', active: true }, section.querySelectorAll('.mcp-card').length, '');
      const newCard = tmp.firstElementChild;
      section.querySelector('.mcp-add-bar').before(newCard);
      newCard.scrollIntoView({ behavior: 'smooth', block: 'center' });
      newCard.querySelector('[data-mcp="name"]').select();
      refreshDirty();
    }
  });

  /* 参数输入框回车 / 退格处理 */
  section.addEventListener('keydown', (e) => {
    if (!e.target.matches('[data-mcp="args-chips"] input')) return;
    if (e.key === 'Enter') {
      e.preventDefault();
      if (addChipFromInput(e.target)) refreshDirty();
    } else if (e.key === 'Backspace' && !e.target.value) {
      const chips = e.target.closest('.chips').querySelectorAll('.chip');
      if (chips.length) {
        chips[chips.length - 1].remove();
        refreshDirty();
      }
    }
  });

  /* 失焦时把未按回车的残余参数自动收进 chip，避免用户忘按回车丢失参数 */
  section.addEventListener('focusout', (e) => {
    if (e.target.matches?.('[data-mcp="args-chips"] input') && e.target.value.trim()) {
      if (addChipFromInput(e.target)) refreshDirty();
    }
  });

  /* active 开关切换样式与文字 */
  section.addEventListener('change', (e) => {
    if (e.target.matches('[data-mcp="active"]')) {
      const card = e.target.closest('.mcp-card');
      const on = e.target.checked;
      card.classList.toggle('is-inactive', !on);
      const txt = card.querySelector('.js-active-text');
      if (txt) txt.textContent = on ? '已启用' : '已停用';
      if (!runtimeInfo.available) {
        const badgeEl = card.querySelector('.js-mcp-badges');
        const name = card.querySelector('[data-mcp="name"]')?.value.trim() || '';
        if (badgeEl) badgeEl.innerHTML = renderRuntimeBadges(name, on);
      }
    }
    refreshDirty();
  });

  section.addEventListener('input', refreshDirty);
}

function uniqueCardName(section, base) {
  const existing = new Set(
    Array.from(section.querySelectorAll('.mcp-card [data-mcp="name"]')).map((el) => el.value.trim())
  );
  if (!existing.has(base)) return base;
  let i = 2;
  while (existing.has(`${base}-${i}`)) i += 1;
  return `${base}-${i}`;
}

/* ---------- DOM → payload ---------- */

function readCardConfig(card, { keepBothTypes = false, withPrevMeta = false } = {}) {
  const base = kit.deepClone(cardExtras.get(card.dataset.cardId) || {});
  delete base.__prev_name__;

  const curType = card.querySelector('.js-mcp-type-fields')?.dataset.curType || 'stdio';
  const active = !!card.querySelector('[data-mcp="active"]')?.checked;

  if (curType === 'remote') {
    if (!keepBothTypes) {
      MANAGED_STDIO_KEYS.forEach((k) => delete base[k]);
    }
    base.url = card.querySelector('[data-mcp="url"]')?.value.trim() ?? '';
    const transport = card.querySelector('[data-mcp="transport"]')?.value || 'sse';
    if (transport === 'streamable_http') {
      base.transport = 'streamable_http';
    } else if (base.transport !== undefined) {
      base.transport = 'sse';
    }

    const timeoutRaw = card.querySelector('[data-mcp="timeout"]')?.value.trim();
    if (timeoutRaw) base.timeout = Number(timeoutRaw);
    else delete base.timeout;

    const sseReadRaw = card.querySelector('[data-mcp="sse_read_timeout"]')?.value.trim();
    if (sseReadRaw) base.sse_read_timeout = Number(sseReadRaw);
    else delete base.sse_read_timeout;

    const headers = {};
    card.querySelectorAll('[data-mcp="headers-list"] .mcp-kv-row').forEach((row) => {
      const k = row.querySelector('[data-mcp="header-key"]')?.value.trim();
      if (!k) return;
      headers[k] = row.querySelector('[data-mcp="header-val"]')?.value ?? '';
    });
    if (Object.keys(headers).length) base.headers = headers;
    else delete base.headers;
  } else {
    if (!keepBothTypes) {
      MANAGED_REMOTE_KEYS.forEach((k) => delete base[k]);
      if (base.type === 'sse') delete base.type;
    }
    base.command = card.querySelector('[data-mcp="command"]')?.value.trim() ?? '';
    const cwd = card.querySelector('[data-mcp="cwd"]')?.value.trim() ?? '';
    if (cwd) base.cwd = cwd;
    else delete base.cwd;

    const chipsBox = card.querySelector('[data-mcp="args-chips"]');
    const args = chipsBox
      ? Array.from(chipsBox.querySelectorAll('.chip')).map((c) => c.dataset.val ?? c.textContent.trim())
      : [];
    const pendingArg = chipsBox?.querySelector('input')?.value.trim();
    if (pendingArg) args.push(pendingArg);
    base.args = args;

    const env = {};
    card.querySelectorAll('[data-mcp="env-list"] .mcp-kv-row').forEach((row) => {
      const k = row.querySelector('[data-mcp="env-key"]')?.value.trim();
      if (!k) return;
      env[k] = row.querySelector('[data-mcp="env-val"]')?.value ?? '';
    });
    if (Object.keys(env).length) base.env = env;
    else delete base.env;
  }

  base.active = active;

  if (withPrevMeta) {
    const origName = card.dataset.origName;
    const curName = card.querySelector('[data-mcp="name"]')?.value.trim();
    if (origName && curName && origName !== curName) {
      base.__prev_name__ = origName;
    }
  }
  return base;
}

function buildPayload({ strict = false, withPrevMeta = false } = {}) {
  const topLevel = {};
  for (const [k, v] of Object.entries(formBase || {})) {
    if (k !== 'mcpServers') topLevel[k] = kit.deepClone(v);
  }
  const mcpServers = {};
  const cards = Array.from(document.querySelectorAll('#view-mcp .mcp-card'));
  const seen = new Set();

  for (let i = 0; i < cards.length; i += 1) {
    const card = cards[i];
    const name = card.querySelector('[data-mcp="name"]')?.value.trim() || '';
    if (!name) {
      if (strict) throw new Error(`第 ${i + 1} 个 MCP 服务的名称不能为空`);
      mcpServers[`__unnamed_${i + 1}__`] = readCardConfig(card, { withPrevMeta });
      continue;
    }
    if (seen.has(name)) {
      if (strict) throw new Error(`存在重复的 MCP 服务名称：${name}`);
    }
    seen.add(name);
    mcpServers[name] = readCardConfig(card, { withPrevMeta });
  }
  topLevel.mcpServers = mcpServers;
  return topLevel;
}

function refreshDirty() {
  if (!saveBar) return;
  try {
    const cur = mode === 'source'
      ? stripInternalMeta(JSON.parse(editor.getContent()))
      : buildPayload({ strict: false, withPrevMeta: false });
    saveBar.setDirty(kit.diffObjects(original, cur).length > 0);
  } catch {
    saveBar.setDirty(true);
  }
}

/* ---------- 源码模式 / 校验 / 保存 ---------- */

function renderSource(section) {
  const box = section.querySelector('#mcp-source-editor');
  box.innerHTML = '';
  let content;
  try {
    content = JSON.stringify(buildPayload({ strict: false, withPrevMeta: false }), null, 2);
  } catch {
    content = JSON.stringify(original, null, 2);
  }
  editor = createJsonEditor(box, {
    content,
    onChange: () => refreshDirty(),
  });
}

function currentPayload({ strict = true, withPrevMeta = false } = {}) {
  if (mode === 'source') {
    if (!editor || !editor.isValid()) throw new Error('源码存在 JSON 语法错误，请先修正');
    const parsed = JSON.parse(editor.getContent());
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('MCP 配置顶层必须是 JSON 对象');
    }
    if (!parsed.mcpServers || typeof parsed.mcpServers !== 'object' || Array.isArray(parsed.mcpServers)) {
      throw new Error('顶层必须包含 mcpServers 对象');
    }
    return parsed;
  }
  return buildPayload({ strict, withPrevMeta });
}

function validateBeforeSave(payload) {
  const servers = payload.mcpServers;
  if (!servers || typeof servers !== 'object' || Array.isArray(servers)) {
    throw new Error('mcpServers 必须是对象');
  }
  for (const [name, srv] of Object.entries(servers)) {
    if (!name.trim()) throw new Error('MCP 服务名称不能为空');
    if (!srv || typeof srv !== 'object' || Array.isArray(srv)) {
      throw new Error(`服务「${name}」的配置必须是对象`);
    }
    const active = srv.active !== false;
    const hasUrl = Object.prototype.hasOwnProperty.call(srv, 'url');
    const hasCmd = Object.prototype.hasOwnProperty.call(srv, 'command');
    if (!hasUrl && !hasCmd) {
      throw new Error(`服务「${name}」必须配置 command 或 url`);
    }
    if (hasUrl && !srv.command) {
      if (active) {
        const u = String(srv.url || '').trim();
        if (!u) throw new Error(`已启用的远程服务「${name}」必须填写 url`);
        if (!/^https?:\/\//i.test(u)) throw new Error(`服务「${name}」的 url 需以 http:// 或 https:// 开头`);
      }
    } else if (!String(srv.command || '').trim()) {
      throw new Error(`本地进程服务「${name}」的启动命令 command 不能为空`);
    }
  }
}

async function save() {
  const section = document.getElementById('view-mcp');
  let sendPayload;
  try {
    sendPayload = currentPayload({ strict: true, withPrevMeta: true });
    validateBeforeSave(sendPayload);
  } catch (e) {
    toast(e.message, 'error', 4500);
    return;
  }

  const cleanPayload = stripInternalMeta(sendPayload);
  const diffs = kit.diffObjects(original, cleanPayload);
  if (!diffs.length) {
    toast('当前没有需要保存的更改', 'info');
    return;
  }
  if (!(await kit.showDiffModal(diffs))) return;

  try {
    const res = await api.post('/mcp_config', { content: JSON.stringify(sendPayload, null, 2) });
    original = kit.deepClone(cleanPayload);
    formBase = kit.deepClone(cleanPayload);
    saveBar.setDirty(false);

    /* 更新卡片的 origName 基准 */
    if (section && mode === 'form') {
      section.querySelectorAll('.mcp-card').forEach((card) => {
        const curName = card.querySelector('[data-mcp="name"]')?.value.trim() || '';
        card.dataset.origName = curName;
      });
    }

    if (res.hot_reloaded) {
      toast('MCP 配置已保存，正在后台同步连接与工具…', 'success', 4000);
      clearRefreshTimers();
      if (section) {
        refreshTimers.push(setTimeout(() => refreshRuntimeOnly(section, true), 1200));
        refreshTimers.push(setTimeout(() => refreshRuntimeOnly(section, true), 3800));
      }
    } else {
      toast('MCP 配置已保存，已生成 .bak 备份', 'success');
      if (res.needs_restart) {
        await kit.needsRestartFlow('MCP 配置');
      }
    }
  } catch (e) {
    toast(`保存失败：${e.message}`, 'error', 5000);
  }
}

function formatSource() {
  if (mode !== 'source' || !editor) {
    toast('切换到源码模式后可格式化 JSON', 'info');
    return;
  }
  if (!editor.isValid()) {
    toast('JSON 存在语法错误，无法格式化', 'error');
    return;
  }
  const formatted = JSON.stringify(JSON.parse(editor.getContent()), null, 2);
  editor.setContent(formatted);
  toast('已格式化 JSON', 'success', 1800);
}

/* ---------- 加载 / 模式切换 / 生命周期 ---------- */

async function load() {
  const res = await api.get('/mcp_config');
  const parsed = res.valid ? JSON.parse(res.content) : { mcpServers: {} };
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    original = { mcpServers: {} };
  } else {
    if (!parsed.mcpServers || typeof parsed.mcpServers !== 'object' || Array.isArray(parsed.mcpServers)) {
      parsed.mcpServers = {};
    }
    original = parsed;
  }
  formBase = kit.deepClone(original);
  pathLabel = res.path;
  runtimeInfo = res.runtime || { available: false, preset_referenced: [], servers: {} };
}

async function init(section) {
  clearRefreshTimers();
  section.innerHTML = `<div class="card">${'<div class="skeleton skeleton-card"></div>'.repeat(2)}</div>`;
  await load();

  section.innerHTML = `
    <div id="mcp-savebar"></div>
    <div id="mcp-summary-wrap"></div>
    <div id="mcp-form-wrap"><div class="config-sections" id="mcp-sections"></div></div>
    <div id="mcp-source-wrap" class="hidden"><div id="mcp-source-editor"></div></div>`;

  saveBar = kit.renderSaveBar(section.querySelector('#mcp-savebar'), {
    pathLabel,
    onModeChange: switchMode,
    onFormat: formatSource,
    onSave: save,
    onDownload: () => {
      try {
        const clean = stripInternalMeta(currentPayload({ strict: false }));
        kit.downloadText('mcp_server.json', JSON.stringify(clean, null, 2));
      } catch (e) {
        toast(e.message, 'error');
      }
    },
    onRollback: async () => {
      const ok = await confirmDialog({
        title: '回滚 MCP 配置',
        message: '将把备份（.bak）写回 MCP 配置文件并同步运行状态，当前未保存的编辑会丢失。',
        danger: true,
        confirmText: '回滚',
      });
      if (!ok) return;
      try {
        const rb = await api.post('/config/rollback', { target: 'mcp' });
        toast(rb.mcp_reloaded ? '已回滚备份并触发热重载' : '已回滚到备份版本', 'success');
        mode = 'form';
        saveBar.setMode('form');
        await load();
        section.querySelector('#mcp-source-wrap').classList.add('hidden');
        section.querySelector('#mcp-form-wrap').classList.remove('hidden');
        renderForm(section);
        saveBar.setDirty(false);
        if (rb.mcp_reloaded) {
          clearRefreshTimers();
          refreshTimers.push(setTimeout(() => refreshRuntimeOnly(section, true), 1500));
        }
      } catch (e) {
        toast(`回滚失败：${e.message}`, 'error', 5000);
      }
    },
    onDiff: async () => {
      try {
        const clean = stripInternalMeta(currentPayload({ strict: false }));
        const diffs = kit.diffObjects(original, clean);
        if (!diffs.length) { toast('当前没有更改', 'info'); return; }
        await kit.showDiffModal(diffs);
      } catch (e) {
        toast(e.message, 'error');
      }
    },
  });

  mode = 'form';
  saveBar.setMode('form');
  renderForm(section);
  saveBar.setDirty(false);
}

function switchMode(next) {
  if (next === mode) return;
  const section = document.getElementById('view-mcp');
  const formWrap = section.querySelector('#mcp-form-wrap');
  const sourceWrap = section.querySelector('#mcp-source-wrap');

  if (next === 'source') {
    let dupErr = null;
    try {
      buildPayload({ strict: true });
    } catch (e) {
      dupErr = e;
    }
    if (dupErr) {
      toast(`切换源码模式前请先修正：${dupErr.message}`, 'error');
      saveBar.setMode('form');
      return;
    }
    renderSource(section);
    formWrap.classList.add('hidden');
    sourceWrap.classList.remove('hidden');
    mode = 'source';
    refreshDirty();
  } else {
    if (editor && !editor.isValid()) {
      toast('源码存在 JSON 语法错误，无法切回表单模式', 'error');
      saveBar.setMode('source');
      return;
    }
    if (editor) {
      try {
        const parsed = JSON.parse(editor.getContent());
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)
          || !parsed.mcpServers || typeof parsed.mcpServers !== 'object' || Array.isArray(parsed.mcpServers)) {
          toast('顶层必须包含 mcpServers 对象，无法切回表单模式', 'error');
          saveBar.setMode('source');
          return;
        }
        formBase = stripInternalMeta(parsed);
      } catch (e) {
        toast(`解析失败：${e.message}`, 'error');
        saveBar.setMode('source');
        return;
      }
    }
    sourceWrap.classList.add('hidden');
    formWrap.classList.remove('hidden');
    mode = 'form';
    renderForm(section);
    refreshDirty();
  }
}

function destroy() {
  clearRefreshTimers();
}

export const mcpView = { title: 'MCP 配置', init, destroy };
