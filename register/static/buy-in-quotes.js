'use strict';

const buyInSessions = new WeakMap();
const buyInIdentityFields = ['name','set_name','number','language','condition','finish'];

function buyInPanel() {
  if (state.demo) return '';
  return `<section class="buy-in-panel catalog-picker wide" data-buy-in aria-label="Purchase price check" hidden>
    <div class="catalog-heading">${icon('chart',18)}<h3>Purchase price check</h3></div>
    <label class="field" data-product-label><span>Cardmarket product ID for this comparison</span><input data-quote-product inputmode="numeric" maxlength="12" autocomplete="off"></label>
    <label class="field" data-editions hidden><span>Matching Cardmarket editions</span><select data-quote-edition></select></label>
    <label class="field"><span>Edition or stamp, if applicable</span><input data-quote-variant maxlength="180" placeholder="e.g. 1st Edition"></label>
    <p data-quote-message role="status"></p><div data-quote-result></div>
    <div class="detail-actions"><button type="button" class="btn small-btn" data-quote-action="refresh">Check prices</button>
    <button type="button" class="btn small-btn" data-quote-action="omit" hidden>Continue without the expired comparison</button></div>
    <details data-observer hidden><summary>Enter listings from Cardmarket</summary>
      <p>Enter the item price before shipping for each matching offer you checked. Leave the offer list empty if none qualified.</p>
      <div data-offers></div><button type="button" class="btn small-btn" data-quote-action="add">Add an offer</button>
      <label class="catalog-confirm"><input type="checkbox" data-quote-verified> I just checked the listings for this printing, language, condition, finish and edition. The offers I included are available, unsigned, unaltered, ungraded, in euros, and sold by other sellers.</label>
      <button type="button" class="btn small-btn" data-quote-action="observe">Save listing check</button></details></section>`;
}

function buyInTime(raw) { return typeof raw === 'number' ? raw * 1000 : Date.parse(raw); }
function freshBuyIn(q) { return Boolean(q && q.status !== 'expired' && buyInTime(q.expires_at) > Date.now()); }
function buyInStatus(q) {
  if (!freshBuyIn(q)) return 'The purchase comparison expired.';
  if (q.status === 'observed') return 'Matching listings checked';
  if (q.status === 'no_comparables') return 'Checked · no comparable listings in the sample';
  return 'Awaiting a live listing check';
}

function buyInDate(raw) { return raw ? dateFmt(new Date(buyInTime(raw)),true) : '—'; }
function buyInLink(url,caption) {
  return /^https:\/\//.test(url || '') ?
    `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(caption)} ↗</a>` : '';
}

function buyInSecondary(q, receipt, included) {
  const depth = q.market_depth, benchmark = q.tcgplayer;
  if ((!depth?.show_secondary && !included) || !benchmark) return '';
  const why = included ? 'Included in the suggested market value.' : depth.status === 'thin'
    ? `The Cardmarket sample has ${depth.distinct_sellers} comparable seller${depth.distinct_sellers === 1 ? '' : 's'} (${depth.minimum_sellers} needed).`
    : (receipt ? 'Cardmarket seller depth was unknown at receipt.' : 'Cardmarket seller depth is still unknown.');
  const currency = benchmark.currency;
  const priced = benchmark.status === 'available' && Number.isSafeInteger(benchmark.market_cents) &&
    benchmark.market_cents > 0 && /^[A-Z]{3}$/.test(currency || '');
  const price = priced ? new Intl.NumberFormat('en-GB', {style:'currency',currency,currencyDisplay:'code',
    minimumFractionDigits:2,maximumFractionDigits:2}).format(benchmark.market_cents/100) : 'Unavailable';
  const converted = included && Number.isSafeInteger(benchmark.eur_cents) && benchmark.eur_cents > 0;
  const fx = benchmark.fx;
  const rate = converted && fx ? '<small>'+esc([fx.source,'1 EUR = '+fx.usd_per_eur+' USD',fx.as_of].filter(Boolean).join(' · '))+
    '</small>' : '';
  const links = [buyInLink(benchmark.product_url,'TCGplayer product'),buyInLink(benchmark.source_url,'Price source')].filter(Boolean).join(' · ');
  const detail = benchmark.detail || (priced ? 'The feed gives no breakdown by condition.' :
    'Check the catalog printing, physical edition and finish for this copy.');
  return `<div class="buy-in-benchmark"><h4>TCGplayer Market Price</h4><strong>${esc(price)}${converted ? ' · '+esc(money(benchmark.eur_cents)) : ''}</strong>${rate}
    <small>${esc(why)}</small>${priced ? '<small>Based on completed sales for this printing and finish.</small>' : ''}
    <small>${esc(detail)}</small><small>${esc(benchmark.provider || 'TCGplayer')}${benchmark.as_of ? ' · '+esc(buyInDate(benchmark.as_of)) : ''}</small>
    ${links}</div>`;
}

function buyInView(q, receipt = false, offer = null) {
  const settled = receipt && offer && 'suggested_market_cents' in offer;
  const manual = settled && offer.market_source === 'manual';
  const accepted = settled ? '<div class="buy-in-prices"><div><h4>Agreed market per card</h4><strong>'+
    esc(money(offer.market_cents))+'</strong><small>'+esc(manual?'Staff-entered value':offer.market_source)+'</small></div>'+
    (manual ? '<div><h4>Suggested market per card</h4><strong>'+
      (offer.suggested_market_cents == null ? 'No priced comparison' : esc(money(offer.suggested_market_cents)))+
      '</strong><small>'+esc(offer.suggested_market_source || '')+'</small></div>' : '')+'</div>' : '';
  if (q.printing?.kind === 'graded') {
    const comps = q.cardladder || {};
    const sales = (comps.sales || []).map(sale => '<li>'+esc(buyInDate(sale.sold_at))+' · '+
      esc(money(sale.eur_cents))+' · '+(buyInLink(sale.sale_url,sale.sale_id) || esc(sale.sale_id))+'</li>').join('');
    return accepted+'<div class="buy-in-prices"><div><h4>Card Ladder completed sales</h4><strong>'+
      (comps.median_cents != null ? esc(money(comps.median_cents))+' median' : 'No priced comparison')+
      '</strong><small>'+esc([q.printing.grading_company,q.printing.grade,q.printing.finish,q.printing.variant].filter(Boolean).join(' · '))+
      '</small><small>'+esc(comps.detail || '')+'</small>'+(sales ? '<ul>'+sales+'</ul>' : '')+
      (q.live ? '<small>Checked '+esc(buyInDate(q.live.observed_at))+' · '+esc(q.live.submitted_by)+'</small>':'')+'</div></div>';
  }
  const guide = q.guide || {}, live = q.live, conditionLow = q.condition_low;
  const gap = q.difference_cents == null ? '' : '<p>Cardmarket lowest observed minus guide trend <strong>' +
    (q.difference_cents > 0 ? '+' : '') + esc(money(q.difference_cents)) + '</strong></p>';
  const conditionPrice = conditionLow?.low_cents > 0 ? '<div><h4>Cardmarket condition low</h4><strong>'+
    esc(money(conditionLow.low_cents))+'</strong><small>'+esc([q.printing?.condition,q.printing?.language,
    conditionLow.source].filter(Boolean).join(' · '))+'</small>'+buyInLink(conditionLow.source_url,'Price source')+'</div>' : '';
  const included = settled && q.market_inputs?.some(input => input.marketplace === 'TCGplayer');
  return `${accepted}<div class="buy-in-prices">${conditionPrice}<div><h4>Cardmarket Price Guide · all conditions</h4>
    ${guide.status === 'available' ? '<strong>'+(guide.trend_cents == null ? 'Trend unavailable' : esc(money(guide.trend_cents))+' trend')+'</strong><small>'+
      (guide.low_cents == null ? 'Guide low unavailable' : 'Guide low '+esc(money(guide.low_cents)))+'</small>' : '<strong>Unavailable</strong>'}
    <small>${esc(guide.detail || '')}</small>${guide.as_of ? '<small>'+esc(buyInDate(guide.as_of))+'</small>' : ''}${buyInLink(guide.source_url,'Guide source')}</div>
    <div><h4>Lowest matching Cardmarket listing</h4><strong>${live?.lowest_cents != null ? esc(money(live.lowest_cents)) : q.status === 'no_comparables' ? 'No comparables' : receipt ? 'Pending at receipt' : 'Awaiting check'}</strong>
    ${live ? '<small>'+esc(live.eligible_offers)+' eligible of '+esc(live.sampled_offers)+' checked · submitted sample, before shipping</small><small>'+esc(buyInDate(live.observed_at))+' · '+esc(live.submitted_by || '')+'</small>' : ''}
    ${q.market_depth?.status === 'sufficient' ? '<small>'+esc(q.market_depth.distinct_sellers)+' distinct comparable sellers</small>' : ''}
    ${buyInLink(q.listing_url,'Open Cardmarket listings')}${live?.listing_url ? ' · '+buyInLink(live.listing_url,'Lowest offer') : ''}</div>${buyInSecondary(q,receipt,included)}</div>${gap}
    <small>${esc([live?.cardmarket_id || q.printing.cardmarket_id ? 'Product #'+(live?.cardmarket_id || q.printing.cardmarket_id) : '',q.printing.language,q.printing.condition,q.printing.finish,q.printing.variant].filter(Boolean).join(' · '))} · ${receipt?'Requested '+esc(buyInDate(q.created_at)):'Expires '+esc(buyInDate(q.expires_at))}</small>`;
}

function buyInOfferRow() {
  return '<div class="buy-in-offer"><label class="field"><span>Article ID</span><input data-article inputmode="numeric" maxlength="18"></label>' +
    '<label class="field"><span>Seller name</span><input data-seller maxlength="100"></label>' +
    '<label class="field"><span>Item price (€)</span><input data-amount inputmode="decimal"></label>' +
    '<label class="field"><span>Product or article URL checked</span><input data-listing-url inputmode="url" maxlength="1500" placeholder="https://www.cardmarket.com/…"></label>' +
    '<button type="button" class="btn small-btn" data-quote-action="remove">Remove offer</button></div>';
}

function buyInObservation(quote, panel) {
  if (!freshBuyIn(quote)) throw Error('Refresh prices before saving the listing check.');
  if (!panel.querySelector('[data-quote-verified]').checked) throw Error('Confirm that you checked the matching listings.');
  const p = quote.printing;
  const offers = Array.from(panel.querySelectorAll('.buy-in-offer'), row => {
    const val = sel => row.querySelector(sel).value.trim();
    const article_id = val('[data-article]'), seller_name = val('[data-seller]');
    if (!/^[1-9]\d{0,17}$/.test(article_id) || !seller_name) throw Error('Enter the article ID and seller name for each offer.');
    const price_cents = toCents(val('[data-amount]'));
    if (price_cents <= 0) throw Error('Enter a positive item price.');
    const listing_url = val('[data-listing-url]');
    if (!/^https:\/\/(?:www\.)?cardmarket\.com\/[a-z]{2}\/Pokemon\/Products(?:[/?#]|$)/i.test(listing_url))
      throw Error('Paste the Cardmarket product or article page you checked for each offer.');
    return {article_id,seller_name,price_cents,own_listing:false,language:p.language,condition:p.condition,finish:p.finish,
      variant:p.variant || null,listing_url};
  });
  return {quote_id:quote.quote_id,currency:'EUR',observed_at:new Date().toISOString(),offers};
}

function bindBuyIn(form, initialQuote) {
  const panel = form.querySelector('[data-buy-in]');
  if (!panel) return;
  const get = s=>panel.querySelector(s);
  const ui = {quote:null,sequence:0,timer:null,poll:null,pending:null,signature:'',productsKey:'',products:[]};
  buyInSessions.set(form,ui);
  const product = get('[data-quote-product]'), variant = get('[data-quote-variant]'), editions = get('[data-quote-edition]');
  const msg = get('[data-quote-message]'), result = get('[data-quote-result]'), observer = get('[data-observer]');
  const field = k => form.elements.namedItem(k)?.value.trim() || '';
  const print = () => catalogState(form).chosen;
  const mainProduct = () => !print() && form.elements.namedItem('cardmarket_id');
  function identity() {
    const values = Object.fromEntries(buyInIdentityFields.map(k=>[k,field(k)]));
    const rawProduct = mainProduct() || product;
    return {...values,cardmarket_id:rawProduct.value.trim(),catalog_id:print()?.id || '',variant:variant.value.trim()};
  }
  function eligible() { return field('kind') === 'raw' && ['used','new'].includes(field('stock_class')); }
  function paint(q) {
    ui.quote = q;
    ui.expired = !freshBuyIn(q);
    get('[data-quote-action="omit"]').hidden = !ui.expired;
    msg.textContent = buyInStatus(q);
    result.innerHTML = buyInView(q);
    observer.hidden = !freshBuyIn(q);
    clearTimeout(ui.poll);
    if (freshBuyIn(q) && q.status === 'pending') {
      ui.poll = setTimeout(()=>{if (form.isConnected && dialog.open && !ui.pending) refreshPrices();},12000);
    }
  }
  function clearQuote() {
    clearTimeout(ui.timer);
    clearTimeout(ui.poll);
    ui.sequence++;
    ui.pending = null;
    ui.quote = null;
    ui.openKey = null;
    ui.observation = null;
    ui.expired = ui.omitted = false;
    get('[data-quote-action="omit"]').hidden = true;
    result.replaceChildren();
    observer.hidden = true;
    observer.open = false;
    get('[data-offers]').replaceChildren();
    get('[data-quote-verified]').checked = false;
  }
  function current(seq) { return form.isConnected && dialog.open && seq === ui.sequence; }
  function productOptions(items) {
    ui.products = items;
    editions.innerHTML = '<option value="">Choose the physical edition</option>' + items.map((item,i)=>
      `<option value="${i}">${esc(item.label)} · #${esc(item.cardmarket_id)}</option>`).join('');
    get('[data-editions]').hidden = items.length < 2;
    if (items.length === 1 && !product.value) {
      product.value = String(items[0].cardmarket_id);
      variant.value = items[0].variant || '';
    }
  }
  async function resolve(seq) {
    let p = identity();
    const productKey = p.catalog_id + '|' + p.finish;
    if (p.catalog_id && p.finish && productKey !== ui.productsKey && !p.cardmarket_id) {
      ui.productsKey = productKey;
      msg.textContent = 'Looking up the Cardmarket product for this finish…';
      try {
        const mapped = await call('/api/buy-in/products',{catalog_id:p.catalog_id,finish:p.finish});
        if (!current(seq)) return;
        productOptions(mapped.candidates || []);
        p = identity();
      } catch (err) {
        if (!current(seq)) return;
        ui.productsKey = '';
        msg.textContent = err.message + ' You can enter the product ID from Cardmarket.';
        return;
      }
    }
    if (!buyInIdentityFields.every(k=>k==='number' || p[k]) || !/^[1-9]\d{0,11}$/.test(p.cardmarket_id)) {
      msg.textContent = 'Enter the printing, language, condition, finish and Cardmarket product ID to compare prices.';
      return;
    }
    ui.signature = JSON.stringify(p);
    msg.textContent = 'Requesting the Price Guide and a fresh listing check…';
    ui.openKey ||= newActionToken();
    const q = await call('/api/buy-in/quotes',p,ui.openKey);
    if (current(seq)) paint(q);
  }
  function watch(work) {
    const seq = ui.sequence;
    const promise = work(seq).catch(e=>{ if(current(seq)) msg.textContent = e.message; }).finally(()=>{
      if (ui.pending === promise) ui.pending = null;
    });
    ui.pending = promise;
    return promise;
  }
  function openQuote() {
    clearTimeout(ui.timer);
    ui.timer = null;
    if (!eligible() || !form.isConnected || !dialog.open) return;
    return ui.pending || watch(resolve);
  }
  function refreshPrices() {
    if (ui.pending) return ui.pending;
    ui.omitted = false;
    if (!freshBuyIn(ui.quote)) {
      if (ui.quote) {
        clearQuote();
        ui.expired = true;
        get('[data-quote-action="omit"]').hidden = false;
      }
      return openQuote();
    }
    return watch(async seq=>{
      const q = await call('/api/buy-in/quote?' + new URLSearchParams({id:ui.quote.quote_id}));
      if (current(seq)) paint(q);
    });
  }
  function changed(event) {
    const target = event?.target;
    if (event && (event.type==='input' || event.type==='change') &&
        ![...buyInIdentityFields,'stock_class','kind','cardmarket_id'].includes(target.name) &&
        target!==product && target!==variant && target!==editions) return;
    if (event?.type==='printingchange' || (target?.name==='finish' && print()) ||
        (ui.quote && ['name','set_name','number'].includes(target?.name))) {
      (mainProduct() || product).value = '';
      product.value = variant.value = ui.productsKey = '';
      productOptions([]);
    }
    if (target === editions && editions.value !== '') {
      const selected = ui.products[Number(editions.value)];
      if(selected) { product.value=String(selected.cardmarket_id); variant.value=selected.variant || ''; }
    }
    const wasHidden = panel.hidden;
    panel.hidden = !eligible();
    get('[data-product-label]').hidden = Boolean(mainProduct());
    const signature = JSON.stringify(identity());
    if (!event || signature !== ui.signature || wasHidden !== panel.hidden) {
      clearQuote();
      ui.signature = signature;
      if (!panel.hidden) {
        msg.textContent = 'Checking the printed details…';
        ui.timer = setTimeout(openQuote,500);
      }
    }
  }
  for (const type of ['input','change','printingchange']) form.addEventListener(type,changed);
  panel.addEventListener('keydown',event=>{
    if (event.key==='Enter' && event.target.tagName==='INPUT') event.preventDefault();
  });
  panel.addEventListener('click',async event=>{
    const button = event.target.closest('[data-quote-action]');
    if (!button) return;
    const action = button.dataset.quoteAction;
    if (action === 'refresh') return refreshPrices();
    if (action === 'omit' && ui.expired) {
      clearQuote();
      ui.omitted = true;
      msg.textContent = 'The expired comparison will be omitted from this receipt.';
      return;
    }
    if (action === 'remove') return button.closest('.buy-in-offer').remove();
    if (action === 'add') return get('[data-offers]').insertAdjacentHTML('beforeend',buyInOfferRow());
    if (action === 'observe' && !ui.pending) {
      const prior = ui.quote;
      button.disabled = true;
      try {
        const payload = buyInObservation(prior,panel);
        const key = JSON.stringify([payload.quote_id,payload.offers]);
        if (ui.observation?.key !== key) ui.observation = {key,payload,token:newActionToken()};
        const attempt = ui.observation;
        await watch(async seq=>{
          const q = await call('/api/buy-in/observe',attempt.payload,attempt.token);
          if (current(seq) && ui.quote?.quote_id===prior.quote_id) {ui.observation=null;paint(q);observer.open=false;}
        });
      } catch (err) { if(form.isConnected) msg.textContent = err.message; }
      finally {button.disabled=false;}
    }
  });
  ui.identity = identity;
  ui.openQuote = openQuote;
  ui.eligible = eligible;
  if (initialQuote) {
    (mainProduct() || product).value = String(initialQuote.printing.cardmarket_id);
    variant.value = initialQuote.printing.variant || '';
  }
  changed();
  if (initialQuote && eligible() &&
      [...buyInIdentityFields,'catalog_id','cardmarket_id','variant'].every(k=>String(identity()[k] || '')===String(initialQuote.printing[k] || ''))) {
    clearTimeout(ui.timer);
    ui.timer = null;
    paint(initialQuote);
    refreshPrices();
  }
}

async function buyInReceipt(form) {
  const ui = buyInSessions.get(form);
  if (!ui || !ui.eligible() || ui.omitted) return {};
  const started = ui.sequence;
  if (ui.quote && !freshBuyIn(ui.quote)) {
    ui.expired = true;
    ui.openKey = null;
  }
  if (!freshBuyIn(ui.quote)) await ui.openQuote();
  else if (ui.pending) await ui.pending;
  if (!form.isConnected || !dialog.open) throw Error('Reopen the intake before receiving this card.');
  if (ui.sequence !== started)
    throw Error('The card details changed. Review the purchase comparison and submit again.');
  if (ui.expired && !freshBuyIn(ui.quote)) {
    form.querySelector('[data-buy-in]').querySelector('[data-quote-action="omit"]').hidden = false;
    throw Error('The purchase comparison expired. Check prices again or choose to continue without the expired comparison.');
  }
  if (!freshBuyIn(ui.quote) || JSON.stringify(ui.identity()) !== ui.signature) return {};
  return {buy_in_quote_id:ui.quote.quote_id,...(ui.quote.printing.variant ? {buy_in_variant:ui.quote.printing.variant} : {})};
}
