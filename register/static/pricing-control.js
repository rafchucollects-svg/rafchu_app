'use strict';

const coverageNames = {unmapped:'Needs a product match',variant:'Check physical variant',awaiting:'Awaiting an applied quote',
  stale:'Market observation expired',following:'Current market price',fixed:'Fixed asking price'};
function pricingControlPanel() {
  return section('Inventory pricing','<div class="panel-tools">'+btn('Price coverage','pricing-coverage','chart')+
    (manager()?btn('Review flagged prices','pricing-reviews','audit'):'')+'</div>');
}
async function pricingRuleForm(copy) {
  const {card,rule}=await call('/api/pricing/rules/'+encodeURIComponent(copy));
  openDialog('Pricing rule','<form data-pricing-rule><div class="dialog-body"><p>'+esc(card.name)+' · '+money(card.price_cents)+
    '</p><div class="form-grid">'+input('mode','Market pricing',{list:[['follow','Follow the market'],['fixed','Keep a fixed price']],value:rule.mode})+
    (card.kind==='raw'?input('market_source','Price benchmark',{list:[['default','Cardmarket daily guide'],
      ['cardmarket_listings','Lowest matching Cardmarket listing']],value:rule.market_source||'default'}):'')+
    input('floor','Flag prices below (€)',{...eur,required:false,value:rule.floor_cents==null?'':(rule.floor_cents/100).toFixed(2)})+
    input('change','Flag changes larger than (%)',{type:'number',value:rule.max_change_bps==null?'':(rule.max_change_bps/100).toFixed(2),attrs:'min="0.01" step="0.01" max="1000"'})+
    input('reason','Reason',{...required,wide:true})+'</div><p>Flagged quotes wait for a manager. Leave both limits blank to follow eligible quotes automatically.</p>'+
    '<div class="form-error" hidden role="alert"></div></div><footer class="dialog-foot">'+btn('Cancel','close')+
    '<button type="submit" class="btn primary">Save pricing rule</button></footer></form>');
  const f=dialog.querySelector('[data-pricing-rule]'), key=newActionToken();
  const toggle=()=>{for(const name of ['floor','change','market_source'])if(f.elements[name])f.elements[name].disabled=f.elements.mode.value==='fixed';};
  f.elements.mode.addEventListener('change',toggle);toggle();
  f.addEventListener('submit',async event=>{
    event.preventDefault();const submit=f.querySelector('[type=submit]');if(submit.disabled)return;submit.disabled=true;
    try {
      const follow=f.elements.mode.value==='follow';
      await call('/api/actions/set_pricing_rule',{card_id:copy,revision:rule.revision,mode:f.elements.mode.value,
        market_source:f.elements.market_source?.value||'default',
        floor_cents:follow && f.elements.floor.value!==''?toCents(f.elements.floor.value):null,
        max_change_bps:follow && f.elements.change.value!==''?toCents(f.elements.change.value):null,
        reason:f.elements.reason.value},key);
      if(f.isConnected)dialog.close();toast('Pricing rule saved.');
    } catch(error){formError(f,error.message);} finally{submit.disabled=false;}
  });
}
function pricingCoverage() {
  openDialog('Price coverage','<div class="dialog-body"><form data-coverage-search><div class="form-grid">'+
    input('q','Find card, set or inventory ID')+input('category','Price status',{list:[['','All statuses'],...Object.entries(coverageNames)]})+
    '</div><button class="btn secondary" type="submit">Filter</button></form><div id="coverage-output" aria-live="polite"></div></div>',{size:'large'});
  const f=dialog.querySelector('[data-coverage-search]'), out=dialog.querySelector('#coverage-output');
  let seq=0, saved=[];
  async function load(offset=0) {
    const request=++seq,args=new URLSearchParams({q:f.elements.q.value,category:f.elements.category.value,offset});
    try {
      const data=await call('/api/pricing/coverage?'+args);
      if(!out.isConnected||request!==seq)return;
      saved=offset?[...saved,...data.items]:data.items;
      out.innerHTML=details(Object.entries(data.counts).map(([k,v])=>[coverageNames[k],v]))+
        (saved.length?saved.map(item=>`<button type="button" class="list-row" data-detail="${esc(item.id)}"><span class="row-main"><strong>${esc(item.name)}</strong><small>${esc(item.id)} · ${esc(item.location)} · ${esc(coverageNames[item.coverage])}</small></span>${money(item.price_cents)}</button>`).join(''):'<p>No matching copies.</p>')+
        (data.next_offset!=null?'<button type="button" class="small-btn" data-coverage-more>Load more copies</button>':'');
      out.querySelector('[data-coverage-more]')?.addEventListener('click',()=>load(data.next_offset));
    } catch(error){if(out.isConnected && seq===request)out.textContent=error.message;}
  }
  f.addEventListener('submit',e=>{e.preventDefault();load();});load();
}
async function pricingReviewList(before='',older=[]) {
  const batch=await call('/api/pricing/reviews'+(before?'?before='+encodeURIComponent(before):''));
  const items=[...older,...batch.reviews];
  openDialog('Flagged market prices','<div class="dialog-body">'+(items.length?items.map((item,i)=>
    `<button type="button" data-quote-index="${i}" class="list-row"><span class="row-main"><strong>${esc(item.name)}</strong><small>${esc(item.reasons.join(' · '))} · ${esc(item.unit_id)}</small></span><span>${money(item.current_cents)} → ${money(item.quote.price_cents)}</span></button>`).join(''):'<p>No quotes awaiting review.</p>')+
    (batch.before?'<button type="button" data-quotes-more class="small-btn">Load more quotes</button>':'')+'</div>',{size:'large'});
  dialog.querySelector('[data-quotes-more]')?.addEventListener('click',()=>pricingReviewList(batch.before,items).catch(e=>toast(e.message)));
  dialog.querySelectorAll('[data-quote-index]').forEach(b=>b.addEventListener('click',()=>priceDecision(items[Number(b.dataset.quoteIndex)])));
}
function priceDecision(item) {
  openDialog('Review market price','<form data-quote-decision><div class="dialog-body">'+details([
    ['Copy',item.name+' · '+item.unit_id],['Current asking price',money(item.current_cents)],['Proposed price',money(item.quote.price_cents)],
    ['Source',pretty(item.quote.source)],['Observed',dateFmt(item.quote.as_of,true)],['Flagged because',item.reasons.join(' · ')],
  ])+btn('View pricing evidence','evidence','audit','small-btn',`data-ref="${esc(item.quote.reference)}"`)+
    input('decision','Decision',{list:[['dismiss','Keep current price'],...(item.current?[['apply','Apply this quote once']]:[])]})+
    input('reason','Reason',{...required})+'<div class="form-error" role="alert" hidden></div></div><footer class="dialog-foot">'+
    btn('Back','pricing-reviews')+'<button type="submit" class="btn primary">Record decision</button></footer></form>');
  const f=dialog.querySelector('[data-quote-decision]'),key=newActionToken();
  f.addEventListener('submit',async event=>{
    event.preventDefault();const b=f.querySelector('[type=submit]');if(b.disabled)return;b.disabled=true;
    try {await call('/api/actions/review_market_price',{review_id:item.review_id,decision:f.elements.decision.value,reason:f.elements.reason.value},key);
      if(f.isConnected)await pricingReviewList();toast('Pricing decision recorded.');
    }catch(error){formError(f,error.message);}finally{b.disabled=false;}
  });
}
document.addEventListener('click',async event=>{
  const b=event.target.closest?.('[data-act]');if(!b)return;
  try{
    if(b.dataset.act==='pricing-rule')await pricingRuleForm(b.dataset.copy);
    if(b.dataset.act==='pricing-coverage')pricingCoverage();
    if(b.dataset.act==='pricing-reviews')await pricingReviewList();
  }catch(error){toast(error.message);}
});
