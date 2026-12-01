'use strict';

function checkerTrade(d) {
  return d.trade || {outgoing:[],cash_direction:'none',cash_amount:''};
}

function checkerTradeForm(ui) {
  const trade=checkerTrade(ui.draft);
  return '<section class="pc-trade-fields" data-trade '+(ui.draft.method==='trade'?'':'hidden')+'><h3>Cards the shop gives</h3>'+
    input('trade_query','Find a physical copy',{value:ui.tradeQuery || '',placeholder:'Name or inventory ID',attrs:'maxlength="160" autocomplete="off"'})+
    checkerButton('trade-search','Search stock')+'<div data-trade-results>'+checkerTradeResults(ui)+'</div>'+
    '<ul data-trade-items>'+checkerTradeItems(trade)+'</ul>'+
    input('cash_direction','Cash difference',{list:[['none','No cash'],['paid','Shop pays customer'],['received','Customer pays shop']],value:trade.cash_direction})+
    '<div data-trade-cash '+(trade.cash_direction==='none'?'hidden':'')+'>'+input('cash_amount','Cash amount (€)',{value:trade.cash_amount,attrs:'inputmode="decimal" maxlength="16"'})+'</div></section>';
}

function checkerTradeItems(trade) {
  return trade.outgoing.map(c=>'<li data-outgoing="'+esc(c.card_id)+'"><strong>'+esc(c.name)+'</strong><small>'+esc(c.card_id)+' · Shelf '+esc(money(c.expected_price_cents))+'</small>'+
    input('agreed_value','Agreed value (€)',{value:c.agreed_value,attrs:'inputmode="decimal" maxlength="16"'})+
    checkerButton('trade-remove','Remove copy')+'</li>').join('');
}

function checkerTradeResults(ui) {
  const result=ui.tradeResult;
  if(!result) return '';
  if(result.message) return '<p role="status">'+esc(result.message)+'</p>';
  const selected=new Set(checkerTrade(ui.draft).outgoing.map(c=>c.card_id));
  const rows=result.cards.filter(c=>!selected.has(c.id)).map(c=>'<li><strong>'+esc(c.name)+'</strong><small>'+esc(
    [c.set_name,c.number,c.finish,c.condition,c.grading_company,c.grade,c.location,c.id].filter(Boolean).join(' · '))+'</small>'+
    checkerButton('trade-add','Add copy · '+money(c.price_cents),'small-btn','data-stock="'+esc(c.id)+'"')+'</li>').join('');
  return (rows?'<ul>'+rows+'</ul>':'<p role="status">No eligible copies on this page.</p>')+
    (result.pages>1?'<div>'+checkerButton('trade-prev','Previous','small-btn',result.page===1?'disabled':'')+' '+esc(result.page)+' / '+esc(result.pages)+' '+
      checkerButton('trade-next','Next','small-btn',result.page>=result.pages?'disabled':'')+'</div>':'');
}

async function checkerTradeSearch(ui,page=1) {
  const query=(ui.tradeQuery || '').trim(), token=ui.tradeSearchToken=(ui.tradeSearchToken || 0)+1;
  ui.tradeResult={message:'Searching available stock…'};
  const paint=()=>{const el=ui.root?.querySelector('[data-trade-results]');if(el) el.innerHTML=checkerTradeResults(ui);};
  paint();
  try {
    const result=await call('/api/inventory?'+new URLSearchParams({q:query,status:'in_stock',sort:'name',page:String(page)}));
    if(!checkerActive(ui) || ui.tradeSearchToken!==token || ui.draft.method!=='trade') return;
    const cards=result.cards.filter(c=>c.status==='in_stock' && c.stock_class!=='consigned' && ['raw','graded'].includes(c.kind) &&
      Number.isSafeInteger(c.scan_stock_event) && c.scan_stock_event>0 && Number.isSafeInteger(c.price_cents) && c.price_cents>=0);
    ui.tradeResult={cards,page:result.page,pages:result.pages};
  } catch(err) {
    if(!checkerActive(ui) || ui.tradeSearchToken!==token) return;
    ui.tradeResult={message:err.message};
  }
  paint();
}

function checkerTradeClick(ui,button,action) {
  if(ui.draft.method!=='trade') return;
  if(action==='trade-search') return checkerTradeSearch(ui);
  if(action==='trade-prev' || action==='trade-next') return checkerTradeSearch(ui,ui.tradeResult.page+(action==='trade-next'?1:-1));
  const trade=ui.draft.trade ||= checkerTrade(ui.draft);
  if(action==='trade-add') {
    const card=ui.tradeResult?.cards?.find(c=>c.id===button.dataset.stock);
    if(!card || trade.outgoing.some(c=>c.card_id===card.id)) return;
    if(trade.outgoing.length>=100){ui.feedback='A trade can include up to 100 outgoing copies.';checkerPaintTotals(ui);return;}
    trade.outgoing.push({card_id:card.id,name:card.name,expected_price_cents:card.price_cents,expected_stock_event:card.scan_stock_event,
      agreed_value:(card.price_cents/100).toFixed(2)});
  } else if(action==='trade-remove') {
    const id=button.closest('[data-outgoing]')?.dataset.outgoing;
    trade.outgoing=trade.outgoing.filter(c=>c.card_id!==id);
  } else return;
  ui.feedback='';checkerSave(ui);
  ui.root.querySelector('[data-trade-items]').innerHTML=checkerTradeItems(trade);
  ui.root.querySelector('[data-trade-results]').innerHTML=checkerTradeResults(ui);
  checkerPaintTotals(ui);
}

function checkerTradeChange(ui,field) {
  if(field.name==='trade_query') {
    ui.tradeQuery=field.value;ui.tradeSearchToken=(ui.tradeSearchToken || 0)+1;ui.tradeResult=null;
    ui.root.querySelector('[data-trade-results]').innerHTML='';return;
  }
  if(field.name==='negotiated_total') ui.draft.negotiated_total=field.value;
  else {
    const trade=ui.draft.trade ||= checkerTrade(ui.draft);
    if(field.name==='agreed_value') {
      const id=field.closest('[data-outgoing]')?.dataset.outgoing;
      const row=trade.outgoing.find(c=>c.card_id===id);
      if(!row) return;
      row.agreed_value=field.value;
    } else {
      trade[field.name]=field.value;
      ui.root.querySelector('[data-trade-cash]').hidden=trade.cash_direction==='none';
    }
  }
  ui.feedback='';checkerSave(ui);checkerPaintTotals(ui);
}

function checkerDealTerms(d) {
  function amount(raw,label) {
    let cents;
    try {cents=toCents(raw);} catch {}
    if(!Number.isSafeInteger(cents) || cents<=0) throw Error('Enter a positive euro amount for '+label+'.');
    return cents;
  }
  const terms={};
  if(d.negotiated_total?.trim()) terms.negotiated_total_cents=amount(d.negotiated_total,'the agreed incoming total');
  if(d.method==='trade') {
    const t=checkerTrade(d);
    if(!t.outgoing.length) throw Error('Choose at least one physical copy the shop gives.');
    const outgoing=t.outgoing.map(c=>({card_id:c.card_id,expected_price_cents:c.expected_price_cents,
      expected_stock_event:c.expected_stock_event,agreed_value_cents:amount(c.agreed_value,c.name)}));
    terms.trade={outgoing,cash_direction:t.cash_direction,cash_cents:t.cash_direction==='none'?0:amount(t.cash_amount,'the cash difference')};
  }
  return terms;
}

function checkerPreviewCurrent(ui) {
  if(!ui.dealPreview) return false;
  try {return JSON.stringify(checkerSettlement(ui))===ui.dealPreview.signature;}
  catch {return false;}
}

function checkerPreviewHTML(ui) {
  const p=ui.dealPreview.data,trade=ui.draft.method==='trade';
  function entry(name,caption,value) {return '<li><span><strong>'+esc(name)+'</strong><small>'+esc(caption)+'</small></span><b>'+esc(money(value))+'</b></li>';}
  function copyCosts(prices) {
    const counts=new Map();for(const n of prices) counts.set(n,(counts.get(n) || 0)+1);
    return [...counts].map(([n,count])=>count+' × '+money(n)).join(' + ');
  }
  const incoming=p.incoming.map(c=>entry(c.name,copyCosts(c.copy_costs_cents),c.allocated_cents)).join('');
  const outgoing=p.outgoing.map(c=>entry(c.name,c.card_id+' · Agreed '+money(c.agreed_value_cents),c.allocated_cents)).join('');
  const cash=p.cash_direction==='paid'?'Cash the shop pays':p.cash_direction==='received'?'Cash the customer pays':'Cash difference';
  return '<h3>Final deal preview</h3><dl class="pc-summary-values"><div><dt>Suggested total</dt><dd>'+esc(money(p.suggested_total_cents))+'</dd></div>'+
    '<div><dt>Incoming acquisition cost</dt><dd>'+esc(money(p.acquisition_cents))+'</dd></div>'+
    (trade?'<div><dt>Outgoing sale total</dt><dd>'+esc(money(p.sale_cents))+'</dd></div><div><dt>'+cash+'</dt><dd>'+esc(money(p.cash_cents))+'</dd></div>':
      '<div><dt>'+esc(checkerPayments[ui.draft.method])+'</dt><dd>'+esc(money(p.acquisition_cents))+'</dd></div>')+'</dl>'+
    '<h4>Incoming cost allocation</h4><ul>'+incoming+'</ul>'+(trade?'<h4>Outgoing sale allocation</h4><ul>'+outgoing+'</ul>':'');
}

async function checkerReviewDeal(ui) {
  if(ui.draft.pending) return checkerSettle(ui);
  if(checkerLocked(ui) || ui.previewBusy || ui.sync?.conflict) return;
  if(checkerPreviewCurrent(ui)) return checkerSettle(ui,ui.dealPreview);
  ui.dealPreview=null;
  try {
    const body=checkerSettlement(ui),signature=JSON.stringify(body);
    ui.feedback='';ui.previewBusy=true;checkerPaintTotals(ui);
    const data=await call('/api/price-checker/preview',body);
    if(!checkerActive(ui) || checkerLocked(ui) || ui.sync?.conflict) return;
    if(!data?.preview_id) throw Error('The register could not verify the deal preview.');
    if(JSON.stringify(checkerSettlement(ui))!==signature) throw Error('The deal changed. Review the updated terms.');
    ui.dealPreview={data,signature};
  } catch(err) {ui.feedback=err.message;}
  finally {ui.previewBusy=false;checkerPaintTotals(ui);}
}
