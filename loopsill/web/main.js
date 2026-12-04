import {capturePath, json, upload} from './api.js';
import {showCandidates, showMetrics, showSourceFrames} from './evidence.js';
import {readHistory, showHistory} from './history.js';
import {createPlayer, prepareAudio} from './audition.js';
import {drawWave} from './wave.js';

const $ = selector => document.querySelector(selector);
const picker = $('#capture');
const form = $('#selection');
const editable = ['start', 'end', 'overlap', 'offset'];
const screen = {capture: null, revision: 0, latest: 0, version: 0, busy: false, full: null, local: null};

function notice(message, error = false) {
  $('#notice').textContent = message;
  $('#notice').dataset.error = String(error);
}

function localNote(message, error = false) {
  $('#local-note').textContent = message;
  $('#local-note').dataset.error = String(error);
}

function controls() {
  const disabled = !screen.capture || screen.busy;
  $('#selection-controls').disabled = disabled;
  for (const action of ['measure', 'preview', 'save', 'scan-run']) $(`#${action}`).disabled = disabled;
  const hasFull = screen.full?.version === screen.version;
  const ready = Boolean(screen.local?.version === screen.version && screen.local.info);
  $('#local-play').disabled = !ready;
  $('#local-seek').disabled = !ready;
  $('#local-run').disabled = disabled;
  $('#local-check').disabled = disabled || !(hasFull || ready);
  $('#local-radius').disabled = disabled;
  picker.disabled = screen.busy;
  document.querySelectorAll('[data-demo], #upload button').forEach(button => { button.disabled = screen.busy; });
}

async function run(action) {
  if (screen.busy) return;
  screen.busy = true;
  controls();
  try {
    await action();
  } catch (error) {
    notice(error.message, true);
  } finally {
    screen.busy = false;
    controls();
  }
}

function choice() {
  const values = Object.fromEntries(editable.map(key => [key, form.elements[key].valueAsNumber]));
  if (Object.values(values).some(value => !Number.isInteger(value))) throw Error('请填写完整的整数选区');
  return values;
}

function radius() {
  const value = Number($('#local-radius').valueAsNumber);
  if (!Number.isInteger(value) || value < 1 || value > 32) throw Error('邻域格数须为 1 到 32 之间的整数');
  return value;
}

function revisionLabel() {
  $('#active-revision').textContent = screen.revision ? `第 ${screen.revision} 稿` : '未保存';
}

function invalidate(raw) {
  screen.version++;
  screen.full = null;
  screen.local = null;
  full.reset();
  local.reset();
  $('.local-block').dataset.stale = 'true';
  showMetrics(null);
  drawWave(null);
  showCandidates(null);
  showSourceFrames(screen.capture?.id, raw, screen.capture?.frame_count);
  revisionLabel();
  controls();
}

function fill(raw, revision = 0) {
  for (const key of editable) form.elements[key].value = raw?.[key] ?? '';
  screen.revision = revision;
  invalidate(raw);
}

async function refreshHistory() {
  const id = screen.capture.id;
  const data = await readHistory(id);
  if (screen.capture?.id !== id) return [];
  screen.latest = data.drafts[0]?.revision || 0;
  showHistory(data, draft => {
    if (screen.busy) return;
    fill(draft.selection, draft.revision);
    notice(`已打开第 ${draft.revision} 稿`);
  }, revision => run(async () => {
    await json(`${capturePath(id)}/handoffs`, {revision});
    await refreshHistory();
    notice(`第 ${revision} 稿已封存，可下载环带`);
  }));
  return data.drafts;
}

async function selectCapture(item) {
  screen.capture = item;
  screen.latest = 0;
  picker.value = item?.id || '';
  showHistory(null);
  if (!item) {
    $('#facts').textContent = '选择演示或登记画面与拾音。';
    fill(null);
    return;
  }
  const channels = item.channels === 2 ? '双声道' : '单声道';
  const fps = item.fps[1] === 1 ? item.fps[0] : item.fps.join('/');
  $('#facts').textContent = `${item.width} × ${item.height} · ${fps} 格/秒 · ${item.frame_count} 格 · ${item.sample_rate} Hz ${channels}`;
  fill(item.suggested);
  const drafts = await refreshHistory();
  const opening = drafts.length ? drafts[0].selection : item.suggested;
  if (drafts.length) fill(opening, drafts[0].revision);
  if (!opening) {
    notice('默认偏移下没有四格完整拾音，请检查偏移和素材');
    return;
  }
  // 工位一载入就先出接点邻域；完整预演留给「生成预演」再物化。
  notice(`已载入「${item.label}」，正在准备接点邻域…`);
  await prepareAudio().catch(() => {});
  await showLocal(opening, capturePath(item.id));
}

async function refreshPicker(selected) {
  const rows = await json('/api/captures');
  picker.replaceChildren(new Option('请选择素材', ''));
  for (const item of rows) picker.add(new Option(item.label, item.id));
  await selectCapture(rows.find(row => row.id === selected) || rows[0] || null);
}

async function measureSource(path, raw) {
  const version = screen.version;
  const [reading, waveform] = await Promise.all([
    json(`${path}/measure`, raw), json(`${path}/waveform`, {selection: raw, bins: 240}),
  ]);
  if (version === screen.version) {
    showMetrics(reading);
    drawWave(waveform);
  }
}

function playerQuery(raw, limit) {
  return new URLSearchParams(limit ? {...raw, radius: radius()} : raw);
}

async function loadFull(raw, path) {
  const version = screen.version;
  const info = await json(`${path}/preview`, raw);
  const player = screen.full = {version, info: null};
  const loaded = await full.load({
    audio: `${path}/preview/audio?${playerQuery(raw, false)}`,
    sheet: index => `${path}/preview/sheet/${index}?${playerQuery(raw, false)}`,
  }, info);
  if (!loaded || version !== screen.version) return null;
  player.info = info;
  return info;
}

async function loadLocal(raw, path) {
  const version = screen.version;
  const info = await json(`${path}/local`, {selection: raw, radius: radius()});
  // 局部声画自报所挂完整预演编号；与当前选区的完整编号对照，防止沿用上一稿偏移。
  const current = screen.full;
  if (current?.version === version && current.info?.id !== info.preview) {
    throw Error('局部声画与当前完整预演的选区或偏移不一致，请重新生成预演');
  }
  const player = screen.local = {version, selection: raw, radius: radius(), info: null};
  const loaded = await local.load({
    audio: `${path}/local/audio?${playerQuery(raw, true)}`,
    sheet: index => `${path}/local/sheet/${index}?${playerQuery(raw, true)}`,
  }, info);
  if (!loaded || version !== screen.version) return null;
  player.info = info;
  return info;
}

async function showLocal(raw, path) {
  // 局部优先：直接取接点邻域，不为一圈完整预演先付渲染代价。
  const info = await loadLocal(raw, path);
  if (!info) return;
  const selection = info.selection;
  $('#local-summary').textContent = `${info.frame_count} 格 · 末 ${info.tail_frames} + 首 ${info.head_frames} · ${(info.sample_count / info.sample_rate).toFixed(3)} 秒`;
  localNote(`接点邻域 [${selection.start}, ${selection.end}) 叠 ${selection.overlap} 格 · 偏移 ${selection.offset} · 挂在完整预演 ${info.preview.slice(0, 12)}…`);
  notice('接点邻域回放就绪，完整预演可稍后生成');
  controls();
}

const full = createPlayer({
  button: $('#play'), seek: $('#seek'), canvas: $('#projection'), empty: $('#projection-empty'),
  label: $('#playhead'), blend: $('#blend'), summary: $('#plan-summary'), idle: '等待生成',
  report: notice,
});
const local = createPlayer({
  button: $('#local-play'), seek: $('#local-seek'), canvas: $('#local-projection'),
  empty: $('#local-empty'), label: $('#local-playhead'), blend: $('#local-blend'),
  summary: $('#local-summary'), idle: '等待生成',
  report: message => localNote(message, true),
});

form.addEventListener('submit', event => event.preventDefault());
form.addEventListener('input', () => {
  screen.revision = 0;
  const frames = Object.fromEntries(editable.map(key => [key, form.elements[key].valueAsNumber]));
  invalidate(frames);
});
$('#local-radius').addEventListener('input', () => invalidate(Object.fromEntries(editable.map(key => [key, form.elements[key].valueAsNumber]))));
picker.addEventListener('change', () => run(async () => {
  const selected = picker.value;
  await selectCapture(selected ? await json(capturePath(selected)) : null);
}));
for (const button of document.querySelectorAll('[data-demo]')) {
  button.addEventListener('click', () => run(async () => {
    notice('正在生成声画素材…');
    const item = await json(`/api/demos/${button.dataset.demo}`, {});
    await refreshPicker(item.id);
  }));
}
$('#upload').addEventListener('submit', event => {
  event.preventDefault();
  run(async () => {
    notice('正在读取两份媒体文件…');
    const item = await upload(event.target);
    event.target.reset();
    $('.intake').open = false;
    await refreshPicker(item.id);
  });
});
$('#measure').addEventListener('click', () => run(async () => {
  await measureSource(capturePath(screen.capture.id), choice());
  notice('已更新亮度与各声道接点读数');
}));
$('#preview').addEventListener('click', () => run(async () => {
  notice('正在编排一圈画格和拾音…');
  await prepareAudio();
  const raw = choice();
  const path = capturePath(screen.capture.id);
  const info = await loadFull(raw, path);
  if (!info) return;
  const waveform = await json(`${path}/waveform`, {selection: raw, bins: 240});
  drawWave(waveform);
  showMetrics(info.before, info.after);
  notice('预演就绪，可播放或拖动画格');
  controls();
}));
$('#local-run').addEventListener('click', () => run(async () => {
  await prepareAudio();
  const raw = choice();
  await showLocal(raw, capturePath(screen.capture.id));
}));
$('#local-check').addEventListener('click', () => run(async () => {
  const raw = choice();
  const path = capturePath(screen.capture.id);
  const expected = screen.full?.version === screen.version ? screen.full.info?.id
    : screen.local?.version === screen.version ? screen.local.info?.preview : null;
  if (!expected) throw Error('请先生成完整预演或邻域回放，再做逐格核对');
  // 回到完整预演，逐格逐样本证明这段局部声画就是它的一部分。
  if (!screen.full?.info || screen.full.version !== screen.version) {
    const info = await loadFull(raw, path);
    if (!info) throw Error('完整预演未能生成，无法核对局部声画');
  }
  const report = await json(`${path}/local-check`, {selection: raw, radius: radius(), expected});
  const matched = report.frames.every(row => row.picture_match && row.sample_match);
  const span = report.frames.map(row => `第 ${row.index} 格 [${row.full[0]}, ${row.full[1]})`).join('；');
  localNote(`${matched ? '逐格逐样本一致' : '核对不一致'}：${report.frame_count} 格、${report.compared_samples} 样本对完整预演 ${report.preview.slice(0, 12)}…（${span}）`, !matched);
  notice(matched ? '局部声画与完整预演逐格逐样本一致' : '局部声画与完整预演存在差异', !matched);
}));
$('#save').addEventListener('click', () => run(async () => {
  const path = capturePath(screen.capture.id);
  try {
    const saved = await json(`${path}/drafts`, {selection: choice(), expected: screen.latest});
    screen.revision = saved.revision;
    revisionLabel();
    notice(`已保存第 ${saved.revision} 稿`);
  } finally {
    await refreshHistory();
  }
}));
$('#scan').addEventListener('submit', event => {
  event.preventDefault();
  run(async () => {
    const data = new FormData(event.target);
    const raw = choice();
    const path = capturePath(screen.capture.id);
    const result = await json(`${path}/scan`, {selection: raw, radius: Number(data.get('radius')), focus: data.get('focus')});
    showCandidates(result, selection => run(async () => {
      fill(selection);
      await measureSource(path, selection);
      notice('已采用候选区间');
    }));
    notice('已按接点差异排列等长候选');
  });
});
run(refreshPicker);
