// 外壳：登录页（锁定倒计时）、布局、会话到期自动退出
import { api, auth, events } from '/static/sdk/api.js';

const $ = (id) => document.getElementById(id);

let lockTimer = null;
let sessionTimer = null;

function showLogin(message = '') {
  clearInterval(sessionTimer);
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

function showApp() {
  $('login').hidden = true;
  $('app').hidden = false;
  $('nav').replaceChildren();
  const home = document.createElement('a');
  home.href = '#/';
  home.className = 'active';
  home.textContent = '概览';
  $('nav').append(home);
  const title = document.createElement('h2');
  title.textContent = '欢迎使用 ATRI 管理面板';
  $('content').replaceChildren(title);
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
