// hash 路由。视图约定：{ title, mount(container, ctx), unmount?() }
// mount 可返回 Promise；切换时先 unmount 旧视图再挂载新视图，mount 抛错时显示错误卡片。

export class Router extends EventTarget {
  constructor(container, { fallback = '/' } = {}) {
    super();
    this.container = container;
    this.fallback = fallback;
    this.routes = new Map();
    this.current = null; // { path, view }
    this._token = 0;
    this._onHash = () => this.resolve();
  }

  register(path, view) {
    this.routes.set(path, view);
    return this;
  }

  unregister(path) {
    this.routes.delete(path);
    return this;
  }

  get path() {
    const raw = location.hash.replace(/^#/, '') || '/';
    return raw.split('?')[0];
  }

  get query() {
    const idx = location.hash.indexOf('?');
    return new URLSearchParams(idx >= 0 ? location.hash.slice(idx + 1) : '');
  }

  navigate(path) {
    if (this.path === path) this.resolve();
    else location.hash = `#${path}`;
  }

  start() {
    window.addEventListener('hashchange', this._onHash);
    return this.resolve();
  }

  async stop() {
    window.removeEventListener('hashchange', this._onHash);
    await this._unmountCurrent();
  }

  async _unmountCurrent() {
    const cur = this.current;
    this.current = null;
    if (!cur) return;
    try {
      await cur.view.unmount?.();
    } catch (err) {
      console.error('视图卸载失败', cur.path, err);
    }
    this.container.replaceChildren();
  }

  async resolve({ force = false } = {}) {
    const token = ++this._token;
    let path = this.path;
    let view = this.routes.get(path);
    if (!view) {
      path = this.fallback;
      view = this.routes.get(path);
      if (location.hash !== `#${path}`) history.replaceState(null, '', `#${path}`);
    }
    if (!force && this.current?.path === path && this.current.view === view) return;

    await this._unmountCurrent();
    if (token !== this._token) return; // 期间又发生了跳转
    if (!view) return;

    this.current = { path, view };
    this.dispatchEvent(new CustomEvent('change', { detail: { path, view } }));
    try {
      await view.mount(this.container, { path, query: this.query, router: this });
    } catch (err) {
      console.error('视图加载失败', path, err);
      if (token === this._token) this.container.replaceChildren(errorCard(err));
    }
  }
}

export function errorCard(err) {
  const card = document.createElement('div');
  card.className = 'error-card';
  const title = document.createElement('strong');
  title.textContent = '页面加载失败';
  const msg = document.createElement('pre');
  msg.textContent = String(err?.message || err);
  card.append(title, msg);
  return card;
}
