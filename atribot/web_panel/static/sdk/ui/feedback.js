// atri-dialog、atri-drawer、toast()、confirm()、prompt()
import { AtriElement, define, el } from './base.js';
import './inputs.js';

// ---- 模态浮层公共部分（基于原生 <dialog> showModal，自动接管焦点、Esc 与顶层叠放）----
// 属性：open、title、closable（默认 true，控制关闭按钮/遮罩点击/Esc）、maskClosable（默认 true）
// 插槽（Light DOM）：普通子节点进正文区，带 slot="footer" 的子节点进底栏
// 事件：open、close（detail: { returnValue }）、cancel（可 preventDefault 阻止关闭）
class OverlayBase extends AtriElement {
  static properties = {
    open: { type: Boolean },
    title: { type: String, default: '' },
    noClose: { type: Boolean },
    noMaskClose: { type: Boolean },
  };

  static dialogClass = 'atri-overlay-native';

  build(root) {
    const initialNodes = Array.from(root.childNodes);
    this.returnValue = '';

    this._titleEl = el('div', { className: 'atri-overlay-title', attrs: { part: 'title' } });
    this._closeBtn = el('button', {
      type: 'button',
      className: 'atri-overlay-close',
      textContent: '×',
      attrs: { 'aria-label': '关闭', part: 'close' },
      on: { click: () => this.requestClose('close') },
    });
    this._header = el('header', { className: 'atri-overlay-header', attrs: { part: 'header' } }, this._titleEl, this._closeBtn);
    this._body = el('div', { className: 'atri-overlay-body', attrs: { part: 'body' } });
    this._footer = el('footer', { className: 'atri-overlay-footer', attrs: { part: 'footer' } });
    this._panel = el('div', { className: 'atri-overlay-panel', attrs: { part: 'panel' } }, this._header, this._body, this._footer);
    this._dialog = el('dialog', { className: this.constructor.dialogClass }, this._panel);

    for (const node of initialNodes) {
      if (node.nodeType === 1 && node.getAttribute('slot') === 'footer') {
        this._footer.append(node);
      } else {
        this._body.append(node);
      }
    }

    this._dialog.addEventListener('cancel', (ev) => {
      ev.preventDefault();
      if (!this.closable) return;
      this.requestClose('cancel');
    });

    this._dialog.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape' && !ev.defaultPrevented && this.closable) {
        ev.preventDefault();
        ev.stopPropagation();
        this.requestClose('cancel');
      }
    });

    this._dialog.addEventListener('click', (ev) => {
      if (ev.target === this._dialog && this.closable && this.maskClosable) {
        this.requestClose('backdrop');
      }
    });

    this._dialog.addEventListener('close', () => {
      if (this.open) {
        this.open = false;
      }
      this._emitClosed();
    });

    root.append(this._dialog);
  }

  get closable() {
    return !this.noClose;
  }

  set closable(val) {
    this.noClose = !val;
  }

  get maskClosable() {
    return !this.noMaskClose;
  }

  set maskClosable(val) {
    this.noMaskClose = !val;
  }

  get bodyElement() {
    return this._body;
  }

  get footerElement() {
    return this._footer;
  }

  requestClose(reason = '') {
    if (reason === 'cancel' || reason === 'backdrop' || reason === 'close') {
      const ok = this.emit('cancel', { reason }, { cancelable: true });
      if (!ok) return false;
    }
    this.close(reason);
    return true;
  }

  show() {
    clearTimeout(this._closeTimer);
    this._closeTimer = null;
    this._dialog?.classList.remove('is-closing');
    this._closedEmitted = false;
    this.open = true;
    if (this._dialog && !this._dialog.open) {
      this.returnValue = '';
      this._dialog.showModal();
      this.emit('open', {});
    }
  }

  close(returnValue = '') {
    this.returnValue = returnValue;
    const wasOpen = Boolean(this._dialog?.open || this.open);
    if (!wasOpen) return;

    if (this._dialog?.open) {
      if (this._dialog.classList.contains('is-closing')) return;
      this._dialog.classList.add('is-closing');
      clearTimeout(this._closeTimer);
      this._closeTimer = setTimeout(() => {
        this._closeTimer = null;
        this._dialog?.classList.remove('is-closing');
        if (this._dialog?.open) {
          this._dialog.close(returnValue);
        }
        if (this.open) this.open = false;
        this._emitClosed();
      }, 180);
      return;
    }

    if (this.open) {
      this.open = false;
    }
    this._emitClosed();
  }

  _emitClosed() {
    if (this._closedEmitted) return;
    this._closedEmitted = true;
    this.emit('close', { returnValue: this.returnValue });
  }

  update(changed) {
    this._titleEl.textContent = this.title;
    this._closeBtn.hidden = !this.closable;
    this._header.hidden = !this.title && !this.closable;
    this._footer.hidden = this._footer.childElementCount === 0;

    if (changed.has('open')) {
      if (this.open && !this._dialog.open) {
        this._closedEmitted = false;
        this.returnValue = '';
        this._dialog.showModal();
        this.emit('open', {});
      } else if (!this.open && this._dialog.open) {
        this._dialog.close(this.returnValue);
        this._emitClosed();
      }
    }
  }
}

// ---- atri-dialog ----
// 额外属性：width（CSS 宽度，如 "480px"）
export class AtriDialog extends OverlayBase {
  static dialogClass = 'atri-overlay-native atri-dialog-native';
  static properties = {
    ...OverlayBase.properties,
    width: { type: String, default: '' },
  };

  update(changed) {
    super.update(changed);
    this._panel.style.maxWidth = this.width || '';
  }
}

// ---- atri-drawer ----
// 额外属性：placement('right' | 'left'，默认 'right')、width（CSS 宽度，默认 '380px'）
export class AtriDrawer extends OverlayBase {
  static dialogClass = 'atri-overlay-native atri-drawer-native';
  static properties = {
    ...OverlayBase.properties,
    placement: { type: String, default: 'right' },
    width: { type: String, default: '' },
  };

  update(changed) {
    super.update(changed);
    this._dialog.dataset.placement = this.placement === 'left' ? 'left' : 'right';
    this._panel.style.width = this.width || '';
  }
}

// ---- toast() ----
// 用法：toast('已保存') 或 toast({ message: '失败', type: 'error', duration: 4000 })
//       也可 toast('失败', 'error') 或 toast('提示', { type: 'success', duration: 2000 })
// 返回 { close() } 句柄
let toastHost = null;

function ensureToastHost() {
  if (toastHost && toastHost.isConnected) return toastHost;
  toastHost = el('div', {
    className: 'atri-toast-host',
    attrs: { role: 'region', 'aria-label': '通知', 'aria-live': 'polite' },
  });
  document.body.append(toastHost);
  return toastHost;
}

export function toast(messageOrOpts, typeOrOpts = 'info') {
  let opts;
  if (typeof messageOrOpts === 'object' && messageOrOpts !== null) {
    opts = messageOrOpts;
  } else if (typeof typeOrOpts === 'string') {
    opts = { message: messageOrOpts, type: typeOrOpts };
  } else {
    opts = { ...typeOrOpts, message: messageOrOpts };
  }
  const message = String(opts.message ?? '');
  const type = ['info', 'success', 'warning', 'error'].includes(opts.type) ? opts.type : 'info';
  const duration = opts.duration === undefined ? 3200 : Number(opts.duration);

  const host = ensureToastHost();
  let closed = false;
  let timer = null;

  const close = () => {
    if (closed) return;
    closed = true;
    if (timer) clearTimeout(timer);
    item.remove();
  };

  const closeBtn = el('button', {
    type: 'button',
    className: 'atri-toast-close',
    textContent: '×',
    attrs: { 'aria-label': '关闭通知' },
    on: { click: close },
  });
  const item = el('div', {
    className: 'atri-toast',
    dataset: { type },
    attrs: { role: type === 'error' ? 'alert' : 'status' },
  }, el('span', { className: 'atri-toast-text', textContent: message }), closeBtn);

  host.append(item);
  if (duration > 0) timer = setTimeout(close, duration);
  return { close, element: item };
}

// ---- confirm() ----
// 用法：await confirm('确定删除？') 或 await confirm({ title, message, confirmText, cancelText, danger: true })
// 返回 Promise<boolean>
export function confirm(messageOrOpts) {
  const opts = typeof messageOrOpts === 'string' ? { message: messageOrOpts } : (messageOrOpts ?? {});
  const {
    title = '确认操作',
    message = '',
    confirmText = '确定',
    cancelText = '取消',
    danger = false,
  } = opts;

  return new Promise((resolve) => {
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      dlg.close();
      resolve(result);
      queueMicrotask(() => dlg.remove());
    };

    const cancelBtn = el('atri-button', {
      textContent: cancelText,
      on: { click: () => finish(false) },
    });
    const okBtn = el('atri-button', {
      textContent: confirmText,
      attrs: { variant: danger ? 'danger' : 'primary' },
      on: { click: () => finish(true) },
    });
    const footer = el('div', { className: 'atri-overlay-actions', attrs: { slot: 'footer' } }, cancelBtn, okBtn);
    const body = el('p', { className: 'atri-confirm-message', textContent: String(message) });

    const dlg = el('atri-dialog', {
      attrs: { title, width: '420px' },
      on: { close: () => finish(false) },
    }, body, footer);

    document.body.append(dlg);
    dlg.show();
    queueMicrotask(() => okBtn.focus());
  });
}

// ---- prompt() ----
// 用法：await prompt('请输入新名称', '默认值') 或 await prompt({ title, message, label, defaultValue, placeholder, required, validate })
// 返回 Promise<string | null>（取消返回 null）
export function prompt(messageOrOpts, defaultValue = '') {
  const opts = typeof messageOrOpts === 'string'
    ? { message: messageOrOpts, defaultValue }
    : (messageOrOpts ?? {});
  const {
    title = '请输入',
    message = '',
    label = '',
    placeholder = '',
    type = 'text',
    required = false,
    confirmText = '确定',
    cancelText = '取消',
    validate = null,
  } = opts;
  const initVal = opts.defaultValue !== undefined ? String(opts.defaultValue) : '';

  return new Promise((resolve) => {
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      dlg.close();
      resolve(result);
      queueMicrotask(() => dlg.remove());
    };

    const input = el('atri-input', {
      value: initVal,
      attrs: { label, placeholder, type, required },
    });

    const submit = () => {
      const val = String(input.value ?? '');
      if (required && !val.trim()) {
        input.invalid = '此项必填';
        input.focus();
        return;
      }
      if (typeof validate === 'function') {
        const err = validate(val);
        if (err) {
          input.invalid = String(err);
          input.focus();
          return;
        }
      }
      input.invalid = '';
      finish(val);
    };

    input.addEventListener('input', () => {
      if (input.invalid) input.invalid = '';
    });
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        submit();
      }
    });

    const desc = message ? el('p', { className: 'atri-confirm-message', textContent: String(message) }) : null;
    const cancelBtn = el('atri-button', {
      textContent: cancelText,
      on: { click: () => finish(null) },
    });
    const okBtn = el('atri-button', {
      textContent: confirmText,
      attrs: { variant: 'primary' },
      on: { click: submit },
    });
    const footer = el('div', { className: 'atri-overlay-actions', attrs: { slot: 'footer' } }, cancelBtn, okBtn);

    const dlg = el('atri-dialog', {
      attrs: { title, width: '420px' },
      on: { close: () => finish(null) },
    }, desc, input, footer);

    document.body.append(dlg);
    dlg.show();
    queueMicrotask(() => {
      input.focus();
      input.select();
    });
  });
}

define('atri-dialog', AtriDialog);
define('atri-drawer', AtriDrawer);
