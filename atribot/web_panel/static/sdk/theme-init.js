// 在样式加载前同步设置主题，避免闪烁；普通脚本（非 module），放在 <head> 里
(function () {
  var saved = null;
  try { saved = localStorage.getItem('atri.panel.theme'); } catch (e) { /* 隐私模式 */ }
  var theme = saved === 'light' || saved === 'dark'
    ? saved
    : (window.matchMedia && matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  document.documentElement.dataset.theme = theme;
})();
