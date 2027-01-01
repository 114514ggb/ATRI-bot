// 数据表格（M5.8）：排序（本地或外部）、行选择、空态/加载态、游标分页对接。
//
// columns: [{ key, label, sortable?, width?, align?: 'left'|'center'|'right', render?: (value, row, idx) => Node | string }]
// rows:    Array<object>
// selectable: '' | 'single' | 'multiple'
// row-key: 默认 'id'（也可用 rowKeyFn 自定义）
// 分页：
//   1) 受控模式：设置 nextCursor / hasPrev，监听 page 事件 { action: 'next'|'prev'|'reset', cursor }
//   2) 数据源模式：设置 loader = async ({ cursor, limit, sortBy, sortDir }) => ({ data, meta } | { items, next_cursor })
//      调用 table.reload() 即可自动管理游标栈与 loading 状态；接口返回 meta.page.total 时显示总条数/总页数。
//   3) 本地分页模式：给 rows 赋值并设置 client-pager 属性（可配 page-size），自动按本地行数分页并显示总页数。
import { AtriElement, define, el } from './base.js';

function parseArrayProp(raw) {
  if (Array.isArray(raw)) return raw;
  if (typeof raw === 'string' && raw.trim()) {
    try {
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }
  return [];
}

function compareValues(a, b) {
  if (a === b) return 0;
  if (a === null || a === undefined) return 1;
  if (b === null || b === undefined) return -1;
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  return String(a).localeCompare(String(b), 'zh-CN', { numeric: true });
}

export class AtriTable extends AtriElement {
  static properties = {
    columns: { reflect: false, default: null },
    rows: { reflect: false, default: null },
    rowKey: { type: String, default: 'id' },
    rowKeyFn: { reflect: false, default: null },
    selectable: { type: String, default: '' },
    selectedKeys: { reflect: false, default: null },
    sortBy: { type: String, default: '' },
    sortDir: { type: String, default: 'asc' },
    remoteSort: { type: Boolean, default: false },
    loading: { type: Boolean, default: false },
    emptyText: { type: String, default: '暂无数据' },
    nextCursor: { type: String, default: '' },
    hasPrev: { type: Boolean, default: false },
    pageSize: { type: Number, default: 50 },
    total: { reflect: false, default: null },
    clientPager: { type: Boolean, default: false },
    loader: { reflect: false, default: null },
  };

  constructor() {
    super();
    this._cursorStack = [];
    this._currentCursor = null;
    this._clientPage = 0;
    this._clientRowsRef = null;
  }

  _isClientPaged() {
    return typeof this.loader !== 'function' && Boolean(this.clientPager);
  }

  _clientTotalPages() {
    const count = parseArrayProp(this.rows).length;
    const size = Number(this.pageSize) || 50;
    return Math.max(1, Math.ceil(count / size));
  }

  build(root) {
    this._headRow = el('tr');
    this._tbody = el('tbody', { attrs: { part: 'tbody' } });
    this._table = el('table', { className: 'atri-table-native', attrs: { part: 'table' } },
      el('thead', { attrs: { part: 'thead' } }, this._headRow),
      this._tbody,
    );
    this._loadingMask = el('div', { className: 'atri-table-loading', hidden: true },
      el('atri-spinner', { attrs: { size: 'sm', label: '加载中…' } }),
    );
    this._wrap = el('div', { className: 'atri-table-wrap', attrs: { part: 'wrap' } },
      this._table,
      this._loadingMask,
    );

    this._pageInfo = el('span', { className: 'atri-table-page-info' });
    this._prevBtn = el('atri-button', {
      textContent: '上一页',
      attrs: { size: 'sm' },
      on: { click: () => this._onPageAction('prev') },
    });
    this._nextBtn = el('atri-button', {
      textContent: '下一页',
      attrs: { size: 'sm' },
      on: { click: () => this._onPageAction('next') },
    });
    this._jumpInput = el('input', {
      type: 'number',
      className: 'atri-table-page-jump',
      attrs: { min: '1', form: '', 'aria-label': '跳转页码' },
      on: {
        keydown: (ev) => {
          if (ev.key === 'Enter') {
            ev.preventDefault();
            this._jumpToPage(Number(this._jumpInput.value));
          }
        },
      },
    });
    this._jumpBtn = el('atri-button', {
      textContent: '跳转',
      attrs: { size: 'sm', variant: 'ghost' },
      on: { click: () => this._jumpToPage(Number(this._jumpInput.value)) },
    });
    this._jumpUnit = el('span', { textContent: '页' });
    this._pageSizeSelect = el('select', {
      className: 'atri-table-page-size',
      attrs: { form: '', 'aria-label': '每页条数' },
      on: {
        change: () => {
          const nextSize = Number(this._pageSizeSelect.value);
          if (!Number.isFinite(nextSize) || nextSize <= 0 || nextSize === this.pageSize) return;
          this.pageSize = nextSize;
          this.emit('page-size-change', { pageSize: nextSize });
          if (typeof this.loader === 'function') {
            this.reload();
          } else if (this.clientPager) {
            this._clientPage = 0;
            this.update();
          } else {
            this.emit('page', { action: 'reset', cursor: '', pageSize: nextSize });
          }
        },
      },
    });
    this._pager = el('div', { className: 'atri-table-pager', hidden: true, attrs: { part: 'pager' } },
      this._pageInfo,
      el('div', { className: 'atri-table-pager-btns' },
        this._prevBtn,
        this._nextBtn,
        el('span', { textContent: '跳至' }),
        this._jumpInput,
        this._jumpUnit,
        this._jumpBtn,
        this._pageSizeSelect,
      ),
    );
    root.append(this._wrap, this._pager);
  }

  _getKey(row, index) {
    if (typeof this.rowKeyFn === 'function') return String(this.rowKeyFn(row, index));
    const keyField = this.rowKey || 'id';
    const raw = row?.[keyField];
    return raw !== undefined && raw !== null ? String(raw) : String(index);
  }

  _getSelectedSet() {
    const arr = parseArrayProp(this.selectedKeys);
    return new Set(arr.map((k) => String(k)));
  }

  get selectedRows() {
    const rows = parseArrayProp(this.rows);
    const set = this._getSelectedSet();
    return rows.filter((row, i) => set.has(this._getKey(row, i)));
  }

  _displayRows() {
    const rows = parseArrayProp(this.rows);
    if (!this.sortBy || this.remoteSort || typeof this.loader === 'function') return rows;
    const key = this.sortBy;
    const sign = this.sortDir === 'desc' ? -1 : 1;
    return [...rows].sort((a, b) => sign * compareValues(a?.[key], b?.[key]));
  }

  _toggleSort(colKey) {
    if (this.sortBy === colKey) {
      this.sortDir = this.sortDir === 'asc' ? 'desc' : 'asc';
    } else {
      this.sortBy = colKey;
      this.sortDir = 'asc';
    }
    this.emit('sort', { sortBy: this.sortBy, sortDir: this.sortDir });
    if (typeof this.loader === 'function') {
      this.reload();
    }
  }

  _setSelection(nextSet) {
    const keys = [...nextSet];
    this.selectedKeys = keys;
    this.emit('select', { keys, rows: this.selectedRows });
  }

  _toggleRow(key, checked) {
    if (this.selectable === 'single') {
      this._setSelection(checked ? new Set([key]) : new Set());
      return;
    }
    const set = this._getSelectedSet();
    if (checked) set.add(key);
    else set.delete(key);
    this._setSelection(set);
  }

  _toggleAll(checked, visibleKeys) {
    const set = this._getSelectedSet();
    for (const k of visibleKeys) {
      if (checked) set.add(k);
      else set.delete(k);
    }
    this._setSelection(set);
  }

  _totalPages() {
    if (this._isClientPaged()) return this._clientTotalPages();
    const raw = this.total;
    if (raw === null || raw === undefined || raw === '') return null;
    const total = Number(raw);
    if (!Number.isFinite(total) || total < 0) return null;
    const size = Number(this.pageSize) || 50;
    return Math.max(1, Math.ceil(total / size));
  }

  _syncTotal(res) {
    const rawTotal = res?.meta?.page?.total ?? res?.total;
    if (rawTotal === null || rawTotal === undefined || rawTotal === '') return;
    const total = Number(rawTotal);
    if (Number.isFinite(total) && total >= 0) this.total = total;
  }

  async reload() {
    this._cursorStack = [];
    this._currentCursor = null;
    this.total = null;
    return this._runLoader(null);
  }

  async _runLoader(cursor) {
    if (typeof this.loader !== 'function') return;
    this.loading = true;
    try {
      const res = await this.loader({
        cursor,
        limit: this.pageSize || 50,
        sortBy: this.sortBy || '',
        sortDir: this.sortDir || 'asc',
      });
      const items = Array.isArray(res?.data) ? res.data : Array.isArray(res?.items) ? res.items : [];
      const next = res?.meta?.page?.next_cursor ?? res?.next_cursor ?? '';
      this._syncTotal(res);
      this._currentCursor = cursor;
      this.rows = items;
      this.nextCursor = next || '';
      this.hasPrev = this._cursorStack.length > 0;
    } finally {
      this.loading = false;
    }
  }

  _onPageAction(action) {
    if (this.loading) return;
    if (this._isClientPaged()) {
      const totalPages = this._clientTotalPages();
      if (action === 'next' && this._clientPage < totalPages - 1) {
        this._clientPage += 1;
        this.update();
      } else if (action === 'prev' && this._clientPage > 0) {
        this._clientPage -= 1;
        this.update();
      }
      return;
    }
    if (typeof this.loader === 'function') {
      if (action === 'next' && this.nextCursor) {
        this._cursorStack.push(this._currentCursor);
        this._runLoader(this.nextCursor);
      } else if (action === 'prev' && this._cursorStack.length > 0) {
        const prev = this._cursorStack.pop() ?? null;
        this._runLoader(prev);
      }
      return;
    }
    const cursor = action === 'next' ? this.nextCursor : '';
    this.emit('page', { action, cursor, pageSize: this.pageSize || 50 });
  }

  async _jumpToPage(targetPage) {
    if (this.loading) return;
    const rawPage = Math.max(1, Math.floor(Number(targetPage) || 1));
    const totalPages = this._totalPages();
    const page = totalPages !== null ? Math.min(rawPage, totalPages) : rawPage;
    if (this._isClientPaged()) {
      this._clientPage = page - 1;
      this.update();
      return;
    }
    if (typeof this.loader !== 'function') {
      this.emit('page', { action: 'jump', page, pageSize: this.pageSize || 50 });
      return;
    }
    const currentPage = this._cursorStack.length + 1;
    if (page === currentPage) {
      this.update();
      return;
    }

    // 往回跳：直接利用游标栈，零额外请求开销
    if (page < currentPage) {
      const targetIdx = page - 1;
      const targetCursor = this._cursorStack[targetIdx] ?? null;
      this._cursorStack = this._cursorStack.slice(0, targetIdx);
      await this._runLoader(targetCursor);
      return;
    }

    // 往前跳：沿游标链顺序推进至目标页或末页
    this.loading = true;
    try {
      let curPage = currentPage;
      let next = this.nextCursor;
      let curCursor = this._currentCursor;
      while (curPage < page && next) {
        this._cursorStack.push(curCursor);
        const res = await this.loader({
          cursor: next,
          limit: this.pageSize || 50,
          sortBy: this.sortBy || '',
          sortDir: this.sortDir || 'asc',
        });
        const items = Array.isArray(res?.data) ? res.data : Array.isArray(res?.items) ? res.items : [];
        curCursor = next;
        next = res?.meta?.page?.next_cursor ?? res?.next_cursor ?? '';
        this._syncTotal(res);
        this._currentCursor = curCursor;
        this.rows = items;
        this.nextCursor = next || '';
        this.hasPrev = this._cursorStack.length > 0;
        curPage += 1;
      }
    } finally {
      this.loading = false;
    }
  }

  update() {
    const cols = parseArrayProp(this.columns);
    const clientPaged = this._isClientPaged();
    const allRows = this._displayRows();
    let rows = allRows;
    let rowOffset = 0;
    if (clientPaged) {
      if (this._clientRowsRef !== this.rows) {
        this._clientRowsRef = this.rows;
        this._clientPage = 0;
      }
      const size = Number(this.pageSize) || 50;
      const totalPages = Math.max(1, Math.ceil(allRows.length / size));
      this._clientPage = Math.min(Math.max(0, this._clientPage), totalPages - 1);
      rowOffset = this._clientPage * size;
      rows = allRows.slice(rowOffset, rowOffset + size);
    }
    const selMode = this.selectable;
    const selected = this._getSelectedSet();
    const visibleKeys = rows.map((r, i) => this._getKey(r, rowOffset + i));

    this._loadingMask.hidden = !this.loading;
    this._table.setAttribute('aria-busy', this.loading ? 'true' : 'false');

    // 表头
    this._headRow.replaceChildren();
    if (selMode === 'multiple') {
      const allChecked = visibleKeys.length > 0 && visibleKeys.every((k) => selected.has(k));
      const someChecked = !allChecked && visibleKeys.some((k) => selected.has(k));
      const cb = el('input', {
        type: 'checkbox',
        className: 'atri-toggle-input',
        checked: allChecked,
        attrs: { form: '', 'aria-label': '全选当前页' },
        on: { change: () => this._toggleAll(cb.checked, visibleKeys) },
      });
      cb.indeterminate = someChecked;
      this._headRow.append(el('th', { className: 'atri-table-sel-col' }, cb));
    } else if (selMode === 'single') {
      this._headRow.append(el('th', { className: 'atri-table-sel-col' }));
    }

    for (const col of cols) {
      const isSorted = this.sortBy === col.key;
      const th = el('th', {
        dataset: { align: col.align || 'left' },
        attrs: {
          scope: 'col',
          ...(isSorted ? { 'aria-sort': this.sortDir === 'desc' ? 'descending' : 'ascending' } : {}),
        },
      });
      if (col.width) th.style.width = col.width;
      if (col.sortable) {
        const indicator = isSorted ? (this.sortDir === 'desc' ? ' ↓' : ' ↑') : ' ⇅';
        const btn = el('button', {
          type: 'button',
          className: `atri-table-sort-btn${isSorted ? ' is-sorted' : ''}`,
          textContent: `${col.label ?? col.key}${indicator}`,
          on: { click: () => this._toggleSort(col.key) },
        });
        th.append(btn);
      } else {
        th.textContent = col.label ?? col.key;
      }
      this._headRow.append(th);
    }

    // 表体
    this._tbody.replaceChildren();
    const totalCols = cols.length + (selMode === 'single' || selMode === 'multiple' ? 1 : 0) || 1;
    if (rows.length === 0) {
      const emptyCell = el('td', {
        className: 'atri-table-empty-cell',
        attrs: { colspan: totalCols },
        textContent: this.loading ? '正在加载…' : this.emptyText,
      });
      this._tbody.append(el('tr', { className: 'atri-table-empty-row' }, emptyCell));
    } else {
      rows.forEach((row, idx) => {
        const key = visibleKeys[idx];
        const isChecked = selected.has(key);
        const tr = el('tr', {
          className: isChecked ? 'is-selected' : '',
          dataset: { rowKey: key },
        });
        if (selMode === 'multiple' || selMode === 'single') {
          const input = el('input', {
            type: selMode === 'single' ? 'radio' : 'checkbox',
            className: 'atri-toggle-input',
            checked: isChecked,
            attrs: { form: '', 'aria-label': `选择行 ${key}` },
            on: { change: () => this._toggleRow(key, input.checked) },
          });
          tr.append(el('td', { className: 'atri-table-sel-col' }, input));
        }
        for (const col of cols) {
          const td = el('td', { dataset: { align: col.align || 'left' } });
          const rawVal = row?.[col.key];
          if (typeof col.render === 'function') {
            const rendered = col.render(rawVal, row, idx);
            if (rendered instanceof Node) td.append(rendered);
            else td.textContent = rendered === null || rendered === undefined ? '' : String(rendered);
          } else {
            td.textContent = rawVal === null || rawVal === undefined ? '' : String(rawVal);
          }
          tr.append(td);
        }
        this._tbody.append(tr);
      });
    }

    // 分页栏（数据源游标分页 / 本地直接分页 / 受控分页）
    const showPager = Boolean(
      clientPaged || this.hasPrev || this.nextCursor || typeof this.loader === 'function',
    );
    this._pager.hidden = !showPager;
    if (showPager) {
      const pageNum = clientPaged ? this._clientPage + 1 : this._cursorStack.length + 1;
      const selInfo = selected.size > 0 ? ` · 已选 ${selected.size} 项` : '';
      const totalPages = this._totalPages();
      const totalCount = clientPaged
        ? allRows.length
        : totalPages !== null
          ? Math.max(0, Number(this.total))
          : null;
      const pageLabel = totalPages !== null ? `第 ${pageNum} / ${totalPages} 页` : `第 ${pageNum} 页`;
      this._pageInfo.textContent = totalCount !== null
        ? `共 ${totalCount} 条 · ${pageLabel}${selInfo}`
        : `当前 ${rows.length} 条${typeof this.loader === 'function' ? `（${pageLabel}）` : ''}${selInfo}`;
      const hasPrev = clientPaged ? this._clientPage > 0 : this.hasPrev;
      const hasNext = clientPaged
        ? this._clientPage < (totalPages || 1) - 1
        : Boolean(this.nextCursor);
      this._prevBtn.disabled = this.loading || !hasPrev;
      this._nextBtn.disabled = this.loading || !hasNext;
      if (totalPages !== null) this._jumpInput.max = String(totalPages);
      else this._jumpInput.removeAttribute('max');
      this._jumpUnit.textContent = totalPages !== null ? `页（共 ${totalPages} 页）` : '页';
      this._jumpInput.value = String(pageNum);
      this._jumpInput.disabled = this.loading;
      this._jumpBtn.disabled = this.loading;

      // 同步每页条数下拉选项（若当前 pageSize 不在默认档位里，也一并纳入）
      const baseSizes = [10, 20, 50, 100];
      const curSize = Number(this.pageSize) || 50;
      const sizes = baseSizes.includes(curSize)
        ? baseSizes
        : [...baseSizes, curSize].sort((a, b) => a - b);
      const sig = sizes.join(',');
      if (this._pageSizeSelect.dataset.sig !== sig) {
        this._pageSizeSelect.dataset.sig = sig;
        this._pageSizeSelect.replaceChildren(
          ...sizes.map((n) => el('option', { value: String(n), textContent: `${n} 条/页` })),
        );
      }
      this._pageSizeSelect.value = String(curSize);
      this._pageSizeSelect.disabled = this.loading;
    }
  }
}

define('atri-table', AtriTable);
