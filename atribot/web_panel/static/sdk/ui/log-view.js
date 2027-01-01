// 虚拟滚动日志视图（M5.10）：固定行高虚拟列表 + 级别/关键字过滤 + 自动贴底 + 直接订阅 stream 主题。
import { stream as defaultStream } from '../stream.js';
import { AtriElement, define, el } from './base.js';

const LEVEL_RANK = {
  DEBUG: 10,
  INFO: 20,
  WARNING: 30,
  WARN: 30,
  ERROR: 40,
  CRITICAL: 50,
};

function normalizeEntry(item, fallbackSeq) {
  if (typeof item === 'string') {
    return { seq: fallbackSeq, time: '', level: 'INFO', name: '', message: item, text: item };
  }
  const time = item?.time ?? '';
  const level = String(item?.level ?? 'INFO').toUpperCase();
  const name = item?.name ?? '';
  const message = item?.message ?? '';
  const prefix = [time, `[${level}]`, name].filter(Boolean).join(' ');
  const text = prefix ? `${prefix} | ${message}` : String(message);
  return {
    seq: item?.seq ?? fallbackSeq,
    time,
    level,
    name,
    message,
    text,
  };
}

export class AtriLogView extends AtriElement {
  static properties = {
    topic: { type: String, default: '' },
    maxLines: { type: Number, default: 5000 },
    rowHeight: { type: Number, default: 22 },
    level: { type: String, default: '' },
    filter: { type: String, default: '' },
    paused: { type: Boolean, default: false },
    hideToolbar: { type: Boolean, default: false },
    streamClient: { reflect: false, default: null },
  };

  constructor() {
    super();
    this._all = [];
    this._filtered = [];
    this._seq = 0;
    this._stickBottom = true;
    this._unsub = null;
    this._activeTopic = '';
    this._raf = 0;
    this._width = 0;
    this._height = 0;
    this._resizeObserver = null;
  }

  _baseHeight() {
    return Math.max(16, this.rowHeight || 22);
  }

  _invalidateHeights() {
    for (const entry of this._all) entry._h = 0;
  }

  _buildOffsets() {
    const total = this._filtered.length;
    const baseH = this._baseHeight();
    const offsets = new Array(total + 1);
    offsets[0] = 0;
    for (let i = 0; i < total; i++) {
      const h = this._filtered[i]._h || baseH;
      offsets[i + 1] = offsets[i] + h;
    }
    return offsets;
  }

  _findRowAt(offsets, y) {
    const total = offsets.length - 1;
    if (total <= 0) return 0;
    if (y <= 0) return 0;
    if (y >= offsets[total]) return total - 1;
    let lo = 0;
    let hi = total - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (offsets[mid + 1] <= y) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  build(root) {
    this._levelSelect = el('select', {
      className: 'atri-field-control atri-log-level',
      attrs: { 'aria-label': '日志级别过滤' },
      on: {
        change: () => {
          this.level = this._levelSelect.value;
        },
      },
    },
      el('option', { value: '', textContent: '全部级别' }),
      el('option', { value: 'INFO', textContent: 'INFO+' }),
      el('option', { value: 'WARNING', textContent: 'WARNING+' }),
      el('option', { value: 'ERROR', textContent: 'ERROR+' }),
    );

    this._filterInput = el('input', {
      type: 'search',
      className: 'atri-field-control atri-log-filter',
      placeholder: '过滤关键字…',
      attrs: { 'aria-label': '过滤日志关键字' },
      on: {
        input: () => {
          this.filter = this._filterInput.value;
        },
      },
    });

    this._countLabel = el('span', { className: 'atri-log-count' });

    this._pauseBtn = el('atri-button', {
      textContent: '暂停滚动',
      attrs: { size: 'sm' },
      on: {
        click: () => {
          this.paused = !this.paused;
          if (!this.paused) this.scrollToBottom();
        },
      },
    });

    this._clearBtn = el('atri-button', {
      textContent: '清空',
      attrs: { size: 'sm', variant: 'ghost' },
      on: { click: () => this.clearLogs() },
    });

    this._bar = el('div', { className: 'atri-log-bar', attrs: { part: 'toolbar' } },
      this._levelSelect,
      this._filterInput,
      this._countLabel,
      this._pauseBtn,
      this._clearBtn,
    );

    this._spacer = el('div', { className: 'atri-log-spacer' });
    this._slice = el('div', { className: 'atri-log-slice' });
    this._viewport = el('div', {
      className: 'atri-log-viewport',
      attrs: { part: 'viewport', role: 'log', 'aria-live': 'off', tabindex: '0' },
      on: { scroll: () => this._onScroll() },
    }, this._spacer, this._slice);

    root.append(this._bar, this._viewport);

    if (typeof ResizeObserver !== 'undefined') {
      this._resizeObserver = new ResizeObserver(() => {
        const width = this._viewport?.clientWidth || 0;
        const height = this._viewport?.clientHeight || 0;
        const widthChanged = width && width !== this._width;
        const heightChanged = height && height !== this._height;
        if (!widthChanged && !heightChanged) return;
        this._width = width;
        this._height = height;
        if (widthChanged) this._invalidateHeights();
        this._renderVirtual();
      });
      this._resizeObserver.observe(this._viewport);
    }
  }

  connectedCallback() {
    super.connectedCallback();
    // 组件被 DOM 移动（如 atri-tabs 收集子面板）时会经历断连再重连，
    // 首次初始化由基类完成，重连时需恢复被断开时取消的流订阅。
    if (this._built) {
      this._resizeObserver?.observe(this._viewport);
      this._width = 0;
      this._height = 0;
      this._invalidateHeights();
      this._bindStreamIfNeeded();
      this._renderVirtual();
    }
  }

  disconnectedCallback() {
    this._teardownStream();
    this._resizeObserver?.unobserve(this._viewport);
    if (this._raf) {
      cancelAnimationFrame(this._raf);
      this._raf = 0;
    }
  }

  _teardownStream() {
    if (this._unsub) {
      this._unsub();
      this._unsub = null;
    }
    this._activeTopic = '';
  }

  _bindStreamIfNeeded() {
    const t = (this.topic || '').trim();
    if (t === this._activeTopic) return;
    this._teardownStream();
    if (!t) return;
    const client = this.streamClient || defaultStream;
    if (!client || typeof client.subscribe !== 'function') return;
    this._activeTopic = t;
    this._unsub = client.subscribe(
      t,
      (item) => this.appendEntries(item),
      (snapshot) => this.setEntries(Array.isArray(snapshot) ? snapshot : []),
    );
  }

  get entries() {
    return this._all;
  }

  get filteredEntries() {
    return this._filtered;
  }

  setEntries(items) {
    this._all = [];
    const cap = Math.max(50, this.maxLines || 5000);
    const slice = items.length > cap ? items.slice(items.length - cap) : items;
    for (const raw of slice) {
      this._all.push(normalizeEntry(raw, ++this._seq));
    }
    this._stickBottom = true;
    this._recomputeFiltered();
  }

  appendEntries(items) {
    const list = Array.isArray(items) ? items : [items];
    if (!list.length) return;
    const cap = Math.max(50, this.maxLines || 5000);
    const wasAtBottom = this._isNearBottom();

    for (const raw of list) {
      const entry = normalizeEntry(raw, ++this._seq);
      this._all.push(entry);
      if (this._matches(entry)) {
        this._filtered.push(entry);
      }
    }

    if (this._all.length > cap) {
      this._all.splice(0, this._all.length - cap);
      this._filtered = this._all.filter((e) => this._matches(e));
    }

    this._stickBottom = !this.paused && wasAtBottom;
    this._renderVirtual();
  }

  clearLogs() {
    this._all = [];
    this._filtered = [];
    this._renderVirtual();
  }

  scrollToBottom() {
    this._stickBottom = true;
    this._viewport.scrollTop = this._viewport.scrollHeight;
    this._renderVirtual();
  }

  _isNearBottom() {
    const vp = this._viewport;
    if (!vp || vp.clientHeight === 0) return true;
    return vp.scrollTop + vp.clientHeight >= vp.scrollHeight - (this.rowHeight || 22) * 1.5;
  }

  _onScroll() {
    this._stickBottom = this._isNearBottom();
    if (this._raf) return;
    this._raf = requestAnimationFrame(() => {
      this._raf = 0;
      this._renderVirtual(false);
    });
  }

  _matches(entry) {
    const minLevel = (this.level || '').toUpperCase();
    if (minLevel && (LEVEL_RANK[entry.level] ?? 20) < (LEVEL_RANK[minLevel] ?? 0)) {
      return false;
    }
    const kw = (this.filter || '').trim().toLowerCase();
    if (kw && !entry.text.toLowerCase().includes(kw)) {
      return false;
    }
    return true;
  }

  _recomputeFiltered() {
    const cap = Math.max(50, this.maxLines || 5000);
    if (this._all.length > cap) {
      this._all.splice(0, this._all.length - cap);
    }
    this._filtered = this._all.filter((e) => this._matches(e));
    this._renderVirtual();
  }

  _renderVirtual(allowAutoScroll = true) {
    if (!this._viewport) return;
    const baseH = this._baseHeight();
    const width = this._viewport.clientWidth;
    if (width && this._width && width !== this._width) {
      this._width = width;
      this._invalidateHeights();
    } else if (width && !this._width) {
      this._width = width;
    }

    const total = this._filtered.length;
    let offsets = this._buildOffsets();
    let totalHeight = offsets[total];
    this._spacer.style.height = `${totalHeight}px`;

    const viewH = this._viewport.clientHeight || 360;
    this._height = this._viewport.clientHeight || 0;
    const stick = allowAutoScroll && this._stickBottom && !this.paused;
    if (stick) {
      this._viewport.scrollTop = Math.max(0, totalHeight - viewH);
    }

    const maxScrollTop = Math.max(0, totalHeight - viewH);
    const scrollTop = Math.max(0, Math.min(this._viewport.scrollTop, maxScrollTop));
    const overscan = 10;
    const firstVisible = total ? this._findRowAt(offsets, scrollTop) : 0;
    const start = Math.max(0, firstVisible - overscan);
    let end = start;
    if (total) {
      const limit = scrollTop + viewH;
      let i = firstVisible;
      while (i < total && offsets[i] < limit) i++;
      end = Math.min(total, Math.max(i, start + 1) + overscan);
      if (stick) end = total;
    }

    this._slice.style.transform = `translateY(${offsets[start]}px)`;
    this._slice.replaceChildren();

    const frag = document.createDocumentFragment();
    for (let i = start; i < end; i++) {
      const entry = this._filtered[i];
      const row = el('div', {
        className: 'atri-log-row',
        dataset: { level: entry.level, index: String(i) },
        textContent: entry.text,
      });
      row.style.lineHeight = `${baseH}px`;
      frag.append(row);
    }
    this._slice.append(frag);

    // 行高随换行数变化：用真实渲染高度回填缓存并校正总高度与滚动位置
    let measured = false;
    for (const row of this._slice.children) {
      const idx = Number(row.dataset.index);
      const entry = this._filtered[idx];
      if (!entry) continue;
      const h = row.offsetHeight || baseH;
      if (entry._h !== h) {
        entry._h = h;
        measured = true;
      }
    }
    if (measured) {
      offsets = this._buildOffsets();
      totalHeight = offsets[total];
      this._spacer.style.height = `${totalHeight}px`;
      this._slice.style.transform = `translateY(${offsets[start]}px)`;
    }
    if (stick) {
      this._viewport.scrollTop = Math.max(0, totalHeight - viewH);
    }

    if (this._countLabel) {
      this._countLabel.textContent =
        this._filtered.length === this._all.length
          ? `${this._all.length} 条`
          : `${this._filtered.length} / ${this._all.length} 条`;
    }
  }

  update(changed) {
    this._bar.hidden = this.hideToolbar;
    if (this._levelSelect.value !== (this.level || '')) {
      this._levelSelect.value = this.level || '';
    }
    if (this._filterInput.value !== (this.filter || '')) {
      this._filterInput.value = this.filter || '';
    }
    this._pauseBtn.textContent = this.paused ? '继续滚动' : '暂停滚动';
    this._pauseBtn.variant = this.paused ? 'primary' : 'default';

    if (changed.has('topic') || changed.has('streamClient')) {
      this._bindStreamIfNeeded();
    }
    if (changed.has('level') || changed.has('filter') || changed.has('maxLines') || changed.has('rowHeight')) {
      this._recomputeFiltered();
    }
  }
}

define('atri-log-view', AtriLogView);
