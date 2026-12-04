// 副屏页面：只呈现画面。它是主屏时钟的跟随者——
// 每次绘制都由主屏下发的相位锚点外推得到画格，自身没有音频时钟、
// 没有画格计数器，也不会在打开时从第 0 格重新起圈。

import {json, loadImage} from './api.js';
import {
  PROTOCOL_VERSION,
  CHANNEL_NAME,
  SNAPSHOT_STORAGE_KEY,
  DESCRIPTOR_STORAGE_KEY,
  frameFromPhase,
  phaseFromAnchor,
  drawAtlasFrame,
  descriptorKey,
  selectionQuery,
} from './sync-protocol.js';

const canvas = document.querySelector('#screen-canvas');
const paint = canvas.getContext('2d');
const frameOutput = document.querySelector('#screen-frame');
const phaseOutput = document.querySelector('#screen-phase');
const sourceOutput = document.querySelector('#screen-source');
const statusBox = document.querySelector('#screen-status');
const statusText = document.querySelector('#screen-status-text');
const waiting = document.querySelector('#screen-waiting');

const params = new URLSearchParams(location.search);

let media = null;          // { info, pages }，与主屏 loadPlayer 同构
let descriptor = null;
let anchor = null;         // 主屏最近一次相位锚点 { playing, phase, at, duration, sampleCount }
let drawnIndex = -1;
let attachToken = 0;
let connected = false;

function setStatus(state, text) {
  if (statusBox) statusBox.dataset.state = state;
  if (statusText) statusText.textContent = text;
}

function readStored(key) {
  try {
    const raw = window.localStorage.getItem(key);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function numericParam(name, fallback = 0) {
  const value = Number(params.get(name));
  return Number.isFinite(value) ? value : fallback;
}

async function attach(next) {
  if (!next || !next.captureId || !next.selection) return;
  const token = ++attachToken;
  descriptor = next;
  sourceOutput.textContent = next.label ? `来源 ${next.label}` : `素材 ${next.captureId.slice(0, 8)}`;
  setStatus('syncing', '正在载入主屏同一圈拼页…');
  waiting.querySelector('span').textContent = '正在与主屏对齐当前圈位…';
  try {
    const selection = {
      start: Number(next.selection.start),
      end: Number(next.selection.end),
      overlap: Number(next.selection.overlap),
      offset: Number(next.selection.offset),
    };
    const info = await json(`/api/captures/${next.captureId}/preview`, selection);
    if (token !== attachToken) return;
    const query = selectionQuery(selection);
    const pages = [];
    for (let first = 0; first < info.atlas.sheets; first += 3) {
      const tasks = Array.from(
        {length: Math.min(3, info.atlas.sheets - first)},
        (_, offset) => loadImage(`/api/captures/${next.captureId}/preview/sheet/${first + offset}?${query}`),
      );
      pages.push(...await Promise.all(tasks));
    }
    if (token !== attachToken) return;
    media = {info, pages};
    canvas.width = info.atlas.tile_width;
    canvas.height = info.atlas.tile_height;
    drawnIndex = -1;
    document.body.dataset.ready = 'true';
    frameOutput.dataset.frame = '-1';
    drawCurrent(true);
    if (anchor) {
      setStatus(anchor.playing ? 'live' : 'paused',
        anchor.playing ? '主屏播放中 · 同相位跟随' : '主屏已暂停 · 同相位对齐');
    } else {
      setStatus('waiting', '拼页已载入，等待主屏圈位…');
    }
  } catch (error) {
    if (token === attachToken) {
      setStatus('waiting', `等待主屏预演（${error.message || '载入失败'}）`);
    }
  }
}

function applyEnvelope(envelope) {
  if (!envelope || envelope.v !== PROTOCOL_VERSION) return;
  if (envelope.descriptor) {
    if (!descriptor || descriptorKey(descriptor) !== descriptorKey(envelope.descriptor)) {
      void attach(envelope.descriptor);
    }
  } else if (envelope.kind === 'session') {
    // 主屏失效了旧预演：回到等待，不保留旧圈画面。
    attachToken += 1;
    media = null;
    descriptor = null;
    anchor = null;
    drawnIndex = -1;
    document.body.dataset.ready = 'false';
    paint.clearRect(0, 0, canvas.width, canvas.height);
    frameOutput.textContent = '— / — 格';
    frameOutput.dataset.frame = '-1';
    phaseOutput.textContent = '0.000s';
    setStatus('waiting', '等待主屏生成新的预演…');
    return;
  }
  if (envelope.state) {
    const discrete = envelope.kind === 'state' || envelope.kind === 'snapshot';
    anchor = {
      playing: Boolean(envelope.state.playing),
      phase: Number(envelope.state.phase) || 0,
      at: Number(envelope.at) || Date.now(),
      duration: envelope.state.duration,
      sampleCount: envelope.state.sampleCount,
      // 离散变化（拖动/接点/暂停/加入握手）携带主屏权威格号，立即精确落格；
      // 连续 tick 不覆盖，仍由相位外推。
      snapFrame: discrete && Number.isInteger(envelope.state.frame) ? envelope.state.frame : null,
    };
    connected = true;
    if (!media) {
      setStatus('syncing', '已收到主屏圈位，正在载入拼页…');
    } else {
      setStatus(anchor.playing ? 'live' : 'paused',
        anchor.playing ? '主屏播放中 · 同相位跟随' : '主屏已暂停 · 同相位对齐');
    }
    if (envelope.kind === 'state' || envelope.kind === 'snapshot') drawCurrent(true);
  }
}

function currentFrame() {
  if (!media || !anchor) return null;
  const phase = phaseFromAnchor(anchor);
  const index = frameFromPhase(media.info.plan, phase, anchor.duration);
  return {index, phase};
}

function drawCurrent(force = false) {
  const current = currentFrame();
  if (!current) return false;
  const {phase} = current;
  let index = current.index;
  if (force && anchor && Number.isInteger(anchor.snapFrame)) {
    index = Math.min(media.info.plan.frame_count - 1, Math.max(0, anchor.snapFrame));
    anchor.snapFrame = null; // 一次性权威落格，之后交给相位外推
  }
  if (force || index !== drawnIndex) {
    drawAtlasFrame(paint, media.pages, media.info, index, canvas);
    drawnIndex = index;
    canvas.dataset.frame = String(index);
    frameOutput.dataset.frame = String(index);
    frameOutput.textContent = `${index + 1} / ${media.info.plan.frame_count} 格`;
  }
  canvas.dataset.playing = String(anchor.playing);
  phaseOutput.textContent = `${phase.toFixed(3)}s`;
  return true;
}

// 副屏自己的绘制节奏可以是任意刷新率：画格只由相位函数决定，
// 与 rAF 频率无关，因此 24/30/60/120Hz 或后台节流都不影响对齐。
function renderLoop() {
  drawCurrent();
  requestAnimationFrame(renderLoop);
}

const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel(CHANNEL_NAME) : null;
if (channel) channel.addEventListener('message', (event) => applyEnvelope(event.data));

window.addEventListener('storage', (event) => {
  if (event.key === SNAPSHOT_STORAGE_KEY && event.newValue) {
    try { applyEnvelope(JSON.parse(event.newValue)); } catch { /* 忽略损坏快照 */ }
  } else if (event.key === DESCRIPTOR_STORAGE_KEY && event.newValue) {
    try {
      const stored = JSON.parse(event.newValue);
      if (stored?.descriptor) void attach(stored.descriptor);
    } catch { /* 忽略 */ }
  }
});

function announce(kind = 'hello') {
  if (channel) {
    try {
      channel.postMessage({v: PROTOCOL_VERSION, from: 'screen', kind, at: Date.now()});
    } catch { /* 通道不可用时靠 localStorage */ }
  }
}

// 从后台切回 / 页面重新可见 / 窗口重新聚焦：
// 先用本地最近快照立刻追位，再请主屏发权威快照纠正。
function resync() {
  const snapshot = readStored(SNAPSHOT_STORAGE_KEY);
  if (snapshot) applyEnvelope(snapshot);
  announce('resync');
  drawCurrent(true);
}
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') resync();
});
window.addEventListener('pageshow', resync);
window.addEventListener('focus', resync);

// 心跳让主屏知道副屏在线；同时周期性再请求一次快照，
// 防止任何一次握手消息丢失。
window.setInterval(() => announce('presence'), 2000);

// 启动：URL 参数（主屏“打开副屏”按钮）优先，否则读 localStorage 描述符。
const queryCapture = params.get('capture');
if (queryCapture) {
  void attach({
    captureId: queryCapture,
    label: params.get('label') || '',
    selection: {
      start: numericParam('start', 0),
      end: numericParam('end', 4),
      overlap: numericParam('overlap', 0),
      offset: numericParam('offset', 0),
    },
  });
} else {
  const storedDescriptor = readStored(DESCRIPTOR_STORAGE_KEY);
  if (storedDescriptor?.descriptor) void attach(storedDescriptor.descriptor);
}
announce('hello');
let helloTries = 0;
const helloTimer = window.setInterval(() => {
  if (connected || helloTries++ > 12) {
    window.clearInterval(helloTimer);
    return;
  }
  announce('hello');
}, 700);

requestAnimationFrame(renderLoop);

// 本机浏览器复核使用的只读钩子。
window.__screen = Object.freeze({
  protocol: PROTOCOL_VERSION,
  get ready() { return Boolean(media); },
  get frame() { return drawnIndex; },
  get frameCount() { return media?.info?.plan?.frame_count ?? null; },
  get connected() { return connected; },
  get visibility() { return document.visibilityState; },
  get state() {
    const current = currentFrame();
    return {
      ready: Boolean(media),
      connected,
      frame: drawnIndex,
      derivedFrame: current?.index ?? null,
      phase: current?.phase ?? null,
      playing: anchor?.playing ?? null,
      descriptor: descriptor ? descriptorKey(descriptor) : null,
      visibility: document.visibilityState,
    };
  },
  resync,
  announce: () => announce('hello'),
});
