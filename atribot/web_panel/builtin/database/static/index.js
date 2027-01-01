// M7.12 数据库控制台页：连接池状态条、左侧表列表与一键抽样查询、右侧 SQL 编辑器 + atri-table 结果集与表结构详情
import { ui } from '/static/sdk/index.js';

const { el, toast } = ui;

export default {
  async mount(container, ctx) {
    let tables = [];
    let selectedTable = '';
    const schemaCache = new Map();

    const statusBadge = el('span', {
      className: 'ext-badge',
      attrs: { 'data-status': 'unavailable' },
      textContent: '检查中…',
    });
    const readonlyBadge = el('span', {
      className: 'ext-badge',
      attrs: { 'data-status': 'loaded' },
      hidden: true,
      textContent: '只读模式',
    });
    const connMetaEl = el('span', { style: 'font-size:12px;color:var(--muted);' });
    const refreshBtn = el('atri-button', { textContent: '刷新状态与表', attrs: { size: 'sm' } });

    const tableListEl = el('div', {
      style: 'display:flex;flex-direction:column;gap:6px;max-height:calc(100vh - 260px);overflow:auto;',
    });

    const sqlEditor = el('atri-code-editor', {
      value: 'SELECT table_name\nFROM information_schema.tables\nWHERE table_schema = \'public\'\nORDER BY table_name\nLIMIT 50;',
      attrs: { rows: 8, label: 'SQL 语句（Ctrl+Enter 立即执行，最多返回前 500 行）', language: 'sql' },
    });
    const runSqlBtn = el('atri-button', {
      textContent: '执行 SQL (Ctrl+Enter)',
      attrs: { variant: 'primary' },
    });
    const resultInfoEl = el('span', { style: 'font-size:12px;color:var(--muted);' });
    const resultMount = el('div', { style: 'margin-top:10px;' });

    const schemaMount = el('div', {});

    const runQuery = async (sqlText) => {
      const sql = (sqlText ?? sqlEditor.value ?? '').trim();
      if (!sql) {
        toast('请输入要执行的 SQL 语句', { type: 'warning' });
        return;
      }
      runSqlBtn.loading = true;
      resultInfoEl.textContent = '执行中…';
      try {
        const res = await ctx.api.post('/query', { sql });
        resultMount.replaceChildren();
        if (!res.ok) {
          resultInfoEl.textContent = `执行失败 (${res.duration_ms ?? 0} ms)`;
          resultMount.append(
            el('pre', {
              style:
                'margin:0;padding:10px;border-radius:var(--radius);border:1px solid var(--danger);color:var(--danger);background:var(--surface-2);white-space:pre-wrap;font-size:12px;',
              textContent: res.error || '未知错误',
            }),
          );
          return;
        }

        if (res.kind === 'status') {
          resultInfoEl.textContent = `执行完成 (${res.duration_ms} ms)`;
          resultMount.append(
            el('div', {
              style: 'padding:10px 12px;border:1px solid var(--border);border-radius:var(--radius);font-family:monospace;',
              textContent: res.status || 'OK',
            }),
          );
          return;
        }

        const cols = Array.isArray(res.columns) ? res.columns : [];
        const rows = Array.isArray(res.rows) ? res.rows : [];
        resultInfoEl.textContent = `返回 ${res.row_count} 行${res.truncated ? `（已截断展示前 ${rows.length} 行）` : ''} · ${res.duration_ms} ms`;

        if (!cols.length) {
          resultMount.append(el('atri-empty', { attrs: { title: '查询结果为空 (0 行)' } }));
          return;
        }

        const tbl = el('atri-table', {
          attrs: { 'client-pager': '', 'page-size': '50' },
          columns: cols.map((c) => ({
            key: c,
            title: c,
            sortable: true,
            render: (v) =>
              el('span', {
                style: v === null ? 'color:var(--muted);font-style:italic;' : 'font-size:12px;word-break:break-word;',
                textContent: v === null ? 'NULL' : typeof v === 'object' ? JSON.stringify(v) : String(v),
              }),
          })),
          rows,
        });
        resultMount.append(tbl);
      } catch (err) {
        resultInfoEl.textContent = '';
        toast(err.message || 'SQL 执行请求失败', { type: 'error' });
      } finally {
        runSqlBtn.loading = false;
      }
    };

    runSqlBtn.addEventListener('click', () => runQuery());
    sqlEditor.addEventListener('keydown', (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key === 'Enter') {
        ev.preventDefault();
        runQuery();
      }
    });

    const renderTableSchema = (name, detail) => {
      const colTable = el('atri-table', {
        attrs: { 'row-key': 'column_name', 'client-pager': '', 'page-size': '50', 'empty-text': '暂无字段' },
        columns: [
          { key: 'column_name', label: '字段名', render: (v) => el('code', { style: 'font-weight:600;', textContent: String(v || '') }) },
          { key: 'udt_name', label: '类型' },
          { key: 'is_nullable', label: '可空', width: '80px' },
          { key: 'column_default', label: '默认值', render: (v) => el('code', { style: 'font-size:12px;', textContent: v == null ? '—' : String(v) }) },
        ],
        rows: detail?.columns || [],
      });

      const previewBtn = el('atri-button', {
        textContent: '在控制台查询前 50 行',
        attrs: { size: 'sm', variant: 'primary' },
        on: {
          click: () => {
            const q = `SELECT * FROM "${name}" LIMIT 50;`;
            sqlEditor.value = q;
            tabs.value = 'console';
            runQuery(q);
          },
        },
      });

      const idxItems = (detail?.indexes || []).map((idx) =>
        el('pre', {
          style: 'margin:0;padding:6px 8px;border:1px solid var(--border);border-radius:var(--radius);font-size:11px;white-space:pre-wrap;',
          textContent: `${idx.indexname}: ${idx.indexdef}`,
        }),
      );

      const countLabel = detail?.row_count_exact === false
        ? `约 ${Number(detail.row_count || 0).toLocaleString('zh-CN')} 行`
        : `精确行数 ${Number(detail.row_count || 0).toLocaleString('zh-CN')}`;

      schemaMount.replaceChildren(
        el(
          'div',
          { style: 'display:flex;flex-direction:column;gap:12px;' },
          el(
            'div',
            { style: 'display:flex;justify-content:space-between;align-items:center;' },
            el('span', { style: 'font-weight:600;', textContent: `表 "${detail.name}" · ${countLabel}` }),
            previewBtn,
          ),
          colTable,
          idxItems.length
            ? el('div', { style: 'display:flex;flex-direction:column;gap:6px;' }, el('div', { style: 'font-weight:600;font-size:13px;', textContent: '索引定义' }), ...idxItems)
            : null,
        ),
      );
    };

    const loadTableSchema = async (name, { force = false } = {}) => {
      selectedTable = name;
      renderTableList();
      if (!force && schemaCache.has(name)) {
        renderTableSchema(name, schemaCache.get(name));
        return;
      }
      schemaMount.replaceChildren(el('atri-spinner', { attrs: { label: '加载表结构…' } }));
      try {
        const detail = await ctx.api.get(`/tables/${encodeURIComponent(name)}`);
        schemaCache.set(name, detail);
        if (selectedTable === name) {
          renderTableSchema(name, detail);
        }
      } catch (err) {
        if (selectedTable === name) {
          schemaMount.replaceChildren(el('atri-empty', { attrs: { title: err.message || '读取表结构失败' } }));
        }
      }
    };

    const renderTableList = () => {
      tableListEl.replaceChildren();
      if (!tables.length) {
        tableListEl.append(el('atri-empty', { attrs: { title: '暂无数据表或数据库离线' } }));
        return;
      }
      for (const t of tables) {
        const active = t.table_name === selectedTable;
        tableListEl.append(
          el(
            'div',
            {
              style: `display:flex;flex-direction:column;gap:4px;padding:8px 10px;border-radius:var(--radius);cursor:pointer;transition:border-color 0.15s,background-color 0.15s;border:1px solid ${
                active ? 'var(--primary)' : 'var(--border)'
              };background:${active ? 'var(--surface-2)' : 'var(--surface)'};`,
              on: {
                click: () => {
                  tabs.value = 'schema';
                  loadTableSchema(t.table_name);
                },
              },
            },
            el(
              'div',
              { style: 'display:flex;justify-content:space-between;align-items:center;gap:6px;' },
              el('code', {
                style: 'font-weight:600;',
                textContent: t.table_name,
              }),
              el('span', { style: 'font-size:11px;color:var(--muted);', textContent: t.size_pretty || '' }),
            ),
            el(
              'div',
              { style: 'display:flex;justify-content:space-between;align-items:center;font-size:12px;color:var(--muted);' },
              el('span', { textContent: `${t.column_count} 列 · 约 ${Math.max(0, Number(t.row_estimate || 0))} 行` }),
              el('atri-button', {
                textContent: '抽样',
                attrs: { size: 'sm', variant: 'ghost' },
                on: {
                  click: (ev) => {
                    ev.stopPropagation();
                    const q = `SELECT * FROM "${t.table_name}" LIMIT 50;`;
                    sqlEditor.value = q;
                    tabs.value = 'console';
                    runQuery(q);
                  },
                },
              }),
            ),
          ),
        );
      }
    };

    const loadAll = async () => {
      refreshBtn.loading = true;
      schemaCache.clear();
      if (tables.length === 0) {
        tableListEl.replaceChildren(
          ...Array.from({ length: 5 }, () =>
            el('div', { className: 'atri-skeleton', style: 'height:54px;border-radius:var(--radius);' }),
          ),
        );
      }
      try {
        // 并行请求状态与表列表，避免先等 pg_database_size 再拉表列表造成左侧延迟
        const [st, tResp] = await Promise.all([
          ctx.api.get('/status'),
          ctx.api.get('/tables').catch(() => null),
        ]);
        readonlyBadge.hidden = !st?.readonly;
        if (st?.available) {
          statusBadge.setAttribute('data-status', 'loaded');
          statusBadge.textContent = '已连接';
          const poolStr = st.pool ? ` · 连接池 ${st.pool.in_use}/${st.pool.size} (max ${st.pool.max})` : '';
          connMetaEl.textContent = `${st.db_name || ''} @ ${st.host || ''}:${st.port || ''} · 体积 ${st.db_size || '—'}${poolStr}`;
          tables = Array.isArray(tResp?.tables) ? tResp.tables : [];
          renderTableList();
          if (tables.length && !selectedTable) {
            loadTableSchema(tables[0].table_name);
          }
        } else {
          statusBadge.setAttribute('data-status', 'failed');
          statusBadge.textContent = '不可用';
          connMetaEl.textContent = st?.reason || '数据库未连接';
          tables = [];
          renderTableList();
        }
      } catch (err) {
        toast(err.message || '加载数据库信息失败', { type: 'error' });
      } finally {
        refreshBtn.loading = false;
      }
    };

    refreshBtn.addEventListener('click', loadAll);

    const consolePane = el(
      'div',
      { dataset: { tab: 'console' }, style: 'margin-top:var(--space);display:flex;flex-direction:column;gap:10px;' },
      sqlEditor,
      el('div', { style: 'display:flex;justify-content:space-between;align-items:center;' }, resultInfoEl, runSqlBtn),
      resultMount,
    );

    const schemaPane = el(
      'div',
      { dataset: { tab: 'schema' }, hidden: true, style: 'margin-top:var(--space);' },
      schemaMount,
    );

    const tabs = el(
      'atri-tabs',
      {
        tabs: [
          { value: 'console', label: 'SQL 查询控制台' },
          { value: 'schema', label: '表结构与索引' },
        ],
        value: 'console',
      },
      consolePane,
      schemaPane,
    );

    const topCard = el(
      'atri-card',
      {},
      el(
        'atri-toolbar',
        {},
        el('div', { style: 'display:flex;align-items:center;gap:10px;flex-wrap:wrap;' }, statusBadge, readonlyBadge, connMetaEl),
        el('div', { slot: 'end' }, refreshBtn),
      ),
    );

    const mainLayout = el(
      'div',
      { style: 'display:grid;grid-template-columns:270px minmax(0, 1fr);gap:var(--space);align-items:start;' },
      el('atri-card', { attrs: { title: 'public 数据表' } }, tableListEl),
      el('atri-card', {}, tabs),
    );

    container.append(el('div', { style: 'display:flex;flex-direction:column;gap:var(--space);' }, topCard, mainLayout));
    await loadAll();
  },
};
