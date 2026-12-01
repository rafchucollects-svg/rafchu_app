'use strict';

const inventoryPreferences = new Map();
let galleryRequest = 0, rateRequest = null, rateExpiry = 0, rateSnapshot = null, rateTimer;

function inventoryPrefs() {
  const scope = (state.demo ? 'demo:' : 'store:') + (state.user?.id || '');
  if (!inventoryPreferences.has(scope)) inventoryPreferences.set(scope, {mode:'list', currency:''});
  return inventoryPreferences.get(scope);
}

function stockClassBadge(value) {
  const names = {used:'Used · Margin', new:'New · Normal VAT', consigned:'Consigned'};
  return Object.hasOwn(names, value) ? '<span class="inventory-class class-' + value + '">' + names[value] + '</span>' : '';
}

function convertedInventoryPrice(cents) {
  const code = inventoryPrefs().currency, rate = rateSnapshot?.rates?.[code];
  if (!['current','cached'].includes(rateSnapshot?.status) || !rate || !Number.isSafeInteger(cents) || cents < 0) return '';
  // The ECB's decimal is foreign currency per EUR. Round once to a foreign minor unit.
  const parts = String(rate).split('.');
  const places = parts[1]?.length || 0, divisor = 10n ** BigInt(places);
  const rounded = (2n * BigInt(cents) * BigInt(parts.join('')) + divisor) / (2n * divisor);
  return new Intl.NumberFormat('en-IE', {style:'currency', currency:code, currencyDisplay:'code'}).format(Number(rounded)/100);
}

function inventorySecondary(cents) {
  if (!inventoryPrefs().currency || !Number.isSafeInteger(cents)) return '';
  return '<small class="inventory-secondary" data-inventory-cents="' + cents + '">' + esc(convertedInventoryPrice(cents)) + '</small>';
}

function inventoryDisplayTools() {
  const {mode,currency} = inventoryPrefs();
  return '<div class="inventory-display-tools"><label>View <select id="inventory-mode">' +
    '<option value="list">List</option><option value="gallery"' + (mode==='gallery'?' selected':'') + '>Collector gallery</option></select></label>' +
    '<label>Secondary currency <select id="inventory-currency"><option value="">None (EUR only)</option>' +
    ['NOK','SEK'].map(code=>'<option' + (currency===code?' selected':'') + '>'+code+'</option>').join('') +
    '</select></label><span id="inventory-rate-info" role="status"></span></div>';
}

function rateNote() {
  const code = inventoryPrefs().currency, fx = rateSnapshot;
  if (!code) return '';
  if (!fx) return 'Looking up the ECB reference rate…';
  const dated = fx.as_of ? ' · rate date ' + fx.as_of : '';
  if (fx.status === 'stale') return 'ECB rate is stale' + dated + '. Showing EUR only.';
  if (!fx.rates?.[code]) return 'ECB rate unavailable. Showing EUR only.';
  const checked = fx.checked_at ? ' · checked ' + dateFmt(fx.checked_at,true) : '';
  return (fx.status==='cached' ? 'ECB unavailable · last verified rate' : 'European Central Bank') +
    ' · EUR 1 = ' + fx.rates[code] + ' ' + code + dated + checked;
}

function updateInventoryRates() {
  const info = document.getElementById('inventory-rate-info');
  if (!info) return;
  info.textContent = rateNote();
  for (const node of document.querySelectorAll('[data-inventory-cents]')) {
    node.textContent = convertedInventoryPrice(Number(node.dataset.inventoryCents));
  }
}

async function loadInventoryRates() {
  clearTimeout(rateTimer);
  if (view !== 'inventory' || !state.user || !inventoryPrefs().currency) return;
  updateInventoryRates();
  if (Date.now() >= rateExpiry) {
    if (!rateRequest) rateRequest = call('/api/inventory/display-rates').then(value => {
      rateSnapshot = value;
      rateExpiry = Date.now() + (value.status === 'current' ? 15*60000 : 60000);
    }).catch(() => {
      rateSnapshot = {status:'unavailable', rates:{}};
      rateExpiry = Date.now() + 60000;
    }).finally(() => {rateRequest=null;});
    await rateRequest;
    if (view !== 'inventory' || !state.user || !inventoryPrefs().currency) return;
    updateInventoryRates();
  }
  clearTimeout(rateTimer);
  rateTimer = setTimeout(loadInventoryRates, Math.max(500, rateExpiry-Date.now()));
}

function pageButtons(value, attribute, unit) {
  const noun = value.total===1 ? (unit==='copies'?'copy':'printing') : unit;
  return '<div class="table-foot"><span>'+value.total+' '+noun+'</span><div>' +
    '<button type="button" class="icon-btn" '+attribute+'="'+(value.page-1)+'" aria-label="Previous page"'+
    (value.page<=1?' disabled':'')+'>'+icon('left',15)+'</button><span>Page '+value.page+' / '+value.pages+'</span>'+
    '<button type="button" class="icon-btn" '+attribute+'="'+(value.page+1)+'" aria-label="Next page"'+
    (value.page>=value.pages?' disabled':'')+'>'+icon('chevron',15)+'</button></div></div>';
}

function galleryTile(group) {
  const c=group.card;
  const print = [c.set_name, c.number && '#'+c.number, c.language, c.finish, c.catalog_variant, c.product_sku].filter(Boolean).join(' · ');
  const identifier = c.catalog_id || (!c.product_sku && (!c.set_name || !c.number || !c.language || !c.finish) ? c.id : '');
  const price = money(group.min_cents) + (group.max_cents!==group.min_cents ? ' – '+money(group.max_cents) : '');
  const converted = [group.min_cents];
  if (group.max_cents!==group.min_cents) converted.push(group.max_cents);
  return '<button class="printing-tile" type="button" data-gallery-copies="'+esc(c.id)+'">'+
    '<span class="printing-art">'+illustration(c)+'<span class="printing-count" aria-label="'+group.count+' copies">×'+group.count+'</span></span>'+
    '<strong>'+esc(c.name)+'</strong><span class="printing-classes">'+group.classes.map(stockClassBadge).join('')+'</span>'+
    '<span>'+esc(print || c.id)+'</span>'+(identifier ? '<small>'+esc(identifier)+'</small>':'')+
    (c.artwork?.match_note ? '<small>Suggested image</small>' : '')+
    '<span class="printing-price">'+esc(price)+converted.map(inventorySecondary).join('')+'</span></button>';
}

async function loadInventoryGallery(target) {
  const seq = ++galleryRequest, query = registerQuery().toString();
  target.innerHTML = '<p class="form-intro" role="status">Loading printings…</p>';
  try {
    const value = await call('/api/inventory/gallery?' + query);
    if (!target.isConnected || seq!==galleryRequest || inventoryPrefs().mode !== 'gallery' || registerQuery().toString()!==query) return;
    page = value.page;
    target.innerHTML = value.total ? '<div class="printing-grid">'+value.items.map(galleryTile).join('')+'</div>'+
      pageButtons(value,'data-gallery-page','printings') : empty('search','No matching stock','Try a different search or clear your filters.', btn('Clear filters','clear'));
  } catch (error) {
    if (target.isConnected && seq===galleryRequest && inventoryPrefs().mode==='gallery') target.textContent=error.message;
  }
}

function comparisonRows(value) {
  return value.cards.map(c => '<article class="printing-copy"><div><button type="button" class="record-link" data-detail="'+esc(c.id)+'">'+esc(c.name)+
    '</button> '+stockClassBadge(c.stock_class)+'<small>'+esc(c.id)+'</small></div><dl>' +
    [['Condition',c.condition],['Grade',[c.grading_company,c.grade].filter(Boolean).join(' ')],
     ['Ask price',money(c.price_cents)],[stockLocationLabel(c),c.location],['Status',serviceIdOf(c) ? 'Out for service' : label(statusOf(c))]].map(([name,detail])=>
       '<div><dt>'+name+'</dt><dd>'+esc(detail||'—')+(name==='Ask price'?inventorySecondary(c.price_cents):'')+'</dd></div>').join('')+
    '</dl></article>').join('');
}

async function openGalleryCopies(id) {
  const query = registerQuery();
  query.set('id', id);
  openDialog('Compare copies','<div class="dialog-body" id="gallery-comparison" aria-live="polite"></div>',
             {size:'large',kicker:'Inventory',resumeSale:true});
  const box = dialog.querySelector('#gallery-comparison');
  let sequence = 0;
  async function show(number) {
    const seq = ++sequence;
    query.set('page',number);
    box.textContent = 'Loading copies…';
    try {
      const value = await call('/api/inventory/gallery/copies?' + query);
      if (seq!==sequence || !box.isConnected || !dialog.open) return;
      box.innerHTML = value.total ? comparisonRows(value) + pageButtons(value,'data-comparison-page','copies') : 'No matching copies.';
    } catch(error) {if (seq===sequence && box.isConnected) box.textContent = error.message;}
  }
  box.addEventListener('click',e => {
    const next = e.target.closest('[data-comparison-page]');
    if (next) show(next.dataset.comparisonPage);
  });
  await show(1);
}

document.addEventListener('change', e => {
  if (e.target.id === 'inventory-mode') {
    inventoryPrefs().mode = e.target.value === 'gallery' ? 'gallery' : 'list';
    page = 1;
    updateRegister();
  }
  if (e.target.id === 'inventory-currency') {
    inventoryPrefs().currency = ['NOK','SEK'].includes(e.target.value) ? e.target.value : '';
    updateRegister();
    loadInventoryRates();
  }
});
document.addEventListener('click', e => {
  const tile = e.target.closest?.('[data-gallery-copies]'), next=e.target.closest?.('[data-gallery-page]');
  if (tile) openGalleryCopies(tile.dataset.galleryCopies);
  if (next) {page=Number(next.dataset.galleryPage);updateRegister();}
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && view==='inventory') loadInventoryRates();
});
