/* 视图：沙盒环境工作台（按后端 type 直接切换 / 各后端独立配置编辑 / 启停控制 / 交互终端） */

import { api, wsUrl } from '../api.js';
import { icon, escapeHtml, confirmDialog, openModal, toast } from '../ui.js';
import { TERMINAL_HINT_SANDBOX } from '../copy.js';
import { createTerminal } from '../components/term-core.js';

let term = null;
let termEnvId = null;
let selectedType = null;
let lastSnap = null;
let pollTimer = null;
let refreshing = false;

const ALL_CAPABILITIES = [
  'filesystem',
  'shell',
  'python',
  'multimodal_read',
  'stateful_repl',
  'browser',
  'gpu',
  'host_access',
];

async function init(section) {
  term?.destroy();
  term = null;
  termEnvId = null;
  selectedType = null;
  lastSnap = null;

  section.innerHTML = `
    <div class="logs-toolbar" style="flex-wrap:wrap;gap:8px">
      <span style="display:flex;align-items:center;gap:8px;font-size:13px;font-weight:600">
        <span class="dot yellow js-dot"></span><span class="js-state">加载中…</span>
      </span>
      <span class="sb-type js-summary"></span>
      <span style="flex:1"></span>
      <button class="btn sm ghost js-sync-tools" title="重读配置并刷新所有后端的工具描述缓存">${icon('refresh')} 同步配置/缓存</button>
      <button class="btn sm ghost js-refresh">${icon('refresh')} 刷新</button>
    </div>

    <div class="js-env-grid" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:12px;margin-bottom:14px"></div>

    <div class="logs-toolbar js-detail-bar" style="display:none;margin-bottom:10px;flex-wrap:wrap;gap:8px">
      <strong class="js-sel-title" style="font-size:13px"></strong>
      <span class="sb-type js-sel-sub"></span>
      <span style="flex:1"></span>
      <button class="btn sm ghost js-set-default">${icon('star')} 切换到此环境 (type)</button>
      <button class="btn sm ghost js-edit-env">${icon('edit')} 配置此后端</button>
      <button class="btn sm ghost js-action" data-action="restart">${icon('refresh')} 重启</button>
      <button class="btn sm ghost js-action" data-action="stop">${icon('power')} 停止</button>
      <button class="btn sm primary js-action" data-action="start">${icon('activity')} 启动</button>
    </div>

    <div class="sb-status-card js-card" style="display:none"></div>
    <div class="sb-terminal-mount js-term-mount" style="display:none"></div>
    <div class="notice js-na" style="display:none"></div>`;

  const q = (sel) => section.querySelector(sel);

  q('.js-refresh').addEventListener('click', () => refresh(section));
  q('.js-sync-tools').addEventListener('click', (e) => syncTools(section, e.currentTarget));
  q('.js-set-default').addEventListener('click', () => switchType(section, selectedType));
  q('.js-edit-env').addEventListener('click', () => {
    const cur = currentEnvObj();
    if (cur) openBackendConfigModal(section, cur);
  });

  section.querySelectorAll('.js-action').forEach((btn) => {
    btn.addEventListener('click', () => doAction(section, selectedType, btn.dataset.action, btn));
  });

  q('.js-env-grid').addEventListener('click', (e) => {
    const card = e.target.closest('[data-env-id]');
    if (!card) return;
    const btype = card.dataset.envId;
    if (selectedType !== btype) {
      selectedType = btype;
      if (lastSnap) render(section, lastSnap);
    }
  });

  pollTimer = setInterval(() => refresh(section, true), 10000);
  await refresh(section);
}

function currentEnvObj() {
  if (!lastSnap || !Array.isArray(lastSnap.environments)) return null;
  return lastSnap.environments.find((e) => e.type === selectedType) || lastSnap.environments[0] || null;
}

async function refresh(section, silent = false) {
  if (refreshing) return;
  refreshing = true;
  try {
    const snap = await api.get('/sandbox/envs');
    lastSnap = snap;
    const envs = snap.environments || [];
    if (!selectedType || !envs.some((e) => e.type === selectedType)) {
      selectedType = snap.type || snap.active || (envs[0] && envs[0].type) || null;
    }
    render(section, snap);
  } catch (e) {
    if (!silent) toast(`获取沙盒状态失败：${e.message}`, 'error');
  } finally {
    refreshing = false;
  }
}

function render(section, snap) {
  const q = (sel) => section.querySelector(sel);
  const envs = Array.isArray(snap.environments) ? snap.environments : [];
  const activeEnv = envs.find((e) => e.is_active);

  const dot = q('.js-dot');
  dot.classList.remove('green', 'red', 'yellow');
  dot.classList.add(activeEnv && activeEnv.running ? 'green' : 'yellow');
  q('.js-state').textContent = `当前全局后端 (type): ${snap.type || snap.active || '-'}`;
  q('.js-summary').textContent = activeEnv
    ? (activeEnv.running ? '运行中' : activeEnv.auto_start === 'lazy' ? '按需待唤醒(Lazy)' : '未启动')
    : '';

  const grid = q('.js-env-grid');
  grid.innerHTML = envs
    .map((env) => {
      const isSel = env.type === selectedType;
      const dotCls = env.running ? 'green' : 'yellow';
      const statusTxt = env.running
        ? '运行中'
        : env.auto_start === 'lazy'
        ? '待唤醒(Lazy)'
        : '已停止';
      const caps = (env.capabilities_tags || [])
        .slice(0, 5)
        .map(
          (c) =>
            `<span style="font-size:11px;padding:1px 6px;border-radius:4px;background:var(--bg-subtle,rgba(127,127,127,.14))">${escapeHtml(c)}</span>`
        )
        .join(' ');
      const borderStyle = isSel
        ? 'border:1.5px solid var(--accent,#4f8cff);box-shadow:0 0 0 2px rgba(79,140,255,.12);'
        : 'border:1px solid var(--border,rgba(127,127,127,.22));';
      return `
        <div class="sb-status-card" data-env-id="${escapeHtml(env.type)}"
             style="cursor:pointer;padding:12px;margin:0;${borderStyle};transition:border-color .15s">
          <div style="display:flex;align-items:center;gap:6px;margin-bottom:6px">
            <span class="dot ${dotCls}"></span>
            <strong style="font-size:13px">${escapeHtml(env.type)}</strong>
            ${env.is_active ? `<span style="font-size:11px;color:var(--accent,#4f8cff);font-weight:600">★当前使用</span>` : ''}
            <span style="flex:1"></span>
            <span style="font-size:11px;opacity:.75">${escapeHtml(statusTxt)}</span>
          </div>
          <div style="font-size:12px;opacity:.85;margin-bottom:6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
            ${escapeHtml(env.display || '')} · <code>${escapeHtml(env.work_dir || '')}</code>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:4px;align-items:center">
            ${caps}
            <span style="flex:1"></span>
            ${env.running_jobs ? `<span style="font-size:11px;opacity:.8">任务:${env.running_jobs}</span>` : ''}
          </div>
        </div>`;
    })
    .join('');

  const cur = currentEnvObj();
  if (!cur) {
    q('.js-detail-bar').style.display = 'none';
    q('.js-card').style.display = 'none';
    q('.js-term-mount').style.display = 'none';
    term?.destroy();
    term = null;
    termEnvId = null;
    return;
  }

  q('.js-detail-bar').style.display = '';
  q('.js-sel-title').textContent = `选中后端：${cur.type} (${cur.display || cur.backend})`;
  q('.js-sel-sub').textContent = `策略: ${cur.auto_start}` + (cur.type !== 'local' ? ` · 空闲休眠: ${cur.idle_ttl_seconds}s` : '');
  q('.js-set-default').disabled = !!cur.is_active;
  q('.js-action[data-action="start"]').disabled = cur.running;
  q('.js-action[data-action="stop"]').disabled = !cur.running;
  q('.js-action[data-action="restart"]').disabled = !cur.running;

  const rows = Array.isArray(cur.rows) ? [...cur.rows] : [];
  rows.unshift(['能力标签', (cur.capabilities_tags || []).join(', ') || '无']);
  if (cur.idle_seconds !== null && cur.idle_seconds !== undefined && cur.type !== 'local') {
    rows.push(['当前空闲时长', `${cur.idle_seconds}s (阈值 ${cur.idle_ttl_seconds || '不休眠'}s)`]);
  }
  if (cur.last_error) {
    rows.push(['最近异常', cur.last_error]);
  }

  const card = q('.js-card');
  card.style.display = '';
  card.innerHTML = rows
    .map(
      ([label, value]) => `
      <div class="sb-row">
        <span class="sb-label">${escapeHtml(label)}</span>
        <span class="sb-value">${escapeHtml(value ?? '')}</span>
      </div>`
    )
    .join('');

  const caps = cur.capabilities || { start_stop: true, terminal: false };
  const mount = q('.js-term-mount');
  if (caps.terminal && cur.running) {
    q('.js-na').style.display = 'none';
    mount.style.display = '';
    if (!term || termEnvId !== cur.type) {
      term?.destroy();
      termEnvId = cur.type;
      mount.innerHTML = '';
      term = createTerminal(mount, {
        wsUrl: () => wsUrl(`/ws/sandbox-terminal?env_id=${encodeURIComponent(cur.type)}`),
        historyKey: `atri_sterm_history_${cur.type}`,
        allowComplete: false,
        banner: (info) => [
          `沙盒终端 [${cur.type}] · ${info.user}@${info.host} · ${info.platform || ''}`,
          TERMINAL_HINT_SANDBOX,
        ],
      });
    }
  } else {
    mount.style.display = 'none';
    term?.destroy();
    term = null;
    termEnvId = null;
    let reason = '';
    if (caps.terminal === false) {
      reason = `后端 "${escapeHtml(cur.type)}"（${escapeHtml(cur.display || cur.backend)}）不支持交互终端。`;
    } else if (!cur.running) {
      reason =
        cur.auto_start === 'lazy'
          ? `后端 "${escapeHtml(cur.type)}" 处于按需待唤醒状态（LLM 调用工具时会自动启动）；如需使用面板终端请点击上方「启动」。`
          : `后端 "${escapeHtml(cur.type)}" 已停止，启动后可连接其交互终端。`;
    }
    const na = q('.js-na');
    if (reason) {
      na.style.display = '';
      na.innerHTML = `${icon('info')}<div>${reason}</div>`;
    } else {
      na.style.display = 'none';
    }
  }
}

async function doAction(section, btype, action, btn) {
  if (!btype) return;
  if (action === 'stop') {
    const ok = await confirmDialog({
      title: `停止后端 ${btype}`,
      message: `停止后归属 <b>${escapeHtml(btype)}</b> 的后台命令将被终止（按需懒启动模式下次被调用仍可自动唤醒）。确定继续吗？`,
      confirmText: '停止',
      danger: true,
    });
    if (!ok) return;
  }
  const original = btn.innerHTML;
  btn.disabled = true;
  btn.classList.add('loading');
  try {
    const res = await api.post(`/sandbox/envs/${encodeURIComponent(btype)}/${action}`);
    const label = { start: '已启动', stop: '已停止', restart: '已重启' }[action];
    if (res.status === 'already_running') toast(`后端 ${btype} 已在运行中`, 'info');
    else if (res.status === 'already_stopped') toast(`后端 ${btype} 本就未在运行`, 'info');
    else toast(`后端 ${btype} ${label}`, 'success');
  } catch (e) {
    toast(`${e.message}`, 'error');
  } finally {
    btn.innerHTML = original;
    btn.classList.remove('loading');
    await refresh(section);
  }
}

async function switchType(section, btype) {
  if (!btype) return;
  try {
    await api.post('/sandbox/active', { type: btype });
    toast(`已将全局沙盒切换为 type="${btype}"`, 'success');
    await refresh(section);
  } catch (e) {
    toast(e.message, 'error');
  }
}

function openBackendConfigModal(section, envObj) {
  const btype = envObj.type;
  const cfg = envObj.config || {};
  const initCaps = new Set(envObj.capabilities_tags || []);

  const capChecks = ALL_CAPABILITIES.map(
    (c) => `
    <label style="display:inline-flex;align-items:center;gap:4px;margin-right:10px;font-size:12px">
      <input type="checkbox" name="cap" value="${c}" ${initCaps.has(c) ? 'checked' : ''}> ${c}
    </label>`
  ).join('');

  let specificFields = '';
  if (btype === 'docker') {
    specificFields = `
      <div>
        <label style="font-size:12px;display:block;margin-bottom:4px">Docker 镜像 (image)</label>
        <input class="input js-f-image" value="${escapeHtml(cfg.image || 'atri-sandbox:latest')}">
      </div>
      <div>
        <label style="font-size:12px;display:block;margin-bottom:4px">内存上限 (mem_limit)</label>
        <input class="input js-f-mem" value="${escapeHtml(cfg.mem_limit || '1024m')}">
      </div>
      <div>
        <label style="font-size:12px;display:block;margin-bottom:4px">网络模式 (network_mode)</label>
        <input class="input js-f-net" value="${escapeHtml(cfg.network_mode || 'bridge')}">
      </div>`;
  } else if (btype === 'local') {
    specificFields = `
      <div>
        <label style="font-size:12px;display:block;margin-bottom:4px">本地 Shell 程序（留空自动探测）</label>
        <input class="input js-f-shell" value="${escapeHtml(cfg.shell || '')}" placeholder="如 powershell / cmd / bash">
      </div>`;
  } else if (btype === 'e2b') {
    specificFields = `
      <div>
        <label style="font-size:12px;display:block;margin-bottom:4px">E2B 云端模板 (template)</label>
        <input class="input js-f-tpl" value="${escapeHtml(cfg.template || 'code-interpreter-v1')}">
      </div>
      <div>
        <label style="font-size:12px;display:block;margin-bottom:4px">E2B API Key（留空用环境变量）</label>
        <input class="input js-f-apikey" type="password" value="${escapeHtml(cfg.api_key || '')}">
      </div>`;
  }

  const bodyHtml = `
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
      <div>
        <label style="font-size:12px;display:block;margin-bottom:4px">启动策略</label>
        <select class="input js-f-autostart">
          <option value="lazy" ${(envObj.auto_start || 'lazy') === 'lazy' ? 'selected' : ''}>lazy（首次调用按需启动）</option>
          <option value="eager" ${envObj.auto_start === 'eager' ? 'selected' : ''}>eager（当前选中时随 Bot 预启动）</option>
          <option value="manual" ${envObj.auto_start === 'manual' ? 'selected' : ''}>manual（仅手动启动）</option>
        </select>
      </div>
      <div>
        <label style="font-size:12px;display:block;margin-bottom:4px">工作区路径（留空用默认）</label>
        <input class="input js-f-workdir" value="${escapeHtml(cfg.work_dir || '')}" placeholder="${btype === 'docker' ? '/workspace' : '留空走默认'}">
      </div>
      ${specificFields}
      <div style="grid-column:1 / -1">
        <label style="font-size:12px;display:block;margin-bottom:4px">预装依赖提示词（注入给 LLM 的环境库说明，留空用默认）</label>
        <input class="input js-f-hint" value="${escapeHtml(cfg.installed_hint || '')}" placeholder="如 numpy, pandas, playwright, ffmpeg...">
      </div>
      <div style="grid-column:1 / -1">
        <label style="font-size:12px;display:block;margin-bottom:4px">环境能力标签（决定自动激活哪些标准化 Feature 工具）</label>
        <div>${capChecks}</div>
      </div>
    </div>`;

  openModal({
    title: `配置后端 · sand_box.${btype}`,
    wide: true,
    bodyHtml,
    actions: [
      { label: '取消', class: 'ghost', onClick: ({ close }) => close() },
      {
        label: '保存并热生效',
        class: 'primary',
        onClick: async ({ close, el, btn }) => {
          const caps = Array.from(el.querySelectorAll('input[name="cap"]:checked')).map((i) => i.value);
          const nextCfg = {
            ...cfg,
            auto_start: el.querySelector('.js-f-autostart').value,
            work_dir: el.querySelector('.js-f-workdir').value.trim(),
            installed_hint: el.querySelector('.js-f-hint').value.trim(),
            capabilities: caps,
          };
          if (btype === 'docker') {
            nextCfg.image = el.querySelector('.js-f-image').value.trim() || 'python:3.12-slim';
            nextCfg.mem_limit = el.querySelector('.js-f-mem').value.trim() || '1024m';
            nextCfg.network_mode = el.querySelector('.js-f-net').value.trim() || 'bridge';
          } else if (btype === 'local') {
            nextCfg.shell = el.querySelector('.js-f-shell').value.trim();
          } else if (btype === 'e2b') {
            nextCfg.template = el.querySelector('.js-f-tpl').value.trim() || 'code-interpreter-v1';
            nextCfg.api_key = el.querySelector('.js-f-apikey').value.trim();
          }

          btn.disabled = true;
          try {
            await api.put(`/sandbox/backends/${encodeURIComponent(btype)}`, { config: nextCfg });
            toast(`后端 "${btype}" 配置已保存并刷新提示词缓存`, 'success');
            close();
            await refresh(section);
          } catch (e) {
            toast(e.message, 'error');
          } finally {
            btn.disabled = false;
          }
        },
      },
    ],
  });
}

async function syncTools(section, btn) {
  const original = btn.innerHTML;
  btn.disabled = true;
  btn.classList.add('loading');
  try {
    const res = await api.post('/sandbox/refresh-tools');
    const changed = res.changed_tools || [];
    toast(
      `已重读配置并刷新缓存（当前 type: ${res.active || '-'}，重载本地工具 ${changed.length} 个）`,
      'success'
    );
  } catch (e) {
    toast(`${e.message}`, 'error');
  } finally {
    btn.innerHTML = original;
    btn.classList.remove('loading');
    await refresh(section);
  }
}

function destroy() {
  clearInterval(pollTimer);
  pollTimer = null;
  term?.destroy();
  term = null;
  termEnvId = null;
}

export const sandboxView = { title: '沙盒环境', init, destroy };
