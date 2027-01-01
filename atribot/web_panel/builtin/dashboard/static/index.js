// 仪表盘视图：骨架屏 + 7 张数字滚动统计卡 + 双栏布局（垂直 Token 柱状图 + 运行状态卡片）
import { ui } from '/static/sdk/index.js';

const { el, toast } = ui;

const STAT_DEFS = [
  { key: 'groups', label: '群组总计', icon: 'group', tint: 'dash-tint-blue' },
  { key: 'users', label: '用户总计', icon: 'users', tint: 'dash-tint-teal' },
  { key: 'messages', label: '消息总数', icon: 'message', tint: 'dash-tint-purple' },
  { key: 'memories', label: '记忆条数', icon: 'memory', tint: 'dash-tint-orange' },
  { key: 'today_messages', label: '今日消息', icon: 'activity', tint: 'dash-tint-green' },
  { key: 'today_tokens', label: '今日 Token 消耗', icon: 'coins', tint: 'dash-tint-blue', compact: true },
  { key: 'active_contexts', label: '活跃会话', icon: 'clock', tint: 'dash-tint-teal' },
];

const STAT_ICONS = {
  group: '<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
  users: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
  message: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  memory: '<path d="M12 2a7 7 0 0 0-7 7c0 2.38 1.19 4.47 3 5.74V17a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2v-2.26c1.81-1.27 3-3.36 3-5.74a7 7 0 0 0-7-7z"/><path d="M9 21h6"/>',
  activity: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  coins: '<circle cx="8" cy="8" r="6"/><path d="M18.09 10.37A6 6 0 1 1 10.34 18"/><path d="M7 6h1v4"/><path d="m16.71 13.88.7.71-2.82 2.82"/>',
  clock: '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
};

function ensureStylesheet(ctx) {
  const id = 'atri-ext-dashboard-style';
  if (document.getElementById(id)) return;
  const ver = encodeURIComponent(ctx.assetVersion || ctx.version || '1.0.0');
  const link = document.createElement('link');
  link.id = id;
  link.rel = 'stylesheet';
  link.href = `/static/ext/dashboard/${ver}/style.css`;
  document.head.append(link);
}

function makeIcon(name) {
  const span = document.createElement('span');
  span.style.display = 'inline-flex';
  span.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${STAT_ICONS[name] || STAT_ICONS.activity}</svg>`;
  return span.firstElementChild;
}

function fmtPlain(n) {
  const v = Number(n ?? 0);
  return Number.isFinite(v) ? Math.round(v).toLocaleString('zh-CN') : '0';
}

function fmtTokens(n) {
  const v = Number(n ?? 0);
  if (!Number.isFinite(v)) return '0';
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K`;
  return Math.round(v).toLocaleString('zh-CN');
}

function countUp(node, target, { duration = 700, compact = false } = {}) {
  const end = Number(target ?? 0);
  const fmt = compact ? fmtTokens : fmtPlain;
  if (!Number.isFinite(end) || end <= 0) {
    node.textContent = fmt(0);
    return;
  }
  const start = performance.now();
  const frame = (now) => {
    const t = Math.min(1, (now - start) / duration);
    const eased = 1 - Math.pow(1 - t, 3);
    node.textContent = fmt(end * eased);
    if (t < 1) requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}

function statusPill(text, ok) {
  return el('span', {
    className: 'ext-badge',
    attrs: { 'data-status': ok ? 'loaded' : 'disabled' },
    textContent: text,
  });
}

function buildSkeleton() {
  const cards = el(
    'div',
    { className: 'dash-stat-cards' },
    ...STAT_DEFS.map(() =>
      el('div', { className: 'atri-skeleton', style: 'height:112px;border-radius:18px;' }),
    ),
  );
  const grid = el(
    'div',
    { className: 'dash-grid-2' },
    el('div', { className: 'dash-panel-card' }, el('div', { className: 'atri-skeleton', style: 'height:220px;' })),
    el('div', { className: 'dash-panel-card' }, el('div', { className: 'atri-skeleton', style: 'height:220px;' })),
  );
  return el('div', { className: 'dash-root' }, cards, grid);
}

export default {
  async mount(container, ctx) {
    ensureStylesheet(ctx);

    let timer = null;
    let tokenDays = 7;
    let firstLoad = true;

    try {
      const cfg = await ctx.getSettings();
      const d = Number(cfg?.values?.default_token_days);
      if (d >= 1 && d <= 30) tokenDays = d;
      const autoSec = Number(cfg?.values?.auto_refresh_seconds ?? 15);
      if (autoSec >= 5) {
        timer = setInterval(() => refreshAll(true), autoSec * 1000);
      }
    } catch {
      // 读取扩展设置失败时使用默认参数
    }

    container.replaceChildren(buildSkeleton());

    const daysSelect = el('atri-select', { style: 'width:116px;' });
    daysSelect.options = [
      { value: '7', label: '近 7 天' },
      { value: '14', label: '近 14 天' },
      { value: '30', label: '近 30 天' },
    ];
    daysSelect.value = String(tokenDays);

    const refreshBtn = el('atri-button', {
      textContent: '刷新数据',
      attrs: { size: 'sm', variant: 'ghost' },
    });

    const statNodes = new Map();
    const statsGrid = el(
      'div',
      { className: 'dash-stat-cards' },
      ...STAT_DEFS.map((def, idx) => {
        const valEl = el('div', { className: 'dash-stat-value', textContent: '0' });
        const card = el(
          'div',
          { className: 'dash-stat-card', style: `animation-delay:${idx * 55}ms;` },
          el('div', { className: `dash-stat-icon ${def.tint}` }, makeIcon(def.icon)),
          valEl,
          el('div', { className: 'dash-stat-label', textContent: def.label }),
        );
        statNodes.set(def.key, { valEl, compact: Boolean(def.compact) });
        return card;
      }),
    );

    const chartWrap = el('div');
    const chartTitle = el('h3', { className: 'dash-card-title', textContent: `近 ${tokenDays} 天 Token 消耗` });
    const chartCard = el(
      'div',
      { className: 'dash-panel-card hoverable', style: 'animation-delay:100ms;' },
      el(
        'div',
        { className: 'dash-card-head' },
        el(
          'div',
          {},
          chartTitle,
          el('p', {
            className: 'dash-card-sub',
            textContent: '按天统计的输入 + 输出总量（悬停柱体查看明细）',
          }),
        ),
        daysSelect,
      ),
      chartWrap,
    );

    const runtimeRows = el('div', { className: 'dash-status-rows' });
    const runtimeCard = el(
      'div',
      { className: 'dash-panel-card', style: 'animation-delay:180ms;' },
      el(
        'div',
        { className: 'dash-card-head' },
        el(
          'div',
          {},
          el('h3', { className: 'dash-card-title', textContent: '运行状态' }),
          el('p', { className: 'dash-card-sub', textContent: '服务与平台连接概况' }),
        ),
      ),
      runtimeRows,
      el('div', { className: 'dash-card-actions' }, refreshBtn),
    );

    const root = el(
      'div',
      { className: 'dash-root' },
      statsGrid,
      el('div', { className: 'dash-grid-2' }, chartCard, runtimeCard),
    );

    const renderTokenChart = (items) => {
      chartWrap.replaceChildren();
      chartTitle.textContent = `近 ${tokenDays} 天 Token 消耗`;
      if (!Array.isArray(items) || items.length === 0) {
        chartWrap.append(
          el('div', { className: 'dash-chart-empty', textContent: '暂无 Token 消耗记录' }),
        );
        return;
      }
      const maxTotal = Math.max(1, ...items.map((it) => Number(it.total_tokens || 0)));
      const cols = items.map((row, idx) => {
        const total = Number(row.total_tokens || 0);
        const prompt = Number(row.prompt_tokens || 0);
        const completion = Number(row.completion_tokens || 0);
        const cacheHit = Number(row.cache_hit_tokens || 0);
        const pct = Math.max(3, Math.round((total / maxTotal) * 100));

        const tip = el('span', {
          className: 'dash-bar-tip',
          textContent: `总计 ${fmtTokens(total)}（输入 ${fmtTokens(prompt)} / 输出 ${fmtTokens(completion)}${cacheHit ? ` / 缓存 ${fmtTokens(cacheHit)}` : ''}）`,
        });
        const bar = el(
          'div',
          {
            className: `dash-bar${total === 0 ? ' zero' : ''}`,
            style: `height:${pct}%;animation-delay:${idx * 55}ms;`,
          },
          tip,
        );
        return el(
          'div',
          { className: 'dash-bar-col' },
          bar,
          el('span', { className: 'dash-bar-date', textContent: String(row.date || '-').slice(-5) }),
        );
      });
      chartWrap.append(el('div', { className: 'dash-bar-chart' }, ...cols));
    };

    const renderRuntime = (st) => {
      runtimeRows.replaceChildren();
      const row = (labelNode, valueNode) =>
        el(
          'div',
          { className: 'dash-status-row' },
          el('span', { className: 'dash-status-k' }, labelNode),
          el('span', { className: 'dash-status-v' }, valueNode),
        );

      const accountStr = st.account_id
        ? `${st.account_name || 'ATRI'} (${st.account_id})`
        : '未登录 / 独立模式';

      runtimeRows.append(
        row(document.createTextNode('账号'), document.createTextNode(accountStr)),
        row(document.createTextNode('当前模型'), document.createTextNode(st.model || '-')),
        row(document.createTextNode('供应商'), document.createTextNode(st.supplier || '-')),
        row(document.createTextNode('运行时长'), document.createTextNode(st.uptime || '00:00:00')),
      );

      const platforms = Object.entries(st.platforms || {});
      if (platforms.length === 0) {
        runtimeRows.append(
          row(document.createTextNode('平台'), el('span', { style: 'color:var(--muted);font-weight:400;', textContent: '无' })),
        );
      } else {
        for (const [name, info] of platforms) {
          const dotColor = info?.is_connected ? 'green' : info?.is_started ? 'yellow' : 'red';
          const stateText = info?.is_connected ? '已连接' : info?.is_started ? '连接中' : '未连接';
          const keyFrag = document.createDocumentFragment();
          keyFrag.append(
            el('span', { className: `atri-dot ${dotColor}` }),
            document.createTextNode(`平台 · ${name}`),
          );
          runtimeRows.append(
            row(keyFrag, document.createTextNode(`${stateText} · ${info?.type || '-'}`)),
          );
        }
      }

      const modulesFrag = document.createDocumentFragment();
      modulesFrag.append(
        statusPill(st.database ? 'DB 就绪' : 'DB 离线', Boolean(st.database)),
        statusPill(st.sandbox ? '沙盒启用' : '沙盒关闭', Boolean(st.sandbox)),
        statusPill(st.mcp ? 'MCP 启用' : 'MCP 关闭', Boolean(st.mcp)),
        statusPill(st.rag ? 'RAG 开启' : 'RAG 关闭', Boolean(st.rag)),
      );
      runtimeRows.append(row(document.createTextNode('核心模块'), modulesFrag));
    };

    const loadTokens = async () => {
      const res = await ctx.api.get(`/stats/tokens?days=${encodeURIComponent(tokenDays)}`);
      renderTokenChart(res?.items || []);
    };

    const refreshAll = async (silent = false) => {
      if (!silent) refreshBtn.loading = true;
      try {
        const [st, stats, tokens] = await Promise.all([
          ctx.api.get('/status'),
          ctx.api.get('/stats'),
          ctx.api.get(`/stats/tokens?days=${encodeURIComponent(tokenDays)}`).catch(() => ({ items: [] })),
        ]);

        if (firstLoad) {
          container.replaceChildren(root);
        }

        for (const [key, { valEl, compact }] of statNodes.entries()) {
          const num = Number(stats?.[key] ?? 0);
          if (firstLoad) {
            countUp(valEl, num, { compact });
          } else {
            valEl.textContent = compact ? fmtTokens(num) : fmtPlain(num);
          }
        }
        firstLoad = false;

        renderRuntime(st || {});
        renderTokenChart(tokens?.items || []);
      } catch (err) {
        if (!silent) toast(err.message || '加载概览数据失败', { type: 'error' });
      } finally {
        refreshBtn.loading = false;
      }
    };

    refreshBtn.addEventListener('click', () => refreshAll(false));
    daysSelect.addEventListener('change', async (ev) => {
      tokenDays = Number(ev.detail?.value || daysSelect.value || 7);
      try {
        await loadTokens();
      } catch (err) {
        toast(err.message || '加载趋势失败', { type: 'error' });
      }
    });

    await refreshAll(false);

    return () => {
      if (timer) clearInterval(timer);
      timer = null;
    };
  },
};
