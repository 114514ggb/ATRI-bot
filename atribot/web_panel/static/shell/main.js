// 外壳：登录页（毛玻璃/水流光斑/锁定倒计时/欢迎揭幕）、布局、动态扩展加载与热刷新、会话到期自动退出
import {
  Router,
  api,
  auth,
  createExtApi,
  createExtStream,
  currentTheme,
  events,
  stream,
  toggleTheme,
  ui,
} from '/static/sdk/index.js';
import { galleryView } from '/static/shell/gallery.js';

const $ = (id) => document.getElementById(id);
const LOGO_URL = '/api/v1/panel/logo';
const WELCOMED_KEY = 'atri.panel.welcomed';

/* 导航与顶栏内联 SVG 图标（纯静态白名单路径，仅壳层内部使用） */
const NAV_ICONS = {
  '/': '<path d="m12 14 4-4"/><path d="M3.34 19a10 10 0 1 1 17.32 0"/>',
  '/chat': '<path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/>',
  '/logs': '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  '/terminal': '<polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/>',
  '/sandbox': '<rect width="16" height="16" x="4" y="4" rx="2"/><rect width="6" height="6" x="9" y="9" rx="1"/><path d="M15 2v2"/><path d="M9 2v2"/><path d="M15 20v2"/><path d="M9 20v2"/><path d="M2 15h2"/><path d="M2 9h2"/><path d="M20 15h2"/><path d="M20 9h2"/>',
  '/data-groups': '<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
  '/data-users': '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
  '/data-messages': '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  '/data-commands': '<rect width="18" height="18" x="3" y="3" rx="2"/><path d="m7 11 2-2-2-2"/><path d="M11 13h4"/>',
  '/memory': '<path d="M12 2a7 7 0 0 0-7 7c0 2.38 1.19 4.47 3 5.74V17a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2v-2.26c1.81-1.27 3-3.36 3-5.74a7 7 0 0 0-7-7z"/><path d="M9 21h6"/>',
  '/tools': '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
  '/database': '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/>',
  '/config': '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/>',
  '/supplier': '<path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9z"/>',
  '/mcp': '<path d="m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/>',
  '/personas': '<circle cx="12" cy="12" r="10"/><path d="M8 14s1.5 2 4 2 4-2 4-2"/><line x1="9" x2="9.01" y1="9" y2="9"/><line x1="15" x2="15.01" y1="9" y2="9"/>',
  '/extensions': '<path d="M12 22v-5"/><path d="M9 8V2"/><path d="M15 8V2"/><path d="M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8z"/>',
  '/system': '<path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/>',
  '/ui-gallery': '<rect width="7" height="7" x="3" y="3" rx="1"/><rect width="7" height="7" x="14" y="3" rx="1"/><rect width="7" height="7" x="14" y="14" rx="1"/><rect width="7" height="7" x="3" y="14" rx="1"/>',
  default: '<circle cx="12" cy="12" r="4"/>',
};

const SUN_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>';
const MOON_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9z"/></svg>';
const CHECK_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';

function createSvgIcon(pathMarkup) {
  const wrap = document.createElement('span');
  wrap.style.display = 'inline-flex';
  wrap.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${pathMarkup}</svg>`;
  return wrap.firstElementChild;
}

function mountLogoImage(holder) {
  if (!holder || holder.querySelector('img')) return;
  const img = document.createElement('img');
  img.alt = 'ATRI';
  img.addEventListener('load', () => {
    holder.textContent = '';
    holder.append(img);
  });
  img.src = LOGO_URL;
}

function upgradeFavicon() {
  const link = document.querySelector('link[rel="icon"]');
  if (!link) return;
  const probe = new Image();
  probe.addEventListener('load', () => {
    link.href = LOGO_URL;
  });
  probe.src = LOGO_URL;
}

function syncThemeButtonIcon() {
  const btn = $('theme-toggle');
  if (!btn) return;
  const isDark = currentTheme() === 'dark';
  btn.innerHTML = isDark ? MOON_SVG : SUN_SVG;
  btn.title = isDark ? '切换为浅色主题' : '切换为深色主题';
}

let lockTimer = null;
let sessionTimer = null;
let unsubExtChanged = null;

function resetLoginSubmit() {
  const submit = $('login-submit');
  if (!submit) return;
  submit.disabled = false;
  submit.classList.remove('loading', 'is-success');
  submit.textContent = '登 录';
}

function setLoginSuccessState() {
  const submit = $('login-submit');
  if (!submit) return;
  submit.classList.remove('loading');
  submit.classList.add('is-success');
  submit.disabled = true;
  submit.innerHTML = `${CHECK_SVG}<span>登录成功</span>`;
}

function showLogin(message = '') {
  clearInterval(sessionTimer);
  clearInterval(lockTimer);
  hideApp();
  $('app').hidden = true;
  const loginEl = $('login');
  loginEl.classList.remove('closing');
  loginEl.hidden = false;
  resetLoginSubmit();
  const errEl = $('login-error');
  if (message) {
    errEl.textContent = message;
    errEl.classList.add('show');
    const card = loginEl.querySelector('.login-card');
    if (card) {
      card.classList.remove('shake');
      void card.offsetWidth;
      card.classList.add('shake');
      setTimeout(() => card.classList.remove('shake'), 550);
    }
  } else {
    errEl.textContent = '';
    errEl.classList.remove('show');
  }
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
  const errEl = $('login-error');
  const until = Date.now() + seconds * 1000;
  const tick = () => {
    const left = Math.ceil((until - Date.now()) / 1000);
    if (left <= 0) {
      clearInterval(lockTimer);
      submit.disabled = false;
      errEl.textContent = '';
      errEl.classList.remove('show');
      return;
    }
    submit.disabled = true;
    errEl.textContent = `尝试次数过多，请 ${formatSeconds(left)}后重试`;
    errEl.classList.add('show');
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
    }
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
      link.dataset.path = item.path;
      if (item.extId) link.dataset.extId = item.extId;
      link.classList.toggle('active', item.path === activePath);
      const iconPath = NAV_ICONS[item.path] || NAV_ICONS.default;
      const label = document.createElement('span');
      label.textContent = item.title;
      link.append(createSvgIcon(iconPath), label);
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
  document.title = `${view.title} · ATRI 控制台`;
  const contentEl = $('content');
  contentEl.classList.remove('view-enter');
  void contentEl.offsetWidth;
  contentEl.classList.add('view-enter');
  if (matchMedia('(max-width: 900px)').matches) {
    $('app').classList.add('sidebar-collapsed');
  }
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

function playWelcomeOverlayIfFirstVisit() {
  let firstVisit = false;
  try {
    firstVisit = !sessionStorage.getItem(WELCOMED_KEY);
    if (firstVisit) sessionStorage.setItem(WELCOMED_KEY, '1');
  } catch {
    firstVisit = false;
  }
  if (!firstVisit) return;

  const welcome = document.createElement('div');
  welcome.className = 'welcome-overlay';
  const logo = document.createElement('div');
  logo.className = 'welcome-logo';
  logo.textContent = 'A';
  const title = document.createElement('h1');
  title.className = 'welcome-title';
  title.textContent = '欢迎回来';
  const sub = document.createElement('p');
  sub.className = 'welcome-sub';
  sub.textContent = 'ATRI 管理控制台';
  welcome.append(logo, title, sub);
  document.body.append(welcome);
  mountLogoImage(logo);

  setTimeout(() => {
    welcome.classList.add('iris-out');
    welcome.addEventListener('animationend', () => welcome.remove(), { once: true });
    setTimeout(() => welcome.remove(), 800);
  }, 830);
}

async function showApp({ fromLoginForm = false } = {}) {
  const loginEl = $('login');
  const appEl = $('app');

  if (fromLoginForm && !loginEl.hidden) {
    loginEl.classList.add('closing');
    setTimeout(() => {
      loginEl.hidden = true;
      loginEl.classList.remove('closing');
    }, 460);
  } else {
    loginEl.hidden = true;
  }

  appEl.hidden = false;
  appEl.classList.add('first-enter');
  setTimeout(() => appEl.classList.remove('first-enter'), 1500);
  playWelcomeOverlayIfFirstVisit();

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
  const errEl = $('login-error');
  submit.disabled = true;
  submit.classList.add('loading');
  errEl.textContent = '';
  errEl.classList.remove('show');
  try {
    const data = await api.post('/auth/login', { token: $('login-token').value });
    auth.save(data.token, data.expires_in);
    $('login-token').value = '';
    setLoginSuccessState();
    setTimeout(() => {
      showApp({ fromLoginForm: true });
    }, 420);
  } catch (err) {
    submit.classList.remove('loading');
    if (err.status === 429 && err.retryAfter) {
      startLockCountdown(err.retryAfter);
      return;
    }
    showLogin(err.message || '访问口令无效，请重新输入');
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

function bindSidebarControls() {
  const appEl = $('app');
  const toggleBtn = $('btn-sidebar-toggle');
  const backdrop = $('sidebar-backdrop');
  const mobileViewport = matchMedia('(max-width: 900px)');
  const collapse = () => appEl.classList.add('sidebar-collapsed');

  if (mobileViewport.matches) collapse();
  mobileViewport.addEventListener('change', (e) => {
    if (e.matches) collapse();
  });

  toggleBtn?.addEventListener('click', () => {
    appEl.classList.toggle('sidebar-collapsed');
  });
  backdrop?.addEventListener('click', collapse);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && mobileViewport.matches) collapse();
  });
}

async function boot() {
  $('login-form').addEventListener('submit', onLogin);
  $('logout').addEventListener('click', onLogout);
  $('theme-toggle').addEventListener('click', (ev) => {
    toggleTheme(ev.currentTarget);
    syncThemeButtonIcon();
  });
  window.addEventListener('atri:theme-change', syncThemeButtonIcon);
  syncThemeButtonIcon();
  bindSidebarControls();
  ui.initSelectMenus();

  mountLogoImage(document.querySelector('.login-logo'));
  mountLogoImage(document.querySelector('.brand-badge'));
  upgradeFavicon();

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
