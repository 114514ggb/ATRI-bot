// M7.13d–f AI 聊天前端：多会话管理（M7.13d）、单 WS chat.<id> 订阅 + safe-html 流式渲染（M7.13e）、附件上传/拖拽/粘贴/安全预览（M7.13f）
import { auth, ui } from '/static/sdk/index.js';

const { el, toast, confirm, setSafeHtml } = ui;

const SETTINGS_STORAGE_KEY = 'atri.v2.chat.settings';
const CUSTOM_PERSONA_KEY = 'atri.v2.chat.custom_persona';
const LAST_SESSION_KEY = 'atri.v2.chat.last_session';
const HIDE_SETTINGS_KEY = 'atri.v2.chat.hide_settings';
const TOOL_SEARCH_NAME = 'tool_search';
const BOT_AVATAR_URL = 'https://q1.qlogo.cn/g?b=qq&nk=168238719&s=640';

const SUGGESTIONS = [
  '介绍一下你自己，你都能做些什么？',
  '用 Python 写一个快速排序并解释时间复杂度',
  '用表格对比 PostgreSQL 与 SQLite 的差异',
  '帮我检索一下最近有哪些值得关注的开源项目',
];

const TEXT_PREVIEW_EXTS = new Set(
  'txt md markdown json jsonc csv tsv log ini cfg conf toml yaml yml xml html css js ts jsx tsx py java c cpp h hpp cs go rs sh bash ps1 sql env'.split(' ')
);
const PREVIEW_MAX_BYTES = 2 * 1024 * 1024;
const MATH_HINT = /[\\^_{}=+<>|]/;
const LATEX_LIKE = /^(?:\\[A-Za-z]+|[A-Za-z]\w{0,2}|[^\d\s][^$]*[\\^_{}=+\-*/<>|()][^$]*)$/;
const MAX_FORMULA_LEN = 300;

function escapeHtml(raw) {
  return String(raw ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatSize(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1048576).toFixed(1)} MB`;
}

function formatTokens(n) {
  const num = Number(n) || 0;
  if (num >= 1000000) return `${(num / 1000000).toFixed(2)}M`;
  if (num >= 1000) return `${(num / 1000).toFixed(1)}k`;
  return String(num);
}

function pad2(n) {
  return String(n).padStart(2, '0');
}

function formatTs(ts) {
  if (!Number.isFinite(ts) || ts <= 0) return '';
  const d = new Date(ts * 1000);
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  const now = new Date();
  if (d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()) {
    return hm;
  }
  return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hm}`;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.append(ta);
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      return ok;
    } catch {
      return false;
    }
  }
}

// -------- 紧凑图标（静态 SVG，不含任何外部内容） --------

const ICON_PATHS = {
  plus: '<path d="M12 5v14"/><path d="M5 12h14"/>',
  panelLeft: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
  sliders:
    '<line x1="4" x2="4" y1="21" y2="14"/><line x1="4" x2="4" y1="10" y2="3"/><line x1="12" x2="12" y1="21" y2="12"/><line x1="12" x2="12" y1="8" y2="3"/><line x1="20" x2="20" y1="21" y2="16"/><line x1="20" x2="20" y1="12" y2="3"/><line x1="2" x2="6" y1="14" y2="14"/><line x1="10" x2="14" y1="8" y2="8"/><line x1="18" x2="22" y1="16" y2="16"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  chevron: '<path d="m6 9 6 6 6-6"/>',
  copy: '<rect width="14" height="14" x="8" y="8" rx="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
  edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
  retry:
    '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
  trash:
    '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>',
  chat: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  download:
    '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/>',
  image:
    '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-5-5L5 21"/>',
  video:
    '<path d="m22 8-6 4 6 4V8Z"/><rect x="2" y="6" width="14" height="12" rx="2"/>',
  audio:
    '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
  file: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/>',
  fileText:
    '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 13H8"/><path d="M16 17H8"/><path d="M16 13h-2"/>',
  archive:
    '<rect x="2" y="3" width="20" height="5" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/>',
};

function makeIcon(name) {
  const span = document.createElement('span');
  span.className = 'atri-ic';
  span.setAttribute('aria-hidden', 'true');
  span.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICON_PATHS[name] || ''}</svg>`;
  return span;
}

function makeIconButton(iconName, title, extraClass = '') {
  return el(
    'button',
    {
      type: 'button',
      className: `atri-chat-icon-btn${extraClass ? ` ${extraClass}` : ''}`,
      attrs: { title, 'aria-label': title },
    },
    makeIcon(iconName)
  );
}

function makeMsgAction(iconName, label, onClick, title = label) {
  return el(
    'button',
    {
      type: 'button',
      className: 'atri-chat-msg-btn',
      attrs: { title },
      on: { click: onClick },
    },
    makeIcon(iconName),
    el('span', { textContent: label })
  );
}

// -------- Markdown + LaTeX → safe-html 净化渲染（公式由浏览器按需从 CDN 加载 KaTeX 渲染） --------

const KATEX_VERSION = '0.19.8';
const KATEX_CDN_BASE = `https://cdn.jsdelivr.net/npm/katex@${KATEX_VERSION}/dist`;
const KATEX_LOAD_TIMEOUT_MS = 8000;

let katexLib = null;
let katexLoadPromise = null;

function extractFormulas(text, formulas) {
  const stash = (latex, display) => {
    formulas.push({ latex, display });
    return display ? `\n\n\x01${formulas.length - 1}\x01\n\n` : `\x01${formulas.length - 1}\x01`;
  };
  return text
    .replace(/\$\$([\s\S]+?)\$\$/g, (m, c) => (c.trim() ? stash(c.trim(), true) : m))
    .replace(/\\\[([\s\S]+?)\\\]/g, (m, c) => (c.trim() ? stash(c.trim(), true) : m))
    .replace(/\\\(([\s\S]+?)\\\)/g, (m, c) => (c.trim() ? stash(c.trim(), false) : m))
    .replace(/\$([^$\n]+?)\$/g, (m, c) => {
      const body = c.trim();
      if (!body || body !== c || body.length > MAX_FORMULA_LEN) return m;
      return MATH_HINT.test(body) || LATEX_LIKE.test(body) ? stash(body, false) : m;
    });
}

function extractFormulasOutsideCode(text, formulas) {
  const segments = text.split(/(^```[^\n]*\n[\s\S]*?^```[ \t]*$|`[^`\n]+`)/m);
  return segments.map((seg, idx) => (idx % 2 === 1 ? seg : extractFormulas(seg, formulas))).join('');
}

function inlineMd(raw, formulas) {
  let html = escapeHtml(raw);
  html = html
    .replace(/`([^`\n]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*\n][^*]*?)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\n]+?)\*(?!\*)/g, '$1<em>$2</em>')
    .replace(/~~([^~\n]+)~~/g, '<del>$1</del>')
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/(^|[\s(（])(https?:\/\/[^\s<)）]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
  return html.replace(/\x01(\d+)\x01/g, (_, i) => {
    const idx = Number(i);
    const f = formulas[idx];
    if (!f) return '';
    // 先用白名单允许的 title 属性占位，净化后再由 KaTeX 原地替换为真实公式 DOM
    return `<span title="atri-math-${f.display ? 'd' : 'i'}-${idx}"></span>`;
  });
}

function markdownToHtml(raw, { enableFormulas = true } = {}) {
  const formulas = [];
  const clean = String(raw ?? '').replace(/\x01|\x02/g, '');
  const text = enableFormulas ? extractFormulasOutsideCode(clean, formulas) : clean;
  const parts = [];
  const lines = text.split(/\r?\n/);
  let i = 0;
  const inline = (s) => inlineMd(s, formulas);

  const flushParagraph = (buf) => {
    if (buf.length) parts.push(`<p>${buf.map(inline).join('<br>')}</p>`);
  };

  let para = [];
  while (i < lines.length) {
    const line = lines[i];

    const fence = line.match(/^```([\w+#.-]*)\s*$/);
    if (fence) {
      flushParagraph(para);
      para = [];
      const code = [];
      const lang = fence[1] || 'text';
      i += 1;
      while (i < lines.length && !/^```\s*$/.test(lines[i])) {
        code.push(lines[i]);
        i += 1;
      }
      i += 1;
      parts.push(`<pre data-lang="${escapeHtml(lang)}"><code data-lang="${escapeHtml(lang)}">${escapeHtml(code.join('\n'))}</code></pre>`);
      continue;
    }

    if (!line.trim()) {
      flushParagraph(para);
      para = [];
      i += 1;
      continue;
    }

    const h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) {
      flushParagraph(para);
      para = [];
      const level = h[1].length;
      parts.push(`<h${level}>${inline(h[2])}</h${level}>`);
      i += 1;
      continue;
    }

    if (/^\s*([-*_])\s*\1\s*\1[\s\-*_]*$/.test(line)) {
      flushParagraph(para);
      para = [];
      parts.push('<hr>');
      i += 1;
      continue;
    }

    if (/^\s*>/.test(line)) {
      flushParagraph(para);
      para = [];
      const quote = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) {
        quote.push(lines[i].replace(/^\s*>\s?/, ''));
        i += 1;
      }
      parts.push(`<blockquote>${quote.map(inline).join('<br>')}</blockquote>`);
      continue;
    }

    if (/^\s*([-*+]|\d+[.)])\s+/.test(line)) {
      flushParagraph(para);
      para = [];
      const ordered = /^\s*\d+[.)]\s+/.test(line);
      const items = [];
      while (i < lines.length && /^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*([-*+]|\d+[.)])\s+/, ''));
        i += 1;
      }
      const tag = ordered ? 'ol' : 'ul';
      const renderLi = (it) => {
        const task = it.match(/^\[([ xX])\]\s+(.*)$/);
        if (!task) return `<li>${inline(it)}</li>`;
        const mark = task[1] === ' ' ? '☐ ' : '☑ ';
        return `<li>${mark}${inline(task[2])}</li>`;
      };
      parts.push(`<${tag}>${items.map(renderLi).join('')}</${tag}>`);
      continue;
    }

    if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
      flushParagraph(para);
      para = [];
      const head = line.split('|').slice(1, -1).map((c) => c.trim());
      i += 2;
      const rows = [];
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
        rows.push(lines[i].split('|').slice(1, -1).map((c) => c.trim()));
        i += 1;
      }
      parts.push(
        `<table><thead><tr>${head.map((c) => `<th>${inline(c)}</th>`).join('')}</tr></thead>` +
          `<tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join('')}</tr>`).join('')}</tbody></table>`
      );
      continue;
    }

    para.push(line);
    i += 1;
  }
  flushParagraph(para);
  return { html: parts.join('') || '<p>(空回复)</p>', formulas };
}

function renderMathPlaceholders(target, formulas) {
  for (const node of Array.from(target.querySelectorAll('span[title^="atri-math-"]'))) {
    const marker = node.getAttribute('title') || '';
    const m = /^atri-math-([di])-(\d+)$/.exec(marker);
    if (!m) continue;
    const formula = formulas[Number(m[2])];
    if (!formula) {
      node.remove();
      continue;
    }
    const display = m[1] === 'd';
    if (katexLib) {
      try {
        const holder = document.createElement('span');
        holder.className = `atri-chat-math${display ? ' is-display' : ''}`;
        katexLib.render(formula.latex, holder, {
          displayMode: display,
          throwOnError: false,
          strict: 'ignore',
          trust: false,
        });
        node.replaceWith(holder);
        continue;
      } catch {
        /* 回退为代码文本 */
      }
    }
    const fallback = document.createElement('code');
    fallback.className = 'atri-chat-math-fallback';
    fallback.textContent = formula.latex;
    node.replaceWith(fallback);
  }
}

/**
 * 通过 safe-html 白名单净化渲染 Markdown，并为代码块包裹带复制按钮的 DOM 头部
 */
function renderSafeMarkdownInto(target, raw, options = {}) {
  const { html, formulas } = markdownToHtml(raw, options);
  setSafeHtml(target, html);
  if (formulas.length) renderMathPlaceholders(target, formulas);

  for (const pre of Array.from(target.querySelectorAll('pre'))) {
    if (pre.parentElement?.classList.contains('atri-chat-codewrap')) continue;
    const lang = pre.getAttribute('data-lang') || 'text';
    const copyBtn = el('button', {
      type: 'button',
      className: 'atri-chat-act-btn',
      textContent: '复制',
      on: {
        click: async () => {
          const ok = await copyText(pre.textContent || '');
          if (!ok) {
            toast('复制失败', { type: 'error' });
            return;
          }
          copyBtn.textContent = '已复制';
          setTimeout(() => {
            copyBtn.textContent = '复制';
          }, 1400);
        },
      },
    });
    const head = el('div', { className: 'atri-chat-codehead' }, el('span', { textContent: lang }), copyBtn);
    const wrap = el('div', { className: 'atri-chat-codewrap' }, head);
    pre.replaceWith(wrap);
    wrap.append(pre);
  }

  for (const img of Array.from(target.querySelectorAll('img'))) {
    img.addEventListener(
      'error',
      () => {
        const fallback = el('code', { textContent: img.getAttribute('alt') || '' });
        img.replaceWith(fallback);
      },
      { once: true }
    );
  }
}

function ensureStylesheet(assetVersion) {
  const base = `/static/ext/chat/${encodeURIComponent(assetVersion || '1.0.0')}`;
  const href = `${base}/style.css`;
  let link = document.querySelector('link[data-atri-chat-style]');
  if (!link) {
    link = document.createElement('link');
    link.rel = 'stylesheet';
    link.dataset.atriChatStyle = '1';
    document.head.append(link);
  }
  if (link.getAttribute('href') !== href) {
    link.setAttribute('href', href);
  }
}

function ensureKatexStyle() {
  const href = `${KATEX_CDN_BASE}/katex.min.css`;
  let katexLink = document.querySelector('link[data-atri-chat-katex-style]');
  if (!katexLink) {
    katexLink = document.createElement('link');
    katexLink.rel = 'stylesheet';
    katexLink.dataset.atriChatKatexStyle = '1';
    document.head.append(katexLink);
  }
  if (katexLink.getAttribute('href') !== href) {
    katexLink.setAttribute('href', href);
  }
}

async function loadKatex() {
  if (katexLib) return katexLib;
  if (katexLoadPromise) return katexLoadPromise;
  ensureKatexStyle();
  const url = `${KATEX_CDN_BASE}/katex.min.mjs`;
  katexLoadPromise = Promise.race([
    import(url),
    new Promise((_, reject) => {
      setTimeout(() => reject(new Error('KaTeX CDN 加载超时')), KATEX_LOAD_TIMEOUT_MS);
    }),
  ])
    .then((mod) => {
      const lib = mod?.default || mod;
      if (!lib || typeof lib.render !== 'function') throw new Error('KaTeX 模块格式异常');
      katexLib = lib;
      return lib;
    })
    .catch((err) => {
      console.warn('KaTeX 加载失败，将回退为公式源码：', err);
      katexLoadPromise = null;
      return null;
    });
  return katexLoadPromise;
}

function classifyClientFile(name, mime = '') {
  const ext = (String(name || '').split('.').pop() || '').toLowerCase();
  if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'avif'].includes(ext)) return 'image';
  if (['mp3', 'wav', 'ogg', 'flac', 'aac', 'm4a', 'opus', 'silk', 'amr'].includes(ext)) return 'audio';
  if (['mp4', 'webm', 'mov', 'avi', 'mkv', 'flv', 'm4v'].includes(ext)) return 'video';
  if (mime.startsWith('image/')) return 'image';
  if (mime.startsWith('audio/')) return 'audio';
  if (mime.startsWith('video/')) return 'video';
  return 'file';
}

function fileExtOf(name) {
  const base = String(name || '').split(/[\\/]/).pop() || '';
  const idx = base.lastIndexOf('.');
  return idx > 0 ? base.slice(idx + 1).toLowerCase() : '';
}

function attachmentKindOf(file) {
  return file?.kind || classifyClientFile(file?.name, file?.mime);
}

function isTextPreviewFile(file) {
  return attachmentKindOf(file) === 'file' && TEXT_PREVIEW_EXTS.has(fileExtOf(file?.name));
}

function fileVisualOf(file) {
  const kind = attachmentKindOf(file);
  const ext = fileExtOf(file?.name);
  if (kind === 'image') return { icon: 'image', label: '图片', tone: 'image' };
  if (kind === 'audio') return { icon: 'audio', label: '音频', tone: 'audio' };
  if (kind === 'video') return { icon: 'video', label: '视频', tone: 'video' };
  if (ext === 'md' || ext === 'markdown') return { icon: 'fileText', label: 'Markdown', tone: 'text' };
  if (['zip', '7z', 'rar', 'tar', 'gz', 'tgz', 'bz2', 'xz'].includes(ext)) {
    return { icon: 'archive', label: '压缩包', tone: 'archive' };
  }
  if (ext === 'pdf') return { icon: 'fileText', label: 'PDF', tone: 'doc' };
  if (['doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx'].includes(ext)) {
    return { icon: 'fileText', label: ext.toUpperCase(), tone: 'doc' };
  }
  if (TEXT_PREVIEW_EXTS.has(ext)) {
    return { icon: 'fileText', label: ext ? ext.toUpperCase() : '文本', tone: 'text' };
  }
  return { icon: 'file', label: ext ? ext.toUpperCase() : '文件', tone: 'file' };
}

function parseExtraJson(raw) {
  const text = String(raw ?? '').trim();
  if (!text) return { ok: true, value: null, count: 0 };
  try {
    const val = JSON.parse(text);
    if (val === null || typeof val !== 'object' || Array.isArray(val)) {
      return { ok: false, error: '必须是 JSON 对象 { ... }' };
    }
    return { ok: true, value: val, count: Object.keys(val).length };
  } catch (err) {
    return { ok: false, error: err.message };
  }
}

function prettyArgs(args) {
  if (args === undefined || args === null || args === '') return '-';
  if (typeof args === 'string') {
    try {
      return JSON.stringify(JSON.parse(args), null, 2);
    } catch {
      return args;
    }
  }
  try {
    return JSON.stringify(args, null, 2);
  } catch {
    return String(args);
  }
}

export default {
  async mount(container, ctx) {
    ensureStylesheet(ctx.assetVersion);
    container.classList.add('atri-content-fullbleed');
    const katexReady = loadKatex();

    let unmounted = false;
    let unsubChatTopic = null;
    let subscribedSessionId = null;

    // 附件与 blob URL 缓存（卸载时统一 revoke）
    const blobUrlCache = new Map(); // file.id -> blobUrl
    const createdBlobUrls = new Set();

    const trackBlobUrl = (url) => {
      createdBlobUrls.add(url);
      return url;
    };

    const fetchAttachmentBlob = async (file) => {
      const headers = {};
      if (auth.token) headers.Authorization = `Bearer ${auth.token}`;
      const resp = await fetch(file.url, { headers });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      return await resp.blob();
    };

    const getAttachmentBlobUrl = async (file) => {
      if (blobUrlCache.has(file.id)) return blobUrlCache.get(file.id);
      const blob = await fetchAttachmentBlob(file);
      const url = trackBlobUrl(URL.createObjectURL(blob));
      blobUrlCache.set(file.id, url);
      return url;
    };

    const downloadAttachment = async (file) => {
      try {
        const url = await getAttachmentBlobUrl(file);
        const a = el('a', { href: url, attrs: { download: file.name || file.id } });
        document.body.append(a);
        a.click();
        a.remove();
      } catch (err) {
        toast(`下载失败：${err.message}`, { type: 'error' });
      }
    };

    // 状态
    let extSettings = { auto_collapse_reasoning: true, render_latex_formulas: true };
    let chatInfo = { defaults: {}, suppliers: [], personas: [], webui_preset: {}, limits: {} };
    let suppliers = [];
    let personas = [];
    let sessions = [];
    let currentSessionId = null;
    let generating = false;
    let activeTurn = null;
    let lastNonce = '';
    let lastUserMeta = null;
    let pendingAttachments = []; // { id, file, name, kind, brief, uploading, error, removed, chipEl, thumbUrl }

    let settings = {
      supplier: '',
      model: '',
      persona: 'none',
      params: null,
      extra_json: '',
    };

    try {
      const saved = JSON.parse(localStorage.getItem(SETTINGS_STORAGE_KEY) || '{}');
      settings = { ...settings, ...saved };
    } catch {
      /* ignore corrupt storage */
    }

    const defaultParams = () => {
      const cp = chatInfo.defaults?.chat_parameter || {};
      return {
        temperature: Number(cp.temperature ?? 0.6),
        top_p: Number(cp.top_p ?? 0.9),
        max_tokens: Number(cp.max_tokens ?? 65536),
        tool_choice: cp.tool_choice || 'auto',
      };
    };

    // -------- DOM 骨架 --------

    const rootEl = el('div', {
      className: `atri-chat-root${localStorage.getItem(HIDE_SETTINGS_KEY) === '1' ? ' is-settings-closed' : ''}`,
    });

    // 1. 左侧会话列表：插入到全局侧边栏「AI 聊天」导航项下方（对齐 web_panel_legacy 的交互）
    const sessionsListEl = el('div', { className: 'atri-chat-nav-list' });
    const newSessionBtn = el(
      'button',
      { type: 'button', className: 'atri-chat-nav-new', attrs: { title: '新建会话' } },
      makeIcon('plus'),
      el('span', { textContent: '新会话' })
    );
    const sessionsSublistEl = el(
      'div',
      { className: 'atri-chat-nav-sublist' },
      newSessionBtn,
      sessionsListEl
    );
    const appEl = document.getElementById('app');
    const navEl = document.getElementById('nav');

    const ensureSidebarSlot = () => {
      if (unmounted) return false;
      const chatLink =
        document.querySelector('#nav a[data-path="/chat"]') ||
        document.querySelector('#nav a[data-ext-id="chat"]') ||
        document.querySelector('#nav a[href="#/chat"]');
      if (!chatLink) return false;
      if (!sessionsSublistEl.isConnected || sessionsSublistEl.previousElementSibling !== chatLink) {
        chatLink.insertAdjacentElement('afterend', sessionsSublistEl);
      }
      return true;
    };

    const collapseMobileSidebar = () => {
      if (matchMedia('(max-width: 900px)').matches) {
        appEl?.classList.add('sidebar-collapsed');
      }
    };

    // 2. 中间消息主栏
    const connDot = el('span', { className: 'atri-chat-dot', title: '实时流连接状态' });
    const toggleSessionsBtn = makeIconButton('panelLeft', '展开/收起侧边栏');
    const currentTitleEl = el('span', { className: 'atri-chat-title', textContent: '正在加载…' });
    const modelChip = el('button', { type: 'button', className: 'atri-chat-chip', title: '点击展开对话设置' });
    const personaChip = el('button', { type: 'button', className: 'atri-chat-chip', title: '点击展开对话设置' });
    const toggleSettingsBtn = makeIconButton('sliders', '展开/收起对话设置');

    const topbarEl = el(
      'div',
      { className: 'atri-chat-topbar' },
      toggleSessionsBtn,
      connDot,
      currentTitleEl,
      modelChip,
      personaChip,
      toggleSettingsBtn
    );

    const messagesEl = el('div', {
      className: 'atri-chat-messages',
      attrs: { role: 'log', 'aria-live': 'polite' },
    });
    const scrollBottomBtn = el('button', {
      type: 'button',
      className: 'atri-chat-scroll-btn',
      textContent: '↓ 回到底部',
      hidden: true,
    });
    const railLineEl = el('div', { className: 'atri-chat-rail-line' });
    const railThumbEl = el('div', { className: 'atri-chat-rail-thumb' });
    const railTrackEl = el('div', { className: 'atri-chat-rail-track' });
    const railEl = el(
      'div',
      { className: 'atri-chat-rail', attrs: { 'aria-label': '用户消息时间线' } },
      railLineEl,
      railThumbEl,
      railTrackEl
    );
    railEl.hidden = true;
    const messagesWrap = el(
      'div',
      { className: 'atri-chat-messages-wrap' },
      messagesEl,
      railEl,
      scrollBottomBtn
    );

    // 附件与输入区
    const pendingChipsEl = el('div', { className: 'atri-chat-pending-chips' });
    const hiddenFileUpload = el('atri-file-upload', {
      multiple: true,
      accept:
        'image/*,audio/*,video/*,.txt,.md,.json,.csv,.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.zip,.7z,.rar,.py,.js,.ts,.java,.c,.cpp,.html,.css,.xml,.yaml,.yml,.toml,.log',
      hidden: true,
    });
    const attachTriggerBtn = el('atri-button', {
      textContent: '附件',
      className: 'atri-chat-attach-btn',
      title: '上传图片 / 音频 / 视频 / 文档附件',
      attrs: { size: 'sm', variant: 'ghost' },
    });
    const inputTextarea = el('textarea', {
      className: 'atri-chat-textarea',
      attrs: { rows: '1', placeholder: '给 ATRI 发消息…', 'aria-label': '消息输入框' },
    });
    const sendStopBtn = el('atri-button', {
      textContent: '发送',
      className: 'atri-chat-send-btn',
      attrs: { variant: 'primary' },
    });

    const hintBarEl = el(
      'div',
      { className: 'atri-chat-hint-bar' },
      el('span', { textContent: 'Enter 发送 · Shift+Enter 换行 · 支持拖拽与粘贴' })
    );
    const composerBarEl = el(
      'div',
      { className: 'atri-chat-composer-bar' },
      attachTriggerBtn,
      hintBarEl,
      sendStopBtn
    );
    const composerEl = el('div', { className: 'atri-chat-composer' }, inputTextarea, composerBarEl);
    const inputAreaEl = el(
      'div',
      { className: 'atri-chat-input-area' },
      el('div', { className: 'atri-chat-input-inner' }, pendingChipsEl, hiddenFileUpload, composerEl)
    );

    const dropMaskEl = el('div', {
      className: 'atri-chat-drop-mask',
      textContent: '松开鼠标以上传附件',
      hidden: true,
    });

    const mainColEl = el('div', { className: 'atri-chat-main' }, topbarEl, messagesWrap, inputAreaEl, dropMaskEl);

    // 3. 右侧对话设置栏
    const supplierSelect = el('atri-select', { attrs: { label: '模型供应商' } });
    const modelSelect = el('atri-select', { attrs: { label: '模型（含多模态标记）' } });
    const personaSelect = el('atri-select', { attrs: { label: '对话人设' } });
    const customPersonaInput = el('atri-textarea', {
      attrs: { label: '自定义人设文本（仅存本地）', rows: '4', placeholder: '输入自定义系统提示词…' },
      value: localStorage.getItem(CUSTOM_PERSONA_KEY) || '',
      hidden: true,
    });
    const toolsPresetSummaryEl = el('div', { className: 'atri-chat-preset-summary' });
    const toolsPresetBtn = el('atri-button', {
      textContent: '管理 WebUI 工具配置',
      className: 'atri-chat-preset-btn',
      attrs: { size: 'sm' },
    });
    const tempSlider = el('atri-slider', {
      min: 0,
      max: 2,
      step: 0.1,
      showValue: true,
      attrs: { label: '温度 (temperature)' },
    });
    const topPSlider = el('atri-slider', {
      min: 0,
      max: 1,
      step: 0.05,
      showValue: true,
      attrs: { label: '核采样 (top_p)' },
    });
    const maxTokensNumber = el('atri-number', {
      min: 1,
      max: 200000,
      step: 256,
      attrs: { label: '最大输出 (max_tokens)' },
    });
    const toolChoiceSelect = el('atri-select', {
      attrs: { label: '工具选择 (tool_choice)' },
      options: [
        { value: 'auto', label: 'auto · 自动决定' },
        { value: 'none', label: 'none · 禁用工具' },
        { value: 'required', label: 'required · 强制调用' },
      ],
    });
    const extraJsonEditor = el('atri-json-editor', {
      attrs: { label: '额外请求参数 (JSON)', rows: '4' },
      value: settings.extra_json || '',
    });
    const resetParamsBtn = el('atri-button', {
      textContent: '恢复默认请求参数',
      className: 'atri-chat-reset-btn',
      attrs: { size: 'sm' },
    });

    const makeAccordion = (title, contentEls, { open = false } = {}) => {
      const body = el('div', { className: 'atri-chat-acc-body' }, ...contentEls);
      if (!open) body.hidden = true;
      const head = el(
        'button',
        {
          type: 'button',
          className: 'atri-chat-acc-head',
          attrs: { 'aria-expanded': open ? 'true' : 'false' },
        },
        el('span', { className: 'atri-chat-acc-title', textContent: title }),
        el('span', { className: 'atri-chat-acc-chev' }, makeIcon('chevron'))
      );
      const acc = el('section', { className: `atri-chat-acc${open ? ' is-open' : ''}` }, head, body);
      head.addEventListener('click', () => {
        const nextOpen = body.hidden;
        body.hidden = !nextOpen;
        acc.classList.toggle('is-open', nextOpen);
        head.setAttribute('aria-expanded', String(nextOpen));
      });
      return acc;
    };

    const closeSettingsBtn = makeIconButton('x', '关闭对话设置');
    const settingsAside = el(
      'aside',
      { className: 'atri-chat-settings' },
      el(
        'div',
        { className: 'atri-chat-settings-head' },
        el('span', { className: 'atri-chat-settings-title', textContent: '对话设置' }),
        closeSettingsBtn
      ),
      el(
        'div',
        { className: 'atri-chat-settings-body' },
        el(
          'section',
          { className: 'atri-chat-setting-group' },
          el('div', { className: 'atri-chat-setting-group-title', textContent: '模型与角色' }),
          supplierSelect,
          modelSelect,
          personaSelect,
          customPersonaInput
        ),
        makeAccordion('采样与请求参数', [
          tempSlider,
          topPSlider,
          maxTokensNumber,
          toolChoiceSelect,
          extraJsonEditor,
          resetParamsBtn,
        ]),
        makeAccordion('工具与预设', [
          el('div', {
            className: 'atri-chat-preset-hint',
            textContent:
              '控制当前 AI 聊天可用的工具。常驻工具会直接提供给模型；按需发现工具由模型通过 tool_search 检索后使用。',
          }),
          toolsPresetSummaryEl,
          toolsPresetBtn,
        ])
      )
    );

    // 附件在线预览弹窗 & 工具预设配置抽屉
    const previewDialog = el('atri-dialog', { attrs: { title: '附件预览', width: '720px' } });
    const previewBody = el('div', { style: 'max-height:70vh;overflow:auto;' });
    const previewDownloadBtn = el('atri-button', { textContent: '下载文件', attrs: { variant: 'primary' } });
    const previewCloseBtn = el('atri-button', { textContent: '关闭', on: { click: () => previewDialog.close() } });
    previewDialog.append(
      previewBody,
      el('div', { slot: 'footer', style: 'display:flex;justify-content:flex-end;gap:8px;' }, previewCloseBtn, previewDownloadBtn)
    );

    const presetDrawer = el('atri-drawer', {
      className: 'atri-chat-tools-drawer',
      attrs: { title: 'WebUI 工具配置' },
    });
    const toolCfgIntroEl = el('div', {
      className: 'atri-toolcfg-intro',
      textContent:
        '为当前 AI 聊天选择可用的工具。修改会写入 config.json 的 tool_presets.webui 并立即热重载，新回合生效。',
    });
    const toolCfgStatsEl = el('div', { className: 'atri-toolcfg-stats' });
    const toolCfgAutoNoteEl = el('div', {
      className: 'atri-toolcfg-auto-note',
      textContent: '已自动启用 tool_search：模型可通过它按需检索并启用「按需发现」中的工具。',
      hidden: true,
    });
    const toolCfgSearchInput = el('atri-input', {
      attrs: { placeholder: '搜索工具名称、说明或 MCP 服务…' },
      className: 'atri-toolcfg-search',
    });
    const toolCfgFilterSelect = el('atri-select', {
      options: [
        { value: 'all', label: '全部工具' },
        { value: 'selected', label: '已选择' },
        { value: 'local', label: '仅本地工具' },
        { value: 'mcp', label: '仅 MCP 工具' },
      ],
      value: 'all',
      className: 'atri-toolcfg-filter',
    });
    const toolCfgStatusEl = el('div', { className: 'atri-toolcfg-status', hidden: true });
    const toolCfgListEl = el('div', { className: 'atri-toolcfg-list' });
    const toolCfgDirtyEl = el('span', {
      className: 'atri-toolcfg-dirty',
      textContent: '有未保存修改',
      hidden: true,
    });
    const presetSaveBtn = el('atri-button', {
      textContent: '保存配置',
      attrs: { variant: 'primary' },
    });
    const presetCancelBtn = el('atri-button', {
      textContent: '取消',
      on: { click: () => presetDrawer.close() },
    });
    presetDrawer.append(
      el(
        'div',
        { className: 'atri-toolcfg' },
        toolCfgIntroEl,
        toolCfgStatsEl,
        toolCfgAutoNoteEl,
        el('div', { className: 'atri-toolcfg-toolbar' }, toolCfgSearchInput, toolCfgFilterSelect),
        toolCfgStatusEl,
        toolCfgListEl
      ),
      el(
        'div',
        { slot: 'footer', className: 'atri-toolcfg-footer' },
        toolCfgDirtyEl,
        presetCancelBtn,
        presetSaveBtn
      )
    );

    rootEl.append(mainColEl, settingsAside, previewDialog, presetDrawer);
    container.append(rootEl);
    ensureSidebarSlot();
    const navObserver =
      typeof MutationObserver !== 'undefined' && navEl
        ? new MutationObserver(() => ensureSidebarSlot())
        : null;
    navObserver?.observe(navEl, { childList: true });

    // 输入区悬浮在消息流底部，用实际高度为消息列表与时间线留出底部安全空间
    const syncComposerHeight = () => {
      if (unmounted) return;
      const h = Math.ceil(inputAreaEl.getBoundingClientRect().height);
      if (h > 0) mainColEl.style.setProperty('--atri-chat-input-h', `${h}px`);
    };
    const inputResizeObserver =
      typeof ResizeObserver !== 'undefined' ? new ResizeObserver(syncComposerHeight) : null;
    inputResizeObserver?.observe(inputAreaEl);
    syncComposerHeight();

    // -------- 辅助状态同步 --------

    const personaDisplayLabel = () => {
      if (settings.persona === 'custom') return '自定义人设';
      if (!settings.persona || settings.persona === 'none') return '无人设';
      return settings.persona;
    };

    const updateTopbarMeta = () => {
      modelChip.textContent = `模型 · ${settings.model || '未选择'}`;
      personaChip.textContent = `人设 · ${personaDisplayLabel()}`;
      const cur = sessions.find((s) => s.id === currentSessionId);
      const titleText =
        currentSessionId === null ? 'AI 聊天' : cur?.title || `聊天 ${currentSessionId}`;
      currentTitleEl.textContent = titleText;
      currentTitleEl.title =
        currentSessionId === null
          ? 'AI 聊天'
          : `聊天 ${currentSessionId}${cur?.title ? ` · ${cur.title}` : ''}`;
      const preset = chatInfo.webui_preset || {};
      const presetDefault = (preset.default || []).filter((n) => n && n !== TOOL_SEARCH_NAME);
      const presetDeferred = (preset.deferred || []).filter(Boolean);
      const effectiveDefaultCount = presetDefault.length + (presetDeferred.length ? 1 : 0);
      toolsPresetSummaryEl.textContent = preset.exists
        ? `当前：常驻 ${effectiveDefaultCount} 个${presetDeferred.length ? ` · 按需发现 ${presetDeferred.length} 个` : ''}`
        : '尚未创建 WebUI 工具预设，点击下方按钮开始配置';
      toolsPresetBtn.textContent = preset.exists ? '管理 WebUI 工具配置' : '配置 WebUI 工具';
      const emptySub = messagesEl.querySelector('[data-empty-sub]');
      if (emptySub) {
        emptySub.textContent = `${settings.model || '未选择模型'} · ${personaDisplayLabel()} · 支持图片 / 音频 / 视频 / 文件附件`;
      }
    };

    const persistSettings = () => {
      localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(settings));
      if (settings.persona === 'custom') {
        localStorage.setItem(CUSTOM_PERSONA_KEY, String(customPersonaInput.value || ''));
      }
      updateTopbarMeta();
    };

    const syncSidebarToggle = () => {
      const sidebarOpen = !appEl?.classList.contains('sidebar-collapsed');
      toggleSessionsBtn.classList.toggle('is-active', sidebarOpen);
      toggleSessionsBtn.setAttribute('aria-pressed', String(sidebarOpen));
    };

    const syncPaneButtons = () => {
      const settingsOpen = !rootEl.classList.contains('is-settings-closed');
      toggleSettingsBtn.classList.toggle('is-active', settingsOpen);
      toggleSettingsBtn.setAttribute('aria-pressed', String(settingsOpen));
      syncSidebarToggle();
    };

    const setSettingsOpen = (open) => {
      rootEl.classList.toggle('is-settings-closed', !open);
      localStorage.setItem(HIDE_SETTINGS_KEY, open ? '0' : '1');
      syncPaneButtons();
    };

    const appClassObserver =
      typeof MutationObserver !== 'undefined' && appEl
        ? new MutationObserver(() => syncSidebarToggle())
        : null;
    appClassObserver?.observe(appEl, { attributes: true, attributeFilter: ['class'] });

    syncPaneButtons();

    const buildSettingsPayload = () => {
      const extra = parseExtraJson(settings.extra_json);
      return {
        supplier: settings.supplier,
        model: settings.model,
        persona_key: settings.persona || 'none',
        custom_persona: settings.persona === 'custom' ? String(customPersonaInput.value || '').trim() : '',
        params: settings.params,
        extra_params: extra.ok && extra.value ? extra.value : undefined,
      };
    };

    const syncStreamIndicator = () => {
      const connected = ctx.panelStream.connected;
      connDot.className = `atri-chat-dot ${connected ? 'is-ok' : 'is-warn'}`;
      connDot.title = connected ? '实时流已连接' : '实时流连接中/重连中';
    };

    const onPanelStreamStatus = (ev) => {
      const st = ev.detail?.state;
      if (st === 'open') {
        connDot.className = 'atri-chat-dot is-ok';
        // 断线重连后拉取一次当前会话最新历史，避免漏掉断线窗口内的完成状态
        if (currentSessionId !== null && !unmounted) {
          loadSession(currentSessionId, { silent: true });
        }
      } else if (st === 'connecting' || st === 'reconnecting') {
        connDot.className = 'atri-chat-dot is-warn';
      } else {
        connDot.className = 'atri-chat-dot is-err';
      }
    };
    ctx.panelStream.addEventListener('status', onPanelStreamStatus);
    syncStreamIndicator();

    // 滚动控制
    const isNearBottom = () => messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 96;

    const scrollToBottom = (force = false) => {
      if (force || isNearBottom()) {
        messagesEl.scrollTop = messagesEl.scrollHeight;
        scrollBottomBtn.hidden = true;
        scrollBottomBtn.classList.remove('has-new');
      } else if (generating) {
        scrollBottomBtn.hidden = false;
        scrollBottomBtn.classList.add('has-new');
      }
    };

    // 左侧时间线：按用户消息位置生成定位点，并显示当前滚动位置
    let railRows = [];
    let railRaf = 0;
    let railScrollRaf = 0;

    const updateRailScroll = () => {
      if (railEl.hidden) return;
      const total = Math.max(messagesEl.scrollHeight, 1);
      const maxScroll = Math.max(0, total - messagesEl.clientHeight);
      const ratio = maxScroll > 0 ? messagesEl.scrollTop / maxScroll : 0;
      const thumbH = Math.max(8, Math.min(100, (messagesEl.clientHeight / total) * 100));
      railThumbEl.style.height = `${thumbH}%`;
      railThumbEl.style.top = `${Math.min(100 - thumbH, ratio * (100 - thumbH))}%`;
      const center = messagesEl.scrollTop + messagesEl.clientHeight / 2;
      let activeEntry = null;
      let best = Infinity;
      for (const entry of railRows) {
        const dist = Math.abs(entry.center - center);
        if (dist < best) {
          best = dist;
          activeEntry = entry;
        }
      }
      for (const entry of railRows) {
        entry.dot.classList.toggle('is-active', entry === activeEntry);
      }
    };

    const refreshRail = () => {
      if (unmounted) return;
      const rows = Array.from(messagesEl.querySelectorAll('[data-user-msg="1"]'));
      if (!rows.length) {
        railEl.hidden = true;
        railTrackEl.replaceChildren();
        railRows = [];
        return;
      }
      const total = Math.max(messagesEl.scrollHeight, 1);
      railEl.hidden = false;
      railTrackEl.replaceChildren();
      railRows = [];
      rows.forEach((row, idx) => {
        const center = row.offsetTop + row.offsetHeight / 2;
        const pct = Math.min(98, Math.max(2, (center / total) * 100));
        const snippet = (row.querySelector('.atri-chat-user-text')?.textContent || '')
          .replace(/\s+/g, ' ')
          .trim()
          .slice(0, 48);
        const dot = el('button', {
          type: 'button',
          className: 'atri-chat-rail-dot',
          attrs: {
            style: `top:${pct}%`,
            title: snippet || `第 ${idx + 1} 条用户消息`,
            'aria-label': `跳转到第 ${idx + 1} 条用户消息`,
          },
          on: {
            click: () => {
              const top = Math.max(0, row.offsetTop - Math.min(96, messagesEl.clientHeight * 0.18));
              messagesEl.scrollTo({ top, behavior: 'smooth' });
            },
          },
        });
        railTrackEl.append(dot);
        railRows.push({ row, dot, center });
      });
      updateRailScroll();
    };

    const scheduleRailRefresh = () => {
      if (railRaf || unmounted) return;
      railRaf = requestAnimationFrame(() => {
        railRaf = 0;
        refreshRail();
      });
    };

    const scheduleRailScrollUpdate = () => {
      if (railScrollRaf) return;
      railScrollRaf = requestAnimationFrame(() => {
        railScrollRaf = 0;
        updateRailScroll();
      });
    };

    messagesEl.addEventListener(
      'scroll',
      () => {
        const away = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight > 160;
        scrollBottomBtn.hidden = !away;
        if (!away) scrollBottomBtn.classList.remove('has-new');
        scheduleRailScrollUpdate();
      },
      { passive: true }
    );
    scrollBottomBtn.addEventListener('click', () => {
      messagesEl.scrollTo({ top: messagesEl.scrollHeight, behavior: 'smooth' });
    });

    const railResizeObserver =
      typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => scheduleRailRefresh()) : null;
    railResizeObserver?.observe(messagesEl);
    window.addEventListener('resize', scheduleRailRefresh);

    const setGenerating = (flag) => {
      generating = Boolean(flag);
      sendStopBtn.textContent = generating ? '停止' : '发送';
      sendStopBtn.setAttribute('variant', generating ? 'danger' : 'primary');
    };

    // -------- 头像与空状态 --------

    const createBotAvatar = (speaking = false) => {
      const box = el('div', { className: `atri-chat-avatar${speaking ? ' is-speaking' : ''}` });
      const img = el('img', { attrs: { alt: 'ATRI', referrerpolicy: 'no-referrer' } });
      img.addEventListener(
        'error',
        () => {
          img.remove();
          box.textContent = 'A';
        },
        { once: true }
      );
      img.src = BOT_AVATAR_URL;
      box.append(img);
      return box;
    };

    const renderEmptyState = () => {
      const logoBox = el('div', { className: 'atri-chat-empty-logo', textContent: 'A' });
      const logoImg = el('img', { attrs: { alt: 'ATRI', referrerpolicy: 'no-referrer' } });
      logoImg.addEventListener(
        'load',
        () => {
          logoBox.replaceChildren(logoImg);
        },
        { once: true }
      );
      logoImg.src = BOT_AVATAR_URL;

      const suggestsGrid = el(
        'div',
        { className: 'atri-chat-suggests' },
        ...SUGGESTIONS.map((s) =>
          el('button', {
            type: 'button',
            className: 'atri-chat-suggest-btn',
            textContent: s,
            on: {
              click: () => {
                inputTextarea.value = s;
                autoGrowInput();
                inputTextarea.focus();
              },
            },
          })
        )
      );

      const empty = el(
        'div',
        { className: 'atri-chat-empty' },
        logoBox,
        el('h3', { textContent: '今天想聊点什么？' }),
        el('p', {
          attrs: { 'data-empty-sub': '1' },
          textContent: `${settings.model || '未选择模型'} · ${personaDisplayLabel()} · 支持图片 / 音频 / 视频 / 文件附件`,
        }),
        suggestsGrid
      );
      messagesEl.replaceChildren(empty);
    };

    // -------- 附件卡片渲染与安全预览 (M7.13f) --------

    let currentPreviewFile = null;
    previewDownloadBtn.addEventListener('click', () => {
      if (currentPreviewFile) downloadAttachment(currentPreviewFile);
    });

    const openAttachmentPreview = async (rawFile) => {
      const kind = attachmentKindOf(rawFile);
      const file = kind === rawFile.kind ? rawFile : { ...rawFile, kind };
      currentPreviewFile = file;
      previewDialog.title = `${file.name || file.id} · ${formatSize(file.size)}`;
      previewBody.replaceChildren(el('div', { style: 'padding:16px;color:var(--muted);', textContent: '加载中…' }));
      previewDialog.show();

      try {
        if (file.kind === 'image') {
          const url = await getAttachmentBlobUrl(file);
          const img = el('img', {
            src: url,
            attrs: { alt: file.name || '' },
            style: 'max-width:100%;max-height:62vh;display:block;margin:0 auto;border-radius:var(--radius);',
          });
          previewBody.replaceChildren(img);
          return;
        }
        if (file.kind === 'audio' || file.kind === 'video') {
          const url = await getAttachmentBlobUrl(file);
          if (!previewDialog.open) return;
          const media = el(file.kind, {
            src: url,
            style: 'max-width:100%;max-height:62vh;display:block;margin:0 auto;border-radius:var(--radius);',
            attrs: { controls: true, preload: 'metadata', playsinline: true, 'aria-label': file.name || '' },
          });
          previewBody.replaceChildren(media);
          return;
        }
        const ext = (String(file.name || '').split('.').pop() || '').toLowerCase();
        if (!TEXT_PREVIEW_EXTS.has(ext)) {
          previewBody.replaceChildren(
            el('atri-empty', {
              attrs: {
                title: '该文件类型暂不支持在线预览',
                description: '请点击右下角「下载文件」保存到本地查看',
              },
            })
          );
          return;
        }
        if ((Number(file.size) || 0) > PREVIEW_MAX_BYTES) {
          previewBody.replaceChildren(
            el('atri-empty', {
              attrs: {
                title: '文件体积超过在线预览上限 (2 MB)',
                description: '请点击「下载文件」在本地打开',
              },
            })
          );
          return;
        }
        const blob = await fetchAttachmentBlob(file);
        const text = await blob.text();
        if (!previewDialog.open) return;
        if (ext === 'md' || ext === 'markdown') {
          const mdBox = el('div', { className: 'atri-chat-md' });
          renderSafeMarkdownInto(mdBox, text, { enableFormulas: extSettings.render_latex_formulas });
          previewBody.replaceChildren(mdBox);
        } else {
          previewBody.replaceChildren(el('pre', { className: 'atri-chat-pre', style: 'max-height:60vh;', textContent: text }));
        }
      } catch (err) {
        previewBody.replaceChildren(
          el('div', { className: 'atri-chat-alert', textContent: `加载预览失败：${err.message}` })
        );
      }
    };

    const makeAttachmentDownloadBtn = (file, label = '下载') =>
      el(
        'button',
        {
          type: 'button',
          className: 'atri-chat-act-btn atri-chat-file-action',
          title: `下载 ${file.name || file.id}`,
          on: {
            click: (ev) => {
              ev.stopPropagation();
              downloadAttachment(file);
            },
          },
        },
        makeIcon('download'),
        el('span', { textContent: label })
      );

    const makeAttachmentDownloadIconBtn = (file) =>
      el(
        'button',
        {
          type: 'button',
          className: 'atri-chat-icon-action',
          attrs: { title: `下载 ${file.name || file.id}`, 'aria-label': `下载 ${file.name || file.id}` },
          on: {
            click: (ev) => {
              ev.stopPropagation();
              downloadAttachment(file);
            },
          },
        },
        makeIcon('download')
      );

    const createFileCard = (file) => {
      const visual = fileVisualOf(file);
      const kind = attachmentKindOf(file);
      const name = file.name || file.id;
      const card = el('div', { className: `atri-chat-file-card is-${visual.tone}` });
      const actionsEl = el('div', { className: 'atri-chat-file-actions' });
      const previewWrap = el('div', { className: 'atri-chat-file-preview', hidden: true });
      let loaded = false;
      let loading = false;
      let expanded = false;

      if (kind === 'file' && isTextPreviewFile(file)) {
        const previewLabel = el('span', { textContent: '预览' });
        const previewBtn = el(
          'button',
          {
            type: 'button',
            className: 'atri-chat-act-btn atri-chat-file-action',
            title: `在线预览 ${name}`,
            on: {
              click: async () => {
                if (loading) return;
                expanded = !expanded;
                previewWrap.hidden = !expanded;
                previewBtn.classList.toggle('is-active', expanded);
                previewLabel.textContent = expanded ? '收起' : '预览';
                if (!expanded || loaded) return;
                if ((Number(file.size) || 0) > PREVIEW_MAX_BYTES) {
                  loaded = true;
                  previewWrap.replaceChildren(
                    el('div', {
                      className: 'atri-chat-file-preview-loading',
                      textContent: '文件超过在线预览上限 (2 MB)，请下载查看',
                    })
                  );
                  return;
                }
                loading = true;
                previewBtn.disabled = true;
                previewWrap.replaceChildren(
                  el('div', { className: 'atri-chat-file-preview-loading', textContent: '加载预览中…' })
                );
                try {
                  const blob = await fetchAttachmentBlob(file);
                  const text = await blob.text();
                  if (unmounted) return;
                  loaded = true;
                  const ext = fileExtOf(name);
                  if (ext === 'md' || ext === 'markdown') {
                    const mdBox = el('div', { className: 'atri-chat-md atri-chat-file-md' });
                    renderSafeMarkdownInto(mdBox, text, {
                      enableFormulas: extSettings.render_latex_formulas,
                    });
                    previewWrap.replaceChildren(mdBox);
                  } else {
                    const copyBtn = el('button', {
                      type: 'button',
                      className: 'atri-chat-act-btn',
                      textContent: '复制',
                      on: {
                        click: async () => {
                          const ok = await copyText(text);
                          toast(ok ? '已复制文件内容' : '复制失败', { type: ok ? 'success' : 'error' });
                        },
                      },
                    });
                    const pre = el('pre', {
                      className: 'atri-chat-pre atri-chat-file-pre',
                      textContent: text || '(空文件)',
                    });
                    previewWrap.replaceChildren(
                      el(
                        'div',
                        { className: 'atri-chat-file-preview-head' },
                        el('span', { textContent: '在线预览' }),
                        copyBtn
                      ),
                      pre
                    );
                  }
                } catch (err) {
                  if (!unmounted) {
                    previewWrap.replaceChildren(
                      el('div', { className: 'atri-chat-alert', textContent: `加载预览失败：${err.message}` })
                    );
                  }
                } finally {
                  loading = false;
                  previewBtn.disabled = false;
                }
              },
            },
          },
          makeIcon('fileText'),
          previewLabel
        );
        actionsEl.append(previewBtn);
      }
      actionsEl.append(makeAttachmentDownloadBtn(file));

      card.append(
        el(
          'div',
          { className: 'atri-chat-file-main' },
          el('span', { className: `atri-chat-file-icon is-${visual.tone}` }, makeIcon(visual.icon)),
          el(
            'span',
            { className: 'atri-chat-file-info' },
            el('span', { className: 'atri-chat-file-name', textContent: name, title: name }),
            el(
              'span',
              { className: 'atri-chat-file-meta' },
              el('span', { className: 'atri-chat-file-tag', textContent: visual.label }),
              el('span', { textContent: formatSize(file.size) })
            )
          ),
          actionsEl
        ),
        previewWrap
      );
      return card;
    };

    const createImageAttachment = (file) => {
      const name = file.name || file.id;
      const figure = el('figure', { className: 'atri-chat-attach-image' });
      const frame = el('button', {
        type: 'button',
        className: 'atri-chat-attach-image-frame is-loading',
        attrs: { title: `点击放大预览：${name}`, 'aria-label': `预览图片 ${name}` },
        on: { click: () => openAttachmentPreview(file) },
      });
      frame.append(
        el(
          'span',
          { className: 'atri-chat-attach-image-placeholder' },
          makeIcon('image'),
          el('span', { textContent: '图片加载中…' })
        )
      );
      const caption = el(
        'figcaption',
        { className: 'atri-chat-attach-image-cap' },
        el('span', { className: 'atri-chat-file-name', textContent: name, title: name }),
        el('span', { className: 'atri-chat-attach-image-size', textContent: formatSize(file.size) }),
        makeAttachmentDownloadIconBtn(file)
      );
      figure.append(frame, caption);

      let settled = false;
      const fallback = () => {
        if (settled || unmounted) return;
        settled = true;
        const card = createFileCard({ ...file, kind: 'file' });
        if (figure.parentNode) figure.replaceWith(card);
        else figure.replaceChildren(card);
      };
      const img = new Image();
      img.alt = name;
      img.decoding = 'async';
      img.draggable = false;
      img.addEventListener(
        'load',
        () => {
          if (settled || unmounted) return;
          settled = true;
          frame.replaceChildren(img);
          frame.classList.remove('is-loading');
          frame.classList.add('is-loaded');
          scheduleRailRefresh();
        },
        { once: true }
      );
      img.addEventListener('error', fallback, { once: true });
      getAttachmentBlobUrl(file)
        .then((url) => {
          if (settled || unmounted) return;
          img.src = url;
        })
        .catch(fallback);
      return figure;
    };

    const createMediaAttachment = (file, kind) => {
      const name = file.name || file.id;
      const visual = fileVisualOf(file);
      const card = el('div', { className: `atri-chat-attach-media-card is-${kind}` });
      const status = el('div', {
        className: 'atri-chat-attach-media-status',
        textContent: kind === 'audio' ? '音频加载中…' : '视频加载中…',
      });
      const media = el(kind, {
        className: 'atri-chat-attach-media',
        attrs: {
          controls: true,
          preload: 'metadata',
          playsinline: true,
          'aria-label': `${kind === 'audio' ? '音频' : '视频'}：${name}`,
        },
      });
      media.hidden = true;
      card.append(
        el(
          'div',
          { className: 'atri-chat-attach-media-head' },
          el('span', { className: `atri-chat-file-icon is-${kind}` }, makeIcon(visual.icon)),
          el(
            'span',
            { className: 'atri-chat-attach-media-info' },
            el('span', { className: 'atri-chat-file-name', textContent: name, title: name }),
            el('span', {
              className: 'atri-chat-file-meta-text',
              textContent: `${visual.label} · ${formatSize(file.size)}`,
            })
          ),
          makeAttachmentDownloadIconBtn(file)
        ),
        status,
        media
      );
      let settled = false;
      media.addEventListener(
        'loadedmetadata',
        () => {
          if (settled || unmounted) return;
          settled = true;
          status.remove();
          media.hidden = false;
          scheduleRailRefresh();
        },
        { once: true }
      );
      media.addEventListener(
        'error',
        () => {
          if (settled || unmounted) return;
          settled = true;
          media.remove();
          status.className = 'atri-chat-attach-media-status is-error';
          status.textContent = '媒体无法播放，请下载后查看';
        },
        { once: true }
      );
      getAttachmentBlobUrl(file)
        .then((url) => {
          if (settled || unmounted) return;
          media.src = url;
        })
        .catch(() => {
          if (settled || unmounted) return;
          settled = true;
          media.remove();
          status.className = 'atri-chat-attach-media-status is-error';
          status.textContent = '加载失败，请下载后查看';
        });
      return card;
    };

    const createAttachmentNode = (rawFile) => {
      const kind = attachmentKindOf(rawFile);
      const file = kind === rawFile.kind ? rawFile : { ...rawFile, kind };
      if (kind === 'image') return createImageAttachment(file);
      if (kind === 'audio' || kind === 'video') return createMediaAttachment(file, kind);
      return createFileCard(file);
    };

    // -------- 折叠块与消息气泡构建 (M7.13e) --------

    const createFoldBlock = (titleNode, { collapsed = true, extraClass = '' } = {}) => {
      const arrow = el('span', { className: 'atri-chat-fold-arrow', textContent: '▼' });
      const body = el('div', { className: 'atri-chat-fold-body' });
      const fold = el(
        'div',
        { className: `atri-chat-fold${collapsed ? ' is-collapsed' : ''}${extraClass ? ` ${extraClass}` : ''}` },
        el(
          'button',
          {
            type: 'button',
            className: 'atri-chat-fold-head',
            on: {
              click: () => {
                fold.classList.toggle('is-collapsed');
              },
            },
          },
          arrow,
          titleNode
        ),
        body
      );
      return { fold, body };
    };

    const removeEmptyPlaceholder = () => {
      messagesEl.querySelector('.atri-chat-empty')?.remove();
    };

    const appendUserBubble = (text, files = [], ts = 0) => {
      removeEmptyPlaceholder();
      const row = el('div', { className: 'atri-chat-row is-user', attrs: { 'data-user-msg': '1' } });
      const col = el('div', { className: 'atri-chat-msgcol' });
      const bubble = el('div', { className: 'atri-chat-bubble' });

      const textNode = text ? el('div', { className: 'atri-chat-user-text', textContent: text }) : null;
      if (textNode) bubble.append(textNode);

      if (files && files.length) {
        const list = el('div', { className: 'atri-chat-attach-list' }, ...files.map(createAttachmentNode));
        bubble.append(list);
      }

      const actions = el('div', { className: 'atri-chat-actions' });
      const tsText = formatTs(ts);
      if (tsText) actions.append(el('span', { className: 'atri-chat-ts', textContent: tsText }));

      if (text) {
        actions.append(
          makeMsgAction('copy', '复制', async () => {
            const ok = await copyText(textNode?.textContent || text);
            toast(ok ? '已复制消息' : '复制失败', { type: ok ? 'success' : 'error' });
          })
        );
      }

      actions.append(
        makeMsgAction('edit', '更改', () => openInlineEditor(row, bubble, textNode), '编辑该条消息并回退后续历史')
      );

      col.append(bubble, actions);
      row.append(col);
      messagesEl.append(row);
      scrollToBottom();
      scheduleRailRefresh();
    };

    const openInlineEditor = (row, bubble, textNode) => {
      if (generating) {
        toast('请等待当前生成完成后再编辑', { type: 'warning' });
        return;
      }
      if (bubble.querySelector('.atri-chat-edit-box')) return;
      const userRows = Array.from(messagesEl.querySelectorAll('[data-user-msg="1"]'));
      const umIndex = userRows.indexOf(row);
      if (umIndex < 0 || currentSessionId === null) return;

      const original = textNode?.textContent || '';
      const rect = bubble.getBoundingClientRect();
      const originalWidth = rect.width;
      const originalHeight = rect.height;
      const cs = getComputedStyle(bubble);
      const innerHeight = Math.max(
        48,
        originalHeight -
          parseFloat(cs.paddingTop || '0') -
          parseFloat(cs.paddingBottom || '0') -
          parseFloat(cs.borderTopWidth || '0') -
          parseFloat(cs.borderBottomWidth || '0')
      );
      const col = bubble.parentElement;
      const normalActionsEl = col?.querySelector(':scope > .atri-chat-actions');
      if (normalActionsEl) normalActionsEl.hidden = true;
      const hiddenChildren = Array.from(bubble.children);
      for (const ch of hiddenChildren) ch.hidden = true;
      bubble.classList.add('is-editing');
      bubble.style.width = `${originalWidth}px`;
      bubble.style.minHeight = `${originalHeight}px`;
      bubble.style.maxWidth = '100%';

      let editActions = null;
      const ta = el('textarea', { attrs: { rows: '3', placeholder: '输入消息…' } });
      ta.value = original;
      ta.style.height = `${innerHeight}px`;

      const restore = () => {
        editBox?.remove();
        editActions?.remove();
        for (const ch of hiddenChildren) ch.hidden = false;
        if (normalActionsEl) normalActionsEl.hidden = false;
        bubble.classList.remove('is-editing');
        bubble.style.width = '';
        bubble.style.minHeight = '';
        bubble.style.maxWidth = '';
        scheduleRailRefresh();
      };

      const submitEdit = async (resend) => {
        const nextText = ta.value.trim();
        if (!nextText) {
          toast('消息内容不能为空', { type: 'warning' });
          ta.focus();
          return;
        }
        try {
          const res = await ctx.api.post(`/sessions/${currentSessionId}/edit`, {
            um_index: umIndex,
            text: nextText,
            resend,
            settings: buildSettingsPayload(),
          });
          restore();
          if (res?.detail?.items) {
            renderHistory(res.detail.items);
          }
          if (resend && res?.regenerating) {
            beginAssistantTurn({ umIndex, userText: nextText });
            setGenerating(true);
          }
        } catch (err) {
          toast(`编辑失败：${err.message}`, { type: 'error' });
        }
      };

      const editBox = el('div', { className: 'atri-chat-edit-box' }, ta);
      editActions = el(
        'div',
        { className: 'atri-chat-edit-btns is-outside' },
        el('button', { type: 'button', className: 'atri-chat-edit-btn', textContent: '取消', on: { click: restore } }),
        el('button', {
          type: 'button',
          className: 'atri-chat-edit-btn',
          textContent: '仅保存',
          on: { click: () => submitEdit(false) },
        }),
        el('button', {
          type: 'button',
          className: 'atri-chat-edit-btn is-primary',
          textContent: '保存并重发',
          on: { click: () => submitEdit(true) },
        })
      );
      bubble.prepend(editBox);
      col?.append(editActions);
      ta.focus();
      ta.setSelectionRange(ta.value.length, ta.value.length);
      scheduleRailRefresh();
      requestAnimationFrame(() => editActions?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }));
    };

    const appendSystemNoticeBubble = (source, text, ts = 0) => {
      removeEmptyPlaceholder();
      const { fold, body } = createFoldBlock(
        el('span', { style: 'font-weight:600;', textContent: source || '后台任务完成通知' }),
        { collapsed: true }
      );
      body.append(el('pre', { className: 'atri-chat-pre', textContent: String(text || '') }));
      const bubble = el('div', { className: 'atri-chat-bubble' }, fold);
      const col = el('div', { className: 'atri-chat-msgcol' }, bubble);
      const tsText = formatTs(ts);
      if (tsText) {
        col.append(el('div', { className: 'atri-chat-actions' }, el('span', { className: 'atri-chat-ts', textContent: tsText })));
      }
      const row = el('div', { className: 'atri-chat-row' }, createBotAvatar(false), col);
      messagesEl.append(row);
      scrollToBottom();
      scheduleRailRefresh();
    };

    const appendAssistantNoteBubble = (text) => {
      removeEmptyPlaceholder();
      const md = el('div', { className: 'atri-chat-md' });
      renderSafeMarkdownInto(md, String(text || ''), { enableFormulas: extSettings.render_latex_formulas });
      const bubble = el('div', { className: 'atri-chat-bubble' }, md);
      const row = el('div', { className: 'atri-chat-row' }, createBotAvatar(false), el('div', { className: 'atri-chat-msgcol' }, bubble));
      messagesEl.append(row);
      scrollToBottom();
      scheduleRailRefresh();
    };

    // -------- 助手回合流式状态机 --------

    function beginAssistantTurn(meta = {}) {
      removeEmptyPlaceholder();
      if (activeTurn?.timer) clearInterval(activeTurn.timer);

      const avatar = createBotAvatar(!meta.replay);
      const statusEl = el('div', { className: 'atri-chat-status', textContent: '生成中…' });
      const bubble = el('div', { className: 'atri-chat-bubble' }, statusEl);
      const col = el('div', { className: 'atri-chat-msgcol' }, bubble);
      const row = el('div', { className: 'atri-chat-row' }, avatar, col);
      messagesEl.append(row);
      scrollToBottom(true);
      scheduleRailRefresh();

      const turn = {
        row,
        col,
        bubble,
        avatar,
        statusEl,
        steps: new Map(),
        tools: new Map(),
        reasonings: [],
        done: false,
        stopping: false,
        startedAt: performance.now(),
        firstTokenAt: null,
        timer: null,
        finishInfo: null,
        actionsEl: null,
        umIndex: meta.umIndex ?? null,
        userText: meta.userText ?? '',
        historyText: meta.historyText || '',
        replay: Boolean(meta.replay),
        ts: Number(meta.ts) || 0,
        finishTs: 0,
      };

      if (!turn.replay) {
        turn.timer = setInterval(() => {
          if (turn.done || turn.stopping) return;
          const secs = ((performance.now() - turn.startedAt) / 1000).toFixed(1);
          turn.statusEl.textContent = `生成中 ${secs}s…`;
        }, 200);
      }

      activeTurn = turn;
      return turn;
    }

    function ensureStep(turn, stepIndex) {
      let step = turn.steps.get(stepIndex);
      if (step) return step;
      const node = el('div', { className: 'atri-chat-step' });
      let sep = null;
      if (turn.steps.size > 0) {
        sep = el('div', { className: 'atri-chat-step-sep', textContent: `第 ${stepIndex + 1} 步` });
        node.append(sep);
      }
      turn.bubble.insertBefore(node, turn.statusEl);
      step = {
        node,
        sep,
        createdAt: performance.now(),
        reasoning: null,
        reasoningText: '',
        contentEl: null,
        contentRaw: '',
        renderScheduled: false,
      };
      turn.steps.set(stepIndex, step);
      return step;
    }

    function ensureReasoning(turn, step) {
      if (step.reasoning) return step.reasoning;
      const hintSpan = el('span', { style: 'color:var(--muted);margin-left:6px;', textContent: '' });
      const title = el('span', {}, el('strong', { textContent: '思考过程' }), hintSpan);
      const { fold, body } = createFoldBlock(title, { collapsed: false });
      const textBox = el('div', { className: 'atri-chat-reasoning-text' });
      body.append(textBox);
      step.node.append(fold);
      step.reasoning = { fold, body, textBox, hintSpan };
      turn.reasonings.push(step.reasoning);
      return step.reasoning;
    }

    function ensureContent(step) {
      if (step.contentEl) return step.contentEl;
      const node = el('div', { className: 'atri-chat-md' });
      step.node.append(node);
      step.contentEl = node;
      return node;
    }

    function scheduleStepMarkdown(step) {
      if (step.renderScheduled) return;
      step.renderScheduled = true;
      requestAnimationFrame(() => {
        step.renderScheduled = false;
        if (unmounted) return;
        const target = ensureContent(step);
        renderSafeMarkdownInto(target, step.contentRaw, { enableFormulas: extSettings.render_latex_formulas });
        scrollToBottom();
        scheduleRailRefresh();
      });
    }

    function flushTurnMarkdown(turn) {
      for (const step of turn.steps.values()) {
        if (step.contentRaw) {
          renderSafeMarkdownInto(ensureContent(step), step.contentRaw, {
            enableFormulas: extSettings.render_latex_formulas,
          });
        }
      }
    }

    function ensureToolBlock(turn, step, toolCallId, toolName) {
      const key = toolCallId || toolName || `tool_${turn.tools.size}`;
      let entry = turn.tools.get(key);
      if (entry) return entry;

      const statusBadge = el('span', { className: 'atri-chat-tool-badge is-running', textContent: '运行中…' });
      const timeSpan = el('span', { style: 'font-size:11px;color:var(--muted);margin-left:6px;' });
      const headNode = el(
        'span',
        { style: 'display:flex;align-items:center;gap:6px;flex:1;min-width:0;' },
        el('code', { textContent: toolName || key }),
        timeSpan,
        statusBadge
      );
      const { fold, body } = createFoldBlock(headNode, { collapsed: true });

      const argsPre = el('pre', { className: 'atri-chat-pre', textContent: '-' });
      const resPre = el('pre', { className: 'atri-chat-pre', textContent: '…' });

      const makeCopyBtn = (preEl) =>
        el('button', {
          type: 'button',
          className: 'atri-chat-act-btn',
          textContent: '复制',
          on: {
            click: async () => {
              const ok = await copyText(preEl.textContent || '');
              toast(ok ? '已复制' : '复制失败', { type: ok ? 'success' : 'error' });
            },
          },
        });

      body.append(
        el(
          'div',
          { className: 'atri-chat-tool-sec' },
          el('div', { className: 'atri-chat-tool-sec-head' }, el('span', { textContent: '调用参数' }), makeCopyBtn(argsPre)),
          argsPre
        ),
        el(
          'div',
          { className: 'atri-chat-tool-sec' },
          el('div', { className: 'atri-chat-tool-sec-head' }, el('span', { textContent: '返回结果' }), makeCopyBtn(resPre)),
          resPre
        )
      );

      step.node.append(fold);
      entry = {
        fold,
        startedAt: performance.now(),
        statusBadge,
        timeSpan,
        argsPre,
        resPre,
      };
      turn.tools.set(key, entry);
      scrollToBottom();
      return entry;
    }

    function applyToolResult(turn, tool, result, isError) {
      tool.statusBadge.textContent = isError ? '出错' : '完成';
      tool.statusBadge.className = `atri-chat-tool-badge ${isError ? 'is-err' : 'is-ok'}`;
      tool.fold.classList.remove('is-ok', 'is-error');
      tool.fold.classList.add(isError ? 'is-error' : 'is-ok');
      if (!turn.replay) {
        tool.timeSpan.textContent = `${((performance.now() - tool.startedAt) / 1000).toFixed(1)}s`;
      }
      const str = String(result ?? '');
      tool.resPre.textContent = str.length > 4000 ? `${str.slice(0, 4000)}…(已截断)` : str;
      tool.resPre.classList.toggle('is-err', Boolean(isError));
      scrollToBottom();
    }

    function renderTurnStatusLine(turn) {
      const info = turn.finishInfo || {};
      const label =
        {
          completed: '完成',
          max_turns: '达到最大步数',
          error: '出错终止',
          stopped: '已停止',
        }[info.reason] ||
        info.reason ||
        '完成';
      const parts = [label];
      if (info.firstTokenMs != null) parts.push(`首字 ${(info.firstTokenMs / 1000).toFixed(1)}s`);
      if (info.duration != null) parts.push(`${Number(info.duration).toFixed(1)}s`);
      if (info.usage?.total_tokens) parts.push(`${formatTokens(info.usage.total_tokens)} tokens`);
      turn.statusEl.textContent = parts.join(' · ');
    }

    function finishAssistantTurn(reason, usage, duration, ts) {
      if (!activeTurn) return;
      const turn = activeTurn;
      turn.done = true;
      if (turn.timer) clearInterval(turn.timer);
      turn.avatar.classList.remove('is-speaking');
      flushTurnMarkdown(turn);

      const elapsed =
        duration != null ? duration : turn.replay ? null : (performance.now() - turn.startedAt) / 1000;
      turn.finishTs = Number(ts) || turn.ts || (turn.replay ? 0 : Date.now() / 1000);
      turn.finishInfo = {
        reason: reason || 'completed',
        usage,
        duration: elapsed,
        firstTokenMs: turn.firstTokenAt != null ? turn.firstTokenAt - turn.startedAt : null,
      };
      renderTurnStatusLine(turn);

      if (!turn.actionsEl) {
        const actions = el('div', { className: 'atri-chat-actions' });
        const tsStr = formatTs(turn.finishTs);
        if (tsStr) actions.append(el('span', { className: 'atri-chat-ts', textContent: tsStr }));

        actions.append(
          makeMsgAction(
            'copy',
            '复制',
            async () => {
              const liveText = Array.from(turn.steps.values())
                .map((s) => s.contentRaw || '')
                .join('')
                .trim();
              const full = liveText || turn.historyText || '';
              if (!full) {
                toast('本回合没有可复制的正文', { type: 'warning' });
                return;
              }
              const ok = await copyText(full);
              toast(ok ? '已复制回复全文' : '复制失败', { type: ok ? 'success' : 'error' });
            },
            '复制回复全文'
          )
        );

        if (turn.umIndex !== null && turn.umIndex !== undefined) {
          actions.append(
            makeMsgAction(
              'retry',
              '重试',
              async () => {
                if (generating || currentSessionId === null) return;
                try {
                  const res = await ctx.api.post(`/sessions/${currentSessionId}/edit`, {
                    um_index: turn.umIndex,
                    text: turn.userText,
                    resend: true,
                    settings: buildSettingsPayload(),
                  });
                  if (res?.detail?.items) renderHistory(res.detail.items);
                  if (res?.regenerating) {
                    beginAssistantTurn({ umIndex: turn.umIndex, userText: turn.userText });
                    setGenerating(true);
                  }
                } catch (err) {
                  toast(`重试失败：${err.message}`, { type: 'error' });
                }
              },
              '回退到本轮用户消息并重新生成'
            )
          );
        }

        turn.col.append(actions);
        turn.actionsEl = actions;
      }

      setGenerating(false);
      scrollToBottom();
      scheduleRailRefresh();
    }

    function handleAgentEvent(event) {
      if (!activeTurn || activeTurn.done) return;
      const turn = activeTurn;
      const type = event.event_type;
      const stepIdx = event.step_index ?? 0;
      const step = ensureStep(turn, stepIdx);

      if (type === 'REASONING_DELTA' || type === 'TEXT_DELTA') {
        if (turn.firstTokenAt === null) turn.firstTokenAt = performance.now();
      }

      if (type === 'REASONING_DELTA') {
        const rs = ensureReasoning(turn, step);
        step.reasoningText += event.delta || '';
        rs.textBox.textContent = step.reasoningText;
        rs.hintSpan.textContent = `· ${step.reasoningText.length} 字`;
        rs.body.scrollTop = rs.body.scrollHeight;
        scrollToBottom();
      } else if (type === 'TEXT_DELTA') {
        if (extSettings.auto_collapse_reasoning && step.reasoning) {
          step.reasoning.fold.classList.add('is-collapsed');
        }
        step.contentRaw += event.delta || '';
        scheduleStepMarkdown(step);
      } else if (type === 'TOOL_CALL_START') {
        if (extSettings.auto_collapse_reasoning && step.reasoning) {
          step.reasoning.fold.classList.add('is-collapsed');
        }
        ensureToolBlock(turn, step, event.tool_call_id || event.tool_name, event.tool_name);
      } else if (type === 'TOOL_CALL_RESULT') {
        const tool = ensureToolBlock(turn, step, event.tool_call_id || event.tool_name, event.tool_name);
        applyToolResult(turn, tool, event.result, event.is_error);
      } else if (type === 'STEP_SUMMARY') {
        for (const tc of event.tool_calls || []) {
          const id = tc.id || tc.name;
          const tool = turn.tools.get(id);
          if (tool) {
            tool.argsPre.textContent = prettyArgs(tc.arguments);
            if (tc.result !== undefined && tool.statusBadge.classList.contains('is-running')) {
              applyToolResult(turn, tool, tc.result, tc.is_error);
            }
          }
        }
        if (step.sep && step.createdAt) {
          const secs = ((performance.now() - step.createdAt) / 1000).toFixed(1);
          step.sep.textContent = `第 ${stepIdx + 1} 步 · ${secs}s`;
        }
        if (extSettings.auto_collapse_reasoning) {
          for (const rs of turn.reasonings) rs.fold.classList.add('is-collapsed');
        }
        if (event.usage?.total_tokens) {
          step.node.append(
            el('div', { className: 'atri-chat-step-meta', textContent: `${formatTokens(event.usage.total_tokens)} tokens` })
          );
        }
      } else if (type === 'RUN_SUMMARY') {
        finishAssistantTurn(event.finish_reason || 'completed', event.total_usage);
      } else if (type === 'ERROR') {
        if (event.exception_type === 'CancelledError') {
          turn.bubble.insertBefore(
            el('div', { className: 'atri-chat-stopped', textContent: '已手动停止生成' }),
            turn.statusEl
          );
          finishAssistantTurn('stopped');
          return;
        }
        turn.bubble.insertBefore(
          el('div', { className: 'atri-chat-alert', textContent: event.error_message || '生成出错' }),
          turn.statusEl
        );
        finishAssistantTurn('error');
      }
    }

    function appendDeliveredFilesToTurn(files) {
      const insert = (turn) => {
        const list = el('div', { className: 'atri-chat-attach-list' }, ...(files || []).map(createAttachmentNode));
        turn.bubble.insertBefore(list, turn.statusEl);
      };
      if (activeTurn && !activeTurn.done) {
        insert(activeTurn);
      } else {
        beginAssistantTurn(lastUserMeta || {});
        setGenerating(true);
        insert(activeTurn);
        finishAssistantTurn('completed');
      }
      scrollToBottom();
    }

    function appendMergeTextToTurn(source, message) {
      const insert = (turn) => {
        const { fold, body } = createFoldBlock(
          el('strong', { textContent: source || '合并消息' }),
          { collapsed: false }
        );
        body.append(el('pre', { className: 'atri-chat-pre', textContent: String(message || '') }));
        turn.bubble.insertBefore(fold, turn.statusEl);
      };
      if (activeTurn && !activeTurn.done) {
        insert(activeTurn);
      } else {
        beginAssistantTurn(lastUserMeta || {});
        setGenerating(true);
        insert(activeTurn);
        finishAssistantTurn('completed');
      }
      scrollToBottom();
    }

    function renderHistory(items) {
      if (activeTurn?.timer) clearInterval(activeTurn.timer);
      activeTurn = null;
      lastUserMeta = null;
      messagesEl.replaceChildren();

      let userCount = 0;
      let prevUserText = '';

      for (const item of items || []) {
        if (item.type === 'user') {
          appendUserBubble(item.text || '', item.files || [], Number(item.ts) || 0);
          userCount += 1;
          prevUserText = item.text || '';
        } else if (item.type === 'system_notice') {
          appendSystemNoticeBubble(item.source || '后台任务完成通知', item.text || '', Number(item.ts) || 0);
        } else if (item.type === 'assistant') {
          const turn = beginAssistantTurn({
            umIndex: userCount > 0 ? userCount - 1 : null,
            userText: prevUserText,
            historyText: item.text || '',
            replay: true,
            ts: Number(item.ts) || 0,
          });
          const step = ensureStep(turn, 0);
          if (item.reasoning) {
            const rs = ensureReasoning(turn, step);
            step.reasoningText = item.reasoning;
            rs.textBox.textContent = item.reasoning;
            rs.hintSpan.textContent = `· ${item.reasoning.length} 字`;
            rs.fold.classList.add('is-collapsed');
          }
          for (const tc of item.tools || []) {
            const tool = ensureToolBlock(turn, step, tc.name, tc.name);
            const pretty = prettyArgs(tc.arguments);
            if (pretty && pretty !== '{}' && pretty !== '-') tool.argsPre.textContent = pretty;
            applyToolResult(turn, tool, tc.result, tc.is_error);
          }
          if (item.text) {
            step.contentRaw = item.text;
            renderSafeMarkdownInto(ensureContent(step), item.text, {
              enableFormulas: extSettings.render_latex_formulas,
            });
          }
          if (item.files && item.files.length) {
            const list = el('div', { className: 'atri-chat-attach-list' }, ...item.files.map(createAttachmentNode));
            turn.bubble.insertBefore(list, turn.statusEl);
          }
          finishAssistantTurn(item.finish_reason || 'completed', item.usage, item.duration, Number(item.ts) || 0);
          activeTurn = null;
        }
      }

      if (userCount > 0) {
        lastUserMeta = { umIndex: userCount - 1, userText: prevUserText };
      }
      if (!messagesEl.children.length) {
        renderEmptyState();
      }
      scrollToBottom(true);
      scheduleRailRefresh();
    }

    // -------- chat.<session_id> 实时流事件处理 (M7.13b / M7.13e) --------

    const subscribeSessionTopic = (sessionId) => {
      if (subscribedSessionId === sessionId && unsubChatTopic) return;
      unsubChatTopic?.();
      unsubChatTopic = null;
      subscribedSessionId = sessionId;
      if (sessionId === null || sessionId === undefined) return;
      unsubChatTopic = ctx.panelStream.subscribe(`chat.${sessionId}`, (data) => {
        if (unmounted || !data || Number(data.session) !== Number(currentSessionId)) return;
        handleStreamPayload(data);
      });
    };

    const handleStreamPayload = (data) => {
      switch (data.type) {
        case 'history':
          renderHistory(data.items || []);
          if (data.running) {
            beginAssistantTurn(lastUserMeta || {});
            setGenerating(true);
          } else {
            setGenerating(false);
          }
          refreshSessions();
          break;
        case 'user_message':
          if (data.nonce && data.nonce === lastNonce) break;
          appendUserBubble(data.text || '', data.files || [], Number(data.ts) || 0);
          lastUserMeta = {
            umIndex: messagesEl.querySelectorAll('[data-user-msg="1"]').length - 1,
            userText: data.text || '',
          };
          break;
        case 'attachment':
          if (data.file) appendDeliveredFilesToTurn([data.file]);
          break;
        case 'merge_text':
          appendMergeTextToTurn(data.source, data.message);
          break;
        case 'system_notice':
          appendSystemNoticeBubble(data.source || '后台任务完成通知', data.text || '', Number(data.ts) || 0);
          break;
        case 'assistant_note':
          appendAssistantNoteBubble(data.text || '');
          break;
        case 'event':
          if (!activeTurn || activeTurn.done) {
            beginAssistantTurn(lastUserMeta || {});
          }
          setGenerating(true);
          handleAgentEvent(data.event || {});
          break;
        case 'stopping':
          if (activeTurn && !activeTurn.done) {
            activeTurn.stopping = true;
            activeTurn.statusEl.textContent = '停止中…';
          }
          break;
        case 'done':
          if (activeTurn && activeTurn.done) {
            if (data.duration != null && activeTurn.finishInfo) {
              activeTurn.finishInfo.duration = data.duration;
              renderTurnStatusLine(activeTurn);
            }
          } else {
            finishAssistantTurn(data.finish_reason || 'completed', null, data.duration, Number(data.ts) || 0);
          }
          setGenerating(false);
          refreshSessions();
          break;
        case 'deleted':
          if (Number(data.session) === Number(currentSessionId)) {
            toast(`聊天 ${data.session} 已删除`, { type: 'info' });
            switchAfterDelete(Number(data.session));
          } else {
            refreshSessions();
          }
          break;
        default:
          break;
      }
    };

    // -------- 会话列表 CRUD (M7.13d) --------

    const renderSessionsList = () => {
      sessionsListEl.replaceChildren();
      const sorted = [...sessions].sort((a, b) => a.id - b.id);
      if (!sorted.length) {
        sessionsListEl.append(
          el('div', {
            className: 'atri-chat-nav-empty',
            textContent: '暂无会话',
          })
        );
        updateTopbarMeta();
        return;
      }

      const openSession = (id) => {
        collapseMobileSidebar();
        loadSession(id);
      };

      for (const s of sorted) {
        const isActive = s.id === currentSessionId;
        const delBtn = el(
          'button',
          {
            type: 'button',
            className: 'atri-chat-nav-del',
            attrs: { title: `删除聊天 ${s.id}`, 'aria-label': `删除聊天 ${s.id}` },
            on: {
              click: async (ev) => {
                ev.stopPropagation();
                await removeSession(s.id);
              },
            },
          },
          makeIcon('trash')
        );
        const item = el(
          'div',
          {
            className: `atri-chat-nav-item${isActive ? ' is-active' : ''}`,
            attrs: {
              role: 'button',
              tabindex: '0',
              title: `会话${s.id}${s.title ? `：${s.title}` : ''}`,
            },
            on: {
              click: () => openSession(s.id),
              keydown: (ev) => {
                if (ev.key === 'Enter' || ev.key === ' ') {
                  ev.preventDefault();
                  openSession(s.id);
                }
              },
            },
          },
          s.running ? el('span', { className: 'atri-chat-nav-spinner', title: '生成中' }) : null,
          el('span', { className: 'atri-chat-nav-name', textContent: `聊天${s.id}` }),
          el('span', {
            className: 'atri-chat-nav-title',
            textContent: s.title || `${formatTokens(s.total_tokens || 0)} tokens`,
          }),
          delBtn
        );
        sessionsListEl.append(item);
      }
      updateTopbarMeta();
    };

    async function refreshSessions() {
      try {
        const res = await ctx.api.get('/sessions');
        sessions = Array.isArray(res?.items) ? res.items : [];
        if (currentSessionId !== null && !sessions.some((s) => s.id === currentSessionId)) {
          sessions.push({ id: currentSessionId, title: '', running: generating, total_tokens: 0 });
        }
        renderSessionsList();
      } catch {
        /* non-fatal */
      }
    }

    async function loadSession(sessionId, { silent = false } = {}) {
      try {
        const detail = await ctx.api.get(`/sessions/${sessionId}`);
        currentSessionId = detail.id;
        localStorage.setItem(LAST_SESSION_KEY, String(detail.id));
        subscribeSessionTopic(detail.id);
        renderHistory(detail.items || []);
        if (detail.running) {
          beginAssistantTurn(lastUserMeta || {});
          setGenerating(true);
        } else {
          setGenerating(false);
        }
        await refreshSessions();
      } catch (err) {
        if (!silent) toast(`加载会话失败：${err.message}`, { type: 'error' });
      }
    }

    async function createNewSession() {
      try {
        const detail = await ctx.api.post('/sessions', {
          persona_key: settings.persona || 'none',
          custom_persona: settings.persona === 'custom' ? String(customPersonaInput.value || '').trim() : '',
        });
        currentSessionId = detail.id;
        localStorage.setItem(LAST_SESSION_KEY, String(detail.id));
        subscribeSessionTopic(detail.id);
        renderHistory(detail.items || []);
        setGenerating(false);
        await refreshSessions();
      } catch (err) {
        toast(`新建会话失败：${err.message}`, { type: 'error' });
      }
    }

    async function removeSession(targetId) {
      const ok = await confirm({
        title: '删除会话',
        message: `确定删除「聊天 ${targetId}」及其全部上下文历史记录吗？此操作不可撤销。`,
        confirmText: '删除',
        danger: true,
      });
      if (!ok) return;
      try {
        await ctx.api.delete(`/sessions/${targetId}`);
      } catch (err) {
        toast(`删除失败：${err.message}`, { type: 'error' });
        return;
      }
      if (currentSessionId === targetId) {
        await switchAfterDelete(targetId);
      } else {
        await refreshSessions();
      }
    }

    async function switchAfterDelete(deletedId) {
      unsubChatTopic?.();
      unsubChatTopic = null;
      subscribedSessionId = null;
      currentSessionId = null;
      if (activeTurn?.timer) clearInterval(activeTurn.timer);
      activeTurn = null;
      setGenerating(false);

      await refreshSessions();
      const remaining = sessions.map((s) => s.id).filter((id) => id !== deletedId).sort((a, b) => a - b);
      if (!remaining.length) {
        await createNewSession();
        return;
      }
      const nextId = remaining.find((id) => id >= deletedId) ?? remaining[remaining.length - 1];
      await loadSession(nextId);
    }

    newSessionBtn.addEventListener('click', () => {
      collapseMobileSidebar();
      createNewSession();
    });

    // -------- 附件上传 (M7.13f) --------

    const uploadSingleFile = async (file) => {
      const kind = classifyClientFile(file.name, file.type);
      const limit = chatInfo.limits?.[kind] || 100 * 1024 * 1024;
      if (file.size > limit) {
        toast(`${file.name} 超过 ${kind} 大小上限 (${Math.floor(limit / 1048576)} MB)`, { type: 'error' });
        return;
      }

      const thumbUrl = kind === 'image' ? trackBlobUrl(URL.createObjectURL(file)) : '';
      const entry = {
        file,
        name: file.name,
        kind,
        brief: null,
        uploading: true,
        removed: false,
        thumbUrl,
      };

      const statusSpan = el('span', { textContent: '上传中…' });
      const removeBtn = el('button', {
        type: 'button',
        className: 'atri-tag-remove',
        textContent: '×',
        attrs: { 'aria-label': `移除 ${file.name}` },
        on: {
          click: () => {
            entry.removed = true;
            chip.remove();
          },
        },
      });
      const chip = el(
        'span',
        { className: 'atri-chat-pending-chip is-uploading' },
        thumbUrl ? el('img', { className: 'atri-chat-pending-thumb', src: thumbUrl, attrs: { alt: '' } }) : null,
        el('span', { textContent: file.name }),
        statusSpan,
        removeBtn
      );
      entry.chipEl = chip;
      pendingAttachments.push(entry);
      pendingChipsEl.append(chip);

      try {
        const fd = new FormData();
        fd.append('file', file, file.name);
        const headers = {};
        if (auth.token) headers.Authorization = `Bearer ${auth.token}`;
        const resp = await fetch('/api/v1/ext/chat/attachments', {
          method: 'POST',
          headers,
          body: fd,
        });
        const payload = await resp.json().catch(() => null);
        if (!resp.ok) {
          throw new Error(payload?.error?.message || `HTTP ${resp.status}`);
        }
        entry.brief = payload?.data?.file || null;
        entry.uploading = false;
        if (!entry.removed) {
          chip.classList.remove('is-uploading');
          statusSpan.textContent = formatSize(file.size);
        }
      } catch (err) {
        entry.uploading = false;
        entry.removed = true;
        chip.classList.remove('is-uploading');
        chip.classList.add('is-error');
        statusSpan.textContent = '失败';
        toast(`上传 ${file.name} 失败：${err.message}`, { type: 'error' });
      }
    };

    attachTriggerBtn.addEventListener('click', () => {
      hiddenFileUpload.querySelector('input[type="file"]')?.click();
    });

    hiddenFileUpload.addEventListener('change', (ev) => {
      const picked = ev.detail?.files || [];
      hiddenFileUpload.clear();
      for (const f of picked) uploadSingleFile(f);
    });

    // 粘贴截图/文件
    inputTextarea.addEventListener('paste', (ev) => {
      const files = Array.from(ev.clipboardData?.files || []);
      if (!files.length) return;
      ev.preventDefault();
      for (const f of files) {
        const named =
          f.name === 'image.png' ? new File([f], `paste-${Date.now()}.png`, { type: f.type }) : f;
        uploadSingleFile(named);
      }
    });

    // 拖拽上传
    let dragDepth = 0;
    mainColEl.addEventListener('dragenter', (ev) => {
      if (!ev.dataTransfer?.types?.includes('Files')) return;
      ev.preventDefault();
      dragDepth += 1;
      dropMaskEl.hidden = false;
    });
    mainColEl.addEventListener('dragover', (ev) => {
      if (!ev.dataTransfer?.types?.includes('Files')) return;
      ev.preventDefault();
    });
    mainColEl.addEventListener('dragleave', () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) dropMaskEl.hidden = true;
    });
    mainColEl.addEventListener('drop', (ev) => {
      dragDepth = 0;
      dropMaskEl.hidden = true;
      const files = Array.from(ev.dataTransfer?.files || []);
      if (!files.length) return;
      ev.preventDefault();
      for (const f of files) uploadSingleFile(f);
    });

    // -------- 输入与发送 / 停止 --------

    const autoGrowInput = () => {
      inputTextarea.style.height = 'auto';
      inputTextarea.style.height = `${Math.min(inputTextarea.scrollHeight, 160)}px`;
    };
    inputTextarea.addEventListener('input', autoGrowInput);

    const doSendOrStop = async () => {
      if (generating) {
        if (currentSessionId === null) return;
        try {
          await ctx.api.post(`/sessions/${currentSessionId}/stop`);
        } catch (err) {
          toast(`停止失败：${err.message}`, { type: 'error' });
        }
        return;
      }

      const text = inputTextarea.value.trim();
      const uploading = pendingAttachments.filter((a) => a.uploading && !a.removed);
      if (uploading.length) {
        toast('附件仍在上传中，请稍候', { type: 'warning' });
        return;
      }
      const ready = pendingAttachments.filter((a) => a.brief && !a.removed);
      if (!text && !ready.length) return;

      if (!settings.supplier || !settings.model) {
        toast('请先在右侧对话设置中选择供应商和模型', { type: 'warning' });
        setSettingsOpen(true);
        return;
      }

      const extraCheck = parseExtraJson(settings.extra_json);
      if (!extraCheck.ok) {
        toast(`额外请求参数 JSON 无效：${extraCheck.error}`, { type: 'error' });
        setSettingsOpen(true);
        return;
      }

      if (currentSessionId === null) {
        await createNewSession();
        if (currentSessionId === null) return;
      }

      const files = ready.map((a) => a.brief);
      const fileIds = files.map((f) => f.id);
      const nonce = Math.random().toString(36).slice(2, 10);
      lastNonce = nonce;

      // 乐观追加用户气泡并开启本轮助手占位
      appendUserBubble(text, files, Date.now() / 1000);
      lastUserMeta = {
        umIndex: messagesEl.querySelectorAll('[data-user-msg="1"]').length - 1,
        userText: text,
      };
      beginAssistantTurn(lastUserMeta);
      setGenerating(true);

      inputTextarea.value = '';
      autoGrowInput();
      pendingAttachments = [];
      pendingChipsEl.replaceChildren();

      try {
        await ctx.api.post(`/sessions/${currentSessionId}/messages`, {
          text,
          files: fileIds,
          nonce,
          settings: buildSettingsPayload(),
        });
      } catch (err) {
        if (activeTurn && !activeTurn.done) {
          activeTurn.bubble.insertBefore(
            el('div', { className: 'atri-chat-alert', textContent: `发送失败：${err.message}` }),
            activeTurn.statusEl
          );
          finishAssistantTurn('error');
        }
        setGenerating(false);
        toast(`发送失败：${err.message}`, { type: 'error' });
      }
    };

    sendStopBtn.addEventListener('click', doSendOrStop);
    inputTextarea.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        doSendOrStop();
      }
    });

    // -------- 设置面板交互与工具预设编辑 --------

    const populateModelsForSupplier = () => {
      const sup = suppliers.find((s) => s.name === settings.supplier);
      const modelMap = sup?.models || {};
      const modelNames = Object.keys(modelMap);
      modelSelect.options = modelNames.map((m) => {
        const caps = modelMap[m] || {};
        let badge = '';
        if (caps.visual_sense) badge += ' [图]';
        if (caps.audio_sense) badge += ' [音]';
        if (caps.video_sense) badge += ' [视]';
        return { value: m, label: `${m}${badge}` };
      });
      if (!modelNames.includes(settings.model)) {
        settings.model =
          chatInfo.defaults?.model && modelNames.includes(chatInfo.defaults.model)
            ? chatInfo.defaults.model
            : modelNames[0] || '';
      }
      modelSelect.value = settings.model;
    };

    const populateSuppliersAndPersonas = () => {
      supplierSelect.options = suppliers.map((s) => ({ value: s.name, label: s.name }));
      if (!settings.supplier || !suppliers.some((s) => s.name === settings.supplier)) {
        settings.supplier =
          chatInfo.defaults?.supplier && suppliers.some((s) => s.name === chatInfo.defaults.supplier)
            ? chatInfo.defaults.supplier
            : suppliers[0]?.name || '';
      }
      supplierSelect.value = settings.supplier;
      populateModelsForSupplier();

      const defPersona = chatInfo.defaults?.persona || 'none';
      if (
        !settings.persona ||
        (settings.persona !== 'custom' &&
          settings.persona !== 'none' &&
          !personas.some((p) => p.key === settings.persona))
      ) {
        settings.persona = defPersona;
      }
      personaSelect.options = [
        { value: 'none', label: '无人设' },
        ...personas.map((p) => ({
          value: p.key,
          label: `${p.key}${p.is_default ? '（默认）' : ''}`,
        })),
        { value: 'custom', label: '自定义人设…' },
      ];
      personaSelect.value = settings.persona;
      customPersonaInput.hidden = settings.persona !== 'custom';
    };

    const syncParamsControls = () => {
      const p = settings.params;
      tempSlider.value = p.temperature;
      topPSlider.value = p.top_p;
      maxTokensNumber.value = p.max_tokens;
      toolChoiceSelect.value = p.tool_choice;
    };

    supplierSelect.addEventListener('change', (ev) => {
      settings.supplier = ev.detail.value;
      populateModelsForSupplier();
      persistSettings();
    });
    modelSelect.addEventListener('change', (ev) => {
      settings.model = ev.detail.value;
      persistSettings();
    });
    personaSelect.addEventListener('change', (ev) => {
      settings.persona = ev.detail.value;
      customPersonaInput.hidden = settings.persona !== 'custom';
      persistSettings();
    });
    customPersonaInput.addEventListener('change', persistSettings);

    tempSlider.addEventListener('change', (ev) => {
      settings.params.temperature = Number(ev.detail.value);
      persistSettings();
    });
    topPSlider.addEventListener('change', (ev) => {
      settings.params.top_p = Number(ev.detail.value);
      persistSettings();
    });
    maxTokensNumber.addEventListener('change', (ev) => {
      const v = Math.max(1, Math.min(200000, Number(ev.detail.value) || 65536));
      maxTokensNumber.value = v;
      settings.params.max_tokens = v;
      persistSettings();
    });
    toolChoiceSelect.addEventListener('change', (ev) => {
      settings.params.tool_choice = ev.detail.value;
      persistSettings();
    });
    extraJsonEditor.addEventListener('change', (ev) => {
      settings.extra_json = ev.detail.value ?? extraJsonEditor.value ?? '';
      persistSettings();
    });
    resetParamsBtn.addEventListener('click', () => {
      settings.params = defaultParams();
      syncParamsControls();
      persistSettings();
      toast('已恢复默认请求参数', { type: 'success' });
    });

    const toggleSettingsPane = () => setSettingsOpen(rootEl.classList.contains('is-settings-closed'));
    toggleSettingsBtn.addEventListener('click', toggleSettingsPane);
    closeSettingsBtn.addEventListener('click', () => setSettingsOpen(false));
    modelChip.addEventListener('click', () => setSettingsOpen(true));
    personaChip.addEventListener('click', () => setSettingsOpen(true));
    toggleSessionsBtn.addEventListener('click', () => {
      if (!appEl) return;
      appEl.classList.toggle('sidebar-collapsed');
      syncSidebarToggle();
    });

    // -------- WebUI 工具配置抽屉（聊天内使用） --------

    let toolCfgCatalog = [];
    let toolCfgDefault = new Set();
    let toolCfgDeferred = new Set();
    let toolCfgBaselineKey = '';
    let toolCfgSearchKw = '';
    let toolCfgFilter = 'all';
    let toolCfgLoading = false;

    const toolCfgScopeLabel = (scope) => {
      if (scope === 'group') return '仅群聊';
      if (scope === 'private') return '仅私聊';
      return '通用';
    };

    const toolCfgNormalize = (raw) => {
      const source = raw.source === 'mcp' ? 'mcp' : 'local';
      return {
        name: String(raw.name || ''),
        description: String(raw.description || ''),
        source,
        mcpServer: source === 'mcp' ? String(raw.mcp_server || raw.mcpServer || '') : '',
        chat_scope: ['group', 'private', 'both'].includes(raw.chat_scope) ? raw.chat_scope : 'both',
        active: raw.active !== false,
        concurrent: Boolean(raw.concurrent),
        background: Boolean(raw.background),
        missing: Boolean(raw.__missing),
      };
    };

    const toolCfgKey = () =>
      `${[...toolCfgDefault].sort().join('\n')}||${[...toolCfgDeferred].sort().join('\n')}`;
    const toolCfgDirty = () => toolCfgKey() !== toolCfgBaselineKey;
    const syncToolCfgDirty = () => {
      const dirty = toolCfgDirty();
      toolCfgDirtyEl.hidden = !dirty;
      presetSaveBtn.disabled = !dirty || toolCfgLoading;
    };

    const renderToolCfg = () => {
      const effectiveDefaultCount = toolCfgDefault.size + (toolCfgDeferred.size ? 1 : 0);
      toolCfgStatsEl.replaceChildren(
        el(
          'div',
          { className: 'atri-toolcfg-stat' },
          el(
            'div',
            { className: 'atri-toolcfg-stat-line' },
            el('strong', { textContent: `常驻 ${effectiveDefaultCount} 个` }),
            toolCfgDeferred.size
              ? el('span', { className: 'atri-toolcfg-stat-chip', textContent: '含自动 tool_search' })
              : null
          ),
          el('div', { className: 'atri-toolcfg-stat-desc', textContent: '直接提供给模型，随时可以调用' })
        ),
        el(
          'div',
          { className: 'atri-toolcfg-stat' },
          el(
            'div',
            { className: 'atri-toolcfg-stat-line' },
            el('strong', { textContent: `按需发现 ${toolCfgDeferred.size} 个` })
          ),
          el('div', {
            className: 'atri-toolcfg-stat-desc',
            textContent: '不直接暴露，模型通过 tool_search 按需检索启用',
          })
        )
      );
      toolCfgAutoNoteEl.hidden = !toolCfgDeferred.size;

      const kw = toolCfgSearchKw.trim().toLowerCase();
      const items = toolCfgCatalog.filter((t) => {
        if (toolCfgFilter === 'selected') {
          if (!toolCfgDefault.has(t.name) && !toolCfgDeferred.has(t.name)) return false;
        } else if (toolCfgFilter === 'local' && t.source === 'mcp') return false;
        else if (toolCfgFilter === 'mcp' && t.source !== 'mcp') return false;
        if (!kw) return true;
        return `${t.name}\n${t.description}\n${t.mcpServer}`.toLowerCase().includes(kw);
      });

      toolCfgListEl.replaceChildren();
      if (!items.length) {
        toolCfgListEl.append(
          el('div', {
            className: 'atri-toolcfg-empty',
            textContent: toolCfgCatalog.length ? '没有匹配当前搜索/筛选条件的工具' : '暂无可配置的工具',
          })
        );
      }

      for (const t of items) {
        const isDefault = toolCfgDefault.has(t.name);
        const isDeferred = toolCfgDeferred.has(t.name);
        const badges = el(
          'div',
          { className: 'atri-toolcfg-badges' },
          el('span', {
            className: `atri-toolcfg-badge ${t.source === 'mcp' ? 'is-mcp' : 'is-local'}`,
            textContent: t.source === 'mcp' ? `MCP${t.mcpServer ? ` · ${t.mcpServer}` : ''}` : '本地',
          }),
          el('span', {
            className: `atri-toolcfg-badge ${
              t.chat_scope === 'group' ? 'is-group' : t.chat_scope === 'private' ? 'is-private' : 'is-scope'
            }`,
            textContent: toolCfgScopeLabel(t.chat_scope),
          }),
          t.concurrent ? el('span', { className: 'atri-toolcfg-badge', textContent: '并发' }) : null,
          t.background ? el('span', { className: 'atri-toolcfg-badge', textContent: '后台' }) : null,
          !t.active ? el('span', { className: 'atri-toolcfg-badge is-off', textContent: '未启用' }) : null,
          t.missing ? el('span', { className: 'atri-toolcfg-badge is-off', textContent: '未加载' }) : null
        );
        const toggleMode = (mode) => {
          if (mode === 'default') {
            if (toolCfgDefault.has(t.name)) toolCfgDefault.delete(t.name);
            else {
              toolCfgDeferred.delete(t.name);
              toolCfgDefault.add(t.name);
            }
          } else if (toolCfgDeferred.has(t.name)) {
            toolCfgDeferred.delete(t.name);
          } else {
            toolCfgDefault.delete(t.name);
            toolCfgDeferred.add(t.name);
          }
          renderToolCfg();
        };
        const makeModeBtn = (mode, label, active, title) =>
          el('button', {
            type: 'button',
            className: `atri-toolcfg-mode${active ? ' is-on' : ''}`,
            attrs: { 'data-mode': mode, title, 'aria-pressed': String(active) },
            textContent: label,
            on: { click: () => toggleMode(mode) },
          });
        toolCfgListEl.append(
          el(
            'div',
            {
              className: `atri-toolcfg-row${isDefault ? ' is-default' : ''}${
                isDeferred ? ' is-deferred' : ''
              }${t.missing ? ' is-missing' : ''}`,
            },
            el(
              'div',
              { className: 'atri-toolcfg-row-main' },
              el(
                'div',
                { className: 'atri-toolcfg-row-head' },
                el('code', { className: 'atri-toolcfg-name', textContent: t.name }),
                badges
              ),
              el('div', {
                className: 'atri-toolcfg-row-desc',
                textContent:
                  t.description || (t.missing ? '当前配置引用但未加载的工具' : '（无描述）'),
              })
            ),
            el(
              'div',
              { className: 'atri-toolcfg-modes' },
              makeModeBtn('default', '常驻', isDefault, '直接提供给模型，随时可以调用；再次点击取消'),
              makeModeBtn(
                'deferred',
                '按需发现',
                isDeferred,
                '不直接暴露，模型通过 tool_search 按需检索启用；再次点击取消'
              )
            )
          )
        );
      }
      syncToolCfgDirty();
    };

    const loadToolCfgDrawer = async () => {
      toolCfgLoading = true;
      presetSaveBtn.loading = false;
      presetSaveBtn.disabled = true;
      toolCfgSearchInput.value = '';
      toolCfgSearchKw = '';
      toolCfgFilter = 'all';
      toolCfgFilterSelect.value = 'all';
      toolCfgCatalog = [];
      toolCfgListEl.replaceChildren();
      toolCfgStatsEl.replaceChildren();
      toolCfgAutoNoteEl.hidden = true;
      toolCfgDirtyEl.hidden = true;
      toolCfgStatusEl.hidden = false;
      toolCfgStatusEl.className = 'atri-toolcfg-status';
      toolCfgStatusEl.textContent = '正在加载工具清单…';
      presetDrawer.show();

      const [infoRes, toolsRes] = await Promise.allSettled([
        ctx.api.get('/info'),
        ctx.panelApi.get('/ext/tools/'),
      ]);
      toolCfgLoading = false;

      if (infoRes.status === 'rejected') {
        toolCfgStatusEl.className = 'atri-toolcfg-status is-error';
        toolCfgStatusEl.textContent = `读取工具预设失败：${infoRes.reason?.message || infoRes.reason}`;
        syncToolCfgDirty();
        return;
      }
      chatInfo = infoRes.value || chatInfo;
      const preset = chatInfo.webui_preset || {};
      toolCfgDefault = new Set((preset.default || []).filter((n) => n && n !== TOOL_SEARCH_NAME));
      toolCfgDeferred = new Set((preset.deferred || []).filter((n) => n && n !== TOOL_SEARCH_NAME));
      for (const n of [...toolCfgDeferred]) toolCfgDefault.delete(n);
      toolCfgBaselineKey = toolCfgKey();

      const rawTools =
        toolsRes.status === 'fulfilled' && Array.isArray(toolsRes.value?.tools) ? toolsRes.value.tools : [];
      const available = toolsRes.status === 'fulfilled' && toolsRes.value?.available !== false;
      const seen = new Set();
      toolCfgCatalog = rawTools
        .map(toolCfgNormalize)
        .filter((t) => t.name && t.name !== TOOL_SEARCH_NAME && !seen.has(t.name) && seen.add(t.name));

      for (const name of [...toolCfgDefault, ...toolCfgDeferred]) {
        if (!toolCfgCatalog.some((t) => t.name === name)) {
          toolCfgCatalog.push(toolCfgNormalize({ name, description: '', source: 'local', active: true, __missing: true }));
        }
      }
      toolCfgCatalog.sort(
        (a, b) => a.source.localeCompare(b.source) || a.name.localeCompare(b.name, 'zh-CN', { numeric: true })
      );

      if (toolsRes.status === 'rejected') {
        toolCfgStatusEl.className = 'atri-toolcfg-status is-warn';
        toolCfgStatusEl.textContent = `未能读取已注册工具列表（${
          toolsRes.reason?.message || '工具扩展不可用'
        }），当前仅显示已配置的工具项。`;
        toolCfgStatusEl.hidden = false;
      } else if (!available) {
        toolCfgStatusEl.className = 'atri-toolcfg-status is-warn';
        toolCfgStatusEl.textContent =
          '当前运行环境未启动 ToolCalls 服务，未读取到已注册工具；仍可查看并移除已配置的工具项。';
        toolCfgStatusEl.hidden = false;
      } else if (!toolCfgCatalog.length) {
        toolCfgStatusEl.className = 'atri-toolcfg-status';
        toolCfgStatusEl.textContent = '当前没有已注册的工具，请先在「函数工具」页或配置中启用工具后再来配置。';
        toolCfgStatusEl.hidden = false;
      } else {
        toolCfgStatusEl.hidden = true;
      }

      renderToolCfg();
      updateTopbarMeta();
    };

    toolsPresetBtn.addEventListener('click', loadToolCfgDrawer);
    toolCfgSearchInput.addEventListener('input', (ev) => {
      toolCfgSearchKw = ev.detail?.value ?? toolCfgSearchInput.value ?? '';
      renderToolCfg();
    });
    toolCfgFilterSelect.addEventListener('change', (ev) => {
      toolCfgFilter = ev.detail?.value ?? toolCfgFilterSelect.value ?? 'all';
      renderToolCfg();
    });
    presetDrawer.addEventListener('close', () => {
      toolCfgLoading = false;
      presetSaveBtn.loading = false;
    });

    presetSaveBtn.addEventListener('click', async () => {
      if (toolCfgLoading) return;
      const defList = [...toolCfgDefault];
      const deferredList = [...toolCfgDeferred].filter((name) => !toolCfgDefault.has(name));
      if (deferredList.length && !defList.includes(TOOL_SEARCH_NAME)) defList.push(TOOL_SEARCH_NAME);
      presetSaveBtn.loading = true;
      try {
        await ctx.api.put('/tools', { tools: defList, deferred: deferredList });
        chatInfo = await ctx.api.get('/info');
        updateTopbarMeta();
        presetDrawer.close();
        toast(
          `已保存 WebUI 工具配置（常驻 ${defList.length} 个${
            deferredList.length ? ` · 按需发现 ${deferredList.length} 个` : ''
          }）`,
          { type: 'success' }
        );
      } catch (err) {
        toast(`保存工具配置失败：${err.message}`, { type: 'error' });
      } finally {
        presetSaveBtn.loading = false;
        syncToolCfgDirty();
      }
    });

    // -------- 启动引导 --------

    const [infoSettled, extSettingsSettled] = await Promise.allSettled([
      ctx.api.get('/info'),
      ctx.getSettings(),
      katexReady,
    ]);
    if (infoSettled.status === 'fulfilled' && infoSettled.value) {
      chatInfo = infoSettled.value;
      suppliers = Array.isArray(chatInfo.suppliers) ? chatInfo.suppliers : [];
      personas = Array.isArray(chatInfo.personas) ? chatInfo.personas : [];
    } else if (infoSettled.status === 'rejected') {
      toast(`加载聊天信息失败：${infoSettled.reason?.message || infoSettled.reason}`, { type: 'error' });
    }
    if (extSettingsSettled.status === 'fulfilled' && extSettingsSettled.value?.values) {
      extSettings = { ...extSettings, ...extSettingsSettled.value.values };
    }

    settings.params = { ...defaultParams(), ...(settings.params || {}) };
    populateSuppliersAndPersonas();
    syncParamsControls();
    renderEmptyState();
    updateTopbarMeta();

    await refreshSessions();
    const remembered = Number(localStorage.getItem(LAST_SESSION_KEY) || '0');
    if (remembered && sessions.some((s) => s.id === remembered)) {
      await loadSession(remembered);
    } else if (sessions.length > 0) {
      await loadSession(sessions[0].id);
    } else {
      await createNewSession();
    }

    // -------- 卸载清理 --------
    return () => {
      unmounted = true;
      unsubChatTopic?.();
      unsubChatTopic = null;
      ctx.panelStream.removeEventListener('status', onPanelStreamStatus);
      if (activeTurn?.timer) clearInterval(activeTurn.timer);
      if (railRaf) cancelAnimationFrame(railRaf);
      if (railScrollRaf) cancelAnimationFrame(railScrollRaf);
      railResizeObserver?.disconnect();
      inputResizeObserver?.disconnect();
      navObserver?.disconnect();
      appClassObserver?.disconnect();
      sessionsSublistEl.remove();
      window.removeEventListener('resize', scheduleRailRefresh);
      container.classList.remove('atri-content-fullbleed');
      for (const url of createdBlobUrls) {
        try {
          URL.revokeObjectURL(url);
        } catch {
          /* ignore */
        }
      }
      createdBlobUrls.clear();
      blobUrlCache.clear();
    };
  },
};
