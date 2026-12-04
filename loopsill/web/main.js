import {capturePath, json, upload} from './api.js';
import {showCandidates, showMetrics, showSourceFrames} from './evidence.js';
import {readHistory, showHistory, selectedFreezeRevision} from './history.js';
import {loadPlayer, playerEvents, prepareAudio, resetPlayer} from './audition.js';
import {drawWave} from './wave.js';

const $ = selector => document.querySelector(selector);
const picker = $('#capture');
const form = $('#selection');
const lineBanner = $('#line-context');
const editable = ['start', 'end', 'overlap', 'offset'];
const MAIN_LINE = {branch: 'main', label: '当前日常线', kind: 'main', expected: 0, baseRevision: null};
const screen = {capture: null, revision: 0, latest: 0, version: 0, busy: false, line: {...MAIN_LINE}};

function notice(message, error = false) {
  $('#notice').textContent = message;
  $('#notice').dataset.error = String(error);
}

function renderLineBanner() {
  const line = screen.line;
  const anchor = line.expected ? `保存锚点：第 ${line.expected} 稿` : '保存锚点：尚无稿（首次保存为第 1 稿）';
  if (line.kind === 'trial') {
    lineBanner.textContent = `试放分支「${line.label}」 · ${line.baseRevision ? `基于旧第 ${line.baseRevision} 稿` : '来源稿待指定'} · ${anchor}`;
  } else {
    lineBanner.textContent = `当前日常线（今天的日常版本） · ${anchor}`;
  }
  lineBanner.hidden = false;
  $('#save').textContent = line.kind === 'trial' ? '保存试稿' : '保存新稿';
}

function controls() {
  const disabled = !screen.capture || screen.busy;
  $('#selection-controls').disabled = disabled;
  for (const action of ['measure', 'preview', 'save', 'scan-run']) $(`#${action}`).disabled = disabled;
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

function revisionLabel() {
  $('#active-revision').textContent = screen.revision ? `第 ${screen.revision} 稿` : '未保存';
}

function invalidate(raw) {
  screen.version++;
  resetPlayer();
  showMetrics(null);
  drawWave(null);
  showCandidates(null);
  showSourceFrames(screen.capture?.id, raw, screen.capture?.frame_count);
  revisionLabel();
}

function fill(raw, revision = 0) {
  for (const key of editable) form.elements[key].value = raw?.[key] ?? '';
  screen.revision = revision;
  invalidate(raw);
}

function branchAnchor(data, branchId) {
  const meta = (data?.branches || []).find(item => item.id === branchId);
  if (meta) return meta.anchor_revision;
  if (branchId === 'main') {
    return data?.drafts?.filter(draft => (draft.branch || 'main') === 'main')[0]?.revision || 0;
  }
  return 0;
}

function openDraft(draft, data) {
  fill(draft.selection, draft.revision);
  const branchId = draft.branch || 'main';
  const meta = (data.branches || []).find(item => item.id === branchId);
  screen.line = {
    branch: branchId,
    label: draft.branch_label || meta?.label || (branchId === 'main' ? '当前日常线' : branchId),
    kind: draft.kind || (branchId === 'main' ? 'main' : 'trial'),
    expected: branchAnchor(data, branchId),
    baseRevision: draft.base_revision ?? meta?.base_revision ?? null,
  };
  renderLineBanner();
  notice(`已打开第 ${draft.revision} 稿并载入其选区；保存将追加到「${screen.line.label}」当前锚点之后`);
}

async function openTrialBranch(draft) {
  const path = capturePath(screen.capture.id);
  const branch = await json(`${path}/branches`, {
    base_revision: draft.revision,
    label: `试放 · 基于第 ${draft.revision} 稿`,
  });
  screen.line = {
    branch: branch.id, label: branch.label, kind: 'trial',
    expected: branch.anchor_revision, baseRevision: branch.base_revision,
  };
  fill(draft.selection, draft.revision);
  renderLineBanner();
  await refreshHistory();
  notice(`已从旧第 ${draft.revision} 稿开启试放分支「${branch.label}」：改好新交叠后点「保存试稿」，历史会保留来源链`);
}

async function freezeRevision(revision) {
  await json(`${capturePath(screen.capture.id)}/handoffs`, {revision});
  await refreshHistory();
  notice(`已按明确选择封存第 ${revision} 稿，可在历史中下载环带`);
}

async function refreshHistory() {
  const id = screen.capture.id;
  const data = await readHistory(id);
  if (screen.capture?.id !== id) return data;
  screen.latest = data.drafts[0]?.revision || 0;
  showHistory(data, {
    open: draft => {
      if (screen.busy) return;
      openDraft(draft, data);
    },
    branch: draft => run(() => openTrialBranch(draft)),
    freeze: revision => run(() => freezeRevision(revision)),
  });
  return data;
}

async function selectCapture(item) {
  screen.capture = item;
  screen.latest = 0;
  picker.value = item?.id || '';
  showHistory(null);
  if (!item) {
    $('#facts').textContent = '选择演示或登记画面与拾音。';
    screen.line = {...MAIN_LINE};
    lineBanner.hidden = true;
    fill(null);
    return;
  }
  const channels = item.channels === 2 ? '双声道' : '单声道';
  const fps = item.fps[1] === 1 ? item.fps[0] : item.fps.join('/');
  $('#facts').textContent = `${item.width} × ${item.height} · ${fps} 格/秒 · ${item.frame_count} 格 · ${item.sample_rate} Hz ${channels}`;
  fill(item.suggested);
  const data = await refreshHistory();
  const mainDrafts = (data?.drafts || []).filter(draft => (draft.branch || 'main') === 'main');
  if (mainDrafts.length) {
    fill(mainDrafts[0].selection, mainDrafts[0].revision);
    screen.line = {...MAIN_LINE, expected: branchAnchor(data, 'main')};
  } else {
    screen.line = {...MAIN_LINE};
  }
  renderLineBanner();
  notice(item.suggested || data?.drafts?.length ? `已载入「${item.label}」` : '默认偏移下没有四格完整拾音，请检查偏移和素材');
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

form.addEventListener('submit', event => event.preventDefault());
form.addEventListener('input', () => {
  screen.revision = 0;
  const frames = Object.fromEntries(editable.map(key => [key, form.elements[key].valueAsNumber]));
  invalidate(frames);
});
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
  const info = await json(`${path}/preview`, raw);
  await loadPlayer(path, info, raw);
  const waveform = await json(`${path}/waveform`, {selection: raw, bins: 240});
  drawWave(waveform);
  showMetrics(info.before, info.after);
  notice('预演就绪，可播放或拖动画格');
}));
$('#save').addEventListener('click', () => run(async () => {
  const path = capturePath(screen.capture.id);
  const line = screen.line;
  let saved;
  try {
    saved = await json(`${path}/drafts`, {
      selection: choice(), expected: line.expected, branch: line.branch,
    });
    screen.revision = saved.revision;
    line.expected = saved.revision;
    if (saved.branch && saved.branch !== 'main') {
      line.kind = 'trial';
      line.label = saved.branch_label || line.label;
      line.baseRevision = saved.base_revision ?? line.baseRevision;
    } else {
      line.kind = 'main';
      line.label = '当前日常线';
      line.baseRevision = null;
    }
    revisionLabel();
    renderLineBanner();
    notice(saved.branch && saved.branch !== 'main'
      ? `已保存试稿第 ${saved.revision} 稿（分支「${saved.branch_label}」，源自旧第 ${saved.base_revision} 稿）；历史中与日常线后代分别可辨`
      : `已保存当前稿第 ${saved.revision} 稿（当前日常线）`);
  } finally {
    const data = await refreshHistory();
    // 无论成功还是 409，都把本页锚点对齐到该分支的最新稿，便于对照后重试
    line.expected = branchAnchor(data, line.branch);
    renderLineBanner();
  }
}));
$('#freeze-pick-button').addEventListener('click', () => run(async () => {
  const revision = selectedFreezeRevision();
  if (!revision) throw Error('请先在历史中明确选择要封存的稿本');
  await freezeRevision(revision);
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
playerEvents(notice);
run(refreshPicker);
