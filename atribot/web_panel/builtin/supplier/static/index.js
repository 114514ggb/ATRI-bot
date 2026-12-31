// M7.7 LLM 供应商管理页：左侧供应商列表（增删选择），右侧结构化表单编辑（支持单 Key/号池、模型多模态勾选、headers/extra_body）+ 原始 JSON 双模式
import { ui } from '/static/sdk/index.js';

const { el, toast, confirm, prompt, deepClone } = ui;

const SUPPLIER_ITEM_SCHEMA = {
  type: 'object',
  properties: {
    name: {
      type: 'string',
      title: '供应商名称 (name)',
      description: '在 config.json 模型配置中引用的唯一标识，如 deepseek / siliconflow / openai',
    },
    base_url: {
      type: 'string',
      title: 'API Base URL',
      description: 'OpenAI 兼容接口前缀，例如 https://api.openai.com/v1',
    },
    headers: {
      type: 'object',
      title: '自定义请求头 headers (JSON)',
      description: '可选附加 HTTP 请求头键值对',
      'x-widget': 'json',
      default: {},
    },
    extra_body: {
      type: 'object',
      title: '附加请求体 extra_body (JSON)',
      description: '可选合并入 Chat Completions 请求体的厂商扩展字段',
      'x-widget': 'json',
      default: {},
    },
    model_parameter: {
      type: 'object',
      title: '默认模型参数 model_parameter (JSON)',
      'x-widget': 'json',
      default: {},
    },
  },
  required: ['name', 'base_url'],
};

export default {
  async mount(container, ctx) {
    let data = { api: [] };
    let baseline = { api: [] };
    let selectedIdx = 0;
    let activeMode = 'visual'; // 'visual' | 'json'
    let meta = { path: '', masked: false, has_backup: false, valid: true };

    const modeTabs = el('atri-tabs', {
      tabs: [
        { value: 'visual', label: '可视化编辑' },
        { value: 'json', label: '原始 JSON' },
      ],
      value: 'visual',
    });
    const pathHint = el('span', { style: 'font-size:12px;color:var(--muted);' });
    const dirtyBadge = el('span', {
      className: 'ext-badge',
      attrs: { 'data-status': 'unavailable' },
      hidden: true,
      textContent: '未保存（保存后需重启生效）',
    });

    const reloadBtn = el('atri-button', { textContent: '刷新', attrs: { size: 'sm' } });
    const rollbackBtn = el('atri-button', { textContent: '回滚 .bak', attrs: { size: 'sm' }, disabled: true });
    const saveBtn = el('atri-button', {
      textContent: '保存供应商配置',
      attrs: { size: 'sm', variant: 'primary' },
      disabled: true,
    });

    const addSupplierBtn = el('atri-button', {
      textContent: '新增供应商',
      attrs: { size: 'sm', variant: 'primary' },
    });
    const listEl = el('div', { style: 'display:flex;flex-direction:column;gap:6px;' });
    const detailMount = el('div', {});

    const rawEditor = el('atri-json-editor', {
      attrs: { rows: 26, label: 'supplier_config.json（__KEEP__ 占位符保存时自动还原旧密钥）' },
    });
    const jsonPane = el('div', { hidden: true }, rawEditor);

    const visualPane = el(
      'div',
      { style: 'display:grid;grid-template-columns:250px minmax(0, 1fr);gap:var(--space);align-items:start;' },
      el(
        'atri-card',
        { attrs: { title: '供应商列表' } },
        el('div', { slot: 'actions' }, addSupplierBtn),
        listEl,
      ),
      detailMount,
    );

    const isDirty = () => {
      if (activeMode === 'json') {
        if (!rawEditor.isValidJson) return true;
        return JSON.stringify(rawEditor.parsedValue) !== JSON.stringify(baseline);
      }
      return JSON.stringify(data) !== JSON.stringify(baseline);
    };

    const updateToolbar = () => {
      const dirty = isDirty();
      dirtyBadge.hidden = !dirty;
      saveBtn.disabled = !dirty || (activeMode === 'json' && !rawEditor.isValidJson);
      rollbackBtn.disabled = !meta.has_backup;
      pathHint.textContent = `${meta.path || 'supplier_config.json'}${meta.masked ? ' · 密钥已打码' : ''}`;
    };

    const renderList = () => {
      listEl.replaceChildren();
      const list = Array.isArray(data.api) ? data.api : [];
      if (list.length === 0) {
        listEl.append(el('atri-empty', { attrs: { title: '暂无供应商' } }));
        return;
      }
      list.forEach((item, idx) => {
        const active = idx === selectedIdx;
        const modelCount = Object.keys(item.models || {}).length;
        const isPool = Array.isArray(item.api_key);
        const row = el(
          'button',
          {
            type: 'button',
            style: `display:flex;flex-direction:column;gap:3px;text-align:left;padding:8px 10px;border-radius:var(--radius);border:1px solid ${
              active ? 'var(--primary)' : 'var(--border)'
            };background:${active ? 'var(--surface-2)' : 'var(--surface)'};color:var(--text);cursor:pointer;font:inherit;`,
            on: {
              click: () => {
                selectedIdx = idx;
                renderList();
                renderDetail();
              },
            },
          },
          el(
            'div',
            { style: 'display:flex;justify-content:space-between;align-items:center;gap:6px;' },
            el('span', { style: 'font-weight:600;', textContent: item.name || `(未命名 #${idx + 1})` }),
            el('span', {
              className: 'ext-badge',
              attrs: { 'data-status': 'loaded' },
              textContent: `${modelCount} 模型`,
            }),
          ),
          el('div', {
            style: 'font-size:12px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;',
            textContent: `${isPool ? '[号池] ' : ''}${item.base_url || '未填 URL'}`,
          }),
        );
        listEl.append(row);
      });
    };

    const renderModelsTable = (item) => {
      item.models = item.models && typeof item.models === 'object' ? item.models : {};
      const box = el('div', { style: 'display:flex;flex-direction:column;gap:8px;margin-top:12px;' });

      const addModelBtn = el('atri-button', {
        textContent: '添加模型',
        attrs: { size: 'sm' },
        on: {
          click: async () => {
            const mName = await prompt({
              title: '添加模型',
              message: '请输入模型 ID（例如 deepseek-chat / gpt-4.1）：',
              required: true,
            });
            if (!mName || !mName.trim()) return;
            const key = mName.trim();
            if (item.models[key]) {
              toast('该模型已存在', { type: 'warning' });
              return;
            }
            item.models[key] = {
              visual_sense: false,
              audio_sense: false,
              video_sense: false,
              document_sense: false,
            };
            renderList();
            renderDetail();
            updateToolbar();
          },
        },
      });

      const header = el(
        'div',
        { style: 'display:flex;justify-content:space-between;align-items:center;' },
        el('span', { style: 'font-weight:600;', textContent: '已声明模型与多模态能力' }),
        addModelBtn,
      );
      box.append(header);

      const entries = Object.entries(item.models);
      if (entries.length === 0) {
        box.append(el('div', { style: 'font-size:12px;color:var(--muted);', textContent: '尚未添加模型，点击右上角「添加模型」补充。' }));
        return box;
      }

      const SENSE_KEYS = [
        ['visual_sense', '图像'],
        ['audio_sense', '音频'],
        ['video_sense', '视频'],
        ['document_sense', '文档'],
      ];

      for (const [modelName, cfg] of entries) {
        const mCfg = cfg && typeof cfg === 'object' ? cfg : (item.models[modelName] = {});
        const toggles = SENSE_KEYS.map(([k, label]) => {
          const cb = el('atri-checkbox', {
            checked: Boolean(mCfg[k]),
            attrs: { label },
          });
          cb.addEventListener('change', (ev) => {
            mCfg[k] = Boolean(ev.detail?.checked ?? cb.checked);
            updateToolbar();
          });
          return cb;
        });

        const delModelBtn = el('atri-button', {
          textContent: '移除',
          attrs: { size: 'sm', variant: 'ghost' },
          on: {
            click: () => {
              delete item.models[modelName];
              renderList();
              renderDetail();
              updateToolbar();
            },
          },
        });

        const row = el(
          'div',
          {
            style:
              'display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:8px 10px;border:1px solid var(--border);border-radius:var(--radius);',
          },
          el('code', { style: 'font-weight:600;', textContent: modelName }),
          el('div', { style: 'display:flex;align-items:center;gap:14px;flex-wrap:wrap;' }, ...toggles, delModelBtn),
        );
        box.append(row);
      }
      return box;
    };

    const renderApiKeyControl = (item) => {
      const isPool = Array.isArray(item.api_key);
      const modeSelect = el('atri-radio-group', {
        options: [
          { value: 'single', label: '单个 API Key' },
          { value: 'pool', label: '多 Key 号池轮询' },
        ],
        value: isPool ? 'pool' : 'single',
        attrs: { label: 'API Key 模式', direction: 'row' },
      });

      const keyArea = el('div', { style: 'margin-top:8px;' });
      const rebuildKeyInput = (poolMode) => {
        keyArea.replaceChildren();
        if (poolMode) {
          const arrVal = Array.isArray(item.api_key)
            ? item.api_key
            : item.api_key
              ? [String(item.api_key)]
              : [];
          item.api_key = arrVal;
          const tags = el('atri-tags-input', {
            value: [...arrVal],
            attrs: {
              label: 'API Key 号池列表（回车添加；__KEEP__ 表示沿用磁盘原有号池）',
            },
          });
          tags.addEventListener('change', () => {
            item.api_key = Array.isArray(tags.value) ? [...tags.value] : [];
            updateToolbar();
          });
          keyArea.append(tags);
        } else {
          const strVal = Array.isArray(item.api_key) ? (item.api_key[0] || '') : (item.api_key || '');
          item.api_key = strVal;
          const inp = el('atri-input', {
            value: strVal,
            attrs: {
              type: 'password',
              label: 'API Key（保持 __KEEP__ 表示不修改原密钥）',
              required: true,
            },
          });
          const sync = () => {
            item.api_key = inp.value;
            updateToolbar();
          };
          inp.addEventListener('input', sync);
          inp.addEventListener('change', sync);
          keyArea.append(inp);
        }
      };

      rebuildKeyInput(isPool);
      modeSelect.addEventListener('change', (ev) => {
        const nextPool = (ev.detail?.value || modeSelect.value) === 'pool';
        rebuildKeyInput(nextPool);
        renderList();
        updateToolbar();
      });

      return el('div', { style: 'padding:10px;border:1px solid var(--border);border-radius:var(--radius);' }, modeSelect, keyArea);
    };

    const renderDetail = () => {
      detailMount.replaceChildren();
      const list = Array.isArray(data.api) ? data.api : [];
      const item = list[selectedIdx];
      if (!item) {
        detailMount.append(el('atri-card', {}, el('atri-empty', { attrs: { title: '请选择或新增一个供应商' } })));
        return;
      }

      const delBtn = el('atri-button', {
        textContent: '删除该供应商',
        attrs: { size: 'sm', variant: 'danger' },
        disabled: list.length <= 1,
        on: {
          click: async () => {
            const okDel = await confirm({
              title: '删除供应商',
              message: `确定从列表中移除供应商「${item.name || ''}」吗？`,
              confirmText: '移除',
              danger: true,
            });
            if (!okDel) return;
            list.splice(selectedIdx, 1);
            selectedIdx = Math.max(0, selectedIdx - 1);
            renderList();
            renderDetail();
            updateToolbar();
          },
        },
      });

      const form = el('atri-form', {
        schema: SUPPLIER_ITEM_SCHEMA,
        value: {
          name: item.name || '',
          base_url: item.base_url || '',
          headers: item.headers || {},
          extra_body: item.extra_body || {},
          model_parameter: item.model_parameter || {},
        },
      });

      form.addEventListener('change', (ev) => {
        const v = ev.detail?.value ?? form.value;
        if (item.name && v.name !== item.name && !item.__prev_name__) {
          item.__prev_name__ = item.name;
        }
        item.name = v.name;
        item.base_url = v.base_url;
        if (v.headers && Object.keys(v.headers).length > 0) item.headers = v.headers;
        else delete item.headers;
        if (v.extra_body && Object.keys(v.extra_body).length > 0) item.extra_body = v.extra_body;
        else delete item.extra_body;
        item.model_parameter = v.model_parameter || {};
        renderList();
        updateToolbar();
      });

      const card = el(
        'atri-card',
        { attrs: { title: `编辑供应商：${item.name || '未命名'}` } },
        el('div', { slot: 'actions' }, delBtn),
        el('div', { style: 'display:flex;flex-direction:column;gap:14px;' }, form, renderApiKeyControl(item), renderModelsTable(item)),
      );
      detailMount.append(card);
    };

    const loadData = async () => {
      reloadBtn.loading = true;
      try {
        const resp = await ctx.api.get('/');
        meta = {
          path: resp?.path || '',
          masked: Boolean(resp?.masked),
          has_backup: Boolean(resp?.has_backup),
          valid: Boolean(resp?.valid),
        };
        data = deepClone(resp?.data || { api: [] });
        if (!Array.isArray(data.api)) data.api = [];
        baseline = deepClone(data);
        rawEditor.value = resp?.content || JSON.stringify(data, null, 4);
        if (selectedIdx >= data.api.length) selectedIdx = 0;
        renderList();
        renderDetail();
        updateToolbar();
      } catch (err) {
        toast(err.message || '加载供应商配置失败', { type: 'error' });
      } finally {
        reloadBtn.loading = false;
      }
    };

    addSupplierBtn.addEventListener('click', () => {
      if (!Array.isArray(data.api)) data.api = [];
      data.api.push({
        name: `supplier_${data.api.length + 1}`,
        base_url: 'https://api.openai.com/v1',
        api_key: '',
        models: {},
        model_parameter: {},
      });
      selectedIdx = data.api.length - 1;
      renderList();
      renderDetail();
      updateToolbar();
    });

    modeTabs.addEventListener('change', (ev) => {
      const next = ev.detail?.value || modeTabs.value;
      if (next === activeMode) return;
      if (next === 'json') {
        rawEditor.value = JSON.stringify(data, null, 4);
      } else {
        if (!rawEditor.isValidJson) {
          toast('JSON 语法有误，请修正后再切回可视化模式', { type: 'error' });
          modeTabs.value = 'json';
          return;
        }
        data = deepClone(rawEditor.parsedValue || { api: [] });
        if (!Array.isArray(data.api)) data.api = [];
        selectedIdx = 0;
        renderList();
        renderDetail();
      }
      activeMode = next;
      visualPane.hidden = activeMode !== 'visual';
      jsonPane.hidden = activeMode !== 'json';
      updateToolbar();
    });

    rawEditor.addEventListener('input', updateToolbar);
    rawEditor.addEventListener('change', updateToolbar);

    reloadBtn.addEventListener('click', loadData);

    saveBtn.addEventListener('click', async () => {
      if (!isDirty()) return;
      saveBtn.loading = true;
      try {
        const body = activeMode === 'json' ? { content: rawEditor.value } : { data };
        await ctx.api.put('/', body);
        toast('供应商配置已保存并备份 .bak（重启 Bot 后生效）', { type: 'success' });
        await loadData();
      } catch (err) {
        toast(err.message || '保存失败', { type: 'error' });
      } finally {
        saveBtn.loading = false;
      }
    });

    rollbackBtn.addEventListener('click', async () => {
      const okRb = await confirm({
        title: '回滚供应商配置',
        message: '将与 supplier_config.json.bak 互换恢复上一版本，确定继续？',
        confirmText: '确认回滚',
        danger: true,
      });
      if (!okRb) return;
      rollbackBtn.loading = true;
      try {
        await ctx.api.post('/rollback');
        toast('已回滚供应商配置（重启 Bot 后生效）', { type: 'success' });
        await loadData();
      } catch (err) {
        toast(err.message || '回滚失败', { type: 'error' });
      } finally {
        rollbackBtn.loading = false;
      }
    });

    const topBar = el(
      'atri-card',
      {},
      el(
        'atri-toolbar',
        {},
        el('div', { style: 'display:flex;align-items:center;gap:12px;flex-wrap:wrap;' }, modeTabs, pathHint, dirtyBadge),
        el('div', { slot: 'end', style: 'display:flex;gap:8px;' }, reloadBtn, rollbackBtn, saveBtn),
      ),
    );

    container.append(
      el('div', { style: 'display:flex;flex-direction:column;gap:var(--space);' }, topBar, visualPane, jsonPane),
    );
    await loadData();
  },
};
