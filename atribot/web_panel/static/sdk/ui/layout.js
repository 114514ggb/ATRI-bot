// atri-card、atri-tabs、atri-toolbar、atri-empty、atri-spinner
import { AtriElement, define, el, nextId } from './base.js';
import { normalizeOptions } from './pickers.js';

// ---- atri-card ----
// 属性：title、subtitle、noPadding（去掉正文默认内边距，适合嵌表格/编辑器）
// 插槽（Light DOM）：slot="actions"（右上角操作区）、普通子节点（正文）、slot="footer"（底栏）
export class AtriCard extends AtriElement {
  static properties = {
    title: { type: String, default: '' },
    subtitle: { type: String, default: '' },
    noPadding: { type: Boolean },
  };

  build(root) {
    const initialNodes = Array.from(root.childNodes);

    this._titleEl = el('div', { className: 'atri-card-title', attrs: { part: 'title' } });
    this._subEl = el('div', { className: 'atri-card-subtitle', attrs: { part: 'subtitle' } });
    this._titleWrap = el('div', { className: 'atri-card-heading' }, this._titleEl, this._subEl);
    this._actionsEl = el('div', { className: 'atri-card-actions', attrs: { part: 'actions' } });
    this._header = el('header', { className: 'atri-card-header', attrs: { part: 'header' } }, this._titleWrap, this._actionsEl);
    this._body = el('div', { className: 'atri-card-body', attrs: { part: 'body' } });
    this._footer = el('footer', { className: 'atri-card-footer', attrs: { part: 'footer' } });

    for (const node of initialNodes) {
      if (node.nodeType === 1) {
        const slot = node.getAttribute('slot');
        if (slot === 'actions') {
          this._actionsEl.append(node);
          continue;
        }
        if (slot === 'footer') {
          this._footer.append(node);
          continue;
        }
      }
      this._body.append(node);
    }

    root.append(this._header, this._body, this._footer);
  }

  get bodyElement() {
    return this._body;
  }

  get actionsElement() {
    return this._actionsEl;
  }

  get footerElement() {
    return this._footer;
  }

  update() {
    this._titleEl.textContent = this.title;
    this._titleEl.hidden = !this.title;
    this._subEl.textContent = this.subtitle;
    this._subEl.hidden = !this.subtitle;
    const hasHeader = Boolean(this.title || this.subtitle || this._actionsEl.childElementCount > 0);
    this._header.hidden = !hasHeader;
    this._footer.hidden = this._footer.childElementCount === 0;
    this._body.classList.toggle('no-padding', this.noPadding);
  }
}

// ---- atri-tabs ----
// 属性：tabs（[{value,label,disabled?}] 或字符串数组 / JSON，也可不传而由带 data-tab + data-label 的子面板自动收集）、value
// 子面板（可选）：直接子元素带 data-tab="<value>" 时，自动按当前 value 切换 hidden 并挂 role="tabpanel"
// 事件：change（detail: { value }）；支持左右方向键与 Home/End 导航
export class AtriTabs extends AtriElement {
  static properties = {
    tabs: { default: [], reflect: false },
    value: { type: String, default: '', reflect: false },
  };

  build(root) {
    this._uid = nextId('tabs');
    const initialPanels = Array.from(root.children).filter((n) => n.hasAttribute('data-tab'));

    this._nav = el('div', { className: 'atri-tabs-nav', attrs: { role: 'tablist', part: 'nav' } });
    this._panelsWrap = el('div', { className: 'atri-tabs-panels', attrs: { part: 'panels' } }, ...initialPanels);

    this._nav.addEventListener('keydown', (ev) => this._onKeyDown(ev));

    root.append(this._nav, this._panelsWrap);
  }

  _collectPanels() {
    return Array.from(this._panelsWrap.children).filter((n) => n.hasAttribute('data-tab'));
  }

  get normalizedTabs() {
    const explicit = normalizeOptions(this.tabs);
    if (explicit.length) return explicit;
    return this._collectPanels().map((p) => {
      const val = p.getAttribute('data-tab') || '';
      const label = p.getAttribute('data-label') || val;
      return { value: val, label, disabled: p.hasAttribute('data-disabled') };
    });
  }

  select(val, emitEvent = true) {
    const items = this.normalizedTabs;
    const target = items.find((t) => t.value === val);
    if (!target || target.disabled) return;
    if (this.value === val) return;
    this._props.value = val;
    this.requestUpdate('value');
    if (emitEvent) this.emit('change', { value: val });
  }

  _onKeyDown(ev) {
    const enabled = Array.from(this._nav.querySelectorAll('button[role="tab"]:not(:disabled)'));
    if (!enabled.length) return;
    const idx = enabled.indexOf(document.activeElement);
    if (idx === -1) return;
    let nextIdx = -1;
    if (ev.key === 'ArrowRight') nextIdx = (idx + 1) % enabled.length;
    else if (ev.key === 'ArrowLeft') nextIdx = (idx - 1 + enabled.length) % enabled.length;
    else if (ev.key === 'Home') nextIdx = 0;
    else if (ev.key === 'End') nextIdx = enabled.length - 1;
    if (nextIdx !== -1) {
      ev.preventDefault();
      const btn = enabled[nextIdx];
      btn.focus();
      this.select(btn.dataset.value, true);
    }
  }

  update() {
    const items = this.normalizedTabs;
    const panels = this._collectPanels();

    let active = this.value;
    if (!items.some((t) => t.value === active)) {
      const first = items.find((t) => !t.disabled) ?? items[0];
      active = first ? first.value : '';
      this._props.value = active;
    }

    // 重建或同步按钮（保留当前焦点）
    const focusedVal = this._nav.contains(document.activeElement) ? document.activeElement?.dataset?.value : null;
    this._nav.replaceChildren(...items.map((item) => {
      const isSelected = item.value === active;
      const tabId = `${this._uid}-tab-${item.value}`;
      const panelId = `${this._uid}-panel-${item.value}`;
      return el('button', {
        type: 'button',
        id: tabId,
        className: `atri-tab-btn${isSelected ? ' is-active' : ''}`,
        textContent: item.label,
        disabled: item.disabled,
        tabIndex: isSelected ? 0 : -1,
        dataset: { value: item.value },
        attrs: {
          role: 'tab',
          'aria-selected': isSelected ? 'true' : 'false',
          'aria-controls': panels.length ? panelId : false,
        },
        on: { click: () => this.select(item.value, true) },
      });
    }));

    if (focusedVal !== null) {
      this._nav.querySelector(`button[data-value="${CSS.escape(focusedVal)}"]`)?.focus();
    }

    this._panelsWrap.hidden = panels.length === 0;
    for (const panel of panels) {
      const val = panel.getAttribute('data-tab');
      panel.id = `${this._uid}-panel-${val}`;
      panel.setAttribute('role', 'tabpanel');
      panel.setAttribute('aria-labelledby', `${this._uid}-tab-${val}`);
      panel.hidden = val !== active;
    }
  }
}

// ---- atri-toolbar ----
// 顶栏/表格上方工具条：普通子节点靠左，slot="end" 子节点靠右，支持 wrap 自动换行
export class AtriToolbar extends AtriElement {
  static properties = {
    noWrap: { type: Boolean },
  };

  build(root) {
    const initialNodes = Array.from(root.childNodes);
    this._start = el('div', { className: 'atri-toolbar-group atri-toolbar-start', attrs: { part: 'start' } });
    this._end = el('div', { className: 'atri-toolbar-group atri-toolbar-end', attrs: { part: 'end' } });

    for (const node of initialNodes) {
      if (node.nodeType === 1 && node.getAttribute('slot') === 'end') {
        this._end.append(node);
      } else {
        this._start.append(node);
      }
    }

    this.setAttribute('role', 'toolbar');
    root.append(this._start, this._end);
  }

  get startElement() {
    return this._start;
  }

  get endElement() {
    return this._end;
  }

  update() {
    this.classList.toggle('no-wrap', this.noWrap);
    this._end.hidden = this._end.childElementCount === 0;
  }
}

// ---- atri-empty ----
// 空状态占位：属性 title（默认 "暂无数据"）、description；子节点进入底部操作区（如"新建"/"重试"按钮）
export class AtriEmpty extends AtriElement {
  static properties = {
    title: { type: String, default: '暂无数据' },
    description: { type: String, default: '' },
  };

  build(root) {
    const initialNodes = Array.from(root.childNodes);
    this._titleEl = el('div', { className: 'atri-empty-title', attrs: { part: 'title' } });
    this._descEl = el('div', { className: 'atri-empty-desc', attrs: { part: 'description' } });
    this._actionsEl = el('div', { className: 'atri-empty-actions', attrs: { part: 'actions' } }, ...initialNodes);
    root.append(this._titleEl, this._descEl, this._actionsEl);
  }

  update() {
    this._titleEl.textContent = this.title;
    this._titleEl.hidden = !this.title;
    this._descEl.textContent = this.description;
    this._descEl.hidden = !this.description;
    this._actionsEl.hidden = this._actionsEl.childElementCount === 0;
  }
}

// ---- atri-spinner ----
// 加载指示器：属性 size('sm'|'md'|'lg'，默认 'md')、label（文字说明，为空时默认给 aria-label="加载中"）
export class AtriSpinner extends AtriElement {
  static properties = {
    size: { type: String, default: 'md' },
    label: { type: String, default: '' },
  };

  build(root) {
    this.setAttribute('role', 'status');
    this.setAttribute('aria-live', 'polite');
    this._ring = el('span', { className: 'atri-spinner-ring', attrs: { 'aria-hidden': 'true', part: 'ring' } });
    this._labelEl = el('span', { className: 'atri-spinner-label', attrs: { part: 'label' } });
    root.append(this._ring, this._labelEl);
  }

  update() {
    this.dataset.size = ['sm', 'md', 'lg'].includes(this.size) ? this.size : 'md';
    this._labelEl.textContent = this.label;
    this._labelEl.hidden = !this.label;
    if (this.label) this.removeAttribute('aria-label');
    else this.setAttribute('aria-label', '加载中');
  }
}

define('atri-card', AtriCard);
define('atri-tabs', AtriTabs);
define('atri-toolbar', AtriToolbar);
define('atri-empty', AtriEmpty);
define('atri-spinner', AtriSpinner);
