import {capturePath, json} from './api.js';

const form = document.querySelector('#selection');
const strip = document.querySelector('#frame-strip');
const cueCanvas = document.querySelector('#cue-wave');
const cueCtx = cueCanvas.getContext('2d');
const frameReadout = document.querySelector('#cue-frame-readout');
const waveReadout = document.querySelector('#cue-wave-readout');
const markBody = document.querySelector('#mark-rows');
const markCount = document.querySelector('#mark-count');
const candidateBody = document.querySelector('#offset-candidates');
const resultBox = document.querySelector('#align-result');
const summaryBox = document.querySelector('#align-summary');
const statusBox = document.querySelector('#align-status');
const runButton = document.querySelector('#align-run');
const autoButton = document.querySelector('#align-auto');
const clearButton = document.querySelector('#align-clear');
const coverageBox = document.querySelector('#coverage');

const COLORS = {left: '#82d0be', right: '#eead77', knock: '#ffbb79', spike: '#ff8f7d', mark: '#82d0be'};

let state = null;
let generation = 0;
let busy = false;
let coverageTimer = null;

function setStatus(message, error = false) {
  statusBox.textContent = message || '';
  statusBox.dataset.error = String(error);
}

function signed(value) {
  return `${value > 0 ? '+' : ''}${value}`;
}

function readChoice() {
  const values = {};
  for (const key of ['start', 'end', 'overlap', 'offset']) {
    values[key] = form.elements[key].valueAsNumber;
    if (!Number.isInteger(values[key])) throw Error('请填写完整的整数选区（首格、末端、交叠、偏移）');
  }
  return values;
}

function clockSample(frame, item) {
  const [numerator, denominator] = item.fps;
  return Math.round(frame * item.sample_rate * denominator / numerator);
}

function updateButtons() {
  const hasCapture = Boolean(state);
  runButton.disabled = !hasCapture || busy || state.marks.length === 0;
  autoButton.disabled = !hasCapture || busy;
  clearButton.disabled = !hasCapture || busy || (state.marks.length === 0 && !state.result);
}

function renderCoverage(cov) {
  if (!cov) {
    coverageBox.dataset.state = 'idle';
    coverageBox.textContent = '载入素材后检查偏移覆盖';
    return;
  }
  coverageBox.dataset.state = cov.fit ? 'ok' : 'bad';
  if (cov.fit) {
    coverageBox.textContent = `覆盖完整：样本 [${cov.first_sample}, ${cov.end_sample}) / 拾音 ${cov.audio_frames}`
      + `（前余 ${cov.slack_before} · 后余 ${cov.slack_after}）— 当前选区可以完整预演`;
  } else {
    coverageBox.textContent = `覆盖不足：所需 [${cov.first_sample}, ${cov.end_sample})，拾音 [0, ${cov.audio_frames})`
      + `；${cov.reason || '区间越界'} — 当前选区无法完整预演`;
  }
}

export function coverageState() {
  return state?.coverage ?? null;
}

export function scheduleCoverage() {
  clearTimeout(coverageTimer);
  coverageTimer = setTimeout(refreshCoverage, 220);
}

async function refreshCoverage() {
  if (!state) {
    renderCoverage(null);
    return;
  }
  let choice;
  try {
    choice = readChoice();
  } catch (error) {
    coverageBox.dataset.state = 'idle';
    coverageBox.textContent = error.message;
    return;
  }
  const id = state.id;
  try {
    const cov = await json(`${capturePath(id)}/coverage`, choice);
    if (!state || state.id !== id) return;
    state.coverage = cov;
    renderCoverage(cov);
    if (state.result) renderCandidates(state.result);
  } catch (error) {
    coverageBox.dataset.state = 'bad';
    coverageBox.textContent = error.message;
  }
}

function buildStrip(item, evidence) {
  strip.replaceChildren();
  const flash = new Set(evidence.flash_frames || []);
  for (let frame = 0; frame < item.frame_count; frame += 1) {
    const cell = document.createElement('button');
    cell.type = 'button';
    cell.className = 'frame-cell' + (flash.has(frame) ? ' is-flash' : '');
    cell.dataset.frame = String(frame);
    cell.setAttribute('aria-label', `选择画格 ${frame}${flash.has(frame) ? '，检出灯亮' : ''}`);
    const img = document.createElement('img');
    img.loading = 'lazy';
    img.alt = '';
    img.src = `${capturePath(item.id)}/frame/${frame}`;
    img.addEventListener('error', () => {
      if (img.dataset.retried) return;
      img.dataset.retried = '1';
      setTimeout(() => { img.src = `${capturePath(item.id)}/frame/${frame}?retry=1`; }, 300);
    });
    const label = document.createElement('span');
    label.className = 'frame-index';
    label.textContent = String(frame);
    if (flash.has(frame)) {
      const dot = document.createElement('i');
      dot.className = 'flash-dot';
      dot.title = '检出灯亮爆发';
      label.append(dot);
    }
    cell.append(img, label);
    cell.addEventListener('click', () => armFrame(frame));
    strip.append(cell);
  }
}

function renderStripSelection() {
  strip.querySelectorAll('.frame-cell').forEach(cell => {
    cell.classList.toggle('armed', state && state.pending === Number(cell.dataset.frame));
  });
  if (!state || state.pending === null) {
    frameReadout.textContent = '未选择画格';
    return;
  }
  const isFlash = (state.evidence?.flash_frames || []).includes(state.pending);
  frameReadout.textContent = `待配对画格 ${state.pending}${isFlash ? ' · 检出灯亮' : ''}`;
}

function armFrame(frame) {
  if (!state) return;
  state.pending = frame;
  renderStripSelection();
  setStatus(`已选画格 ${frame}，请在下方波形上点击对应的敲击瞬态`);
}

function drawCueWave() {
  const ev = state?.evidence;
  const width = cueCanvas.width;
  const height = cueCanvas.height;
  cueCtx.clearRect(0, 0, width, height);
  cueCtx.fillStyle = '#10191f';
  cueCtx.fillRect(0, 0, width, height);
  if (!ev) {
    waveReadout.textContent = '';
    return;
  }
  waveReadout.textContent = `[0, ${ev.audio_frames}) 样本 · ${ev.sample_rate} Hz`;
  const bandHeight = height / ev.peaks.length;
  ev.peaks.forEach((bins, channel) => {
    const middle = (channel + .5) * bandHeight;
    cueCtx.strokeStyle = '#3b5660';
    cueCtx.lineWidth = 1;
    cueCtx.beginPath();
    cueCtx.moveTo(0, middle);
    cueCtx.lineTo(width, middle);
    cueCtx.stroke();
    cueCtx.strokeStyle = channel === 0 ? COLORS.left : COLORS.right;
    const scale = bandHeight * .40 / 32768;
    cueCtx.beginPath();
    bins.forEach(([low, high], index) => {
      const x = (index + .5) * width / bins.length;
      cueCtx.moveTo(x, middle - high * scale);
      cueCtx.lineTo(x, middle - low * scale + 1);
    });
    cueCtx.stroke();
  });
  for (const transient of ev.transients || []) {
    const x = transient.sample / ev.audio_frames * width;
    cueCtx.strokeStyle = transient.sided ? COLORS.spike : COLORS.knock;
    cueCtx.lineWidth = transient.sided ? 2.2 : 1.2;
    cueCtx.setLineDash(transient.sided ? [6, 4] : []);
    cueCtx.beginPath();
    cueCtx.moveTo(x, 3);
    cueCtx.lineTo(x, height - 3);
    cueCtx.stroke();
  }
  cueCtx.setLineDash([]);
  state.marks.forEach((mark, index) => {
    const x = mark.sample / ev.audio_frames * width;
    cueCtx.strokeStyle = COLORS.mark;
    cueCtx.lineWidth = 2;
    cueCtx.beginPath();
    cueCtx.moveTo(x, 0);
    cueCtx.lineTo(x, height);
    cueCtx.stroke();
    cueCtx.fillStyle = COLORS.mark;
    cueCtx.beginPath();
    cueCtx.arc(x, height - 12, 9, 0, Math.PI * 2);
    cueCtx.fill();
    cueCtx.fillStyle = '#0c151a';
    cueCtx.font = 'bold 11px sans-serif';
    cueCtx.textAlign = 'center';
    cueCtx.textBaseline = 'middle';
    cueCtx.fillText(String(index + 1), x, height - 12);
  });
}

function channelLabel(mark, item) {
  if (mark.channel === 0) return '左声道';
  if (mark.channel === 1) return item.channels === 2 ? '右声道' : '单声道';
  return item.channels === 2 ? '双声道敲击' : '单声道';
}

function renderMarks() {
  markBody.replaceChildren();
  markCount.textContent = String(state?.marks.length || 0);
  if (!state) return;
  state.marks.forEach((mark, index) => {
    const vote = Number.isInteger(mark.vote) ? mark.vote : mark.sample - clockSample(mark.frame, state.item);
    const row = markBody.insertRow();
    const cells = [String(index + 1), `画格 ${mark.frame}`, `样本 ${mark.sample}`,
      channelLabel(mark, state.item), signed(vote)];
    cells.forEach((text, column) => {
      const cell = row.insertCell();
      cell.textContent = text;
      if (column === 4) cell.className = 'vote-cell';
    });
    const action = row.insertCell();
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'link-button';
    remove.textContent = '删除';
    remove.addEventListener('click', () => {
      state.marks.splice(index, 1);
      renderMarks();
      drawCueWave();
      updateButtons();
      if (state.result) {
        state.result = null;
        resultBox.hidden = true;
      }
      setStatus('已删除一组证据，可重新点选或再次推算');
    });
    action.append(remove);
  });
  updateButtons();
}

function coverageBadge(cov) {
  const span = document.createElement('span');
  span.className = 'cov-badge' + (cov ? (cov.fit ? ' is-ok' : ' is-bad') : ' is-unknown');
  if (!cov) {
    span.textContent = '未检查';
    return span;
  }
  span.textContent = cov.fit ? `可完整预演（后余 ${cov.slack_after}）`
    : `不能完整预演（${cov.reason || '越界'}）`;
  span.title = `样本 [${cov.first_sample}, ${cov.end_sample}) / 拾音 ${cov.audio_frames}`;
  return span;
}

function tagChip(text, kind) {
  const chip = document.createElement('span');
  chip.className = `tag-chip tag-${kind}`;
  chip.textContent = text;
  return chip;
}

function renderCandidates(result) {
  resultBox.hidden = false;
  summaryBox.replaceChildren();
  const headline = document.createElement('p');
  headline.className = 'align-headline';
  const strong = document.createElement('strong');
  strong.textContent = `推荐拾音偏移 ${signed(result.recommended_offset)} 样本`;
  headline.append(strong, document.createTextNode(` · 共 ${result.candidates.length} 个有证据的候选`));
  summaryBox.append(headline);
  const ambiguity = result.ambiguity || {};
  const chips = document.createElement('div');
  chips.className = 'ambiguity-chips';
  if (ambiguity.echo) chips.append(tagChip(`开场近距双响 · 间隔 ${ambiguity.echo_gap_samples} 样本`, 'echo'));
  if (ambiguity.repeated_pulses) chips.append(tagChip(`重复脉冲周期 ≈ ${ambiguity.period_samples} 样本`, 'periodic'));
  if ((ambiguity.one_sided_spikes || []).length) {
    chips.append(tagChip(`右声道单边尖峰 × ${ambiguity.one_sided_spikes.length}（已排除配对）`, 'spike'));
  }
  if (chips.childNodes.length) summaryBox.append(chips);
  if (ambiguity.message) {
    const detail = document.createElement('p');
    detail.className = 'align-message muted';
    detail.textContent = ambiguity.message;
    summaryBox.append(detail);
  }

  candidateBody.replaceChildren();
  const currentOffset = form.elements.offset.valueAsNumber;
  for (const candidate of result.candidates) {
    const row = candidateBody.insertRow();
    const offsetCell = row.insertCell();
    const offsetLine = document.createElement('span');
    offsetLine.className = 'offset-value' + (candidate.recommended ? ' is-recommended' : '');
    offsetLine.textContent = `${signed(candidate.offset)}`;
    offsetCell.append(offsetLine, document.createTextNode(' 样本'));
    if (candidate.recommended) {
      const badge = document.createElement('span');
      badge.className = 'recommend-badge';
      badge.textContent = '推荐';
      offsetCell.append(badge);
    }
    row.insertCell().textContent = candidate.votes > 0 ? `${candidate.votes} 组` : '结构别名';
    row.insertCell().textContent = candidate.residual_rms === null ? '—' : candidate.residual_rms.toFixed(2);

    const sourceCell = row.insertCell();
    const tags = candidate.tags?.length ? candidate.tags : [candidate.kind];
    for (const tag of tags) {
      if (tag === 'evidence') sourceCell.append(tagChip('点选证据', 'evidence'));
      else if (tag === 'echo') sourceCell.append(tagChip(`回响副本 ${candidate.gap_samples ?? '?'}`, 'echo'));
      else if (tag === 'periodic') sourceCell.append(tagChip(`周期错位 ${candidate.period_samples ?? '?'}`, 'periodic'));
    }

    row.insertCell().append(coverageBadge(candidate.coverage));

    const actionCell = row.insertCell();
    const apply = document.createElement('button');
    apply.type = 'button';
    apply.textContent = Number.isInteger(currentOffset) && currentOffset === candidate.offset ? '当前偏移' : '改选并应用';
    apply.disabled = apply.textContent === '当前偏移';
    apply.addEventListener('click', () => applyOffset(candidate.offset));
    actionCell.append(apply);
  }
}

function applyOffset(offset) {
  form.elements.offset.value = String(offset);
  form.dispatchEvent(new Event('input', {bubbles: true}));
  if (state?.result) renderCandidates(state.result);
  setStatus(`已应用偏移 ${signed(offset)} 样本；请查看左侧“覆盖”状态确认当前选区能否完整预演`);
}

async function runAlign(autoMode) {
  if (!state || busy) return;
  let choice;
  try {
    choice = readChoice();
  } catch (error) {
    setStatus(error.message, true);
    return;
  }
  busy = true;
  updateButtons();
  setStatus(autoMode ? '正在自动拾取灯亮画格与敲击瞬态…' : '正在比对配对证据、聚类偏移并检查歧义…');
  const id = state.id;
  try {
    const body = {selection: choice};
    if (autoMode) {
      body.auto = true;
    } else {
      body.marks = state.marks.map(mark => {
        const item = {frame: mark.frame, sample: mark.sample};
        if (Number.isInteger(mark.channel)) item.channel = mark.channel;
        return item;
      });
    }
    const result = await json(`${capturePath(id)}/align`, body);
    if (!state || state.id !== id) return;
    state.result = result;
    if (autoMode) {
      state.marks = (result.marks || []).map(mark => ({
        frame: mark.frame, sample: mark.sample,
        channel: Number.isInteger(mark.channel) ? mark.channel : null,
        vote: mark.vote,
      }));
      state.pending = null;
      renderStripSelection();
    }
    renderMarks();
    renderCandidates(result);
    drawCueWave();
    setStatus(result.ambiguity?.message || `推荐偏移 ${signed(result.recommended_offset)} 样本`);
  } catch (error) {
    setStatus(error.message, true);
  } finally {
    busy = false;
    updateButtons();
  }
}

cueCanvas.addEventListener('click', event => {
  if (!state?.evidence) return;
  const rect = cueCanvas.getBoundingClientRect();
  // 画布位图映射到内容盒（扣除 1px 边框），用 clientWidth/clientLeft 换算避免采样偏移。
  const contentX = event.clientX - rect.left - cueCanvas.clientLeft;
  const xInternal = contentX * cueCanvas.width / cueCanvas.clientWidth;
  const evidence = state.evidence;
  let sample = Math.round(xInternal / cueCanvas.width * evidence.audio_frames);
  sample = Math.max(0, Math.min(evidence.audio_frames - 1, sample));
  const snapSamples = 12 * evidence.audio_frames / cueCanvas.clientWidth;
  let nearest = null;
  let nearestDistance = Infinity;
  for (const transient of evidence.transients || []) {
    const distance = Math.abs(transient.sample - sample);
    if (distance < nearestDistance) {
      nearestDistance = distance;
      nearest = transient;
    }
  }
  if (nearest && nearestDistance <= snapSamples) sample = nearest.sample;
  if (state.pending === null) {
    setStatus('请先在上方画格条点选一个“看见灯亮”的画格，再点波形');
    return;
  }
  const channel = nearest && nearest.channels.length === 1 ? nearest.channels[0] : null;
  state.marks.push({frame: state.pending, sample, channel});
  state.pending = null;
  renderStripSelection();
  renderMarks();
  drawCueWave();
  setStatus(`已配对画格 ${state.marks[state.marks.length - 1].frame} 与样本 ${sample}；继续点选下一组`);
});

runButton.addEventListener('click', () => runAlign(false));
autoButton.addEventListener('click', () => runAlign(true));
clearButton.addEventListener('click', () => {
  if (!state) return;
  state.marks = [];
  state.pending = null;
  state.result = null;
  resultBox.hidden = true;
  summaryBox.replaceChildren();
  renderStripSelection();
  renderMarks();
  drawCueWave();
  setStatus('已清空配对，可重新点选证据');
  renderCoverage(state.coverage);
});
form.addEventListener('input', scheduleCoverage);

export async function syncAlignment(item) {
  const token = ++generation;
  if (!item) {
    state = null;
    strip.replaceChildren();
    cueCtx.clearRect(0, 0, cueCanvas.width, cueCanvas.height);
    markBody.replaceChildren();
    markCount.textContent = '0';
    candidateBody.replaceChildren();
    resultBox.hidden = true;
    summaryBox.replaceChildren();
    frameReadout.textContent = '未选择画格';
    waveReadout.textContent = '';
    statusBox.textContent = '';
    coverageBox.dataset.state = 'idle';
    coverageBox.textContent = '选择素材后显示偏移覆盖';
    updateButtons();
    return;
  }
  state = {id: item.id, item, evidence: null, marks: [], pending: null, result: null, coverage: null};
  resultBox.hidden = true;
  summaryBox.replaceChildren();
  candidateBody.replaceChildren();
  markBody.replaceChildren();
  markCount.textContent = '0';
  strip.replaceChildren();
  const loading = document.createElement('span');
  loading.className = 'muted strip-loading';
  loading.textContent = '正在读取画格与瞬态…';
  strip.append(loading);
  frameReadout.textContent = '未选择画格';
  setStatus('');
  renderCoverage(null);
  updateButtons();
  try {
    const evidence = await json(`${capturePath(item.id)}/evidence`, {bins: 420});
    if (token !== generation || !state || state.id !== item.id) return;
    state.evidence = evidence;
    buildStrip(item, evidence);
    renderStripSelection();
    drawCueWave();
    scheduleCoverage();
  } catch (error) {
    if (token !== generation) return;
    strip.replaceChildren();
    setStatus(`取证面板读取失败：${error.message}`, true);
  }
}
