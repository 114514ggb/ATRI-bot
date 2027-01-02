// 面板前端 SDK 统一入口（供 builtin 与第三方扩展 import）
// 用法：import { api, createExtApi, ui, Router, stream, auth, events, toggleTheme } from '/static/sdk/index.js';

import { API_BASE, ApiError, api, auth, events, request } from './api.js';
import { Router, errorCard } from './router.js';
import { stream } from './stream.js';
import { currentTheme, setTheme, toggleTheme } from './theme.js';
import * as ui from './ui/index.js';

/**
 * 生成绑定到单个扩展命名空间 ``/ext/<extId>`` 的 API 客户端
 * @param {string} extId
 */
export function createExtApi(extId) {
  const prefix = `/ext/${encodeURIComponent(extId)}`;
  const norm = (sub) => {
    if (!sub || sub === '/') return prefix;
    return sub.startsWith('/') ? `${prefix}${sub}` : `${prefix}/${sub}`;
  };
  return {
    get: (sub) => request('GET', norm(sub)),
    getPage: (sub) => request('GET', norm(sub), undefined, { raw: true }),
    post: (sub, body) => request('POST', norm(sub), body ?? {}),
    put: (sub, body) => request('PUT', norm(sub), body ?? {}),
    delete: (sub) => request('DELETE', norm(sub)),
  };
}

/**
 * 生成绑定到单个扩展主题命名空间 ``ext.<extId>.<topic>`` 的实时流辅助器
 * @param {string} extId
 */
export function createExtStream(extId) {
  const qualify = (topic) => (topic.includes('.') ? topic : `ext.${extId}.${topic}`);
  return {
    subscribe: (topic, onEvent, onSnapshot) => stream.subscribe(qualify(topic), onEvent, onSnapshot),
  };
}

/**
 * 按扩展 ID 与资源版本幂等挂载扩展样式表（热重载后版本变化时自动更新 href）
 * @param {string} extId
 * @param {string | { assetVersion?: string, version?: string }} versionOrCtx
 * @param {string} [file='style.css']
 */
export function ensureExtStylesheet(extId, versionOrCtx, file = 'style.css') {
  const ver = encodeURIComponent(
    (typeof versionOrCtx === 'string'
      ? versionOrCtx
      : versionOrCtx?.assetVersion || versionOrCtx?.version) || '1.0.0',
  );
  const id = `atri-ext-${extId}-style`;
  const href = `/static/ext/${encodeURIComponent(extId)}/${ver}/${file}`;
  let link = document.getElementById(id);
  if (!link) {
    link = document.createElement('link');
    link.id = id;
    link.rel = 'stylesheet';
    document.head.append(link);
  }
  if (link.getAttribute('href') !== href) {
    link.setAttribute('href', href);
  }
}

export {
  API_BASE,
  ApiError,
  Router,
  api,
  auth,
  currentTheme,
  errorCard,
  events,
  request,
  setTheme,
  stream,
  toggleTheme,
  ui,
};
