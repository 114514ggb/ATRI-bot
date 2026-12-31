// 组件展示页（M5.14 起逐步补充）
import { el } from '/static/sdk/ui/index.js';

function section(title, ...children) {
  return el('section', { className: 'gallery-section' }, el('h3', { textContent: title }), ...children);
}

export const galleryView = {
  title: '组件',
  mount(container) {
    const output = el('pre', { className: 'gallery-output', textContent: '提交结果会显示在这里' });

    const buttons = el('div', { className: 'gallery-row' });
    for (const variant of ['default', 'primary', 'danger', 'ghost']) {
      buttons.append(el('atri-button', { textContent: variant, attrs: { variant } }));
    }
    buttons.append(
      el('atri-button', { textContent: 'disabled', attrs: { disabled: true } }),
      el('atri-button', { textContent: 'loading', attrs: { loading: true, variant: 'primary' } }),
      el('atri-button', { textContent: 'small', attrs: { size: 'sm' } }),
    );

    const form = el('form', { className: 'gallery-form' },
      el('atri-input', { attrs: { name: 'name', label: '名称', placeholder: '必填', required: true, hint: '回车可直接提交' } }),
      el('atri-input', { attrs: { name: 'secret', label: '密码', type: 'password' } }),
      el('atri-input', { attrs: { name: 'bad', label: '错误态', value: 'abc', invalid: '格式不正确' } }),
      el('atri-input', { attrs: { name: 'off', label: '禁用', value: '只读内容', disabled: true } }),
      el('atri-textarea', { attrs: { name: 'note', label: '备注', rows: 2, autosize: true, maxlength: 200 } }),
      el('div', { className: 'gallery-row' },
        el('atri-button', { textContent: '提交', attrs: { type: 'submit', variant: 'primary' } }),
        el('atri-button', { textContent: '重置', attrs: { type: 'reset' } }),
      ),
    );
    form.addEventListener('submit', (ev) => {
      ev.preventDefault();
      output.textContent = JSON.stringify(Object.fromEntries(new FormData(form)), null, 2);
    });
    form.addEventListener('invalid', () => { output.textContent = '表单校验未通过'; }, true);

    container.append(section('atri-button', buttons), section('atri-input / atri-textarea', form, output));
  },
};
