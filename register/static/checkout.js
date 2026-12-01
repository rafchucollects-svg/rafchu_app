'use strict';

const tillMethods = { card: 'Payment card', cash: 'Cash', split: 'Cash and card', bank: 'Bank transfer', other: 'Other', store_credit:'Store credit' };
const tillSessionDrafts = new Map();
let tillSubmitting = false, tillHistoryRequest = 0;
let tillScanQueue = Promise.resolve(), queuedTillScans = 0;

function tillScope() {
  return state.user ? 'rafchu-register:till:' + (state.demo ? 'demo:' : 'store:') + state.user.id : '';
}
function tillDraft() {
  const key = tillScope();
  if (!tillSessionDrafts.has(key)) {
    let saved;
    try { saved = JSON.parse(sessionStorage.getItem(key)); } catch { /* Private browsers can disable storage. */ }
    const valid = saved && Array.isArray(saved.lines) && saved.lines.length <= 100
      && saved.lines.every((l) => l && typeof l.card_id === 'string' && Number.isSafeInteger(l.amount_cents));
    tillSessionDrafts.set(key, valid ? saved : { lines: [], reference: '', method: 'card', cash: '', pending: null });
  }
  return tillSessionDrafts.get(key);
}
function saveTill(draft, key = tillScope()) {
  if (!draft.pending && !draft.lines.length) {
    delete draft.cash_received;
    if(draft.creditId) forgetTillCredit(draft);
  } else if (!draft.pending && !Object.hasOwn(draft,'shift_id')) {
    draft.shift_id = state.tills?.mine?.id || null;
    draft.till_name = state.tills?.mine?.till_name || '';
  }
  tillSessionDrafts.set(key, draft);
  try { sessionStorage.setItem(key, JSON.stringify(draft)); } catch { /* The open tab still holds the basket. */ }
  if (key && key === tillScope()) globalThis.updateCounterSaleShortcut?.();
}
function tillTotal(draft) {
  return draft.lines.reduce((sum, line) => sum + line.amount_cents, 0);
}
function counterBasketSummary() {
  if (!state.user) return { active: false, count: 0, totalCents: 0 };
  const draft = tillDraft();
  const count = draft.lines.length;
  return { active: Boolean(count || draft.pickup || draft.pending), count, totalCents: tillTotal(draft) };
}
function tillCashPortion(draft,total) {
  try {
    if(draft.method==='cash') return total;
    if(draft.method==='split') {
      const amount=toCents(draft.cash);
      return amount<total?amount:0;
    }
    if(draft.method==='store_credit' && draft.credit_other==='cash')
      return Math.max(0,total-toCents(draft.credit_amount));
  } catch { /* The tender can still be edited. */ }
  return 0;
}
function cashChangeText(draft,due) {
  if(!due || !draft.cash_received) return '';
  try {
    const difference=toCents(draft.cash_received)-due;
    return difference<0?'Cash still due '+money(-difference):'Change due '+money(difference);
  } catch {return '';}
}
function cashChangeFields(draft,total) {
  const due=tillCashPortion(draft,total);
  return '<div id="till-cash-change" '+(due?'':'hidden')+'>'+
    input('cash_received','Cash handed over (€)',{...eur,required:false,value:draft.cash_received || '',attrs:eur.attrs+(due?'':' disabled'),
      hint:'Optional. Enter the amount given to calculate change.'})+
    '<strong role="status" data-cash-change>'+esc(cashChangeText(draft,due))+'</strong></div>';
}
function updateCashChange(draft) {
  const wrap=document.getElementById('till-cash-change');
  if(!wrap?.querySelector) return;
  const due=tillCashPortion(draft,tillTotal(draft));
  wrap.hidden=!due;
  wrap.querySelector('[name="cash_received"]').disabled=!due;
  wrap.querySelector('[data-cash-change]').textContent=cashChangeText(draft,due);
  const payment=wrap.closest?.('#till-payment');
  const warning=payment?.querySelector('[data-drawer-warning]');
  if(warning) {
    const needsDrawer=due>0 && !(draft.shift_id || state.tills?.mine);
    warning.hidden=!needsDrawer;
    const submit=payment.querySelector('button[type="submit"]');
    submit.disabled=needsDrawer || submit.dataset.checkoutBlocked==='true';
  }
}
function checkoutFromPickup(pickup) {
  const draft = tillDraft();
  if (draft.pending) throw Error('Finish the pending checkout before collecting a pickup.');
  if (pickup.status !== 'open' || pickup.is_overdue) throw Error('This pickup is no longer available for collection.');
  if (draft.pickup && draft.pickup.id !== pickup.id) throw Error('A different pickup is already in the basket.');
  if (!draft.pickup) {
    // Re-scan each held sleeve as it is handed over. Other purchases can share the receipt.
    const extra = draft.lines.filter((l) => !pickup.card_ids.includes(l.card_id));
    if (extra.length + pickup.count > 100) throw Error('The basket and pickup exceed 100 copies.');
    draft.lines = extra;
    draft.pickup = { id: pickup.id, reference: pickup.reference, expires_at: pickup.expires_at,
      ids: pickup.card_ids.slice(), names: pickup.items.map((i) => i.name) };
    saveTill(draft);
  }
  if (dialog.open) dialog.close();
  setView('checkout');
}
function tillAvailable(card, draft) {
  return card && (card.status === 'in_stock' || (draft.pickup && card.status === 'held' &&
    card.hold_key === 'pickup:' + draft.pickup.id && draft.pickup.ids.includes(card.id)));
}
function tillStockChanged(line,card) {
  return Boolean(line.expected_stock_event && card?.scan_stock_event && line.expected_stock_event!==card.scan_stock_event);
}
function pickupInstructions(draft, locked) {
  if (!draft.pickup) return '';
  const pickup = draft.pickup, missing = pickup.ids.filter((id) => !draft.lines.some((l) => l.card_id === id));
  const instructions = Date.parse(pickup.expires_at) <= Date.now() ? 'The pickup deadline passed. Review its status in Pickups.' :
    (missing.length ? 'Scan the remaining reserved copies.' : 'All reserved copies scanned.');
  return '<div class="till-pickup"><strong>Collect pickup ' + esc(pickup.reference) + '</strong><small>Due ' +
    esc(dateFmt(pickup.expires_at,true)) + '</small><p>' + esc(instructions) +
    '</p>' + (missing.length ? '<ul>' + missing.map((id) => '<li>' + esc(pickup.names[pickup.ids.indexOf(id)]) + ' · <code>' + esc(id) + '</code></li>').join('') + '</ul>' : '') +
    (!locked ? tillButton('Remove pickup from basket', 'leave-pickup') : '') + '</div>';
}
function tillButton(caption, action, id = '', cls = 'small-btn') {
  return '<button type="button" class="btn ' + cls + '" data-till="' + action + '" data-copy="' + esc(id) + '">' + esc(caption) + '</button>';
}
function tillLine(line, locked, draft) {
  const card = findCard(line.card_id);
  const available = tillAvailable(card,draft);
  const priceMoved = available && card.price_cents !== line.expected_price_cents;
  const stockChanged = tillStockChanged(line,card);
  let controls = '';
  if (!locked) {
    if (priceMoved && !stockChanged && !line.barcode_allocation) controls += tillButton('Use current ask ' + money(card.price_cents), 'reprice', line.card_id);
    if (manager() && available && !priceMoved && !stockChanged) controls += tillButton('Adjust', 'adjust', line.card_id);
    controls += tillButton('Remove', 'remove', line.card_id);
  }
  let alert = !available ? 'Copy unavailable' : priceMoved ? 'Asking price changed' : '';
  if(priceMoved && line.barcode_allocation) alert='Asking price changed. Remove this barcode item and rescan it.';
  if(stockChanged) alert='Custody or identity changed. Remove the item and scan it again.';
  if (!line.amount_cents && !alert) alert = 'A positive selling price is required';
  const description = card?.product_sku ? card.product_sku : card ? [card.set_name, card.number && '#' + card.number, card.language, card.finish, card.grade || card.condition].filter(Boolean).join(' · ') : '';
  return '<li class="till-line"><div><strong>' + esc(card?.name || line.card_id) + '</strong><small>' + esc(description) + '</small><code>' + esc(line.card_id) +
    '</code>' + (line.barcode_allocation?'<small>Product barcode / SKU allocation</small>':'') +
    (card?.outdated_sticker?'<span class="till-warning">'+esc(copyStickerNotice(card))+'</span>':'') +
    (alert ? '<span class="till-warning">' + esc(alert) + '</span>' : '') +
    '</div><div class="till-line-price"><strong>' + money(line.amount_cents) + '</strong><small>' +
    (line.amount_cents !== line.expected_price_cents ? 'Ask ' + money(line.expected_price_cents) : '') +
    '</small>' + (controls ? '<div class="till-line-actions">' + controls + '</div>' : '') + '</div></li>';
}
function checkoutView() {
  const draft = tillDraft(), locked = Boolean(draft.pending), total = tillTotal(draft);
  const scan = '<form id="till-scan"><label class="field"><span>Scan a copy or product</span>' +
    '<input name="code" autocomplete="off" placeholder="Scan a QR, product barcode or inventory ID" aria-describedby="till-message" required ' + (locked ? 'disabled' : '') +
    '></label><button type="submit" class="btn primary" ' + (locked ? 'disabled' : '') + '>Add item</button></form>' + (locked ? '' : btn('Scan QR with camera or photo','till-camera','scan','small-btn'));
  const list = draft.lines.length ? '<ul class="till-lines">' + draft.lines.map((l) => tillLine(l, locked, draft)).join('') + '</ul>'+
    (locked?'':'<div class="till-clear">'+tillButton('Clear basket','clear')+'</div>')
    : '<p class="till-empty">Scan the first copy to start a sale.</p>';
  const methods = Object.entries(tillMethods).map(([value, label]) => [value, label]);
  const fields = input('reference', 'Till receipt or payment reference', { required: true, value: draft.reference, attrs: 'maxlength="128" autocomplete="off"' }) +
    input('method', 'Payment received by', { required: true, list: methods, value: draft.method }) +
    (draft.method === 'split' ? input('cash', 'Cash portion (€)', { ...eur, value: draft.cash, hint: 'The balance is recorded as a card payment.' }) : '')+
    (draft.method==='store_credit'?creditAtCounterFields(draft):'')+cashChangeFields(draft,total);
  const blocked = draft.lines.some((l) => {
    const c = findCard(l.card_id);
    return !tillAvailable(c,draft) || c.price_cents !== l.expected_price_cents || l.amount_cents < 1 || tillStockChanged(l,c);
  }) || (draft.pickup && (Date.parse(draft.pickup.expires_at) <= Date.now() ||
    draft.pickup.ids.some((id) => !draft.lines.some((l) => l.card_id === id))));
  const currentShift = state.tills?.mine;
  const shiftChanged = draft.lines.length && Object.hasOwn(draft,'shift_id') &&
    (draft.shift_id ? !paymentDrawers().some(s=>s.id===draft.shift_id) : Boolean(currentShift));
  const needsDrawer = tillCashPortion(draft,total)>0 && !(draft.shift_id || currentShift);
  const checkoutBlocked = Boolean(tillSubmitting || !locked && (!draft.lines.length || blocked || shiftChanged));
  const assignment = shiftChanged && !locked ? '<div class="till-warning">The cashier’s shift changed. ' +
    tillButton(currentShift ? 'Use ' + currentShift.till_name : 'Review drawer selection','reassign-till') + '</div>' :
    (currentShift || locked ? '<small>'+esc(draft.till_name || currentShift?.till_name || '')+'</small>' :
      paymentDrawerField(draft.shift_id));
  const payment = '<form id="till-payment">' + assignment + '<div class="till-total"><span>Basket total</span><strong>' + money(total) +
    '</strong></div><fieldset ' + (locked ? 'disabled' : '') + '>' + fields + '</fieldset>' +
    (locked && draft.method==='store_credit'?creditButton('Rescan original voucher','attach','','secondary'):'')+
    '<p>' + (locked ? 'Retry to retrieve the result of the original checkout.' : 'Collect payment before recording the sale. All sales are final.') + '</p>' +
    (locked ? '' : '<p class="till-warning" data-drawer-warning '+(needsDrawer?'':'hidden')+'>Cash requires an open drawer.</p>')+
    '<button class="btn primary" type="submit" data-checkout-blocked="'+checkoutBlocked+'" ' + (checkoutBlocked || !locked && needsDrawer ? 'disabled' : '') + '>' +
    (locked ? 'Retry checkout' : 'Record paid sale') + '</button></form>';
  return heading('Checkout', 'Scan the copies on one receipt.', tillButton('Find a receipt', 'receipts', '', 'secondary')) +
    '<div class="till-layout">' + section('Basket · ' + draft.lines.length, '<div id="till-collection">' + pickupInstructions(draft,locked) + '</div>' + '<div class="till-scanbox">' + scan +
      '<div id="till-message" role="status" aria-live="polite"></div></div><div id="till-basket-lines">' + list + '</div>') +
    section('Payment', payment) + '</div>';
}
function mountCheckout() {
  if (!dialog.open) document.querySelector('#till-scan [name=code]:not(:disabled)')?.focus({ preventScroll: true });
}
function tillMessage(message) {
  const target = document.getElementById('till-message');
  if (target) target.textContent = message;
}
function tillScan(code, fresh, allocation) {
  const draft = tillDraft();
  if (draft.pending) throw Error('Complete the pending checkout first.');
  const id = scannedId(code), card = fresh || findCard(id);
  if (!card) throw Error('No copy with this ID is in this register.');
  if (!tillAvailable(card,draft)) throw Error(card.name + ' is ' + label(card.status).toLowerCase() + '.');
  if (draft.lines.some((l) => l.card_id === id)) throw Error('This copy is already in the basket.');
  if (draft.lines.length >= 100) throw Error('The basket holds up to 100 copies.');
  draft.lines.push({ card_id: id, expected_price_cents: card.price_cents, amount_cents: card.price_cents, reason: '',
    ...(Number.isSafeInteger(card.scan_stock_event) && card.scan_stock_event>0?{expected_stock_event:card.scan_stock_event}:{}),
    ...(allocation?{barcode_allocation:{...allocation}}:{}) });
  saveTill(draft);
  updateScannedBasket();
  tillMessage(card.name + ' added.' + (card.outdated_sticker?' '+copyStickerNotice(card):''));
}
// A keyboard-wedge reader can already be typing the next label when a lookup returns.
// Keep the live scanner and tender form in place while updating their dependent totals.
function updateScannedBasket() {
  const layout = document.querySelector?.('.till-layout');
  if (!layout) return;
  const template = document.createElement('template');
  template.innerHTML = checkoutView();
  for (const selector of ['.till-layout section h2', '#till-collection', '#till-basket-lines',
                           '#till-payment .till-total', '#till-payment button[type="submit"]']) {
    const before = layout.querySelector(selector), after = template.content.querySelector(selector);
    if (before && after) before.replaceWith(after);
  }
  updateCashChange(tillDraft());
}
async function queueTillCode(code) {
  const scope = tillScope(), draft = tillDraft();
  queuedTillScans++;
  const accept = async () => {
    if (scope !== tillScope() || view !== 'checkout' || draft.pending) return;
    const id = /[:/?]/.test(code) || /^(TK|CC)-/i.test(code) ? shelfCardId(code) : code.trim();
    const exact = /^(TK|CC)-[0-9A-F]{16}$/.test(id);
    let bySticker=exact;
    const selected = exact
      ? (await call('/api/inventory/' + id)).card : await chooseSaleUnit(code,draft,()=>{bySticker=true;});
    if (selected && scope === tillScope() && view === 'checkout' && !draft.pending) {
      const {barcode_allocation,...item}=selected;
      if(!Number.isSafeInteger(item.scan_stock_event) || item.scan_stock_event<1)
        throw Error('Reload the register and rescan this item to confirm its current custody.');
      if(!bySticker && !barcode_allocation) throw Error('Reload the register to review this product barcode.');
      rememberCard(item);
      tillScan(item.id,item,bySticker?undefined:barcode_allocation);
    }
  };
  const processing = tillScanQueue.then(accept);
  tillScanQueue = processing.catch(()=>{});
  try { await processing; } finally { queuedTillScans--; }
}
function tillBody(draft) {
  if(draft.lines.some(line=>tillStockChanged(line,findCard(line.card_id))))
    throw Error('Stock changed after scanning. Remove the highlighted item and scan it again.');
  const total = tillTotal(draft), method = draft.method;
  let tenders;
  if (method === 'split') {
    const cash = toCents(draft.cash);
    if (cash <= 0 || cash >= total) throw Error('Enter a cash portion greater than zero and less than the total.');
    tenders = [{ method: 'cash', amount_cents: cash }, { method: 'card', amount_cents: total-cash }];
  } else if (method==='store_credit') {
    tenders=creditTenderRows(draft,total);
  } else {
    tenders = [{ method, amount_cents: total }];
  }
  const cash=tenders.find(t=>t.method==='cash');
  const change={};
  if(cash && draft.cash_received) {
    const given=toCents(draft.cash_received);
    if(given<cash.amount_cents) throw Error('The cash received is below the cash portion due.');
    change.cash_received_cents=given;
  }
  if (!draft.reference.trim()) throw Error('Enter the till receipt or payment reference.');
  if (draft.pickup && draft.pickup.ids.some((id) => !draft.lines.some((l) => l.card_id === id))) throw Error('Scan every reserved copy.');
  const shiftId = Object.hasOwn(draft,'shift_id') ? draft.shift_id : (state.tills?.mine?.id || null);
  if (shiftId ? !paymentDrawers().some(s=>s.id===shiftId) : state.tills?.mine) throw Error('Review the cashier’s active shift before recording the sale.');
  if (cash && !shiftId) throw Error('Open a shift or select a shared drawer before recording cash.');
  return { reference: draft.reference.trim(), lines: draft.lines.map((line) => ({ ...line })), tenders, shift_id:shiftId, ...change,
    ...(draft.pickup ? { reservation_id:draft.pickup.id } : {}) };
}
async function tillPay() {
  if (tillSubmitting) return;
  if (queuedTillScans) throw Error('Wait for the scanned items to appear in the basket.');
  const draft = tillDraft(), scope = tillScope();
  const uncertain=Boolean(draft.pending);
  if (!draft.pending) {
    draft.pending = { body: tillBody(draft), key: newActionToken() };
    saveTill(draft, scope);
  }
  tillSubmitting = true;
  render();
  let result;
  try {
    result = draft.method==='store_credit'?await postCreditCheckout(draft,uncertain):
      await call('/api/actions/checkout', draft.pending.body, draft.pending.key);
  } catch (error) {
    if (error.status >= 400 && error.status < 500 && !(uncertain && [401,403].includes(error.status))) {
      draft.pending = null;
      saveTill(draft, scope);
      if (scope === tillScope()) {
        try { await refresh(); } catch { /* Preserve checkout failure feedback. */ }
      }
    }
    if (view === 'checkout' && scope === tillScope()) {
      tillSubmitting = false;
      render();
      tillMessage(error.message);
    }
    return;
  } finally { tillSubmitting = false; }
  if(draft.method==='store_credit') creditAtTill.delete(draft);
  saveTill({ lines: [], reference: '', method: 'card', cash: '', pending: null }, scope);
  if (scope !== tillScope()) return;
  try { await refresh(); } catch { /* The saved receipt is authoritative. */ }
  if (scope === tillScope() && view === 'checkout') {
    render();
    showTillReceipt(result.receipt);
  }
}
function showTillReceipt(receipt) {
  const rows = receipt.items.map((l) => '<li class="till-line"><div><strong>' + esc(l.name) + '</strong><small>' +
    esc([l.set_name, l.number && '#' + l.number, l.condition || l.grade,
      l.identification==='product_code' && ('Product barcode / SKU · '+l.barcode_allocation.product_sku),
      l.barcode_allocation?.unlabelled_confirmed && 'Unlabelled item confirmed',
      l.scanned_stock_event && ('Stock checked at event #'+l.scanned_stock_event)].filter(Boolean).join(' · ')) +
    '</small><code>' + esc(l.card_id) + '</code>' + (l.vat_note?'<small>'+esc(l.vat_note)+'</small>':'')+
    '</div><strong>' + money(l.amount_cents) + '</strong></li>').join('');
  const tenders = receipt.tenders.map((t) => '<div class="till-pair"><span>' + esc(t.method==='trade_in'?'Cards received in trade':tillMethods[t.method]) + '</span><span>' + money(t.amount_cents) + '</span></div>').join('');
  openDialog('Receipt ' + receipt.reference, '<div class="dialog-body"><p>' + esc(dateFmt(receipt.created_at, true)) + ' · ' +
    esc(receipt.operator) + '</p><ul class="till-lines">' + rows + '</ul><div class="till-total"><span>Total</span><strong>' +
    money(receipt.total_cents) + '</strong></div>' + tenders +
    (receipt.cash_received_cents===undefined?'':'<div class="till-pair"><span>Cash received</span><span>'+money(receipt.cash_received_cents)+
      '</span></div><div class="till-pair"><strong>Change due</strong><strong>'+money(receipt.change_cents)+'</strong></div>') +
    (receipt.final_sale ? '<p>All sales are final.</p>' : '') + '</div><footer class="dialog-foot">' +
    '<a class="btn secondary" target="_blank" rel="noopener" href="/receipts/' + encodeURIComponent(receipt.id) + '">' + icon('print', 16) +
    'Print receipt</a>' + btn('Done','close','','primary') + '</footer>');
}
let tillHistory = { query: '', before: null, receipts: [] };
async function browseTillReceipts(query, append = false) {
  const scope = tillScope(), request = ++tillHistoryRequest;
  const params = new URLSearchParams({ q: query });
  if (append && tillHistory.before) params.set('before', tillHistory.before);
  const result = await call('/api/receipts?' + params);
  if (request !== tillHistoryRequest || scope !== tillScope() || view !== 'checkout') return;
  tillHistory = { query, before: result.before, receipts: append ? [...tillHistory.receipts, ...result.receipts] : result.receipts };
  const entries = tillHistory.receipts.map((r) => '<button type="button" class="till-receipt-row" data-till="receipt" data-receipt="' +
    esc(r.id) + '"><span><strong>' + esc(r.reference) + '</strong><small>' + esc(dateFmt(r.created_at,true)) + ' · ' + esc(r.operator) +
    ' · ' + esc(r.count) + (r.count === 1 ? ' copy' : ' copies') + '</small></span><strong>' + money(r.total_cents) + '</strong></button>').join('');
  openDialog('Till receipts','<div class="dialog-body"><form id="till-history"><label class="field"><span>Receipt reference</span><input name="query" maxlength="128" value="' +
    esc(query) + '"></label><button class="btn secondary" type="submit">Search</button></form><div class="till-history-list">' +
    (entries || '<p>No matching till receipts.</p>') + '</div>' +
    (result.before ? tillButton('Earlier receipts', 'earlier') : '') + '</div>');
}
function adjustTillLine(line) {
  const card = findCard(line.card_id);
  openDialog('Adjust selling price','<form id="till-adjust" data-copy="' + esc(line.card_id) + '"><div class="dialog-body"><p>' +
    esc(card.name) + ' · Current ask ' + money(card.price_cents) + '</p><div class="form-grid">' +
    input('amount','Selling price (€)',{...eur,value:(line.amount_cents/100).toFixed(2)}) +
    input('reason','Reason for price difference',{value:line.reason,attrs:'maxlength="600"'}) +
    '</div><p role="alert" class="till-warning"></p></div><footer class="dialog-foot">' + btn('Cancel','close') +
    '<button type="submit" class="btn primary">Apply to basket</button></footer></form>');
}
document.addEventListener('click', async (event) => {
  const b = event.target.closest?.('[data-till]');
  if (!b || !state.user || view !== 'checkout') return;
  const action = b.dataset.till, draft = tillDraft();
  try {
    if (action === 'receipts') return await browseTillReceipts('');
    if (action === 'earlier') return await browseTillReceipts(tillHistory.query, true);
    if (action === 'receipt') {
      const scope = tillScope();
      const receipt = await call('/api/receipts/' + encodeURIComponent(b.dataset.receipt));
      if (scope === tillScope() && view === 'checkout') showTillReceipt(receipt);
      return;
    }
    if (draft.pending) return;
    if (action==='clear') {
      if(queuedTillScans) throw Error('Wait for queued scans before clearing this basket.');
      openDialog('Clear this basket?','<div class="dialog-body"><p>Remove '+draft.lines.length+
        ' scanned item'+(draft.lines.length===1?'':'s')+' and the current payment details from this till?</p>'+
        (draft.pickup?'<p>The uncollected pickup stays reserved.</p>':'')+'</div><footer class="dialog-foot">'+
        btn('Keep basket','close')+tillButton('Clear basket','confirm-clear','','danger')+'</footer>');
      return;
    }
    if (action==='confirm-clear') {
      if(queuedTillScans) throw Error('Wait for queued scans before clearing this basket.');
      if(draft.creditId) forgetTillCredit(draft);
      saveTill({lines:[],reference:'',method:'card',cash:'',pending:null});
      dialog.close();render();return;
    }
    if (action === 'reassign-till') {
      draft.shift_id = state.tills?.mine?.id || null;
      draft.till_name = state.tills?.mine?.till_name || '';
      saveTill(draft);
      render();
      return;
    }
    if (action === 'leave-pickup' && draft.pickup) {
      draft.lines = draft.lines.filter((l) => !draft.pickup.ids.includes(l.card_id));
      delete draft.pickup;
      saveTill(draft);
      render();
      return;
    }
    const line = draft.lines.find((l) => l.card_id === b.dataset.copy);
    if (!line) return;
    if (action === 'remove') draft.lines.splice(draft.lines.indexOf(line),1);
    if (action === 'adjust' && manager()) return adjustTillLine(line);
    if (action === 'reprice') {
      const card = findCard(line.card_id);
      if (!tillAvailable(card,draft)) return;
      line.expected_price_cents = line.amount_cents = card.price_cents;
      line.reason = '';
    }
    saveTill(draft);
    render();
  } catch (err) { toast(err.message); }
});
document.addEventListener('input', (event) => {
  const el = event.target;
  if (el.form?.id !== 'till-payment' || !['reference','cash','method','credit_amount','credit_other','cash_received'].includes(el.name)) return;
  const draft = tillDraft();
  if (draft.pending) return;
  draft[el.name] = el.value;
  saveTill(draft);
  updateCashChange(draft);
});
document.addEventListener('change', (event) => {
  const el = event.target;
  if (el.form?.id === 'till-payment' && el.name==='shift_id') {
    const draft=tillDraft();
    if(draft.pending) return;
    const chosen=paymentDrawers().find(s=>s.id===el.value);
    draft.shift_id=chosen?.id || null;
    draft.till_name=chosen?.till_name || '';
    saveTill(draft);
    render();
  }
  if (el.form?.id === 'till-payment' && el.name === 'method') {
    const draft = tillDraft();
    if (draft.pending) return;
    draft.method = el.value;
    draft.cash_received='';
    if(draft.method!=='store_credit' && draft.creditId) forgetTillCredit(draft);
    saveTill(draft);
    render();
    document.querySelector('#till-payment [name=' + (draft.method === 'split' ? 'cash' : 'method') + ']')?.focus();
  }
});
document.addEventListener('submit', async (event) => {
  const f = event.target;
  if (!['till-scan','till-payment','till-adjust','till-history'].includes(f.id)) return;
  event.preventDefault();
  try {
    if (f.id === 'till-scan') {
      const code = f.elements.code.value.trim();
      if (!code) return;
      f.elements.code.value = '';
      await queueTillCode(code);
      return;
    }
    if (f.id === 'till-history') return await browseTillReceipts(f.elements.query.value.trim());
    const draft = tillDraft();
    if (f.id === 'till-payment') {
      if (!draft.pending) {
        draft.reference = f.elements.reference.value;
        draft.method = f.elements.method.value;
        draft.cash = f.elements.cash?.value || '';
        draft.cash_received=f.elements.cash_received?.value || '';
        if(draft.method==='store_credit') {
          draft.credit_amount=f.elements.credit_amount.value;
          draft.credit_other=f.elements.credit_other.value;
        }
      }
      return await tillPay();
    }
    if (f.id === 'till-adjust' && manager() && !draft.pending) {
      const line = draft.lines.find((l) => l.card_id === f.dataset.copy);
      if (!line) return;
      const amount = toCents(f.elements.amount.value), reason = f.elements.reason.value.trim();
      if (amount < 1) throw Error('The selling price must be at least one cent.');
      if (amount !== line.expected_price_cents && !reason) throw Error('Enter a reason for the price difference.');
      line.amount_cents = amount;
      line.reason = amount === line.expected_price_cents ? '' : reason;
      saveTill(draft);
      dialog.close();
      render();
    }
  } catch (error) {
    if (f.id === 'till-adjust') f.querySelector('[role=alert]').textContent = error.message;
    else if (f.id === 'till-history') toast(error.message);
    else {
      tillMessage(error.message);
      if (f.id === 'till-scan') f.elements.code.select();
    }
  }
});
