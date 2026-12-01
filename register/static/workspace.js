'use strict';
const app = document.getElementById('app'),
  dialog = document.getElementById('dialog'),
  notice = document.getElementById('notice');
const esc = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const paths = {
  inventory: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  cards: 'M8 5h12v16H8zM5 17 3 4l12-2m-3 12 2-4 2 4-2 3z',
  count: 'M8 5H5v16h14V5h-3M9 3h6v4H9zm-1 11 3 3 5-6',
  audit: 'M6 3h9l4 4v14H6zM14 3v5h5M9 12h7m-7 4h5',
  channels: 'M9 3h6v5H9zM2 16h6v5H2zm14 0h6v5h-6zM12 8v4m-7 4v-4h14v4',
  team: 'M12 8a3 3 0 1 1-6 0 3 3 0 0 1 6 0M3 20v-2a6 6 0 0 1 12 0v2m0-15a3 3 0 0 1 0 6m2 3a5 5 0 0 1 4 5',
  assistants: 'M7 8h10a3 3 0 0 1 3 3v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a3 3 0 0 1 3-3zm5 0V4m-1-1h2M8 13h1m6 0h1m-7 4h6',
  feedback: 'M21 4H3v13h4v4l5-4h9zM7 9h10m-10 4h7',
  plus: 'M12 5v14M5 12h14',
  scan: 'M3 8V4h5m8 0h5v4m0 8v4h-5m-8 0H3v-4m4-8v8m3-8v8m4-8v8m3-8v8',
  qr: 'M3 3h6v6H3zm12 0h6v6h-6zM3 15h6v6H3zm10-2v4h4v4m4-8v3m0 4h-1m-7 0h-1',
  tag: 'm3 3 8 .1 10 10-8 8L3 11zM7 7.5h1',
  cash: 'M2 5h20v14H2zM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0M5 9h1m12 6h1',
  wallet: 'M3 7V5l13-3 1 4M3 6h18v15H3zm18 5h-6v5h6m-3-2.5h.1',
  shield: 'm12 2 8 3v6c0 5-3 8-8 11-5-3-8-6-8-11V5zm-4 10 3 3 5-6',
  search: 'M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0m-1 5 5 5',
  filter: 'M3 6h8m6 0h4M3 12h3m5 0h10M3 18h10m6 0h2M12 4v4m-5 2v4m8 2v4',
  x: 'm6 6 12 12M18 6 6 18',
  chevron: 'm9 5 7 7-7 7',
  down: 'm6 9 6 6 6-6',
  left: 'm15 5-7 7 7 7',
  print: 'M6 9V3h12v6M6 17H3V9h18v8h-3M6 14h12v7H6zM17 12h1',
  menu: 'M3 6h18M3 12h18M3 18h18',
  out: 'M12 3H4v18h8m3-15 6 6-6 6m5-6H9',
  location: 'M19 10c0 5-7 11-7 11S5 15 5 10a7 7 0 0 1 14 0zm-5 0a2 2 0 1 1-4 0 2 2 0 0 1 4 0',
  upload: 'M12 16V3m-5 5 5-5 5 5M4 15v6h16v-6',
  download: 'M12 3v13m-5-5 5 5 5-5M4 16v5h16v-5',
  store:
    'M4 11v10h16V11M3 7l2-4h14l2 4v3a3 3 0 0 1-5 2 3 3 0 0 1-4 0 3 3 0 0 1-4 0 3 3 0 0 1-5-2zM9 21v-6h6v6',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
  warn: 'm12 3 10 18H2zm0 6v5m0 3v.5',
  chart: 'M3 3v17h18M6 15l4-4 3 2 6-7',
  panel: 'M3 4h18v16H3zM9 4v16',
  box: 'm12 2 9 5-9 5-9-5zM3 7v10l9 5 9-5V7m-9 5v10',
};
const icon = (name, size = 18) =>
  `<svg aria-hidden="true" focusable="false" class="icon" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name] || ''}"/></svg>`;
const views = {
  'rafchu-handoff': { label: 'Receive Rafchu stock', icon: 'upload' },
  inventory: { label: 'Find stock', icon: 'search' },
  'price-checker': { label: 'Price a buy-in', icon: 'tag' },
  'customer-offers': { label: 'Customer offers', icon: 'cards' },
  consignments: { label: 'Consignments', icon: 'wallet' },
  credits: { label: 'Store credit', icon: 'wallet' },
  products: { label: 'Store products', icon: 'box' },
  checkout: { label: 'Checkout', icon: 'cash' },
  shifts: { label: 'Till shifts', icon: 'wallet' },
  fulfillment: { label: 'Order fulfillment', icon: 'box' },
  pickups: { label: 'Pickups', icon: 'store' },
  'shelf-tags': { label: 'Shelf tags', icon: 'tag' },
  stocktakes: { label: 'Stock control', icon: 'count' },
  finance: { label: 'Finance', icon: 'chart' },
  audit: { label: 'Activity & accounting', icon: 'audit' },
  channels: { label: 'Pricing & channels', icon: 'channels' },
  assistants: { label: 'AI assistants', icon: 'assistants' },
  team: { label: 'Team', icon: 'team' },
  'founder-tickets': { label: 'Shop tickets', icon: 'count' },
  feedback: { label: 'Feedback queue', icon: 'feedback' },
};
const money = (n) =>
  n === null || n === undefined || n === ''
    ? '—'
    : new Intl.NumberFormat('en-IE', { style: 'currency', currency: 'EUR' }).format(Number(n) / 100);
const dateFmt = (v, time = false) => {
  if (!v) return '—';
  let d = new Date(v);
  return isNaN(d)
    ? String(v)
    : new Intl.DateTimeFormat('en-GB', {
        day: '2-digit',
        month: 'short',
        year: 'numeric',
        ...(time ? { hour: '2-digit', minute: '2-digit' } : {}),
      }).format(d);
};
const pretty = (s) =>
  String(s ?? '')
    .replace(/_/g, ' ')
    .replace(/^./, (c) => c.toUpperCase());
const labels = {
  in_stock: 'In stock',
  held: 'On hold',
  sold: 'Sold',
  written_off: 'Written off',
  returned_to_owner: 'Returned to owner',
  opened: 'Opened',
  'package.opened': 'Sealed packaging opened',
  'package.created': 'Unit unpacked',
  'sealed.market_sample': 'Sealed product market evidence recorded',
  'sealed.market_guide': 'Sealed product guide price received',
  'sealed.market_link': 'Sealed product price source reviewed',
  'sealed.market_approval': 'Sealed product price approved',
  'web_product.mapping': 'Online product listing updated',
  'processor.reconciled': 'Payment settlement compared',
  cardmarket: 'Cardmarket',
  cardmarket_listings: 'Lowest matching Cardmarket listing',
  cardladder: 'Card Ladder',
  manual: 'Manual',
  receive: 'Card received',
  receive_lot: 'Supplier lot received',
  'checkout.receipt': 'Till receipt recorded',
  'service.listings_reviewed': 'Updated listings approved',
  'service.sent': 'Sent for grading or repair',
  'grading.corrected': 'Slab grading corrected',
  'grading.listings_reviewed': 'Corrected slab listings reviewed',
  'service.returned': 'Returned from grading or repair',
  'labels.request': 'Inventory label print requested',
  'artwork.confirmed': 'Reference image confirmed',
  'artwork.rejected': 'Reference images rejected',
  'buy_in.opened': 'Purchase comparison requested',
  'buy_in.observed': 'Purchase market evidence recorded',
  'buy_in.rates': 'Shop offer rates changed',
  'buy_in.settled': 'Buy-in deal completed',
  'pickup.open': 'Pickup reserved', 'pickup.hold': 'Copy reserved',
  'pickup.release': 'Pickup unit released', 'pickup.close': 'Pickup closed',
  scan_stocktake: 'Stocktake scans saved',
  'stocktake.quantity': 'Loose stock count saved',
  'stocktake.late_scan': 'Late stocktake observations saved',
  review_stocktake_case: 'Stocktake investigation updated',
  link_catalog: 'Catalog printing linked',
  accept_catalog_mapping: 'Cardmarket match accepted',
  sell: 'Sale recorded',
  move: 'Location changed',
  writeoff: 'Write-off approved',
  request_writeoff: 'Write-off requested',
  return_sale: 'Sale returned',
  price: 'Price updated',
  start_stocktake: 'Stocktake opened',
  stocktake: 'Stocktake completed',
};
const label = (s) => labels[s] || pretty(s);
const brand = () =>
  `<span class="brand"><img class="brand-crest" src="/static/rafchu-logo.png" alt=""><span class="brand-copy"><img class="brand-word" src="/static/rafchu-wordmark.svg" alt="Rafchu Register"><span class="brand-sub">${session.workspace === 'iida' ? "Iida inventory" : "Inventory system"}</span></span></span>`;
const btn = (caption, act, ico = '', cls = 'secondary', attr = '') =>
  `<button type="button" class="btn ${cls}" data-act="${act}" ${attr}>${ico ? icon(ico, 16) : ''}${esc(caption)}</button>`;
const chip = (s) =>
  `<span class="chip ${['in_stock', 'held', 'sold', 'written_off', 'pending', 'approved', 'rejected', 'open', 'completed'].includes(s) ? s : ''}"><i></i>${esc(label(s))}</span>`;
const heading = (title, sub, actions = '') =>
  `<header class="page-heading ${view === 'inventory' ? 'inventory-hero' : 'section-heading'}"><div class="heading-text"><h1>${esc(title)}</h1><p>${esc(sub)}</p></div>${actions ? `<div class="heading-actions">${actions}</div>` : ''}${view === 'inventory' ? '<div class="hero-wave" aria-hidden="true"></div><img class="hero-mascot" src="/static/rafchu-logo.png" width="180" height="180" alt="">' : ''}</header>`;
const empty = (ico, title, sub, act = '') =>
  `<div class="empty"><span class="empty-icon">${icon(ico, 24)}</span><h3>${esc(title)}</h3><p>${esc(sub)}</p>${act}</div>`;
const section = (title, inner, extra = '') =>
  `<section class="panel block"><div class="panel-head"><h2>${esc(title)}</h2>${extra}</div>${inner}</section>`;
function input(name, title, opts = {}) {
  const {
    type = 'text',
    value = '',
    required = false,
    list,
    placeholder = '',
    hint = '',
    attrs = '',
    wide = false,
  } = opts;
  let field;
  if (list) {
    field = `<select name="${name}" ${required ? 'required' : ''} ${attrs}>${list
      .map((item) => {
        const [v, s] = Array.isArray(item) ? item : [item, item];
        return `<option value="${esc(v)}" ${String(v) === String(value) ? 'selected' : ''}>${esc(s)}</option>`;
      })
      .join('')}</select>`;
  } else if (type === 'textarea') {
    field = `<textarea name="${name}" rows="4" placeholder="${esc(placeholder)}" ${required ? 'required' : ''} ${attrs}>${esc(value)}</textarea>`;
  } else {
    field = `<input type="${type}" name="${name}" value="${esc(value)}" placeholder="${esc(placeholder)}" ${required ? 'required' : ''} ${attrs}>`;
  }
  return `<label class="field ${wide ? 'wide' : ''}"><span>${esc(title)}${required ? ' <b aria-hidden="true">*</b>' : ''}</span>${field}${hint ? `<small>${esc(hint)}</small>` : ''}</label>`;
}
const required = { required: true },
  eur = {
    required: true,
    type: 'number',
    attrs: 'min="0" max="1000000000" step="0.01" inputmode="decimal"',
  };
const stockClassLabels={used:'Used · margin scheme',new:'New · normal VAT',consigned:'Consigned · margin scheme on retained share'};
function stockClassField(value='',allowConsignment=true) {
  return input('stock_class','Stock class',{...required,value,
    list:[['','Choose treatment'],...Object.entries(stockClassLabels).filter(([id])=>allowConsignment||id!=='consigned')],
    hint:'Choose the treatment supported by the acquisition document or consignment agreement.'});
}
function consignmentFields(copy={},isCard=true) {
  return input('consignor_ref','Consignor account code',{value:copy.consignor_ref||'',attrs:'data-owner-field maxlength="64" pattern="[A-Za-z0-9][A-Za-z0-9._\\-]{0,63}"',hint:'Reuse the owner’s account code for future payouts.'})+
    input('owner_percent','Owner share (%)',{type:'number',value:(copy.owner_bps ?? 8000)/100,
      attrs:'data-owner-field step="0.01" min="0" max="100"',hint:'Use the percentage on this agreement.'})+
    input('agreement_ref','Consignment agreement reference',{value:copy.agreement_ref||'',attrs:'data-owner-field maxlength="120"',
      hint:'For eligible second-hand goods sold in Rafchu Register’s own name.'})+
    input('appraised_market_eur',isCard?'Appraised market value per card (€)':'Appraised market value per unit (€)',{
      type:'number',value:copy.appraised_market_cents==null?'':(copy.appraised_market_cents/100).toFixed(2),
      attrs:'data-owner-field '+(isCard?'data-customer-card ':'')+'step="0.01" min="0.01" inputmode="decimal"',
      hint:'Optional. Record the appraisal if one is available.'});
}

function lotConsignmentFields(line,lines,isCard) {
  if(line.stock_class) return consignmentFields(line,isCard);
  const prior=lines.find(row=>row.stock_class==='consigned');
  // Reuse the lot's agreement. Each new line needs its own physical item's appraisal.
  return consignmentFields(prior?{consignor_ref:prior.consignor_ref,owner_bps:prior.owner_bps,agreement_ref:prior.agreement_ref}:{},isCard);
}

function consignmentShare(terms) {
  return Number.isInteger(terms?.owner_bps) && Number.isInteger(terms.keep_bps)?
    (terms.owner_bps/100)+'% to owner · '+(terms.keep_bps/100)+'% to Rafchu Register':'';
}

function bindStockClass(form,costName) {
  const choice=form.elements.stock_class,appraisal=form.elements.appraised_market_eur;
  const sync=()=>{
    const consigned=choice.value==='consigned';
    form.querySelectorAll('[data-owner-field]').forEach(field=>{
      field.closest('label').hidden=!consigned;field.disabled=!consigned;field.required=consigned;
    });
    appraisal.required=false;
    const cost=form.elements[costName];
    if (cost && consigned && !cost.readOnly) {
      cost.dataset.ownedCost=cost.value;cost.value='0.00';cost.readOnly=true;
    } else if (cost && !consigned && cost.dataset.ownedCost!==undefined) {
      cost.value=cost.dataset.ownedCost;delete cost.dataset.ownedCost;cost.readOnly=false;
    }
  };
  choice.addEventListener('change',sync);sync();
}
function lotClassInput(form) {
  const stock_class=form.elements.stock_class.value;
  if(stock_class!=='consigned') return {stock_class};
  const rate=form.elements.owner_percent.value,appraisal=form.elements.appraised_market_eur;
  const owner_bps=Math.round(Number(rate)*100);
  if(!rate.trim() || !Number.isInteger(owner_bps) || owner_bps<0 || owner_bps>10000)
    throw Error('Enter the agreed owner share from 0 to 100%.');
  const cents=appraisal.value.trim()?toCents(appraisal.value):null;
  if(cents!=null && cents<=0) throw Error('Enter a positive appraised market value.');
  return {stock_class,owner_bps,consignor_ref:form.elements.consignor_ref.value.trim().toUpperCase(),
    agreement_ref:form.elements.agreement_ref.value.trim(),...(cents==null?{}:{appraised_market_cents:cents})};
}
let session = {},
  state = {},
  view = 'inventory',
  page = 1,
  q = '',
  status = '',
  kind = '',
  place = '',
  stockClassFilter='',
  selected = new Set(),
  sort = 'recent';
let activeCard = '',
  menu = false,
  attempts = new Map(),
  loadSequence = 0,
  toastTimer,
  cameraStream = null;
function toast(s) {
  notice.textContent = s;
  notice.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => notice.classList.remove('show'), 3800);
}
const manager = () => ['owner', 'manager'].includes(state.user?.role);
const shortName = (s) =>
  String(s || '')
    .trim()
    .split(/\s+/)
    .map((s) => s[0])
    .slice(0, 2)
    .join('')
    .toUpperCase() || 'TK';
async function call(path, body, token, signal) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    if (session.csrf) headers['X-CSRF-Token'] = session.csrf;
    if (token) headers['Idempotency-Key'] = token;
  }
  let r;
  try {
    r = await fetch(path, {
      method: body === undefined ? 'GET' : 'POST',
      headers,
      credentials: 'same-origin',
      signal,
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    connectionState('offline');
    throw Error('Could not reach the store server. Check the connection and try again.');
  }
  let data;
  try {
    data = await r.json();
  } catch {
    throw Error('The store server returned an unreadable response.');
  }
  if (!r.ok) {
    if (r.status === 401 && state.user) {
      state = {};
      session = {};
      dialog.close();
      await boot();
    }
    const error = Error(data.error || 'The operation could not be completed.');
    error.status = r.status;
    throw error;
  }
  return data;
}
let passwordRequired = false;
async function refresh() {
  const seq = ++loadSequence;
  if (!state.user && session.user) state = {user:session.user,demo:session.demo,cards:[]};
  const params = registerQuery(), signature = params.toString();
  params.set('compact','1');
  for (const id of pinnedCopies()) params.append('pin',id);
  const value = await call('/api/state?' + params);
  if (seq !== loadSequence) return;
  if (value.register) {
    if (signature === registerQuery().toString()) page = value.register.page;
    value.register.key = signature === registerQuery().toString() ? signature :
      new URLSearchParams({...Object.fromEntries(new URLSearchParams(signature)),page:String(value.register.page)}).toString();
  }
  state = value;
  connectionState('current');
}
async function boot() {
  try {
    session = await call('/api/session');
    passwordRequired = Boolean(session.user?.must_change_password);
    if (!session.user || passwordRequired) {
      authPage();
      return;
    }
    if (/^\/price-checker\/research\/IR-[0-9A-F]{16}$/.test(location.pathname)) {
      location.reload();
      return;
    }
    await refresh();
    view = allowedView(location.hash.slice(1));
    render();
    const id = new URLSearchParams(location.search).get('card');
    if (id) cardDetail(id);
  } catch (e) {
    app.innerHTML = `<main id="main" class="boot">${brand()}<h1>Workspace unavailable</h1><p>${esc(e.message)}</p>${btn('Try again', 'reload')}<button type="button" data-feedback-page="Workspace unavailable">Feedback</button></main>`;
  }
}
function authPage() {
  window.unmountAssistantSetup?.();
  window.unmountPriceChecker?.();
  const setup = session.needs_setup;
  const passwordFields =
    input('current_password', 'Temporary password', {
      type: 'password',
      ...required,
      wide: true,
      attrs: 'autocomplete="current-password"',
    }) +
    input('new_password', 'New password', {
      type: 'password',
      ...required,
      wide: true,
      attrs: 'autocomplete="new-password" minlength="12" maxlength="256"',
      hint: 'Use at least 12 characters.',
    });
  app.innerHTML = `<main id="main" class="auth"><section class="auth-form"><div>${brand()}</div><div class="auth-inner"><div class="eyebrow">${session.founders_test ? "Founders’ test register" : "Store workspace"}</div><h1>${passwordRequired ? 'Choose your password' : setup ? 'Set up your store' : 'Welcome back'}</h1><p>${passwordRequired ? 'Replace the temporary password for ' + esc(session.user.name) + ' to open the store.' : setup ? 'Create the owner account for Rafchu Register’s store inventory.' : session.founders_test ? 'Sign in with your founder login to try the register using a copy of Rafchu’s inventory.' : 'Sign in to manage your inventory and record stock movements.'}</p><form data-form="${passwordRequired ? 'password' : 'auth'}"><div class="form-grid">${passwordRequired ? passwordFields : input('name', 'Staff name', { ...required, wide: true, attrs: 'autocomplete="username" maxlength="80" autofocus' }) + input('password', setup ? 'Create password' : 'Password', { ...required, wide: true, type: 'password', attrs: setup ? 'autocomplete="new-password" minlength="12" maxlength="256"' : 'autocomplete="current-password" maxlength="256"', hint: setup ? 'Use at least 12 characters.' : '' })}</div><div class="form-error" role="alert" hidden></div><button type="submit" class="btn primary auth-submit">${passwordRequired ? 'Save new password' : setup ? 'Create owner account' : 'Sign in'} ${icon('arrow', 16)}</button></form>${!passwordRequired && session.demo_available ? `<a class="demo-link" href="/demo">Explore the demo workspace ${icon('arrow', 15)}</a>` : ''}</div><footer class="auth-footer">${!passwordRequired && !setup ? '<a href="/sell-trade">Sell or trade your cards</a> · ' : ''}Rafchu Register <span>·</span> Inventory operations <button type="button" data-feedback-page="${passwordRequired ? 'Password change' : setup ? 'Store setup' : 'Sign-in'}">Feedback</button></footer></section><aside class="auth-art" aria-hidden="true"><div class="poster-wave"></div><img class="poster-word" src="/static/rafchu-wordmark.svg" alt=""><div class="poster-hill"></div><img class="poster-mascot" src="/static/rafchu-logo.png" alt=""><div class="poster-ticket">${icon('qr', 32)}<span>Inventory label<strong>TK–00001</strong></span></div></aside></main>`;
}
function canManageAssistants() {
  return state.user?.role === 'owner' && !(state.demo ?? session.demo);
}
function allowedView(route) {
  if (!Object.hasOwn(views, route)) return 'inventory';
  if (route === 'assistants' && !canManageAssistants()) return 'inventory';
  if (route === 'rafchu-handoff' && !manager()) return 'inventory';
  if (route === 'team' && state.user?.role !== 'owner') return 'inventory';
  if (route === 'founder-tickets' && !session.can_manage_founder_tickets) return 'inventory';
  if (route === 'feedback' && !state.can_review_feedback) return 'inventory';
  if (['credits', 'consignments', 'finance'].includes(route) && !manager()) return 'inventory';
  return route;
}
function navItem(k) {
  const v = views[k];
  return `<button type="button" data-nav="${k}" class="nav-item ${view === k ? 'active' : ''}" ${view === k ? 'aria-current="page"' : ''}>${icon(v.icon, 18)}<span>${esc(v.label)}</span></button>`;
}
function saleShortcutText(basket) {
  return {
    title: basket.active && view !== 'checkout' ? 'Resume sale' : 'Checkout',
    detail: basket.count ? `${basket.count} ${basket.count === 1 ? 'item' : 'items'} · ${money(basket.totalCents)}` : '',
  };
}
function counterNav(layout, basket) {
  const sale = saleShortcutText(basket);
  const checkout = `<button type="button" class="nav-item${view === 'checkout' ? ' active' : ''}" data-nav="checkout" ${view === 'checkout' ? 'aria-current="page"' : ''}>${icon('cash',18)}<span class="counter-sale-copy"><span data-sale-title>${sale.title}</span><small data-sale-detail ${sale.detail ? '' : 'hidden'}>${esc(sale.detail)}</small></span></button>`;
  return `<nav aria-label="Counter" class="counter-nav counter-${layout}"><span class="nav-label">Counter</span>${checkout}${navItem('inventory')}${navItem('price-checker')}</nav>`;
}
function updateCounterSaleShortcut() {
  const basket = counterBasketSummary(), sale = saleShortcutText(basket);
  document.querySelectorAll('[data-sale-title]').forEach(el => { el.textContent = sale.title; });
  document.querySelectorAll('[data-sale-detail]').forEach(el => {
    el.textContent = sale.detail;
    el.hidden = !sale.detail;
  });
  const resume = dialog.querySelector('[data-act="resume-sale"]');
  if (resume) resume.hidden = !basket.active;
}
function render() {
  if (!state.user) return;
  view = allowedView(view);
  if (view !== 'assistants') window.unmountAssistantSetup?.();
  if (view !== 'price-checker') window.unmountPriceChecker?.();
  document.title = `${views[view].label} · ${session.workspace === "iida" ? "Iida" : "Rafchu"} Register`;
  const demo = Boolean(state.demo ?? session.demo);
  const basket = counterBasketSummary();
  app.innerHTML = `<div class="workspace">${menu ? '<button class="scrim" aria-label="Close navigation" data-act="menu"></button>' : ''}<aside class="sidebar ${menu ? 'open' : ''}"><a href="#inventory" class="brand-link" data-nav="inventory">${brand()}</a>${counterNav('sidebar', basket)}<nav aria-label="Main navigation" class="workspace-nav"><span class="nav-label">Workspace</span>${['customer-offers', 'shifts', 'pickups', 'fulfillment', 'shelf-tags', 'stocktakes', 'audit'].map(navItem).join('')}<span class="nav-label second">Management</span>${navItem('products')}${manager() ? navItem('rafchu-handoff') : ''}${manager()?navItem('finance')+navItem('consignments')+navItem('credits'):''}${navItem('channels')}${canManageAssistants() ? navItem('assistants') : ''}${state.user.role === 'owner' ? navItem('team') : ''}${session.can_manage_founder_tickets ? navItem('founder-tickets') : ''}${state.can_review_feedback ? navItem('feedback') : ''}</nav><div class="side-bottom"><div class="store-plate">${icon('store', 19)}<div><strong>${demo ? 'Demo workspace' : 'Rafchu Register'}</strong>${demo ? '<a class="switch-store" href="/store">Open live store ↗</a>' : session.founders_test ? '<small>Founders’ test register</small>' : '<small>Physical store</small>'}</div></div><div class="profile"><button type="button" class="avatar" data-act="password" title="Change password" aria-label="Change password">${esc(shortName(state.user.name))}</button><div><strong>${esc(state.user.name)}</strong><small>${esc(pretty(state.user.role))}</small></div><button type="button" class="icon-btn" data-act="logout" title="Sign out" aria-label="Sign out">${icon('out', 16)}</button></div></div></aside><div class="main-col"><header class="topbar"><div class="crumb"><button class="mobile-menu icon-btn" type="button" data-act="menu" aria-label="Open navigation">${icon('menu', 20)}</button><span class="desk">${icon('panel', 16)}</span><span class="crumb-root">Workspace</span><span class="slash">/</span><strong>${esc(views[view].label)}</strong></div><div class="top-tools"><div class="top-meta"><span id="connection-message" role="status" aria-live="polite">${connectionText()}</span><span class="workspace-dot"></span>${demo ? 'Demo store' : session.founders_test ? 'Founders’ test register' : 'Store workspace'}</div><button type="button" data-feedback-page="${esc(views[view].label)}">Feedback</button></div></header>${counterNav('mobile', basket)}<main id="main" tabindex="-1">${content()}</main></div></div>`;
  if (view === 'inventory') {
    if (inventoryPrefs().mode === 'gallery' || (state.register && state.register.key !== registerQuery().toString())) requestRegister();
    loadInventoryRates();
  }
  if (view === 'rafchu-handoff') mountRafchuHandoff();
  if (view === 'assistants') window.mountAssistantSetup(document.querySelector('[data-assistant-setup]'));
  if (view === 'price-checker') mountPriceChecker();
  if (view === 'customer-offers') mountCustomerOffers();
  if (view === 'shelf-tags') mountShelfTags();
  if (view === 'finance') mountFinance();
  if (view === 'credits') mountCredits();
  if (view === 'feedback') mountFeedbackQueue();
  if (view === 'founder-tickets') mountFounderTickets();
  if (view === 'consignments') mountConsignments();
  if (view === 'fulfillment') mountFulfillment();
  if (view === 'shifts') mountShifts();
  if (view === 'products') mountProducts();
  if (view === 'checkout') mountCheckout();
  if (view === 'pickups') mountPickups();
}
function content() {
  switch (view) {
    case 'rafchu-handoff':
      return rafchuHandoffView();
    case 'customer-offers':
      return customerOffersView();
    case 'price-checker':
      return priceCheckerView();
    case 'assistants':
      return heading('Personal AI assistants', 'Connect an assistant to Rafchu Register and choose which shop tasks it can perform.') +
        '<div data-assistant-setup></div>';
    case 'founder-tickets':
      return founderTicketsView();
    case 'feedback':
      return feedbackQueueView();
    case 'consignments':
      return consignmentView();
    case 'finance':
      return financeView();
    case 'credits':
      return creditView();
    case 'fulfillment':
      return fulfillmentView();
    case 'shifts':
      return shiftView();
    case 'products':
      return productsView();
    case 'pickups':
      return pickupView();
    case 'checkout':
      return checkoutView();
    case 'shelf-tags':
      return shelfTagsView();
    case 'stocktakes':
      return stockControl();
    case 'audit':
      return auditView();
    case 'channels':
      return channelView();
    case 'team':
      return teamView();
    default:
      return inventory();
  }
}
function metric(title, value, foot, ico, dark = false) {
  return `<article class="metric ${dark ? 'dark' : ''}"><div class="metric-top"><span>${esc(title)}</span>${icon(ico, 17)}</div><strong>${esc(value)}</strong><small>${esc(foot)}</small></article>`;
}
const cards = () => state.cards || [],
  findCard = (id) => cards().find((c) => String(c.id).toUpperCase() === String(id).toUpperCase()),
  graded = (c) => c.kind === 'graded' || Boolean(c.grading_company),
  statusOf = (c) => c.status || 'in_stock';
function rememberCard(card) {
  const index = cards().findIndex(item => item.id === card.id);
  if (index >= 0) state.cards[index] = card;
  else state.cards.push(card);
}
function artworkUrl(value) {
  if (typeof value !== 'string' || !value) return '';
  try {
    const url = new URL(value, location.origin);
    if (url.username || url.password) return '';
    if (url.origin === location.origin && url.pathname.startsWith('/api/artwork/')) return url.href;
    if (url.origin === 'https://assets.tcgdex.net' || url.origin === 'https://images.tcggo.com') return url.href;
    if (url.origin === 'https://images.scrydex.com' && /^\/pokemon\/[\w-]+\/(small|medium|large)$/.test(url.pathname)) return url.href;
    if (url.origin === 'https://tcgplayer-cdn.tcgplayer.com' && /^\/product\/\d+_in_\d+x\d+\.jpg$/.test(url.pathname)) return url.href;
    if (url.origin === 'https://pokumon.com' && /^\/wp-content\/uploads\/\d{4}\/\d{2}\/[\w-]+\.jpg$/.test(url.pathname)) return url.href;
    if (url.origin === 'https://www.pokewiki.de' && /^\/images\/[0-9a-f]\/[0-9a-f]{2}\/[\w%()-]+\.jpg$/.test(url.pathname)) return url.href;
    if (url.origin === 'https://www.pokemon-card.com' && url.pathname.startsWith('/assets/images/card_images/')) return url.href;
  } catch { /* A catalog entry can lack a usable image. */ }
  return '';
}

function illustration(card, detail = false) {
  const artwork = card.artwork || (card.source === 'TCGdex' ? card : null);
  const full = artworkUrl(artwork?.image_url);
  const thumb = artworkUrl(artwork?.thumbnail_url);
  const src = detail ? full || thumb : thumb || full;
  const alternate = detail ? thumb : full;
  const title = [card.name, card.set_name, card.number && '#' + card.number].filter(Boolean).join(' · ');
  const image = src ? `<img class="card-image" src="${esc(src)}" alt="${detail ? esc('Catalog reference artwork for ' + title) : ''}" loading="${detail ? 'eager' : 'lazy'}" decoding="async" referrerpolicy="no-referrer"${alternate && alternate !== src ? ` data-alternate="${esc(alternate)}"` : ''}>` : '';
  const frame = `<span class="card-thumb"${detail && src ? '' : ' aria-hidden="true"'}>${icon(card.product_sku ? 'box' : 'cards',detail ? 30 : 16)}${image}</span>`;
  if (!detail || card.product_sku) return frame;
  const caption = src ? [artwork.match_note ? 'Suggested image' : 'Catalog artwork',
    artwork.artwork_source || artwork.source].filter(Boolean).map(esc).join(' · ') : 'No reference image';
  const note = src && artwork.match_note ? `<span class="artwork-note">${esc(artwork.match_note)}</span>` : '';
  const sourcePage = src && artwork.reference_url?.startsWith('https://') ?
    `<a class="artwork-source-page" href="${esc(artwork.reference_url)}" target="_blank" rel="noopener noreferrer">Source record ↗</a>` : '';
  const preview = src ? `<a href="${esc(full || thumb)}" target="_blank" rel="noopener noreferrer" aria-label="${esc('Open full reference image for ' + title)}">${frame}</a>` : frame;
  return `<figure class="card-reference">${preview}<figcaption>${caption}${note}${sourcePage}</figcaption></figure>`;
}

function artworkLoadError(img) {
  const figure = img.closest('.card-reference');
  const link = figure?.querySelector('a');
  const alternate = artworkUrl(img.dataset.alternate);
  if (alternate) {
    delete img.dataset.alternate;
    if (link) link.href = alternate;
    img.src = alternate;
    return;
  }
  const frame = img.parentElement;
  img.remove();
  if (link) link.replaceWith(frame);
  frame.setAttribute('aria-hidden','true');
  if (figure) figure.querySelector('figcaption').textContent = 'Reference image unavailable';
}
function inventory() {
  const onHand = cards().filter((c) => ['in_stock', 'held'].includes(statusOf(c))),
    available = onHand.filter((c) => statusOf(c) === 'in_stock'),
    nGraded = onHand.filter(graded).length;
  const summary = state.stock_summary || {
    on_hand:onHand.length, available:available.length, graded:nGraded,
    consigned_on_hand:onHand.filter(c=>c.stock_class==='consigned').length,
    consigned_ask_cents:onHand.reduce((n,c)=>n+(c.stock_class==='consigned'?c.price_cents:0),0),
    raw:onHand.filter(c => c.kind==='raw').length, total:cards().length,
    ask_cents:onHand.reduce((n,c) => n+(c.price_cents||0),0),
    cost_cents:onHand.reduce((n,c) => n+(c.cost_cents||0),0),
    locations:[...new Set(cards().map(c=>c.location).filter(Boolean))].sort(),
  };
  const actions = btn('Receive card', 'receive', 'plus') +
    btn('Receive sealed product', 'receive-sealed', 'box') +
    btn('Grading & repair', 'card-service-board', 'cards') +
    `<button type="button" class="btn secondary" data-act="print" id="print-selection">${icon('print', 16)}<span>Print labels${selected.size ? ` (${selected.size})` : ''}</span></button>` +
    (manager() ? `<a class="btn secondary" id="inventory-export" download href="${esc(inventoryExportUrl())}">${icon('download', 16)} Export stock</a>` : '');
  const filters = input('status', 'Stock status', {
    value: status,
    list: [['', 'All statuses'], ...['in_stock', 'held', 'sold', 'opened', 'written_off', 'returned_to_owner'].map(s => [s, label(s)])],
    attrs: 'id="status"',
  }) + input('place', 'Location', {
    value: place, list: [['', 'All locations'], ...summary.locations], attrs: 'id="place"',
  }) + input('stock_class', 'Stock class', {
    value: stockClassFilter,
    list: [['', 'All classes'], ...Object.entries(stockClassLabels), ['unclassified', 'Unclassified']],
    attrs: 'id="stock-class-filter"',
  }) + btn('Clear filters', 'clear', 'x', 'text-btn');
  return `<section class="panel inventory-panel stock-lookup" aria-labelledby="stock-heading">
    <header class="stock-lookup-heading">
      <h1 id="stock-heading">Find stock</h1>
      <div class="stock-search">
        <label class="searchbox">${icon('search', 18)}<input type="search" id="search" aria-label="Search inventory" placeholder="Name, number, shelf, SKU or ID" value="${esc(q)}"></label>
        ${btn('Scan label', 'scan', 'scan', 'primary')}
      </div>
    </header>
    <div class="stock-lookup-options">
      <div class="filter-group">
        <label class="compact-select"><span class="sr">Stock type</span><select id="kind">
          ${[['', 'All types'], ['raw', 'Ungraded'], ['graded', 'Graded'], ['sealed', 'Sealed product'], ['accessory', 'Accessory']].map(([value, name]) =>
            `<option value="${value}" ${kind === value ? 'selected' : ''}>${name}</option>`).join('')}
        </select>${icon('down', 12)}</label>
        <details class="filter-pop" id="filter-pop" name="stock-options">
          <summary class="small-btn">${icon('filter', 15)} Filters${status || place || stockClassFilter ? ' •' : ''}</summary>
          <div class="filter-body">${filters}</div>
        </details>
      </div>
      <details class="filter-pop stock-tools" name="stock-options">
        <summary class="small-btn">Stock tools ${icon('down', 12)}</summary>
        <div class="filter-body"><div class="stock-tool-actions">${actions}</div>${inventoryDisplayTools()}</div>
      </details>
    </div>
    <div id="register" role="region" aria-label="Stock register">${register()}</div>
  </section>
  <details class="stock-lookup-summary"><summary>Inventory totals · ${summary.total.toLocaleString()} units</summary>
    <div class="metrics">
      ${metric('Units on hand', summary.on_hand.toLocaleString(), `${summary.available} available for sale`, 'cards', true)}
      ${metric('Asking value on hand', money(summary.ask_cents), summary.consigned_on_hand ? money(summary.consigned_ask_cents) + ' on consignment' : 'At current asking prices', 'tag')}
      ${metric('Acquisition cost', money(summary.cost_cents), 'Shop cost of stock on hand', 'wallet')}
      ${metric('Graded cards', summary.graded.toLocaleString(), `${summary.raw} ungraded cards`, 'shield')}
    </div>
  </details>`;
}
function results() {
  const needle = q.trim().toLowerCase();
  const terms=needle.split(/\s+/).filter(Boolean);
  return cards()
    .filter(
      (c) =>
        (!status || statusOf(c) === status) &&
        (!place || c.location === place) &&
        (!stockClassFilter || (c.stock_class || 'unclassified') === stockClassFilter) &&
        (!kind || c.kind === kind) &&
        (!needle ||
          terms.every(term=>[c.name,c.set_name,c.id,c.number,c.cert_number,c.location,c.product_sku,
            c.condition,c.finish,c.language,c.grading_company,c.grade].some(v=>String(v??'').toLowerCase().includes(term)))),
    )
    .sort((a, b) =>
      sort === 'name'
        ? a.name.localeCompare(b.name)
        : sort === 'price'
          ? (b.price_cents || 0) - (a.price_cents || 0)
          : String(b.received_at || '').localeCompare(String(a.received_at || '')) ||
            String(a.id).localeCompare(String(b.id)),
    );
}
function stockLocationLabel(card) {
  return card.hold_key?.startsWith('transfer:') || serviceIdOf(card) ? 'Last shop location' : 'Location';
}

function stockCopyCondition(card) {
  const grade = [card.grading_company, card.grade].filter(Boolean).join(' ');
  const value = graded(card) || card.grade ? grade : card.condition;
  if (!value) return '';
  const label = graded(card) || card.grade ? 'Grade' : 'Condition';
  return `<small class="stock-copy-condition">${label} · ${esc(value)}</small>`;
}

function stockRegisterRow(card) {
  const id = esc(card.id);
  const name = esc(card.name);
  const locationLabel = stockLocationLabel(card);
  const location = esc(card.location || 'Unrecorded');
  const printing = [card.set_name, card.number ? '#' + card.number : card.product_sku].filter(Boolean).join(' · ') || card.id;
  const variant = [card.finish, card.catalog_variant, card.language].filter(Boolean).join(' · ');
  const availability = copyStatusChip(card);
  return `<tr data-card="${id}">
    <td class="check-cell"><input aria-label="Select ${name} ${id}" type="checkbox" data-select="${id}" ${selected.has(card.id) ? 'checked' : ''}></td>
    <td><button class="card-name" type="button" data-detail="${id}">${illustration(card)}<span>
      <span class="inventory-item-title"><strong>${name}</strong>${stockClassBadge(card.stock_class)}</span>
      <small>${esc(printing)}</small>
      ${stockCopyCondition(card)}
      ${variant ? `<small class="mobile-copy-variant">${esc(variant)}</small>` : ''}
      <span class="mobile-copy-location">${icon('location', 14)}<span>${locationLabel === 'Location' ? '<span class="sr">Location </span>' : 'Last shop location · '}${location}</span></span>
      ${card.artwork?.match_note ? '<small class="suggested-art">Suggested image</small>' : ''}
    </span></button></td>
    <td><span class="type-label">${esc(stockType(card))}</span>
      ${card.product_sku ? `<small class="sub">${esc(card.product_sku)}</small>` : ''}
      <small class="sub">${esc(card.stock_class ? label(card.stock_class) : 'Unclassified')}</small></td>
    <td class="location-cell">${location}${locationLabel === 'Location' ? '' : `<small class="sub">${locationLabel}</small>`}</td>
    <td class="amount price-cell">${money(card.price_cents)}${inventorySecondary(card.price_cents)}<span class="mobile-status">${availability}</span></td>
    <td>${availability}</td><td class="last-cell">${icon('chevron', 13)}</td>
  </tr>`;
}

function register() {
  if (inventoryPrefs().mode === 'gallery') return '<p class="form-intro" role="status">Loading printings…</p>';
  const remote = state.register;
  const rows = remote ? registerPageRows() : results();
  const rowCount = remote ? remote.total : rows.length, chunk = remote?.page_size || 12;
  const pages = remote?.pages || Math.max(1,Math.ceil(rowCount/chunk));
  if (!remote) page = Math.min(page,pages);
  const slice = remote ? rows : rows.slice((page-1)*chunk,page*chunk);
  if (!rowCount)
    return (state.stock_summary?.total ?? cards().length)
      ? empty(
          'search',
          'No matching stock',
          'Try a different search or clear your filters.',
          btn('Clear filters', 'clear'),
        )
      : empty(
          'box',
          'Receive your first card',
          'Each physical copy gets an inventory ID, a QR label, and a custody record.',
          btn('Receive card', 'receive', 'plus', 'primary'),
        );
  const all = slice.every((c) => selected.has(c.id));
  return `<div class="table-scroll"><table class="register-table"><thead><tr><th class="check-cell"><input type="checkbox" id="select-page" aria-label="Select this page" ${all ? 'checked' : ''}></th><th><button type="button" class="th-btn" data-sort="name">Item ${icon('down', 10)}</button></th><th>Type / stock class</th><th>Location</th><th class="amount"><button type="button" class="th-btn" data-sort="price">Ask price ${icon('down', 10)}</button></th><th>Status</th><th class="last-cell"><span class="sr">Details</span></th></tr></thead><tbody>${slice.map(stockRegisterRow).join('')}</tbody></table></div><div class="table-foot"><span>${(page - 1) * chunk + 1}–${Math.min(page * chunk, rowCount)} of ${rowCount} units</span><div><button class="icon-btn" type="button" aria-label="Previous page" data-act="prev" ${page <= 1 ? 'disabled' : ''}>${icon('left', 15)}</button><span>${page} / ${pages}</span><button class="icon-btn" type="button" aria-label="Next page" data-act="next" ${page >= pages ? 'disabled' : ''}>${icon('chevron', 15)}</button></div></div>`;
}
function updateRegister() {
  const r = document.getElementById('register');
  if (!r) return;
  requestRegister();
  const print = document.querySelector('#print-selection span');
  if (print) print.textContent = selected.size ? `Print labels (${selected.size})` : 'Print labels';
}
