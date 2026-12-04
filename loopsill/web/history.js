import {capturePath, json} from './api.js';

const list = document.querySelector('#history');
const empty = document.querySelector('#history-empty');

export async function readHistory(id) {
  const path = capturePath(id);
  const [drafts, handoffs] = await Promise.all([json(`${path}/drafts`), json(`${path}/handoffs`)]);
  return {drafts, handoffs};
}

function provenanceBadge(draft) {
  if (!draft.origin_label) return null;
  const badge = document.createElement('span');
  badge.className = 'origin-badge';
  badge.textContent = `出处 ${draft.origin_label} · 原第 ${draft.origin_revision} 稿`;
  badge.title = `来自离线工位 ${draft.origin}`;
  return badge;
}

export function showHistory(data, open, freeze) {
  list.replaceChildren();
  empty.hidden = Boolean(data?.drafts.length);
  if (!data) return;
  const frozen = new Map(data.handoffs.map(item => [item.revision, item]));
  for (const draft of data.drafts) {
    const item = document.createElement('li');
    const info = document.createElement('div');
    info.className = 'history-info';
    const description = document.createElement('span');
    const {start, end, overlap, offset} = draft.selection;
    description.textContent = `第 ${draft.revision} 稿 · [${start}, ${end}) · 叠 ${overlap} 格 · 偏移 ${offset} 样本`;
    info.append(description);
    const badge = provenanceBadge(draft);
    if (badge) info.append(badge);
    const actions = document.createElement('div');
    actions.className = 'button-row';
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = '打开';
    button.addEventListener('click', () => open(draft));
    actions.append(button);
    if (frozen.has(draft.revision)) {
      const link = document.createElement('a');
      link.href = `/api/handoffs/${frozen.get(draft.revision).id}`;
      link.textContent = '下载环带';
      actions.append(link);
    } else {
      const seal = document.createElement('button');
      seal.type = 'button';
      seal.textContent = '封存';
      seal.addEventListener('click', () => freeze(draft.revision));
      actions.append(seal);
    }
    item.append(info, actions);
    list.append(item);
  }
}
