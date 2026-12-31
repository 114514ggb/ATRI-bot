// 组件基类：属性反射、事件、可选 Shadow DOM、表单关联。
//
// 子类声明：
//   static properties = { label: { type: String, default: '' }, disabled: { type: Boolean } }
//     reflect: false 表示只存在 JS 属性里（适合对象、数组等不能写进 attribute 的值）
//   static shadow = false        // true 时渲染到 shadowRoot，用 CSS 变量和 ::part() 暴露样式
//   static formAssociated = true // 参与原生 <form> 提交与校验
//   build(root)                  // 首次连接时创建内部 DOM（只调用一次）
//   update(changed)              // 属性变化后同步 DOM，changed 为变化的属性名集合（微任务合并）
// 注册用 define(tag, cls)，它会生成属性访问器。渲染一律用 textContent。

const toAttr = (name) => name.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`);

function fromAttr(type, raw) {
  if (type === Boolean) return raw !== null;
  if (raw === null) return undefined;
  if (type === Number) {
    const n = Number(raw);
    return Number.isNaN(n) ? undefined : n;
  }
  return raw;
}

const GENERATED = Symbol('generated');

// 原型链上（到 HTMLElement 为止）已有手写的访问器就不生成
function hasCustomAccessor(cls, name) {
  for (let proto = cls.prototype; proto && proto !== HTMLElement.prototype; proto = Object.getPrototypeOf(proto)) {
    const desc = Object.getOwnPropertyDescriptor(proto, name);
    if (desc) return !desc.get?.[GENERATED];
  }
  return false;
}

function defineAccessors(cls) {
  for (const [name, opts] of Object.entries(cls.properties)) {
    if (Object.prototype.hasOwnProperty.call(cls.prototype, name) || hasCustomAccessor(cls, name)) continue;
    const attr = toAttr(name);
    const reflect = opts.reflect !== false;
    Object.defineProperty(cls.prototype, name, {
      configurable: true,
      get() {
        if (!reflect) return name in this._props ? this._props[name] : opts.default;
        const value = fromAttr(opts.type, this.getAttribute(attr));
        return value === undefined ? opts.default : value;
      },
      set(value) {
        if (!reflect) {
          const old = this._props[name];
          this._props[name] = value;
          if (old !== value) this.requestUpdate(name);
        } else if (opts.type === Boolean) {
          this.toggleAttribute(attr, Boolean(value));
        } else if (value === null || value === undefined) {
          this.removeAttribute(attr);
        } else {
          this.setAttribute(attr, String(value));
        }
      },
    });
    Object.getOwnPropertyDescriptor(cls.prototype, name).get[GENERATED] = true;
  }
}

export class AtriElement extends HTMLElement {
  static properties = {};
  static shadow = false;
  static formAssociated = false;

  static get observedAttributes() {
    return Object.entries(this.properties)
      .filter(([, opts]) => opts.reflect !== false)
      .map(([name]) => toAttr(name));
  }

  constructor() {
    super();
    this._props = {};
    this._built = false;
    this._pending = new Set();
    this._scheduled = false;
    this._formDisabled = false;
    this.internals = this.constructor.formAssociated ? this.attachInternals() : null;
    this.root = this.constructor.shadow ? this.attachShadow({ mode: 'open' }) : this;
    // 元素升级前就被赋值的属性会遮住原型访问器，先取出，连接后再走 setter
    this._initial = {};
    for (const name of Object.keys(this.constructor.properties)) {
      if (Object.prototype.hasOwnProperty.call(this, name)) {
        this._initial[name] = this[name];
        delete this[name];
      }
    }
  }

  connectedCallback() {
    if (this._built) return;
    this._built = true;
    this.build(this.root);
    // reflect:false 的属性也允许在 HTML 里写初始值：<atri-input value="abc">
    for (const [name, opts] of Object.entries(this.constructor.properties)) {
      const attr = toAttr(name);
      if (opts.reflect === false && !(name in this._initial) && this.hasAttribute(attr)) {
        this._initial[name] = fromAttr(opts.type, this.getAttribute(attr));
      }
    }
    for (const [name, value] of Object.entries(this._initial)) this[name] = value;
    this._initial = {};
    this._pending.clear();
    this.update(new Set(Object.keys(this.constructor.properties)));
    this._syncCommon();
  }

  attributeChangedCallback(attr, oldValue, newValue) {
    if (oldValue === newValue) return;
    const name = Object.keys(this.constructor.properties).find((n) => toAttr(n) === attr);
    if (name) this.requestUpdate(name);
  }

  requestUpdate(name) {
    if (!this._built) return;
    this._pending.add(name);
    if (this._scheduled) return;
    this._scheduled = true;
    queueMicrotask(() => {
      this._scheduled = false;
      const changed = this._pending;
      this._pending = new Set();
      this.update(changed);
      this._syncCommon();
    });
  }

  /** 等待挂起的 update 执行完，测试与链式操作时使用 */
  get updateComplete() {
    return new Promise((resolve) => queueMicrotask(resolve));
  }

  _syncCommon() {
    const props = this.constructor.properties;
    if ('disabled' in props) {
      if (this.isDisabled) this.setAttribute('aria-disabled', 'true');
      else this.removeAttribute('aria-disabled');
    }
    if ('invalid' in props) {
      if (this.invalid) this.setAttribute('aria-invalid', 'true');
      else this.removeAttribute('aria-invalid');
    }
    this.syncFormValue();
  }

  build() {}

  update() {}

  /** 提交到表单的值；返回 null 表示不提交（如未勾选的 checkbox） */
  formValue() {
    return this.value ?? null;
  }

  /**
   * invalid：attribute 不存在为 ''（有效）；存在但为空为 true；有文字时文字即提示。
   * 子类在 properties 里声明 invalid: { type: String } 以便监听变化。
   */
  get invalid() {
    const raw = this.getAttribute('invalid');
    return raw === null ? '' : raw || true;
  }

  set invalid(value) {
    if (!value) this.removeAttribute('invalid');
    else this.setAttribute('invalid', value === true ? '' : String(value));
  }

  get validationText() {
    return typeof this.invalid === 'string' && this.invalid ? this.invalid : '输入无效';
  }

  syncFormValue() {
    if (!this.internals) return;
    const value = this.formValue();
    if (value === null || value === undefined) this.internals.setFormValue(null);
    else if (value instanceof FormData || value instanceof File) this.internals.setFormValue(value);
    else this.internals.setFormValue(String(value));
    if (this.invalid) this.internals.setValidity({ customError: true }, this.validationText);
    else this.internals.setValidity({});
  }

  get form() {
    return this.internals?.form ?? null;
  }

  get name() {
    return this.getAttribute('name') ?? '';
  }

  set name(value) {
    this.setAttribute('name', value);
  }

  checkValidity() {
    return this.internals ? this.internals.checkValidity() : !this.invalid;
  }

  reportValidity() {
    return this.internals ? this.internals.reportValidity() : !this.invalid;
  }

  // 父级 <fieldset disabled> 或 <form> 变化时浏览器回调
  formDisabledCallback(disabled) {
    this._formDisabled = disabled;
    this.requestUpdate('disabled');
  }

  get isDisabled() {
    return Boolean(this.disabled || this._formDisabled);
  }

  /** 派发冒泡、可穿透 shadow 的自定义事件；返回 false 表示被 preventDefault */
  emit(type, detail, { cancelable = false } = {}) {
    return this.dispatchEvent(new CustomEvent(type, { detail, bubbles: true, composed: true, cancelable }));
  }
}

/** 注册组件；同名已注册时跳过（扩展热重载会重复 import） */
export function define(tag, cls) {
  if (customElements.get(tag)) return customElements.get(tag);
  defineAccessors(cls);
  customElements.define(tag, cls);
  return cls;
}

/**
 * 创建元素：el('button', { className: 'x', textContent: 'y', attrs: { part: 'btn' } }, child...)
 * 普通键按 DOM 属性赋值，attrs 里的键按 attribute 设置，on 里的键注册事件。
 */
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  const { attrs, dataset, on, ...rest } = props;
  Object.assign(node, rest);
  if (dataset) Object.assign(node.dataset, dataset);
  for (const [key, value] of Object.entries(attrs ?? {})) {
    if (value === false || value === null || value === undefined) continue;
    node.setAttribute(key, value === true ? '' : String(value));
  }
  for (const [type, fn] of Object.entries(on ?? {})) node.addEventListener(type, fn);
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

let uid = 0;
export const nextId = (prefix = 'atri') => `${prefix}-${++uid}`;
