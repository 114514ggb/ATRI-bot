// M7.11 命令终端页：支持宿主机与沙盒多环境切换、Sec-WebSocket-Protocol 子协议鉴权、历史记录、Tab 补全、流式输出（纯 textContent 渲染）
import { API_BASE, auth, events, ui } from '/static/sdk/index.js';

const { el, toast } = ui;

const HIST_MAX = 200;
const MAX_LINES = 1500;
const TOKEN_STOP = /[\s|&;<>"']/;

export default {
  async mount(container, ctx) {
    let ws = null;
    let disposed = false;
    let connected = false;
    let busy = false;
    let isWin = false;
    let cwd = '';
    let home = '';
    let sep = '/';
    let user = '';
    let host = '';
    let autoScroll = true;
    let activeTarget = 'host'; // 'host' | 'sandbox:<env_id>'

    let history = [];
    try {
      history = JSON.parse(localStorage.getItem('atri.v2.term.history') || '[]');
      if (!Array.isArray(history)) history = [];
    } catch {
      history = [];
    }
    let histIdx = -1;
    let histDraft = '';

    let completeSeq = 0;
    let pendingComplete = null;
    let pingTimer = null;
    let reconnectTimer = null;
    let currentOutputBlock = null;

    const targetSelect = el('atri-select', {
      options: [{ value: 'host', label: '宿主机终端' }],
      value: 'host',
      style: 'min-width:240px;',
    });

    const statusBadge = el('span', {
      className: 'ext-badge',
      attrs: { 'data-status': 'unavailable' },
      textContent: '连接中…',
    });
    const cwdLabel = el('code', {
      style: 'font-size:12px;color:var(--muted);max-width:360px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;',
    });

    const autoScrollSwitch = el('atri-checkbox', {
      checked: true,
      attrs: { label: '自动贴底' },
    });
    const killBtn = el('atri-button', {
      textContent: '终止 (Ctrl+C)',
      attrs: { size: 'sm', variant: 'danger' },
      disabled: true,
    });
    const clearBtn = el('atri-button', {
      textContent: '清屏 (Ctrl+L)',
      attrs: { size: 'sm' },
    });
    const reconnectBtn = el('atri-button', {
      textContent: '重连',
      attrs: { size: 'sm' },
    });

    const outEl = el('div', {
      style: 'display:flex;flex-direction:column;gap:2px;',
    });
    const promptSpan = el('span', {
      style: 'color:#4ade80;font-weight:600;white-space:nowrap;user-select:none;',
      textContent: '$',
    });
    const cmdInput = el('input', {
      type: 'text',
      autocomplete: 'off',
      spellcheck: false,
      disabled: true,
      placeholder: '正在连接终端服务…',
      style:
        'flex:1;min-width:0;border:none;outline:none;background:transparent;color:#e5e7eb;font:inherit;padding:0;',
    });

    const scrollBox = el(
      'div',
      {
        style:
          'height:calc(100vh - 235px);min-height:380px;overflow:auto;padding:12px 14px;border-radius:var(--radius);background:#0f172a;color:#e5e7eb;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px;line-height:1.55;cursor:text;',
        on: {
          mouseup: () => {
            const sel = window.getSelection ? String(window.getSelection()) : '';
            if (!sel && !cmdInput.disabled) cmdInput.focus();
          },
          scroll: () => {
            autoScroll = scrollBox.scrollTop + scrollBox.clientHeight >= scrollBox.scrollHeight - 24;
            autoScrollSwitch.checked = autoScroll;
          },
        },
      },
      outEl,
      el('div', { style: 'display:flex;align-items:center;gap:8px;margin-top:4px;' }, promptSpan, cmdInput),
    );

    const trimLines = () => {
      while (outEl.childNodes.length > MAX_LINES) {
        outEl.removeChild(outEl.firstChild);
      }
    };

    const scrollToBottom = (force = false) => {
      if (force || autoScroll) {
        scrollBox.scrollTop = scrollBox.scrollHeight;
      }
    };

    const appendLine = (text, color = '#94a3b8') => {
      currentOutputBlock = null;
      const line = el('div', {
        style: `white-space:pre-wrap;word-break:break-word;color:${color};`,
        textContent: text,
      });
      outEl.append(line);
      trimLines();
      scrollToBottom();
    };

    const appendOutputChunk = (chunk) => {
      if (!currentOutputBlock) {
        currentOutputBlock = el('div', {
          style: 'white-space:pre-wrap;word-break:break-word;color:#e5e7eb;',
        });
        outEl.append(currentOutputBlock);
      }
      currentOutputBlock.append(document.createTextNode(chunk));
      trimLines();
      scrollToBottom();
    };

    const shortenCwd = (p) => {
      if (!home || !p) return p;
      const norm = (s) => (isWin ? s.toLowerCase().replace(/\//g, '\\') : s);
      const h = norm(home);
      const np = norm(p);
      if (np === h) return '~';
      if (np.startsWith(h + (isWin ? '\\' : '/'))) return '~' + p.slice(home.length);
      return p;
    };

    const promptText = () => {
      const sym = isWin ? '>' : '$';
      const who = user && host ? `${user}@${host}` : activeTarget;
      const where = shortenCwd(cwd) || '';
      return `${who} ${where} ${sym}`.trim();
    };

    const syncUiState = () => {
      promptSpan.textContent = promptText();
      cwdLabel.textContent = cwd;
      cwdLabel.title = cwd;
      killBtn.disabled = !busy || !connected;
      cmdInput.disabled = !connected;
      cmdInput.placeholder = connected ? (busy ? '命令执行中（Ctrl+C 可终止）…' : '输入命令并回车…') : '未连接终端服务';
      if (!connected) {
        statusBadge.setAttribute('data-status', 'failed');
        statusBadge.textContent = '已断开';
      } else if (busy) {
        statusBadge.setAttribute('data-status', 'unavailable');
        statusBadge.textContent = '执行中…';
      } else {
        statusBadge.setAttribute('data-status', 'loaded');
        statusBadge.textContent = '已连接';
      }
    };

    const sendWs = (payload) => {
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify(payload));
      }
    };

    const saveHistory = () => {
      try {
        localStorage.setItem('atri.v2.term.history', JSON.stringify(history.slice(-HIST_MAX)));
      } catch {
        // ignore
      }
    };

    const closeSocket = () => {
      clearInterval(pingTimer);
      clearTimeout(reconnectTimer);
      if (ws) {
        try {
          ws.onclose = null;
          ws.close(1000);
        } catch {
          // ignore
        }
        ws = null;
      }
      connected = false;
      busy = false;
      currentOutputBlock = null;
    };

    const buildWsUrl = () => {
      const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
      if (activeTarget.startsWith('sandbox:')) {
        const envId = activeTarget.slice('sandbox:'.length);
        return `${scheme}://${location.host}${API_BASE}/ext/terminal/ws/sandbox?env_id=${encodeURIComponent(envId)}`;
      }
      return `${scheme}://${location.host}${API_BASE}/ext/terminal/ws`;
    };

    const connect = () => {
      if (disposed || !auth.token) return;
      closeSocket();
      statusBadge.setAttribute('data-status', 'unavailable');
      statusBadge.textContent = '连接中…';

      const sock = new WebSocket(buildWsUrl(), ['atri.v1', `bearer.${auth.token}`]);
      ws = sock;

      sock.onopen = () => {
        clearInterval(pingTimer);
        pingTimer = setInterval(() => sendWs({ type: 'ping' }), 15000);
      };

      sock.onmessage = (ev) => {
        if (sock !== ws) return;
        let msg;
        try {
          msg = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (msg.type === 'hello') {
          connected = true;
          busy = false;
          isWin = Boolean(msg.isWindows);
          cwd = msg.cwd || '';
          home = msg.home || '';
          sep = msg.sep || (isWin ? '\\' : '/');
          user = msg.user || '';
          host = msg.host || '';
          syncUiState();
          appendLine(
            `[已连接 ${activeTarget === 'host' ? `宿主机 ${user}@${host} (${msg.platform || ''})` : activeTarget}] Tab 补全 · ↑↓ 历史 · Ctrl+C 终止 · Ctrl+L 清屏`,
            '#38bdf8',
          );
          cmdInput.focus();
        } else if (msg.type === 'output') {
          appendOutputChunk(msg.data || '');
        } else if (msg.type === 'exit') {
          busy = false;
          currentOutputBlock = null;
          if (typeof msg.cwd === 'string' && msg.cwd) cwd = msg.cwd;
          const dur = (msg.ms || 0) >= 1000 ? `${((msg.ms || 0) / 1000).toFixed(1)}s` : `${msg.ms || 0}ms`;
          const okCode = msg.code === 0;
          appendLine(
            `↳ ${okCode ? '完成' : `退出码 ${msg.code}`} · ${dur}`,
            okCode ? '#64748b' : '#f87171',
          );
          syncUiState();
          scrollToBottom(true);
          cmdInput.focus();
        } else if (msg.type === 'complete') {
          handleCompleteReply(msg);
        }
      };

      sock.onclose = (ev) => {
        if (sock !== ws) return;
        ws = null;
        clearInterval(pingTimer);
        connected = false;
        busy = false;
        syncUiState();
        if (disposed) return;
        if (ev.code === 4401) {
          auth.clear();
          events.dispatchEvent(new CustomEvent('logout', { detail: { reason: 'expired' } }));
          return;
        }
        if (ev.code === 4450) {
          appendLine('[沙盒环境未启动或不可用，请先在「沙盒环境」页启动该环境]', '#fbbf24');
          return;
        }
        if (ev.code === 4451) {
          appendLine('[当前沙盒后端不支持交互式终端]', '#fbbf24');
          return;
        }
        appendLine(`[连接已断开 (code=${ev.code})，3 秒后尝试自动重连…]`, '#fbbf24');
        reconnectTimer = setTimeout(() => connect(), 3000);
      };
    };

    const requestTabComplete = () => {
      if (!connected || busy || activeTarget !== 'host') return;
      const val = cmdInput.value;
      const pos = cmdInput.selectionStart ?? val.length;
      let start = pos;
      while (start > 0 && !TOKEN_STOP.test(val[start - 1])) start -= 1;
      const token = val.slice(start, pos);
      const before = val.slice(0, start).trim();
      const first = before.length === 0 || /[|&;]$/.test(before);

      let dir = '';
      let frag = token;
      if (!first) {
        const idx = Math.max(token.lastIndexOf('/'), token.lastIndexOf('\\'));
        if (idx >= 0) {
          dir = token.slice(0, idx + 1);
          frag = token.slice(idx + 1);
        }
      }
      const id = ++completeSeq;
      pendingComplete = { id, start, pos, dir };
      sendWs({ type: 'complete', id, first, dir, frag });
    };

    const handleCompleteReply = (msg) => {
      if (!pendingComplete || msg.id !== pendingComplete.id) return;
      const { start, pos, dir } = pendingComplete;
      pendingComplete = null;
      const items = Array.isArray(msg.items) ? msg.items : [];
      if (!items.length) return;

      if (items.length === 1) {
        const it = items[0];
        const inserted = dir + it.name + (it.dir ? sep : ' ');
        const val = cmdInput.value;
        cmdInput.value = val.slice(0, start) + inserted + val.slice(pos);
        const nextCursor = start + inserted.length;
        cmdInput.setSelectionRange(nextCursor, nextCursor);
      } else {
        appendLine(items.map((it) => (it.dir ? `${it.name}${sep}` : it.name)).join('  '), '#94a3b8');
      }
    };

    const execCommand = (raw) => {
      const cmd = raw.trim();
      if (!cmd) {
        appendLine(promptText(), '#4ade80');
        return;
      }
      if (!connected) {
        toast('终端未连接', { type: 'warning' });
        return;
      }
      if (busy) {
        appendLine('[已有命令在执行，请先等待完成或按 Ctrl+C 终止]', '#fbbf24');
        return;
      }
      appendLine(`${promptText()} ${cmd}`, '#4ade80');
      const lower = cmd.toLowerCase();
      cmdInput.value = '';
      if (lower === 'clear' || lower === 'cls') {
        outEl.replaceChildren();
        currentOutputBlock = null;
        return;
      }
      if (!history.length || history[history.length - 1] !== cmd) {
        history.push(cmd);
        if (history.length > HIST_MAX) history = history.slice(-HIST_MAX);
        saveHistory();
      }
      histIdx = -1;
      histDraft = '';
      busy = true;
      currentOutputBlock = null;
      syncUiState();
      sendWs({ type: 'exec', cmd });
    };

    cmdInput.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        execCommand(cmdInput.value);
      } else if (ev.key === 'Tab') {
        ev.preventDefault();
        requestTabComplete();
      } else if (ev.key === 'ArrowUp') {
        ev.preventDefault();
        if (!history.length) return;
        if (histIdx < 0) {
          histDraft = cmdInput.value;
          histIdx = history.length - 1;
        } else if (histIdx > 0) {
          histIdx -= 1;
        }
        cmdInput.value = history[histIdx] || '';
      } else if (ev.key === 'ArrowDown') {
        ev.preventDefault();
        if (histIdx < 0) return;
        if (histIdx < history.length - 1) {
          histIdx += 1;
          cmdInput.value = history[histIdx] || '';
        } else {
          histIdx = -1;
          cmdInput.value = histDraft;
        }
      } else if (ev.ctrlKey && (ev.key === 'c' || ev.key === 'C')) {
        const sel = window.getSelection ? String(window.getSelection()) : '';
        if (sel) return;
        ev.preventDefault();
        if (busy) {
          sendWs({ type: 'kill' });
        } else {
          appendLine(`${promptText()} ${cmdInput.value}^C`, '#94a3b8');
          cmdInput.value = '';
        }
      } else if (ev.ctrlKey && (ev.key === 'l' || ev.key === 'L')) {
        ev.preventDefault();
        outEl.replaceChildren();
        currentOutputBlock = null;
      }
    });

    autoScrollSwitch.addEventListener('change', (ev) => {
      autoScroll = Boolean(ev.detail?.checked ?? autoScrollSwitch.checked);
      if (autoScroll) scrollToBottom(true);
    });
    killBtn.addEventListener('click', () => {
      if (busy) sendWs({ type: 'kill' });
    });
    clearBtn.addEventListener('click', () => {
      outEl.replaceChildren();
      currentOutputBlock = null;
      cmdInput.focus();
    });
    reconnectBtn.addEventListener('click', () => connect());
    targetSelect.addEventListener('change', (ev) => {
      activeTarget = ev.detail?.value || targetSelect.value || 'host';
      outEl.replaceChildren();
      connect();
    });

    const loadTargets = async () => {
      try {
        const res = await ctx.api.get('/targets');
        const list = Array.isArray(res?.targets) ? res.targets : [];
        if (list.length) {
          targetSelect.options = list.map((t) => ({ value: t.id, label: t.label }));
        }
      } catch {
        // 保留默认 host
      }
    };

    const card = el(
      'atri-card',
      {},
      el(
        'atri-toolbar',
        {},
        el('div', { style: 'display:flex;align-items:center;gap:10px;flex-wrap:wrap;' }, targetSelect, statusBadge, cwdLabel),
        el('div', { slot: 'end', style: 'display:flex;align-items:center;gap:8px;flex-wrap:wrap;' }, autoScrollSwitch, killBtn, clearBtn, reconnectBtn),
      ),
      el('div', { style: 'margin-top:var(--space);' }, scrollBox),
    );

    container.append(card);
    await loadTargets();
    connect();

    return () => {
      disposed = true;
      closeSocket();
    };
  },
};
