// 外壳：登录页（锁定倒计时）、布局、会话到期自动退出
import { api, auth, events } from '/static/sdk/api.js';
import { Router } from '/static/sdk/router.js';
import { stream } from '/static/sdk/stream.js';
import { toggleTheme } from '/static/sdk/theme.js';
import { galleryView } from '/static/shell/gallery.js';

const $ = (id) => document.getElementById(id);

let lockTimer = null;
let sessionTimer = null;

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

// 实时日志：验证 stream 订阅与断线续订
const MAX_LOG_LINES = 1000;
const logsView = {
  title: '日志',
  mount(container) {
    const box = document.createElement('pre');
    box.className = 'log-view';
    container.append(box);
    const append = (entries) => {
      const stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 4;
      for (const item of entries) {
        const line = document.createElement('div');
        line.className = 'log-line';
        line.dataset.level = item.level;
        line.textContent = `${item.time} [${item.level}] ${item.name} | ${item.message}`;
        box.append(line);
      }
      while (box.childElementCount > MAX_LOG_LINES) box.firstElementChild.remove();
      if (stick) box.scrollTop = box.scrollHeight;
    };
    this.off = stream.subscribe(
      'logs',
      (item) => append([item]),
      (items) => { box.replaceChildren(); append(items); },
    );
  },
  unmount() {
    this.off?.();
    this.off = null;
  },
};

const STREAM_LABELS = {
  connecting: '连接中…',
  open: '已连接',
  reconnecting: '重连中…',
  closed: '',
  unauthorized: '',
};

const router = new Router($('content'));
router.register('/', homeView).register('/logs', logsView).register('/ui-gallery', galleryView);

function renderNav() {
  const nav = $('nav');
  nav.replaceChildren();
  for (const [path, view] of router.routes) {
    const link = document.createElement('a');
    link.href = `#${path}`;
    link.textContent = view.title;
    link.dataset.path = path;
    nav.append(link);
  }
}

router.addEventListener('change', (ev) => {
  const { path, view } = ev.detail;
  for (const link of $('nav').children) link.classList.toggle('active', link.dataset.path === path);
  $('page-title').textContent = view.title;
  document.title = `${view.title} · ATRI 管理面板`;
});

stream.addEventListener('status', (ev) => {
  const el = $('stream-status');
  el.dataset.state = ev.detail.state;
  el.textContent = STREAM_LABELS[ev.detail.state] ?? '';
});

async function hideApp() {
  stream.stop();
  await router.stop();
}

function showApp() {
  $('login').hidden = true;
  $('app').hidden = false;
  renderNav();
  stream.start();
  router.start();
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
    showApp();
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
    showApp();
  } catch {
    showLogin();
  }
}

boot();
