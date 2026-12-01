'use strict';

const pickupDrafts = new Map();
let pickupListing = { scope:'', query:'', status:'open', items:[], before:null };
let pickupListRequest = 0, pickupCreating = false;

function pickupScope() { return 'rafchu-register:pickups:' + (state.demo ? 'demo:' : 'store:') + (state.user?.id || ''); }
function pickupDraft() {
  const scope = pickupScope();
  if (!pickupDrafts.has(scope)) {
    let value;
    try { value = JSON.parse(sessionStorage.getItem(scope)); } catch { /* Draft remains available in this tab. */ }
    pickupDrafts.set(scope, value && Array.isArray(value.ids) && value.ids.length <= 100 ? value : {ids:[], reference:'', hours:'24'});
  }
  return pickupDrafts.get(scope);
}
function savePickupDraft(draft, key = pickupScope()) {
  pickupDrafts.set(key,draft);
  try { sessionStorage.setItem(key, JSON.stringify(draft)); } catch { /* Keep the in-memory draft. */ }
}
function pickupAction(text, action, id = '', cls = 'small-btn') {
  return '<button type="button" class="btn ' + cls + '" data-pickup="' + action + '" data-id="' + esc(id) + '">' + esc(text) + '</button>';
}
function pickupButton(card) {
  return card.status === 'in_stock' ? pickupAction('Reserve for pickup','new',card.id,'secondary') : '';
}
function pickupStatus(p) { return p.is_overdue ? 'Awaiting expiry release' : {open:'Awaiting collection',cancelled:'Cancelled',expired:'Expired',collected:'Collected'}[p.status]; }
function pickupView() {
  if (pickupListing.scope !== pickupScope()) pickupListing = { scope:pickupScope(), query:'', status:'open', items:[], before:null };
  return heading('Pickups','Reserve copies for the counter and scan them when collected.',pickupAction('New pickup','new','','primary')) +
    section('Pickup reservations','<form id="pickup-search" class="pickup-toolbar">' +
      input('query','Pickup reference or ID',{value:pickupListing.query,attrs:'maxlength="100"'}) +
      input('status','Reservations',{value:pickupListing.status,list:[['open','Open'],['closed','Closed'],['all','All']]}) +
      '<button type="submit" class="btn secondary">Search</button></form><div id="pickup-results" aria-live="polite">Loading pickups…</div>');
}
function renderPickupResults() {
  const target = document.getElementById('pickup-results');
  if (!target) return;
  target.innerHTML = (pickupListing.items.map((p) => '<button type="button" class="till-receipt-row pickup-row" data-pickup="detail" data-id="' + esc(p.id) + '"><span><strong>' +
    esc(p.reference) + '</strong><small>' + esc(pickupStatus(p)) + ' · ' + esc(p.count) + (p.count === 1 ? ' copy' : ' copies') + ' · due ' +
    esc(dateFmt(p.expires_at,true)) + '</small></span><strong>' + money(p.total_cents) + '</strong></button>').join('') ||
    '<p class="till-empty">No pickups match this search.</p>') + (pickupListing.before ? pickupAction('Earlier pickups','earlier') : '');
}
async function loadPickups(append = false) {
  const request = ++pickupListRequest, scope = pickupScope();
  const params = new URLSearchParams({q:pickupListing.query,status:pickupListing.status});
  if (append && pickupListing.before) params.set('before',pickupListing.before);
  const result = await call('/api/pickups?' + params);
  if (view !== 'pickups' || !state.user || scope !== pickupScope() || request !== pickupListRequest) return;
  pickupListing.items = append ? [...pickupListing.items,...result.pickups] : result.pickups;
  pickupListing.before = result.before;
  renderPickupResults();
}
function mountPickups() {
  const target = document.getElementById('pickup-results'), key = pickupScope();
  if (pickupListing.items.length) renderPickupResults();
  loadPickups().catch(err => { if (key === pickupScope() && target?.isConnected) target.textContent = err.message; });
}
function pickupDraftRows(draft) {
  return draft.ids.map((id) => {
    const c = findCard(id);
    return '<li class="till-line"><div><strong>' + esc(c?.name || id) + '</strong><small>' + esc(c?.set_name || '') + '</small><code>' + esc(id) +
      '</code>' + (c?.status !== 'in_stock' ? '<span class="till-warning">Currently unavailable</span>' : '') + '</div>' +
      (draft.pending ? '' : pickupAction('Remove','remove',id)) + '</li>';
  }).join('');
}
function pickupEditor() {
  const d = pickupDraft(), blocked = d.pending ? 'disabled' : '';
  openDialog('New pickup','<div class="dialog-body"><form id="pickup-scan"><label class="field"><span>Copy QR or inventory ID</span>' +
    '<input name="code" required autocomplete="off" autofocus ' + blocked + '></label><button class="btn secondary" type="submit" ' + blocked + '>Add copy</button></form>' +
    '<ul class="till-lines">' + pickupDraftRows(d) + '</ul><form id="pickup-save"><fieldset ' + blocked + '>' +
    input('reference','Pickup reference',{required:true,value:d.reference,attrs:'maxlength="100"',hint:'Use an order or collection code. Keep personal details in the order system.'}) +
    input('hours','Hold duration (hours)',{required:true,type:'number',value:d.hours,attrs:'min="1" max="720" step="1"'}) +
    '</fieldset><p>Reserved copies are withdrawn from available stock until collected or released.</p><button type="submit" class="btn primary" ' +
    (pickupCreating || !d.ids.length ? 'disabled' : '') + '>' + (d.pending ? 'Retry reservation' : 'Reserve ' + d.ids.length + (d.ids.length === 1 ? ' copy' : ' copies')) +
    '</button></form><p id="pickup-feedback" role="status" aria-live="polite"></p></div>');
}
function addPickupCopy(value) {
  const draft = pickupDraft(), id = scannedId(value), card = findCard(id);
  if (draft.pending) throw Error('Retry the pending reservation first.');
  if (!card || card.status !== 'in_stock') throw Error('Scan an available copy from this register.');
  if (draft.ids.includes(id)) throw Error('This copy is already on the pickup.');
  if (draft.ids.length >= 100) throw Error('A pickup holds up to 100 copies.');
  draft.ids.push(id);
  savePickupDraft(draft);
}
function pickupFeedback(text) {
  const target = document.getElementById('pickup-feedback');
  if (target) target.textContent = text;
  else toast(text);
}
async function submitPickup(f) {
  if (pickupCreating) return;
  const draft = pickupDraft(), scope = pickupScope();
  if (!draft.pending) {
    const reference = f.elements.reference.value.trim(), hours = Number(f.elements.hours.value);
    if (!reference || !Number.isInteger(hours) || hours < 1 || hours > 720 || !draft.ids.length) throw Error('Enter a reference, duration and at least one copy.');
    draft.reference = reference;
    draft.hours = String(hours);
    draft.pending = { body:{reference,hours,card_ids:[...draft.ids]}, key:newActionToken() };
    savePickupDraft(draft);
  }
  pickupCreating = true;
  pickupEditor();
  let result;
  try {
    result = await call('/api/actions/reserve_pickup', draft.pending.body, draft.pending.key);
  } catch (err) {
    if (err.status >= 400 && err.status < 500) {
      delete draft.pending;
      savePickupDraft(draft,scope);
      if (scope === pickupScope()) { try { await refresh(); } catch { /* Keep original error visible. */ } }
    }
    if (scope === pickupScope() && dialog.open && document.getElementById('pickup-save')) {
      pickupCreating = false;
      pickupEditor();
      pickupFeedback(err.message);
    }
    return;
  } finally { pickupCreating = false; }
  savePickupDraft({ids:[],reference:'',hours:'24'},scope);
  if (scope !== pickupScope()) return;
  try { await refresh(); } catch { /* Saved response contains the reservation details. */ }
  if (scope !== pickupScope()) return;
  if (dialog.open && document.getElementById('pickup-save')) {
    render();
    pickupDetail(result.pickup);
  } else toast('Pickup reserved.');
}
function pickupDetail(p) {
  const items = p.items.map((c) => '<li class="till-line"><div><strong>' + esc(c.name) + '</strong><small>' +
    esc([c.set_name, c.number && '#' + c.number, c.condition || c.grade, c.location].filter(Boolean).join(' · ')) +
    '</small><code>' + esc(c.id) + '</code></div><strong>' + money(c.price_cents) + '</strong></li>').join('');
  let actions = '';
  if (p.status === 'open') {
    actions = p.is_overdue ? pickupAction('Release expired pickup','expire',p.id,'primary') :
      pickupAction('Cancel pickup','cancel',p.id,'secondary') + pickupAction('Collect at till','collect',p.id,'primary');
  } else if (p.receipt_id) {
    actions = '<a class="btn secondary" target="_blank" rel="noopener" href="/receipts/' + encodeURIComponent(p.receipt_id) + '">Open till receipt</a>';
  }
  openDialog('Pickup ' + p.reference, '<div class="dialog-body"><p><strong>' + esc(pickupStatus(p)) + '</strong> · ' +
    esc(p.id) + '</p>' + details([['Reserved by',p.created_by],['Reserved at',dateFmt(p.created_at,true)],['Pickup deadline',dateFmt(p.expires_at,true)],
      ...(p.closed_at ? [['Closed by',p.closed_by],['Closed at',dateFmt(p.closed_at,true)]] : []),...(p.reason ? [['Reason',p.reason]] : [])]) +
    '<ul class="till-lines">' + items + '</ul><div class="till-total"><span>Reserved asking price</span><strong>' + money(p.total_cents) +
    '</strong></div><p id="pickup-feedback" role="status"></p></div><footer class="dialog-foot">' + actions + '</footer>');
}
async function pickupRelease(id,expired,reason='') {
  const action = expired ? 'expire_pickup' : 'cancel_pickup';
  const scope = pickupScope(), data = {reservation_id:id,...(expired ? {} : {reason})};
  const path='/api/actions/' + action;
  const result=await call(path,data,tokenFor(path+id,data));
  if (scope !== pickupScope()) return;
  attempts.delete(path+id);
  try { await refresh(); } catch { /* The release was acknowledged. */ }
  if (scope !== pickupScope()) return;
  render();
  pickupDetail(result.pickup);
}
document.addEventListener('click', async (event) => {
  const b = event.target.closest?.('[data-pickup]');
  if (!b || !state.user) return;
  const id = b.dataset.id, action = b.dataset.pickup, scope = pickupScope();
  try {
    if (action === 'new') {
      if (id && !pickupDraft().ids.includes(id)) addPickupCopy(id);
      pickupEditor();
    } else if (action === 'remove' && !pickupDraft().pending) {
      const d = pickupDraft();
      d.ids = d.ids.filter((i) => i !== id);
      savePickupDraft(d);
      pickupEditor();
    } else if (action === 'earlier') {
      await loadPickups(true);
    } else if (action === 'detail' || action === 'collect') {
      const p = await call('/api/pickups/' + encodeURIComponent(id));
      if (scope !== pickupScope()) return;
      if (action === 'collect') {
        await refresh();
        if (scope === pickupScope()) checkoutFromPickup(p);
      } else pickupDetail(p);
    } else if (action === 'cancel') {
      openDialog('Cancel pickup','<form id="pickup-cancel" data-id="' + esc(id) + '"><div class="dialog-body">' +
        input('reason','Reason for release',{required:true,attrs:'maxlength="600"'}) + '<p id="pickup-feedback" role="status"></p></div>' +
        '<footer class="dialog-foot">' + btn('Keep reserved','close') + '<button type="submit" class="btn primary">Release copies</button></footer></form>');
    } else if (action === 'expire') {
      b.disabled = true;
      try { await pickupRelease(id,true); } finally { b.disabled = false; }
    }
  } catch(err) { if (scope === pickupScope()) pickupFeedback(err.message); }
});
document.addEventListener('input', (event) => {
  const el = event.target;
  if (el.form?.id !== 'pickup-save' || !['reference','hours'].includes(el.name)) return;
  const d=pickupDraft();
  if (!d.pending) { d[el.name]=el.value; savePickupDraft(d); }
});
document.addEventListener('submit', async (event) => {
  const f=event.target;
  if (!['pickup-search','pickup-scan','pickup-save','pickup-cancel'].includes(f.id)) return;
  event.preventDefault();
  try {
    if (f.id === 'pickup-search') {
      pickupListing.query=f.elements.query.value.trim();
      pickupListing.status=f.elements.status.value;
      await loadPickups();
    } else if (f.id === 'pickup-scan') {
      const scanned = shelfCardId(f.elements.code.value);
      if (state.register && !findCard(scanned)) await lookupCopy(scanned);
      if (!f.isConnected) return;
      addPickupCopy(scanned);
      pickupEditor();
      pickupFeedback('Copy added.');
    } else if (f.id === 'pickup-save') {
      await submitPickup(f);
    } else {
      const b=f.querySelector('button[type=submit]');
      b.disabled=true;
      try { await pickupRelease(f.dataset.id,false,f.elements.reason.value.trim()); } finally { b.disabled=false; }
    }
  } catch(err) { pickupFeedback(err.message); if (f.id === 'pickup-scan') f.elements.code.select(); }
});
