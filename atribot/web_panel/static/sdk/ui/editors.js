// 源码与 JSON 编辑器（M5.9）：行号、Tab 缩进、滚动同步、纯 DOM 词法着色（无 innerHTML）、实时 JSON 校验与格式化。
// 同时提供 editor-kit 常用的深度读写与对象 diff 工具函数（供配置页与 Schema 表单复用）。
import { AtriElement, define, el, nextId } from './base.js';

/* ---------- 深度路径与 diff 工具 ---------- */

export function deepClone(val) {
  if (val === undefined) return undefined;
  return typeof structuredClone === 'function' ? structuredClone(val) : JSON.parse(JSON.stringify(val));
}

export function getPath(obj, path) {
  if (!path) return obj;
  return path.split('.').reduce((acc, key) => (acc == null ? undefined : acc[key]), obj);
}

export function setPath(obj, path, value) {
  const keys = path.split('.');
  let cur = obj;
  for (let i = 0; i < keys.length - 1; i++) {
    if (typeof cur[keys[i]] !== 'object' || cur[keys[i]] === null) cur[keys[i]] = {};
    cur = cur[keys[i]];
  }
  cur[keys[keys.length - 1]] = value;
}

export function diffObjects(a, b, path = '', out = []) {
  const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
  const isEmpty = (v) => v === undefined || v === null || v === '';
  if (isObj(a) && isObj(b)) {
    const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
    for (const k of keys) diffObjects(a[k], b[k], path ? `${path}.${k}` : k, out);
    return out;
  }
  if (Array.isArray(a) && Array.isArray(b)) {
    if (a.length === b.length) {
      a.forEach((av, i) => diffObjects(av, b[i], `${path}[${i}]`, out));
    } else {
      out.push({ path: path || '(root)', old: a, new: b });
    }
    return out;
  }
  if (isEmpty(a) && isEmpty(b)) return out;
  if (JSON.stringify(a) !== JSON.stringify(b)) {
    out.push({ path: path || '(root)', old: a, new: b });
  }
  return out;
}

/* ---------- 纯 DOM 词法着色（严格 textContent） ---------- */

const JSON_TOKEN_RE = /("(?:\\u[\da-fA-F]{4}|\\[^u]|[^\\"])*"(?:\s*:)?|\b(?:true|false)\b|\bnull\b|-?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)/g;

const CODE_TOKEN_RE = /(#[^\n]*|\/\/[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b(?:async|await|def|class|return|import|from|if|elif|else|for|while|try|except|finally|with|as|True|False|None|const|let|var|function|export|default|null|true|false)\b|-?\b\d+(?:\.\d+)?\b)/g;

function renderHighlighted(pre, src, lang) {
  pre.replaceChildren();
  if (!src) {
    pre.append(document.createTextNode('\n'));
    return;
  }
  const isJson = lang === 'json';
  const regex = isJson ? JSON_TOKEN_RE : lang && lang !== 'plain' && lang !== 'text' ? CODE_TOKEN_RE : null;
  if (!regex) {
    pre.append(document.createTextNode(`${src}\n`));
    return;
  }

  const frag = document.createDocumentFragment();
  let lastIndex = 0;
  regex.lastIndex = 0;
  let match;
  while ((match = regex.exec(src)) !== null) {
    if (match.index > lastIndex) {
      frag.append(document.createTextNode(src.slice(lastIndex, match.index)));
    }
    const token = match[0];
    let cls = 'atri-tok-num';
    if (isJson) {
      if (token.startsWith('"')) cls = /:\s*$/.test(token) ? 'atri-tok-key' : 'atri-tok-str';
      else if (token === 'true' || token === 'false') cls = 'atri-tok-bool';
      else if (token === 'null') cls = 'atri-tok-null';
    } else if (token.startsWith('#') || token.startsWith('//')) {
      cls = 'atri-tok-comment';
    } else if (token.startsWith('"') || token.startsWith("'")) {
      cls = 'atri-tok-str';
    } else if (/^[A-Za-z_]/.test(token)) {
      cls = 'atri-tok-kw';
    }
    const span = document.createElement('span');
    span.className = cls;
    span.textContent = token;
    frag.append(span);
    lastIndex = match.index + token.length;
  }
  if (lastIndex < src.length) {
    frag.append(document.createTextNode(src.slice(lastIndex)));
  }
  frag.append(document.createTextNode('\n'));
  pre.append(frag);
}

function renderGutter(gutter, lineCount) {
  gutter.textContent = Array.from({ length: Math.max(1, lineCount) }, (_, i) => i + 1).join('\n');
}

/* ---------- atri-code-editor ---------- */

export class AtriCodeEditor extends AtriElement {
  static formAssociated = true;

  static properties = {
    value: { type: String, reflect: false, default: '' },
    language: { type: String, default: 'plain' },
    label: { type: String, default: '' },
    hint: { type: String, default: '' },
    placeholder: { type: String, default: '' },
    rows: { type: Number, default: 10 },
    tabSize: { type: Number, default: 2 },
    readonly: { type: Boolean, default: false },
    required: { type: Boolean, default: false },
    disabled: { type: Boolean, default: false },
    invalid: { type: String, default: '' },
  };

  build(root) {
    this.classList.add('atri-field', 'atri-editor-host');
    const id = nextId('editor');
    this._label = el('label', { className: 'atri-field-label', htmlFor: id, attrs: { part: 'label' } });
    this._gutter = el('pre', { className: 'atri-editor-gutter', attrs: { 'aria-hidden': 'true' } });
    this._highlight = el('pre', { className: 'atri-editor-highlight', attrs: { 'aria-hidden': 'true' } });
    this._input = el('textarea', {
      id,
      className: 'atri-editor-input',
      spellcheck: false,
      autocomplete: 'off',
      autocapitalize: 'off',
      wrap: 'off',
      attrs: { part: 'control', form: '' },
    });
    this._box = el('div', { className: 'atri-editor-box', attrs: { part: 'box' } },
      this._gutter,
      el('div', { className: 'atri-editor-area' }, this._highlight, this._input),
    );
    this._status = el('div', { className: 'atri-editor-status', hidden: true });
    this._hint = el('div', { className: 'atri-field-hint', attrs: { part: 'hint' } });
    root.append(this._label, this._box, this._status, this._hint);

    this._input.addEventListener('input', () => {
      if (this._default === undefined) this._default = this.value;
      this.value = this._input.value;
      this._renderCode();
      this._afterEdit('input');
    });
    this._input.addEventListener('change', () => {
      this._afterEdit('change');
    });
    this._input.addEventListener('scroll', () => this._syncScroll());
    this._input.addEventListener('keydown', (ev) => this._onKeyDown(ev));
  }

  _onKeyDown(ev) {
    if (ev.key !== 'Tab' || this.readonly || this.isDisabled) return;
    ev.preventDefault();
    const indent = ' '.repeat(Math.max(1, this.tabSize || 2));
    const { selectionStart: start, selectionEnd: end, value } = this._input;
    this._input.value = value.slice(0, start) + indent + value.slice(end);
    this._input.selectionStart = this._input.selectionEnd = start + indent.length;
    if (this._default === undefined) this._default = this.value;
    this.value = this._input.value;
    this._renderCode();
    this._afterEdit('input');
  }

  _syncScroll() {
    this._highlight.scrollTop = this._input.scrollTop;
    this._highlight.scrollLeft = this._input.scrollLeft;
    this._gutter.scrollTop = this._input.scrollTop;
  }

  _afterEdit(eventType) {
    this.syncFormValue();
    this.emit(eventType, { value: this.value });
  }

  _effectiveLang() {
    return (this.language || 'plain').toLowerCase();
  }

  _renderCode() {
    const src = this._input.value;
    const lines = src.split('\n').length;
    renderGutter(this._gutter, lines);
    renderHighlighted(this._highlight, src, this._effectiveLang());
    this._syncScroll();
  }

  update() {
    this._label.textContent = this.label;
    this._label.hidden = !this.label;

    const strVal = this.value === null || this.value === undefined ? '' : String(this.value);
    if (this._input.value !== strVal) {
      this._input.value = strVal;
    }
    this._input.placeholder = this.placeholder;
    this._input.readOnly = this.readonly;
    this._input.required = this.required;
    this._input.disabled = this.isDisabled;
    const minH = `${Math.max(3, this.rows || 10) * 1.5}em`;
    this._box.style.minHeight = minH;
    this._input.rows = Math.max(3, this.rows || 10);
    this._box.classList.toggle('is-disabled', this.isDisabled);

    this._renderCode();
    this._updateStatus();

    const errText = typeof this.invalid === 'string' && this.invalid ? this.invalid : '';
    const msg = errText || this.hint;
    this._hint.textContent = msg;
    this._hint.hidden = !msg;
    this._hint.classList.toggle('is-error', Boolean(this.invalid));
  }

  _updateStatus() {
    this._status.hidden = true;
  }

  syncFormValue() {
    if (!this.internals) return;
    this.internals.setFormValue(this.value ?? '');
    if (this.invalid) {
      this.internals.setValidity({ customError: true }, this.validationText, this._input);
    } else if (this.required && !String(this.value ?? '').trim()) {
      this.internals.setValidity({ valueMissing: true }, '请填写此项', this._input);
    } else {
      this.internals.setValidity({});
    }
  }

  formResetCallback() {
    this.value = this._default ?? '';
  }

  focus() {
    this._input?.focus();
  }
}

/* ---------- atri-json-editor ---------- */

export class AtriJsonEditor extends AtriCodeEditor {
  static properties = {
    ...AtriCodeEditor.properties,
    allowEmpty: { type: Boolean, default: false },
  };

  constructor() {
    super();
    this._parseError = '';
  }

  _effectiveLang() {
    return 'json';
  }

  get isValidJson() {
    return !this._parseError;
  }

  get parsedValue() {
    const raw = String(this.value ?? '').trim();
    if (!raw) return undefined;
    try {
      return JSON.parse(raw);
    } catch {
      return undefined;
    }
  }

  setObject(obj, indent = 2) {
    this.value = JSON.stringify(obj, null, indent);
  }

  /** 格式化当前合法 JSON；成功返回 true */
  format(indent = 2) {
    const raw = String(this.value ?? '').trim();
    if (!raw) return false;
    try {
      const formatted = JSON.stringify(JSON.parse(raw), null, indent);
      if (formatted !== this.value) {
        this.value = formatted;
        this._input.value = formatted;
        this._renderCode();
        this._updateStatus();
        this._afterEdit('change');
      }
      return true;
    } catch {
      return false;
    }
  }

  _afterEdit(eventType) {
    this._updateStatus();
    this.syncFormValue();
    this.emit(eventType, {
      value: this.value,
      valid: this.isValidJson,
      parsed: this.parsedValue,
    });
  }

  _updateStatus() {
    const src = String(this._input?.value ?? '');
    const trimmed = src.trim();
    const lines = src.split('\n').length;
    this._status.hidden = false;

    if (!trimmed) {
      if (this.allowEmpty || !this.required) {
        this._parseError = '';
        this._status.className = 'atri-editor-status is-muted';
        this._status.textContent = '空内容';
      } else {
        this._parseError = 'JSON 不能为空';
        this._status.className = 'atri-editor-status is-err';
        this._status.textContent = '✗ JSON 不能为空';
      }
      return;
    }

    try {
      JSON.parse(src);
      this._parseError = '';
      this._status.className = 'atri-editor-status is-ok';
      this._status.textContent = `✓ 合法的 JSON · ${lines} 行`;
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      const posMatch = /position (\d+)/i.exec(msg);
      let loc = '';
      if (posMatch) {
        const pos = Number(posMatch[1]);
        loc = `（第 ${src.slice(0, pos).split('\n').length} 行附近）`;
      }
      this._parseError = `JSON 语法错误: ${msg}${loc}`;
      this._status.className = 'atri-editor-status is-err';
      this._status.textContent = `✗ ${msg}${loc}`;
    }
  }

  syncFormValue() {
    if (!this.internals) return;
    this.internals.setFormValue(this.value ?? '');
    if (this.invalid) {
      this.internals.setValidity({ customError: true }, this.validationText, this._input);
    } else if (this._parseError) {
      this.internals.setValidity({ customError: true }, this._parseError, this._input);
    } else if (this.required && !String(this.value ?? '').trim()) {
      this.internals.setValidity({ valueMissing: true }, '请填写 JSON 内容', this._input);
    } else {
      this.internals.setValidity({});
    }
  }
}

define('atri-code-editor', AtriCodeEditor);
define('atri-json-editor', AtriJsonEditor);
