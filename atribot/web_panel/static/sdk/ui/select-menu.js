// 全局自定义下拉菜单：接管页面上所有单选原生 <select> 的弹出层
// 原生 <select> 原地保留作为触发器与数据源，仅在 mousedown/键盘展开时渲染毛玻璃弹层
const CHECK_SVG =
  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';

let ddMenuEl = null;
let ddOwner = null;
let ddIndex = -1;
let initialized = false;

function closeSelectMenu() {
  if (!ddMenuEl) return;
  const menu = ddMenuEl;
  ddMenuEl = null;
  ddOwner?.classList.remove('dd-open');
  ddOwner?.removeAttribute('aria-expanded');
  ddOwner = null;
  ddIndex = -1;
  menu.classList.add('closing');
  setTimeout(() => menu.remove(), 140);
}

function ddPick(index) {
  const sel = ddOwner;
  if (!sel) return;
  closeSelectMenu();
  sel.focus();
  if (sel.selectedIndex === index) return;
  sel.selectedIndex = index;
  sel.dispatchEvent(new Event('input', { bubbles: true }));
  sel.dispatchEvent(new Event('change', { bubbles: true }));
}

function ddMoveHighlight(key) {
  const sel = ddOwner;
  const menu = ddMenuEl;
  if (!sel || !menu) return;
  const opts = [...sel.options];
  const enabled = opts.map((_, i) => i).filter((i) => !opts[i].disabled);
  if (!enabled.length) return;
  if (key === 'Home') ddIndex = enabled[0];
  else if (key === 'End') ddIndex = enabled[enabled.length - 1];
  else {
    const pos = enabled.indexOf(ddIndex);
    const dir = key === 'ArrowDown' ? 1 : -1;
    ddIndex = enabled[Math.max(0, Math.min(enabled.length - 1, pos < 0 ? 0 : pos + dir))];
  }
  menu.querySelectorAll('.dd-item').forEach((node) => {
    node.classList.toggle('active', Number(node.dataset.i) === ddIndex);
  });
  menu.querySelector(`.dd-item[data-i="${ddIndex}"]`)?.scrollIntoView({ block: 'nearest' });
}

function positionMenu(menu, rect) {
  menu.style.minWidth = `${Math.round(rect.width)}px`;
  const mRect = menu.getBoundingClientRect();
  const gap = 6;
  const roomBelow = window.innerHeight - rect.bottom;
  const openUp = mRect.height + gap > roomBelow && rect.top > roomBelow;
  const top = openUp ? rect.top - mRect.height - gap : rect.bottom + gap;
  menu.style.top = `${Math.max(gap, Math.min(top, window.innerHeight - mRect.height - gap))}px`;
  menu.style.left = `${Math.max(gap, Math.min(rect.left, window.innerWidth - mRect.width - gap))}px`;
}

function openSelectMenu(sel) {
  closeSelectMenu();
  const opts = [...sel.options];
  if (!opts.length) return;

  const menu = document.createElement('div');
  menu.className = 'dd-menu';
  menu.setAttribute('role', 'listbox');

  opts.forEach((opt, i) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.tabIndex = -1;
    btn.setAttribute('role', 'option');
    btn.dataset.i = String(i);
    btn.className = `dd-item${opt.selected ? ' selected' : ''}${opt.disabled ? ' disabled' : ''}`;
    btn.title = opt.textContent || '';

    const label = document.createElement('span');
    label.className = 'dd-label';
    label.textContent = opt.textContent || opt.value || '';

    const iconWrap = document.createElement('span');
    iconWrap.style.display = 'inline-flex';
    iconWrap.innerHTML = CHECK_SVG;

    btn.append(label, iconWrap.firstElementChild);
    menu.append(btn);
  });

  document.body.append(menu);
  positionMenu(menu, sel.getBoundingClientRect());

  menu.addEventListener('click', (e) => {
    const item = e.target.closest('.dd-item');
    if (item && !item.classList.contains('disabled')) ddPick(Number(item.dataset.i));
  });

  ddMenuEl = menu;
  ddOwner = sel;
  ddIndex = sel.selectedIndex;
  sel.classList.add('dd-open');
  sel.setAttribute('aria-expanded', 'true');
  menu.querySelector('.dd-item.selected')?.scrollIntoView({ block: 'nearest' });
}

export function initSelectMenus() {
  if (initialized) return;
  initialized = true;

  document.addEventListener('mousedown', (e) => {
    if (ddMenuEl && ddMenuEl.contains(e.target)) return;
    const sel = e.target.closest('select');
    if (!sel || sel.disabled || sel.multiple || sel.size > 1) return;
    e.preventDefault();
    if (ddOwner === sel) closeSelectMenu();
    else openSelectMenu(sel);
    sel.focus();
  });

  document.addEventListener('keydown', (e) => {
    if (ddMenuEl) {
      if (e.key === 'Escape' || e.key === 'Tab') {
        closeSelectMenu();
        return;
      }
      if (['Enter', ' ', 'ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) {
        e.preventDefault();
        if ((e.key === 'Enter' || e.key === ' ') && ddIndex >= 0) ddPick(ddIndex);
        else ddMoveHighlight(e.key);
      }
      return;
    }
    const sel = e.target;
    if (
      sel instanceof HTMLSelectElement &&
      !sel.disabled &&
      !sel.multiple &&
      sel.size <= 1 &&
      ['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(e.key)
    ) {
      e.preventDefault();
      openSelectMenu(sel);
      sel.focus();
    }
  });

  window.addEventListener(
    'scroll',
    (e) => {
      if (ddMenuEl && !ddMenuEl.contains(e.target)) closeSelectMenu();
    },
    { capture: true, passive: true },
  );
  window.addEventListener('resize', closeSelectMenu);
  document.addEventListener(
    'blur',
    (e) => {
      if (ddMenuEl && e.target === ddOwner && !(e.relatedTarget && ddMenuEl.contains(e.relatedTarget))) {
        closeSelectMenu();
      }
    },
    true,
  );
}
