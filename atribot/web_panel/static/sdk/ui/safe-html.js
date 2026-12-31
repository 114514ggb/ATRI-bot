// 白名单 HTML 净化：用 DOMParser 在隔离文档中解析，再按标签与属性白名单重建新节点。
// 组件默认一律用 textContent；仅在富文本/Markdown 预览等确需受控 HTML 时走此处。

const DROP_ENTIRELY = new Set([
  'script', 'style', 'iframe', 'frame', 'frameset', 'object', 'embed',
  'applet', 'template', 'svg', 'math', 'meta', 'link', 'base', 'noscript',
  'form', 'input', 'textarea', 'select', 'button', 'option',
]);

const DEFAULT_TAGS = new Set([
  'a', 'b', 'strong', 'i', 'em', 'u', 's', 'del', 'ins', 'mark', 'small', 'sub', 'sup',
  'code', 'pre', 'kbd', 'samp', 'blockquote', 'p', 'br', 'hr',
  'ul', 'ol', 'li', 'dl', 'dt', 'dd',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption',
  'div', 'span', 'details', 'summary', 'img',
]);

const GLOBAL_ATTRS = new Set(['title', 'aria-label', 'role']);

const TAG_ATTRS = {
  a: new Set(['href', 'target', 'rel']),
  img: new Set(['src', 'alt', 'width', 'height', 'loading']),
  th: new Set(['colspan', 'rowspan', 'scope']),
  td: new Set(['colspan', 'rowspan']),
  ol: new Set(['start']),
  details: new Set(['open']),
  code: new Set(['data-lang']),
  pre: new Set(['data-lang']),
};

const URL_ATTRS = new Set(['href', 'src']);
const SAFE_PROTOCOLS = new Set(['http:', 'https:', 'mailto:']);

export function isSafeUrl(raw, { allowDataImage = false } = {}) {
  if (typeof raw !== 'string') return false;
  // 去掉 ASCII 控制字符与首尾空白，防止 `java\nscript:` 绕过
  const cleaned = raw.replace(/[\u0000-\u001F\u007F]+/g, '').trim();
  if (!cleaned) return false;
  if (
    cleaned.startsWith('#') ||
    cleaned.startsWith('/') && !cleaned.startsWith('//') ||
    cleaned.startsWith('./') ||
    cleaned.startsWith('../')
  ) {
    return true;
  }
  if (allowDataImage && /^data:image\/(png|jpe?g|gif|webp);base64,[a-z0-9+/=\s]+$/i.test(cleaned)) {
    return true;
  }
  try {
    const parsed = new URL(cleaned, 'https://placeholder.local');
    if (parsed.origin === 'https://placeholder.local' && !/^[a-z][a-z0-9+.-]*:/i.test(cleaned)) {
      return true;
    }
    return SAFE_PROTOCOLS.has(parsed.protocol);
  } catch {
    return false;
  }
}

function cleanNode(node, outDoc, allowedTags) {
  if (node.nodeType === Node.TEXT_NODE) {
    return outDoc.createTextNode(node.nodeValue ?? '');
  }
  if (node.nodeType !== Node.ELEMENT_NODE) {
    return null;
  }

  const tag = node.tagName.toLowerCase();
  if (DROP_ENTIRELY.has(tag)) {
    return null;
  }

  // 不在白名单但非危险容器：剥掉标签外壳，保留纯文本与合法子节点
  if (!allowedTags.has(tag)) {
    const frag = outDoc.createDocumentFragment();
    for (const child of node.childNodes) {
      const cleaned = cleanNode(child, outDoc, allowedTags);
      if (cleaned) frag.append(cleaned);
    }
    return frag;
  }

  const elem = outDoc.createElement(tag);
  const tagSpecific = TAG_ATTRS[tag];
  for (const attr of node.attributes) {
    const name = attr.name.toLowerCase();
    if (name.startsWith('on') || name === 'style' || name === 'srcdoc') continue;
    const allowed = GLOBAL_ATTRS.has(name) || tagSpecific?.has(name);
    if (!allowed) continue;
    if (URL_ATTRS.has(name)) {
      if (!isSafeUrl(attr.value, { allowDataImage: tag === 'img' && name === 'src' })) continue;
      elem.setAttribute(name, attr.value.trim());
    } else {
      elem.setAttribute(name, attr.value);
    }
  }

  if (tag === 'a') {
    if (elem.getAttribute('target') === '_blank') {
      elem.setAttribute('rel', 'noopener noreferrer');
    } else if (elem.hasAttribute('target')) {
      elem.removeAttribute('target');
    }
  }

  for (const child of node.childNodes) {
    const cleaned = cleanNode(child, outDoc, allowedTags);
    if (cleaned) elem.append(cleaned);
  }
  return elem;
}

/**
 * 将不受信任的 HTML 字符串净化为安全的 DocumentFragment（从未在当前 document 上触发脚本或资源加载）
 */
export function sanitizeToFragment(html, { extraTags = [] } = {}) {
  const frag = document.createDocumentFragment();
  if (html === null || html === undefined || html === '') return frag;
  const parsed = new DOMParser().parseFromString(String(html), 'text/html');
  const allowed = extraTags.length ? new Set([...DEFAULT_TAGS, ...extraTags.map((t) => t.toLowerCase())]) : DEFAULT_TAGS;
  for (const child of parsed.body.childNodes) {
    const cleaned = cleanNode(child, document, allowed);
    if (cleaned) frag.append(cleaned);
  }
  return frag;
}

/** 返回净化后的 HTML 字符串 */
export function sanitizeHtml(html, options) {
  const wrap = document.createElement('div');
  wrap.append(sanitizeToFragment(html, options));
  return wrap.innerHTML;
}

/** 将净化后的内容挂载到目标容器（替换原有子节点） */
export function setSafeHtml(target, html, options) {
  target.replaceChildren(sanitizeToFragment(html, options));
  return target;
}
