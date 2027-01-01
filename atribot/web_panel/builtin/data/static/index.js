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
  0: '任何人（含黑名单）',
  1: '所有人',
  2: '管理员',
  3: 'Root',
};

const COMMAND_LEVELS = {
  0: { text: '任何人（含黑名单）', tone: 'teal' },
  1: { text: '所有人', tone: 'green' },
  2: { text: '管理员', tone: 'blue' },
  3: { text: 'Root', tone: 'purple' },
};

const PARAM_GROUPS = [
  ['positional', '位置参数'],
  ['option', '选项'],
  ['flag', '标志'],
];

function ensureStylesheet(ctx) {
  const id = 'atri-ext-data-style';
  if (document.getElementById(id)) return;
  const ver = encodeURIComponent(ctx?.assetVersion || ctx?.version || '1.0.0');
  const link = document.createElement('link');
  link.id = id;
  link.rel = 'stylesheet';
  link.href = `/static/ext/data/${ver}/style.css`;
  document.head.append(link);
}

function cmdBadge(text, tone = 'muted', className = '') {
  return el('span', {
    className: `cmd-badge is-${tone}${className ? ` ${className}` : ''}`,
    textContent: text,
  });
}

function fmtShortOption(value) {
  const s = String(value);
  return s.startsWith('-') ? s : `-${s}`;
}

function fmtLongOption(value) {
  const s = String(value);
  return s.startsWith('--') ? s : `--${s}`;
}

function commandParamSyntax(param) {
  const kind = param.kind || 'positional';
  if (kind === 'positional') {
    let name = param.metavar || param.name || '';
    if (param.multiple) name += '...';
    return name;
  }
  const parts = [];
  if (param.short_option) parts.push(fmtShortOption(param.short_option));
  if (param.long_option) parts.push(fmtLongOption(param.long_option));
  let text = parts.join(' / ') || param.name || '';
  if (kind === 'option') {
    const metavar = param.metavar || String(param.name || '').toUpperCase();
    text += ` ${param.multiple ? `${metavar}...` : metavar}`;
  }
  return text;
}

function commandParamRow(param) {
  const kind = param.kind || 'positional';
  const meta = el('span', { className: 'cmd-param-meta' });
  if (kind === 'flag') {
    meta.append(cmdBadge('标志', 'muted'));
  } else {
    meta.append(cmdBadge(param.required ? '必填' : '可选', param.required ? 'danger' : 'muted'));
  }
  if (param.data_type) meta.append(cmdBadge(String(param.data_type), 'type', 'cmd-param-type'));
  if (param.multiple) meta.append(cmdBadge('可多值', 'warning'));
  if (
    kind !== 'flag'
    && param.default !== null
    && param.default !== undefined
    && param.default !== ''
  ) {
    meta.append(el('span', { className: 'cmd-default', textContent: `默认: ${param.default}` }));
  }

  const desc = el('span', { className: 'cmd-param-desc' });
  if (param.description) desc.append(document.createTextNode(String(param.description)));
  if (Array.isArray(param.choices) && param.choices.length) {
    if (param.description) desc.append(document.createTextNode(' '));
    desc.append(el('span', { className: 'cmd-choices-label', textContent: '可选值：' }));
    const choices = el('span', { className: 'cmd-choices' });
    for (const choice of param.choices) choices.append(cmdBadge(String(choice), 'green'));
    desc.append(choices);
  }

  return el(
    'div',
    { className: 'cmd-param' },
    el('code', { className: 'cmd-param-syntax', textContent: commandParamSyntax(param) }),
    meta,
    desc,
  );
}

function commandCard(cmd, index) {
  const level = Number(cmd.authority_level ?? 1);
  const levelInfo = COMMAND_LEVELS[level] || { text: `Lv ${level}`, tone: 'muted' };
  const card = el('article', { className: 'cmd-card' });
  card.style.animationDelay = `${Math.min(index * 30, 300)}ms`;

  card.append(
    el(
      'div',
      { className: 'cmd-card-head' },
      el('span', { className: 'cmd-card-name', textContent: `/${cmd.name}` }),
      Number(cmd.cooldown) > 0 ? cmdBadge(`${cmd.cooldown}s 冷却`, 'warning') : null,
      el('span', { className: 'cmd-card-spacer' }),
      cmdBadge(levelInfo.text, levelInfo.tone),
    ),
    el('p', { className: 'cmd-desc', textContent: cmd.description || '无可用描述' }),
  );

  if (cmd.usage) {
    card.append(el('div', { className: 'cmd-usage', textContent: cmd.usage }));
  }

  if (Array.isArray(cmd.aliases) && cmd.aliases.length) {
    const aliasLine = el('div', { className: 'cmd-aliases' }, el('span', { className: 'cmd-meta-label', textContent: '别名：' }));
    for (const alias of cmd.aliases) aliasLine.append(cmdBadge(String(alias), 'muted'));
    card.append(aliasLine);
  }

  const params = Array.isArray(cmd.params) ? cmd.params : [];
  if (params.length) {
    const section = el('section', { className: 'cmd-section' }, el('div', { className: 'cmd-section-title', textContent: '参数' }));
    const knownKinds = new Set(PARAM_GROUPS.map(([kind]) => kind));
    const groups = [...PARAM_GROUPS];
    for (const param of params) {
      const kind = param.kind || 'positional';
      if (!knownKinds.has(kind)) {
        knownKinds.add(kind);
        groups.push([kind, kind]);
      }
    }
    for (const [kind, label] of groups) {
      const rows = params.filter((p) => (p.kind || 'positional') === kind);
      if (!rows.length) continue;
      section.append(el('div', { className: 'cmd-subsection-title', textContent: `${label} · ${rows.length}` }));
      for (const row of rows) section.append(commandParamRow(row));
    }
    card.append(section);
  }

  const examples = Array.isArray(cmd.examples) ? cmd.examples : [];
  if (examples.length) {
    const section = el('section', { className: 'cmd-section' }, el('div', { className: 'cmd-section-title', textContent: '示例' }));
    examples.forEach((example, i) => {
      section.append(
        el(
          'div',
          { className: 'cmd-example' },
          el('span', { className: 'cmd-example-index', textContent: String(i + 1) }),
          el('code', { className: 'cmd-example-text', textContent: String(example) }),
        ),
      );
    });
    card.append(section);
  }

  return card;
}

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
  ensureStylesheet(ctx);

  const searchInput = el('atri-input', {
    attrs: { placeholder: '搜索指令名、别名、说明或参数…' },
    style: 'min-width:240px;',
  });
  const levelSelect = el('atri-select', {
    attrs: { placeholder: '全部权限等级' },
    style: 'width:180px;',
  });
  levelSelect.options = Object.entries(LEVEL_LABELS).map(([value, label]) => ({ value, label }));

  const queryBtn = el('atri-button', {
    textContent: '查询',
    attrs: { size: 'sm', variant: 'primary' },
  });
  const summary = el('span', { className: 'cmd-summary' });

  const grid = el('div', { className: 'cmd-grid' });
  const emptyState = el(
    'div',
    { className: 'cmd-empty', hidden: true },
    el('div', { className: 'cmd-empty-title', textContent: '当前未加载任何指令' }),
    el('div', { className: 'cmd-empty-sub', textContent: '尝试调整搜索关键词或权限等级过滤' }),
  );

  const pagerInfo = el('span', { className: 'cmd-pager-info' });
  const prevBtn = el('atri-button', { textContent: '上一页', attrs: { size: 'sm' } });
  const nextBtn = el('atri-button', { textContent: '下一页', attrs: { size: 'sm' } });
  const jumpInput = el('input', {
    type: 'number',
    className: 'atri-table-page-jump',
    attrs: { min: '1', 'aria-label': '跳转页码' },
  });
  const jumpBtn = el('atri-button', {
    textContent: '跳转',
    attrs: { size: 'sm', variant: 'ghost' },
  });
  const jumpUnit = el('span', { textContent: '页' });
  const pager = el(
    'div',
    { className: 'cmd-pager' },
    pagerInfo,
    el(
      'div',
      { className: 'cmd-pager-btns' },
      prevBtn,
      nextBtn,
      el('span', { textContent: '跳至' }),
      jumpInput,
      jumpUnit,
      jumpBtn,
    ),
  );

  let cursorStack = [];
  let currentCursor = null;
  let nextCursor = '';
  let totalCount = null;
  let loading = false;
  let jumping = false;
  let requestSeq = 0;
  const PAGE_LIMIT = 50;

  const totalPagesOf = () => (
    totalCount !== null && totalCount >= 0
      ? Math.max(1, Math.ceil(totalCount / PAGE_LIMIT))
      : null
  );

  const updatePager = () => {
    const page = cursorStack.length + 1;
    const totalPages = totalPagesOf();
    const busy = loading || jumping;
    prevBtn.disabled = busy || cursorStack.length === 0;
    nextBtn.disabled = busy || !nextCursor;
    if (totalPages !== null) jumpInput.max = String(totalPages);
    else jumpInput.removeAttribute('max');
    jumpInput.value = String(page);
    jumpInput.disabled = busy;
    jumpBtn.disabled = busy;
    jumpUnit.textContent = totalPages !== null ? `页（共 ${totalPages} 页）` : '页';
    pagerInfo.textContent = loading
      ? '加载中…'
      : totalPages !== null
        ? `共 ${totalCount} 个指令 · 第 ${page} / ${totalPages} 页`
        : `第 ${page} 页${nextCursor ? ' · 还有更多' : ''}`;
  };

  const renderItems = (items) => {
    grid.replaceChildren(...items.map((cmd, index) => commandCard(cmd, index)));
    const hasItems = items.length > 0;
    grid.hidden = !hasItems;
    emptyState.hidden = hasItems;
    summary.textContent = `本页 ${items.length} 个指令`;
  };

  const load = async (cursor = null) => {
    const seq = ++requestSeq;
    loading = true;
    grid.classList.add('is-loading');
    updatePager();

    const qs = new URLSearchParams({ limit: String(PAGE_LIMIT) });
    if (cursor) qs.set('cursor', cursor);
    const lv = (levelSelect.value || '').trim();
    if (lv !== '') qs.set('authority_level', lv);
    const kw = (searchInput.value || '').trim();
    if (kw) qs.set('search', kw);

    try {
      const res = await ctx.api.getPage(`/commands?${qs.toString()}`);
      if (seq !== requestSeq) return;
      const items = Array.isArray(res?.data) ? res.data : Array.isArray(res?.items) ? res.items : [];
      const rawTotal = res?.meta?.page?.total;
      if (rawTotal !== null && rawTotal !== undefined && Number.isFinite(Number(rawTotal))) {
        totalCount = Math.max(0, Number(rawTotal));
      }
      currentCursor = cursor;
      nextCursor = res?.meta?.page?.next_cursor ?? res?.next_cursor ?? '';
      renderItems(items);
    } catch (err) {
      if (seq !== requestSeq) return;
      toast(err.message || '加载指令失败', { type: 'error' });
    } finally {
      if (seq === requestSeq) {
        loading = false;
        grid.classList.remove('is-loading');
        updatePager();
      }
    }
  };

  const resetAndLoad = () => {
    cursorStack = [];
    nextCursor = '';
    totalCount = null;
    load(null);
  };

  const jumpToPage = async (target) => {
    if (loading || jumping) return;
    const rawPage = Math.max(1, Math.floor(Number(target) || 1));
    const totalPages = totalPagesOf();
    const page = totalPages !== null ? Math.min(rawPage, totalPages) : rawPage;
    const currentPage = cursorStack.length + 1;
    if (page === currentPage) {
      updatePager();
      return;
    }
    if (page < currentPage) {
      const targetIdx = page - 1;
      const targetCursor = cursorStack[targetIdx] ?? null;
      cursorStack = cursorStack.slice(0, targetIdx);
      await load(targetCursor);
      return;
    }
    jumping = true;
    updatePager();
    try {
      while (cursorStack.length + 1 < page && nextCursor) {
        cursorStack.push(currentCursor);
        await load(nextCursor);
      }
    } finally {
      jumping = false;
      updatePager();
    }
  };

  nextBtn.addEventListener('click', () => {
    if (loading || jumping || !nextCursor) return;
    cursorStack.push(currentCursor);
    load(nextCursor);
  });
  prevBtn.addEventListener('click', () => {
    if (loading || jumping || !cursorStack.length) return;
    const prev = cursorStack.pop() ?? null;
    load(prev);
  });
  jumpBtn.addEventListener('click', () => jumpToPage(jumpInput.value));
  jumpInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      jumpToPage(jumpInput.value);
    }
  });
  queryBtn.addEventListener('click', resetAndLoad);
  searchInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      resetAndLoad();
    }
  });
  levelSelect.addEventListener('change', resetAndLoad);

  container.append(
    el(
      'atri-card',
      { attrs: { title: '已注册指令清单' } },
      el('div', { className: 'cmd-toolbar' }, searchInput, levelSelect, queryBtn, summary),
      grid,
      emptyState,
      pager,
    ),
  );
  resetAndLoad();
}

export const views = {
  'data-groups': { title: '群聊列表', mount: mountGroups },
  'data-users': { title: '用户与权限', mount: mountUsers },
  'data-messages': { title: '消息记录', mount: mountMessages },
  'data-commands': { title: '指令列表', mount: mountCommands },
};

export default views['data-groups'];
