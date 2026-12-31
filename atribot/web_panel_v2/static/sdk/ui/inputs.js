// atri-button、atri-input、atri-textarea
import { AtriElement, define, el, nextId } from './base.js';

// ---- atri-button ----
// 属性：variant(default|primary|danger|ghost)、size(sm|md)、type(button|submit|reset)、disabled、loading
// 内容放在默认插槽里（Light DOM 下即子节点），点击时按 type 触发所属表单的提交/重置。
export class AtriButton extends AtriElement {
  static formAssociated = true;
  static properties = {
    variant: { type: String, default: 'default' },
    size: { type: String, default: 'md' },
    type: { type: String, default: 'button' },
    disabled: { type: Boolean },
    loading: { type: Boolean },
  };

  build() {
    this.setAttribute('role', 'button');
    this.addEventListener('click', (ev) => this._onClick(ev), true);
    this.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        this.click();
      }
    });
  }

  update() {
    const busy = this.isDisabled || this.loading;
    this.tabIndex = busy ? -1 : 0;
    this.toggleAttribute('aria-busy', this.loading);
  }

  _onClick(ev) {
    if (this.isDisabled || this.loading) {
      ev.preventDefault();
      ev.stopImmediatePropagation();
      return;
    }
    const form = this.form;
    if (!form) return;
    if (this.type === 'submit') form.requestSubmit();
    else if (this.type === 'reset') form.reset();
  }

  formValue() {
    return null;
  }
}

// ---- 文本输入公共部分 ----
// 属性：value、label、placeholder、hint、disabled、readonly、required、invalid(布尔或提示文字)、maxlength
// 事件：input（每次键入，detail.value）、change（失焦或回车提交，detail.value）
class TextFieldBase extends AtriElement {
  static formAssociated = true;
  static properties = {
    value: { type: String, default: '', reflect: false },
    label: { type: String, default: '' },
    placeholder: { type: String, default: '' },
    hint: { type: String, default: '' },
    disabled: { type: Boolean },
    readonly: { type: Boolean },
    required: { type: Boolean },
    invalid: { type: String, default: '' },
    maxlength: { type: Number },
  };

  static controlTag = 'input';

  build(root) {
    const id = nextId('field');
    this._control = el(this.constructor.controlTag, { id, className: 'atri-field-control', attrs: { part: 'control' } });
    this._label = el('label', { className: 'atri-field-label', htmlFor: id, attrs: { part: 'label' } });
    this._hint = el('div', { className: 'atri-field-hint', id: `${id}-hint`, attrs: { part: 'hint' } });
    this._control.setAttribute('aria-describedby', this._hint.id);
    this._control.addEventListener('input', () => {
      this._props.value = this._control.value;
      this.syncFormValue();
      this.emit('input', { value: this.value });
    });
    this._control.addEventListener('change', () => this.emit('change', { value: this.value }));
    this._control.addEventListener('input', (ev) => ev.stopPropagation());
    this._control.addEventListener('change', (ev) => ev.stopPropagation());
    this.classList.add('atri-field');
    root.append(this._label, this._control, this._hint);
  }

  update(changed) {
    const c = this._control;
    if (changed.has('value') && c.value !== (this.value ?? '')) c.value = this.value ?? '';
    this._label.textContent = this.label;
    this._label.hidden = !this.label;
    c.placeholder = this.placeholder;
    c.disabled = this.isDisabled;
    c.readOnly = this.readonly;
    c.required = this.required;
    if (this.maxlength !== undefined) c.maxLength = this.maxlength;
    else c.removeAttribute('maxlength');
    const msg = this.invalid ? this.validationText : this.hint;
    this._hint.textContent = msg;
    this._hint.hidden = !msg;
    this._hint.classList.toggle('is-error', Boolean(this.invalid));
    c.setAttribute('aria-invalid', this.invalid ? 'true' : 'false');
  }

  syncFormValue() {
    super.syncFormValue();
    if (this.internals && !this.invalid && this.required && !this.value) {
      this.internals.setValidity({ valueMissing: true }, '此项必填', this._control);
    }
  }

  formResetCallback() {
    this.value = this.getAttribute('value') ?? '';
  }

  focus(options) {
    this._control?.focus(options);
  }

  select() {
    this._control?.select();
  }
}

// 属性额外支持：type(text|password|email|url|search)、autocomplete
export class AtriInput extends TextFieldBase {
  static properties = {
    ...TextFieldBase.properties,
    type: { type: String, default: 'text' },
    autocomplete: { type: String, default: 'off' },
  };

  build(root) {
    super.build(root);
    this._control.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') this.form?.requestSubmit();
    });
  }

  update(changed) {
    super.update(changed);
    this._control.type = this.type;
    this._control.autocomplete = this.autocomplete;
  }
}

// 属性额外支持：rows、autosize（随内容增高）
export class AtriTextarea extends TextFieldBase {
  static controlTag = 'textarea';
  static properties = {
    ...TextFieldBase.properties,
    rows: { type: Number, default: 3 },
    autosize: { type: Boolean },
  };

  build(root) {
    super.build(root);
    this._control.addEventListener('input', () => this._resize());
  }

  update(changed) {
    super.update(changed);
    this._control.rows = this.rows;
    this._resize();
  }

  _resize() {
    if (!this.autosize) return;
    this._control.style.height = 'auto';
    this._control.style.height = `${this._control.scrollHeight + 2}px`;
  }
}

define('atri-button', AtriButton);
define('atri-input', AtriInput);
define('atri-textarea', AtriTextarea);
