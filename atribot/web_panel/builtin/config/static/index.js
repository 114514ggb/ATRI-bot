// 系统配置页：按分节使用 atri-form / 专用结构化编辑器渲染配置，支持保存热重载与 .bak 回滚
// 平台连接、模型选择、对话与上下文等均使用结构化可视化控件，不再要求用户直接编辑 JSON。
import { api, ui } from '/static/sdk/index.js';

const { el, toast, confirm, prompt, deepClone, getPath, setPath } = ui;

function ensureStylesheet(ctx) {
  const id = 'atri-ext-config-style';
  if (document.getElementById(id)) return;
  const ver = encodeURIComponent(ctx?.assetVersion || ctx?.version || '1.0.0');
  const link = document.createElement('link');
  link.id = id;
  link.rel = 'stylesheet';
  link.href = `/static/ext/config/${ver}/style.css`;
  document.head.append(link);
}

const PLATFORM_CONN_OPTIONS = [
  { value: 'WebSocket_client', label: 'WebSocket 客户端（主动连接 NapCat）' },
  { value: 'WebSocket_server', label: 'WebSocket 服务端（等待 NapCat 连接）' },
  { value: 'http', label: 'HTTP 回调' },
  { value: 'qqbot', label: 'QQ 官方机器人（网关）' },
];

const PLATFORM_ADAPTER_OPTIONS = [
  { value: 'onebot', label: 'onebot（OneBot v11）' },
  { value: 'luckylillia', label: 'luckylillia' },
  { value: 'snowluma', label: 'snowluma' },
  { value: 'qqbot', label: 'qqbot（QQ 官方机器人）' },
];

const PLATFORM_ITEM_FIELDS = [
  { key: 'adapter', label: '适配器类型', type: 'select', options: PLATFORM_ADAPTER_OPTIONS, default: 'onebot', desc: '对应平台协议适配器' },
  { key: 'connection_type', label: '连接方式', type: 'select', options: PLATFORM_CONN_OPTIONS, default: 'WebSocket_client', desc: '决定该平台实例如何与协议端通信' },
  { key: 'access_token', label: '访问令牌', type: 'password', desc: '需与协议端配置一致；保存后回显为 __KEEP__ 占位符', conn: ['WebSocket_client', 'WebSocket_server', 'http'] },
  { key: 'enabled', label: '启用该平台', type: 'toggle', default: true, desc: '关闭后该平台实例不会启动' },
  { key: 'source_name', label: '来源标识', type: 'text', optional: true, desc: '留空则取平台条目的 key' },
  { key: 'url', label: '连接地址', type: 'text', desc: 'WebSocket_client：协议端 WS 地址（如 127.0.0.1:8080）；http：回调目标地址', conn: ['WebSocket_client', 'http'] },
  { key: 'ws_path', label: 'WebSocket 路径', type: 'text', optional: true, desc: '留空使用适配器默认路径', conn: ['WebSocket_client'] },
  { key: 'host', label: '监听地址', type: 'text', desc: 'WebSocket_server / http 模式的监听地址', conn: ['WebSocket_server', 'http'] },
  { key: 'port', label: '监听端口', type: 'number', default: 8080, desc: 'WebSocket_server / http 模式的监听端口', conn: ['WebSocket_server', 'http'] },
  { key: 'app_id', label: 'AppID', type: 'text', desc: 'QQ 开放平台机器人 AppID', conn: ['qqbot'] },
  { key: 'app_secret', label: 'AppSecret', type: 'password', desc: 'QQ 开放平台机器人 AppSecret；保存后回显为 __KEEP__ 占位符', conn: ['qqbot'] },
  { key: 'sandbox', label: '沙箱环境', type: 'toggle', default: false, desc: '开启后连接 sandbox.api.sgroup.qq.com', conn: ['qqbot'] },
  { key: 'text_chunk_size', label: '文本分片长度', type: 'number', default: 1500, desc: '单条文本最大字符数，超出自动分片', conn: ['qqbot'] },
  { key: 'max_passive_replies', label: '被动回复次数上限', type: 'number', default: 5, desc: '同一条入站消息最多被动回复次数（官方上限 5）', conn: ['qqbot'] },
  { key: 'allow_proactive', label: '允许主动消息', type: 'toggle', default: false, desc: '无被动回复目标时是否发送主动消息（受官方配额限制）', conn: ['qqbot'] },
];

/* 聊天请求参数（model.chat_parameter）常见键的说明与控件类型；未知键按自由键值对编辑 */
const CHAT_PARAM_DEFS = {
  temperature: { label: '采样温度', type: 'num', min: 0, max: 2, step: 0.05, desc: '值越低输出越稳定' },
  top_p: { label: 'Top P', type: 'num', min: 0, max: 1, step: 0.05 },
  max_tokens: { label: '最大 Token', type: 'num', min: 1, step: 256 },
  stream: { label: '流式输出', type: 'bool', desc: 'true 时走流式接口' },
  tool_choice: { label: '工具选择', type: 'select', options: ['auto', 'none', 'required'], optional: true },
  thinking_level: { label: '思考等级', type: 'select', options: ['minimal', 'low', 'medium', 'high'], optional: true },
  reasoning_effort: { label: '推理力度', type: 'select', options: ['minimal', 'low', 'medium', 'high'], optional: true },
  frequency_penalty: { label: '频率惩罚', type: 'num', min: -2, max: 2, step: 0.1 },
  presence_penalty: { label: '存在惩罚', type: 'num', min: -2, max: 2, step: 0.1 },
  response_format: { label: '响应格式', type: 'json', optional: true, desc: '如 {"type": "json_object"}' },
  stop: { label: '停止序列', type: 'json', optional: true, desc: '如 ["\\n\\n用户："]' },
};

const CHAT_PARAM_TYPES = [
  { value: 'str', label: '文本' },
  { value: 'num', label: '数字' },
  { value: 'bool', label: '开关' },
  { value: 'json', label: 'JSON' },
];

function normalizeSchemaType(prop) {
  if (!prop || typeof prop !== 'object') return 'string';
  let t = prop.type;
  if (Array.isArray(t)) t = t.find((x) => x !== 'null') || 'string';
  if (!t) {
    if (Array.isArray(prop.enum)) return 'string';
    if (prop.properties) return 'object';
    if (prop.items) return 'array';
    return 'string';
  }
  return t;
}

function isJsonProp(prop) {
  if (!prop || typeof prop !== 'object') return false;
  if (prop['x-widget'] === 'json') return true;
  const type = normalizeSchemaType(prop);
  if (type === 'object' && !prop.properties) return true;
  return false;
}

/** 递归剥离自由形态 JSON 字段，只保留结构化表单可渲染的字段 */
function stripJsonProperties(schema) {
  if (!schema || typeof schema !== 'object') return schema;
  if (Array.isArray(schema)) return schema.map(stripJsonProperties);
  const out = { ...schema };
  if (out.properties && typeof out.properties === 'object') {
    const props = {};
    for (const [key, prop] of Object.entries(out.properties)) {
      if (isJsonProp(prop)) continue;
      props[key] = stripJsonProperties(prop);
    }
    out.properties = props;
  }
  if (out.items && typeof out.items === 'object') out.items = stripJsonProperties(out.items);
  return out;
}

function schemaPropFor(sec, relPath) {
  let cur = sec?.schema;
  for (const part of String(relPath || '').split('.')) {
    if (!cur || typeof cur !== 'object') return null;
    cur = cur.properties?.[part];
    if (!cur) return null;
  }
  return cur || null;
}

function inferValueType(v) {
  if (typeof v === 'boolean') return 'bool';
  if (typeof v === 'number') return 'num';
  if (v !== null && typeof v === 'object') return 'json';
  return 'str';
}

function valueForType(type, old) {
  if (type === 'bool') return typeof old === 'boolean' ? old : false;
  if (type === 'num') return typeof old === 'number' ? old : null;
  if (type === 'json') return old !== undefined && old !== null && typeof old === 'object' ? old : undefined;
  if (type === 'select') return old === undefined || old === null ? '' : String(old);
  return old === undefined || old === null ? '' : String(old);
}

export default {
  async mount(container, ctx) {
    ensureStylesheet(ctx);

    let sections = [];
    let activeSectionId = '';
    let fullData = {};
    let baselineData = {};
    let baselineRawText = '';
    let configMeta = { path: '', masked: false, has_backup: false, valid: true };
    let suppliers = [];
    let personas = [];
    const formsBySection = new Map();

    const pathHint = el('span', { style: 'font-size:12px;color:var(--muted);' });
    const dirtyBadge = el('span', {
      className: 'ext-badge',
      attrs: { 'data-status': 'unavailable' },
      hidden: true,
      textContent: '有未保存更改',
    });

    const reloadBtn = el('atri-button', { textContent: '重新读取', attrs: { size: 'sm' } });
    const rollbackBtn = el('atri-button', {
      textContent: '回滚 .bak',
      attrs: { size: 'sm' },
      disabled: true,
    });
    const resetBtn = el('atri-button', {
      textContent: '还原更改',
      attrs: { size: 'sm' },
      disabled: true,
    });
    const saveBtn = el('atri-button', {
      textContent: '保存配置 (Ctrl+S)',
      attrs: { size: 'sm', variant: 'primary' },
      disabled: true,
    });

    const sectionListEl = el('div', { style: 'display:flex;flex-direction:column;gap:4px;' });
    const sectionHeaderTitle = el('div', { style: 'font-weight:600;font-size:15px;' });
    const sectionHeaderDesc = el('div', { style: 'font-size:12px;color:var(--muted);margin-top:2px;' });
    const formMount = el('div', { style: 'margin-top:var(--space);' });

    const repairEditor = el('atri-json-editor', {
      attrs: { rows: 28, label: 'config.json 当前无法解析，请修复 JSON 语法后保存（__KEEP__ 哨兵保存时自动还原真实密钥）' },
    });
    const repairPane = el(
      'atri-card',
      { attrs: { title: '配置文件修复' }, hidden: true },
      repairEditor,
    );

    const formPane = el(
      'div',
      {
        style: 'display:grid;grid-template-columns:220px minmax(0, 1fr);gap:var(--space);align-items:start;',
      },
      el('atri-card', { attrs: { title: '配置分组' } }, sectionListEl),
      el('atri-card', {}, el('div', {}, sectionHeaderTitle, sectionHeaderDesc), formMount),
    );

    const isRepairMode = () => !configMeta.valid;

    const extractSectionValue = (sec, sourceObj) => {
      if (sec.mode === 'root_fields') {
        const sub = {};
        for (const key of Object.keys(sec.schema?.properties || {})) {
          if (sourceObj[key] !== undefined) sub[key] = deepClone(sourceObj[key]);
        }
        return sub;
      }
      const raw = sourceObj[sec.id];
      return raw && typeof raw === 'object' && !Array.isArray(raw) ? deepClone(raw) : {};
    };

    const mergeSectionValueIntoFull = (sec, secVal) => {
      if (!secVal || typeof secVal !== 'object') return;
      if (sec.mode === 'root_fields') {
        for (const key of Object.keys(sec.schema?.properties || {})) {
          if (secVal[key] === undefined) delete fullData[key];
          else fullData[key] = deepClone(secVal[key]);
        }
      } else {
        fullData[sec.id] = deepClone(secVal);
      }
    };

    const computeDirty = () => {
      if (isRepairMode()) {
        if (!repairEditor.isValidJson) return true;
        return repairEditor.value !== baselineRawText;
      }
      return JSON.stringify(fullData) !== JSON.stringify(baselineData);
    };

    const updateToolbarState = () => {
      const isDirty = computeDirty();
      dirtyBadge.hidden = !isDirty;
      resetBtn.disabled = !isDirty;
      saveBtn.disabled = !isDirty || (isRepairMode() && !repairEditor.isValidJson);
      rollbackBtn.disabled = !configMeta.has_backup;
      pathHint.textContent = `${configMeta.path || 'config.json'}${configMeta.masked ? ' · 密钥已打码保护' : ''}`;
      renderSectionNav();
    };

    const isSectionDirty = (sec) => {
      if (isRepairMode()) return false;
      const cur = extractSectionValue(sec, fullData);
      const base = extractSectionValue(sec, baselineData);
      return JSON.stringify(cur) !== JSON.stringify(base);
    };

    const renderSectionNav = () => {
      sectionListEl.replaceChildren();
      for (const sec of sections) {
        const active = sec.id === activeSectionId;
        const secDirty = isSectionDirty(sec);
        const btn = el(
          'button',
          {
            type: 'button',
            style: `display:flex;align-items:center;justify-content:space-between;gap:6px;text-align:left;padding:8px 10px;border-radius:var(--radius);border:1px solid ${
              active ? 'var(--primary)' : 'var(--border)'
            };background:${active ? 'var(--surface-2)' : 'var(--surface)'};color:var(--text);cursor:pointer;font:inherit;`,
            on: { click: () => selectSection(sec.id) },
          },
          el('span', { style: active ? 'font-weight:600;' : '', textContent: sec.title }),
          secDirty
            ? el('span', {
                className: 'ext-badge',
                attrs: { 'data-status': 'unavailable' },
                textContent: '已改',
              })
            : el('span'),
        );
        sectionListEl.append(btn);
      }
    };

    // ---------------- 通用字段与弹窗助手 ----------------

    const setValueAt = (path, value) => {
      setPath(fullData, path, value);
      updateToolbarState();
    };

    const fieldWrap = (label, hint, control, { span = false, optional = false, required = false } = {}) =>
      el(
        'div',
        { className: `cfg-field${span ? ' cfg-span-2' : ''}` },
        el(
          'div',
          { className: 'cfg-label' },
          el('span', { textContent: label }),
          optional ? el('span', { className: 'cfg-optional', textContent: '（可选）' }) : null,
          required ? el('span', { className: 'cfg-required', textContent: '*' }) : null,
        ),
        control,
        hint ? el('div', { className: 'cfg-hint', textContent: hint }) : null,
      );

    const createSchemaField = (prop, value, onValue, { label, hint, span = false, optional = false } = {}) => {
      const schema = prop || {};
      const type = normalizeSchemaType(schema);
      const widget = schema['x-widget'] || '';
      const title = label ?? schema.title ?? '';
      const description = hint ?? schema.description ?? '';
      const isOptional = optional !== undefined
        ? Boolean(optional)
        : (schema.default === undefined && !schema.required);

      let control;
      if (Array.isArray(schema.enum)) {
        const values = schema.enum;
        const labels = schema.enumNames ?? schema['x-enum-labels'] ?? [];
        const options = values.map((v, i) => ({
          value: String(v),
          label: labels[i] !== undefined ? String(labels[i]) : String(v),
        }));
        control = el('atri-select', {
          options,
          value: value === undefined || value === null ? '' : String(value),
          attrs: { placeholder: schema.default === undefined ? '请选择' : '' },
        });
        control.addEventListener('change', (ev) => {
          if (ev.target !== control) return;
          onValue(control.value === '' ? undefined : control.value);
        });
      } else if (type === 'boolean') {
        control = el('atri-switch', { checked: Boolean(value) });
        control.addEventListener('change', (ev) => {
          if (ev.target !== control) return;
          onValue(Boolean(ev.detail?.checked ?? control.checked));
        });
      } else if (type === 'number' || type === 'integer') {
        control = el('atri-number', {
          value: typeof value === 'number' ? value : null,
          attrs: {
            ...(typeof schema.minimum === 'number' ? { min: schema.minimum } : {}),
            ...(typeof schema.maximum === 'number' ? { max: schema.maximum } : {}),
            ...(type === 'integer' ? { step: schema.multipleOf ?? 1 } : {}),
            ...(typeof schema.multipleOf === 'number' ? { step: schema.multipleOf } : {}),
            placeholder: isOptional ? '（可选）' : '',
          },
        });
        const handler = () => onValue(control.value === null || control.value === undefined ? null : control.value);
        control.addEventListener('input', (ev) => {
          if (ev.target !== control) return;
          handler();
        });
        control.addEventListener('change', (ev) => {
          if (ev.target !== control) return;
          handler();
        });
      } else if (type === 'array' || (widget === 'tags' && Array.isArray(value))) {
        const itemType = normalizeSchemaType(schema.items ?? { type: 'string' });
        if (itemType === 'string' || widget === 'tags') {
          control = el('atri-tags-input', {
            value: Array.isArray(value) ? value.map(String) : [],
            attrs: { placeholder: '输入后回车添加' },
          });
          control.addEventListener('change', (ev) => {
            if (ev.target !== control) return;
            onValue(Array.isArray(control.value) ? [...control.value] : []);
          });
        } else if (itemType === 'number' || itemType === 'integer') {
          const items = Array.isArray(value) ? value : [];
          control = el('atri-tags-input', {
            value: items.map(String),
            attrs: { placeholder: '输入数字后回车添加' },
          });
          control.addEventListener('change', (ev) => {
            if (ev.target !== control) return;
            const list = Array.isArray(control.value) ? control.value : [];
            const nums = list
              .map((item) => Number(String(item ?? '').trim()))
              .filter((n) => Number.isFinite(n));
            onValue(nums);
          });
        } else {
          control = el('atri-input', {
            value: value === undefined || value === null ? '' : String(value),
            attrs: { placeholder: '数组值' },
          });
        }
      } else if (schema.format === 'textarea' || widget === 'textarea') {
        control = el('atri-textarea', {
          value: value ?? '',
          attrs: { rows: schema['x-rows'] || 3, placeholder: isOptional ? '（可选）' : '' },
        });
        const handler = () => onValue(control.value ?? '');
        control.addEventListener('input', (ev) => {
          if (ev.target !== control) return;
          handler();
        });
        control.addEventListener('change', (ev) => {
          if (ev.target !== control) return;
          handler();
        });
      } else {
        const inputType = schema.format === 'password' || widget === 'password' ? 'password' : 'text';
        control = el('atri-input', {
          value: value ?? '',
          attrs: { type: inputType, placeholder: isOptional ? '（可选）' : '' },
        });
        const handler = () => onValue(control.value ?? '');
        control.addEventListener('input', (ev) => {
          if (ev.target !== control) return;
          handler();
        });
        control.addEventListener('change', (ev) => {
          if (ev.target !== control) return;
          handler();
        });
      }
      return fieldWrap(title, description, control, { span, optional: isOptional });
    };

    const createFieldAt = (sec, relPath, opts = {}) => {
      const prop = schemaPropFor(sec, relPath) || {};
      const fullPath = sec.mode === 'root_fields' ? relPath : `${sec.id}.${relPath}`;
      return createSchemaField(prop, getPath(fullData, fullPath), (v) => setValueAt(fullPath, v), {
        label: opts.label ?? prop.title ?? relPath,
        hint: opts.hint ?? prop.description ?? '',
        span: opts.span ?? false,
        optional: opts.optional,
      });
    };

    const createTagsField = (sec, relPath, { numeric = false, span = true, optional = false } = {}) => {
      const prop = schemaPropFor(sec, relPath) || {};
      const fullPath = sec.mode === 'root_fields' ? relPath : `${sec.id}.${relPath}`;
      const raw = getPath(fullData, fullPath);
      const control = el('atri-tags-input', {
        value: Array.isArray(raw) ? raw.map(String) : [],
        attrs: { placeholder: '输入后回车添加' },
      });
      control.addEventListener('change', (ev) => {
        if (ev.target !== control) return;
        const list = Array.isArray(control.value) ? control.value : [];
        const values = [];
        for (const item of list) {
          const text = String(item ?? '').trim();
          if (!text) continue;
          values.push(numeric && /^-?\d+$/.test(text) ? Number(text) : text);
        }
        setValueAt(fullPath, values);
      });
      return fieldWrap(prop.title || relPath, prop.description || '', control, { span, optional });
    };

    const openModelPicker = async ({ title = '选择模型', current = {}, allowClear = true } = {}) => {
      if (!suppliers.length) {
        try {
          const resp = await api.get('/ext/supplier/');
          suppliers = Array.isArray(resp?.suppliers) ? resp.suppliers : [];
        } catch {
          // 保持空列表，弹窗中给出提示
        }
      }
      return new Promise((resolve) => {
        let settled = false;
        const finish = (value) => {
          if (settled) return;
          settled = true;
          dlg.close();
          resolve(value);
          setTimeout(() => dlg.remove(), 260);
        };

        const modelsOf = (sup) => (sup?.models && typeof sup.models === 'object' ? sup.models : {});
        const modelNamesOf = (sup) => Object.keys(modelsOf(sup));
        const norm = (text) => String(text ?? '').trim().toLowerCase();
        const matchesSupplierName = (sup, q) => !q || norm(sup?.name).includes(q);
        const matchingModelNames = (sup, q) => {
          const names = modelNamesOf(sup);
          if (matchesSupplierName(sup, q)) return names;
          const supName = norm(sup?.name);
          return names.filter((model) => norm(model).includes(q) || `${supName}/${norm(model)}`.includes(q));
        };

        const searchInput = el('atri-input', { attrs: { placeholder: '搜索供应商或模型…' } });
        const supplierListEl = el('div', { className: 'cfg-picker-suppliers' });
        const modelListEl = el('div', { className: 'cfg-picker-models' });
        const modelHeadEl = el('div', { className: 'cfg-picker-pane-title cfg-picker-model-head' });
        const currentSupplier = String(current?.supplier || '');
        let selectedSupplier = suppliers.some((sup) => String(sup?.name || '') === currentSupplier) ? currentSupplier : '';

        const renderModels = (q) => {
          modelListEl.replaceChildren();
          const sup = suppliers.find((item) => String(item?.name || '') === selectedSupplier);
          if (!sup) {
            modelHeadEl.replaceChildren(el('span', { className: 'cfg-picker-pane-title-text', textContent: '模型' }));
            modelListEl.append(
              el('div', {
                className: 'cfg-picker-empty',
                textContent: suppliers.length
                  ? '请选择左侧供应商查看模型'
                  : '还没有模型配置，请先到「模型供应商」页面添加供应商和模型。',
              }),
            );
            return;
          }
          const name = String(sup?.name || '');
          const modelsObj = modelsOf(sup);
          const visibleModels = matchingModelNames(sup, q);
          modelHeadEl.replaceChildren(
            el('strong', { textContent: name || '(未命名供应商)' }),
            el('span', {
              className: 'cfg-muted',
              textContent: `${visibleModels.length} 个模型${q && !matchesSupplierName(sup, q) ? ' · 匹配搜索' : ''}`,
            }),
          );
          if (!visibleModels.length) {
            modelListEl.append(
              el('div', {
                className: 'cfg-picker-empty',
                textContent: modelNamesOf(sup).length ? '该供应商下没有匹配的模型' : '该供应商尚未配置模型',
              }),
            );
            return;
          }
          for (const modelName of visibleModels) {
            const caps = modelsObj[modelName] && typeof modelsObj[modelName] === 'object' ? modelsObj[modelName] : {};
            const isCurrent = current?.supplier === name && current?.model_name === modelName;
            const capTags = [];
            if (caps.visual_sense) capTags.push(el('span', { className: 'cfg-cap', textContent: '视觉' }));
            if (caps.audio_sense) capTags.push(el('span', { className: 'cfg-cap', textContent: '音频' }));
            if (caps.video_sense) capTags.push(el('span', { className: 'cfg-cap', textContent: '视频' }));
            if (caps.document_sense) capTags.push(el('span', { className: 'cfg-cap', textContent: '文档' }));
            if (isCurrent) capTags.push(el('span', { className: 'cfg-cap cfg-cap-current', textContent: '当前' }));
            modelListEl.append(
              el(
                'button',
                {
                  type: 'button',
                  className: `cfg-picker-row${isCurrent ? ' is-current' : ''}`,
                  on: { click: () => finish({ supplier: name, model_name: modelName }) },
                },
                el('span', { className: 'cfg-picker-model', textContent: modelName }),
                el('span', { className: 'cfg-picker-caps' }, ...capTags),
              ),
            );
          }
        };

        const renderAll = () => {
          const q = norm(searchInput.value);
          const visibleSuppliers = suppliers.filter((sup) => {
            if (!q) return true;
            return matchesSupplierName(sup, q) || matchingModelNames(sup, q).length > 0;
          });
          supplierListEl.replaceChildren();
          if (!visibleSuppliers.length) {
            selectedSupplier = '';
            supplierListEl.append(
              el('div', {
                className: 'cfg-picker-empty',
                textContent: suppliers.length ? '没有匹配的供应商或模型' : '暂无供应商',
              }),
            );
            renderModels(q);
            return;
          }
          const visibleNames = visibleSuppliers.map((sup) => String(sup?.name || ''));
          if (!visibleNames.includes(selectedSupplier)) {
            const nameMatch = q ? visibleSuppliers.find((sup) => matchesSupplierName(sup, q)) : null;
            selectedSupplier = String((nameMatch || visibleSuppliers[0])?.name || '');
          }
          for (const sup of visibleSuppliers) {
            const name = String(sup?.name || '');
            const active = name === selectedSupplier;
            const count = matchingModelNames(sup, q).length;
            const isCurrentSupplier = current?.supplier === name;
            supplierListEl.append(
              el(
                'button',
                {
                  type: 'button',
                  className: `cfg-picker-supplier${active ? ' is-active' : ''}`,
                  attrs: { title: sup?.base_url || name },
                  on: {
                    click: () => {
                      selectedSupplier = name;
                      renderAll();
                    },
                  },
                },
                el(
                  'span',
                  { className: 'cfg-picker-supplier-name' },
                  el('span', { textContent: name || '(未命名供应商)' }),
                  isCurrentSupplier ? el('span', { className: 'cfg-cap cfg-cap-current', textContent: '当前' }) : null,
                ),
                el('span', { className: 'cfg-picker-supplier-count', textContent: String(count) }),
              ),
            );
          }
          renderModels(q);
        };

        searchInput.addEventListener('input', renderAll);
        searchInput.addEventListener('change', renderAll);

        const body = el(
          'div',
          { className: 'cfg-picker-body cfg-picker-split' },
          searchInput,
          el(
            'div',
            { className: 'cfg-picker-columns' },
            el(
              'div',
              { className: 'cfg-picker-pane cfg-picker-pane-suppliers' },
              el(
                'div',
                { className: 'cfg-picker-pane-title' },
                el('span', { className: 'cfg-picker-pane-title-text', textContent: '供应商' }),
                el('span', { className: 'cfg-muted', textContent: '先选供应商' }),
              ),
              supplierListEl,
            ),
            el(
              'div',
              { className: 'cfg-picker-pane cfg-picker-pane-models' },
              modelHeadEl,
              modelListEl,
            ),
          ),
        );
        const footer = el(
          'div',
          { slot: 'footer', className: 'cfg-picker-footer' },
          allowClear
            ? el('atri-button', {
                textContent: '清空选择',
                attrs: { size: 'sm', variant: 'ghost' },
                on: { click: () => finish({ supplier: '', model_name: '' }) },
              })
            : null,
          el('atri-button', { textContent: '取消', attrs: { size: 'sm' }, on: { click: () => finish(null) } }),
        );
        const dlg = el(
          'atri-dialog',
          {
            attrs: { title, width: '680px' },
            on: {
              close: () => {
                if (!settled) {
                  settled = true;
                  resolve(null);
                }
              },
            },
          },
          body,
          footer,
        );
        document.body.append(dlg);
        renderAll();
        dlg.show();
        queueMicrotask(() => searchInput.focus());
      });
    };

    const openPersonaPicker = async ({ title = '选择默认人设', current = 'none' } = {}) => {
      let items = personas;
      try {
        const resp = await api.get('/ext/personas/');
        if (Array.isArray(resp?.items)) {
          personas = resp.items;
          items = personas;
        }
      } catch {
        // 使用已缓存的列表
      }
      return new Promise((resolve) => {
        let settled = false;
        const finish = (value) => {
          if (settled) return;
          settled = true;
          dlg.close();
          resolve(value);
          setTimeout(() => dlg.remove(), 260);
        };
        const searchInput = el('atri-input', { attrs: { placeholder: '搜索人设名称…' } });
        const listEl = el('div', { className: 'cfg-picker-list' });
        const renderList = () => {
          const q = String(searchInput.value || '').trim().toLowerCase();
          listEl.replaceChildren();
          const all = [
            { key: 'none', desc: '不使用人设' },
            ...items.map((p) => ({ key: p.key, desc: p.size ? `${Math.max(1, Math.round(Number(p.size) / 1024))} KB` : '' })),
          ];
          const filtered = all.filter((item) => !q || String(item.key).toLowerCase().includes(q));
          if (!filtered.length) {
            listEl.append(el('div', { className: 'cfg-picker-empty', textContent: '没有匹配的人设' }));
            return;
          }
          for (const item of filtered) {
            const isCurrent = String(current || 'none') === item.key;
            listEl.append(
              el(
                'button',
                {
                  type: 'button',
                  className: `cfg-picker-row${isCurrent ? ' is-current' : ''}`,
                  on: { click: () => finish(item.key) },
                },
                el('span', { className: 'cfg-picker-model', textContent: item.key }),
                el(
                  'span',
                  { className: 'cfg-picker-caps' },
                  item.key === 'none' ? el('span', { className: 'cfg-cap', textContent: '无人设' }) : null,
                  item.desc ? el('span', { className: 'cfg-cap', textContent: item.desc }) : null,
                  isCurrent ? el('span', { className: 'cfg-cap cfg-cap-current', textContent: '当前' }) : null,
                ),
              ),
            );
          }
        };
        searchInput.addEventListener('input', renderList);
        searchInput.addEventListener('change', renderList);
        const body = el('div', { className: 'cfg-picker-body' }, searchInput, listEl);
        const footer = el(
          'div',
          { slot: 'footer', className: 'cfg-picker-footer' },
          el('atri-button', { textContent: '取消', attrs: { size: 'sm' }, on: { click: () => finish(null) } }),
        );
        const dlg = el(
          'atri-dialog',
          {
            attrs: { title, width: '480px' },
            on: {
              close: () => {
                if (!settled) {
                  settled = true;
                  resolve(null);
                }
              },
            },
          },
          body,
          footer,
        );
        document.body.append(dlg);
        renderList();
        dlg.show();
      });
    };

    // ---------------- 各分节专用渲染 ----------------

    const renderBasicSection = (sec) => {
      const grid = el('div', { className: 'cfg-fields' });
      grid.append(createFieldAt(sec, 'root_user_id', { span: false, optional: false }));
      grid.append(
        createTagsField(sec, 'group_white_list', { numeric: true }),
        createTagsField(sec, 'group_initiative_chat_white_list', { numeric: true }),
        createTagsField(sec, 'group_information_extraction', { numeric: true }),
        createTagsField(sec, 'private_chat_white_list', { numeric: true }),
        createTagsField(sec, 'initiative_chat_keyword_trigger', { numeric: false, optional: true }),
      );
      return grid;
    };

    const patchPlatform = (key, patch, { rerender = false } = {}) => {
      if (!fullData.platforms || typeof fullData.platforms !== 'object' || Array.isArray(fullData.platforms)) {
        fullData.platforms = {};
      }
      const current = fullData.platforms[key] && typeof fullData.platforms[key] === 'object' ? fullData.platforms[key] : {};
      const next = { ...current };
      for (const [field, value] of Object.entries(patch)) {
        if (value === undefined) delete next[field];
        else next[field] = value;
      }
      fullData.platforms[key] = next;
      if (rerender) selectSection(activeSectionId);
      else updateToolbarState();
    };

    const renderPlatformCard = (key, conf) => {
      const conn = conf.connection_type || 'WebSocket_client';
      const fields = PLATFORM_ITEM_FIELDS.filter((f) => !f.conn || f.conn.includes(conn));
      const grid = el('div', { className: 'cfg-fields' });
      for (const f of fields) {
        const fallback = f.default !== undefined ? f.default : f.type === 'toggle' ? false : '';
        const value = conf[f.key] !== undefined ? conf[f.key] : fallback;
        let control;
        if (f.type === 'select') {
          control = el('atri-select', {
            options: f.options,
            value: String(value ?? ''),
          });
          control.addEventListener('change', (ev) => {
            if (ev.target !== control) return;
            const next = control.value;
            if (f.key === 'connection_type') {
              const adapter = next === 'qqbot' ? 'qqbot' : conf.adapter === 'qqbot' ? 'onebot' : (conf.adapter || 'onebot');
              patchPlatform(key, { connection_type: next, adapter }, { rerender: true });
            } else if (f.key === 'adapter') {
              const nextConn =
                next === 'qqbot'
                  ? 'qqbot'
                  : conf.connection_type === 'qqbot'
                    ? 'WebSocket_client'
                    : (conf.connection_type || 'WebSocket_client');
              patchPlatform(key, { adapter: next, connection_type: nextConn }, { rerender: true });
            }
          });
        } else if (f.type === 'toggle') {
          control = el('atri-switch', { checked: Boolean(value) });
          control.addEventListener('change', (ev) => {
            if (ev.target !== control) return;
            patchPlatform(key, { [f.key]: Boolean(ev.detail?.checked ?? control.checked) });
          });
        } else if (f.type === 'number') {
          control = el('atri-number', {
            value: typeof value === 'number' ? value : Number(value) || null,
            attrs: { step: 1, ...(f.key === 'port' ? { min: 1, max: 65535 } : {}) },
          });
          const handler = () => patchPlatform(key, { [f.key]: control.value === null || control.value === undefined ? undefined : control.value });
          control.addEventListener('input', (ev) => {
            if (ev.target !== control) return;
            handler();
          });
          control.addEventListener('change', (ev) => {
            if (ev.target !== control) return;
            handler();
          });
        } else {
          const inputType = f.type === 'password' ? 'password' : 'text';
          control = el('atri-input', {
            value: value ?? '',
            attrs: { type: inputType, placeholder: f.optional ? '（可选）' : '' },
          });
          const handler = () => {
            const v = control.value ?? '';
            patchPlatform(key, { [f.key]: f.optional && !v.trim() ? undefined : v });
          };
          control.addEventListener('input', (ev) => {
            if (ev.target !== control) return;
            handler();
          });
          control.addEventListener('change', (ev) => {
            if (ev.target !== control) return;
            handler();
          });
        }
        grid.append(fieldWrap(f.label, f.desc || '', control, { span: !['enabled', 'port', 'sandbox', 'text_chunk_size', 'max_passive_replies', 'allow_proactive'].includes(f.key), optional: Boolean(f.optional) }));
      }

      const delBtn = el('atri-button', {
        textContent: '删除',
        attrs: { size: 'sm', variant: 'danger' },
        on: {
          click: async () => {
            const okDel = await confirm({
              title: '删除平台连接',
              message: `确定删除平台「${key}」的配置吗？`,
              confirmText: '删除',
              danger: true,
            });
            if (!okDel) return;
            if (fullData.platforms && typeof fullData.platforms === 'object') delete fullData.platforms[key];
            selectSection(activeSectionId);
            updateToolbarState();
          },
        },
      });
      return el(
        'div',
        { className: 'cfg-platform-card' },
        el(
          'div',
          { className: 'cfg-platform-head' },
          el('div', { className: 'cfg-platform-title' }, el('strong', { textContent: key }), el('span', { className: 'ext-badge', attrs: { 'data-status': 'loaded' }, textContent: conf.adapter || (conn === 'qqbot' ? 'qqbot' : 'onebot') })),
          delBtn,
        ),
        grid,
      );
    };

    const renderPlatformsSection = () => {
      const wrap = el('div', { className: 'cfg-stack' });
      const platforms =
        fullData.platforms && typeof fullData.platforms === 'object' && !Array.isArray(fullData.platforms)
          ? fullData.platforms
          : {};
      const entries = Object.entries(platforms);
      const listEl = el('div', { className: 'cfg-platform-list' });
      if (!entries.length) {
        listEl.append(el('div', { className: 'cfg-muted', textContent: '尚无平台配置，点击下方按钮添加。' }));
      }
      for (const [key, conf] of entries) {
        listEl.append(renderPlatformCard(key, conf && typeof conf === 'object' ? conf : {}));
      }
      const addBtn = el('atri-button', {
        textContent: '添加平台',
        attrs: { size: 'sm', variant: 'primary' },
        on: {
          click: async () => {
            const name = await prompt({
              title: '添加平台',
              message: '请输入平台实例名称（key，如 napcat2）：',
              required: true,
              validate: (v) => (/^[\w-]+$/.test(String(v).trim()) ? '' : '名称只能包含字母、数字、下划线和短横线'),
            });
            if (!name) return;
            const key = name.trim();
            if (platforms[key]) {
              toast('该平台名称已存在', { type: 'warning' });
              return;
            }
            if (!fullData.platforms || typeof fullData.platforms !== 'object' || Array.isArray(fullData.platforms)) {
              fullData.platforms = {};
            }
            fullData.platforms[key] = {
              adapter: 'onebot',
              connection_type: 'WebSocket_client',
              access_token: '',
              enabled: true,
            };
            selectSection(activeSectionId);
            updateToolbarState();
          },
        },
      });
      wrap.append(listEl, el('div', {}, addBtn));
      return wrap;
    };

    const createEndpointPicker = (sec, relPath, { label, desc, optional = false, span = true } = {}) => {
      const fullPath = `model.${relPath}`;
      const prop = schemaPropFor(sec, relPath);
      const info = el('div', { className: 'cfg-endpoint-info' });
      const refresh = () => {
        const cur = getPath(fullData, fullPath) || {};
        const supplier = String(cur.supplier || '');
        const model = String(cur.model_name || '');
        if (!supplier && !model) {
          info.replaceChildren(el('span', { className: 'cfg-muted', textContent: '未选择模型' }));
        } else {
          info.replaceChildren(
            el('code', { textContent: supplier || '（未填供应商）' }),
            el('span', { className: 'cfg-muted', textContent: ' / ' }),
            el('strong', { textContent: model || '（未填模型）' }),
          );
        }
      };
      const chooseBtn = el('atri-button', {
        textContent: '选择模型',
        attrs: { size: 'sm' },
        on: {
          click: async () => {
            const picked = await openModelPicker({
              title: `选择${label}`,
              current: getPath(fullData, fullPath) || {},
              allowClear: optional,
            });
            if (!picked) return;
            const cur = getPath(fullData, fullPath);
            const next = cur && typeof cur === 'object' ? { ...cur } : {};
            next.supplier = picked.supplier;
            next.model_name = picked.model_name;
            setPath(fullData, fullPath, next);
            refresh();
            updateToolbarState();
          },
        },
      });
      const clearBtn = el('atri-button', {
        textContent: '清除',
        attrs: { size: 'sm', variant: 'ghost' },
        hidden: !optional,
        on: {
          click: () => {
            const cur = getPath(fullData, fullPath);
            const next = cur && typeof cur === 'object' ? { ...cur } : {};
            next.supplier = '';
            next.model_name = '';
            setPath(fullData, fullPath, next);
            refresh();
            updateToolbarState();
          },
        },
      });
      refresh();
      const control = el(
        'div',
        { className: 'cfg-endpoint' },
        info,
        el('div', { className: 'cfg-endpoint-actions' }, chooseBtn, clearBtn),
      );
      return fieldWrap(label, desc ?? prop?.description ?? '', control, { span, optional });
    };

    const createStandbyEditor = () => {
      const fullPath = 'model.standby_model';
      const raw = getPath(fullData, fullPath);
      let rows = Array.isArray(raw)
        ? raw.map((item) => ({ supplier: String(item?.supplier || ''), model_name: String(item?.model_name || '') }))
        : [];
      const listEl = el('div', { className: 'cfg-standby-list' });
      const commit = () => {
        const list = rows
          .filter((row) => row.supplier && row.model_name)
          .map((row) => ({ supplier: row.supplier, model_name: row.model_name }));
        if (list.length) {
          if (!fullData.model || typeof fullData.model !== 'object') fullData.model = {};
          fullData.model.standby_model = list;
        } else if (fullData.model && typeof fullData.model === 'object') {
          delete fullData.model.standby_model;
        }
        updateToolbarState();
      };
      const rerender = () => {
        listEl.replaceChildren();
        if (!rows.length) {
          listEl.append(el('div', { className: 'cfg-muted', textContent: '未配置备用模型。主模型失败后将直接报错。' }));
        }
        rows.forEach((row, idx) => {
          const pickBtn = el('atri-button', {
            textContent: '选择模型',
            attrs: { size: 'sm' },
            on: {
              click: async () => {
                const picked = await openModelPicker({
                  title: `选择备用模型 #${idx + 1}`,
                  current: row,
                  allowClear: false,
                });
                if (!picked) return;
                row.supplier = picked.supplier;
                row.model_name = picked.model_name;
                commit();
                rerender();
              },
            },
          });
          const upBtn = el('atri-button', {
            textContent: '↑',
            attrs: { size: 'sm', variant: 'ghost', title: '上移' },
            disabled: idx === 0,
            on: {
              click: () => {
                if (idx === 0) return;
                [rows[idx - 1], rows[idx]] = [rows[idx], rows[idx - 1]];
                commit();
                rerender();
              },
            },
          });
          const downBtn = el('atri-button', {
            textContent: '↓',
            attrs: { size: 'sm', variant: 'ghost', title: '下移' },
            disabled: idx === rows.length - 1,
            on: {
              click: () => {
                if (idx === rows.length - 1) return;
                [rows[idx + 1], rows[idx]] = [rows[idx], rows[idx + 1]];
                commit();
                rerender();
              },
            },
          });
          const delBtn = el('atri-button', {
            textContent: '删除',
            attrs: { size: 'sm', variant: 'danger' },
            on: {
              click: () => {
                rows.splice(idx, 1);
                commit();
                rerender();
              },
            },
          });
          const info =
            row.supplier && row.model_name
              ? el(
                  'div',
                  { className: 'cfg-standby-info' },
                  el('code', { textContent: row.supplier }),
                  el('span', { className: 'cfg-muted', textContent: ' / ' }),
                  el('strong', { textContent: row.model_name }),
                )
              : el('div', { className: 'cfg-standby-info' }, el('span', { className: 'cfg-muted', textContent: '未选择模型' }));
          listEl.append(
            el(
              'div',
              { className: 'cfg-standby-item' },
              el('span', { className: 'cfg-standby-index', textContent: String(idx + 1) }),
              info,
              el('div', { className: 'cfg-standby-actions' }, pickBtn, upBtn, downBtn, delBtn),
            ),
          );
        });
      };
      const addBtn = el('atri-button', {
        textContent: '添加备用模型',
        attrs: { size: 'sm' },
        on: {
          click: () => {
            rows.push({ supplier: '', model_name: '' });
            rerender();
          },
        },
      });
      rerender();
      return el('div', { className: 'cfg-standby-editor' }, listEl, el('div', {}, addBtn));
    };

    const createChatParamsEditor = () => {
      const fullPath = 'model.chat_parameter';
      const existing = getPath(fullData, fullPath);
      let rows =
        existing && typeof existing === 'object' && !Array.isArray(existing)
          ? Object.entries(existing).map(([key, value]) => {
              const def = CHAT_PARAM_DEFS[key] || null;
              return {
                key,
                value,
                def,
                type: def ? def.type : inferValueType(value),
                valueInvalid: false,
              };
            })
          : [];
      const listEl = el('div', { className: 'cfg-kv-list' });

      const commit = () => {
        const out = {};
        const seen = new Set();
        for (const row of rows) {
          const key = String(row.key || '').trim();
          if (!key || seen.has(key) || row.valueInvalid) continue;
          if (row.type === 'bool') out[key] = Boolean(row.value);
          else if (row.type === 'num') {
            if (typeof row.value === 'number' && Number.isFinite(row.value)) out[key] = row.value;
          } else if (row.type === 'json') {
            if (row.value !== undefined && row.value !== null) out[key] = row.value;
          } else if (row.value !== '' && row.value !== null && row.value !== undefined) {
            out[key] = row.value;
          }
          seen.add(key);
        }
        if (Object.keys(out).length) {
          if (!fullData.model || typeof fullData.model !== 'object') fullData.model = {};
          fullData.model.chat_parameter = out;
        } else if (fullData.model && typeof fullData.model === 'object') {
          delete fullData.model.chat_parameter;
        }
        updateToolbarState();
      };

      const createValueControl = (row) => {
        const handler = () => {
          commit();
        };
        if (row.type === 'select') {
          const def = row.def || {};
          const opts = (def.optional ? ['', ...(def.options || [])] : [...(def.options || [])]).map((v) => ({
            value: String(v),
            label: v === '' ? '（未设置）' : String(v),
          }));
          const sel = el('atri-select', { options: opts, value: row.value === undefined || row.value === null ? '' : String(row.value) });
          sel.addEventListener('change', (ev) => {
            if (ev.target !== sel) return;
            row.value = sel.value;
            handler();
          });
          return sel;
        }
        if (row.type === 'bool') {
          const sw = el('atri-switch', { checked: Boolean(row.value) });
          sw.addEventListener('change', (ev) => {
            if (ev.target !== sw) return;
            row.value = Boolean(ev.detail?.checked ?? sw.checked);
            handler();
          });
          return sw;
        }
        if (row.type === 'num') {
          const def = row.def || {};
          const num = el('atri-number', {
            value: typeof row.value === 'number' ? row.value : null,
            attrs: {
              ...(def.min !== undefined ? { min: def.min } : {}),
              ...(def.max !== undefined ? { max: def.max } : {}),
              ...(def.step ? { step: def.step } : {}),
              placeholder: '（可选）',
            },
          });
          const onNum = (ev) => {
            if (ev.target !== num) return;
            row.value = num.value === null || num.value === undefined ? null : num.value;
            handler();
          };
          num.addEventListener('input', onNum);
          num.addEventListener('change', onNum);
          return num;
        }
        if (row.type === 'json') {
          const inp = el('atri-input', {
            value: row.value === undefined ? '' : JSON.stringify(row.value),
            attrs: { placeholder: 'JSON 值', autocomplete: 'off' },
          });
          inp.addEventListener('change', (ev) => {
            if (ev.target !== inp) return;
            const text = String(inp.value || '').trim();
            if (!text) {
              row.value = undefined;
              row.valueInvalid = false;
              inp.invalid = '';
              commit();
              return;
            }
            try {
              row.value = JSON.parse(text);
              row.valueInvalid = false;
              inp.invalid = '';
            } catch {
              row.valueInvalid = true;
              inp.invalid = 'JSON 语法错误';
              return;
            }
            commit();
          });
          return inp;
        }
        const inp = el('atri-input', { value: row.value ?? '', attrs: { placeholder: '（可选）', autocomplete: 'off' } });
        const onText = (ev) => {
          if (ev.target !== inp) return;
          row.value = inp.value ?? '';
          handler();
        };
        inp.addEventListener('input', onText);
        inp.addEventListener('change', onText);
        return inp;
      };

      const rerender = () => {
        listEl.replaceChildren();
        if (!rows.length) {
          listEl.append(el('div', { className: 'cfg-muted', textContent: '未配置请求参数，将使用内置默认参数。' }));
        }
        rows.forEach((row, idx) => {
          const keyInput = el('atri-input', {
            value: row.key,
            attrs: { placeholder: '参数名', autocomplete: 'off' },
          });
          keyInput.addEventListener('change', (ev) => {
            if (ev.target !== keyInput) return;
            const key = String(keyInput.value || '').trim();
            if (key && rows.some((r, i) => i !== idx && String(r.key || '').trim() === key)) {
              keyInput.invalid = '参数名重复';
              return;
            }
            keyInput.invalid = '';
            const def = CHAT_PARAM_DEFS[key] || null;
            row.key = key;
            if (def) {
              if (row.type !== def.type) row.value = valueForType(def.type, row.value);
              row.def = def;
              row.type = def.type;
            } else {
              row.def = null;
              row.value = valueForType(row.type, row.value);
            }
            row.valueInvalid = false;
            commit();
            rerender();
          });

          const typeSel = row.def
            ? null
            : (() => {
                const sel = el('atri-select', { options: CHAT_PARAM_TYPES, value: row.type });
                sel.addEventListener('change', (ev) => {
                  if (ev.target !== sel) return;
                  row.type = sel.value;
                  row.value = valueForType(row.type, row.value);
                  row.valueInvalid = false;
                  commit();
                  rerender();
                });
                return sel;
              })();

          const delBtn = el('atri-button', {
            textContent: '删除',
            attrs: { size: 'sm', variant: 'ghost' },
            on: {
              click: () => {
                rows.splice(idx, 1);
                commit();
                rerender();
              },
            },
          });

          const desc = row.def && (row.def.label || row.def.desc)
            ? el('div', {
                className: 'cfg-kv-desc',
                textContent: `${row.def.label || ''}${row.def.desc ? ` · ${row.def.desc}` : ''}`,
              })
            : null;

          listEl.append(
            el(
              'div',
              { className: 'cfg-kv-row' },
              el(
                'div',
                { className: 'cfg-kv-line' },
                keyInput,
                typeSel,
                el('div', { className: 'cfg-kv-value' }, createValueControl(row)),
                delBtn,
              ),
              desc,
            ),
          );
        });
      };

      const addBtn = el('atri-button', {
        textContent: '添加参数',
        attrs: { size: 'sm' },
        on: {
          click: () => {
            rows.push({ key: '', value: '', def: null, type: 'str', valueInvalid: false });
            rerender();
          },
        },
      });
      rerender();
      return el('div', { className: 'cfg-kv-editor' }, listEl, el('div', {}, addBtn));
    };

    const renderModelSection = (sec) => {
      const root = el('div', { className: 'cfg-stack' });
      const group = (title, desc, children) =>
        el(
          'fieldset',
          { className: 'cfg-group' },
          el('legend', { className: 'cfg-group-title', textContent: title }),
          desc ? el('div', { className: 'cfg-group-desc', textContent: desc }) : null,
          ...children,
        );
      const grid = (...items) => el('div', { className: 'cfg-fields' }, ...items);

      root.append(
        group(
          '主聊天模型',
          '核心聊天模型；群聊/私聊可各自覆盖，留空即回退主模型。',
          [
            grid(
              createEndpointPicker(sec, 'connect', { label: '主聊天模型', optional: false, span: true }),
              createFieldAt(sec, 'connect.user_global_context', { span: true }),
            ),
          ],
        ),
        group('群聊 / 私聊专用模型', '留空回退主模型；选择的供应商需已在运行中加载。', [
          grid(
            createEndpointPicker(sec, 'group_chat', { label: '群聊专用模型', optional: true }),
            createEndpointPicker(sec, 'private_chat', { label: '私聊专用模型', optional: true }),
          ),
        ]),
        group('多模态辅助模型', '用于图片 / 音频 / 视频理解，未配置可留空。', [
          grid(
            createEndpointPicker(sec, 'detection_image', { label: '图片识别模型', optional: true }),
            createEndpointPicker(sec, 'detection_audio', { label: '音频识别模型', optional: true }),
            createEndpointPicker(sec, 'detection_video', { label: '视频识别模型', optional: true }),
          ),
        ]),
        group('记忆与子代理', '群聊摘要 / 记忆系统与子代理模型，以及子代理运行参数。', [
          grid(
            createEndpointPicker(sec, 'memory.summarize_model', { label: '记忆摘要模型', optional: true }),
            createEndpointPicker(sec, 'agency_Agent', { label: '子代理模型', optional: true, desc: '留空回退记忆摘要模型' }),
            createFieldAt(sec, 'sub_agent.max_concurrent_global'),
            createFieldAt(sec, 'sub_agent.max_concurrent_per_session'),
            createFieldAt(sec, 'sub_agent.default_max_turns'),
            createFieldAt(sec, 'sub_agent.task_timeout_seconds'),
            createFieldAt(sec, 'sub_agent.notify_debounce_ms'),
          ),
        ]),
        group('备用模型链', '主模型失败后按顺序切换，备用模型使用内置通用参数。', [createStandbyEditor()]),
        group('聊天请求参数', '键值对原样并入请求体；stream=true 走流式接口。', [createChatParamsEditor()]),
        group('记忆检索 RAG', '为模型提供记忆搜索支持的嵌入模型与重排序模型。', [
          grid(
            createFieldAt(sec, 'RAG.enable'),
            createFieldAt(sec, 'RAG.dimensions'),
            createEndpointPicker(sec, 'RAG.use_embedding_model', { label: '嵌入模型', optional: true, desc: '一般配置这一个就够了' }),
            createEndpointPicker(sec, 'RAG.use_reranker_model', { label: '重排序模型', optional: true, desc: '目前未启用' }),
          ),
        ]),
        group('搜索与密钥', '联网搜索使用的第三方 API 密钥。', [
          grid(createFieldAt(sec, 'tavily_search_API_key', { span: true })),
        ]),
      );
      return root;
    };

    const renderAiChatSection = (sec) => {
      const root = el('div', { className: 'cfg-stack' });
      const grid = el('div', { className: 'cfg-fields' });

      // 默认人设：弹窗从人设管理列表中选择
      const playRoleProp = schemaPropFor(sec, 'playRole') || {};
      const personaInfo = el('div', { className: 'cfg-endpoint-info' });
      const refreshPersona = () => {
        const key = getPath(fullData, 'ai_chat.playRole') || 'none';
        personaInfo.replaceChildren(
          el('strong', { textContent: key === 'none' ? 'none（无人设）' : key }),
        );
      };
      const personaBtn = el('atri-button', {
        textContent: '选择人设',
        attrs: { size: 'sm' },
        on: {
          click: async () => {
            const key = await openPersonaPicker({
              title: '选择默认人设',
              current: getPath(fullData, 'ai_chat.playRole') || 'none',
            });
            if (key === null) return;
            setValueAt('ai_chat.playRole', key);
            refreshPersona();
          },
        },
      });
      refreshPersona();
      grid.append(
        fieldWrap(
          playRoleProp.title || '默认人设',
          playRoleProp.description || '对应 character_setting 目录下的人设文件，点击按钮从人设列表选择',
          el(
            'div',
            { className: 'cfg-endpoint' },
            personaInfo,
            el('div', { className: 'cfg-endpoint-actions' }, personaBtn),
          ),
          { span: true },
        ),
      );

      const numericPaths = [
        'ai_max_record',
        'group_max_record',
        'private_max_record',
        'max_context_tokens',
        'max_output_tokens',
        'history_image_limit',
        'history_audio_limit',
        'history_video_limit',
      ];
      for (const relPath of numericPaths) {
        if (schemaPropFor(sec, relPath)) grid.append(createFieldAt(sec, relPath));
      }
      root.append(grid);
      return root;
    };

    const renderTtsSection = (sec) => {
      const root = el('div', { className: 'cfg-stack' });
      const apiGrid = el('div', { className: 'cfg-fields' }, createFieldAt(sec, 'api_url', { span: true }));
      root.append(apiGrid);

      const existing = getPath(fullData, 'tts.emotions');
      let rows =
        existing && typeof existing === 'object' && !Array.isArray(existing)
          ? Object.entries(existing).map(([name, item]) => ({
              name,
              refer_wav_path: String(item?.refer_wav_path ?? ''),
              prompt_text: String(item?.prompt_text ?? ''),
              prompt_language: String(item?.prompt_language ?? 'auto'),
            }))
          : [];
      const listEl = el('div', { className: 'cfg-emotion-list' });

      const commit = () => {
        if (!fullData.tts || typeof fullData.tts !== 'object') fullData.tts = {};
        const emotions = {};
        for (const row of rows) {
          const name = String(row.name || '').trim();
          if (!name) continue;
          emotions[name] = {
            refer_wav_path: String(row.refer_wav_path || '').trim(),
            prompt_text: String(row.prompt_text || ''),
            prompt_language: String(row.prompt_language || 'auto').trim() || 'auto',
          };
        }
        if (Object.keys(emotions).length) fullData.tts.emotions = emotions;
        else delete fullData.tts.emotions;
        updateToolbarState();
      };

      const rerender = () => {
        listEl.replaceChildren();
        if (!rows.length) {
          listEl.append(el('div', { className: 'cfg-muted', textContent: '尚未配置情感，将使用内置「高兴 / 机械 / 平静」。' }));
        }
        rows.forEach((row, idx) => {
          const makeInput = (key, label, { placeholder = '', span = false, optional = false } = {}) => {
            const inp = el('atri-input', { value: row[key] ?? '', attrs: { placeholder, autocomplete: 'off' } });
            const onText = (ev) => {
              if (ev.target !== inp) return;
              row[key] = inp.value ?? '';
              commit();
            };
            inp.addEventListener('input', onText);
            inp.addEventListener('change', onText);
            return fieldWrap(label, '', inp, { span, optional });
          };
          const delBtn = el('atri-button', {
            textContent: '删除该情感',
            attrs: { size: 'sm', variant: 'danger' },
            on: {
              click: () => {
                rows.splice(idx, 1);
                commit();
                rerender();
              },
            },
          });
          listEl.append(
            el(
              'div',
              { className: 'cfg-emotion-card' },
              el(
                'div',
                { className: 'cfg-platform-head' },
                el('strong', { textContent: row.name ? `情感：${row.name}` : `情感 #${idx + 1}` }),
                delBtn,
              ),
              el(
                'div',
                { className: 'cfg-fields' },
                makeInput('name', '情感名', { placeholder: '如 高兴（情感名即 /tts --emotion 与工具的取值）', span: true }),
                makeInput('refer_wav_path', '参考音频路径', { placeholder: '如 D:/tts_reference/ref.mp3', span: true }),
                makeInput('prompt_text', '参考文本', { placeholder: '参考音频对应的文本' }),
                makeInput('prompt_language', '参考文本语言', { placeholder: 'ja / zh / auto' }),
              ),
            ),
          );
        });
      };

      const addBtn = el('atri-button', {
        textContent: '添加情感',
        attrs: { size: 'sm' },
        on: {
          click: () => {
            rows.push({ name: '', refer_wav_path: '', prompt_text: '', prompt_language: 'auto' });
            rerender();
          },
        },
      });
      rerender();
      root.append(
        el(
          'div',
          { className: 'cfg-group' },
          el('div', { className: 'cfg-group-title', textContent: '情感列表' }),
          el('div', {
            className: 'cfg-group-desc',
            textContent: '情感名 → 参考音频参数；留空时回退内置「高兴 / 机械 / 平静」。',
          }),
          listEl,
          el('div', {}, addBtn),
        ),
      );
      return root;
    };

    const ensureSectionForm = (sec) => {
      let form = formsBySection.get(sec.id);
      if (!form) {
        form = el('atri-form', {
          schema: stripJsonProperties(sec.schema),
          value: extractSectionValue(sec, fullData),
        });
        form.addEventListener('change', (ev) => {
          mergeSectionValueIntoFull(sec, ev.detail?.value ?? form.value);
          updateToolbarState();
        });
        formsBySection.set(sec.id, form);
      }
      return form;
    };

    const selectSection = (secId) => {
      const sec = sections.find((s) => s.id === secId) || sections[0];
      if (!sec) return;
      activeSectionId = sec.id;
      sectionHeaderTitle.textContent = sec.title;
      sectionHeaderDesc.textContent = sec.description || '';
      let body;
      if (isRepairMode()) {
        body = el('div', { className: 'cfg-muted', textContent: '配置文件 JSON 语法错误，请先在右侧修复。' });
      } else if (sec.id === 'basic') {
        body = renderBasicSection(sec);
      } else if (sec.id === 'platforms') {
        body = renderPlatformsSection(sec);
      } else if (sec.id === 'model') {
        body = renderModelSection(sec);
      } else if (sec.id === 'ai_chat') {
        body = renderAiChatSection(sec);
      } else if (sec.id === 'tts') {
        body = renderTtsSection(sec);
      } else {
        body = ensureSectionForm(sec);
      }
      formMount.replaceChildren(body);
      renderSectionNav();
    };

    const rebuildAllFormsFromFullData = () => {
      formsBySection.clear();
      if (sections.length > 0) {
        selectSection(activeSectionId || sections[0].id);
      }
    };

    const loadAll = async () => {
      reloadBtn.loading = true;
      try {
        const [schemaBundle, cfgResp, supplierResp, personaResp] = await Promise.all([
          ctx.api.get('/schema'),
          ctx.api.get('/'),
          api.get('/ext/supplier/').catch(() => null),
          api.get('/ext/personas/').catch(() => null),
        ]);
        sections = Array.isArray(schemaBundle?.sections)
          ? schemaBundle.sections.filter((sec) => sec.id !== 'tool_presets')
          : [];
        suppliers = Array.isArray(supplierResp?.suppliers) ? supplierResp.suppliers : [];
        personas = Array.isArray(personaResp?.items) ? personaResp.items : [];
        configMeta = {
          path: cfgResp?.path || '',
          masked: Boolean(cfgResp?.masked),
          has_backup: Boolean(cfgResp?.has_backup),
          valid: Boolean(cfgResp?.valid),
        };
        fullData = deepClone(cfgResp?.data || {});
        baselineData = deepClone(fullData);
        baselineRawText = cfgResp?.content || JSON.stringify(fullData, null, 4);
        repairEditor.value = baselineRawText;

        formPane.hidden = isRepairMode();
        repairPane.hidden = !isRepairMode();
        if (isRepairMode()) {
          toast('当前磁盘配置文件 JSON 无法解析，请修复右侧 JSON 后再保存', { type: 'warning' });
        } else {
          rebuildAllFormsFromFullData();
        }
        updateToolbarState();
      } catch (err) {
        toast(err.message || '加载系统配置失败', { type: 'error' });
      } finally {
        reloadBtn.loading = false;
      }
    };

    repairEditor.addEventListener('input', () => updateToolbarState());
    repairEditor.addEventListener('change', () => updateToolbarState());

    resetBtn.addEventListener('click', () => {
      if (isRepairMode()) {
        repairEditor.value = baselineRawText;
      } else {
        fullData = deepClone(baselineData);
        rebuildAllFormsFromFullData();
      }
      updateToolbarState();
      toast('已还原全部未保存更改', { type: 'info' });
    });

    reloadBtn.addEventListener('click', async () => {
      if (computeDirty()) {
        const okDiscard = await confirm({
          title: '重新读取配置',
          message: '当前有未保存的配置修改，重新读取将丢失这些更改，是否继续？',
          confirmText: '重新读取',
          danger: true,
        });
        if (!okDiscard) return;
      }
      await loadAll();
    });

    const doSave = async () => {
      if (!computeDirty()) return;
      if (isRepairMode()) {
        if (!repairEditor.isValidJson) {
          toast('JSON 语法不正确，无法保存', { type: 'error' });
          return;
        }
      } else {
        for (const sec of sections) {
          const form = formsBySection.get(sec.id);
          if (form && !form.validate()) {
            selectSection(sec.id);
            toast(`分组「${sec.title}」中存在校验未通过的字段，请检查`, { type: 'error' });
            return;
          }
        }
      }

      saveBtn.loading = true;
      try {
        if (!isRepairMode()) {
          // 工具预设已由独立页面维护，保存前取磁盘最新值避免覆盖其他页面的修改
          try {
            const latest = await ctx.api.get('/');
            if (latest?.valid && latest.data && latest.data.tool_presets !== undefined) {
              fullData.tool_presets = deepClone(latest.data.tool_presets);
            }
          } catch {
            // 读取失败时沿用当前数据
          }
        }
        const payload = isRepairMode() ? { content: repairEditor.value } : { data: fullData };
        const res = await ctx.api.put('/', payload);
        const reloaded = Array.isArray(res?.hot_reloaded) ? res.hot_reloaded : [];
        const suffix = reloaded.length
          ? `（已热重载：${reloaded.join(', ')}）`
          : '（部分底层连接配置需重启 Bot 生效）';
        toast(`系统配置已保存并备份 .bak ${suffix}`, { type: 'success' });
        configMeta.valid = true;
        await loadAll();
      } catch (err) {
        toast(err.message || '保存系统配置失败', { type: 'error' });
      } finally {
        saveBtn.loading = false;
      }
    };

    saveBtn.addEventListener('click', doSave);

    rollbackBtn.addEventListener('click', async () => {
      const okRb = await confirm({
        title: '回滚到上一版备份 (.bak)',
        message: '将使用 config.json.bak 替换当前配置（当前内容也会交换进 .bak，可再次回滚撤销），确定继续？',
        confirmText: '确认回滚',
        danger: true,
      });
      if (!okRb) return;
      rollbackBtn.loading = true;
      try {
        const res = await ctx.api.post('/rollback');
        const reloaded = Array.isArray(res?.hot_reloaded) ? res.hot_reloaded : [];
        toast(
          `已回滚到备份配置${reloaded.length ? `（已热重载：${reloaded.join(', ')}）` : ''}`,
          { type: 'success' },
        );
        await loadAll();
      } catch (err) {
        toast(err.message || '回滚失败', { type: 'error' });
      } finally {
        rollbackBtn.loading = false;
      }
    });

    const onKeyDown = (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') {
        ev.preventDefault();
        doSave();
      }
    };
    window.addEventListener('keydown', onKeyDown);

    const topCard = el(
      'atri-card',
      {},
      el(
        'atri-toolbar',
        {},
        el('div', { style: 'display:flex;align-items:center;gap:12px;flex-wrap:wrap;' }, pathHint, dirtyBadge),
        el('div', { slot: 'end', style: 'display:flex;gap:8px;flex-wrap:wrap;' }, reloadBtn, rollbackBtn, resetBtn, saveBtn),
      ),
    );

    const wrapper = el(
      'div',
      { style: 'display:flex;flex-direction:column;gap:var(--space);' },
      topCard,
      formPane,
      repairPane,
    );
    container.append(wrapper);

    await loadAll();

    return () => {
      window.removeEventListener('keydown', onKeyDown);
    };
  },
};
