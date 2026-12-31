// atri-checkbox、atri-switch、atri-radio-group
import { AtriElement, define, el, nextId } from './base.js';
import { normalizeOptions } from './pickers.js';

// ---- 勾选类公共部分 ----
// 属性：checked、value(勾选时提交的值，默认 "on")、label、hint、disabled、required、invalid
// 事件：change（detail.checked）
class ToggleBase extends AtriElement {
  static formAssociated = true;
  static properties = {
    checked: { type: Boolean, reflect: false },
    value: { type: String, default: 'on' },
    label: { type: String, default: '' },
    hint: { type: String, default: '' },
    disabled: { type: Boolean },
    required: { type: Boolean },
    invalid: { type: String, default: '' },
  };

  static role = 'checkbox';

  build(root) {
    const id = nextId('toggle');
    this._control = el('input', { id, type: 'checkbox', className: 'atri-toggle-input', attrs: { part: 'control', role: this.constructor.role, form: '' } });
    this._label = el('label', { className: 'atri-toggle-label', htmlFor: id, attrs: { part: 'label' } });
    this._hint = el('div', { className: 'atri-field-hint', attrs: { part: 'hint' } });
    this._control.addEventListener('change', (ev) => {
      ev.stopPropagation();
      this._props.checked = this._control.checked;
      this.syncFormValue();
      this.emit('change', { checked: this.checked });
    });
    this.classList.add('atri-toggle', `atri-${this.constructor.role}`);
    root.append(el('div', { className: 'atri-toggle-row' }, this._control, this._label), this._hint);
  }

  update() {
    this._control.checked = Boolean(this.checked);
    this._control.disabled = this.isDisabled;
    this._label.textContent = this.label;
    const msg = this.invalid ? this.validationText : this.hint;
    this._hint.textContent = msg;
    this._hint.hidden = !msg;
    this._hint.classList.toggle('is-error', Boolean(this.invalid));
  }

  formValue() {
    return this.checked ? this.value : null;
  }

  syncFormValue() {
    super.syncFormValue();
    if (this.internals && !this.invalid && this.required && !this.checked) {
      this.internals.setValidity({ valueMissing: true }, '请勾选此项', this._control);
    }
  }

  formResetCallback() {
    this.checked = this.hasAttribute('checked');
  }

  focus(options) {
    this._control?.focus(options);
  }
}

export class AtriCheckbox extends ToggleBase {}

export class AtriSwitch extends ToggleBase {
  static role = 'switch';
}

// ---- atri-radio-group ----
// 属性：options（JS 数组 [{value,label,disabled?}] 或字符串数组；HTML 里可写 JSON）、value、label、
//       direction(row|column)、disabled、required、invalid
// 事件：change（detail.value）
export class AtriRadioGroup extends AtriElement {
  static formAssociated = true;
  static properties = {
    options: { default: [], reflect: false },
    value: { type: String, default: '', reflect: false },
    label: { type: String, default: '' },
    hint: { type: String, default: '' },
    direction: { type: String, default: 'row' },
    disabled: { type: Boolean },
    required: { type: Boolean },
    invalid: { type: String, default: '' },
  };

  build(root) {
    this._group = nextId('radio');
    this._legend = el('div', { className: 'atri-field-label', id: `${this._group}-label`, attrs: { part: 'label' } });
    this._list = el('div', { className: 'atri-radio-list', attrs: { role: 'radiogroup', part: 'list', 'aria-labelledby': this._legend.id } });
    this._hint = el('div', { className: 'atri-field-hint', attrs: { part: 'hint' } });
    this._list.addEventListener('change', (ev) => {
      ev.stopPropagation();
      this._props.value = ev.target.value;
      this.syncFormValue();
      this.emit('change', { value: this.value });
    });
    this.classList.add('atri-field');
    root.append(this._legend, this._list, this._hint);
  }

  update(changed) {
    if (changed.has('options')) {
      this._list.replaceChildren(...normalizeOptions(this.options).map((o) => {
        const input = el('input', { type: 'radio', name: this._group, value: o.value, disabled: o.disabled, dataset: { optDisabled: o.disabled ? '1' : '' }, attrs: { form: '' } });
        return el('label', { className: 'atri-radio-item' }, input, el('span', { textContent: o.label }));
      }));
    }
    for (const input of this._list.querySelectorAll('input')) {
      input.checked = input.value === this.value;
      input.disabled = this.isDisabled || input.dataset.optDisabled === '1';
    }
    this._list.dataset.direction = this.direction;
    this._legend.textContent = this.label;
    this._legend.hidden = !this.label;
    const msg = this.invalid ? this.validationText : this.hint;
    this._hint.textContent = msg;
    this._hint.hidden = !msg;
    this._hint.classList.toggle('is-error', Boolean(this.invalid));
  }

  formValue() {
    return this.value || null;
  }

  syncFormValue() {
    super.syncFormValue();
    if (this.internals && !this.invalid && this.required && !this.value) {
      this.internals.setValidity({ valueMissing: true }, '请选择一项', this._list?.querySelector('input') ?? undefined);
    }
  }

  formResetCallback() {
    this.value = this.getAttribute('value') ?? '';
  }

  focus(options) {
    (this._list?.querySelector('input:checked') ?? this._list?.querySelector('input:not(:disabled)'))?.focus(options);
  }
}

define('atri-checkbox', AtriCheckbox);
define('atri-switch', AtriSwitch);
define('atri-radio-group', AtriRadioGroup);
