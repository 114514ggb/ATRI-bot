// M7.10 沙盒环境页：多环境（docker / local / e2b）状态卡片、激活切换、独立启停/重启、后端配置抽屉与后台 Shell 任务表
import { ui } from '/static/sdk/index.js';

const { el, toast, confirm } = ui;

const BACKEND_SCHEMAS = {
  docker: {
    type: 'object',
    properties: {
      enabled: { type: 'boolean', title: '启用该后端', default: true },
      display: { type: 'string', title: '展示名称（留空默认）', default: '' },
      image: { type: 'string', title: 'Docker 镜像名', default: 'python:3.12-slim' },
      work_dir: { type: 'string', title: '容器工作目录', default: '/workspace' },
      mem_limit: { type: 'string', title: '内存限制', default: '1024m' },
      network_mode: { type: 'string', title: '网络模式', default: 'bridge' },
      auto_start: { type: 'string', title: '启动策略', enum: ['lazy', 'eager', 'manual'], default: 'lazy' },
      idle_ttl_seconds: { type: 'integer', title: '空闲休眠秒数（0 沿用全局）', default: 0 },
    },
  },
  local: {
    type: 'object',
    properties: {
      enabled: { type: 'boolean', title: '启用该后端', default: true },
      display: { type: 'string', title: '展示名称（留空默认）', default: '' },
      work_dir: { type: 'string', title: '本机工作目录（留空默认 document/work）', default: '' },
      shell: { type: 'string', title: '指定 Shell 路径（留空自动探测）', default: '' },
      python_bin: { type: 'string', title: '指定 Python 解释器路径', default: '' },
      auto_start: { type: 'string', title: '启动策略', enum: ['lazy', 'eager', 'manual'], default: 'lazy' },
    },
  },
  e2b: {
    type: 'object',
    properties: {
      enabled: { type: 'boolean', title: '启用该后端', default: true },
      display: { type: 'string', title: '展示名称（留空默认）', default: '' },
      template: { type: 'string', title: 'E2B 模板 ID', default: 'code-interpreter-v1' },
      api_key: { type: 'string', format: 'password', title: 'E2B API Key（__KEEP__ 保留原密钥）', default: '' },
      work_dir: { type: 'string', title: '云端工作目录', default: '/home/user' },
      auto_start: { type: 'string', title: '启动策略', enum: ['lazy', 'eager', 'manual'], default: 'lazy' },
      idle_ttl_seconds: { type: 'integer', title: '空闲休眠秒数（0 沿用全局）', default: 0 },
    },
  },
};

export default {
  async mount(container, ctx) {
    let activeEnvId = '';
    let environments = [];

    const refreshBtn = el('atri-button', { textContent: '刷新状态', attrs: { size: 'sm' } });
    const syncToolsBtn = el('atri-button', {
      textContent: '重读配置并刷新沙盒工具',
      attrs: { size: 'sm', variant: 'primary' },
    });
    const openTermBtn = el('atri-button', {
      textContent: '打开终端页 →',
      attrs: { size: 'sm' },
      on: { click: () => { location.hash = '#/terminal'; } },
    });

    const cardsGrid = el('div', {
      style: 'display:grid;grid-template-columns:repeat(auto-fit, minmax(340px, 1fr));gap:var(--space);',
    });

    // 配置编辑抽屉
    const cfgDrawer = el('atri-drawer', { attrs: { title: '编辑后端参数', width: '500px' } });
    const cfgDrawerBody = el('div', {});
    const saveCfgBtn = el('atri-button', { textContent: '保存参数', attrs: { variant: 'primary' } });
    cfgDrawer.append(
      cfgDrawerBody,
      el(
        'div',
        { slot: 'footer', style: 'display:flex;justify-content:flex-end;gap:8px;' },
        el('atri-button', { textContent: '取消', on: { click: () => cfgDrawer.close() } }),
        saveCfgBtn,
      ),
    );
    let editingBackendType = '';
    let editingForm = null;
    let editingJson = null;

    const openEditDrawer = (env) => {
      editingBackendType = env.backend || env.env_id;
      cfgDrawer.title = `配置沙盒后端：${env.display || env.env_id}`;
      cfgDrawerBody.replaceChildren();
      const schema = BACKEND_SCHEMAS[editingBackendType];
      editingForm = null;
      editingJson = null;
      if (schema) {
        editingForm = el('atri-form', { schema, value: env.config || {} });
        cfgDrawerBody.append(editingForm);
      } else {
        editingJson = el('atri-json-editor', {
          value: JSON.stringify(env.config || {}, null, 2),
          attrs: { rows: 14, label: '后端配置 JSON' },
        });
        cfgDrawerBody.append(editingJson);
      }
      cfgDrawer.show();
    };

    saveCfgBtn.addEventListener('click', async () => {
      let patch = {};
      if (editingForm) {
        if (!editingForm.validate()) return;
        patch = editingForm.value || {};
      } else if (editingJson) {
        if (!editingJson.isValidJson) {
          toast('JSON 格式不正确', { type: 'error' });
          return;
        }
        patch = editingJson.parsedValue || {};
      }
      saveCfgBtn.loading = true;
      try {
        await ctx.api.put(`/backends/${encodeURIComponent(editingBackendType)}`, { config: patch });
        toast(`已保存后端 ${editingBackendType} 配置并持久化`, { type: 'success' });
        cfgDrawer.close();
        await loadAll();
      } catch (err) {
        toast(err.message || '保存配置失败', { type: 'error' });
      } finally {
        saveCfgBtn.loading = false;
      }
    });

    const invokeEnvAction = async (btn, envId, action, label) => {
      btn.loading = true;
      try {
        await ctx.api.post(`/envs/${encodeURIComponent(envId)}/${action}`);
        toast(`${envId} 已执行${label}`, { type: 'success' });
        await loadAll();
      } catch (err) {
        toast(err.message || `${label}失败`, { type: 'error' });
      } finally {
        btn.loading = false;
      }
    };

    const renderEnvCards = () => {
      cardsGrid.replaceChildren();
      if (!environments.length) {
        cardsGrid.append(
          el(
            'atri-card',
            {},
            el('atri-empty', {
              attrs: {
                title: '沙盒管理器未就绪',
                description: '当前处于独立开发模式或 SandboxManager 未启动。',
              },
            }),
          ),
        );
        return;
      }

      for (const env of environments) {
        const isActive = env.env_id === activeEnvId;
        const isRunning = Boolean(env.running);
        const rows = Array.isArray(env.rows) ? env.rows : [];

        const activateBtn = el('atri-button', {
          textContent: isActive ? '当前默认环境' : '设为默认环境',
          attrs: { size: 'sm', ...(isActive ? {} : { variant: 'primary' }) },
          disabled: isActive || !env.enabled,
          on: {
            click: async () => {
              activateBtn.loading = true;
              try {
                await ctx.api.post('/active', { env_id: env.env_id });
                toast(`已将全局激活沙盒切换为 ${env.env_id}`, { type: 'success' });
                await loadAll();
              } catch (err) {
                toast(err.message || '切换失败', { type: 'error' });
              } finally {
                activateBtn.loading = false;
              }
            },
          },
        });

        const startBtn = el('atri-button', {
          textContent: '启动',
          attrs: { size: 'sm' },
          disabled: isRunning || !env.enabled,
          on: { click: () => invokeEnvAction(startBtn, env.env_id, 'start', '启动') },
        });
        const stopBtn = el('atri-button', {
          textContent: '停止',
          attrs: { size: 'sm' },
          disabled: !isRunning,
          on: { click: () => invokeEnvAction(stopBtn, env.env_id, 'stop', '停止') },
        });
        const restartBtn = el('atri-button', {
          textContent: '重启',
          attrs: { size: 'sm' },
          disabled: !env.enabled,
          on: { click: () => invokeEnvAction(restartBtn, env.env_id, 'restart', '重启') },
        });
        const editBtn = el('atri-button', {
          textContent: '参数',
          attrs: { size: 'sm' },
          on: { click: () => openEditDrawer(env) },
        });

        const infoList = el(
          'div',
          { style: 'display:grid;grid-template-columns:110px minmax(0, 1fr);gap:6px 10px;font-size:12px;' },
          ...rows.flatMap((r) => [
            el('span', { style: 'color:var(--muted);', textContent: r.label || r[0] || '' }),
            el('code', {
              style: 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap;',
              textContent: String(r.value ?? r[1] ?? '—'),
            }),
          ]),
        );

        const badgeRow = el(
          'div',
          { style: 'display:flex;gap:6px;align-items:center;margin-bottom:10px;flex-wrap:wrap;' },
          el('span', {
            className: 'ext-badge',
            attrs: { 'data-status': isRunning ? 'loaded' : 'disabled' },
            textContent: isRunning ? '运行中' : env.enabled ? '未启动/休眠' : '已禁用',
          }),
          isActive
            ? el('span', { className: 'ext-badge', attrs: { 'data-status': 'loaded' }, textContent: '全局激活 (active)' })
            : null,
          el('span', { className: 'atri-tag-chip', textContent: `backend: ${env.backend}` }),
        );

        const card = el(
          'atri-card',
          {
            attrs: { title: `${env.display || env.env_id} (${env.env_id})` },
            style: isActive ? 'border-color:var(--primary);' : '',
          },
          badgeRow,
          infoList,
          el(
            'div',
            { slot: 'footer', style: 'display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;' },
            activateBtn,
            el('div', { style: 'display:flex;gap:6px;' }, startBtn, stopBtn, restartBtn, editBtn),
          ),
        );
        cardsGrid.append(card);
      }
    };

    // 后台 Shell 任务表
    const jobsTable = el('atri-table', {
      attrs: { 'row-key': 'shell_id', 'client-pager': '', 'page-size': '20', 'empty-text': '暂无后台任务' },
      columns: [
        { key: 'shell_id', title: '任务 ID', width: '130px', render: (v) => el('code', { textContent: String(v || '') }) },
        { key: 'env_id', title: '环境', width: '100px' },
        {
          key: 'status',
          title: '状态',
          width: '110px',
          render: (v) =>
            el('span', {
              className: 'ext-badge',
              attrs: { 'data-status': v === 'running' ? 'loaded' : v === 'failed' ? 'failed' : 'disabled' },
              textContent: String(v || ''),
            }),
        },
        {
          key: 'command',
          title: '命令',
          render: (v) => el('code', { style: 'font-size:12px;word-break:break-all;', textContent: String(v || '') }),
        },
        {
          key: 'tail',
          title: '近期输出尾部',
          render: (v) =>
            el('pre', {
              style: 'margin:0;font-size:11px;max-height:64px;overflow:auto;white-space:pre-wrap;',
              textContent: String(v || '—'),
            }),
        },
        {
          key: 'op',
          title: '操作',
          width: '90px',
          align: 'right',
          render: (_v, row) =>
            el('atri-button', {
              textContent: '终止',
              attrs: { size: 'sm', variant: 'danger' },
              disabled: row.status !== 'running',
              on: {
                click: async () => {
                  const okKill = await confirm({
                    title: '终止后台任务',
                    message: `确定强制终止任务 ${row.shell_id} 吗？`,
                    confirmText: '终止',
                    danger: true,
                  });
                  if (!okKill) return;
                  try {
                    await ctx.api.post(`/jobs/${encodeURIComponent(row.shell_id)}/kill`);
                    toast(`已终止 ${row.shell_id}`, { type: 'success' });
                    await loadJobs();
                  } catch (err) {
                    toast(err.message || '终止失败', { type: 'error' });
                  }
                },
              },
            }),
        },
      ],
    });

    const loadJobs = async () => {
      try {
        const res = await ctx.api.get('/jobs?include_finished=true');
        jobsTable.rows = Array.isArray(res?.jobs) ? res.jobs : [];
      } catch {
        jobsTable.rows = [];
      }
    };

    const loadAll = async () => {
      refreshBtn.loading = true;
      try {
        const snap = await ctx.api.get('/envs');
        activeEnvId = snap?.active || '';
        environments = Array.isArray(snap?.environments) ? snap.environments : [];
        renderEnvCards();
        await loadJobs();
      } catch (err) {
        toast(err.message || '读取沙盒状态失败', { type: 'error' });
      } finally {
        refreshBtn.loading = false;
      }
    };

    refreshBtn.addEventListener('click', loadAll);
    syncToolsBtn.addEventListener('click', async () => {
      syncToolsBtn.loading = true;
      try {
        const res = await ctx.api.post('/refresh-tools');
        toast(
          `已刷新沙盒配置与工具（激活环境：${res?.active || '—'}，工具变更 ${(res?.changed_tools || []).length} 项）`,
          { type: 'success' },
        );
        await loadAll();
      } catch (err) {
        toast(err.message || '刷新失败', { type: 'error' });
      } finally {
        syncToolsBtn.loading = false;
      }
    });

    const topCard = el(
      'atri-card',
      {},
      el(
        'atri-toolbar',
        {},
        el('span', { style: 'font-size:13px;color:var(--muted);', textContent: '管理代码沙盒运行实例与全局激活后端' }),
        el('div', { slot: 'end', style: 'display:flex;gap:8px;flex-wrap:wrap;' }, openTermBtn, refreshBtn, syncToolsBtn),
      ),
    );

    const jobsCard = el('atri-card', { attrs: { title: '后台 Shell 命令任务 (ShellJobManager)' } }, jobsTable);

    container.append(
      el('div', { style: 'display:flex;flex-direction:column;gap:var(--space);' }, topCard, cardsGrid, jobsCard),
      cfgDrawer,
    );
    await loadAll();
  },
};
