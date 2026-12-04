// 主屏（技师听声的工作台）与副屏（只看画面的外接窗口）共用的同相位协议。
//
// 时钟权威始终在主屏：圈位由主屏 Web Audio 缓冲时钟推导（见 audition.js）。
// 副屏只持有主屏下发的“相位锚点”，用本地墙钟外推当前画格，
// 绝不自行计数画格或另起一圈——所以晚打开、从后台切回都能追上当前圈。

export const PROTOCOL_VERSION = 1;
export const CHANNEL_NAME = 'loopsill-screen-v1';
export const SNAPSHOT_STORAGE_KEY = 'loopsill-screen:snapshot:v1';
export const DESCRIPTOR_STORAGE_KEY = 'loopsill-screen:descriptor:v1';

// 与 audition.js 的 frameAt 同一口径：由有理画格边界二分当前格。
export function frameAt(boundaries, sample) {
  let first = 0;
  let last = boundaries.length - 1;
  while (last - first > 1) {
    const mid = (first + last) >>> 1;
    if (boundaries[mid] <= sample) first = mid;
    else last = mid;
  }
  return first;
}

// 把“一圈内的相对秒数”换算成输出画格索引。
export function frameFromPhase(plan, phaseSeconds, durationSeconds) {
  const fallbackDuration = plan.sample_count / 44100;
  const duration = Number.isFinite(durationSeconds) && durationSeconds > 0 ? durationSeconds : fallbackDuration;
  const ratio = Math.min(1, Math.max(0, phaseSeconds / duration));
  // 离散跳转的相位由 boundaries[i]/sample_count*duration 反算，浮点往返可能
  // 落在边界下方 1e-11 量级；加 1e-6 样本的微偏移，保持“边界属于其后一格”
  // （与 frameAt 中 boundaries[mid] <= sample 的口径一致）。帧宽约千余样本，
  // 该偏移不会越过任何真实画格边界。
  const sample = Math.min(plan.sample_count, ratio * plan.sample_count + 1e-6);
  return frameAt(plan.boundaries, sample);
}

// 依据锚点（主屏测量相位时的 Date.now 毫秒）外推此刻的圈相对秒。
// 暂停时相位静止；播放时按真实墙钟推进并对圈长取模。
export function phaseFromAnchor(anchor, nowMs = Date.now()) {
  if (!anchor) return 0;
  const duration = Number.isFinite(anchor.duration) && anchor.duration > 0
    ? anchor.duration
    : (anchor.sampleCount ? anchor.sampleCount / 44100 : 1);
  const base = ((anchor.phase % duration) + duration) % duration;
  if (!anchor.playing) return base;
  const elapsed = Math.max(0, (nowMs - anchor.at) / 1000);
  return ((base + elapsed) % duration + duration) % duration;
}

// 从拼页位图中绘制指定输出画格，主屏与副屏共用，保证取帧一致。
export function drawAtlasFrame(ctx, pages, info, index, canvas) {
  const {atlas, plan} = info;
  const safeIndex = Math.min(Math.max(0, index), plan.frame_count - 1);
  const page = Math.floor(safeIndex / atlas.per_sheet);
  const cell = safeIndex % atlas.per_sheet;
  const x = (cell % atlas.columns) * atlas.tile_width;
  const y = Math.floor(cell / atlas.columns) * atlas.tile_height;
  ctx.drawImage(
    pages[page], x, y, atlas.tile_width, atlas.tile_height,
    0, 0, canvas.width, canvas.height,
  );
}

export function descriptorKey(descriptor) {
  const s = descriptor.selection;
  return `${descriptor.captureId}:${s.start},${s.end},${s.overlap},${s.offset}`;
}

export function selectionQuery(selection) {
  return new URLSearchParams({
    start: String(selection.start),
    end: String(selection.end),
    overlap: String(selection.overlap),
    offset: String(selection.offset),
  }).toString();
}
