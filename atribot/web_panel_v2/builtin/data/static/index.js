// M7.4 数据浏览扩展：导出 views 映射四个页面（群聊列表 / 用户与权限 / 消息记录 / 指令列表），全部对接游标分页
import { ui } from '/static/sdk/index.js';

const { el, toast, confirm } = ui;

const PERM_LABELS = {
  root: { text: 'Root (3)', status: 'loaded' },
  administrator: { text: '管理员 (2)', status: 'loaded' },
  admin: { text: '管理员 (2)', status: 'loaded' },
  blacklist: { text: '黑名单 (0)', status: 'failed' },
  member: { text: '普通用户 (1)', status: 'disabled' },
};

const LEVEL_LABELS = {
  0: '0 · 无限制',
  1: '1 · 普通用户',
  2: '2 · 管理员',
  3: '3 · Root',
};

function mountGroups(container, ctx) {
  const searchInput = el('atri-input', {
    attrs: { placeholder: '搜索群号或群名称…' },
    style: 'min-width:220px;',
  });
  const queryBtn = el('atri-button', {
    textContent: '查询',
    attrs: { size: 'sm', variant: 'primary' },
  });

  const table = el('atri-table', {
    attrs: { 'row-key': 'group_id', 'page-size': '30', 'empty-text': '暂无群聊记录' },
  });
  table.columns = [
    { key: 'group_id', label: '群号', width: '180px' },
    { key: 'group_name', label: '群名称', render: (v) => v || '-' },
  ];
  table.loader = ({ cursor, limit }) => {
    const qs = new URLSearchParams({ limit: String(limit || 30) });
    if (cursor) qs.set('cursor', cursor);
    const kw = (searchInput.value || '').trim();
    if (kw) qs.set('search', kw);
    return ctx.api.getPage(`/groups?${qs.toString()}`);
  };

  const run = () => table.reload().catch((err) => toast(err.message || '查询群列表失败', { type: 'error' }));
  queryBtn.addEventListener('click', run);

  container.append(
    el(
      'atri-card',
      { attrs: { title: '已收录群聊', 'no-padding': '' } },
      el(
        'div',
        { style: 'padding:var(--space);border-bottom:1px solid var(--border);' },
        el('atri-toolbar', {}, searchInput, queryBtn),
      ),
      table,
    ),
  );
  run();
}

function mountUsers(container, ctx) {
  const searchInput = el('atri-input', {
    attrs: { placeholder: '搜索 QQ 号或昵称…' },
    style: 'min-width:220px;',
  });
  const queryBtn = el('atri-button', {
    textContent: '查询',
    attrs: { size: 'sm', variant: 'primary' },
  });

  const table = el('atri-table', {
    attrs: { 'row-key': 'user_id', 'page-size': '30', 'empty-text': '暂无用户记录' },
  });

  const doPerm = async (btn, row, action, label) => {
    const yes = await confirm({
      title: '修改用户权限',
      message: `确定对用户 ${row.nickname || ''} (${row.user_id}) 执行「${label}」吗？`,
      confirmText: label,
      danger: action === 'blacklist' || action === 'demote',
    });
    if (!yes) return;
    btn.loading = true;
    try {
      await ctx.api.put(`/users/${encodeURIComponent(row.user_id)}/permission`, { action });
      toast(`已执行：${label}`, { type: 'success' });
      await table.reload();
    } catch (err) {
      toast(err.message || '修改权限失败', { type: 'error' });
    } finally {
      btn.loading = false;
    }
  };

  table.columns = [
    { key: 'user_id', label: 'QQ 号', width: '150px' },
    { key: 'nickname', label: '昵称', render: (v) => v || '-' },
    {
      key: 'permission_type',
      label: '权限角色',
      width: '140px',
      render: (val, row) => {
        const key = row.is_root ? 'root' : String(val || 'member').toLowerCase();
        const info = PERM_LABELS[key] || PERM_LABELS.member;
        return el('span', {
          className: 'ext-badge',
          attrs: { 'data-status': info.status },
          textContent: info.text,
        });
      },
    },
    { key: 'last_updated', label: '最后活跃', width: '180px', render: (v) => v || '-' },
    {
      key: 'actions',
      label: '权限操作',
      align: 'right',
      width: '220px',
      render: (_v, row) => {
        if (row.is_root) {
          return el('span', { style: 'font-size:12px;color:var(--muted);', textContent: 'Root 账号不可变更' });
        }
        const bar = el('div', { style: 'display:inline-flex;gap:6px;flex-wrap:wrap;justify-content:flex-end;' });
        const role = String(row.permission_type || 'member').toLowerCase();

        if (role === 'blacklist') {
          const unbanBtn = el('atri-button', { textContent: '移出黑名单', attrs: { size: 'sm' } });
          unbanBtn.addEventListener('click', () => doPerm(unbanBtn, row, 'unblacklist', '移出黑名单'));
          bar.append(unbanBtn);
        } else {
          if (role === 'administrator' || role === 'admin') {
            const demoteBtn = el('atri-button', { textContent: '撤销管理员', attrs: { size: 'sm' } });
            demoteBtn.addEventListener('click', () => doPerm(demoteBtn, row, 'demote', '撤销管理员'));
            bar.append(demoteBtn);
          } else {
            const promoteBtn = el('atri-button', { textContent: '设为管理员', attrs: { size: 'sm' } });
            promoteBtn.addEventListener('click', () => doPerm(promoteBtn, row, 'promote', '设为管理员'));
            bar.append(promoteBtn);
          }
          const banBtn = el('atri-button', {
            textContent: '拉黑',
            attrs: { size: 'sm', variant: 'danger' },
          });
          banBtn.addEventListener('click', () => doPerm(banBtn, row, 'blacklist', '加入黑名单'));
          bar.append(banBtn);
        }
        return bar;
      },
    },
  ];

  table.loader = ({ cursor, limit }) => {
    const qs = new URLSearchParams({ limit: String(limit || 30) });
    if (cursor) qs.set('cursor', cursor);
    const kw = (searchInput.value || '').trim();
    if (kw) qs.set('search', kw);
    return ctx.api.getPage(`/users?${qs.toString()}`);
  };

  const run = () => table.reload().catch((err) => toast(err.message || '查询用户失败', { type: 'error' }));
  queryBtn.addEventListener('click', run);

  container.append(
    el(
      'atri-card',
      { attrs: { title: '用户列表与权限管理', 'no-padding': '' } },
      el(
        'div',
        { style: 'padding:var(--space);border-bottom:1px solid var(--border);' },
        el('atri-toolbar', {}, searchInput, queryBtn),
      ),
      table,
    ),
  );
  run();
}

function mountMessages(container, ctx) {
  const groupInput = el('atri-input', { attrs: { placeholder: '群号过滤' }, style: 'width:150px;' });
  const userInput = el('atri-input', { attrs: { placeholder: '用户 QQ 过滤' }, style: 'width:150px;' });
  const searchInput = el('atri-input', { attrs: { placeholder: '消息内容关键字…' }, style: 'min-width:200px;' });
  const queryBtn = el('atri-button', {
    textContent: '查询',
    attrs: { size: 'sm', variant: 'primary' },
  });

  const table = el('atri-table', {
    attrs: { 'row-key': 'sole_id', 'page-size': '50', 'empty-text': '暂无消息记录' },
  });
  table.columns = [
    { key: 'sole_id', label: '序号', width: '90px' },
    { key: 'time_str', label: '时间', width: '160px', render: (v) => v || '-' },
    {
      key: 'group_id',
      label: '会话',
      width: '140px',
      render: (v) => (v ? `群 ${v}` : '私聊'),
    },
    {
      key: 'sender',
      label: '发送者',
      width: '180px',
      render: (_v, row) => (row.nickname ? `${row.nickname} (${row.user_id})` : String(row.user_id ?? '-')),
    },
    {
      key: 'message_content',
      label: '内容',
      render: (v) =>
        el('div', {
          style: 'max-width:520px;white-space:pre-wrap;word-break:break-word;',
          textContent: v || '',
        }),
    },
  ];

  table.loader = ({ cursor, limit }) => {
    const qs = new URLSearchParams({ limit: String(limit || 50) });
    if (cursor) qs.set('cursor', cursor);
    const gid = (groupInput.value || '').trim();
    if (gid && /^\d+$/.test(gid)) qs.set('group_id', gid);
    const uid = (userInput.value || '').trim();
    if (uid && /^\d+$/.test(uid)) qs.set('user_id', uid);
    const kw = (searchInput.value || '').trim();
    if (kw) qs.set('search', kw);
    return ctx.api.getPage(`/messages?${qs.toString()}`);
  };

  const run = () => table.reload().catch((err) => toast(err.message || '查询消息失败', { type: 'error' }));
  queryBtn.addEventListener('click', run);

  container.append(
    el(
      'atri-card',
      { attrs: { title: '历史消息记录', 'no-padding': '' } },
      el(
        'div',
        { style: 'padding:var(--space);border-bottom:1px solid var(--border);' },
        el('atri-toolbar', {}, groupInput, userInput, searchInput, queryBtn),
      ),
      table,
    ),
  );
  run();
}

function mountCommands(container, ctx) {
  const searchInput = el('atri-input', {
    attrs: { placeholder: '搜索指令名、别名或说明…' },
    style: 'min-width:220px;',
  });
  const levelSelect = el('atri-select', {
    attrs: { placeholder: '全部权限等级' },
    style: 'width:160px;',
  });
  levelSelect.options = Object.entries(LEVEL_LABELS).map(([value, label]) => ({ value, label }));

  const queryBtn = el('atri-button', {
    textContent: '查询',
    attrs: { size: 'sm', variant: 'primary' },
  });

  const table = el('atri-table', {
    attrs: { 'row-key': 'name', 'page-size': '50', 'empty-text': '当前未加载任何指令' },
  });
  table.columns = [
    {
      key: 'name',
      label: '指令',
      width: '160px',
      render: (v) => el('span', { style: 'font:var(--font-mono);font-weight:600;', textContent: `/${v}` }),
    },
    {
      key: 'aliases',
      label: '别名',
      width: '160px',
      render: (arr) => (Array.isArray(arr) && arr.length ? arr.join('、') : '-'),
    },
    {
      key: 'authority_level',
      label: '所需权限',
      width: '130px',
      render: (lv) =>
        el('span', {
          className: 'ext-badge',
          attrs: { 'data-status': Number(lv) >= 2 ? 'unavailable' : 'loaded' },
          textContent: LEVEL_LABELS[lv] || String(lv),
        }),
    },
    { key: 'description', label: '说明', render: (v) => v || '-' },
    {
      key: 'usage',
      label: '用法',
      width: '240px',
      render: (v) => el('span', { style: 'font:var(--font-mono);color:var(--muted);', textContent: v || '' }),
    },
  ];

  table.loader = ({ cursor, limit }) => {
    const qs = new URLSearchParams({ limit: String(limit || 50) });
    if (cursor) qs.set('cursor', cursor);
    const lv = (levelSelect.value || '').trim();
    if (lv !== '') qs.set('authority_level', lv);
    const kw = (searchInput.value || '').trim();
    if (kw) qs.set('search', kw);
    return ctx.api.getPage(`/commands?${qs.toString()}`);
  };

  const run = () => table.reload().catch((err) => toast(err.message || '加载指令失败', { type: 'error' }));
  queryBtn.addEventListener('click', run);
  levelSelect.addEventListener('change', run);

  container.append(
    el(
      'atri-card',
      { attrs: { title: '已注册指令清单', 'no-padding': '' } },
      el(
        'div',
        { style: 'padding:var(--space);border-bottom:1px solid var(--border);' },
        el('atri-toolbar', {}, searchInput, levelSelect, queryBtn),
      ),
      table,
    ),
  );
  run();
}

export const views = {
  'data-groups': { title: '群聊列表', mount: mountGroups },
  'data-users': { title: '用户与权限', mount: mountUsers },
  'data-messages': { title: '消息记录', mount: mountMessages },
  'data-commands': { title: '指令列表', mount: mountCommands },
};

export default views['data-groups'];
