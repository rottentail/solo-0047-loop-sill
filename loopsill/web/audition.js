import {loadImage, request} from './api.js';
import {screenMaster} from './screen-link.js';

const button = document.querySelector('#play');
const seek = document.querySelector('#seek');
const canvas = document.querySelector('#projection');
const paint = canvas.getContext('2d');
const empty = document.querySelector('#projection-empty');
const label = document.querySelector('#playhead');
const blend = document.querySelector('#blend');
const summary = document.querySelector('#plan-summary');
const openScreenButton = document.querySelector('#open-screen');
const contactButton = document.querySelector('#next-contact');
const screenLink = document.querySelector('#screen-link');

let context, node, animation, media, anchor, position;
let generation = 0;
let lastIndex = -1;
let currentPath = null;
let currentDescriptor = null;
let secondaryWindow = null;

function frameAt(boundaries, sample) {
  let first = 0;
  let last = boundaries.length - 1;
  while (last - first > 1) {
    const mid = (first + last) >>> 1;
    if (boundaries[mid] <= sample) first = mid;
    else last = mid;
  }
  return first;
}

function frameForPhase(phase) {
  const p = media.info.plan;
  const sample = phase / media.buffer.duration * p.sample_count;
  return frameAt(p.boundaries, Math.min(sample + 1e-6, p.sample_count));
}

function secondsForFrame(index) {
  return media.info.plan.boundaries[index] / media.info.plan.sample_count * media.buffer.duration;
}

function syncState(phase, frame, playing) {
  return {
    playing,
    phase,
    frame,
    duration: media.buffer.duration,
    sampleCount: media.info.plan.sample_count,
  };
}

function contactMarkers() {
  const plan = media.info.plan;
  const markers = new Set([0, plan.frame_count - 1]);
  if (plan.overlap_at !== null && plan.overlap_at !== undefined) markers.add(plan.overlap_at);
  return [...markers].sort((a, b) => a - b);
}

function render(index) {
  const {atlas, plan} = media.info;
  const page = Math.floor(index / atlas.per_sheet);
  const cell = index % atlas.per_sheet;
  const x = cell % atlas.columns * atlas.tile_width;
  const y = Math.floor(cell / atlas.columns) * atlas.tile_height;
  paint.drawImage(media.pages[page], x, y, atlas.tile_width, atlas.tile_height, 0, 0, canvas.width, canvas.height);
  seek.value = index;
  lastIndex = index;
  const shot = plan.frames[index];
  label.textContent = `${index + 1} / ${plan.frame_count} 格 · 源 ${shot.tail}${shot.head === null ? '' : ` ↔ ${shot.head}`}`;
  blend.hidden = shot.head === null;
  contactButton.dataset.frame = String(index);
}

function currentPosition() {
  if (!node) return position;
  const duration = media.buffer.duration;
  return ((context.currentTime - anchor) % duration + duration) % duration;
}

function showTime() {
  if (!node) return;
  const p = media.info.plan;
  const phase = currentPosition();
  const sample = phase / media.buffer.duration * p.sample_count;
  const index = frameAt(p.boundaries, sample);
  render(index);
  // 主屏是唯一时钟权威：逐帧把音频时钟相位发给副屏。
  screenMaster.publish(syncState(phase, index, true), 'tick');
  animation = requestAnimationFrame(showTime);
}

// 停下音频节点但保留当前圈相位（拖动重启也走这里）。
function halt() {
  if (!node) return;
  position = currentPosition();
  node.stop();
  node.disconnect();
  node = null;
  cancelAnimationFrame(animation);
  button.textContent = '播放';
}

function stop() {
  halt();
  if (media) {
    // 以停下瞬间的音频时钟相位为准补绘一帧，保证主屏画布、播放头读数
    // 与发给副屏的权威格号完全一致（rAF 最后一帧可能早于点击一帧）。
    const index = frameForPhase(position);
    render(index);
    screenMaster.publish(syncState(position, index, false), 'state');
  }
}

function start() {
  node = context.createBufferSource();
  node.buffer = media.buffer;
  node.loop = true;
  node.connect(context.destination);
  anchor = context.currentTime - position;
  node.start(0, position);
  button.textContent = '暂停';
  showTime();
  screenMaster.publish(syncState(position, frameForPhase(position), true), 'state');
}

export function prepareAudio() {
  const AudioClock = window.AudioContext || window.webkitAudioContext;
  if (!AudioClock) throw Error('浏览器不支持音频时钟');
  context ??= new AudioClock();
  return context.resume();
}

function setTransportEnabled(enabled) {
  seek.disabled = button.disabled = !enabled;
  openScreenButton.disabled = contactButton.disabled = !enabled;
}

export function resetPlayer() {
  generation++;
  halt();
  media = null;
  position = 0;
  lastIndex = -1;
  currentDescriptor = null;
  screenMaster.clearDescriptor();
  paint.clearRect(0, 0, canvas.width, canvas.height);
  empty.hidden = false;
  blend.hidden = true;
  setTransportEnabled(false);
  label.textContent = '—';
  summary.textContent = '等待生成';
  contactButton.dataset.markers = '';
  contactButton.dataset.frame = '-1';
}

export async function loadPlayer(path, info, choice) {
  const active = ++generation;
  currentPath = path;
  const captureId = path.split('/').pop();
  const query = new URLSearchParams(choice);
  const sound = request(`${path}/preview/audio?${query}`).then(response => response.arrayBuffer());
  const pages = [];
  // 每次加载少量拼页，保留其他工位操作的并发空间。
  const pictures = (async () => {
    for (let first = 0; first < info.atlas.sheets; first += 3) {
      if (active !== generation) return;
      const tasks = Array.from({length: Math.min(3, info.atlas.sheets - first)}, (_, offset) =>
        loadImage(`${path}/preview/sheet/${first + offset}?${query}`));
      pages.push(...await Promise.all(tasks));
    }
  })();
  const [audio] = await Promise.all([sound, pictures]);
  if (active !== generation) return;
  const buffer = await context.decodeAudioData(audio);
  if (active !== generation) return;
  media = {buffer, pages, info};
  position = 0;
  canvas.width = info.atlas.tile_width;
  canvas.height = info.atlas.tile_height;
  empty.hidden = true;
  seek.max = info.plan.frame_count - 1;
  setTransportEnabled(true);
  summary.textContent = `每圈 ${info.plan.frame_count} 格 · ${(info.plan.sample_count / info.sample_rate).toFixed(3)} 秒`;
  const markers = contactMarkers();
  contactButton.dataset.markers = markers.join(',');
  contactButton.title = `跳到下一个接点格：${markers.map(i => i + 1).join(' → ')}（圈首／交叠起点／圈末）`;
  render(0);
  currentDescriptor = {
    captureId,
    label: document.querySelector('#capture')?.selectedOptions[0]?.textContent || '',
    selection: {
      start: Number(choice.start),
      end: Number(choice.end),
      overlap: Number(choice.overlap),
      offset: Number(choice.offset),
    },
  };
  // 先落描述符再发首帧快照：晚打开的副屏可从 localStorage 立即追位。
  screenMaster.setDescriptor(currentDescriptor);
  screenMaster.publish(syncState(0, 0, false), 'state');
}

function openSecondaryScreen() {
  if (!currentDescriptor) return;
  if (secondaryWindow && !secondaryWindow.closed) {
    secondaryWindow.focus();
    return;
  }
  const d = currentDescriptor;
  const query = new URLSearchParams({
    capture: d.captureId,
    label: d.label,
    start: String(d.selection.start),
    end: String(d.selection.end),
    overlap: String(d.selection.overlap),
    offset: String(d.selection.offset),
  });
  secondaryWindow = window.open(
    `/screen?${query.toString()}`,
    'loopsill-secondary-screen',
    'width=1024,height=576,left=140,top=100',
  );
  if (!secondaryWindow) {
    return false;
  }
  return true;
}

function jumpNextContact() {
  if (!media) return;
  const current = Number(seek.value);
  const markers = contactMarkers();
  const target = markers.find(marker => marker > current) ?? markers[0];
  seek.value = String(target);
  // 复用拖动链路：停下、落到精确相位、立即广播，播放中则原地重启时钟。
  seek.dispatchEvent(new Event('input', {bubbles: true}));
}

export function playerEvents(report) {
  button.addEventListener('click', async () => {
    if (node) {
      stop();
      return;
    }
    const active = generation;
    try {
      await prepareAudio();
      if (active === generation && media && !node) start();
    } catch (error) {
      report(error.message, true);
    }
  });
  seek.addEventListener('input', () => {
    if (!media) return;
    const running = Boolean(node);
    halt();
    const index = Number(seek.value);
    position = secondsForFrame(index);
    render(index);
    screenMaster.publish(syncState(position, index, running), 'state');
    if (running) start();
  });
  contactButton.addEventListener('click', () => {
    if (!media) return;
    jumpNextContact();
    report(`已跳到下一接点（第 ${Number(seek.value) + 1} 格），副屏同步跟随`);
  });
  openScreenButton.addEventListener('click', () => {
    const opened = openSecondaryScreen();
    if (opened === false) report('浏览器拦截了副屏窗口，请允许弹出窗口后重试', true);
  });
  screenMaster.addPresenceListener((present) => {
    screenLink.dataset.state = present ? 'on' : 'off';
    screenLink.textContent = present ? '副屏已连接' : '副屏未开';
  });

  // 本机浏览器复核与外部自检读取的只读工作台状态。
  window.__loopSill = Object.freeze({
    get hasMedia() { return Boolean(media); },
    get playing() { return Boolean(node); },
    get frame() { return lastIndex; },
    get frameCount() { return media?.info?.plan?.frame_count ?? null; },
    get markers() { return media ? contactMarkers() : []; },
    get phase() { return media ? (node ? currentPosition() : position) : null; },
    get liveFrame() {
      if (!media) return null;
      return frameForPhase(node ? currentPosition() : position);
    },
    get duration() { return media?.buffer?.duration ?? null; },
    get screenPresent() { return screenMaster.screenPresent; },
    get descriptor() { return currentDescriptor ? currentDescriptorKey() : null; },
    get descriptorData() { return currentDescriptor; },
    openScreen: openSecondaryScreen,
    nextContact: jumpNextContact,
  });
}

function currentDescriptorKey() {
  const s = currentDescriptor.selection;
  return `${currentDescriptor.captureId}:${s.start},${s.end},${s.overlap},${s.offset}`;
}
