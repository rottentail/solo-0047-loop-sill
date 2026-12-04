// 主屏侧的副屏链路：广播权威相位、响应副屏的加入/重连请求，
// 并把最近快照写入 localStorage，供晚打开的副屏在握手前立刻追位。
// 纯传输与状态留存，时钟数值全部由 audition.js 的音频时钟提供。

import {
  PROTOCOL_VERSION,
  CHANNEL_NAME,
  SNAPSHOT_STORAGE_KEY,
  DESCRIPTOR_STORAGE_KEY,
} from './sync-protocol.js';

function storage() {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

class ScreenMasterLink {
  constructor() {
    this.channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel(CHANNEL_NAME) : null;
    this.descriptor = null;
    this.latest = null;
    this.seq = 0;
    this.lastPersist = 0;
    this.screenPresent = false;
    this.lastSeen = 0;
    this.presenceListeners = new Set();

    if (this.channel) {
      this.channel.addEventListener('message', (event) => {
        const msg = event.data;
        if (!msg || msg.v !== PROTOCOL_VERSION || msg.from !== 'screen') return;
        if (msg.kind === 'hello' || msg.kind === 'resync') {
          this.markPresent();
          this.sendSnapshot();
        } else if (msg.kind === 'presence') {
          this.markPresent();
        }
      });
    }

    // 副屏关闭后 presence 心跳停止，据此更新“副屏在线”指示。
    this.staleTimer = window.setInterval(() => {
      const present = this.lastSeen && Date.now() - this.lastSeen < 5000;
      if (present !== this.screenPresent) this.markPresence(present);
    }, 1000);
  }

  addPresenceListener(listener) {
    this.presenceListeners.add(listener);
    listener(this.screenPresent);
  }

  markPresent() {
    this.lastSeen = Date.now();
    this.markPresence(true);
  }

  markPresence(present) {
    if (this.screenPresent === present) return;
    this.screenPresent = present;
    for (const listener of this.presenceListeners) listener(present);
  }

  post(message) {
    if (!this.channel) return;
    try {
      this.channel.postMessage(message);
    } catch {
      // 通道不可用时仍有 localStorage 快照路径。
    }
  }

  writeSnapshot(state, at) {
    const store = storage();
    if (!store || !this.descriptor || !state) return;
    this.lastPersist = at;
    try {
      store.setItem(SNAPSHOT_STORAGE_KEY, JSON.stringify({
        v: PROTOCOL_VERSION, at, descriptor: this.descriptor, state,
      }));
    } catch {
      // 存储配额或隐私模式下忽略：BroadcastChannel 仍是主路径。
    }
  }

  // 预演就绪或切换选区后调用：副屏据此加载同一圈拼页。
  setDescriptor(descriptor) {
    this.descriptor = descriptor;
    const store = storage();
    if (store) {
      try {
        store.setItem(DESCRIPTOR_STORAGE_KEY, JSON.stringify({
          v: PROTOCOL_VERSION, at: Date.now(), descriptor,
        }));
      } catch { /* 同上 */ }
    }
    this.post({
      v: PROTOCOL_VERSION, from: 'main', kind: 'session',
      seq: ++this.seq, at: Date.now(), descriptor,
    });
    this.sendSnapshot();
  }

  // 选区失效/重置预演时调用：副屏回到等待状态，不保留旧圈。
  clearDescriptor() {
    this.descriptor = null;
    this.latest = null;
    const store = storage();
    if (store) {
      try {
        store.removeItem(SNAPSHOT_STORAGE_KEY);
        store.removeItem(DESCRIPTOR_STORAGE_KEY);
      } catch { /* 忽略 */ }
    }
    this.post({
      v: PROTOCOL_VERSION, from: 'main', kind: 'session',
      seq: ++this.seq, at: Date.now(), descriptor: null,
    });
  }

  // state: { playing, phase, frame, duration, sampleCount }
  // kind: 'tick'（逐帧心跳）或 'state'（播放/暂停/拖动/跳转等离散变化）。
  publish(state, kind = 'tick') {
    this.latest = state;
    const at = Date.now();
    const message = {
      v: PROTOCOL_VERSION, from: 'main', kind,
      seq: ++this.seq, at, descriptor: this.descriptor, state,
    };
    this.post(message);
    if (kind === 'state') {
      this.writeSnapshot(state, at);
    } else if (at - this.lastPersist >= 200) {
      this.writeSnapshot(state, at);
    }
  }

  // 副屏加入或请求重连时，回送完整描述符与当前权威状态。
  sendSnapshot() {
    if (!this.descriptor) return;
    const at = Date.now();
    this.post({
      v: PROTOCOL_VERSION, from: 'main', kind: 'snapshot',
      seq: ++this.seq, at, descriptor: this.descriptor, state: this.latest,
    });
    if (this.latest) this.writeSnapshot(this.latest, at);
  }
}

export const screenMaster = new ScreenMasterLink();
