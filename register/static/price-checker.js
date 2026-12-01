'use strict';

const checkerPayments = {cash:'Cash',bank:'Bank transfer',store_credit:'Store credit',trade:'Card trade'};
const checkerMaxLines = 1000;
const checkerMaxCopies = 5000;
const checkerFinishes = ['Normal','Holo','Reverse holo','Other'];
let checkerSession = null;
const checkerVouchers = new Map();
const checkerDrafts = new Map();

function checkerScope() {
  return state.user ? 'rafchu-register:price-checker:' + (state.demo ? 'demo:' : 'store:') + state.user.id : '';
}

function emptyCheckerDraft() {
  return {lines:[],method:'cash',location:'Main store',transfer_reference:'',pending:null,receipt:null};
}

function checkerContext() {
  const scope = checkerScope();
  if (checkerSession?.scope === scope) return checkerSession;
  unmountPriceChecker();
  let draft=checkerDrafts.get(scope);
  if(!draft) {
    try {
      draft=JSON.parse(sessionStorage.getItem(scope));
      const attempt=JSON.parse(sessionStorage.getItem(scope+':settling'));
      if(attempt && draft?.receipt?.key!==attempt.key) {
        draft ||= emptyCheckerDraft();
        draft.pending=attempt;
        draft.method=attempt.body.method;
        draft.location=attempt.body.location;
        draft.transfer_reference=attempt.body.transfer_reference || '';
      }
    } catch {}
  }
  if (!draft || !Array.isArray(draft.lines) || !Object.hasOwn(checkerPayments,draft.method)) draft = emptyCheckerDraft();
  checkerSession = {scope,draft,rates:null,ratesError:'',jobs:new Map(),saving:false,query:'',language:'English',
    matches:[],selection:-1,searchVersion:0,searchTimer:null,pollTimer:null,replace:null,feedback:'',lookupRates:null};
  if(scope && !state.demo) checkerStartDraft(checkerSession,checkerDrafts.has(scope));
  return checkerSession;
}

function checkerSavedLine(line) {
  // The server holds the immutable comparison tables for both the current and previous check.
  const compact=q=>q?{quote_id:q.quote_id,expires_at:q.expires_at,status:q.status,
    market_cents:q.market_cents,market_source:q.market_source,restored:true}:null;
  return {...line,quote:compact(line.quote),...(line.previousQuote?{previousQuote:compact(line.previousQuote)}:{})};
}

function checkerSave(ui) {
  checkerDrafts.set(ui.scope,ui.draft);
  checkerNoteDraft(ui);
  try {
    const lines=ui.draft.lines.map(checkerSavedLine);
    sessionStorage.setItem(ui.scope,JSON.stringify({...ui.draft,lines}));
  } catch { /* Navigation in this tab still uses the in-memory draft. */ }
}

function checkerRememberAttempt(ui,request) {
  // A response can be lost after the money and stock have posted. Keep the exact replay outside the bigger draft.
  try { sessionStorage.setItem(ui.scope+':settling',JSON.stringify(request)); }
  catch { throw Error('The browser could not save the deal for payment recovery. Free browser storage and try again.'); }
}
function checkerClearAttempt(ui) {
  try {sessionStorage.removeItem(ui.scope+':settling');} catch {}
}

function unmountPriceChecker() {
  const ui = checkerSession;
  if (!ui) return;
  if(ui.sync){clearTimeout(ui.sync.timer);checkerSyncDraft(ui);}
  clearTimeout(ui.searchTimer);
  clearTimeout(ui.pollTimer);
  if(ui.camera) stopCheckerCamera(ui);
  ui.scanJob?.controller.abort();
  ui.preparingAsk=false;
  checkerSession = null;
}

function checkerActive(ui) {
  return checkerSession === ui && checkerScope() === ui.scope && view === 'price-checker' && ui.root?.isConnected;
}

function checkerLocked(ui) {
  return Boolean(ui.sync?.conflict || ui.saving || ui.draft.pending || ui.draft.receipt || ui.draft.settledElsewhere);
}

function checkerRate(bps) {
  return Number.isInteger(bps) ? (bps / 100) + '%' : '—';
}

function checkerAmount(line) {
  if (line.recheck || line.quote?.restored || !line.quote || !freshBuyIn(line.quote)) return null;
  if (line.kind==='raw' && line.quote.market_source==='Cardmarket daily trend') return null;
  if (line.manual) {
    try {const amount=toCents(line.manual);return amount>0 ? amount : null;}
    catch {return null;}
  }
  return Number.isSafeInteger(line.quote.market_cents) && line.quote.market_cents>0 ? line.quote.market_cents : null;
}

function checkerFigures(line,rates) {
  const market = checkerAmount(line);
  const offer = bps => market == null || !Number.isInteger(bps) ? null : Math.floor(market / 10000) * bps + Math.floor(((market % 10000) * bps + 5000) / 10000);
  return {market,cash:offer(rates?.cash_bps),credit:offer(rates?.credit_bps)};
}

function checkerTotals(ui) {
  const totals = {count:0,missing:0,market:0,cash:0,credit:0};
  for (const line of ui.draft.lines) {
    const values = checkerFigures(line,ui.rates), qty = Number(line.quantity);
    if (!Number.isInteger(qty) || qty < 1 || qty > checkerMaxCopies) { totals.missing++; continue; }
    totals.count += qty;
    if (values.market == null || values.cash == null || values.credit == null) totals.missing += qty;
    else for (const field of ['market','cash','credit']) totals[field] += values[field] * qty;
  }
  return totals;
}

function checkerNumber(item) {
  return item.number ? '#' + item.number + (item.official_count && !String(item.number).includes('/') ? '/' + item.official_count : '') : '';
}

function checkerButton(action,caption,cls='small-btn',extra='') {
  return '<button type="button" class="btn '+cls+'" data-checker="'+action+'" '+extra+'>'+esc(caption)+'</button>';
}

function checkerSelect(name,caption,options,value) {
  return input(name,caption,{list:options,value,attrs:'data-copy-field'});
}

function checkerEditionChoices(line) {
  const choices = (line.products?.candidates || []).filter(p => p.finish === line.finish);
  if (!choices.length) return '';
  const selected=Number.isInteger(line.edition) ? String(line.edition) : '';
  return checkerSelect('edition','Physical edition',[['','Choose edition'],...choices.map((p,i)=>[
    String(i),p.label+(line.kind==='raw' && p.cardmarket_id?' · #'+p.cardmarket_id:'')])],selected);
}

function checkerLineFields(line) {
  const slab = line.kind === 'graded';
  const finishes = [...new Set([...(line.products?.finishes || []), ...checkerFinishes, line.finish])];
  return '<div class="pc-fields">'+
    checkerSelect('kind','Card type',[['raw','Ungraded'],['graded','Graded']],line.kind)+
    checkerSelect('finish','Finish',finishes.map(f=>[f,f==='Normal'?'Normal (non-holo)':f]),line.finish)+
    (slab ? input('grading_company','Grader',{value:line.grading_company,placeholder:'e.g. PSA',attrs:'data-copy-field maxlength="60"'})+
      input('grade','Grade',{value:line.grade,placeholder:'e.g. 10',attrs:'data-copy-field maxlength="40"'})+
      input('cert_number','Certificate number',{value:line.cert_number,attrs:'data-copy-field maxlength="120"'})
      : checkerSelect('condition','Condition',[['NM','Near Mint'],['MT','Mint'],['EX','Excellent'],['GD','Good'],['LP','Light Played'],['PL','Played'],['PO','Poor']],line.condition)+
        input('quantity','Copies',{type:'number',value:line.quantity,attrs:'data-copy-field min="1" max="5000" step="1" inputmode="numeric"'}))+
    '</div><div data-editions>'+checkerEditionChoices(line)+'</div>'+
    '<details class="pc-print" data-print-details '+(line.details?'open':'')+'><summary>Printing details</summary><div class="pc-extra">'+
    input('variant','Edition or stamp',{value:line.variant,placeholder:'e.g. 1st Edition',attrs:'data-copy-field maxlength="180"'})+
    (slab ? input('cardladder_id','Card Ladder reference (optional)',{value:line.cardladder_id,attrs:'data-copy-field maxlength="160"'})
      : input('cardmarket_id','Cardmarket product ID (optional)',{value:line.cardmarket_id,attrs:'data-copy-field maxlength="18" inputmode="numeric"'}))+
    '</div>'+checkerButton('replace','Change printing')+'</details>';
}

function checkerLine(line,ui) {
  return '<li class="pc-line" data-line="'+esc(line.id)+'"><fieldset class="pc-edit" '+(checkerLocked(ui)?'disabled':'')+'>'+
    '<div class="pc-line-head">'+illustration(line.item)+'<div><h3>'+esc(line.item.name)+'</h3><p>'+esc(
      [line.item.set_name,checkerNumber(line.item),line.item.language].filter(Boolean).join(' · '))+'</p></div>'+
    '<button class="btn small-btn pc-remove" type="button" data-checker="remove" aria-label="'+esc('Remove '+line.item.name)+'">Remove card</button></div>'+
    (line.scanDefaults?'<p class="pc-scan-note">Scan used the default condition'+(line.scanDefaults.finish?' and an assumed finish':'')+'. Edit the fields below to correct this card.</p>':'')+
    '<div data-fields>'+checkerLineFields(line)+'</div></fieldset>'+
    '<div class="pc-figures" data-figures><div><small>Market / card</small>'+
    '<button type="button" class="pc-edit-amount" data-checker="edit-market" aria-label="'+esc('Edit market value for '+line.item.name)+'"></button>'+
    '<div data-market-editor hidden><input name="manual" type="text" inputmode="decimal" maxlength="16" autocomplete="off" aria-label="'+
    esc('Market value per card in euros for '+line.item.name)+'">'+checkerButton('done-market','Done','pc-value-action')+'</div>'+
    '<span data-market-basis></span>'+checkerButton('reset-market','Use suggested','pc-value-action','hidden')+'</div>'+
    '<div><small>Cash / card</small><strong data-unit-cash></strong></div>'+
    '<div><small>Credit / card</small><strong data-unit-credit></strong></div></div>'+
    '<div class="pc-evidence" data-evidence></div></li>';
}

function checkerSearch(ui) {
  const languages = state.catalog_languages?.length ? state.catalog_languages : ['English'];
  return '<section class="panel pc-search"><div class="pc-search-heading">'+icon('search',19)+'<h2 data-search-title>'+
    (ui.replace?'Change printing':'Add a card')+'</h2></div><fieldset '+(checkerLocked(ui)?'disabled':'')+'><div class="pc-search-fields">'+
    '<label class="field"><span>Card name, set or collector number</span><input id="pc-query" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="pc-suggestions" autocomplete="off" spellcheck="false" maxlength="160" placeholder="e.g. Umbreon VMAX 215/203" value="'+esc(ui.query)+'"></label>'+
    input('search_language','Printed language',{list:languages,value:ui.language})+'</div>'+
    '<div data-replacing '+(!ui.replace?'hidden':'')+'>'+checkerButton('cancel-replace','Cancel change')+'</div>'+
    '<p class="pc-search-status" role="status" data-search-status></p><div class="pc-suggestions" id="pc-suggestions" role="listbox" aria-label="Matching printings" hidden></div></fieldset></section>';
}

function checkerUsesCashDrawer(draft) {
  return draft.method==='cash' || (draft.method==='trade' && checkerTrade(draft).cash_direction!=='none');
}

function checkerSummary(ui) {
  const d = ui.draft, methods = Object.entries(checkerPayments);
  return '<aside class="panel pc-summary"><h2>Deal summary</h2><div data-totals></div><fieldset class="pc-payment" '+(checkerLocked(ui)?'disabled':'')+'>'+
    '<label class="field"><span>Settle with</span><select name="method">'+methods.map(([key,name])=>'<option value="'+key+'" '+(key===d.method?'selected ':'')+
      (key==='store_credit' && !manager()?'disabled':'')+'>'+esc(name+(key==='store_credit' && !manager()?' · manager required':''))+'</option>').join('')+
    '</select></label><div data-bank '+(d.method!=='bank'?'hidden':'')+'>'+input('transfer_reference','Transfer reference (optional)',{value:d.transfer_reference,attrs:'maxlength="128"'})+
    '</div>'+input('negotiated_total','Agreed total for incoming cards (€)',{value:d.negotiated_total || '',placeholder:'Use calculated total',attrs:'inputmode="decimal" maxlength="16"'})+
    checkerTradeForm(ui)+'<div data-cash-drawer '+(checkerUsesCashDrawer(d)?'':'hidden')+'>'+paymentDrawerField(d.shift_id)+'</div>'+
    input('location','Receive into',{value:d.location,attrs:'maxlength="200" list="pc-locations"'})+
    '<datalist id="pc-locations">'+(state.stock_summary?.locations || []).map(s=>'<option value="'+esc(s)+'">').join('')+'</datalist></fieldset>'+
    '<div class="pc-deal-preview" data-deal-preview aria-live="polite" hidden></div><p class="pc-payment-note" data-payment-note></p><button type="button" data-checker="settle" class="btn primary"></button>'+
    '<p class="pc-feedback" role="status" data-feedback></p><p class="pc-feedback" role="status" data-draft-status></p></aside>';
}

function priceCheckerView() {
  const ui = checkerContext();
  const head = heading('Price a buy-in','Build a deal and compare cash and store credit offers.',
    manager()?btn('Offer rates','price-checker-rates','filter'):'');
  if (ui.draft.receipt) return head + '<div id="price-checker">'+checkerReceipt(ui.draft.receipt)+'</div>';
  return head+'<div id="price-checker" class="pc-layout"><div class="pc-work"><section class="panel pc-scan" data-checker-scan aria-label="Scan cards"></section>'+checkerSearch(ui)+
    '<section class="panel pc-cards"><div class="pc-list-title"><div><h2>Cards in deal</h2><span data-pc-count></span></div>'+
    '<div>'+checkerButton('add','Add a card','small-btn',checkerLocked(ui)?'disabled':'')+
    checkerButton('ask-instinct','Ask AI Assistant','secondary','disabled aria-describedby="pc-instinct-status"')+'</div></div>'+
    '<label class="field pc-instinct-note" data-instinct-picker hidden><span>Research assistant</span><select name="research_target"></select></label>'+
    '<div class="pc-instinct-note" data-instinct-note hidden><span id="pc-instinct-status" role="status"></span> <span data-instinct-link></span></div>'+
    '<ul class="pc-lines" data-lines>'+ui.draft.lines.map(l=>checkerLine(l,ui)).join('')+'</ul>'+
    '<div data-empty class="pc-empty" '+(ui.draft.lines.length?'hidden':'')+'>'+icon('cards',32)+'<p>Select a printing above to add the first card.</p></div></section></div>'+
    checkerSummary(ui)+'</div>';
}

function checkerReceipt(receipt) {
  const d = receipt.deal;
  return '<section class="panel pc-receipt"><div class="pc-complete-icon">'+icon(d.method==='store_credit'?'wallet':'cash',26)+'</div><h2>Deal completed</h2>'+
    '<p>'+esc(d.reference)+'</p><dl><div><dt>'+esc(d.trade?'Incoming acquisition cost':checkerPayments[d.method])+'</dt><dd>'+esc(money(d.amount_cents))+'</dd></div>'+
    '<div><dt>Cards received</dt><dd>'+esc(receipt.count)+'</dd></div><div><dt>Stock lot</dt><dd>'+esc(d.lot_id)+'</dd></div></dl>'+
    (d.trade?'<dl><div><dt>Outgoing sale total</dt><dd>'+esc(money(d.trade.sale_cents))+'</dd></div><div><dt>'+
      esc(d.trade.cash_direction==='paid'?'Cash the shop paid':d.trade.cash_direction==='received'?'Cash the customer paid':'Cash difference')+'</dt><dd>'+esc(money(d.trade.cash_cents))+'</dd></div></dl>':'')+
    (receipt.credit?checkerButton('voucher','Customer voucher','secondary'):'')+checkerButton('new','Start another deal','primary')+'</section>';
}

function checkerPaintTotals(ui) {
  if (!checkerActive(ui) || ui.draft.receipt) return;
  const d=ui.draft, root=ui.root;
  const totals=d.pending?.totals || checkerTotals(ui), rates=d.pending?.rates || ui.rates;
  root.querySelector('[data-pc-count]').textContent = totals.count + (totals.count===1?' card':' cards');
  root.querySelector('[data-empty]').hidden = Boolean(d.lines.length);
  const partial = totals.missing && totals.count > totals.missing;
  const value = key => !totals.count && !totals.missing ? money(0) : totals.missing && !partial ? '—' : money(totals[key]);
  root.querySelector('[data-totals]').innerHTML =
    '<dl class="pc-summary-values"><div><dt>Market value</dt><dd>'+value('market')+'</dd></div>'+
    '<div class="'+(d.method!=='store_credit'?'pc-chosen':'')+'"><dt>Cash offer <small>'+checkerRate(rates?.cash_bps)+'</small></dt><dd>'+value('cash')+'</dd></div>'+
    '<div class="'+(d.method==='store_credit'?'pc-chosen':'')+'"><dt>Store credit <small>'+checkerRate(rates?.credit_bps)+'</small></dt><dd>'+value('credit')+'</dd></div></dl>'+
    (totals.missing ? '<p class="pc-incomplete">'+esc(partial?'Partial totals. ':'')+esc(totals.missing+' '+(totals.missing===1?'card needs':'cards need')+' a value or offer rate.')+'</p>':'');
  const finish = root.querySelector('[data-checker=settle]');
  const reviewing = Boolean(ui.camera || ui.scanJob || d.scanReview?.cards.length);
  const needsDrawer=checkerUsesCashDrawer(d);
  const drawerMissing=needsDrawer && !paymentDrawers().some(s=>s.id===(d.shift_id ?? state.tills?.mine?.id));
  root.querySelector('[data-cash-drawer]').hidden=!needsDrawer;
  if(ui.dealPreview && !checkerPreviewCurrent(ui)) ui.dealPreview=null;
  const preview=root.querySelector('[data-deal-preview]');
  preview.hidden=!ui.dealPreview || Boolean(d.pending);
  if(!preview.hidden) {
    const html=checkerPreviewHTML(ui);
    if(preview.dataset.content!==html) {preview.innerHTML=html;preview.dataset.content=html;}
  }
  finish.disabled = Boolean(ui.sync?.conflict) || ui.previewBusy || ui.saving || d.settledElsewhere || (!d.pending && (drawerMissing || reviewing || !d.lines.length || totals.missing>0 || totals.count>checkerMaxCopies || ((!d.negotiated_total?.trim() && d.method!=='trade') && !(totals[d.method==='store_credit'?'credit':'cash']>0)) ||
    !d.location.trim() || (d.method==='store_credit' && !manager())));
  finish.textContent = ui.saving ? 'Recording deal…' : d.pending ? 'Retrieve deal result' :
    ui.previewBusy?'Preparing preview…':!ui.dealPreview?'Review deal':d.method==='trade'?'Confirm card trade':
    d.method==='store_credit'?'Confirm store credit':d.method==='bank'?'Confirm bank transfer':'Confirm cash buyout';
  root.querySelector('[data-payment-note]').textContent = d.pending ? 'Retrieve the original result before recording another payment.' : ui.camera ? 'Stop the live camera before recording the deal.' : reviewing ? 'Finish or discard the scan review before recording the deal.' :
    drawerMissing?'Choose an open cash drawer before recording the payment.':d.method==='trade'?'Review the cards and cash changing hands before recording the trade.':d.method==='store_credit'?'Completing the trade issues a voucher and receives the cards into stock.':
    d.method==='bank'?'Record the buyout after sending the transfer.':'Record the buyout after paying the seller.';
  const feedback = root.querySelector('[data-feedback]');
  feedback.textContent = d.settledElsewhere ? 'This deal was already recorded with the same reference.' : ui.feedback || ui.ratesError;
  if(d.settledElsewhere) feedback.insertAdjacentHTML('beforeend',' '+checkerButton('new','Start another deal'));
  if (ui.ratesError && !ui.saving && !d.pending)
    feedback.insertAdjacentHTML('beforeend',' '+checkerButton('rates','Retry rates'));
  checkerDraftStatus(ui);
  checkerPaintInstinct(ui);
}

function checkerMissingPrint(lines) {
  for (const line of lines) {
    if (checkerNeedsEdition(line)) return 'Choose the physical edition for '+line.item.name+'.';
    if (line.kind==='graded' && (!line.grading_company.trim() || !line.grade.trim()))
      return 'Enter the grader and grade for '+line.item.name+'.';
  }
  return '';
}

function checkerAskMatches(lines,request) {
  const ids=request?.lot_ids || request?.quote_ids;
  return Boolean(ids && lines.length===ids.length && lines.every((line,i)=>line.quote?.quote_id===ids[i]));
}

function checkerUncoveredLines(lines,request) {
  const covered=new Set(request?.result ? request.lot_ids || request.quote_ids : []);
  return lines.filter(line=>!freshBuyIn(line.quote) || !covered.has(line.quote.quote_id));
}

function checkerAskDone(result) {
  return result?.status==='completed' || result?.status==='expired';
}

function checkerAskPollDelay(result) {
  return ['delivered','sending'].includes(result?.delivery) ? 2000 : 5000;
}

function checkerNeedsConditionLow(ui,line) {
  const quote=line.quote, request=ui.draft.instinct;
  return !state.demo && line.kind==='raw' && quote?.market_source==='Cardmarket daily trend' &&
    quote.status==='pending' && !quote.live &&
    !(request?.quote_ids.includes(quote.quote_id) && !checkerAskDone(request.result));
}

function checkerTarget(ui) {
  const config=ui.rates?.instinct;
  if(!config?.configured) return null;
  if(!Array.isArray(config.clients)) return {name:'Instinct',push_enabled:config.push_enabled};
  const id=ui.draft.research_target_id || ui.draft.instinct?.target_id || ui.draft.instinct?.result?.target_id || config.target_id;
  return config.clients.find(client=>client.id===id) || (!id && config.clients.length===1 ? config.clients[0] : null);
}

function checkerPaintTargets(ui,target) {
  const picker=ui.root.querySelector('[data-instinct-picker]');
  if(!picker) return;
  const clients=ui.rates?.instinct?.clients || [];
  picker.hidden=state.demo || !clients.length || (clients.length===1 && Boolean(target));
  if(picker.hidden) return;
  const select=picker.querySelector('select');
  const options=(!target?'<option value="">Choose a research assistant</option>':'')+clients.map(client=>{
    const duplicate=clients.some(other=>other.id!==client.id && other.name===client.name);
    return '<option value="'+esc(client.id)+'">'+esc(duplicate?client.name+' ('+client.id+')':client.name)+'</option>';
  }).join('');
  if(select.dataset.options!==options) {select.innerHTML=options;select.dataset.options=options;}
  select.value=target?.id || '';
  select.disabled=checkerLocked(ui) || Boolean(ui.askSending);
}

function checkerCanNotify(ui,result) {
  return result?.delivery==='failed' || (result?.delivery==='queued' && checkerTarget(ui)?.push_enabled);
}

function checkerPaintInstinct(ui) {
  if (!checkerActive(ui)) return;
  const root=ui.root, button=root.querySelector('[data-checker="ask-instinct"]');
  if (!button) return;
  const lines=ui.draft.lines, request=ui.draft.instinct, result=request?.result;
  const current=checkerAskMatches(lines,request);
  const config=ui.rates?.instinct;
  const target=checkerTarget(ui);
  checkerPaintTargets(ui,target);
  const recipient=result?.target_id || request?.target_id;
  const name=config?.clients?.find(client=>client.id===recipient)?.name || recipient || target?.name || 'Instinct';
  const missing=checkerMissingPrint(lines);
  const uncovered=checkerUncoveredLines(lines,request);
  const outstanding=result && !uncovered.length && !checkerAskDone(result) && !checkerCanNotify(ui,result);
  button.disabled=Boolean(!lines.length || state.demo || !target || missing || checkerLocked(ui) ||
    ui.askSending || ui.preparingAsk || outstanding);
  let label='Ask AI Assistant', message='', link='';
  if (!lines.length) { /* The empty list already explains how to add a printing. */ }
  else if (state.demo) message='Live research is available in the store register.';
  else if (!config) message=ui.ratesError || 'Checking assistant connections…';
  else if (!config.configured) {
    message='Connect an assistant with Research purchase quotes enabled under AI assistants.';
    if (canManageAssistants()) link='<button type="button" class="pc-assistant-link" data-nav="assistants">Configure assistant</button>';
  } else if (!target) message='Choose an available research assistant for this deal.';
  else if (missing) message=missing;
  else if (ui.preparingAsk) {label='Preparing cards…'; message='Getting the current price checks for this request.';}
  else if (ui.askSending) {label='Requesting…'; message='Creating the research request for the selected cards.';}
  else if (result && !uncovered.length) {
    if (result.status==='completed') {label='Ask AI Assistant again';message=name+' completed the research.';}
    else if (result.status==='expired') {message='This research request expired. Ask again for current listings.';}
    else if (result.delivery==='failed') {label='Retry request';message='Direct delivery to '+name+' failed.';}
    else if (result.delivery==='delivered') message='Request delivered to '+name+'.';
    else if (result.delivery==='sending') message='Sending the request to '+name+'.';
    else {
      message='Queued for pickup via API by '+name+'.';
      if(target.push_enabled) label='Notify assistant';
    }
    message+=' '+result.completed_count+' of '+result.card_count+' printings checked'+
      (!current || request.lot_ids?.length>request.quote_ids.length?' in that request.':'.');
    link='<a href="/price-checker/research/'+encodeURIComponent(result.id)+'">Open research page</a>';
  } else if (current && !result) {
    label='Retry request';message='Retry to retrieve the original request for '+name+'.';
  } else if (lines.length) {
    if(result) {
      link='<a href="/price-checker/research/'+encodeURIComponent(result.id)+'">Previous research request</a>';
      label='Check '+uncovered.length+' '+(uncovered.length===1?'card':'cards');
      message='Request fresh research for added, changed or expired cards. Existing research stays with each printing.';
    } else {
      message='Ask '+target.name+' to check Cardmarket listings for raw cards and Card Ladder sales for graded cards.';
    }
  }
  if(ui.askError && lines.length) message=ui.askError;
  button.textContent=label;
  const status=root.querySelector('#pc-instinct-status'), action=root.querySelector('[data-instinct-link]');
  if(status.textContent!==message) status.textContent=message;
  if(action.dataset.markup!==link) {action.innerHTML=link;action.dataset.markup=link;}
  root.querySelector('[data-instinct-note]').hidden=!message;
}

function checkerAcceptAsk(ui,request,result) {
  const latest=checkerDrafts.get(ui.scope);
  if (ui.draft.instinct!==request || ui.draft.receipt || (latest && latest!==ui.draft)) return;
  const previous=request.result;
  if(previous && ['id','target_id','status','delivery','completed_count','card_count'].every(key=>previous[key]===result[key])) return;
  request.result={id:result.id,target_id:result.target_id,status:result.status,delivery:result.delivery,
    completed_count:result.completed_count,card_count:result.card_count};
  if(result.target_id && !request.target_id) ui.draft.research_target_id=result.target_id;
  if(result.completed_count>(previous?.completed_count || 0)) {
    const completed=new Map((result.cards || []).filter(card=>card.status==='completed').map(card=>[card.quote_id,card]));
    for(const line of ui.draft.lines) {
      const observed=completed.get(line.quote?.quote_id);
      if(!observed || (observed.observed_at && observed.observed_at===line.quote.live?.observed_at)) continue;
      const job=checkerJob(ui,line);
      job.due=0;
      if(job.busy) job.refreshAfterRead=true;
    }
    checkerSchedule(ui,0);
  }
  checkerSave(ui);
}

async function checkerPostAsk(ui) {
  const lines=ui.draft.lines;
  const target=checkerTarget(ui);
  if(!target) {ui.preparingAsk=false;checkerPaintInstinct(ui);return;}
  let request=ui.draft.instinct;
  if (!checkerAskMatches(lines,request) || checkerAskDone(request?.result)) {
    const uncovered=checkerUncoveredLines(lines,request);
    const selected=uncovered.length?uncovered:lines;
    request={key:newActionToken(),quote_ids:selected.map(line=>line.quote.quote_id)};
    request.lot_ids=lines.map(line=>line.quote.quote_id);
    if(target.id) request.target_id=target.id;
    ui.draft.instinct=request;
  }
  if(request.result && !checkerCanNotify(ui,request.result)) return;
  ui.preparingAsk=false;ui.askSending=true;ui.askError='';
  checkerSave(ui);checkerPaintInstinct(ui);
  try {
    const payload={quote_ids:request.quote_ids};
    if(request.target_id) payload.target_id=request.target_id;
    const result=await call('/api/price-checker/ask-instinct',payload,request.key);
    checkerAcceptAsk(ui,request,result);
    ui.askPollAt=Date.now()+checkerAskPollDelay(result);
  } catch(err) {
    if(ui.draft.instinct===request) {
      ui.askError=err.message;
      if(err.status===409 || err.status===410) {
        for(const line of lines) checkerJob(ui,line).due=0;
        if(checkerActive(ui)) checkerRates(ui);
      }
    }
  } finally {ui.askSending=false;checkerPaintInstinct(ui);}
}

function checkerAdvanceAsk(ui) {
  if (!ui.preparingAsk || !checkerActive(ui)) return;
  const lines=ui.draft.lines;
  if (checkerLocked(ui) || !lines.length || checkerMissingPrint(lines)) {
    ui.preparingAsk=false;checkerPaintInstinct(ui);return;
  }
  const pending=lines.filter(line=>!freshBuyIn(line.quote) || line.recheck || checkerNeedsConditionLow(ui,line));
  if (!pending.length) return checkerPostAsk(ui);
  const failed=pending.find(line=>checkerJob(ui,line).error);
  if (failed) {
    ui.askError=failed.item.name+' · '+checkerJob(ui,failed).error;
    ui.preparingAsk=false;checkerPaintInstinct(ui);
  }
}

function checkerAskInstinct(ui) {
  const lines=ui.draft.lines, prior=ui.draft.instinct;
  const target=checkerTarget(ui);
  if (checkerLocked(ui) || state.demo || !target || ui.askSending || ui.preparingAsk ||
      !lines.length || checkerMissingPrint(lines) ||
      (prior?.result && !checkerUncoveredLines(lines,prior).length && !checkerAskDone(prior.result) && !checkerCanNotify(ui,prior.result))) return;
  ui.preparingAsk=true;ui.askError='';
  if(target.id) {ui.draft.research_target_id=target.id;checkerSave(ui);}
  for(const line of lines) if(!freshBuyIn(line.quote) || line.recheck || checkerNeedsConditionLow(ui,line)) {
    if(line.quote && !freshBuyIn(line.quote)) checkerRefreshQuote(ui,line);
    const job=checkerJob(ui,line);
    job.error='';job.due=0;
  }
  checkerPaintInstinct(ui);checkerSchedule(ui,0);
  return checkerAdvanceAsk(ui);
}

async function checkerPollAsk(ui) {
  const request=ui.draft.instinct, result=request?.result;
  if(ui.askPolling || ui.askSending || !result || checkerAskDone(result) ||
      Date.now()<(ui.askPollAt || 0)) return;
  ui.askPolling=true;
  try {
    const progress=await call('/api/price-checker/research?'+new URLSearchParams({id:result.id}));
    if(checkerActive(ui) && !ui.askSending && ui.draft.instinct===request && request.result===result) {
      checkerAcceptAsk(ui,request,progress);
      ui.askError='';
    }
  } catch(err) {
    if(checkerActive(ui) && ui.draft.instinct===request)
      ui.askError='Could not update research progress. '+err.message;
  } finally {
    ui.askPolling=false;ui.askPollAt=Date.now()+checkerAskPollDelay(request.result);checkerPaintInstinct(ui);
  }
}

function checkerChangedPrints(ui) {
  ui.preparingAsk=false;ui.askError='';
}

function checkerPaintFigures(ui,line,node) {
  const {market,cash,credit} = checkerFigures(line,ui.rates);
  const editable=!checkerLocked(ui) && freshBuyIn(line.quote) && !line.quote.restored && !line.recheck;
  const editing=editable && ui.marketEdit?.id===line.id;
  const amount=node.querySelector('[data-checker=edit-market]'), field=node.querySelector('[name=manual]');
  const suggested=line.quote?.market_source==='Cardmarket daily trend'?null:line.quote?.market_cents;
  amount.textContent=market!=null?money(market):editable?'Set value':'—';
  amount.setAttribute('aria-label','Edit market value for '+line.item.name+(market!=null?', '+money(market):''));
  amount.disabled=!editable;amount.hidden=editing;
  node.querySelector('[data-market-editor]').hidden=!editing;
  if(editing && field.value!==ui.marketEdit.value) field.value=ui.marketEdit.value;
  field.setAttribute('aria-invalid',String(Boolean(line.manual && editable && market==null)));
  let basis=line.quote?.market_source || '';
  if(line.quote && !freshBuyIn(line.quote)) {
    basis='Expired price check';
  } else if(line.manual){
    basis=editable && market==null?'Enter a positive euro amount with up to two decimals.':'Edited value';
    if(suggested>0) basis+=' · Suggested '+money(suggested)+(line.quote.market_source?' · '+line.quote.market_source:'');
  }
  node.querySelector('[data-market-basis]').textContent=basis;
  const reset=node.querySelector('[data-checker=reset-market]');
  reset.hidden=!line.manual || !editable;reset.textContent=suggested>0?'Use suggested':'Clear override';
  node.querySelector('[data-unit-cash]').textContent=money(cash);
  node.querySelector('[data-unit-credit]').textContent=money(credit);
}

function checkerQueueStatus(ui,quoteId) {
  const request=ui.draft.instinct;
  const id=request?.result?.target_id || request?.target_id;
  if(request?.result && id && request.quote_ids.includes(quoteId) && !checkerAskDone(request.result)) {
    const name=ui.rates?.instinct?.clients?.find(client=>client.id===id)?.name || id;
    return request.result.delivery==='queued'?'Queued for pickup via API by '+name+'.':'Requested from '+name+'.';
  }
  const names=ui.rates?.research_assistants;
  if(!Array.isArray(names)) return 'Market research requested.';
  return names.length?'Queued for '+names.join(', ')+'.':'No research assistant connected.';
}

function checkerNeedsEdition(line) {
  const choices=(line.products?.candidates || []).filter(p=>p.finish===line.finish);
  if(choices.length<2 || (Number.isInteger(line.edition) && choices[line.edition])) return false;
  return !(line.customEdition && (line.variant.trim() || (line.kind==='raw' && line.cardmarket_id.trim())));
}

function checkerComparison(label,value,detail) {
  return '<div><dt>'+esc(label)+'</dt><dd>'+esc(value)+'</dd>'+(detail?'<dd class="pc-price-detail">'+detail+'</dd>':'')+'</div>';
}

async function checkerReadGuide(line) {
  const product=String(line.cardmarket_id || '').trim();
  if(state.demo || line.kind!=='raw' || !/^[1-9][0-9]{0,17}$/.test(product)) return null;
  try {return await call('/api/buy-in/guide?'+new URLSearchParams({product,finish:line.finish}));}
  catch {return null;} // A missing reference must not interrupt the purchase quote.
}

function checkerGuideExpiry(guide) {
  const published=buyInTime(guide?.as_of), now=Date.now(), expires=published+36*3600000;
  return guide?.status==='available' && published>0 && published<=now && now<expires ? expires : 0;
}

function checkerGuideEvidence(guide) {
  if(!guide) return '';
  if(guide.as_of && !checkerGuideExpiry(guide)) {
    if(buyInTime(guide.as_of)+36*3600000<=Date.now())
      return '<div class="pc-guide">Cardmarket daily guide expired · '+esc(dateFmt(guide.as_of))+'</div>';
    return '';
  }
  const amounts=[guide.trend_cents>0?'Trend '+money(guide.trend_cents):'',guide.low_cents>0?'Low '+money(guide.low_cents):''].filter(Boolean);
  return amounts.length ? '<div class="pc-guide"><strong>Cardmarket guide · all conditions</strong> '+esc(amounts.join(' · '))+
    (guide.as_of?' · '+esc(dateFmt(guide.as_of)):'')+'</div>' : '';
}

function checkerRawComparison(line,q) {
  const low=q.condition_low, bench=q.tcgplayer, listing=q.listings?.[0], live=q.live;
  const check=q.condition_low_status;
  const labels={unsupported:'Outside coverage',unconfigured:'Not connected',unverified:'No verified match',
    catalog_error:'Catalog lookup unavailable',provider_error:'Provider lookup failed',no_price:'No price reported'};
  const provider=low?.source || check?.source || 'TCGGO';
  const apiInfo=low ? [buyInLink(low.source_url,provider) || esc(provider),
    low.observed_at&&esc(buyInDate(low.observed_at))].filter(Boolean).join(' · ') : esc(check?.detail || '');
  const apiPrice=low?.low_cents>0?money(low.low_cents):labels[check?.status] || 'No price recorded';
  const api=checkerComparison('Cardmarket low via '+provider+' · '+line.condition,apiPrice,apiInfo);
  const usd=bench?.status==='available' && bench.currency==='USD' && Number.isSafeInteger(bench.market_cents) && bench.market_cents>0;
  const converted=usd && Number.isSafeInteger(bench.eur_cents) && bench.eur_cents>0;
  const tcgDetails=[];
  if(usd) {
    tcgDetails.push('USD '+(bench.market_cents/100).toFixed(2),buyInLink(bench.product_url || bench.source_url,bench.provider || 'TCGplayer') || esc(bench.provider || 'TCGplayer'));
    if(bench.as_of) tcgDetails.push(esc(buyInDate(bench.as_of)));
    if(converted && bench.fx) {
      const fx=bench.fx;
      tcgDetails.push((buyInLink(fx.source_url,fx.source) || esc(fx.source))+' · 1 EUR = '+esc(fx.usd_per_eur)+' USD · '+esc(fx.as_of));
    } else if(!converted) tcgDetails.push('EUR exchange rate unavailable');
    if(!['nm','near mint'].includes(line.condition.toLowerCase())) tcgDetails.push('Edition-level reference');
  }
  const tcg=checkerComparison('TCGplayer Market',converted?money(bench.eur_cents):'Unavailable',tcgDetails.join(' · ') || esc(bench?.detail || ''));
  const observed=listing ? [esc(listing.seller_name || listing.seller_id),live?.observed_at&&esc(buyInDate(live.observed_at))].filter(Boolean).join(' · ') : '';
  const listingInfo=[observed,buyInLink(q.listing_url,'Open product on Cardmarket')].filter(Boolean).join(' · ');
  const checked=checkerComparison('Cardmarket listing low',listing?money(listing.price_cents):live?'No matching listings':'Awaiting check',listingInfo);
  return '<dl class="pc-price-comparison">'+api+tcg+checked+'</dl>';
}

function checkerEvidence(line,ui) {
  const q=line.quote, job=ui.jobs.get(line.id);
  const error=job?.error?'<p role="status">'+esc(job.error)+'</p>'+checkerButton('retry','Retry check'):'';
  const historical=old=>'<section class="pc-historical"><h4>Historical price check</h4><p>Expired '+
    esc(buyInDate(old.expires_at))+'. These prices are excluded from the offer.</p>'+
    (old.market_cents>0?'<p>Last market value '+esc(money(old.market_cents))+
      (old.market_source?' · '+esc(old.market_source):'')+'</p>':'')+
    (old.restored?'':checkerQuoteEvidence(line,ui,old,true))+'</section>';
  const previous=line.previousQuote && line.previousQuote.quote_id!==q?.quote_id && !q?.live ? historical(line.previousQuote) : '';
  if(q && !freshBuyIn(q)) {
    const refresh=checkerButton('refresh-quote',line.refreshToken?'Refreshing…':'Refresh price check','small-btn',
      checkerLocked(ui) || line.refreshToken?'disabled':'');
    return historical(q)+previous+refresh+error;
  }
  if (q?.restored && !job?.error) return previous+'<p role="status">Retrieving the latest price check…</p>';
  if (!q) {
    const status = checkerNeedsEdition(line) ? 'Choose the physical edition that matches this copy.' : job?.error || (line.kind==='graded' && (!line.grade.trim() || !line.grading_company.trim()) ?
      'Enter the grader and grade to check Card Ladder sales.' : line.kind==='raw' && !line.products && !state.demo ?
      'Looking up this printing…' : 'Checking market prices…');
    return checkerGuideEvidence(job?.guide)+'<p role="status">'+esc(status)+'</p>'+(job?.error?checkerButton('retry','Retry check'):'');
  }
  return checkerQuoteEvidence(line,ui,q,false)+previous+error;
}

function checkerQuoteEvidence(line,ui,q,expired) {
  const graded=line.kind==='graded', live=q.live, guide=q.guide;
  const waiting=expired?'No assistant observation recorded.':checkerQueueStatus(ui,q.quote_id);
  let status, rows='',latest='';
  if (graded) {
    const data=q.cardladder || {}, sales=data.sales || [];
    status=state.demo?'Live Card Ladder checks are unavailable in demo.':[data.detail,
      live?'Checked '+buyInDate(live.observed_at)+' · '+live.submitted_by:waiting].filter(Boolean).join(' ');
    if(sales.length) latest='Latest sale '+money(sales[0].eur_cents)+' · '+dateFmt(sales[0].sold_at);
    if(sales.length) rows = '<table><thead><tr><th>Sale</th><th>Sold</th><th>Price</th></tr></thead><tbody>'+sales.map(s=>
      '<tr><td>'+(buyInLink(s.sale_url,s.sale_id) || esc(s.sale_id))+'</td><td>'+esc(dateFmt(s.sold_at))+'</td><td>'+money(s.eur_cents)+'</td></tr>').join('')+'</tbody></table>';
  } else {
    const listings = q.listings || [];
    status=state.demo?'Live Cardmarket checks are unavailable in demo.':live ? (listings.length ?
      listings.length+' matching listing'+(listings.length===1?'':'s')+' · '+[live.submitted_by,buyInDate(live.observed_at)].filter(Boolean).join(' · ') :
      'No comparable listings · '+buyInDate(live.observed_at)+' · '+live.submitted_by) : waiting;
    if (listings.length) rows = '<table><thead><tr><th>Seller</th><th>Listing</th><th>Item price</th></tr></thead><tbody>'+
      listings.map(r=>'<tr><td>'+esc(r.seller_name || r.seller_id)+'</td><td>'+buyInLink(r.listing_url,'#'+r.article_id)+'</td><td>'+money(r.price_cents)+'</td></tr>').join('')+'</tbody></table>';
  }
  const setup = !expired && !state.demo && !live && ui.rates?.research_assistants?.length===0 && canManageAssistants() ?
    ' <button type="button" class="pc-assistant-link" data-nav="assistants">Connect an assistant</button>' : '';
  let sources='';
  if(!graded){
    sources=checkerRawComparison(line,q);
    sources+=checkerGuideEvidence(guide);
  }
  return sources+'<div class="pc-market-source"><strong>'+esc(graded?'Card Ladder sales':'Cardmarket listings')+'</strong><span>'+esc(status)+'</span>'+setup+'</div>'+
    (latest?'<p class="pc-latest">'+esc(latest)+'</p>':'')+
    (rows?'<details data-source-details '+(line.showEvidence?'open':'')+'><summary>View '+(graded?'comparable sales':'matching listings')+'</summary>'+rows+'</details>':'');
}

function checkerPaintLine(ui,line) {
  if (!checkerActive(ui)) return;
  const node=ui.root.querySelector('[data-line="'+line.id+'"]');
  if (!node) return;
  checkerPaintFigures(ui,line,node);
  const source=node.querySelector('[data-evidence]'), html=checkerEvidence(line,ui);
  if(source.dataset.content!==html) {source.innerHTML=html;source.dataset.content=html;}
}

function checkerPaint(ui) {
  if (!checkerActive(ui) || ui.draft.receipt) return;
  for (const line of ui.draft.lines) checkerPaintLine(ui,line);
  checkerPaintTotals(ui);
}

async function checkerRates(ui) {
  if (ui.lookupRates) return ui.lookupRates;
  const version=ui.ratesVersion || 0;
  ui.lookupRates=(async()=>{
    try {
      const rates=await call('/api/price-checker/settings');
      if (checkerActive(ui) && version===(ui.ratesVersion || 0)) {ui.rates=rates;ui.ratesError='';}
    } catch(err) {if (checkerActive(ui)) ui.ratesError=err.message;}
    finally {ui.lookupRates=null;checkerPaint(ui);}
  })();
  return ui.lookupRates;
}

function checkerSearchResults(ui) {
  if(!checkerActive(ui) || ui.draft.receipt) return;
  const query=ui.root.querySelector('#pc-query'), list=ui.root.querySelector('#pc-suggestions');
  list.innerHTML=ui.matches.map((item,i)=>'<div role="option" id="pc-suggestion-'+i+'" aria-selected="'+(i===ui.selection)+'" data-checker="choose" data-index="'+i+'">'+
    illustration(item)+'<span><strong>'+esc(item.name)+'</strong><small>'+esc([item.set_name,checkerNumber(item),item.language].filter(Boolean).join(' · '))+'</small></span>'+icon(ui.replace?'arrow':'plus',16)+'</div>').join('');
  list.hidden=!ui.matches.length;
  query.setAttribute('aria-expanded',String(!list.hidden));
  if (ui.selection<0) query.removeAttribute('aria-activedescendant');
  else query.setAttribute('aria-activedescendant','pc-suggestion-'+ui.selection);
  ui.root.querySelector('[data-search-status]').textContent=ui.searchStatus || '';
}

function checkerSearchFor(ui) {
  clearTimeout(ui.searchTimer);
  const version=++ui.searchVersion, query=ui.query.trim(), language=ui.language;
  ui.matches=[];ui.selection=-1;ui.searchStatus=query?'Searching the catalogue…':'';
  checkerSearchResults(ui);
  if (!query) return;
  ui.searchTimer=setTimeout(async()=>{
    try {
      const result=await call('/api/catalog/search?'+new URLSearchParams({q:query,language}));
      if (!checkerActive(ui) || ui.searchVersion!==version || checkerLocked(ui)) return;
      ui.matches=(result.items || []).slice(0,10);
      ui.searchStatus=ui.matches.length ? ((result.more || result.items.length>10)?'Showing 10 printings. Add a set or number to narrow the results.':
        ui.matches.length+' matching printing'+(ui.matches.length===1?'':'s')+'.'):'No matching printings. Try another name, number or language.';
      checkerSearchResults(ui);
    } catch(err) {
      if(checkerActive(ui) && ui.searchVersion===version){ui.searchStatus=err.message;checkerSearchResults(ui);}
    }
  },200);
}

function checkerNewLine(item,previous) {
  return {id:newActionToken(),item,kind:previous?.kind || 'raw',condition:previous?.condition || 'NM',finish:'Normal',variant:'',
    grading_company:previous?.grading_company || '',grade:previous?.grade || '',cert_number:previous?.cert_number || '',
    cardladder_id:'',cardmarket_id:'',quantity:previous?.quantity || 1,manual:'',quote:null,token:newActionToken(),products:null};
}

function checkerChoose(ui,index) {
  const item=ui.matches[index];
  if(!item || checkerLocked(ui)) return;
  const previous=ui.draft.lines.find(l=>l.id===ui.replace);
  if (!previous && (ui.draft.lines.length>=checkerMaxLines || checkerTotals(ui).count>=checkerMaxCopies)) {ui.searchStatus='The deal has reached its receiving limit.';checkerSearchResults(ui);return;}
  const line=checkerNewLine(item,previous);
  ui.draft.reference ||= 'BUY-'+newActionToken().slice(0,12).toUpperCase();
  if(previous) {ui.jobs.delete(previous.id);ui.draft.lines.splice(ui.draft.lines.indexOf(previous),1,line);}
  else ui.draft.lines.push(line);
  checkerChangedPrints(ui);
  ui.replace=null;ui.query='';ui.searchVersion++;ui.matches=[];ui.selection=-1;ui.searchStatus=item.name+' added to the deal.';ui.feedback='';
  checkerSave(ui);
  // Structural changes render the edited list once; price polling only updates figures and evidence.
  render();
  ui.root?.querySelector('#pc-query')?.focus({preventScroll:true});
}

function checkerJob(ui,line) {
  let job=ui.jobs.get(line.id);
  if(!job){job={due:0,busy:false,error:''};ui.jobs.set(line.id,job);}
  return job;
}

function checkerPayload(line) {
  const item=line.item, common={kind:line.kind,catalog_id:item.id,name:item.name,set_name:item.set_name,number:item.number,
    language:item.language,finish:line.finish,condition:line.kind==='raw'?line.condition:'',variant:line.variant.trim()};
  return line.kind==='graded'?{...common,grading_company:line.grading_company.trim(),grade:line.grade.trim(),cardladder_id:line.cardladder_id.trim()}
    :{...common,cardmarket_id:line.cardmarket_id.trim()};
}

function checkerPickEdition(line) {
  const matches=(line.products?.candidates || []).filter(p=>p.finish===line.finish);
  line.edition=matches.length===1?0:null;
  line.cardmarket_id=matches.length===1?String(matches[0].cardmarket_id || ''):'';
  line.variant=matches.length===1?(matches[0].variant || ''):'';
}

function checkerReset(ui,line,delay=0) {
  checkerChangedPrints(ui);
  if(ui.marketEdit?.id===line.id) ui.marketEdit=null;
  line.quote=null;line.manual='';line.token=newActionToken();
  delete line.previousQuote;delete line.refreshToken;
  ui.jobs.set(line.id,{busy:false,due:Date.now()+delay,error:''});
  const manual=ui.root.querySelector('[data-line="'+line.id+'"] [name=manual]');
  if(manual) manual.value='';
  checkerSave(ui);checkerPaintLine(ui,line);checkerPaintTotals(ui);checkerSchedule(ui,delay);
}

function checkerSyncFields(ui,line) {
  const node=ui.root.querySelector('[data-line="'+line.id+'"]');
  if(!node) return;
  const focused=node.contains(document.activeElement) ? document.activeElement.name : '';
  node.querySelector('[data-fields]').innerHTML=checkerLineFields(line);
  if(focused) node.querySelector('[name="'+focused+'"]')?.focus({preventScroll:true});
}

async function checkerRecoverHistory(ui) {
  // Older drafts kept the original research request after silently replacing its quote IDs.
  const request=ui.draft.instinct, lines=ui.draft.lines;
  if(checkerLocked(ui) || !request?.result?.id || request.lot_ids || checkerAskMatches(lines,request) ||
      lines.length!==request.quote_ids.length) return;
  const candidates=lines.map((line,i)=>({line,oldId:request.quote_ids[i],job:checkerJob(ui,line)}))
    .filter(({line,oldId})=>line.quote && !line.previousQuote && !line.quote.live && line.quote.quote_id!==oldId);
  if(!candidates.length) return;
  try {
    const saved=await call('/api/price-checker/research?'+new URLSearchParams({id:request.result.id}));
    if(!checkerActive(ui) || checkerLocked(ui) || ui.draft.instinct!==request) return;
    const cards=new Map(saved.cards.map(card=>[card.quote_id,card]));
    for(const {line,oldId,job} of candidates) {
      const card=cards.get(oldId);
      if(!card?.observed_at || !card.printing || freshBuyIn(card) || job!==ui.jobs.get(line.id) ||
          line.previousQuote || line.quote?.live || !line.quote) continue;
      const matches=Object.entries(checkerPayload(line)).every(([key,value])=>
        String(card.printing[key] ?? '')===String(value ?? ''));
      if(!matches) continue;
      line.previousQuote={quote_id:oldId,expires_at:card.expires_at,status:'expired',restored:true};
      job.due=0;
      if(job.busy) job.refreshAfterRead=true;
    }
    checkerSave(ui);checkerSchedule(ui,0);
  } catch { /* The saved request is available again on the next visit. */ }
}

function checkerRefreshQuote(ui,line) {
  if(checkerLocked(ui) || !line.quote || freshBuyIn(line.quote)) return;
  // Persist the key before opening a replacement, including when a response is lost.
  line.refreshToken ||= newActionToken();
  const job=checkerJob(ui,line);
  job.due=0;job.error='';
  if(job.busy) job.refreshAfterRead=true;
  checkerSave(ui);checkerPaintLine(ui,line);checkerSchedule(ui,0);
}

async function checkerResearch(ui,line) {
  const job=checkerJob(ui,line);
  const current=()=>checkerActive(ui) && ui.jobs.get(line.id)===job && !checkerLocked(ui);
  if (job.busy || checkerLocked(ui)) return;
  job.busy=true;job.error='';
  try {
    if(!line.products) {
      let products={finishes:[],candidates:[]};
      if (!state.demo) {
        try { products=await call('/api/buy-in/products',{catalog_id:line.item.id}); }
        catch(err) { if (err.status===401 || !current()) return; }
      }
      if (!current()) return;
      line.products={finishes:products.finishes || [],candidates:(products.candidates || []).map(
        ({finish,variant,cardmarket_id,label})=>({finish,variant,cardmarket_id,label}))};
      if (!line.editedFinish && products.finishes?.length && !products.finishes.includes(line.finish))
        line.finish=['Normal','Holo','Reverse holo'].find(f=>products.finishes.includes(f)) || products.finishes[0];
      if (!line.customEdition) checkerPickEdition(line);
      checkerSave(ui);
      // Preserve a field that is being edited while the provider resolves the catalogue entry.
      const node=ui.root.querySelector('[data-line="'+line.id+'"]');
      if(node) {
        const finish=node.querySelector('[name=finish]');
        if(!Array.from(finish.options).some(o=>o.value===line.finish)) finish.add(new Option(line.finish,line.finish));
        finish.value=line.finish;
        node.querySelector('[data-editions]').innerHTML=checkerEditionChoices(line);
        for(const key of ['variant','cardmarket_id']){
          const field=node.querySelector('[name='+key+']');
          if(field) field.value=line[key];
        }
      }
    }
    if(checkerNeedsEdition(line) || (line.kind==='graded' && (!line.grade.trim() || !line.grading_company.trim()))) {
      job.due=Infinity;return;
    }
    const readQuote=id=>call('/api/buy-in/quote?'+new URLSearchParams({id}));
    let q;
    if(line.quote){
      q=await readQuote(line.quote.quote_id);
      if(!current()) return;
      // A saved trend quote can have received listings while the register was closed.
      if(checkerNeedsConditionLow(ui,line) && q.status==='pending' && !q.market_cents && !q.live){
        line.token=newActionToken();line.quote=null;checkerSave(ui);
      }
    }
    if(line.refreshToken && q && !freshBuyIn(q)) {
      // Keep the old result visible while opening a replacement. A pending check can expire
      // before anyone observes it, so retain the last actual observation across renewals.
      line.quote=q;
      if(q.live || q.cardladder?.sales?.length) line.previousQuote=q;
      checkerSave(ui);
      q=await call('/api/buy-in/quotes',checkerPayload(line),line.refreshToken);
      if(!current()) return;
      line.token=line.refreshToken;delete line.refreshToken;line.manual='';
    } else if(!line.quote) {
      checkerReadGuide(line).then(guide=>{
        if(current() && !line.quote && guide) {job.guide=guide;checkerPaintLine(ui,line);}
      });
      q=await call('/api/buy-in/quotes',checkerPayload(line),line.token);
    }
    if (!current()) return;
    line.quote=q;line.recheck=false;
    if(q.live) delete line.previousQuote;
    else if(line.previousQuote?.restored) {
      const previous=await readQuote(line.previousQuote.quote_id);
      if(!current()) return;
      line.previousQuote=previous;
    }
    const bench=q.tcgplayer;
    if(!state.demo && line.kind==='raw' && freshBuyIn(q) && bench?.status==='available' && bench.currency==='USD' &&
      bench.market_cents>0 && !Object.hasOwn(bench,'eur_cents') && job.fxQuote!==q.quote_id) {
      job.fxQuote=q.quote_id;
      checkerSave(ui);checkerPaintLine(ui,line);checkerPaintTotals(ui);
      try {
        const converted=await call('/api/buy-in/quote-fx',{quote_id:q.quote_id});
        if(!current() || line.quote!==q) return;
        if(converted.quote_id===q.quote_id) line.quote=q=converted;
      } catch {if(!current()) return;}
    }
    const expiry=buyInTime(q.expires_at);
    job.due=freshBuyIn(q)?Math.min(expiry,Date.now()+(q.status==='pending' && !state.demo?5000:30000)):Infinity;
    checkerSave(ui);
  } catch(err) {
    if (!current()) return;
    job.error=err.message;
    job.due=Date.now()+30000;
  } finally {
    job.busy=false;
    const refresh=job.refreshAfterRead;
    if(refresh){job.due=0;delete job.refreshAfterRead;}
    if(current()){checkerPaintLine(ui,line);checkerPaintTotals(ui);checkerSchedule(ui,refresh?0:60);}
  }
}

function checkerSchedule(ui,delay=60) {
  if (!checkerActive(ui)) return;
  clearTimeout(ui.pollTimer);
  if(document.hidden || checkerLocked(ui) || !ui.draft.lines.length || (ui.sync?.started && !ui.sync.ready && !ui.sync.error)) return;
  ui.pollTimer=setTimeout(()=>{
    if (!checkerActive(ui) || document.hidden || checkerLocked(ui) || !ui.draft.lines.length) return;
    const now=Date.now();
    checkerAdvanceAsk(ui);
    checkerPollAsk(ui);
    const remaining=3-[...ui.jobs.values()].filter(j=>j.busy).length;
    const eligible=ui.draft.lines.filter(line=>{const j=checkerJob(ui,line);return !j.busy && j.due<=now;});
    for(const line of eligible.slice(0,Math.max(0,remaining))) checkerResearch(ui,line);
    checkerSchedule(ui,1000);
  },delay);
}

document.addEventListener('visibilitychange',()=>{
  if(checkerSession) checkerSchedule(checkerSession,0);
});

function checkerFormChange(ui,field) {
  if(checkerLocked(ui)) return;
  const node=field.closest('[data-line]'), line=ui.draft.lines.find(l=>l.id===node?.dataset.line);
  if (!line) {
    if(['trade_query','negotiated_total','cash_direction','cash_amount','agreed_value'].includes(field.name)) return checkerTradeChange(ui,field);
    if(field.name==='research_target'){
      const clients=ui.rates?.instinct?.clients || [];
      if(ui.askSending || !clients.some(client=>client.id===field.value) || checkerTarget(ui)?.id===field.value) return;
      ui.draft.research_target_id=field.value;
      delete ui.draft.instinct;
      ui.preparingAsk=false;ui.askError='';ui.askPollAt=0;
      checkerSave(ui);checkerPaint(ui);return;
    }
    if(field.id==='pc-query') {ui.query=field.value;checkerSearchFor(ui);}
    if(field.name==='search_language'){ui.language=field.value;checkerSearchFor(ui);}
    if(['method','location','transfer_reference','shift_id'].includes(field.name)){
      ui.draft[field.name]=field.value;ui.feedback='';
      ui.root.querySelector('[data-bank]').hidden=ui.draft.method!=='bank';
      ui.root.querySelector('[data-trade]').hidden=ui.draft.method!=='trade';
      checkerSave(ui);checkerPaintTotals(ui);
    }
    return;
  }
  const key=field.name;
  if(key==='manual' && ui.marketEdit?.id===line.id) ui.marketEdit.value=field.value;
  if(key==='edition') {
    line.customEdition=true;
    const matches=(line.products.candidates || []).filter(p=>p.finish===line.finish);
    const choice=field.value!==''?matches[Number(field.value)]:null;
    line.edition=choice?Number(field.value):null;
    line.variant=choice?.variant || '';line.cardmarket_id=String(choice?.cardmarket_id || '');line.cardladder_id='';
    checkerSyncFields(ui,line);checkerReset(ui,line);return;
  }
  if(!Object.hasOwn(line,key) || line[key]===field.value) return;
  line[key]=field.value;
  ui.feedback='';
  if (['manual','quantity','cert_number'].includes(key)) {
    checkerSave(ui);checkerPaintFigures(ui,line,node);checkerPaintTotals(ui);return;
  }
  if(key==='finish'){
    line.editedFinish=true;line.customEdition=false;line.cardladder_id='';
    checkerPickEdition(line);
    checkerSyncFields(ui,line);
  }
  if(key==='kind'){
    line.cardladder_id='';
    if(line.kind==='graded') line.quantity=1;
    checkerSyncFields(ui,line);
  }
  if(key==='variant' || key==='cardmarket_id'){
    line.customEdition=true;line.edition=null;
    if(key==='variant') {
      // The previous provider identifier belonged to a different physical edition.
      line.cardmarket_id='';line.cardladder_id='';
      const id=node.querySelector(line.kind==='raw'?'[name=cardmarket_id]':'[name=cardladder_id]');
      if(id) id.value='';
    }
    node.querySelector('[data-editions]').innerHTML=checkerEditionChoices(line);
  }
  checkerReset(ui,line,field.tagName==='SELECT'?0:650);
}

function checkerSettlement(ui) {
  const d=ui.draft, totals=checkerTotals(ui);
  if(ui.camera) throw Error('Stop the live camera before recording the deal.');
  if(ui.scanJob || d.scanReview?.cards.length) throw Error('Finish or discard the scan review before recording the deal.');
  if(!ui.rates || !d.lines.length || totals.missing || totals.count>checkerMaxCopies) throw Error('Review the card values, quantities and offer rates before completing the deal.');
  if(!d.location.trim()) throw Error('Enter the receiving location.');
  if(d.method==='store_credit' && !manager()) throw Error('A manager or owner can issue store credit.');
  const terms=checkerDealTerms(d);
  if(!terms.trade && !terms.negotiated_total_cents && !(totals[d.method==='store_credit'?'credit':'cash']>0)) throw Error('The offer total must be greater than zero.');
  const lines=d.lines.map(l=>({
    quote_id:l.quote.quote_id,market_cents:checkerAmount(l),quantity:Number(l.quantity),
    ...(l.kind==='graded' && l.cert_number.trim()?{cert_number:l.cert_number.trim()}:{}),
    ...(l.manual?{manual:true,suggested_market_cents:l.quote.market_cents ?? null}:{})
  }));
  d.reference ||= 'BUY-'+newActionToken().slice(0,12).toUpperCase();
  return {reference:d.reference,method:d.method,rates_revision:ui.rates.revision,lines,location:d.location.trim(),...terms,
    ...(['cash','trade'].includes(d.method)?{shift_id:(checkerUsesCashDrawer(d)?d.shift_id:undefined) ?? state.tills?.mine?.id ?? null}:{}),
    ...(d.method==='bank' && d.transfer_reference.trim()?{transfer_reference:d.transfer_reference.trim()}:{})};
}

async function checkerSettle(ui,reviewed=null) {
  if(ui.sync?.conflict || ui.saving || ui.draft.receipt || ui.draft.settledElsewhere) return;
  const d=ui.draft, recovering=Boolean(d.pending);
  ui.preparingAsk=false;
  try {
    const body=d.pending?.body || checkerSettlement(ui);
    if(!d.pending && reviewed) {
      if(JSON.stringify(body)!==reviewed.signature) throw Error('Review the updated terms before recording the deal.');
      body.preview_id=reviewed.data.preview_id;
    }
    ui.saving=true;ui.feedback='';
    if(checkerActive(ui)) render();
    if(!d.pending){
      if(ui.sync?.started) {
        checkerNoteDraft(ui);
        body.draft_revision=await checkerDraftForPayment(ui,d);
      }
      const key=newActionToken();
      let voucher;
      if(body.method==='store_credit'){
        const pair=await newCreditKey();
        if(!checkerActive(ui)) return;
        body.commitment=pair.commitment;
        voucher=pair.code;
      }
      const request={body,key,totals:checkerTotals(ui),rates:{cash_bps:ui.rates.cash_bps,credit_bps:ui.rates.credit_bps}};
      checkerRememberAttempt(ui,request);
      if(voucher) keepBearer(checkerVouchers,ui.scope+key,voucher);
      d.pending=request;checkerSave(ui);
    }
    const request=d.pending;
    const reply=await call('/api/actions/settle_buy_in',request.body,request.key);
    const receipt={deal:reply.deal,credit:reply.credit || null,count:request.body.lines.reduce((n,l)=>n+l.quantity,0),key:request.key};
    const latest=checkerDrafts.get(ui.scope);
    if(latest?.receipt?.key===request.key || (latest && latest!==d && latest.pending?.key!==request.key)) return;
    checkerSettledCache(ui,request);
    ui.draft={...emptyCheckerDraft(),receipt};ui.dealPreview=null;ui.tradeQuery='';ui.tradeResult=null;ui.jobs.clear();checkerSave(ui);checkerClearAttempt(ui);
    const mounted=checkerSession;
    if(mounted && checkerActive(mounted) && mounted.scope===ui.scope){
      mounted.draft=ui.draft;
      render();
      if(receipt.credit) await checkerVoucher(ui,receipt);
      await refresh();
    }
  } catch(err) {
    ui.feedback=err.message;
    if(err.status>=400 && err.status<500) ui.dealPreview=null;
    if(err.status>=400 && err.status<500 && !(recovering && [401,403].includes(err.status))) {
      if(d.pending) checkerVouchers.delete(ui.scope+d.pending.key);
      d.pending=null;
      if(err.status===409 && err.message.includes('deal reference has already been settled')) d.settledElsewhere=true;
      checkerClearAttempt(ui);checkerSave(ui);
      if (err.status===409 && !d.settledElsewhere && checkerActive(ui)) {
        for(const l of d.lines){l.recheck=true;checkerJob(ui,l).due=0;}
        checkerSave(ui);
        await Promise.allSettled([checkerRates(ui),refresh()]);
        ui.feedback=err.message+' Review the updated offer before completing the deal.';
      }
    }
  } finally {
    ui.saving=false;
    if(checkerActive(ui) && !ui.draft.receipt) {render();checkerSchedule(ui);}
  }
}

function checkerKeydown(ui,e) {
  if(e.isComposing || checkerLocked(ui)) return;
  if(e.target.name==='trade_query' && e.key==='Enter'){e.preventDefault();return checkerTradeSearch(ui);}
  if(e.target.name==='manual' && ['Enter','Escape'].includes(e.key)){
    const node=e.target.closest('[data-line]'), line=ui.draft.lines.find(l=>l.id===node?.dataset.line);
    if(line && ui.marketEdit?.id===line.id){
      e.preventDefault();checkerEditMarket(ui,line,node,e.key==='Escape'?'cancel-market':'done-market');
    }
    return;
  }
  if(e.target.id!=='pc-query') return;
  if(e.key==='Escape'){
    ++ui.searchVersion;clearTimeout(ui.searchTimer);ui.matches=[];ui.selection=-1;ui.searchStatus='';checkerSearchResults(ui);return;
  }
  if(e.key==='Enter'){
    e.preventDefault();
    if(ui.matches.length) checkerChoose(ui,Math.max(0,ui.selection));
    else if(ui.query.trim()) checkerSearchFor(ui);
    return;
  }
  if (!['ArrowDown','ArrowUp'].includes(e.key) || !ui.matches.length) return;
  e.preventDefault();
  ui.selection = e.key==='ArrowDown'?Math.min(ui.selection+1,ui.matches.length-1):Math.max(0,(ui.selection===-1?ui.matches.length:ui.selection)-1);
  const options=ui.root.querySelectorAll('[role=option]');
  options.forEach((o,i)=>o.setAttribute('aria-selected',String(i===ui.selection)));
  e.target.setAttribute('aria-activedescendant',options[ui.selection].id);
  options[ui.selection].scrollIntoView({block:'nearest'});
}

function checkerVoucher(ui,receipt) {
  const id=ui.scope+receipt.key, code=currentBearer(checkerVouchers,id);
  checkerVouchers.delete(id);
  return creditSlip(receipt.credit,code);
}

function checkerEditMarket(ui,line,node,action) {
  if(checkerLocked(ui) || !freshBuyIn(line.quote) || line.quote.restored || line.recheck) return;
  const field=node.querySelector('[name=manual]');
  if(action==='edit-market'){
    const previous=ui.draft.lines.find(l=>l.id===ui.marketEdit?.id);
    const amount=checkerAmount(line);
    ui.marketEdit={id:line.id,original:line.manual || '',value:line.manual || (amount!=null?(amount/100).toFixed(2):'')};
    if(previous && previous!==line) checkerPaintLine(ui,previous);
    checkerPaintFigures(ui,line,node);field.focus();field.select();return;
  }
  if(action==='cancel-market') line.manual=ui.marketEdit.original;
  if(action==='reset-market') line.manual='';
  if(action==='done-market' && line.manual && checkerAmount(line)==null) {field.focus();return;}
  if(ui.marketEdit?.id===line.id) ui.marketEdit=null;
  checkerSave(ui);checkerPaintFigures(ui,line,node);checkerPaintTotals(ui);
  node.querySelector('[data-checker=edit-market]').focus();
}

function checkerClick(ui,e) {
  const button=e.target.closest('[data-checker]');
  if(!button) return;
  const action=button.dataset.checker, line=ui.draft.lines.find(l=>l.id===button.closest('[data-line]')?.dataset.line);
  if(['use-shared','keep-local','retry-draft'].includes(action)) return checkerResolveDraft(ui,action);
  if(action==='ask-instinct') return checkerAskInstinct(ui);
  if(action==='settle') return checkerReviewDeal(ui);
  if(action==='new' && (ui.draft.receipt || ui.draft.settledElsewhere)){
    if(ui.draft.receipt) checkerVouchers.delete(ui.scope+ui.draft.receipt.key);
    ui.draft=emptyCheckerDraft();ui.query='';ui.matches=[];ui.searchStatus='';ui.feedback='';
    if(ui.sync) {
      // Settlement cleared its own draft atomically. Read any deal started from another device.
      ui.sync.text='null';ui.sync.dirty=false;ui.sync.conflict=null;ui.sync.started=false;
    }
    checkerSave(ui);render();
    ui.root?.querySelector('#pc-query')?.focus();return;
  }
  if(action==='voucher' && ui.draft.receipt?.credit) {
    const r=ui.draft.receipt;
    return checkerVoucher(ui,r);
  }
  if(checkerLocked(ui)) return;
  if(action.startsWith('trade-')) return checkerTradeClick(ui,button,action);
  if(line && ['edit-market','done-market','reset-market'].includes(action))
    return checkerEditMarket(ui,line,button.closest('[data-line]'),action);
  if(action==='rates') return checkerRates(ui);
  if(action==='choose') return checkerChoose(ui,Number(button.dataset.index));
  if(action==='remove' && line){
    checkerChangedPrints(ui);
    ui.draft.lines.splice(ui.draft.lines.indexOf(line),1);ui.jobs.delete(line.id);
    if(!ui.draft.lines.length){
      if(ui.draft.scanReview){delete ui.draft.reference;delete ui.draft.instinct;}
      else ui.draft=emptyCheckerDraft();
    }
    if(ui.replace===line.id){ui.replace=null;ui.query='';ui.searchVersion++;ui.matches=[];}
    ui.feedback='';checkerSave(ui);render();return;
  }
  if(action==='refresh-quote' && line) return checkerRefreshQuote(ui,line);
  if(action==='add' || action==='replace' || action==='cancel-replace'){
    ui.replace=action==='replace' && line ? line.id : null;
    ui.query=ui.replace?line.item.name:'';ui.searchStatus='';ui.matches=[];ui.selection=-1;
    if(ui.replace) ui.language=line.item.language;
    render();const field=ui.root.querySelector('#pc-query');field.focus();field.select();checkerSearchFor(ui);return;
  }
  if(action==='retry' && line) {checkerJob(ui,line).due=0;checkerSchedule(ui);}
}

function mountPriceChecker() {
  const ui=checkerContext(), entering=!ui.root;
  if(ui.camera && !ui.root?.isConnected) stopCheckerCamera(ui,'Camera stopped.');
  ui.root=document.getElementById('price-checker');
  if(!ui.root) return;
  ui.root.addEventListener('input',e=>{
    if(e.target.tagName==='INPUT') checkerFormChange(ui,e.target);
  });
  ui.root.addEventListener('change',e=>{
    if(e.target.tagName==='SELECT') checkerFormChange(ui,e.target);
  });
  ui.root.addEventListener('keydown',e=>checkerKeydown(ui,e));
  ui.root.addEventListener('click',e=>checkerClick(ui,e));
  ui.root.addEventListener('toggle',e=>{
    const line=ui.draft.lines.find(l=>l.id===e.target.closest('[data-line]')?.dataset.line);
    if(!line || !e.target.isConnected) return;
    if(e.target.matches('[data-print-details]')) line.details=e.target.open;
    if(e.target.matches('[data-source-details]')) line.showEvidence=e.target.open;
  },true);
  if(ui.draft.receipt) return;
  checkerMountDraft(ui);
  mountCheckerScan(ui);
  if(entering) checkerRecoverHistory(ui);
  if(entering && !ui.draft.lines.length && !ui.draft.scanReview && !checkerLocked(ui) && !dialog.open &&
      !window.matchMedia?.('(pointer: coarse)').matches) ui.root.querySelector('#pc-query')?.focus({preventScroll:true});
  if(ui.draft.pending || ui.saving) ui.root.querySelectorAll('fieldset').forEach(f=>f.disabled=true);
  checkerSearchResults(ui);checkerPaint(ui);
  if(!ui.rates && !ui.ratesError) checkerRates(ui);
  checkerSchedule(ui,0);
}

document.addEventListener('price-checker-rates-changed',e=>{
  const ui=checkerSession;
  if(!ui || !checkerActive(ui)) return;
  ui.ratesVersion=(ui.ratesVersion || 0)+1;
  ui.rates={...ui.rates,...e.detail};ui.ratesError='';checkerPaint(ui);
});
