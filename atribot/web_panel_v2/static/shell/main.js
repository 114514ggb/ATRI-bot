// 外壳：登录页（锁定倒计时）、布局、动态扩展加载与热刷新（M6.12–M6.13）、会话到期自动退出
import {
  Router,
  api,
  auth,
  createExtApi,
  createExtStream,
  events,
  stream,
  toggleTheme,
} from '/static/sdk/index.js';
import { galleryView } from '/static/shell/gallery.js';

const $ = (id) => document.getElementById(id);

let lockTimer = null;
let sessionTimer = null;
let unsubExtChanged = null;

function showLogin(message = '') {
  clearInterval(sessionTimer);
  hideApp();
  $('app').hidden = true;
  $('login').hidden = false;
  $('login-error').textContent = message;
  $('login-token').focus();
}

function formatSeconds(total) {
  const m = Math.floor(total / 60);
  const s = total % 60;
  return m > 0 ? `${m} 分 ${s} 秒` : `${s} 秒`;
}

function startLockCountdown(seconds) {
  clearInterval(lockTimer);
  const submit = $('login-submit');
  const until = Date.now() + seconds * 1000;
  const tick = () => {
    const left = Math.ceil((until - Date.now()) / 1000);
    if (left <= 0) {
      clearInterval(lockTimer);
      submit.disabled = false;
      $('login-error').textContent = '';
      return;
    }
    submit.disabled = true;
    $('login-error').textContent = `尝试次数过多，请 ${formatSeconds(left)}后重试`;
  };
  tick();
  lockTimer = setInterval(tick, 1000);
}

function startSessionTimer() {
  clearInterval(sessionTimer);
  const tick = () => {
    const left = Math.ceil((auth.expiresAt - Date.now()) / 1000);
    if (left <= 0) {
      auth.clear();
      showLogin('会话已到期，请重新登录');
      return;
    }
    $('session-left').textContent = `会话剩余 ${formatSeconds(left)}`;
  };
  tick();
  sessionTimer = setInterval(tick, 1000);
}

const homeView = {
  title: '概览',
  mount(container) {
    const title = document.createElement('h2');
    title.textContent = '欢迎使用 ATRI 管理面板';
    container.append(title);
  },
};

// 实时日志：使用虚拟滚动组件 atri-log-view 订阅 stream 的 logs 主题
const logsView = {
  title: '日志',
  mount(container) {
    const view = document.createElement('atri-log-view');
    view.setAttribute('topic', 'logs');
    view.setAttribute('max-lines', '3000');
    container.append(view);
  },
};

const CORE_ROUTES = [
  { path: '/', title: '概览', group: '', order: 0, view: homeView },
  { path: '/logs', title: '日志', group: '', order: 50, view: logsView },
  { path: '/ui-gallery', title: '组件', group: '开发', order: 900, view: galleryView },
];

const STREAM_LABELS = {
  connecting: '连接中…',
  open: '已连接',
  reconnecting: '重连中…',
  closed: '',
  unauthorized: '',
};

const router = new Router($('content'));

/** 当前已注册的扩展路由路径集合，以及所有导航项展示列表 */
const extRoutePaths = new Set();
let navEntries = [];

function registerCoreRoutes() {
  for (const item of CORE_ROUTES) router.register(item.path, item.view);
}
registerCoreRoutes();

function resolveViewDefinition(mod, viewName) {
  const exported = mod?.views && typeof mod.views === 'object' ? mod.views[viewName] : null;
  const candidate = exported || mod?.default || mod;
  if (typeof candidate === 'function') return { mount: candidate };
  if (candidate && typeof candidate.mount === 'function') return candidate;
  throw new Error(`扩展入口未导出有效的视图对象（缺少 mount(container, ctx)）`);
}

function createExtensionView(ext, navItem) {
  let activeCleanup = null;
  let activeDef = null;

  return {
    title: navItem.title,
    extId: ext.id,
    assetVersion: ext.asset_version,
    async mount(container, routeCtx) {
      if (!ext.entry) {
        throw new Error(`扩展 '${ext.id}' 未提供前端入口模块`);
      }
      const mod = await import(ext.entry);
      const def = resolveViewDefinition(mod, navItem.view);
      activeDef = def;
      const extCtx = {
        ...routeCtx,
        extId: ext.id,
        view: navItem.view,
        version: ext.version,
        assetVersion: ext.asset_version,
        api: createExtApi(ext.id),
        panelApi: api,
        stream: createExtStream(ext.id),
        panelStream: stream,
        getSettings: () => api.get(`/extensions/${encodeURIComponent(ext.id)}/settings`),
        saveSettings: (values) => api.put(`/extensions/${encodeURIComponent(ext.id)}/settings`, { values }),
      };
      const ret = await def.mount(container, extCtx);
      activeCleanup = typeof ret === 'function' ? ret : null;
    },
    async unmount() {
      try {
        if (activeCleanup) await activeCleanup();
        else if (activeDef?.unmount) await activeDef.unmount();
      } finally {
        activeCleanup = null;
        activeDef = null;
      }
    },
  };
}

function applyExtensionsManifest(manifest) {
  const prevExtPaths = new Set(extRoutePaths);
  for (const p of prevExtPaths) router.unregister(p);
  extRoutePaths.clear();

  // 先恢复核心路由（允许后续同路径 builtin 扩展覆盖）
  registerCoreRoutes();

  const extById = new Map();
  for (const ext of manifest?.extensions || []) {
    extById.set(ext.id, ext);
  }

  const nextNav = [];
  const overriddenCore = new Set();

  for (const navItem of manifest?.nav || []) {
    const ext = extById.get(navItem.ext_id);
    if (!ext || ext.status !== 'loaded' || !ext.entry) continue;
    const path = navItem.view === '/' || navItem.view === 'home' ? '/' : `/${navItem.view.replace(/^\/+/, '')}`;
    const viewObj = createExtensionView(ext, navItem);
    router.register(path, viewObj);
    extRoutePaths.add(path);
    overriddenCore.add(path);
    nextNav.push({
      path,
      title: navItem.title,
      group: navItem.group || '',
      order: typeof navItem.order === 'number' ? navItem.order : 100,
      extId: ext.id,
    });
  }

  for (const core of CORE_ROUTES) {
    if (overriddenCore.has(core.path)) continue;
    nextNav.push({
      path: core.path,
      title: core.title,
      group: core.group,
      order: core.order,
      extId: null,
    });
  }

  nextNav.sort((a, b) => a.order - b.order || a.title.localeCompare(b.title, 'zh-CN'));
  navEntries = nextNav;
  renderNav();
}

let refreshSeq = 0;
async function refreshExtensions({ affectedExtId = null } = {}) {
  const seq = ++refreshSeq;
  let manifest;
  try {
    manifest = await api.get('/extensions');
  } catch (err) {
    console.warn('拉取扩展清单失败', err);
    return;
  }
  if (seq !== refreshSeq) return;

  const currentPath = router.current?.path ?? router.path;
  const currentExtId = router.current?.view?.extId ?? null;
  applyExtensionsManifest(manifest);

  // 若当前打开的正是发生变更/重载/卸载的扩展，或当前路径在最新路由表里指向了新的视图实例，
  // 则先 unmount 旧视图再重新挂载（若已被卸载则自动回退首页）
  const mappedView = router.routes.get(currentPath);
  const shouldRemount =
    (affectedExtId && currentExtId === affectedExtId) ||
    (router.current && mappedView !== router.current.view);
  if (shouldRemount) {
    await router.resolve({ force: true });
  }
}

function renderNav() {
  const nav = $('nav');
  nav.replaceChildren();
  const activePath = router.current?.path ?? router.path;

  const groups = new Map();
  for (const item of navEntries) {
    const key = item.group || '';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }

  // 默认组（无标题）排最前，其余按组内最小 order 排序
  const orderedGroups = [...groups.entries()].sort((a, b) => {
    if (a[0] === '') return -1;
    if (b[0] === '') return 1;
    return (a[1][0]?.order ?? 100) - (b[1][0]?.order ?? 100);
  });

  for (const [groupTitle, items] of orderedGroups) {
    if (groupTitle) {
      const heading = document.createElement('div');
      heading.className = 'nav-group-title';
      heading.textContent = groupTitle;
      nav.append(heading);
    }
    for (const item of items) {
      const link = document.createElement('a');
      link.href = `#${item.path}`;
      link.textContent = item.title;
      link.dataset.path = item.path;
      if (item.extId) link.dataset.extId = item.extId;
      link.classList.toggle('active', item.path === activePath);
      nav.append(link);
    }
  }
}

router.addEventListener('change', (ev) => {
  const { path, view } = ev.detail;
  for (const node of $('nav').querySelectorAll('a[data-path]')) {
    node.classList.toggle('active', node.dataset.path === path);
  }
  $('page-title').textContent = view.title;
  document.title = `${view.title} · ATRI 管理面板`;
});

stream.addEventListener('status', (ev) => {
  const el = $('stream-status');
  el.dataset.state = ev.detail.state;
  el.textContent = STREAM_LABELS[ev.detail.state] ?? '';
});

async function hideApp() {
  unsubExtChanged?.();
  unsubExtChanged = null;
  stream.stop();
  await router.stop();
}

async function showApp() {
  $('login').hidden = true;
  $('app').hidden = false;
  applyExtensionsManifest({ extensions: [], nav: [] });
  stream.start();
  unsubExtChanged?.();
  unsubExtChanged = stream.subscribe('ext.changed', (evt) => {
    refreshExtensions({ affectedExtId: evt?.ext_id ?? null });
  });
  await refreshExtensions();
  await router.start();
  startSessionTimer();
}
async function onLogin(ev) {
  ev.preventDefault();
  const submit = $('login-submit');
  submit.disabled = true;
  $('login-error').textContent = '';
  try {
    const data = await api.post('/auth/login', { token: $('login-token').value });
    auth.save(data.token, data.expires_in);
    $('login-token').value = '';
    submit.disabled = false;
    await showApp();
  } catch (err) {
    if (err.status === 429 && err.retryAfter) {
      startLockCountdown(err.retryAfter);
      return;
    }
    $('login-error').textContent = err.message;
    submit.disabled = false;
  }
}

async function onLogout() {
  try {
    await api.post('/auth/logout');
  } catch {
    // 会话可能已失效，忽略
  }
  auth.clear();
  showLogin();
}

async function boot() {
  $('login-form').addEventListener('submit', onLogin);
  $('logout').addEventListener('click', onLogout);
  $('theme-toggle').addEventListener('click', toggleTheme);
  events.addEventListener('logout', () => showLogin('会话已失效，请重新登录'));

  if (!auth.token) {
    showLogin();
    return;
  }
  try {
    const me = await api.get('/auth/me');
    auth.save(auth.token, me.expires_in);
    await showApp();
  } catch {
    showLogin();
  }
}

boot();
