'use strict';

const customerOfferStatuses = {
  queued:'In queue', researching:'Instinct checking prices', needs_review:'Needs review',
  ready:'Ready for pickup', settled:'Completed', declined:'Declined'
};
const customerOfferVouchers = new Map();
let offerQueueSearch = {scope:'', query:''};
let offerQueueVersion = 0, offerDetailVersion = 0;

function offerScope() {return 'rafchu-register:customer-offers:' + creditScope();}
function offerButton(caption, action, id, style='secondary') {
  return '<button type="button" class="btn '+style+'" data-offer-action="'+action+'" data-offer-id="'+esc(id)+'">'+esc(caption)+'</button>';
}

function offerEmailStatus(offer) {
  const notification = offer.notification || {};
  const labels = {
    pending:'Email queued', queued:'Email queued', sending:'Sending email', sent:'Email sent',
    failed:'Email needs attention', review:'Email needs attention', cancelled:'Email cancelled', retry:'Email waiting for retry', retrying:'Email waiting for retry',
    unavailable:'Email delivery unavailable', not_configured:'Email delivery needs setup'
  };
  const value = notification.status || offer.email_status;
  const status = value && !['waiting','none','not_ready'].includes(value) ? (labels[value] || pretty(value)) : '';
  return [status, notification.sent_at && dateFmt(notification.sent_at,true), notification.last_error].filter(Boolean).join(' · ');
}

function offerRecoveryKey(id, scope=offerScope()) {return scope + ':approve:' + id;}
function offerRecovery(id, scope=offerScope()) {
  let saved;
  try {saved=JSON.parse(sessionStorage.getItem(offerRecoveryKey(id,scope)));} catch {}
  return saved?.key && saved.body?.confirm_condition===true ? saved : null;
}

function customerOffersView() {
  if (offerQueueSearch.scope !== offerScope()) offerQueueSearch={scope:offerScope(), query:''};
  return heading('Customer offers','Review submitted card lists and approve conditional buyouts or trades when the customer arrives.',
    (state.demo?'':'<a class="btn secondary" href="/sell-trade">Customer submission page</a>'))+
    section('Offer queue','<form id="offer-search" class="pickup-toolbar">'+
      input('q','Offer reference, customer name or email',{value:offerQueueSearch.query,attrs:'maxlength="160" autocomplete="off"'})+
      '<button class="btn secondary">Search</button></form><div id="offer-results" aria-live="polite">Loading offers…</div>');
}

function offerQueueRow(offer) {
  const method=offer.method==='store_credit'?'Store credit':'Cash', count=offer.copy_count;
  const meta=[customerOfferStatuses[offer.status],method,count+' '+(count===1?'card':'cards'),offerEmailStatus(offer)].filter(Boolean);
  return '<button type="button" class="till-receipt-row pickup-row" data-offer-action="open" data-offer-id="'+esc(offer.offer_id)+'"><span><strong>'+
    esc(offer.name)+' · '+esc(offer.offer_id)+'</strong><small>'+esc(meta.join(' · '))+'</small><small>'+
    esc(dateFmt(offer.created_at,true))+'</small></span><strong>'+money(offer.total_cents)+'</strong></button>';
}

async function loadOfferQueue(root) {
  const version=++offerQueueVersion, scope=offerScope();
  try {
    const params=new URLSearchParams({q:offerQueueSearch.query});
    const result=await call('/api/customer-offers/queue?'+params);
    if (!root.isConnected || version!==offerQueueVersion || scope!==offerScope()) return;
    root.innerHTML=result.offers.map(offerQueueRow).join('') || '<p class="till-empty">No matching customer offers.</p>';
  } catch(error) {
    if (root.isConnected && version===offerQueueVersion && scope===offerScope()) root.textContent=error.message;
  }
}

function mountCustomerOffers() {
  const root=document.getElementById('offer-results'), form=document.getElementById('offer-search');
  form.addEventListener('submit',event=>{
    event.preventDefault();offerQueueSearch.query=form.elements.q.value.trim();loadOfferQueue(root);
  });
  loadOfferQueue(root);
}
function offerLines(offer) {
  return '<ul class="offer-lines">'+offer.lines.map(line=>{
    const card=line.printing, identity=[card.set_name,card.number && '#'+card.number,card.language,card.finish,card.variant].filter(Boolean);
    const grades={MT:'Mint',NM:'Near Mint',EX:'Excellent',GD:'Good',LP:'Light Played',PL:'Played',PO:'Poor'};
    return '<li><div><strong>'+esc(card.name)+'</strong><small>'+esc(identity.join(' · '))+'</small><span>'+
      esc((grades[card.condition] || card.condition)+' · '+line.quantity+(line.quantity===1?' copy':' copies'))+'</span></div><div>'+
      (line.unit_offer_cents != null?'<strong>'+esc(money(line.unit_offer_cents))+' / card</strong>':'')+
      (line.market_cents != null?'<small>Market '+esc(money(line.market_cents))+' · '+esc(line.market_source)+'</small>':'')+
      (line.detail?'<small>'+esc(line.detail)+'</small>':line.market_cents==null?
        '<small>'+esc(line.status==='pricing'?'Checking API prices':customerOfferStatuses[line.status] || pretty(line.status))+'</small>':'')+'</div></li>';
  }).join('')+'</ul>';
}

function offerPickupForm(offer, recovery) {
  const trade=offer.method==='store_credit', id=esc(offer.offer_id);
  if (recovery) return '<p>A payment request is awaiting confirmation. Retrieve the original result before taking another payment.</p>'+
    offerButton('Retrieve deal result','recover',offer.offer_id,'primary');
  if (offer.status!=='ready') return '';
  if (trade && !manager()) return '<p>A manager or owner can approve this trade and issue store credit.</p>';
  return '<form class="offer-pickup" data-offer-approve="'+id+'"><h3>Approve at the counter</h3>'+
    input('location','Receive into',{value:'Main store',required:true,attrs:'maxlength="200"'})+
    (trade?'':paymentDrawerField(undefined,{required:true}))+
    '<label class="credit-check"><input type="checkbox" name="matched" required> I checked every printing, quantity and condition against the cards in hand.'+
    (trade?' The customer accepts the store credit amount.':' I paid the customer the agreed cash amount.')+'</label>'+
    '<button type="submit" class="btn primary">'+(trade?'Issue store credit':'Record cash buyout')+' · '+money(offer.total_cents)+'</button></form>';
}

function showCustomerOffer(offer) {
  const recovery=offerRecovery(offer.offer_id), id=esc(offer.offer_id);
  const available=!['declined','settled'].includes(offer.status);
  const decline=available&&!recovery?'<details class="offer-decline"><summary>Decline this offer</summary>'+
    '<form data-offer-decline="'+id+'">'+input('reason','Reason for declining',{required:true,attrs:'maxlength="250"',placeholder:'e.g. Card condition differed at inspection'})+
    '<p>For cards in a different condition, decline this offer and use Price a buy-in to price the inspected cards.</p>'+
    '<button type="submit" class="btn secondary">Confirm decline</button></form></details>':'';
  openDialog(offer.offer_id,'<div class="dialog-body" data-offer-detail="'+id+'">'+
    details([['Customer',offer.name],['Email',offer.email],['Offer',customerOfferStatuses[offer.status]],['Submitted',dateFmt(offer.created_at,true)],
      ['Payment',offer.method==='store_credit'?'Store credit':'Cash'],['Conditional total',money(offer.total_cents)]])+
    (offerEmailStatus(offer)?'<p>'+esc(offerEmailStatus(offer))+'</p>':'')+
    (offer.detail?'<p>'+esc(offer.detail)+'</p>':'')+'<h3>Submitted cards</h3>'+offerLines(offer)+
    (offer.deal?.lot_id?btn('Open received lot','lot-view','box','secondary','data-lot="'+esc(offer.deal.lot_id)+'"'):'')+
    (offer.deal?.credit_id && manager()?creditButton('View issued store credit','detail',offer.deal.credit_id,'secondary'):'')+
    offerPickupForm(offer,recovery)+
    (offer.status==='needs_review'?offerButton('Retry price checks','retry',offer.offer_id):'')+decline+
    '<p class="offer-feedback" role="alert"></p></div><footer class="dialog-foot">'+btn('Close','close')+'</footer>',{size:'large'});
  const section=dialog.querySelector('[data-offer-detail]');
  section.querySelector('[data-offer-approve]')?.addEventListener('submit',event=>{
    event.preventDefault();
    approveCustomerOffer(offer,section,event.currentTarget);
  });
  section.querySelector('[data-offer-decline]')?.addEventListener('submit',event=>{
    event.preventDefault();
    changeCustomerOffer(offer.offer_id,'decline',{reason:event.currentTarget.elements.reason.value.trim()},section);
  });
  section.querySelector('[data-offer-action="recover"]')?.addEventListener('click',()=>approveCustomerOffer(offer,section,null));
  section.querySelector('[data-offer-action="retry"]')?.addEventListener('click',()=>changeCustomerOffer(offer.offer_id,'retry',{},section));
}

async function openCustomerOffer(id) {
  const version=++offerDetailVersion, scope=offerScope();
  openDialog('Customer offer','<div class="dialog-body" data-loading-offer><p>Opening offer…</p></div>');
  const loading=dialog.querySelector('[data-loading-offer]');
  try {
    const offer=await call('/api/customer-offers/'+encodeURIComponent(id));
    if (version===offerDetailVersion && scope===offerScope() && loading.isConnected && dialog.open) showCustomerOffer(offer);
  } catch(error) {if (loading.isConnected && scope===offerScope()) loading.textContent=error.message;}
}

function offerBusy(section,busy) {
  section.dataset.busy=busy?'true':'';
  section.querySelectorAll('input,button').forEach(node=>{node.disabled=busy;});
}
function refreshOfferList() {
  const root=document.getElementById('offer-results');
  if (root && view==='customer-offers') loadOfferQueue(root);
}
async function changeCustomerOffer(id,action,body,section) {
  if (section.dataset.busy) return;
  const scope=offerScope();
  const feedback=section.querySelector('.offer-feedback');
  offerBusy(section,true);
  try {
    const operation='offer-'+scope+'-'+action+'-'+id;
    await call('/api/customer-offers/'+encodeURIComponent(id)+'/'+action,body,tokenFor(operation,body));
    attempts.delete(operation);
    if (scope!==offerScope()) return;
    refreshOfferList();
    if (section.isConnected && dialog.open) await openCustomerOffer(id);
  } catch(error) {if (scope===offerScope()) feedback.textContent=error.message;}
  finally {offerBusy(section,false);}
}

async function approveCustomerOffer(offer,section,form) {
  if (section.dataset.busy) return;
  const id=offer.offer_id, scope=offerScope(), storageKey=offerRecoveryKey(id,scope);
  const previous=offerRecovery(id,scope), feedback=section.querySelector('.offer-feedback');
  let attempt=previous;
  if (!previous && (!form?.elements.matched.checked || !form.elements.location.value.trim())) {
    feedback.textContent='Confirm the condition and enter the receiving location.';return;
  }
  offerBusy(section,true);
  try {
    if (!attempt) {
      const body={confirm_condition:true, location:form.elements.location.value.trim()};
      const key=newActionToken();
      if (offer.method==='store_credit') {
        const pair=await newCreditKey();
        if (!section.isConnected || !dialog.open || scope!==offerScope()) return;
        body.commitment=pair.commitment;
        keepBearer(customerOfferVouchers,storageKey,pair.code);
      } else body.shift_id=form.elements.shift_id.value;
      attempt={key,body};
      try {sessionStorage.setItem(storageKey,JSON.stringify(attempt));}
      catch {customerOfferVouchers.delete(storageKey);throw Error('Free browser storage before recording the payment.');}
    }
    const result=await call('/api/customer-offers/'+encodeURIComponent(id)+'/approve',attempt.body,attempt.key);
    sessionStorage.removeItem(storageKey);
    const code=currentBearer(customerOfferVouchers,storageKey);
    customerOfferVouchers.delete(storageKey);
    if (scope!==offerScope()) return;
    refreshOfferList();
    if (section.isConnected && dialog.open) {
      const deal=result.deal;
      if (result.credit) await creditSlip(result.credit,code);
      else openDialog('Customer offer completed','<div class="dialog-body">'+details([['Offer reference',id],
        ['Cash recorded',money(deal.amount_cents)],['Stock lot',deal.lot_id]])+'</div><footer class="dialog-foot">'+
        btn('Open received lot','lot-view','box','secondary','data-lot="'+esc(deal.lot_id)+'"')+btn('Done','close','','primary')+'</footer>');
    }
    await refresh();
  } catch(error) {
    if (error.status>=400 && error.status<500 && !(previous && [401,403].includes(error.status))) {
      sessionStorage.removeItem(storageKey);customerOfferVouchers.delete(storageKey);
    }
    if (section.isConnected && dialog.open && scope===offerScope()) {
      if (offerRecovery(id,scope)) {
        showCustomerOffer(offer);
        dialog.querySelector('.offer-feedback').textContent=error.message+' Retrieve the original deal result.';
      } else if (error.status===409) {
        refreshOfferList();
        await openCustomerOffer(id);
        const current=dialog.querySelector('[data-offer-detail]');
        if (current?.dataset.offerDetail===id) current.querySelector('.offer-feedback').textContent=error.message;
      } else feedback.textContent=error.message;
    }
  } finally {offerBusy(section,false);}
}

document.addEventListener('click', event=>{
  const button=event.target.closest?.('[data-offer-action="open"]');
  if (button && view==='customer-offers') openCustomerOffer(button.dataset.offerId);
});
