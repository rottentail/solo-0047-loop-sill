import {capturePath, json} from './api.js';

const list = document.querySelector('#history');
const empty = document.querySelector('#history-empty');
const picker = document.querySelector('#freeze-pick');

export async function readHistory(id) {
  const path = capturePath(id);
  const [drafts, handoffs, branches] = await Promise.all([
    json(`${path}/drafts`), json(`${path}/handoffs`), json(`${path}/branches`),
  ]);
  return {drafts, handoffs, branches};
}

function branchBadge(draft) {
  const badge = document.createElement('span');
  const isMain = !draft.branch || draft.branch === 'main';
  badge.className = `branch-badge ${isMain ? 'badge-main' : 'badge-trial'}`;
  badge.textContent = isMain ? '日常线' : '试放';
  return badge;
}

function lineageText(draft) {
  const base = draft.base_revision ?? draft.lineage?.base_revision;
  if (!draft.branch || draft.branch === 'main') {
    return draft.parent_revision ? `接续第 ${draft.parent_revision} 稿` : '日常线首稿';
  }
  return base ? `源自旧第 ${base} 稿` : '试放分支';
}

function draftTag(draft) {
  if (!draft.branch || draft.branch === 'main') return '日常线';
  return `试放·${draft.branch_label || draft.branch}`;
}

export function fillFreezePicker(data) {
  if (!picker) return;
  const previous = picker.value;
  picker.replaceChildren();
  if (!data?.drafts?.length) {
    picker.add(new Option('保存稿本后可封存', ''));
    picker.disabled = true;
    return;
  }
  picker.disabled = false;
  for (const draft of data.drafts) {
    const frozen = data.handoffs?.some(item => item.revision === draft.revision);
    const text = `第 ${draft.revision} 稿 · ${draftTag(draft)} · 叠 ${draft.selection.overlap} 格${frozen ? ' · 已封存' : ''}`;
    picker.add(new Option(text, String(draft.revision)));
  }
  if (previous && [...picker.options].some(option => option.value === previous)) {
    picker.value = previous;
  }
}

export function selectedFreezeRevision() {
  const value = picker?.value;
  return value ? Number(value) : null;
}

function makeButton(text, onClick, className = '') {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = text;
  if (className) button.className = className;
  button.addEventListener('click', onClick);
  return button;
}

export function showHistory(data, handlers) {
  list.replaceChildren();
  empty.hidden = Boolean(data?.drafts.length);
  fillFreezePicker(data);
  if (!data) return;
  const {open, branch, freeze} = handlers;
  const frozen = new Map(data.handoffs.map(item => [item.revision, item]));

  const groups = new Map();
  for (const draft of data.drafts) {
    const key = draft.branch || 'main';
    if (!groups.has(key)) {
      groups.set(key, {meta: (data.branches || []).find(item => item.id === key), drafts: []});
    }
    groups.get(key).drafts.push(draft);
  }
  const ordered = [...groups.entries()].sort(([a, groupA], [b, groupB]) => {
    if (a === 'main') return -1;
    if (b === 'main') return 1;
    return Math.max(...groupB.drafts.map(draft => draft.revision))
      - Math.max(...groupA.drafts.map(draft => draft.revision));
  });

  for (const [branchId, group] of ordered) {
    const isMain = branchId === 'main';
    const head = document.createElement('li');
    head.className = 'branch-group-head';
    const title = document.createElement('strong');
    title.textContent = isMain ? '当前日常线（今天的日常版本）'
      : `试放分支 · ${group.meta?.label || group.drafts[0]?.branch_label || branchId}`;
    const source = document.createElement('span');
    source.className = 'branch-source';
    const base = group.meta?.base_revision ?? group.drafts[0]?.base_revision;
    source.textContent = isMain
      ? '同一素材的日常修订链'
      : base ? `基于旧第 ${base} 稿开启 · 来源可追溯` : '试放分支';
    head.append(title, source);
    list.append(head);

    for (const draft of group.drafts) {
      const item = document.createElement('li');
      item.className = 'history-draft';
      const description = document.createElement('span');
      description.className = 'draft-desc';
      const titleLine = document.createElement('span');
      titleLine.className = 'draft-title';
      const {start, end, overlap} = draft.selection;
      titleLine.append(branchBadge(draft),
        document.createTextNode(`第 ${draft.revision} 稿 · [${start}, ${end}) · 叠 ${overlap} 格`));
      const trace = document.createElement('span');
      trace.className = 'draft-lineage';
      trace.textContent = `${lineageText(draft)}${frozen.has(draft.revision) ? ' · 已封存交付' : ''}`;
      description.append(titleLine, trace);

      const actions = document.createElement('div');
      actions.className = 'button-row';
      actions.append(makeButton('打开', () => open(draft)));
      actions.append(makeButton('从此稿开试放', () => branch(draft), 'ghost'));
      const sealed = frozen.get(draft.revision);
      if (sealed) {
        const link = document.createElement('a');
        link.href = `/api/handoffs/${sealed.id}`;
        link.textContent = '下载环带';
        actions.append(link);
      } else {
        actions.append(makeButton('封存此稿', () => freeze(draft.revision)));
      }
      item.append(description, actions);
      list.append(item);
    }
  }
}
