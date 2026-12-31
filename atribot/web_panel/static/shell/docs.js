// M8.2 同源 OpenAPI 交互式文档查看器（零外部依赖、严格遵守 CSP script-src 'self'，仅用 textContent 渲染）
import { API_BASE, auth, api } from '/static/sdk/api.js';
import { el } from '/static/sdk/ui/base.js';

const mainEl = document.getElementById('docs-main');
const filterInput = document.getElementById('docs-filter');
const titleEl = document.getElementById('docs-title');
const versionEl = document.getElementById('docs-version');

let currentSpec = null;

function renderAuthPrompt(errorMsg = '') {
  const pwdInput = el('input', {
    type: 'password',
    placeholder: '输入面板访问口令（access_token）登录查看…',
    style: 'padding:8px;border:1px solid var(--border);border-radius:var(--radius);background:var(--bg);color:var(--text);',
  });
  const errEl = el('div', { style: 'color:var(--danger);font-size:12px;', textContent: errorMsg });
  const submitBtn = el('button', { type: 'submit', className: 'docs-btn', textContent: '登录并加载 OpenAPI' });

  const form = el(
    'form',
    {
      className: 'docs-auth-box',
      on: {
        submit: async (ev) => {
          ev.preventDefault();
          submitBtn.disabled = true;
          errEl.textContent = '';
          try {
            const res = await api.post('/auth/login', { token: pwdInput.value });
            auth.save(res.token, res.expires_in);
            await loadSpec();
          } catch (err) {
            errEl.textContent = err.message || '登录失败';
            submitBtn.disabled = false;
          }
        },
      },
    },
    el('strong', { textContent: '需要登录以访问 API 文档' }),
    el('p', { className: 'docs-desc', textContent: '/api/v1/openapi.json 受会话密钥保护，请输入面板访问口令换取短期会话密钥。' }),
    pwdInput,
    submitBtn,
    errEl
  );
  mainEl.replaceChildren(form);
  pwdInput.focus();
}

function buildOperationCard(path, method, op, spec) {
  const bodyEl = el('div', { className: 'docs-op-body', hidden: true });
  let built = false;

  const populateBody = () => {
    if (built) return;
    built = true;
    if (op.description) {
      bodyEl.append(el('p', { className: 'docs-desc', textContent: op.description }));
    }

    const urlInput = el('input', { type: 'text', value: path });
    const hasBody = Boolean(op.requestBody);
    const bodyTextarea = hasBody
      ? el('textarea', { attrs: { rows: '4', placeholder: 'JSON 请求体，例如 {}' }, value: '{}' })
      : null;

    if (Array.isArray(op.parameters) && op.parameters.length) {
      const paramLines = op.parameters.map(
        (p) => `${p.name} (${p.in}${p.required ? ', required' : ''}): ${p.schema?.type || ''}`
      );
      bodyEl.append(
        el('div', { style: 'font-weight:600;font-size:12px;', textContent: '参数' }),
        el('pre', { className: 'docs-pre', textContent: paramLines.join('\n') })
      );
    }

    if (hasBody) {
      const refSchema = op.requestBody?.content?.['application/json']?.schema;
      let schemaText = JSON.stringify(refSchema || {}, null, 2);
      if (refSchema?.$ref) {
        const name = refSchema.$ref.split('/').pop();
        const target = spec.components?.schemas?.[name];
        if (target) schemaText = JSON.stringify(target, null, 2);
      }
      bodyEl.append(
        el('div', { style: 'font-weight:600;font-size:12px;', textContent: 'Request Body Schema' }),
        el('pre', { className: 'docs-pre', textContent: schemaText })
      );
    }

    const outPre = el('pre', { className: 'docs-pre', hidden: true });
    const runBtn = el('button', {
      type: 'button',
      className: 'docs-btn',
      textContent: '发送调试请求',
      on: {
        click: async () => {
          runBtn.disabled = true;
          outPre.hidden = false;
          outPre.textContent = '请求中…';
          try {
            const headers = {};
            if (auth.token) headers.Authorization = `Bearer ${auth.token}`;
            let reqBody;
            if (bodyTextarea && !['get', 'head'].includes(method)) {
              headers['Content-Type'] = 'application/json';
              reqBody = bodyTextarea.value;
            }
            const resp = await fetch(urlInput.value, {
              method: method.toUpperCase(),
              headers,
              body: reqBody,
            });
            const text = await resp.text();
            let formatted = text;
            try {
              formatted = JSON.stringify(JSON.parse(text), null, 2);
            } catch {
              /* keep raw */
            }
            outPre.textContent = `HTTP ${resp.status}\n\n${formatted}`;
          } catch (err) {
            outPre.textContent = `请求异常: ${err.message}`;
          } finally {
            runBtn.disabled = false;
          }
        },
      },
    });

    bodyEl.append(
      el('div', { style: 'font-weight:600;font-size:12px;', textContent: '在线调试 (Try it out)' }),
      el('div', { className: 'docs-try-row' }, urlInput, bodyTextarea, runBtn),
      outPre
    );
  };

  const bar = el(
    'button',
    {
      type: 'button',
      className: 'docs-op-bar',
      on: {
        click: () => {
          const nextHidden = !bodyEl.hidden;
          if (!nextHidden) populateBody();
          bodyEl.hidden = nextHidden;
        },
      },
    },
    el('span', { className: 'docs-method', attrs: { 'data-m': method }, textContent: method }),
    el('span', { className: 'docs-path', textContent: path }),
    el('span', { className: 'docs-summary', textContent: op.summary || '' })
  );

  return el('div', { className: 'docs-op' }, bar, bodyEl);
}

function renderSpec(spec, keyword = '') {
  const kw = keyword.trim().toLowerCase();
  const tagDescriptions = new Map();
  for (const t of spec.tags || []) {
    tagDescriptions.set(t.name, t.description || '');
  }

  const grouped = new Map();
  const paths = Object.keys(spec.paths || {}).sort();
  for (const path of paths) {
    const item = spec.paths[path] || {};
    for (const method of ['get', 'post', 'put', 'patch', 'delete']) {
      const op = item[method];
      if (!op) continue;
      const tag = (op.tags && op.tags[0]) || 'core';
      const hay = `${tag} ${method} ${path} ${op.summary || ''} ${op.description || ''}`.toLowerCase();
      if (kw && !hay.includes(kw)) continue;
      if (!grouped.has(tag)) grouped.set(tag, []);
      grouped.get(tag).push({ path, method, op });
    }
  }

  const nodes = [];
  if (spec.info?.description) {
    nodes.push(el('p', { className: 'docs-desc', textContent: spec.info.description }));
  }

  const rawJsonLink = el('button', {
    type: 'button',
    className: 'docs-btn',
    style: 'align-self:flex-start;',
    textContent: '导出 openapi.json',
    on: {
      click: () => {
        const blob = new Blob([JSON.stringify(spec, null, 2)], { type: 'application/json' });
        const url = URL.createObjectURL(blob);
        const a = el('a', { href: url, attrs: { download: 'atri-panel-openapi.json' } });
        document.body.append(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
      },
    },
  });
  nodes.push(rawJsonLink);

  for (const [tag, ops] of grouped.entries()) {
    const groupEl = el(
      'section',
      { className: 'docs-group' },
      el(
        'div',
        { className: 'docs-group-head' },
        el('span', { textContent: tag }),
        el('span', { className: 'docs-group-sub', textContent: tagDescriptions.get(tag) || '' })
      ),
      ...ops.map(({ path, method, op }) => buildOperationCard(path, method, op, spec))
    );
    nodes.push(groupEl);
  }

  if (grouped.size === 0) {
    nodes.push(el('p', { className: 'docs-desc', textContent: '没有匹配的 API 接口。' }));
  }

  mainEl.replaceChildren(...nodes);
}

async function loadSpec() {
  if (!auth.token) {
    renderAuthPrompt();
    return;
  }
  try {
    const resp = await fetch(`${API_BASE}/openapi.json`, {
      headers: { Authorization: `Bearer ${auth.token}` },
    });
    if (resp.status === 401) {
      auth.clear();
      renderAuthPrompt('会话已过期，请重新登录');
      return;
    }
    if (!resp.ok) {
      const payload = await resp.json().catch(() => null);
      throw new Error(payload?.error?.message || `HTTP ${resp.status}`);
    }
    currentSpec = await resp.json();
    titleEl.textContent = currentSpec.info?.title || 'ATRI Admin Panel API';
    versionEl.textContent = currentSpec.info?.version || '1.0.0';
    renderSpec(currentSpec, filterInput.value);
  } catch (err) {
    renderAuthPrompt(err.message);
  }
}

filterInput.addEventListener('input', () => {
  if (currentSpec) renderSpec(currentSpec, filterInput.value);
});

loadSpec();
