// 主题切换：只改 <html data-theme>，颜色全部来自 styles/tokens.css
// 支持 View Transitions 的浏览器播放以触发按钮为圆心的圆形扩散揭示动画（900ms 先慢后快），
// 不支持时自动退化为直接切换（body 的颜色过渡提供柔和变化）
const THEME_KEY = 'atri.panel.theme';

export function currentTheme() {
  return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
}

export function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch {
    // 隐私模式下不持久化
  }
  window.dispatchEvent(new CustomEvent('atri:theme-change', { detail: { theme } }));
}

export function toggleTheme(origin = null) {
  const root = document.documentElement;
  const next = currentTheme() === 'dark' ? 'light' : 'dark';

  if (typeof document.startViewTransition !== 'function') {
    setTheme(next);
    return next;
  }

  let anchor = null;
  if (origin instanceof Element) {
    anchor = origin;
  } else if (origin && origin.currentTarget instanceof Element) {
    anchor = origin.currentTarget;
  } else {
    anchor = document.getElementById('theme-toggle');
  }

  const rect = anchor
    ? anchor.getBoundingClientRect()
    : { left: window.innerWidth / 2 - 18, top: 18, width: 36, height: 36 };
  const x = rect.left + rect.width / 2;
  const y = rect.top + rect.height / 2;
  const endRadius = Math.hypot(
    Math.max(x, window.innerWidth - x),
    Math.max(y, window.innerHeight - y),
  );

  // 快照前冻结普通颜色过渡，防止新主题快照拍到过渡中的旧颜色
  root.classList.add('theme-switching');
  const vt = document.startViewTransition(() => setTheme(next));
  vt.finished.finally(() => root.classList.remove('theme-switching'));

  vt.ready
    .then(() => {
      root.animate(
        { clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${endRadius}px at ${x}px ${y}px)`] },
        {
          duration: 900,
          easing: 'cubic-bezier(0.6, 0.05, 0.95, 0.5)',
          pseudoElement: '::view-transition-new(root)',
        },
      );
    })
    .catch(() => {
      // 过渡被跳过时主题已同步切换，无需处理
    });

  return next;
}
