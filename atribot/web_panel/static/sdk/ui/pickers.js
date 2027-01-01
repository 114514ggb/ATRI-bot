// atri-select、atri-number、atri-slider
import { AtriElement, define, el, nextId } from './base.js';

/** options 统一成 [{value,label,disabled}]：支持对象数组、字符串数组或 JSON 字符串 */
export function normalizeOptions(opts) {
  if (typeof opts === 'string') {
    try { opts = JSON.parse(opts); } catch { opts = []; }
  }
  return (Array.isArray(opts) ? opts : []).map((o) => (typeof o === 'object' && o !== null
    ? { value: String(o.value), label: String(o.label ?? o.value), disabled: Boolean(o.disabled) }
    : { value: String(o), label: String(o), disabled: false }));
}

// ---- 单控件字段公共部分：label + 控件 + hint ----
class FieldBase extends AtriElement {
  static formAssociated = true;
  static common = {
    label: { type: String, default: '' },
    hint: { type: String, default: '' },
    disabled: { type: Boolean },
    required: { type: Boolean },
    invalid: { type: String, default: '' },
  };

  makeControl() {
    return el('input');
  }

  build(root) {
    const id = nextId('field');
    this._control = this.makeControl();
    this._control.id = id;
    this._control.className = 'atri-field-control';
    this._control.setAttribute('part', 'control');
    this._control.setAttribute('form', '');
    this._label = el('label', { className: 'atri-field-label', htmlFor: id, attrs: { part: 'label' } });
    this._hint = el('div', { className: 'atri-field-hint', id: `${id}-hint`, attrs: { part: 'hint' } });
    this._control.setAttribute('aria-describedby', this._hint.id);
    this._control.addEventListener('input', (ev) => {
      ev.stopPropagation();
      this.readControl();
      this.syncFormValue();
      this.emit('input', { value: this.value });
    });
    this._control.addEventListener('change', (ev) => {
      ev.stopPropagation();
      this.readControl();
      this.syncFormValue();
      this.emit('change', { value: this.value });
    });
    this.classList.add('atri-field');
    root.append(this._label, this.wrapControl(this._control), this._hint);
  }

  wrapControl(control) {
    return control;
  }

  /** 控件 → this._props.value */
  readControl() {
    this._props.value = this._control.value;
  }

  update() {
    this._label.textContent = this.label;
    this._label.hidden = !this.label;
    this._control.disabled = this.isDisabled;
    this._control.required = this.required;
    const msg = this.invalid ? this.validationText : this.hint;
    this._hint.textContent = msg;
    this._hint.hidden = !msg;
    this._hint.classList.toggle('is-error', Boolean(this.invalid));
    this._control.setAttribute('aria-invalid', this.invalid ? 'true' : 'false');
  }

  isEmpty() {
    return this.value === '' || this.value === null || this.value === undefined;
  }

  syncFormValue() {
    super.syncFormValue();
    if (this.internals && !this.invalid && this.required && this.isEmpty()) {
      this.internals.setValidity({ valueMissing: true }, '此项必填', this._control);
    }
  }

  focus(options) {
    this._control?.focus(options);
  }
}

// ---- atri-select ----
// 属性：options、value、placeholder（显示为空选项，选它即为空值）、label、hint、disabled、required、invalid
// 事件：change（detail.value）
export class AtriSelect extends FieldBase {
  static properties = {
    ...FieldBase.common,
    options: { default: [], reflect: false },
    value: { type: String, default: '', reflect: false },
    placeholder: { type: String, default: '' },
  };

  makeControl() {
    return el('select');
  }

  update(changed) {
    super.update(changed);
    if (changed.has('options') || changed.has('placeholder')) {
      const items = normalizeOptions(this.options).map((o) => el('option', { value: o.value, textContent: o.label, disabled: o.disabled }));
      // 仅在显式配置了 placeholder 时才添加空值选项，避免无意义的空白/“—”选项
      if (this.placeholder) {
        items.unshift(el('option', { value: '', textContent: this.placeholder }));
      }
      this._control.replaceChildren(...items);
    }
    this._control.value = this.value ?? '';
    // 值不在选项里时控件会显示为空，同步回来避免提交看不见的值
    if (this._control.value !== (this.value ?? '')) this._props.value = this._control.value;
  }

  formResetCallback() {
    this.value = this.getAttribute('value') ?? '';
  }
}

// ---- 数值公共部分 ----
// value 为 Number，空输入为 null；min/max/step 同原生
const numberProps = {
  value: { type: Number, default: null, reflect: false },
  min: { type: Number },
  max: { type: Number },
  step: { type: Number },
};

function applyRange(control, host) {
  for (const key of ['min', 'max', 'step']) {
    if (host[key] === undefined) control.removeAttribute(key);
    else control[key] = String(host[key]);
  }
}

// ---- atri-number ----
// 属性：value、min、max、step、placeholder、label、hint、disabled、readonly、required、invalid
// 超出 min/max 或不符合 step 时为无效（提示原生校验文字）
export class AtriNumber extends FieldBase {
  static properties = {
    ...FieldBase.common,
    ...numberProps,
    placeholder: { type: String, default: '' },
    readonly: { type: Boolean },
  };

  makeControl() {
    return el('input', { type: 'number', attrs: { inputmode: 'decimal' } });
  }

  readControl() {
    const raw = this._control.value;
    this._props.value = raw === '' ? null : Number(raw);
  }

  update(changed) {
    super.update(changed);
    applyRange(this._control, this);
    this._control.placeholder = this.placeholder;
    this._control.readOnly = this.readonly;
    const text = this.value === null || this.value === undefined || Number.isNaN(this.value) ? '' : String(this.value);
    if (changed.has('value') && this._control.value !== text) this._control.value = text;
  }

  formValue() {
    return this.isEmpty() ? null : this.value;
  }

  syncFormValue() {
    super.syncFormValue();
    const v = this._control?.validity;
    if (this.internals && !this.invalid && v && (v.rangeOverflow || v.rangeUnderflow || v.stepMismatch || v.badInput)) {
      this.internals.setValidity({ customError: true }, this._control.validationMessage || '数值无效', this._control);
    }
  }

  formResetCallback() {
    const raw = this.getAttribute('value');
    this.value = raw === null || raw === '' ? null : Number(raw);
  }
}

// ---- atri-slider ----
// 属性：value、min(默认 0)、max(默认 100)、step(默认 1)、label、hint、disabled、invalid、show-value(显示当前值)
// 事件：input（拖动中）、change（松开）
export class AtriSlider extends FieldBase {
  static properties = {
    ...FieldBase.common,
    ...numberProps,
    min: { type: Number, default: 0 },
    max: { type: Number, default: 100 },
    step: { type: Number, default: 1 },
    showValue: { type: Boolean },
  };

  makeControl() {
    return el('input', { type: 'range' });
  }

  wrapControl(control) {
    this._output = el('output', { className: 'atri-slider-value', attrs: { part: 'value' } });
    return el('div', { className: 'atri-slider-row' }, control, this._output);
  }

  readControl() {
    this._props.value = Number(this._control.value);
    this._output.textContent = this._control.value;
  }

  update(changed) {
    super.update(changed);
    applyRange(this._control, this);
    if (this.value === null || this.value === undefined) {
      // 没给值时按原生规则取中间值，并记下来以便提交
      this._props.value = Number(this._control.value);
    } else if (Number(this._control.value) !== this.value) {
      this._control.value = String(this.value);
      this._props.value = Number(this._control.value);
    }
    this._output.textContent = String(this.value);
    this._output.hidden = !this.showValue;
  }

  formResetCallback() {
    const raw = this.getAttribute('value');
    this.value = raw === null || raw === '' ? null : Number(raw);
  }
}

define('atri-select', AtriSelect);
define('atri-number', AtriNumber);
define('atri-slider', AtriSlider);
