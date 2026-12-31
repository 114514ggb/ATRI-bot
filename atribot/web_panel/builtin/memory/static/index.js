// M7.3 长期记忆页：游标分页表格（atri-table）、多维筛选、单条编辑抽屉（atri-form）、批量删除、后台整理任务（jobs 实时进度）
import { ui } from '/static/sdk/index.js';

const { el, toast, confirm } = ui;

const CATEGORY_LABELS = {
  preference: '用户偏好 (preference)',
  fact: '事实记忆 (fact)',
  experience: '经历记忆 (experience)',
  emotion: '情感记忆 (emotion)',
  group_topic: '群聊话题 (group_topic)',
  knowledge: '通用知识 (knowledge)',
  domain: '领域知识 (domain)',
  guideline: '行为准则 (guideline)',
};

const CATEGORY_OPTIONS = Object.entries(CATEGORY_LABELS).map(([value, label]) => ({ value, label }));

function formatScope(row) {
  if (row.group_id === null || row.group_id === undefined) return '知识库';
  if (Number(row.group_id) === 0) return '私聊';
  return `群 ${row.group_id}`;
}

export default {
  async mount(container, ctx) {
    let activeJobId = '';
    let unsubJobs = null;

    const searchInput = el('atri-input', {
      attrs: { placeholder: '搜索记忆文本…' },
      style: 'min-width:200px;',
    });
    const categorySelect = el('atri-select', {
      attrs: { placeholder: '全部分类' },
      style: 'width:180px;',
    });
    categorySelect.options = CATEGORY_OPTIONS;

    const userInput = el('atri-input', {
      attrs: { placeholder: '用户 QQ 号' },
      style: 'width:140px;',
    });
    const filterBtn = el('atri-button', {
      textContent: '查询',
      attrs: { size: 'sm', variant: 'primary' },
    });
    const batchDelBtn = el('atri-button', {
      textContent: '批量删除',
      attrs: { size: 'sm', variant: 'danger' },
      disabled: true,
    });
    const consolidateBtn = el('atri-button', {
      textContent: '整理记忆',
      attrs: { size: 'sm' },
    });

    const jobBanner = el('div', {
      className: 'ext-notice',
      hidden: true,
    });

    const table = el('atri-table', {
      attrs: {
        'row-key': 'memory_id',
        selectable: 'multiple',
        'page-size': '30',
        'empty-text': '暂无符合条件的记忆记录',
      },
    });

    // 编辑抽屉
    const editDrawer = el('atri-drawer', {
      attrs: { title: '编辑记忆', width: '480px' },
    });
    const editForm = el('atri-form', {
      attrs: { 'show-dirty-banner': '', 'submit-text': '保存修改', 'reset-text': '还原' },
    });
    editForm.schema = {
      type: 'object',
      required: ['event', 'category', 'importance', 'credibility'],
      properties: {
        event: { type: 'string', title: '记忆内容', minLength: 1, 'x-widget': 'textarea' },
        category: {
          type: 'string',
          title: '分类',
          enum: Object.keys(CATEGORY_LABELS),
        },
        importance: { type: 'integer', title: '重要度 (1-10)', minimum: 1, maximum: 10, default: 5 },
        credibility: { type: 'integer', title: '可信度 (1-10)', minimum: 1, maximum: 10, default: 5 },
      },
    };
    editDrawer.append(editForm);
    let editingId = null;

    // 记忆整理对话框
    const jobDialog = el('atri-dialog', {
      attrs: { title: '提交记忆整理后台任务', width: '460px' },
    });
    const jobForm = el('atri-form', {
      attrs: { 'submit-text': '立即提交任务', 'reset-text': '重置默认' },
    });
    jobForm.schema = {
      type: 'object',
      properties: {
        cleanup_expired: {
          type: 'boolean',
          title: '先清理过期与低价值记忆',
          default: true,
        },
        recent_days: {
          type: 'integer',
          title: '扫描近期窗口（天）',
          minimum: 1,
          maximum: 365,
          default: 7,
        },
        threshold: {
          type: 'number',
          title: '余弦距离阈值 (0 ~ 2，越小越严格)',
          minimum: 0,
          maximum: 2,
          default: 0.15,
        },
        min_cluster_size: {
          type: 'integer',
          title: '最小成簇条数',
          minimum: 2,
          maximum: 50,
          default: 2,
        },
        use_llm_merge: {
          type: 'boolean',
          title: '使用 LLM 合并相似簇文本（耗时且消耗 Token）',
          default: false,
        },
      },
    };
    jobDialog.append(jobForm);

    table.loader = async ({ cursor, limit }) => {
      const qs = new URLSearchParams();
      qs.set('limit', String(limit || 30));
      if (cursor) qs.set('cursor', cursor);
      const cat = (categorySelect.value || '').trim();
      if (cat) qs.set('category', cat);
      const uid = (userInput.value || '').trim();
      if (uid && /^\d+$/.test(uid)) qs.set('user_id', uid);
      const kw = (searchInput.value || '').trim();
      if (kw) qs.set('search', kw);
      return ctx.api.getPage(`?${qs.toString()}`);
    };

    table.columns = [
      { key: 'memory_id', label: 'ID', width: '76px' },
      {
        key: 'category',
        label: '分类',
        width: '130px',
        render: (v) =>
          el('span', {
            className: 'ext-badge',
            textContent: v || 'fact',
          }),
      },
      {
        key: 'scope',
        label: '归属',
        width: '150px',
        render: (_v, row) => {
          const scope = formatScope(row);
          const uid = row.user_id ? ` · 用户 ${row.user_id}` : '';
          return `${scope}${uid}`;
        },
      },
      {
        key: 'event',
        label: '记忆文本',
        render: (v) =>
          el('div', {
            style: 'max-width:460px;white-space:pre-wrap;word-break:break-word;',
            textContent: v || '',
          }),
      },
      {
        key: 'quality',
        label: '重要/可信/命中',
        width: '130px',
        render: (_v, row) =>
          `${row.importance ?? '-'} / ${row.credibility ?? '-'} / ${row.access_count ?? 0}`,
      },
      {
        key: 'event_time_str',
        label: '时间',
        width: '156px',
        render: (v) => v || '-',
      },
      {
        key: 'actions',
        label: '操作',
        align: 'right',
        width: '136px',
        render: (_v, row) => {
          const editBtn = el('atri-button', {
            textContent: '编辑',
            attrs: { size: 'sm' },
            on: {
              click: () => {
                editingId = row.memory_id;
                editDrawer.title = `编辑记忆 #${row.memory_id}`;
                editForm.value = {
                  event: row.event || '',
                  category: row.category || 'fact',
                  importance: Number(row.importance ?? 5),
                  credibility: Number(row.credibility ?? 5),
                };
                editForm.markSaved();
                editDrawer.show();
              },
            },
          });
          const delBtn = el('atri-button', {
            textContent: '删除',
            attrs: { size: 'sm', variant: 'danger' },
            on: {
              click: async () => {
                const yes = await confirm({
                  title: '删除记忆',
                  message: `确定永久删除记忆 #${row.memory_id} 吗？`,
                  confirmText: '删除',
                  danger: true,
                });
                if (!yes) return;
                delBtn.loading = true;
                try {
                  await ctx.api.delete(`/${encodeURIComponent(row.memory_id)}`);
                  toast(`已删除记忆 #${row.memory_id}`, { type: 'success' });
                  await table.reload();
                } catch (err) {
                  toast(err.message || '删除失败', { type: 'error' });
                } finally {
                  delBtn.loading = false;
                }
              },
            },
          });
          return el('div', { style: 'display:inline-flex;gap:6px;' }, editBtn, delBtn);
        },
      },
    ];

    table.addEventListener('select', (ev) => {
      const keys = ev.detail?.keys || [];
      batchDelBtn.disabled = keys.length === 0;
      batchDelBtn.textContent = keys.length > 0 ? `批量删除 (${keys.length})` : '批量删除';
    });

    const doReload = async () => {
      table.selectedKeys = [];
      batchDelBtn.disabled = true;
      batchDelBtn.textContent = '批量删除';
      try {
        await table.reload();
      } catch (err) {
        toast(err.message || '查询记忆失败', { type: 'error' });
      }
    };

    filterBtn.addEventListener('click', doReload);
    categorySelect.addEventListener('change', doReload);

    batchDelBtn.addEventListener('click', async () => {
      const ids = (table.selectedKeys || []).map((k) => Number(k)).filter((n) => n > 0);
      if (!ids.length) return;
      const yes = await confirm({
        title: '批量删除记忆',
        message: `确定永久删除已选中的 ${ids.length} 条记忆吗？`,
        confirmText: '确认删除',
        danger: true,
      });
      if (!yes) return;
      batchDelBtn.loading = true;
      try {
        const res = await ctx.api.post('/batch-delete', { ids });
        toast(`已删除 ${res?.deleted ?? ids.length} 条记忆`, { type: 'success' });
        await doReload();
      } catch (err) {
        toast(err.message || '批量删除失败', { type: 'error' });
      } finally {
        batchDelBtn.loading = false;
      }
    });

    editForm.addEventListener('submit', async (ev) => {
      if (!editingId) return;
      try {
        await ctx.api.put(`/${encodeURIComponent(editingId)}`, ev.detail.value);
        editForm.markSaved();
        editDrawer.close();
        toast(`记忆 #${editingId} 已更新`, { type: 'success' });
        await table.reload();
      } catch (err) {
        toast(err.message || '更新失败', { type: 'error' });
      }
    });

    consolidateBtn.addEventListener('click', () => {
      jobDialog.show();
    });

    jobForm.addEventListener('submit', async (ev) => {
      try {
        const job = await ctx.api.post('/consolidate', ev.detail.value);
        activeJobId = job?.id || '';
        jobDialog.close();
        jobBanner.hidden = false;
        jobBanner.textContent = `整理任务已提交 (${activeJobId})：等待执行…`;
        toast('记忆整理后台任务已提交', { type: 'info' });
      } catch (err) {
        toast(err.message || '提交任务失败', { type: 'error' });
      }
    });

    unsubJobs = ctx.panelStream.subscribe('jobs', (job) => {
      if (!job || (activeJobId && job.id !== activeJobId) || job.kind !== 'memory.consolidate') {
        return;
      }
      activeJobId = job.id;
      jobBanner.hidden = false;
      const pct = typeof job.progress === 'number' ? ` (${Math.round(job.progress * 100)}%)` : '';
      if (job.status === 'succeeded') {
        jobBanner.textContent = `记忆整理任务 ${job.id} 已完成`;
        toast('记忆整理任务执行完成', { type: 'success' });
        table.reload().catch(() => {});
      } else if (job.status === 'failed') {
        jobBanner.textContent = `记忆整理任务 ${job.id} 失败：${job.error || '未知错误'}`;
        toast(`整理任务失败：${job.error || ''}`, { type: 'error' });
      } else if (job.status === 'cancelled') {
        jobBanner.textContent = `记忆整理任务 ${job.id} 已取消`;
      } else {
        jobBanner.textContent = `记忆整理中 [${job.status}]${pct}：${job.message || '处理中…'}`;
      }
    });

    const toolbar = el(
      'atri-toolbar',
      {},
      searchInput,
      categorySelect,
      userInput,
      filterBtn,
      el('div', { slot: 'end', style: 'display:flex;gap:8px;' }, consolidateBtn, batchDelBtn),
    );

    const card = el(
      'atri-card',
      { attrs: { title: '长期记忆库', 'no-padding': '' } },
      el('div', { style: 'padding:var(--space);border-bottom:1px solid var(--border);' }, toolbar),
      table,
    );

    container.append(
      el('div', { style: 'display:grid;gap:var(--space);' }, jobBanner, card, editDrawer, jobDialog),
    );

    await doReload();

    return () => {
      unsubJobs?.();
      unsubJobs = null;
    };
  },
};
