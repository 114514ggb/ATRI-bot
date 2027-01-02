// atri-tags-input、atri-file-upload
import { AtriElement, define, el, nextId } from './base.js';

function normalizeTags(raw) {
  if (Array.isArray(raw)) return raw.map((t) => String(t).trim()).filter(Boolean);
  if (typeof raw === 'string') {
    const s = raw.trim();
    if (!s) return [];
    if (s.startsWith('[')) {
      try {
        const arr = JSON.parse(s);
        if (Array.isArray(arr)) return arr.map((t) => String(t).trim()).filter(Boolean);
      } catch { /* fallback to comma split */ }
    }
    return s.split(',').map((t) => t.trim()).filter(Boolean);
  }
  return [];
}

function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function matchesAccept(file, accept) {
  if (!accept) return true;
  const rules = accept.split(',').map((r) => r.trim().toLowerCase()).filter(Boolean);
  if (!rules.length) return true;
  const name = (file.name || '').toLowerCase();
  const mime = (file.type || '').toLowerCase();
  return rules.some((rule) => {
    if (rule === '*/*') return true;
    if (rule.startsWith('.')) return name.endsWith(rule);
    if (rule.endsWith('/*')) return mime.startsWith(rule.slice(0, -1));
    return mime === rule;
  });
}

// ---- atri-tags-input ----
// 属性：value(string[] 或 JSON/逗号字符串)、label、placeholder、hint、disabled、readonly、required、invalid、max(标签数量上限)
// 事件：change（detail.value 为当前 string[]）
export class AtriTagsInput extends AtriElement {
  static formAssociated = true;
  static properties = {
    value: { default: [], reflect: false },
    label: { type: String, default: '' },
    placeholder: { type: String, default: '' },
    hint: { type: String, default: '' },
    disabled: { type: Boolean },
    readonly: { type: Boolean },
    required: { type: Boolean },
    invalid: { type: String, default: '' },
    max: { type: Number },
  };

  build(root) {
    const id = nextId('tags');
    this._label = el('label', { className: 'atri-field-label', htmlFor: id, attrs: { part: 'label' } });
    this._chips = el('div', { className: 'atri-tags-chips', attrs: { part: 'chips' } });
    this._input = el('input', { id, type: 'text', className: 'atri-tags-entry', attrs: { part: 'input', form: '', autocomplete: 'off' } });
    this._box = el('div', { className: 'atri-tags-box', attrs: { part: 'control' } }, this._chips, this._input);
    this._hint = el('div', { className: 'atri-field-hint', id: `${id}-hint`, attrs: { part: 'hint' } });
    this._input.setAttribute('aria-describedby', this._hint.id);

    this._box.addEventListener('click', (ev) => {
      if (ev.target === this._box || ev.target === this._chips) this._input.focus();
    });
    this._input.addEventListener('input', (ev) => ev.stopPropagation());
    this._input.addEventListener('change', (ev) => ev.stopPropagation());
    this._input.addEventListener('keydown', (ev) => this._onKeyDown(ev));
    this._input.addEventListener('blur', () => {
      if (this._input.value.trim()) this._commitInput();
    });

    this.classList.add('atri-field', 'atri-tags-input');
    root.append(this._label, this._box, this._hint);
  }

  get tags() {
    return normalizeTags(this.value);
  }

  _onKeyDown(ev) {
    if (this.isDisabled || this.readonly) return;
    if (ev.key === 'Enter' || ev.key === ',') {
      const raw = this._input.value.trim();
      if (raw || ev.key === ',') {
        ev.preventDefault();
        this._commitInput();
      } else if (ev.key === 'Enter') {
        this.form?.requestSubmit();
      }
    } else if (ev.key === 'Backspace' && !this._input.value) {
      const list = this.tags;
      if (list.length) {
        ev.preventDefault();
        this._setTags(list.slice(0, -1));
      }
    }
  }

  _commitInput() {
    if (this.isDisabled || this.readonly) return;
    const parts = this._input.value.split(',').map((s) => s.trim()).filter(Boolean);
    this._input.value = '';
    if (!parts.length) return;
    const next = [...this.tags];
    let changed = false;
    for (const p of parts) {
      if (this.max !== undefined && next.length >= this.max) break;
      if (!next.includes(p)) {
        next.push(p);
        changed = true;
      }
    }
    if (changed) this._setTags(next);
  }

  _removeAt(index) {
    if (this.isDisabled || this.readonly) return;
    const next = this.tags.filter((_, i) => i !== index);
    this._setTags(next);
  }

  _setTags(next) {
    this._props.value = next;
    this.requestUpdate('value');
    this.syncFormValue();
    this.emit('change', { value: [...next] });
  }

  update() {
    const list = this.tags;
    // 确保 this._props.value 归一化为数组，方便外部直接读 el.value
    if (!Array.isArray(this._props.value) && (this.value !== undefined && this.value !== null)) {
      this._props.value = list;
    }
    const locked = this.isDisabled || this.readonly;
    const full = this.max !== undefined && list.length >= this.max;

    this._chips.replaceChildren(...list.map((tag, idx) => {
      const removeBtn = locked
        ? null
        : el('button', {
            type: 'button',
            className: 'atri-tag-remove',
            textContent: '×',
            attrs: { 'aria-label': `移除 ${tag}`, form: '' },
            on: {
              click: (ev) => {
                ev.stopPropagation();
                this._removeAt(idx);
              },
            },
          });
      return el('span', { className: 'atri-tag-chip' }, el('span', { textContent: tag }), removeBtn);
    }));

    this._label.textContent = this.label;
    this._label.hidden = !this.label;
    this._input.placeholder = list.length ? '' : this.placeholder;
    this._input.disabled = this.isDisabled;
    this._input.readOnly = this.readonly || full;
    this._box.classList.toggle('is-disabled', this.isDisabled);

    const msg = this.invalid ? this.validationText : this.hint;
    this._hint.textContent = msg;
    this._hint.hidden = !msg;
    this._hint.classList.toggle('is-error', Boolean(this.invalid));
    this._input.setAttribute('aria-invalid', this.invalid ? 'true' : 'false');
  }

  formValue() {
    const list = this.tags;
    if (!list.length) return null;
    if (!this.name) return list.join(',');
    const fd = new FormData();
    for (const tag of list) fd.append(this.name, tag);
    return fd;
  }

  syncFormValue() {
    super.syncFormValue();
    if (this.internals && !this.invalid) {
      const len = this.tags.length;
      if (this.required && len === 0) {
        this.internals.setValidity({ valueMissing: true }, '请至少添加一项', this._input);
      } else if (this.max !== undefined && len > this.max) {
        this.internals.setValidity({ customError: true }, `最多只能添加 ${this.max} 项`, this._input);
      }
    }
  }

  formResetCallback() {
    const raw = this.getAttribute('value');
    this.value = raw === null ? [] : normalizeTags(raw);
    if (this._input) this._input.value = '';
  }

  focus(options) {
    this._input?.focus(options);
  }
}

// ---- atri-file-upload ----
// 属性：value(File[])、accept、multiple、maxSize(单文件字节上限)、maxFiles(数量上限)、
//       label、placeholder、hint、disabled、required、invalid
// 事件：change（detail: { files: File[], value: File[] }）
export class AtriFileUpload extends AtriElement {
  static formAssociated = true;
  static properties = {
    value: { default: [], reflect: false },
    accept: { type: String, default: '' },
    multiple: { type: Boolean },
    maxSize: { type: Number },
    maxFiles: { type: Number },
    label: { type: String, default: '' },
    placeholder: { type: String, default: '' },
    hint: { type: String, default: '' },
    disabled: { type: Boolean },
    required: { type: Boolean },
    invalid: { type: String, default: '' },
  };

  build(root) {
    const id = nextId('upload');
    this._ruleError = '';
    this._label = el('label', { className: 'atri-field-label', htmlFor: id, attrs: { part: 'label' } });
    this._input = el('input', { id, type: 'file', className: 'atri-upload-native', attrs: { form: '', tabindex: '-1' } });
    this._prompt = el('span', { className: 'atri-upload-prompt' });
    this._zone = el('div', {
      className: 'atri-upload-zone',
      tabIndex: 0,
      attrs: { role: 'button', part: 'zone' },
    }, this._prompt, this._input);
    this._list = el('ul', { className: 'atri-upload-list', attrs: { part: 'list' } });
    this._hint = el('div', { className: 'atri-field-hint', id: `${id}-hint`, attrs: { part: 'hint' } });
    this._zone.setAttribute('aria-describedby', this._hint.id);

    this._zone.addEventListener('click', (ev) => {
      if (this.isDisabled || ev.target === this._input) return;
      this._input.click();
    });
    this._zone.addEventListener('keydown', (ev) => {
      if (this.isDisabled) return;
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        this._input.click();
      }
    });
    this._zone.addEventListener('dragover', (ev) => {
      if (this.isDisabled) return;
      ev.preventDefault();
      this._zone.classList.add('is-dragover');
    });
    this._zone.addEventListener('dragleave', () => this._zone.classList.remove('is-dragover'));
    this._zone.addEventListener('drop', (ev) => {
      this._zone.classList.remove('is-dragover');
      if (this.isDisabled) return;
      ev.preventDefault();
      const dropped = Array.from(ev.dataTransfer?.files ?? []);
      if (dropped.length) this._acceptFiles(dropped);
    });

    this._input.addEventListener('click', (ev) => ev.stopPropagation());
    this._input.addEventListener('change', (ev) => {
      ev.stopPropagation();
      const picked = Array.from(this._input.files ?? []);
      this._input.value = '';
      if (picked.length) this._acceptFiles(picked);
    });

    this.classList.add('atri-field', 'atri-file-upload');
    root.append(this._label, this._zone, this._list, this._hint);
  }

  get files() {
    return Array.isArray(this.value) ? this.value.filter((f) => f instanceof File) : [];
  }

  set files(list) {
    this.value = Array.isArray(list) ? list.filter((f) => f instanceof File) : [];
  }

  _acceptFiles(incoming) {
    this._ruleError = '';
    for (const file of incoming) {
      if (!matchesAccept(file, this.accept)) {
        this._ruleError = `不支持的文件类型：${file.name}`;
        this.requestUpdate('value');
        return;
      }
      if (this.maxSize !== undefined && file.size > this.maxSize) {
        this._ruleError = `文件超过大小限制（${formatSize(this.maxSize)}）：${file.name}`;
        this.requestUpdate('value');
        return;
      }
    }

    let next;
    if (this.multiple) {
      next = [...this.files];
      for (const f of incoming) {
        const dup = next.some((e) => e.name === f.name && e.size === f.size && e.lastModified === f.lastModified);
        if (!dup) next.push(f);
      }
    } else {
      next = incoming.slice(0, 1);
    }

    if (this.maxFiles !== undefined && next.length > this.maxFiles) {
      this._ruleError = `最多只能选择 ${this.maxFiles} 个文件`;
      this.requestUpdate('value');
      return;
    }

    this._setFiles(next);
  }

  _removeAt(index) {
    if (this.isDisabled) return;
    this._ruleError = '';
    this._setFiles(this.files.filter((_, i) => i !== index));
  }

  clear() {
    this._ruleError = '';
    this.value = [];
    this.requestUpdate('value');
    if (this._input) this._input.value = '';
  }

  _setFiles(next) {
    this._props.value = next;
    this.requestUpdate('value');
    this.syncFormValue();
    this.emit('change', { files: [...next], value: [...next] });
  }

  update(changed) {
    if (changed.has('value') && !Array.isArray(this._props.value)) {
      this._props.value = [];
    }
    const list = this.files;
    this._label.textContent = this.label;
    this._label.hidden = !this.label;
    this._input.accept = this.accept;
    this._input.multiple = this.multiple;
    this._input.disabled = this.isDisabled;
    this._zone.tabIndex = this.isDisabled ? -1 : 0;
    this._zone.classList.toggle('is-disabled', this.isDisabled);
    this._prompt.textContent = this.placeholder || (this.multiple ? '点击或拖拽文件到此处（可多选）' : '点击或拖拽文件到此处');

    this._list.hidden = list.length === 0;
    this._list.replaceChildren(...list.map((file, idx) => {
      const removeBtn = this.isDisabled
        ? null
        : el('button', {
            type: 'button',
            className: 'atri-upload-remove',
            textContent: '移除',
            attrs: { 'aria-label': `移除 ${file.name}`, form: '' },
            on: { click: () => this._removeAt(idx) },
          });
      return el('li', { className: 'atri-upload-item' },
        el('span', { className: 'atri-upload-name', textContent: file.name }),
        el('span', { className: 'atri-upload-size', textContent: formatSize(file.size) }),
        removeBtn,
      );
    }));

    const errText = this.invalid ? this.validationText : this._ruleError;
    const msg = errText || this.hint;
    this._hint.textContent = msg;
    this._hint.hidden = !msg;
    this._hint.classList.toggle('is-error', Boolean(errText));
    this._zone.classList.toggle('is-error', Boolean(errText));
  }

  formValue() {
    const list = this.files;
    if (!list.length) return null;
    if (!this.multiple && list.length === 1) return list[0];
    if (!this.name) return list[0];
    const fd = new FormData();
    for (const f of list) fd.append(this.name, f);
    return fd;
  }

  syncFormValue() {
    super.syncFormValue();
    if (this.internals && !this.invalid) {
      if (this._ruleError) {
        this.internals.setValidity({ customError: true }, this._ruleError, this._zone);
      } else if (this.required && this.files.length === 0) {
        this.internals.setValidity({ valueMissing: true }, '请选择文件', this._zone);
      }
    }
  }

  formResetCallback() {
    this.clear();
  }

  focus(options) {
    this._zone?.focus(options);
  }
}

define('atri-tags-input', AtriTagsInput);
define('atri-file-upload', AtriFileUpload);
