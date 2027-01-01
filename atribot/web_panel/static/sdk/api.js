// 面板 API 客户端：带会话密钥与 request_id，统一解析 {data, meta} / {error, meta}
import { loadbarBegin, loadbarEnd } from './loadbar.js';

const TOKEN_KEY = 'atri.panel.token';
const EXPIRES_KEY = 'atri.panel.expires_at';
export const API_BASE = '/api/v1';

export const events = new EventTarget();

export class ApiError extends Error {
  constructor(status, code, message, details, requestId) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
    this.requestId = requestId;
  }

  // 429 时的剩余锁定秒数
  get retryAfter() {
    return this.details?.retry_after ?? null;
  }
}

export const auth = {
  get token() {
    return localStorage.getItem(TOKEN_KEY) || sessionStorage.getItem(TOKEN_KEY) || '';
  },
  get expiresAt() {
    return Number(localStorage.getItem(EXPIRES_KEY) || sessionStorage.getItem(EXPIRES_KEY) || 0);
  },
  save(token, expiresIn) {
    const exp = String(Date.now() + expiresIn * 1000);
    localStorage.setItem(TOKEN_KEY, token);
    localStorage.setItem(EXPIRES_KEY, exp);
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(EXPIRES_KEY);
  },
  clear() {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(EXPIRES_KEY);
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(EXPIRES_KEY);
  },
};

function newRequestId() {
  return crypto.randomUUID ? crypto.randomUUID().replace(/-/g, '') : String(Date.now());
}

export async function request(method, path, body, options = {}) {
  const headers = { 'X-Request-ID': newRequestId() };
  if (auth.token) headers.Authorization = `Bearer ${auth.token}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';

  const trackBar = options?.silent !== true;
  if (trackBar) loadbarBegin();

  let resp;
  try {
    resp = await fetch(API_BASE + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (err) {
    if (trackBar) loadbarEnd();
    throw new ApiError(0, 'network', '无法连接到面板服务', null, headers['X-Request-ID']);
  }

  let payload;
  try {
    payload = await resp.json().catch(() => null);
  } finally {
    if (trackBar) loadbarEnd();
  }
  const requestId = payload?.meta?.request_id || resp.headers.get('X-Request-ID');
  if (resp.ok) {
    if (options?.raw) {
      return { data: payload?.data, meta: payload?.meta ?? { request_id: requestId } };
    }
    return payload?.data;
  }

  const err = payload?.error || {};
  const error = new ApiError(
    resp.status,
    err.code || `http.${resp.status}`,
    err.message || resp.statusText,
    err.details,
    requestId,
  );
  // 登录接口自己的 401 是口令错误，不算会话失效
  if (resp.status === 401 && !path.startsWith('/auth/login')) {
    auth.clear();
    events.dispatchEvent(new CustomEvent('logout', { detail: { reason: 'expired' } }));
  }
  throw error;
}

export const api = {
  get: (path) => request('GET', path),
  getPage: (path) => request('GET', path, undefined, { raw: true }),
  post: (path, body) => request('POST', path, body ?? {}),
  put: (path, body) => request('PUT', path, body ?? {}),
  delete: (path) => request('DELETE', path),
};
