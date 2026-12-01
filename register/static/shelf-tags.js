'use strict';

let shelfWorkspace;

function shelfSession() {
  const key = 'keep:shelf-scan:' + (state.demo ? 'demo:' : 'store:') + state.user.id;
  if (shelfWorkspace?.key === key) return shelfWorkspace;
  let draft;
  try {
    draft = JSON.parse(sessionStorage.getItem(key));
  } catch {
    // The scanner also works in a browser with session storage disabled.
  }
  shelfWorkspace = { key, draft: draft || {}, overview: null, loadError: '', loading: false, busy: false };
  return shelfWorkspace;
}

function saveShelfDraft(flow) {
  try {
    sessionStorage.setItem(flow.key, JSON.stringify(flow.draft));
  } catch {
    // Keep the in-memory draft when the browser cannot store it.
  }
}

function shelfCardId(value) {
  const scope = state.demo ? '/demo' : '/store';
  const text = value.trim();
  let id = text;
  if (!/^(TK|CC)-[0-9A-F]{16}$/i.test(text)) {
    let url;
    try {
      url = new URL(text, location.origin);
    } catch {
      throw Error('Scan the card’s Keep QR or type its full inventory ID.');
    }
    if (url.origin !== location.origin || url.username || url.password ||
        !['/', scope].includes(url.pathname) || url.hash ||
        url.searchParams.size !== 1 || !url.searchParams.has('card')) {
      throw Error('Use a card label from this Keep workspace, or type its inventory ID.');
    }
    id = url.searchParams.get('card');
    if (!/^(TK|CC)-[0-9A-F]{16}$/i.test(id)) {
      throw Error('Scan the card’s Keep QR or type its full inventory ID.');
    }
  }
  return id.toUpperCase();
}

function shelfTagId(value) {
  const text = value.trim().toUpperCase();
  const direct = /^(?:NEMR)?([0-9A-F]{8})$/.exec(text);
  if (direct) return direct[1];
  if (/^FF:FF(?::[0-9A-F]{2}){4}$/.test(text)) return text.slice(6).split(':').join('');
  throw Error('Scan the eight-character code on the Picksmart tag, or type it here.');
}

function shelfForm(flow) {
  const { cardId, code = '' } = flow.draft;
  const caption = cardId ? '2. Scan shelf tag' : '1. Scan card';
  const demoCard = state.demo && !cardId && cards().find((card) => statusOf(card) === 'in_stock');
  const example = state.demo && cardId ? ' Try A1B2C3D4 in the demo.' : '';
  return `<form data-form="shelf-scan" class="shelf-scan">
    ${input('code', caption, { value: code, required: true, attrs: 'id="shelf-code" maxlength="512" autocomplete="off" spellcheck="false" autocapitalize="off"',
      hint: cardId ? 'Use the barcode on the tag or enter its eight-character ID.' + example
        : 'Scan the QR on the card sleeve or enter its inventory ID.' + (demoCard ? ' Try ' + demoCard.id + ' in the demo.' : '') })}
    <div class="shelf-buttons"><button type="submit" class="btn primary" ${flow.busy ? 'disabled' : ''}>${cardId ? 'Assign tag' : 'Use card'}</button>
    ${cardId ? btn('Cancel', 'shelf-cancel', '', 'secondary', flow.busy ? 'disabled' : '') : ''}</div>
    <div class="form-error" role="alert" hidden></div>
  </form>`;
}

function shelfPreview(flow) {
  const { cardId, lastTag } = flow.draft;
  const tag = flow.overview?.tags.find((item) => item.tag_id === lastTag);
  const card = cardId ? findCard(cardId) : tag;
  if (!card?.name) return '<p class="shelf-hint">Scan a card to preview its shelf price.</p>';
  const copy = cardId || tag.card_id;
  const detail = card.kind === 'graded' ? [card.grading_company, card.grade].filter(Boolean).join(' ') : card.condition;
  const status = cardId ? 'Ready for the tag scan' : shelfStatus(tag, flow.overview.mode);
  return `<div class="shelf-preview"><div class="shelf-paper">
    <b>${esc(money(card.price_cents))}</b>
    <strong>${esc(card.name)}</strong><small>${esc(detail)}</small></div>
    <div class="shelf-caption"><strong>${esc(status)}</strong><small>${esc(copy)}</small>
    ${cardId ? '' : `<small>Tag ${esc(lastTag)}</small>`}</div></div>`;
}

function shelfStatus(tag, mode) {
  if (mode === 'preview') return tag.card_id ? 'Preview saved' : 'Blank preview';
  if (tag.status === 'sent') return tag.card_id ? 'Sent to tag' : 'Clear sent to tag';
  if (tag.status === 'retrying') return 'Delivery failed · retrying';
  return tag.card_id ? 'Waiting to send' : 'Waiting to clear';
}

function shelfAssignments(flow) {
  if (!flow.overview) return '<p class="shelf-hint">Loading shelf tags…</p>';
  const { mode, tags } = flow.overview;
  if (!tags.length) return '<p class="shelf-hint">Assigned tags will appear here.</p>';
  return `<div class="stack-list">${tags.map((tag) => `<div class="list-row shelf-row">
    <span class="row-main"><strong>${esc(tag.name || 'Unassigned tag')}</strong>
    <small>${esc([tag.tag_id, tag.card_id].filter(Boolean).join(' · '))}</small></span>
    <span class="row-end"><strong>${tag.card_id ? esc(money(tag.price_cents)) : ''}</strong>
    <small>${esc(shelfStatus(tag, mode))}</small>
    ${mode !== 'preview' && tag.last_error ? `<small class="error-text">${esc(tag.last_error)}</small>` : ''}</span></div>`).join('')}</div>`;
}

function shelfTagsView() {
  const flow = shelfSession();
  return heading('Shelf tags', 'Scan a card, then scan the electronic price tag that will display its asking price.') +
    section('Assign a shelf tag', `<p id="shelf-mode" class="shelf-hint"></p>
      <div class="shelf-pair"><div id="shelf-form">${shelfForm(flow)}</div>
      <div id="shelf-preview" aria-live="polite">${shelfPreview(flow)}</div></div>`) +
    section('Shelf assignments', '<div id="shelf-load-error" class="form-error" role="alert" hidden></div><div id="shelf-assignments"></div>',
      btn('Refresh status', 'shelf-refresh', '', 'small-btn'));
}

function updateShelfDisplay(flow) {
  if (!state.user || view !== 'shelf-tags' || shelfSession() !== flow || !document.getElementById('shelf-mode')) return;
  document.getElementById('shelf-mode').textContent = flow.overview?.mode === 'preview'
    ? 'Preview mode. Assignments are saved here. Hardware delivery is off.'
    : flow.overview?.mode === 'picksmart' ? 'Picksmart delivery is enabled.' : 'Checking display connection…';
  const alert = document.getElementById('shelf-load-error');
  alert.hidden = !flow.loadError;
  alert.textContent = flow.loadError;
  const preview = document.getElementById('shelf-preview');
  const markup = shelfPreview(flow);
  if (preview.innerHTML !== markup) preview.innerHTML = markup;
  document.getElementById('shelf-assignments').innerHTML = shelfAssignments(flow);
}

async function loadShelfTags(flow) {
  if (flow.loading || flow.busy) return;
  flow.loading = true;
  const revision = flow.revision;
  try {
    const overview = await call('/api/shelf-tags');
    if (revision === flow.revision) {
      flow.overview = overview;
      flow.loadError = '';
    }
  } catch (err) {
    if (revision === flow.revision) flow.loadError = err.message;
  } finally {
    flow.loading = false;
    flow.checkedAt = Date.now();
    updateShelfDisplay(flow);
  }
}

function mountShelfTags() {
  const flow = shelfSession();
  updateShelfDisplay(flow);
  if (!menu && !dialog.open) document.getElementById('shelf-code')?.focus({ preventScroll: true });
  if (!flow.checkedAt || Date.now() - flow.checkedAt > 10000) loadShelfTags(flow);
}

function resetShelfForm(flow) {
  if (!state.user || view !== 'shelf-tags' || shelfSession() !== flow) return;
  document.getElementById('shelf-form').innerHTML = shelfForm(flow);
  updateShelfDisplay(flow);
  if (!menu && !dialog.open) document.getElementById('shelf-code').focus({ preventScroll: true });
}

function cancelShelfScan() {
  const flow = shelfSession();
  if (flow.busy) return;
  flow.draft = { lastTag: flow.draft.lastTag };
  saveShelfDraft(flow);
  resetShelfForm(flow);
}

async function submitShelfScan(form, value) {
  const flow = shelfSession();
  if (flow.busy) return;
  const draft = flow.draft;
  if (!draft.cardId) {
    const cardId = shelfCardId(value);
    let card = findCard(cardId);
    if (!card || statusOf(card) !== 'in_stock') {
      card = await lookupCopy(cardId);
    }
    if (!card) throw Error('That inventory ID was not found in this workspace.');
    if (statusOf(card) !== 'in_stock') throw Error('This copy is ' + label(statusOf(card)).toLowerCase() + '. Scan an in-stock card.');
    flow.draft = { cardId: card.id, lastTag: draft.lastTag };
    saveShelfDraft(flow);
    resetShelfForm(flow);
    return;
  }
  const tagId = shelfTagId(value);
  if (draft.tagId !== tagId || !draft.token) {
    draft.tagId = tagId;
    draft.token = newActionToken();
  }
  draft.code = value;
  saveShelfDraft(flow);
  flow.busy = true;
  flow.revision = (flow.revision || 0) + 1;
  form.elements.code.readOnly = true;
  const cancel = form.querySelector('[data-act="shelf-cancel"]');
  cancel.disabled = true;
  try {
    const current = await call('/api/shelf-tags/bind', { card_id: draft.cardId, tag_id: tagId }, draft.token);
    flow.overview = current;
    flow.loadError = '';
    flow.draft = { lastTag: tagId };
    saveShelfDraft(flow);
    if (view === 'shelf-tags' && state.user && shelfSession() === flow) {
      const linked = current.tags.some((tag) => tag.tag_id === tagId && tag.card_id === draft.cardId);
      toast(linked ? (current.mode === 'preview' ? 'Tag preview saved.' : 'Shelf assignment saved.')
        : 'This scan was already processed. The tag assignment has since changed.');
    }
  } finally {
    flow.busy = false;
    form.elements.code.readOnly = false;
    cancel.disabled = false;
    if (flow.draft !== draft) resetShelfForm(flow);
  }
}

document.addEventListener('input', (event) => {
  if (event.target.id !== 'shelf-code') return;
  const flow = shelfSession();
  flow.draft.code = event.target.value;
  saveShelfDraft(flow);
});
setInterval(() => {
  if (!state.user || view !== 'shelf-tags' || document.hidden) return;
  const flow = shelfSession();
  const awaitingDelivery = flow.overview?.mode === 'picksmart' && flow.overview.tags.some((t) => t.status !== 'sent');
  if (Date.now() - (flow.checkedAt || 0) >= (awaitingDelivery ? 2000 : 15000)) loadShelfTags(flow);
}, 2500);
