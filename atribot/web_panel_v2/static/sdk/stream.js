// 单条 WS 复用的主题订阅：stream.subscribe(topic, onEvent, onSnapshot) 返回取消函数
// 断线指数退避重连，连上后自动续订；4401 视为会话失效，触发登出事件且不再重连。

import { API_BASE, auth, events } from './api.js';

const SUBPROTOCOL = 'atri.v1';
const CLOSE_UNAUTHORIZED = 4401;
const RETRY_MIN = 1000;
const RETRY_MAX = 30000;

class Stream extends EventTarget {
  constructor() {
    super();
    this.ws = null;
    this.handlers = new Map(); // topic -> Set<{onEvent, onSnapshot}>
    this.retry = RETRY_MIN;
    this.retryTimer = null;
    this.stopped = true;
  }

  get connected() {
    return this.ws?.readyState === WebSocket.OPEN;
  }

  start() {
    if (!this.stopped) return;
    this.stopped = false;
    this._connect();
  }

  stop() {
    this.stopped = true;
    clearTimeout(this.retryTimer);
    const ws = this.ws;
    this.ws = null;
    ws?.close(1000);
    this._status('closed');
  }

  subscribe(topic, onEvent, onSnapshot) {
    let set = this.handlers.get(topic);
    if (!set) {
      set = new Set();
      this.handlers.set(topic, set);
      this._send({ op: 'subscribe', topic });
    }
    const entry = { onEvent, onSnapshot };
    set.add(entry);
    return () => {
      set.delete(entry);
      if (set.size === 0 && this.handlers.get(topic) === set) {
        this.handlers.delete(topic);
        this._send({ op: 'unsubscribe', topic });
      }
    };
  }

  _send(msg) {
    if (this.connected) this.ws.send(JSON.stringify(msg));
  }

  _status(state) {
    this.dispatchEvent(new CustomEvent('status', { detail: { state } }));
  }

  _connect() {
    if (this.stopped || !auth.token) return;
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${scheme}://${location.host}${API_BASE}/stream`, [SUBPROTOCOL, `bearer.${auth.token}`]);
    this.ws = ws;
    this._status('connecting');

    ws.onmessage = (ev) => {
      if (ws !== this.ws) return;
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      this._dispatch(msg);
    };
    ws.onclose = (ev) => {
      if (ws !== this.ws) return;
      this.ws = null;
      if (ev.code === CLOSE_UNAUTHORIZED) {
        this.stopped = true;
        this._status('unauthorized');
        auth.clear();
        events.dispatchEvent(new CustomEvent('logout', { detail: { reason: 'expired' } }));
        return;
      }
      if (this.stopped) return;
      this._status('reconnecting');
      this.retryTimer = setTimeout(() => this._connect(), this.retry);
      this.retry = Math.min(this.retry * 2, RETRY_MAX);
    };
  }

  _dispatch(msg) {
    switch (msg.type) {
      case 'ready':
        this.retry = RETRY_MIN;
        for (const topic of this.handlers.keys()) this._send({ op: 'subscribe', topic });
        this._status('open');
        break;
      case 'ping':
        this._send({ op: 'pong' });
        break;
      case 'event':
      case 'snapshot': {
        const set = this.handlers.get(msg.topic);
        if (!set) return;
        const key = msg.type === 'event' ? 'onEvent' : 'onSnapshot';
        for (const entry of [...set]) {
          try {
            entry[key]?.(msg.data, msg.topic);
          } catch (err) {
            console.error('stream 处理函数出错', msg.topic, err);
          }
        }
        break;
      }
      case 'error':
        console.warn('stream 错误', msg.code, msg.message);
        break;
      default:
        break;
    }
  }
}

export const stream = new Stream();
