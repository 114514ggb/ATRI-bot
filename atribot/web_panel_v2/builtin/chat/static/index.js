// M7.13d–f AI 聊天前端：多会话管理（M7.13d）、单 WS chat.<id> 订阅 + safe-html 流式渲染（M7.13e）、附件上传/拖拽/粘贴/安全预览（M7.13f）
import { auth, ui } from '/static/sdk/index.js';

const { el, toast, confirm, setSafeHtml } = ui;

const SETTINGS_STORAGE_KEY = 'atri.v2.chat.settings';
const CUSTOM_PERSONA_KEY = 'atri.v2.chat.custom_persona';
const LAST_SESSION_KEY = 'atri.v2.chat.last_session';
const HIDE_SETTINGS_KEY = 'atri.v2.chat.hide_settings';
const CODECOGS_BASE = 'https://latex.codecogs.com/png.image?\\dpi{150}&space;';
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
const FORMULA_TOKEN = /\x01(\d+)\x01/g;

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

// -------- Markdown + LaTeX → safe-html 净化渲染 --------

function formulaImgHtml(latex, display, enableFormulas) {
  if (!enableFormulas) {
    return `<code>${escapeHtml(latex)}</code>`;
  }
  const url = CODECOGS_BASE + encodeURIComponent(latex);
  const tag = `<img src="${escapeHtml(url)}" alt="${escapeHtml(latex)}" title="${escapeHtml(latex)}" loading="lazy">`;
  return display ? `<div style="margin:6px 0;">${tag}</div>` : tag;
}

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

function inlineMd(raw, formulas, enableFormulas) {
  let html = escapeHtml(raw);
  const stash = [];
  html = html.replace(FORMULA_TOKEN, (_, i) => `\x02${stash.push(formulas[Number(i)]) - 1}\x02`);
  html = html
    .replace(/`([^`\n]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*\n][^*]*?)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\n]+?)\*(?!\*)/g, '$1<em>$2</em>')
    .replace(/~~([^~\n]+)~~/g, '<del>$1</del>')
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/(^|[\s(（])(https?:\/\/[^\s<)）]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
  return html.replace(/\x02(\d+)\x02/g, (_, i) => {
    const f = stash[Number(i)];
    return f ? formulaImgHtml(f.latex, f.display, enableFormulas) : '';
  });
}

function markdownToHtml(raw, { enableFormulas = true } = {}) {
  const formulas = [];
  const clean = String(raw ?? '').replace(/\x01|\x02/g, '');
  const text = enableFormulas ? extractFormulasOutsideCode(clean, formulas) : clean;
  const parts = [];
  const lines = text.split(/\r?\n/);
  let i = 0;
  const inline = (s) => inlineMd(s, formulas, enableFormulas);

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
  return parts.join('') || '<p>(空回复)</p>';
}

/**
 * 通过 safe-html 白名单净化渲染 Markdown，并为代码块包裹带复制按钮的 DOM 头部
 */
function renderSafeMarkdownInto(target, raw, options = {}) {
  const html = markdownToHtml(raw, options);
  setSafeHtml(target, html);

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
  const href = `/static/ext/chat/${encodeURIComponent(assetVersion || '1.0.0')}/style.css`;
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

    // 1. 左侧会话列表 (M7.13d)
    const sessionsListEl = el('div', { className: 'atri-chat-sessions-list' });
    const newSessionBtn = el('atri-button', {
      textContent: '+ 新会话',
      attrs: { size: 'sm', variant: 'primary' },
    });
    const sessionsAside = el(
      'aside',
      { className: 'atri-chat-sessions' },
      el('div', { className: 'atri-chat-sessions-head' }, el('span', { textContent: '对话列表' }), newSessionBtn),
      sessionsListEl
    );

    // 2. 中间消息主栏 (M7.13e)
    const connDot = el('span', { className: 'atri-chat-dot', title: '实时流连接状态' });
    const toggleSessionsBtn = el('atri-button', {
      textContent: '会话',
      attrs: { size: 'sm' },
      title: '展开/收起会话栏',
    });
    const currentTitleEl = el('span', { className: 'atri-chat-title', textContent: '正在加载…' });
    const modelChip = el('button', { type: 'button', className: 'atri-chat-chip', title: '点击展开对话设置' });
    const personaChip = el('button', { type: 'button', className: 'atri-chat-chip', title: '点击展开对话设置' });
    const toggleSettingsBtn = el('atri-button', {
      textContent: '对话设置',
      attrs: { size: 'sm' },
    });

    const topbarEl = el(
      'div',
      { className: 'atri-chat-topbar' },
      toggleSessionsBtn,
      connDot,
      currentTitleEl,
      modelChip,
      personaChip,
      el('span', { className: 'spacer' }),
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
    const messagesWrap = el('div', { className: 'atri-chat-messages-wrap' }, messagesEl, scrollBottomBtn);

    // 附件与输入区 (M7.13f)
    const pendingChipsEl = el('div', { className: 'atri-chat-pending-chips' });
    const hiddenFileUpload = el('atri-file-upload', {
      multiple: true,
      accept:
        'image/*,audio/*,video/*,.txt,.md,.json,.csv,.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.zip,.7z,.rar,.py,.js,.ts,.java,.c,.cpp,.html,.css,.xml,.yaml,.yml,.toml,.log',
      hidden: true,
    });
    const attachTriggerBtn = el('atri-button', {
      textContent: '附件',
      title: '上传图片 / 音频 / 视频 / 文档附件',
    });
    const inputTextarea = el('textarea', {
      className: 'atri-chat-textarea',
      attrs: { rows: '1', placeholder: '给 ATRI 发消息…（支持拖拽或粘贴截图/文件）', 'aria-label': '消息输入框' },
    });
    const sendStopBtn = el('atri-button', {
      textContent: '发送',
      attrs: { variant: 'primary' },
    });

    const composerEl = el('div', { className: 'atri-chat-composer' }, attachTriggerBtn, inputTextarea, sendStopBtn);
    const hintBarEl = el(
      'div',
      { className: 'atri-chat-hint-bar' },
      el('span', { textContent: 'Enter 发送 · Shift+Enter 换行 · 支持拖拽与剪贴板粘贴' }),
      el('span', { textContent: '' })
    );
    const inputAreaEl = el(
      'div',
      { className: 'atri-chat-input-area' },
      pendingChipsEl,
      hiddenFileUpload,
      composerEl,
      hintBarEl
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
    const toolsPresetBtn = el('atri-button', {
      textContent: '配置 webui 工具预设',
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
      attrs: { size: 'sm' },
    });

    const closeSettingsBtn = el('atri-button', {
      textContent: '收起',
      attrs: { size: 'sm' },
    });
    const settingsAside = el(
      'aside',
      { className: 'atri-chat-settings' },
      el('div', { className: 'atri-chat-settings-head' }, el('span', { textContent: '对话设置' }), closeSettingsBtn),
      supplierSelect,
      modelSelect,
      personaSelect,
      customPersonaInput,
      toolsPresetBtn,
      el('div', { className: 'atri-chat-settings-sep', textContent: '采样与请求参数' }),
      tempSlider,
      topPSlider,
      maxTokensNumber,
      toolChoiceSelect,
      extraJsonEditor,
      resetParamsBtn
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

    const presetDrawer = el('atri-drawer', { attrs: { title: '配置 webui 工具预设', width: '520px' } });
    const presetDefaultTags = el('atri-tags-input', {
      attrs: { label: '默认启用工具 (default)', placeholder: '输入工具名回车添加…' },
    });
    const presetDeferredTags = el('atri-tags-input', {
      attrs: { label: '按需发现工具 (deferred，非空时自动配对 tool_search)', placeholder: '输入工具名回车添加…' },
    });
    const presetQuickList = el('div', { style: 'display:flex;flex-wrap:wrap;gap:6px;' });
    const presetSaveBtn = el('atri-button', { textContent: '保存预设', attrs: { variant: 'primary' } });
    const presetCancelBtn = el('atri-button', { textContent: '取消', on: { click: () => presetDrawer.close() } });
    presetDrawer.append(
      el(
        'div',
        { style: 'display:flex;flex-direction:column;gap:12px;' },
        el('div', {
          style: 'font-size:12px;color:var(--muted);line-height:1.5;',
          textContent: '修改将同步写入 config.json 的 tool_presets.webui 并立即热重载。点击下方可用工具可快捷加入默认组：',
        }),
        presetDefaultTags,
        presetDeferredTags,
        el('div', { style: 'font-size:12px;font-weight:600;', textContent: '点击快捷切换默认工具：' }),
        presetQuickList
      ),
      el('div', { slot: 'footer', style: 'display:flex;justify-content:flex-end;gap:8px;' }, presetCancelBtn, presetSaveBtn)
    );

    rootEl.append(sessionsAside, mainColEl, settingsAside, previewDialog, presetDrawer);
    container.append(rootEl);

    // -------- 辅助状态同步 --------

    const personaDisplayLabel = () => {
      if (settings.persona === 'custom') return '自定义人设';
      if (!settings.persona || settings.persona === 'none') return '无人设';
      return settings.persona;
    };

    const updateTopbarMeta = () => {
      modelChip.textContent = `模型: ${settings.model || '未选择'}`;
      personaChip.textContent = `人设: ${personaDisplayLabel()}`;
      const cur = sessions.find((s) => s.id === currentSessionId);
      currentTitleEl.textContent =
        currentSessionId === null ? '准备就绪' : `聊天 ${currentSessionId}${cur?.title ? ` · ${cur.title}` : ''}`;
      const preset = chatInfo.webui_preset || {};
      toolsPresetBtn.textContent = preset.exists
        ? `工具预设 (${preset.name || 'webui'}): 默认 ${preset.default?.length ?? 0} / 待发现 ${preset.deferred?.length ?? 0}`
        : '配置 webui 工具预设（未创建）';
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

    messagesEl.addEventListener(
      'scroll',
      () => {
        const away = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight > 160;
        scrollBottomBtn.hidden = !away;
        if (!away) scrollBottomBtn.classList.remove('has-new');
      },
      { passive: true }
    );
    scrollBottomBtn.addEventListener('click', () => {
      messagesEl.scrollTo({ top: messagesEl.scrollHeight, behavior: 'smooth' });
    });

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

    const openAttachmentPreview = async (file) => {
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

    const createAttachmentNode = (file) => {
      if (file.kind === 'image') {
        const holder = el('div');
        const img = el('img', {
          className: 'atri-chat-attach-img',
          attrs: { alt: file.name || 'image' },
          title: `点击预览：${file.name || file.id}`,
          on: { click: () => openAttachmentPreview(file) },
        });
        holder.append(img);
        getAttachmentBlobUrl(file)
          .then((url) => {
            if (!unmounted) img.src = url;
          })
          .catch(() => {
            holder.replaceChildren(
              el('span', { style: 'font-size:12px;color:var(--muted);', textContent: `[图片已过期: ${file.name || file.id}]` })
            );
          });
        return holder;
      }

      if (file.kind === 'audio' || file.kind === 'video') {
        const media = el(file.kind, {
          className: 'atri-chat-attach-media',
          attrs: { controls: '' },
        });
        getAttachmentBlobUrl(file)
          .then((url) => {
            if (!unmounted) media.src = url;
          })
          .catch(() => {});
        return media;
      }

      const previewBtn = el('button', {
        type: 'button',
        className: 'atri-chat-act-btn',
        textContent: '预览',
        on: { click: () => openAttachmentPreview(file) },
      });
      const dlBtn = el('button', {
        type: 'button',
        className: 'atri-chat-act-btn',
        textContent: '下载',
        on: { click: () => downloadAttachment(file) },
      });
      return el(
        'div',
        { className: 'atri-chat-attach-card' },
        el('span', { textContent: `${file.name || file.id} (${formatSize(file.size)})` }),
        previewBtn,
        dlBtn
      );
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
      const bubble = el('div', { className: 'atri-chat-bubble' });

      const textNode = text ? el('div', { className: 'atri-chat-user-text', textContent: text }) : null;
      if (textNode) bubble.append(textNode);

      if (files && files.length) {
        const list = el('div', { className: 'atri-chat-attach-list' }, ...files.map(createAttachmentNode));
        bubble.append(list);
      }

      const actions = el('div', { className: 'atri-chat-actions' });
      const tsText = formatTs(ts);
      if (tsText) actions.append(el('span', { textContent: tsText }));

      if (text) {
        actions.append(
          el('button', {
            type: 'button',
            className: 'atri-chat-act-btn',
            textContent: '复制',
            on: {
              click: async () => {
                const ok = await copyText(textNode?.textContent || text);
                toast(ok ? '已复制消息' : '复制失败', { type: ok ? 'success' : 'error' });
              },
            },
          })
        );
      }

      actions.append(
        el('button', {
          type: 'button',
          className: 'atri-chat-act-btn',
          textContent: '编辑',
          title: '编辑该条消息并回退后续历史',
          on: { click: () => openInlineEditor(row, bubble, textNode) },
        })
      );

      bubble.append(actions);
      row.append(bubble);
      messagesEl.append(row);
      scrollToBottom();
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
      const hiddenChildren = Array.from(bubble.children);
      for (const ch of hiddenChildren) ch.hidden = true;

      const ta = el('textarea', { attrs: { rows: '3' } });
      ta.value = original;

      const restore = () => {
        editBox.remove();
        for (const ch of hiddenChildren) ch.hidden = false;
      };

      const submitEdit = async (resend) => {
        const nextText = ta.value.trim();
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

      const editBox = el(
        'div',
        { className: 'atri-chat-edit-box' },
        ta,
        el(
          'div',
          { className: 'atri-chat-edit-btns' },
          el('atri-button', { textContent: '取消', attrs: { size: 'sm' }, on: { click: restore } }),
          el('atri-button', { textContent: '仅回退', attrs: { size: 'sm' }, on: { click: () => submitEdit(false) } }),
          el('atri-button', {
            textContent: '保存并重发',
            attrs: { size: 'sm', variant: 'primary' },
            on: { click: () => submitEdit(true) },
          })
        )
      );
      bubble.prepend(editBox);
      ta.focus();
    };

    const appendSystemNoticeBubble = (source, text, ts = 0) => {
      removeEmptyPlaceholder();
      const { fold, body } = createFoldBlock(
        el('span', { style: 'font-weight:600;', textContent: source || '后台任务完成通知' }),
        { collapsed: true }
      );
      body.append(el('pre', { className: 'atri-chat-pre', textContent: String(text || '') }));
      const bubble = el('div', { className: 'atri-chat-bubble' }, fold);
      const tsText = formatTs(ts);
      if (tsText) bubble.append(el('div', { className: 'atri-chat-actions' }, el('span', { textContent: tsText })));
      const row = el('div', { className: 'atri-chat-row' }, createBotAvatar(false), bubble);
      messagesEl.append(row);
      scrollToBottom();
    };

    const appendAssistantNoteBubble = (text) => {
      removeEmptyPlaceholder();
      const md = el('div', { className: 'atri-chat-md' });
      renderSafeMarkdownInto(md, String(text || ''), { enableFormulas: extSettings.render_latex_formulas });
      const bubble = el('div', { className: 'atri-chat-bubble' }, md);
      const row = el('div', { className: 'atri-chat-row' }, createBotAvatar(false), bubble);
      messagesEl.append(row);
      scrollToBottom();
    };

    // -------- 助手回合流式状态机 --------

    function beginAssistantTurn(meta = {}) {
      removeEmptyPlaceholder();
      if (activeTurn?.timer) clearInterval(activeTurn.timer);

      const avatar = createBotAvatar(!meta.replay);
      const statusEl = el('div', { className: 'atri-chat-status', textContent: '生成中…' });
      const bubble = el('div', { className: 'atri-chat-bubble' }, statusEl);
      const row = el('div', { className: 'atri-chat-row' }, avatar, bubble);
      messagesEl.append(row);
      scrollToBottom(true);

      const turn = {
        row,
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
        if (tsStr) actions.append(el('span', { textContent: tsStr }));

        actions.append(
          el('button', {
            type: 'button',
            className: 'atri-chat-act-btn',
            textContent: '复制全文',
            on: {
              click: async () => {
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
            },
          })
        );

        if (turn.umIndex !== null && turn.umIndex !== undefined) {
          actions.append(
            el('button', {
              type: 'button',
              className: 'atri-chat-act-btn',
              textContent: '重试',
              title: '回退到本轮用户消息并重新生成',
              on: {
                click: async () => {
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
              },
            })
          );
        }

        turn.bubble.append(actions);
        turn.actionsEl = actions;
      }

      setGenerating(false);
      scrollToBottom();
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
            style: 'padding:16px 8px;text-align:center;font-size:12px;color:var(--muted);',
            textContent: '暂无会话，点击上方「+ 新会话」开始',
          })
        );
        updateTopbarMeta();
        return;
      }

      for (const s of sorted) {
        const isActive = s.id === currentSessionId;
        const nameRow = el(
          'div',
          { className: 'atri-chat-session-name' },
          s.running ? el('span', { className: 'atri-chat-dot is-warn', title: '生成中' }) : null,
          el('span', { textContent: `聊天 ${s.id}` })
        );
        const subRow = el('div', {
          className: 'atri-chat-session-sub',
          textContent: s.title || `${formatTokens(s.total_tokens || 0)} tokens`,
        });
        const delBtn = el('button', {
          type: 'button',
          className: 'atri-chat-session-del',
          textContent: '删除',
          title: `删除聊天 ${s.id}`,
          on: {
            click: async (ev) => {
              ev.stopPropagation();
              await removeSession(s.id);
            },
          },
        });
        const item = el(
          'div',
          {
            className: `atri-chat-session-item${isActive ? ' is-active' : ''}`,
            attrs: { role: 'button', tabindex: '0' },
            on: {
              click: () => loadSession(s.id),
              keydown: (ev) => {
                if (ev.key === 'Enter' || ev.key === ' ') {
                  ev.preventDefault();
                  loadSession(s.id);
                }
              },
            },
          },
          el('div', { className: 'atri-chat-session-info' }, nameRow, subRow),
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

    newSessionBtn.addEventListener('click', createNewSession);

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
        rootEl.classList.remove('is-settings-closed');
        return;
      }

      const extraCheck = parseExtraJson(settings.extra_json);
      if (!extraCheck.ok) {
        toast(`额外请求参数 JSON 无效：${extraCheck.error}`, { type: 'error' });
        rootEl.classList.remove('is-settings-closed');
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

    const toggleSettingsPane = () => {
      const closed = rootEl.classList.toggle('is-settings-closed');
      localStorage.setItem(HIDE_SETTINGS_KEY, closed ? '1' : '0');
    };
    toggleSettingsBtn.addEventListener('click', toggleSettingsPane);
    closeSettingsBtn.addEventListener('click', toggleSettingsPane);
    modelChip.addEventListener('click', () => rootEl.classList.remove('is-settings-closed'));
    personaChip.addEventListener('click', () => rootEl.classList.remove('is-settings-closed'));
    toggleSessionsBtn.addEventListener('click', () => rootEl.classList.toggle('is-sessions-closed'));

    // 工具预设快捷配置抽屉
    toolsPresetBtn.addEventListener('click', async () => {
      try {
        chatInfo = await ctx.api.get('/info');
      } catch (err) {
        toast(`读取预设失败：${err.message}`, { type: 'error' });
        return;
      }
      const preset = chatInfo.webui_preset || {};
      presetDefaultTags.value = [...(preset.default || [])];
      presetDeferredTags.value = [...(preset.deferred || [])];

      presetQuickList.replaceChildren();
      try {
        const toolsRes = await ctx.panelApi.get('/ext/tools/');
        const availableNames = (toolsRes?.tools || []).map((t) => t.name);
        for (const name of availableNames) {
          const btn = el('button', {
            type: 'button',
            className: 'atri-chat-act-btn',
            textContent: name,
            on: {
              click: () => {
                const cur = new Set(presetDefaultTags.tags);
                if (cur.has(name)) cur.delete(name);
                else cur.add(name);
                presetDefaultTags.value = [...cur];
              },
            },
          });
          presetQuickList.append(btn);
        }
      } catch {
        /* tools extension may be disabled */
      }
      presetDrawer.show();
    });

    presetSaveBtn.addEventListener('click', async () => {
      const defList = [...presetDefaultTags.tags];
      const deferredList = presetDeferredTags.tags.filter((t) => !defList.includes(t));
      // 自动配对 tool_search，避免违反校验规则
      if (deferredList.length > 0 && !defList.includes('tool_search')) {
        defList.push('tool_search');
      } else if (deferredList.length === 0 && defList.includes('tool_search')) {
        const idx = defList.indexOf('tool_search');
        if (idx >= 0) defList.splice(idx, 1);
      }
      try {
        await ctx.api.put('/tools', { tools: defList, deferred: deferredList });
        chatInfo = await ctx.api.get('/info');
        updateTopbarMeta();
        presetDrawer.close();
        toast(`已保存 webui 工具预设（默认 ${defList.length} 个，待发现 ${deferredList.length} 个）`, {
          type: 'success',
        });
      } catch (err) {
        toast(`保存工具预设失败：${err.message}`, { type: 'error' });
      }
    });

    // -------- 启动引导 --------

    const [infoSettled, extSettingsSettled] = await Promise.allSettled([ctx.api.get('/info'), ctx.getSettings()]);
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
