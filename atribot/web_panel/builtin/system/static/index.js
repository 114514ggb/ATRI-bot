// M7.14 系统控制页：展示进程环境与已注册 DI 服务，并提供带二次确认的优雅关闭（不提供重启）
import { ui } from '/static/sdk/index.js';

const { el, toast, confirm } = ui;

function formatUptime(sec) {
  const s = Math.max(0, Number(sec || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${h} 小时 ${m} 分 ${r} 秒`;
  if (m > 0) return `${m} 分 ${r} 秒`;
  return `${r} 秒`;
}

export default {
  async mount(container, ctx) {
    const infoGrid = el('div', {
      style: 'display:grid;grid-template-columns:140px minmax(0, 1fr);gap:8px 12px;font-size:13px;',
    });
    const servicesWrap = el('div', { style: 'display:flex;flex-wrap:wrap;gap:6px;' });
    const refreshBtn = el('atri-button', { textContent: '刷新信息', attrs: { size: 'sm' } });

    const stopBtn = el('atri-button', {
      textContent: '优雅关闭 Bot 进程',
      attrs: { variant: 'danger' },
    });

    const loadInfo = async () => {
      refreshBtn.loading = true;
      try {
        const info = await ctx.api.get('/info');
        const rows = [
          ['进程 PID', String(info?.pid ?? '—')],
          ['Python 版本', info?.python_version || '—'],
          ['操作系统', `${info?.platform || ''} (${info?.system || ''})`],
          ['工作目录', info?.cwd || '—'],
          ['面板运行时长', formatUptime(info?.panel_uptime_seconds)],
          [
            '当前登录账号',
            info?.account?.id ? `${info.account.name || ''} (${info.account.id})` : '未连接平台或未获取',
          ],
          ['已注册服务数', `${info?.service_count ?? 0} 个`],
        ];
        infoGrid.replaceChildren(
          ...rows.flatMap(([k, v]) => [
            el('span', { style: 'color:var(--muted);', textContent: k }),
            el('code', { style: 'word-break:break-all;', textContent: v }),
          ]),
        );

        servicesWrap.replaceChildren(
          ...(info?.services || []).map((name) => el('code', { className: 'atri-tag-chip', textContent: name })),
        );
      } catch (err) {
        toast(err.message || '读取系统信息失败', { type: 'error' });
      } finally {
        refreshBtn.loading = false;
      }
    };

    refreshBtn.addEventListener('click', loadInfo);

    stopBtn.addEventListener('click', async () => {
      const okStop = await confirm({
        title: '确认关闭 ATRI-bot 进程',
        message:
          '将向当前进程发送 SIGINT（等同于终端按 Ctrl+C），依次优雅回收面板、定时任务、平台适配器、消息队列、MCP、沙盒与数据库连接池。关闭后需在服务器终端手动重新启动，是否确认立即关闭？',
        confirmText: '确认立即关闭',
        danger: true,
      });
      if (!okStop) return;
      stopBtn.loading = true;
      try {
        await ctx.api.post('/stop');
        stopBtn.disabled = true;
        toast('已发送优雅关闭指令，Bot 正在回收资源并退出…', { type: 'warning' });
      } catch (err) {
        toast(err.message || '发送关闭指令失败', { type: 'error' });
        stopBtn.loading = false;
      }
    });

    const infoCard = el(
      'atri-card',
      { attrs: { title: '进程与运行环境' } },
      el('div', { slot: 'actions' }, refreshBtn),
      infoGrid,
    );

    const servicesCard = el(
      'atri-card',
      { attrs: { title: 'DI 容器已注册服务清单' } },
      servicesWrap,
    );

    const dangerCard = el(
      'atri-card',
      { attrs: { title: '进程生命周期控制' } },
      el(
        'div',
        { style: 'display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;' },
        el(
          'div',
          { style: 'display:flex;flex-direction:column;gap:4px;max-width:680px;' },
          el('div', { style: 'font-weight:600;', textContent: '优雅停止 ATRI-bot' }),
          el('div', {
            style: 'font-size:12px;color:var(--muted);line-height:1.5;',
            textContent:
              '为保证沙盒容器、MCP 子进程与数据库连接池按严格逆序回收，面板仅提供「优雅关闭」而不提供进程内硬重启；退出后请通过 systemd / Docker / tmux 重新拉起进程。',
          }),
        ),
        stopBtn,
      ),
    );

    container.append(
      el('div', { style: 'display:flex;flex-direction:column;gap:var(--space);' }, infoCard, servicesCard, dangerCard),
    );
    await loadInfo();
  },
};
