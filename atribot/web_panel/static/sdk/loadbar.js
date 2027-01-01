// 全局顶部加载进度条（.loadbar）与慢加载浮动胶囊（.loading-pill）
const state = {
  barEl: null,
  barTimer: null,
  hideTimer: null,
  pillEl: null,
  pillTimer: null,
  active: 0,
};

function ensureBar() {
  if (!state.barEl || !state.barEl.isConnected) {
    const bar = document.createElement('div');
    bar.className = 'atri-loadbar';
    document.body.append(bar);
    state.barEl = bar;
  }
  return state.barEl;
}

function showSlowPill(delayMs = 600) {
  clearTimeout(state.pillTimer);
  state.pillTimer = setTimeout(() => {
    if (state.active <= 0) return;
    if (state.pillEl && state.pillEl.isConnected) return;
    const pill = document.createElement('div');
    pill.className = 'atri-loading-pill';
    const spin = document.createElement('span');
    spin.className = 'atri-loading-pill-spin';
    const text = document.createElement('span');
    text.textContent = '加载中…';
    pill.append(spin, text);
    document.body.append(pill);
    state.pillEl = pill;
  }, delayMs);
}

function hideSlowPill() {
  clearTimeout(state.pillTimer);
  state.pillTimer = null;
  if (state.pillEl) {
    const el = state.pillEl;
    state.pillEl = null;
    el.classList.add('out');
    setTimeout(() => el.remove(), 220);
  }
}

export function loadbarBegin() {
  state.active += 1;
  if (state.active > 1) return;
  clearTimeout(state.hideTimer);
  clearInterval(state.barTimer);
  const bar = ensureBar();
  bar.style.opacity = '1';
  bar.style.width = '0%';
  requestAnimationFrame(() => {
    bar.style.width = '14%';
  });
  state.barTimer = setInterval(() => {
    const cur = parseFloat(bar.style.width) || 0;
    if (cur < 85) {
      bar.style.width = `${Math.min(cur + Math.max(0.6, (85 - cur) * 0.1), 85)}%`;
    }
  }, 260);
  showSlowPill(600);
}

export function loadbarEnd() {
  state.active = Math.max(0, state.active - 1);
  if (state.active > 0) return;
  clearInterval(state.barTimer);
  hideSlowPill();
  const bar = state.barEl;
  if (!bar) return;
  bar.style.width = '100%';
  state.hideTimer = setTimeout(() => {
    bar.style.opacity = '0';
    setTimeout(() => {
      if (state.active === 0) bar.style.width = '0%';
    }, 320);
  }, 160);
}
