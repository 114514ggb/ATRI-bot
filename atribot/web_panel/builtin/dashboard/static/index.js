// M7.1 仪表盘视图：运行状态、数据统计卡片、平台适配器状态、每日 Token 柱状趋势（纯 DOM textContent 渲染）
import { ui } from '/static/sdk/index.js';

const { el, toast } = ui;

function formatNum(n) {
  const v = Number(n ?? 0);
  if (!Number.isFinite(v)) return '0';
  return v.toLocaleString('zh-CN');
}

function statBox(label, valueText, subText = '') {
  const valEl = el('div', {
    style: 'font-size:22px;font-weight:700;font-variant-numeric:tabular-nums;line-height:1.2;',
    textContent: valueText,
  });
  const subEl = el('div', {
    style: 'font-size:12px;color:var(--muted);min-height:1.2em;',
    textContent: subText,
  });
  const card = el(
    'div',
    {
      style:
        'padding:14px 16px;background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);display:flex;flex-direction:column;gap:4px;',
    },
    el('div', { style: 'font-size:12px;color:var(--muted);', textContent: label }),
    valEl,
    subEl,
  );
  return { card, valEl, subEl };
}

function statusPill(text, ok) {
  return el('span', {
    className: 'ext-badge',
    attrs: { 'data-status': ok ? 'loaded' : 'disabled' },
    textContent: text,
  });
}

export default {
  async mount(container, ctx) {
    let timer = null;
    let tokenDays = 7;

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

    const daysSelect = el('atri-select', { style: 'width:130px;' });
    daysSelect.options = [
      { value: '7', label: '近 7 天' },
      { value: '14', label: '近 14 天' },
      { value: '30', label: '近 30 天' },
    ];
    daysSelect.value = String(tokenDays);

    const refreshBtn = el('atri-button', {
      textContent: '立即刷新',
      attrs: { size: 'sm' },
    });

    const topBar = el(
      'atri-toolbar',
      {},
      el('span', { style: 'color:var(--muted);font-size:13px;', textContent: '实时运行概览与资源统计' }),
      el('div', { slot: 'end', style: 'display:flex;gap:8px;align-items:center;' }, refreshBtn),
    );

    // 统计数字网格
    const sMessages = statBox('累计消息', '-');
    const sTodayTokens = statBox('今日 Token', '-');
    const sGroups = statBox('收录群聊', '-');
    const sUsers = statBox('收录用户', '-');
    const sMemories = statBox('长期记忆', '-');
    const sContexts = statBox('24h 活跃会话', '-');

    const statsGrid = el(
      'div',
      {
        style:
          'display:grid;grid-template-columns:repeat(auto-fit, minmax(170px, 1fr));gap:var(--space);',
      },
      sMessages.card,
      sTodayTokens.card,
      sGroups.card,
      sUsers.card,
      sMemories.card,
      sContexts.card,
    );

    // 运行状态详情
    const runtimeBody = el('div', {
      style: 'display:grid;grid-template-columns:repeat(auto-fit, minmax(220px, 1fr));gap:10px;',
    });
    const runtimeCard = el('atri-card', { attrs: { title: '实例与核心服务状态' } }, runtimeBody);

    // 平台适配器表格
    const platformTable = el('atri-table', {
      attrs: { 'row-key': 'name', 'empty-text': '暂未配置平台适配器' },
    });
    platformTable.columns = [
      { key: 'name', label: '实例名称', sortable: true },
      { key: 'type', label: '连接类型 / 来源', width: '180px' },
      {
        key: 'is_started',
        label: '启动状态',
        width: '120px',
        render: (v) => statusPill(v ? '已启动' : '未启动', Boolean(v)),
      },
      {
        key: 'is_connected',
        label: '连接状态',
        width: '120px',
        render: (v) => statusPill(v ? '在线' : '离线', Boolean(v)),
      },
    ];
    const platformCard = el(
      'atri-card',
      { attrs: { title: '平台适配器', 'no-padding': '' } },
      platformTable,
    );

    // Token 趋势卡片
    const tokenListWrap = el('div', { style: 'display:flex;flex-direction:column;gap:8px;' });
    const tokenCard = el(
      'atri-card',
      { attrs: { title: 'Token 消耗趋势' } },
      el('div', { slot: 'actions' }, daysSelect),
      tokenListWrap,
    );

    const renderRuntime = (st) => {
      runtimeBody.replaceChildren();
      const accountStr = st.account_id
        ? `${st.account_name || 'ATRI'} (${st.account_id})`
        : '未登录 / 独立模式';
      const modelStr = st.model
        ? `${st.supplier ? `${st.supplier} / ` : ''}${st.model}`
        : '未配置';

      const kv = (k, vNode) =>
        el(
          'div',
          {
            style:
              'display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 10px;background:var(--surface-2);border-radius:var(--radius);',
          },
          el('span', { style: 'color:var(--muted);font-size:13px;', textContent: k }),
          vNode instanceof Node
            ? vNode
            : el('span', { style: 'font-weight:500;font-size:13px;', textContent: String(vNode) }),
        );

      runtimeBody.append(
        kv('机器人账号', accountStr),
        kv('主对话模型', modelStr),
        kv('面板运行时长', st.uptime || '00:00:00'),
        kv('数据库连接', statusPill(st.database ? '已就绪' : '未连接', Boolean(st.database))),
        kv(
          '代码沙盒',
          statusPill(
            st.sandbox ? `启用 (${st.sandbox_active || 'active'})` : '未启用',
            Boolean(st.sandbox),
          ),
        ),
        kv('MCP 服务', statusPill(st.mcp ? '已注册' : '未启动', Boolean(st.mcp))),
        kv('RAG 向量检索', statusPill(st.rag ? '开启' : '关闭', Boolean(st.rag))),
      );
    };

    const renderTokenChart = (items) => {
      tokenListWrap.replaceChildren();
      if (!Array.isArray(items) || items.length === 0) {
        tokenListWrap.append(
          el('atri-empty', {
            attrs: {
              title: '暂无 Token 统计数据',
              description: '数据库连接并产生模型调用后将在此展示每日消耗分布',
            },
          }),
        );
        return;
      }
      const maxTotal = Math.max(1, ...items.map((it) => Number(it.total_tokens || 0)));
      for (const row of items) {
        const total = Number(row.total_tokens || 0);
        const prompt = Number(row.prompt_tokens || 0);
        const completion = Number(row.completion_tokens || 0);
        const cacheHit = Number(row.cache_hit_tokens || 0);
        const pct = Math.min(100, Math.round((total / maxTotal) * 100));

        const barFill = el('div', {
          style: `height:100%;width:${pct}%;background:var(--primary);border-radius:4px;transition:width .2s;`,
        });
        const barTrack = el(
          'div',
          {
            style:
              'flex:1;height:10px;background:var(--surface-2);border-radius:4px;overflow:hidden;',
          },
          barFill,
        );

        tokenListWrap.append(
          el(
            'div',
            {
              style:
                'display:grid;grid-template-columns:64px 1fr 240px;align-items:center;gap:12px;font-size:13px;',
            },
            el('span', {
              style: 'font-variant-numeric:tabular-nums;color:var(--muted);',
              textContent: row.date || '-',
            }),
            barTrack,
            el('span', {
              style: 'text-align:right;font-variant-numeric:tabular-nums;font-size:12px;',
              textContent: `${formatNum(total)}（输入 ${formatNum(prompt)} / 输出 ${formatNum(completion)}${cacheHit ? ` / 缓存 ${formatNum(cacheHit)}` : ''}）`,
            }),
          ),
        );
      }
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
          ctx.api.get(`/stats/tokens?days=${encodeURIComponent(tokenDays)}`),
        ]);
        renderRuntime(st || {});

        const platEntries = Object.entries(st?.platforms || {}).map(([name, info]) => ({
          name,
          type: info?.type || '-',
          is_started: Boolean(info?.is_started),
          is_connected: Boolean(info?.is_connected),
        }));
        platformTable.rows = platEntries;

        sMessages.valEl.textContent = formatNum(stats?.messages);
        sMessages.subEl.textContent = `今日新增 ${formatNum(stats?.today_messages)}`;
        sTodayTokens.valEl.textContent = formatNum(stats?.today_tokens);
        sTodayTokens.subEl.textContent = `输入 ${formatNum(stats?.today_prompt_tokens)} · 输出 ${formatNum(stats?.today_completion_tokens)}`;
        sGroups.valEl.textContent = formatNum(stats?.groups);
        sUsers.valEl.textContent = formatNum(stats?.users);
        sMemories.valEl.textContent = formatNum(stats?.memories);
        sContexts.valEl.textContent = formatNum(stats?.active_contexts);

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

    const root = el(
      'div',
      { style: 'display:grid;gap:var(--space);' },
      topBar,
      statsGrid,
      runtimeCard,
      platformCard,
      tokenCard,
    );
    container.append(root);

    await refreshAll(false);

    return () => {
      if (timer) clearInterval(timer);
      timer = null;
    };
  },
};
