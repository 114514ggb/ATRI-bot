// JSON Schema 表单生成器（M5.12 & M5.13）：
// - 支持类型：string / number / integer / boolean / enum / array / object
// - 支持关键字：title, description, default, required, enum, enumNames(x-enum-labels),
//   minLength, maxLength, pattern, minimum, maximum, multipleOf, minItems, maxItems,
//   readOnly, format('password'|'textarea'|'json'), x-widget('textarea'|'radio'|'switch'|'checkbox'|'slider'|'json'|'code')
// - 能力：自动补齐 schema 默认值、实时/提交校验（错误写入对应子控件 invalid）、脏数据追踪与提示栏、markSaved()/reset()。
import { AtriElement, define, el } from './base.js';
import { deepClone, diffObjects, getPath, setPath } from './editors.js';

function normalizeSchemaType(propSchema) {
  if (!propSchema || typeof propSchema !== 'object') return 'string';
  let t = propSchema.type;
  if (Array.isArray(t)) {
    t = t.find((x) => x !== 'null') || 'string';
  }
  if (!t) {
    if (Array.isArray(propSchema.enum)) return 'string';
    if (propSchema.properties) return 'object';
    if (propSchema.items) return 'array';
    return 'string';
  }
  return t;
}

/** 依据 JSON Schema 为缺失字段补齐默认值（不改写原传入对象） */
export function resolveSchemaDefaults(schema, initialValue) {
  if (!schema || typeof schema !== 'object') return deepClone(initialValue);
  const type = normalizeSchemaType(schema);

  if (type === 'object') {
    const base = initialValue && typeof initialValue === 'object' && !Array.isArray(initialValue)
      ? deepClone(initialValue)
      : schema.default && typeof schema.default === 'object'
        ? deepClone(schema.default)
        : {};
    for (const [key, sub] of Object.entries(schema.properties ?? {})) {
      const resolved = resolveSchemaDefaults(sub, base[key]);
      if (resolved !== undefined) base[key] = resolved;
    }
    return base;
  }

  if (initialValue !== undefined) return deepClone(initialValue);
  if (schema.default !== undefined) return deepClone(schema.default);

  if (type === 'array') return [];
  if (type === 'boolean') return false;
  if (type === 'string') return '';
  if (type === 'number' || type === 'integer') return null;
  return undefined;
}

/** 校验单个字段值，返回错误提示字符串（'' 表示通过） */
export function validateFieldValue(propSchema, val, isRequired = false) {
  if (!propSchema || typeof propSchema !== 'object') return '';
  const type = normalizeSchemaType(propSchema);

  const isEmpty =
    val === undefined ||
    val === null ||
    (type === 'string' && val === '') ||
    (type === 'array' && Array.isArray(val) && val.length === 0);

  if (isRequired && type !== 'boolean' && isEmpty) {
    return '此项为必填';
  }
  if (isRequired && type === 'boolean' && propSchema['x-widget'] === 'checkbox' && val !== true) {
    return '请勾选此项';
  }
  if (val === undefined || val === null || (type === 'string' && val === '')) {
    return '';
  }

  if (Array.isArray(propSchema.enum) && !propSchema.enum.includes(val)) {
    return `取值须为 ${propSchema.enum.join(' / ')} 之一`;
  }

  if (type === 'string') {
    const s = String(val);
    if (typeof propSchema.minLength === 'number' && s.length < propSchema.minLength) {
      return `最少需要 ${propSchema.minLength} 个字符`;
    }
    if (typeof propSchema.maxLength === 'number' && s.length > propSchema.maxLength) {
      return `最多允许 ${propSchema.maxLength} 个字符`;
    }
    if (propSchema.pattern) {
      try {
        if (!new RegExp(propSchema.pattern).test(s)) {
          return propSchema['x-pattern-message'] || `不符合格式要求 (${propSchema.pattern})`;
        }
      } catch {
        // 忽略非法正则
      }
    }
  } else if (type === 'number' || type === 'integer') {
    if (typeof val !== 'number' || Number.isNaN(val)) {
      return '请输入有效数字';
    }
    if (type === 'integer' && !Number.isInteger(val)) {
      return '必须为整数';
    }
    if (typeof propSchema.minimum === 'number' && val < propSchema.minimum) {
      return `不能小于 ${propSchema.minimum}`;
    }
    if (typeof propSchema.maximum === 'number' && val > propSchema.maximum) {
      return `不能大于 ${propSchema.maximum}`;
    }
    if (typeof propSchema.exclusiveMinimum === 'number' && val <= propSchema.exclusiveMinimum) {
      return `必须大于 ${propSchema.exclusiveMinimum}`;
    }
    if (typeof propSchema.exclusiveMaximum === 'number' && val >= propSchema.exclusiveMaximum) {
      return `必须小于 ${propSchema.exclusiveMaximum}`;
    }
    if (typeof propSchema.multipleOf === 'number' && propSchema.multipleOf > 0) {
      const ratio = val / propSchema.multipleOf;
      if (Math.abs(ratio - Math.round(ratio)) > 1e-9) {
        return `必须为 ${propSchema.multipleOf} 的整数倍`;
      }
    }
  } else if (type === 'array') {
    if (!Array.isArray(val)) return '必须为数组';
    if (typeof propSchema.minItems === 'number' && val.length < propSchema.minItems) {
      return `至少需要 ${propSchema.minItems} 项`;
    }
    if (typeof propSchema.maxItems === 'number' && val.length > propSchema.maxItems) {
      return `最多允许 ${propSchema.maxItems} 项`;
    }
  } else if (type === 'object') {
    if (typeof val !== 'object' || Array.isArray(val)) {
      return '必须为对象';
    }
  }
  return '';
}

function buildEnumOptions(propSchema) {
  const values = propSchema.enum ?? [];
  const labels = propSchema.enumNames ?? propSchema['x-enum-labels'] ?? [];
  return values.map((v, idx) => ({
    value: String(v),
    label: labels[idx] !== undefined ? String(labels[idx]) : String(v),
    raw: v,
  }));
}

export class AtriForm extends AtriElement {
  static properties = {
    schema: { reflect: false, default: null },
    value: { reflect: false, default: null },
    disabled: { type: Boolean, default: false },
    readonly: { type: Boolean, default: false },
    showDirtyBanner: { type: Boolean, default: false },
    submitText: { type: String, default: '' },
    resetText: { type: String, default: '' },
  };

  constructor() {
    super();
    this._data = {};
    this._baseline = {};
    this._controls = new Map(); // path -> { control, schema, required, isJson? }
    this._errors = {};
    this._lastSchemaRef = null;
    this._lastSyncedValueRef = null;
  }

  build(root) {
    this._dirtyBar = el('div', { className: 'atri-form-dirty-bar', hidden: true, attrs: { part: 'dirty-bar' } },
      this._dirtyText = el('span', { className: 'atri-form-dirty-text' }),
      el('atri-button', {
        textContent: '还原更改',
        attrs: { size: 'sm', variant: 'ghost' },
        on: { click: () => this.reset() },
      }),
    );

    this._fieldsRoot = el('div', { className: 'atri-form-fields', attrs: { part: 'fields' } });
    this._actionsBar = el('div', { className: 'atri-form-actions', hidden: true, attrs: { part: 'actions' } },
      this._submitBtn = el('atri-button', { attrs: { type: 'submit', variant: 'primary' } }),
      this._resetBtn = el('atri-button', { attrs: { type: 'button' }, on: { click: () => this.reset() } }),
    );

    this._form = el('form', {
      className: 'atri-schema-form',
      noValidate: true,
      on: {
        submit: (ev) => {
          ev.preventDefault();
          this._onSubmit();
        },
      },
    }, this._dirtyBar, this._fieldsRoot, this._actionsBar);

    root.append(this._form);
  }

  get dirty() {
    return this.diffs.length > 0;
  }

  get diffs() {
    return diffObjects(this._baseline, this._data);
  }

  get errors() {
    return { ...this._errors };
  }

  /** 将当前值记为已保存基线，清除脏标记 */
  markSaved() {
    this._baseline = deepClone(this._data);
    this._refreshDirtyState();
  }

  /** 还原到初始/上次保存的基线值 */
  reset() {
    this._data = deepClone(this._baseline);
    this._errors = {};
    this._syncControlsFromData();
    const nextVal = deepClone(this._data);
    this._lastSyncedValueRef = nextVal;
    this.value = nextVal;
    this._refreshDirtyState();
    this.emit('reset', { value: deepClone(this._data) });
    this.emit('change', { value: deepClone(this._data), dirty: false, diffs: [] });
  }

  /** 校验全部字段；通过返回 true，失败把错误写到对应控件并返回 false */
  validate() {
    const errors = {};
    for (const [path, entry] of this._controls.entries()) {
      const { control, schema, required, isJson } = entry;
      if (isJson && control.isValidJson === false) {
        const msg = control._parseError || 'JSON 格式不正确';
        errors[path] = msg;
        control.invalid = msg;
        continue;
      }
      const val = getPath(this._data, path);
      const err = validateFieldValue(schema, val, required);
      control.invalid = err;
      if (err) errors[path] = err;
    }
    this._errors = errors;
    return Object.keys(errors).length === 0;
  }

  _onSubmit() {
    const ok = this.validate();
    if (!ok) {
      this.emit('invalid', { errors: this.errors, value: deepClone(this._data) });
      return false;
    }
    this.emit('submit', {
      value: deepClone(this._data),
      dirty: this.dirty,
      diffs: this.diffs,
    });
    return true;
  }

  _parseSchema() {
    if (!this.schema) return null;
    if (typeof this.schema === 'string') {
      try {
        return JSON.parse(this.schema);
      } catch {
        return null;
      }
    }
    return typeof this.schema === 'object' ? this.schema : null;
  }

  _rebuildForm(schema) {
    this._controls.clear();
    this._fieldsRoot.replaceChildren();
    this._errors = {};
    if (!schema) return;
    this._renderSchemaObject(schema, '', this._fieldsRoot);
  }

  _renderSchemaObject(objSchema, prefix, container) {
    const props = objSchema.properties ?? {};
    const reqSet = new Set(Array.isArray(objSchema.required) ? objSchema.required : []);

    for (const [key, propSchema] of Object.entries(props)) {
      if (!propSchema || typeof propSchema !== 'object') continue;
      const path = prefix ? `${prefix}.${key}` : key;
      const isReq = reqSet.has(key);
      const type = normalizeSchemaType(propSchema);
      const widget = propSchema['x-widget'] || '';

      // 嵌套固定结构 object（含 properties 且未指定 json 编辑器）递归成 fieldset 分组
      if (type === 'object' && propSchema.properties && widget !== 'json') {
        const legend = el('legend', { className: 'atri-form-group-title', textContent: propSchema.title || key });
        const desc = propSchema.description
          ? el('div', { className: 'atri-form-group-desc', textContent: propSchema.description })
          : null;
        const inner = el('div', { className: 'atri-form-fields' });
        this._renderSchemaObject(propSchema, path, inner);
        container.append(el('fieldset', { className: 'atri-form-group', dataset: { fieldPath: path } }, legend, desc, inner));
        continue;
      }

      const control = this._createControl(path, key, propSchema, isReq);
      container.append(control);
    }
  }

  _createControl(path, key, propSchema, isRequired) {
    const type = normalizeSchemaType(propSchema);
    const widget = propSchema['x-widget'] || '';
    const label = propSchema.title || key;
    const hint = propSchema.description || '';
    const readOnly = Boolean(this.readonly || propSchema.readOnly);
    const disabled = Boolean(this.isDisabled || readOnly);
    const curVal = getPath(this._data, path);

    let control;
    let isJson = false;

    // 1. enum 枚举 → radio-group 或 select
    if (Array.isArray(propSchema.enum)) {
      const enumOpts = buildEnumOptions(propSchema);
      const rawByStr = new Map(enumOpts.map((o) => [o.value, o.raw]));
      const tag = widget === 'radio' ? 'atri-radio-group' : 'atri-select';
      control = el(tag, {
        options: enumOpts,
        attrs: {
          label,
          hint,
          required: isRequired,
          disabled,
          ...(tag === 'atri-select' && !isRequired ? { placeholder: '请选择' } : {}),
        },
      });
      control.value = curVal === undefined || curVal === null ? '' : String(curVal);
      control.addEventListener('change', (ev) => {
        if (ev.target !== control) return;
        const strV = ev.detail?.value ?? control.value;
        const mapped = strV === '' ? undefined : (rawByStr.has(strV) ? rawByStr.get(strV) : strV);
        this._handleFieldEdit(path, mapped);
      });
    }
    // 2. boolean → switch 或 checkbox
    else if (type === 'boolean') {
      const tag = widget === 'checkbox' ? 'atri-checkbox' : 'atri-switch';
      control = el(tag, {
        checked: Boolean(curVal),
        attrs: { label, hint, required: isRequired, disabled },
      });
      control.addEventListener('change', (ev) => {
        if (ev.target !== control) return;
        this._handleFieldEdit(path, Boolean(ev.detail?.checked ?? control.checked));
      });
    }
    // 3. number / integer → slider 或 atri-number
    else if (type === 'number' || type === 'integer') {
      const useSlider =
        widget === 'slider' &&
        typeof propSchema.minimum === 'number' &&
        typeof propSchema.maximum === 'number';
      if (useSlider) {
        const step = propSchema.multipleOf ?? (type === 'integer' ? 1 : 0.1);
        control = el('atri-slider', {
          attrs: {
            label,
            hint,
            min: propSchema.minimum,
            max: propSchema.maximum,
            step,
            'show-value': true,
            disabled,
          },
        });
        control.value = typeof curVal === 'number' ? curVal : propSchema.minimum;
      } else {
        const step = propSchema.multipleOf ?? (type === 'integer' ? 1 : 'any');
        control = el('atri-number', {
          attrs: {
            label,
            hint,
            required: isRequired,
            disabled,
            ...(typeof propSchema.minimum === 'number' ? { min: propSchema.minimum } : {}),
            ...(typeof propSchema.maximum === 'number' ? { max: propSchema.maximum } : {}),
            ...(step !== 'any' ? { step } : {}),
          },
        });
        control.value = typeof curVal === 'number' ? curVal : null;
      }
      const onNum = (ev) => {
        if (ev.target !== control) return;
        this._handleFieldEdit(path, control.value);
      };
      control.addEventListener('input', onNum);
      control.addEventListener('change', onNum);
    }
    // 4. array → string 数组用 tags-input；数值或复杂数组用 json-editor
    else if (type === 'array') {
      const itemType = normalizeSchemaType(propSchema.items ?? { type: 'string' });
      if (itemType === 'string' && widget !== 'json' && !propSchema.items?.properties) {
        control = el('atri-tags-input', {
          value: Array.isArray(curVal) ? [...curVal] : [],
          attrs: {
            label,
            hint,
            required: isRequired,
            disabled,
            ...(typeof propSchema.maxItems === 'number' ? { max: propSchema.maxItems } : {}),
          },
        });
        control.addEventListener('change', (ev) => {
          if (ev.target !== control) return;
          this._handleFieldEdit(path, Array.isArray(control.value) ? [...control.value] : []);
        });
      } else {
        isJson = true;
        control = this._createJsonControl(path, label, hint, isRequired, disabled, Array.isArray(curVal) ? curVal : []);
      }
    }
    // 5. 自由形态 object（无 properties 或显式 x-widget=json） → json-editor
    else if (type === 'object') {
      isJson = true;
      control = this._createJsonControl(path, label, hint, isRequired, disabled, curVal && typeof curVal === 'object' ? curVal : {});
    }
    // 6. string → textarea / code-editor / json-editor / password / input
    else {
      if (widget === 'json' || propSchema.format === 'json') {
        isJson = true;
        let initObj = {};
        if (typeof curVal === 'string' && curVal.trim()) {
          try { initObj = JSON.parse(curVal); } catch { initObj = curVal; }
        }
        control = el('atri-json-editor', {
          value: typeof curVal === 'string' ? curVal : JSON.stringify(initObj, null, 2),
          attrs: { label, hint, required: isRequired, disabled, rows: 6 },
        });
        const onJsonStr = (ev) => {
          if (ev.target !== control) return;
          this._handleFieldEdit(path, control.value);
        };
        control.addEventListener('input', onJsonStr);
        control.addEventListener('change', onJsonStr);
      } else if (widget === 'code') {
        control = el('atri-code-editor', {
          value: curVal ?? '',
          attrs: {
            label,
            hint,
            required: isRequired,
            disabled,
            rows: propSchema['x-rows'] || 8,
            language: propSchema['x-language'] || 'plain',
          },
        });
        const onCode = (ev) => {
          if (ev.target !== control) return;
          this._handleFieldEdit(path, control.value);
        };
        control.addEventListener('input', onCode);
        control.addEventListener('change', onCode);
      } else if (widget === 'textarea' || propSchema.format === 'textarea') {
        control = el('atri-textarea', {
          value: curVal ?? '',
          attrs: {
            label,
            hint,
            required: isRequired,
            disabled,
            rows: propSchema['x-rows'] || 3,
            autosize: true,
            ...(typeof propSchema.maxLength === 'number' ? { maxlength: propSchema.maxLength } : {}),
            ...(propSchema['x-placeholder'] ? { placeholder: propSchema['x-placeholder'] } : {}),
          },
        });
        const onTa = (ev) => {
          if (ev.target !== control) return;
          this._handleFieldEdit(path, control.value);
        };
        control.addEventListener('input', onTa);
        control.addEventListener('change', onTa);
      } else {
        const inputType = propSchema.format === 'password' || widget === 'password' ? 'password' : 'text';
        control = el('atri-input', {
          value: curVal ?? '',
          attrs: {
            label,
            hint,
            type: inputType,
            required: isRequired,
            disabled,
            ...(typeof propSchema.maxLength === 'number' ? { maxlength: propSchema.maxLength } : {}),
            ...(propSchema['x-placeholder'] ? { placeholder: propSchema['x-placeholder'] } : {}),
          },
        });
        const onIn = (ev) => {
          if (ev.target !== control) return;
          this._handleFieldEdit(path, control.value);
        };
        control.addEventListener('input', onIn);
        control.addEventListener('change', onIn);
      }
    }

    control.dataset.fieldPath = path;
    this._controls.set(path, { control, schema: propSchema, required: isRequired, isJson, readOnly });
    return control;
  }

  _createJsonControl(path, label, hint, isRequired, disabled, initialObj) {
    const control = el('atri-json-editor', {
      value: JSON.stringify(initialObj, null, 2),
      attrs: { label, hint, required: isRequired, disabled, rows: 6 },
    });
    const onJson = (ev) => {
      if (ev.target !== control) return;
      if (control.isValidJson) {
        const parsed = control.parsedValue;
        if (parsed !== undefined) {
          this._handleFieldEdit(path, parsed, { skipControlSync: true });
        }
      } else {
        this._errors[path] = control._parseError || 'JSON 格式不正确';
        this._refreshDirtyState();
      }
    };
    control.addEventListener('input', onJson);
    control.addEventListener('change', onJson);
    return control;
  }

  _handleFieldEdit(path, nextVal, { skipControlSync = false } = {}) {
    setPath(this._data, path, nextVal);
    const entry = this._controls.get(path);
    if (entry) {
      const err = entry.isJson && entry.control.isValidJson === false
        ? (entry.control._parseError || 'JSON 格式不正确')
        : validateFieldValue(entry.schema, nextVal, entry.required);
      entry.control.invalid = err;
      if (err) this._errors[path] = err;
      else delete this._errors[path];
      if (!skipControlSync && entry.isJson && entry.control.isValidJson) {
        // 保持用户当前正在编辑的文本格式，不强制重排
      }
    }

    const nextValClone = deepClone(this._data);
    this._lastSyncedValueRef = nextValClone;
    this.value = nextValClone;

    const diffs = this.diffs;
    this._refreshDirtyState(diffs);
    this.emit('change', {
      path,
      value: deepClone(this._data),
      dirty: diffs.length > 0,
      diffs,
    });
  }

  _syncControlsFromData() {
    for (const [path, entry] of this._controls.entries()) {
      const { control, schema, isJson, readOnly } = entry;
      const val = getPath(this._data, path);
      const type = normalizeSchemaType(schema);
      control.disabled = Boolean(this.isDisabled || readOnly);
      control.invalid = '';

      if (isJson) {
        const str = typeof val === 'string' ? val : JSON.stringify(val ?? (type === 'array' ? [] : {}), null, 2);
        control.value = str;
      } else if (type === 'boolean') {
        control.checked = Boolean(val);
      } else if (Array.isArray(schema.enum)) {
        control.value = val === undefined || val === null ? '' : String(val);
      } else if (type === 'number' || type === 'integer') {
        control.value = typeof val === 'number' ? val : (control.tagName === 'ATRI-SLIDER' ? (schema.minimum ?? 0) : null);
      } else if (type === 'array') {
        control.value = Array.isArray(val) ? [...val] : [];
      } else {
        control.value = val ?? '';
      }
    }
  }

  _refreshDirtyState(precomputedDiffs) {
    const diffs = precomputedDiffs ?? this.diffs;
    const isDirty = diffs.length > 0;
    this.toggleAttribute('dirty', isDirty);
    this._dirtyBar.hidden = !(this.showDirtyBanner && isDirty);
    if (isDirty) {
      this._dirtyText.textContent = `有 ${diffs.length} 项未保存更改`;
    }
    if (this._resetBtn) {
      this._resetBtn.disabled = this.isDisabled || !isDirty;
    }
  }

  update(changed) {
    const schemaObj = this._parseSchema();
    const schemaChanged = changed.has('schema') || this.schema !== this._lastSchemaRef;

    if (schemaChanged) {
      this._lastSchemaRef = this.schema;
      const resolved = resolveSchemaDefaults(schemaObj, this.value ?? undefined);
      this._data = resolved && typeof resolved === 'object' ? resolved : {};
      this._baseline = deepClone(this._data);
      const nextVal = deepClone(this._data);
      this._lastSyncedValueRef = nextVal;
      this.value = nextVal;
      this._rebuildForm(schemaObj);
    } else if (changed.has('value') && this.value !== this._lastSyncedValueRef) {
      this._lastSyncedValueRef = this.value;
      const resolved = resolveSchemaDefaults(schemaObj, this.value ?? undefined);
      this._data = resolved && typeof resolved === 'object' ? resolved : {};
      this._baseline = deepClone(this._data);
      this._syncControlsFromData();
    } else if (changed.has('disabled') || changed.has('readonly')) {
      for (const entry of this._controls.values()) {
        entry.control.disabled = Boolean(this.isDisabled || entry.readOnly);
      }
    }

    const hasSubmit = Boolean(this.submitText);
    const hasReset = Boolean(this.resetText);
    this._actionsBar.hidden = !(hasSubmit || hasReset);
    this._submitBtn.hidden = !hasSubmit;
    this._submitBtn.textContent = this.submitText || '保存';
    this._submitBtn.disabled = this.isDisabled;
    this._resetBtn.hidden = !hasReset;
    this._resetBtn.textContent = this.resetText || '重置';

    this._refreshDirtyState();
  }
}

define('atri-form', AtriForm);
