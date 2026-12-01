'use strict';

const creditIssuing=new Map(), creditAtTill=new WeakMap();
const creditReplacements=new Map();
const creditInFlight=new Set();
let creditPage={scope:'',query:'',rows:[],before:null},creditRequest=0;
let creditPrintSession=null;
function creditScope() {return (state.demo?'demo:':'store:')+(state.user?.id || '');}
function creditSession() {return typeof session==='object'?session?.csrf || '':'';}
function keepBearer(map,key,code) {map.set(key,{code,session:creditSession()});}
function currentBearer(map,key) {
  const entry=map.get(key);
  if(entry?.session===creditSession()) return entry?.code;
  map.delete(key);
  return undefined;
}
function creditButton(title,action,id='',cls='small-btn') {
  return '<button type="button" class="btn '+cls+'" data-credit="'+action+'" data-id="'+esc(id)+'">'+esc(title)+'</button>';
}
function creditFeedback(text) {
  const slot=document.getElementById('credit-feedback');
  if(slot) slot.textContent=text; else toast(text);
}
function creditForm(title,id,body,submit,data='') {
  openDialog(title,'<form id="'+id+'" '+data+'><div class="dialog-body">'+body+
    '<p id="credit-feedback" role="alert"></p></div><footer class="dialog-foot">'+btn('Cancel','close')+
    '<button class="btn primary" type="submit">'+esc(submit)+'</button></footer></form>');
}
function creditView() {
  if(creditPage.scope!==creditScope()) creditPage={scope:creditScope(),query:'',rows:[],before:null};
  const retry=creditReplacement()?'<p class="till-pickup">A voucher replacement is awaiting confirmation. '+
    creditButton('Retrieve replacement','resume-replace')+'</p>':'';
  return heading('Store credit','Trade-ins, redemptions and the outstanding customer balance.',
    creditButton('Receive a trade-in','intake','','primary'))+retry+
    section('Credit ledger','<form class="pickup-toolbar" id="credit-search">'+input('query','Trade reference or voucher ID',
      {value:creditPage.query,attrs:'maxlength="128"'})+'<button class="btn secondary">Search</button>'+
      '<a class="btn small-btn" href="/api/credits.csv" download>Export liability CSV</a></form>'+
      '<div id="credit-results" class="credit-results" aria-live="polite"></div>');
}
async function loadCredits(append=false) {
  const seq=++creditRequest,scope=creditScope(),params=new URLSearchParams({q:creditPage.query});
  if(append && creditPage.before) params.set('before',creditPage.before);
  const answer=await call('/api/credits?'+params);
  if(seq!==creditRequest || scope!==creditScope() || view!=='credits') return;
  creditPage.rows=append?[...creditPage.rows,...answer.credits]:answer.credits;
  creditPage.before=answer.before;
  const rows=creditPage.rows.map(c=>'<button type="button" class="till-receipt-row" data-credit="detail" data-id="'+esc(c.id)+'"><span><strong>'+
    esc(c.reference)+'</strong><small>'+esc(c.id)+' · '+esc(dateFmt(c.created_at,true))+'</small></span><strong>'+money(c.balance_cents)+'</strong></button>').join('');
  const slot=document.getElementById('credit-results');
  if(slot) slot.innerHTML=details([['Outstanding store credit',money(answer.totals.outstanding_cents)]])+
    (rows || '<p>No matching trade-ins.</p>')+(answer.before?creditButton('Older trade-ins','older'):'');
}
function mountCredits() {loadCredits().catch(err=>{if(view==='credits') toast(err.message);});}
function creditDetail(account) {
  const names={'credit.issue':'Issued','credit.replace':'Voucher replaced','credit.redeem':'Redeemed','credit.restore':'Returned to voucher'};
  const moves=account.history.map(entry=>'<tr><td>'+esc(dateFmt(entry.created_at,true))+'<small class="sub">'+esc(entry.actor_name)+'</small></td><td>'+
    esc(names[entry.kind])+'<small class="sub">'+esc(entry.reference || '')+'</small></td><td>'+money(entry.delta_cents)+'</td></tr>').join('');
  openDialog('Trade-in '+account.reference,'<div class="dialog-body">'+details([['Voucher ID',account.id],['Stock lot',account.lot_id],
    ['Issued',money(account.issued_cents)],['Balance',money(account.balance_cents)]])+
    '<h3>Latest credit entries</h3>'+lotTable(['Posted','Entry','Balance change'],moves)+'</div><footer class="dialog-foot">'+
    creditButton('Replace printed voucher','replace',account.id,'secondary')+'</footer>');
}
function creditReplaceForm(account) {
  creditForm('Replace printed voucher','credit-replace','<p>'+esc(account.reference)+' · '+money(account.balance_cents)+'</p>'+
    input('reason','Reason for replacement',{...required,wide:true,attrs:'maxlength="500"'})+
    '<label class="credit-check"><input type="checkbox" name="invalidate" required> I have verified this replacement. The old printed code will stop working.</label>',
    'Replace voucher','data-id="'+esc(account.id)+'" data-revision="'+esc(account.revision)+'"');
}
function creditReplacement(scope=creditScope()) {
  if(!creditReplacements.has(scope)) {
    let saved;
    try {saved=JSON.parse(sessionStorage.getItem('rafchu-register:credit-replace:'+scope));} catch {}
    creditReplacements.set(scope,saved?.key && saved?.body ? saved : null);
  }
  return creditReplacements.get(scope);
}
function saveReplacement(prior,scope) {
  creditReplacements.set(scope,prior);
  try {
    const key='rafchu-register:credit-replace:'+scope;
    if(prior) sessionStorage.setItem(key,JSON.stringify(prior)); else sessionStorage.removeItem(key);
  } catch {}
}
async function replaceCredit(body) {
  const key='replacement:'+creditScope();
  if(creditInFlight.has(key)) throw Error('The voucher replacement is still posting.');
  creditInFlight.add(key);
  try {return await postReplacement(body);} finally {creditInFlight.delete(key);}
}
async function postReplacement(body) {
  const scope=creditScope();
  let request=creditReplacement(scope);
  const uncertain=Boolean(request);
  if(!request) {
    if(!body?.invalidate_previous) throw Error('Confirm the old printed voucher will stop working.');
    const pair=await newCreditKey();
    if(scope!==creditScope()) return;
    request={key:newActionToken(),body:{...body,commitment:pair.commitment}};
    keepBearer(creditIssuing,scope+request.key,pair.code);
    saveReplacement(request,scope);
  }
  const index=scope+request.key;
  let result;
  try {result=await call('/api/actions/replace_credit',request.body,request.key);}
  catch(err) {
    if(err.status>=400 && err.status<500 && !(uncertain && [401,403].includes(err.status))) {
      creditIssuing.delete(index);saveReplacement(null,scope);
    }
    throw err;
  }
  const code=currentBearer(creditIssuing,index);
  creditIssuing.delete(index);saveReplacement(null,scope);
  if(scope!==creditScope()) return;
  await creditSlip(result.credit,code);
  if(view==='credits') mountCredits();
}
async function newCreditKey() {
  const random=crypto.getRandomValues(new Uint8Array(24));
  const hex=bytes=>Array.from(bytes,n=>n.toString(16).padStart(2,'0')).join('');
  const code='KC1-'+hex(random).toUpperCase();
  const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(code));
  return {code,commitment:hex(new Uint8Array(bytes))};
}
function creditMatrix(modules) {
  const size=modules.length+8;
  const path=modules.flatMap((row,y)=>Array.from(row,(dark,x)=>dark==='1'?'M'+(x+4)+' '+(y+4)+'h1v1h-1z':'').join('')).join('');
  return '<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Voucher redemption QR code" viewBox="0 0 '+size+' '+size+'" shape-rendering="crispEdges">'+
    '<rect width="100%" height="100%" fill="white"/><path fill="#111" d="'+path+'"/></svg>';
}
async function creditSlip(account,code) {
  if(!code) {
    openDialog('Trade-in credit was issued','<div class="dialog-body"><p>'+esc(account.reference)+' · '+money(account.balance_cents)+'</p>'+
      '<p>The original print screen closed. Replace the voucher to print a new code for this balance.</p></div><footer class="dialog-foot">'+
      creditButton('Review replacement','replace',account.id,'primary')+'</footer>');
    return;
  }
  const scope=creditScope(),auth=creditSession();
  const sheet='<article class="credit-slip"><h2>Rafchu Register</h2><h3>Trade-in store credit</h3>'+
    '<p>'+esc(account.reference)+' · '+esc(account.id)+'</p><p><strong>Balance when this code was issued · '+money(account.balance_cents)+'</strong></p>'+
    '<div data-credit-qr></div><code>'+esc(code)+'</code><p>Present this voucher at the till. Keep the redemption code private.</p>'+
    (state.demo?'<strong>Demo voucher</strong>':'')+'</article>';
  openDialog('Print the customer voucher','<div class="dialog-body">'+sheet+
    '<p data-credit-print-note role="status">Preparing the scannable code…</p></div><footer class="dialog-foot">'+
    creditButton('Print voucher','print','','primary')+btn('Done','close')+'</footer>',{size:'small'});
  creditPrintSession={scope,auth};
  const target=dialog.querySelector('[data-credit-qr]'),note=dialog.querySelector('[data-credit-print-note]');
  try {
    const result=await call('/api/credits/print-code',{voucher_code:code});
    if(scope!==creditScope() || auth!==creditSession() || !dialog.open || !target.isConnected) return;
    target.innerHTML=creditMatrix(result.modules);
    note.textContent='Print another copy from this screen if the printer jams. Closing it clears the code.';
  } catch(err) {
    if(scope!==creditScope() || !target.isConnected) return;
    if(err.status===404) {
      target.closest('.credit-slip').remove();
      dialog.querySelector('[data-credit="print"]')?.remove();
      note.textContent='This voucher has been replaced. Use the most recent customer copy.';
    } else {
      note.textContent='The QR could not be generated. The printed text code also works at the till.';
    }
  }
}
function pendingTradeScreen(flow) {
  const prior=flow.draft.tradePending;
  openDialog('Confirm pending trade-in','<div class="dialog-body"><p>'+esc(prior.body.lot.reference)+' · '+
    money(prior.body.lot.total_cost_cents)+'</p><p>Retrieve the original result before putting these copies away.</p><p id="credit-feedback" role="alert"></p></div>'+
    '<footer class="dialog-foot">'+creditButton('Retrieve trade-in','resume-intake','','primary')+'</footer>');
}
async function postTrade(flow,lot,confirmed) {
  const key=flow.key+flow.draft.token;
  if(creditInFlight.has(key)) throw Error('The trade-in is still posting.');
  creditInFlight.add(key);
  try {return await postTradeOnce(flow,lot,confirmed);} finally {creditInFlight.delete(key);}
}
async function postTradeOnce(flow,lot,confirmed) {
  const draft=flow.draft,scope=creditScope();
  const uncertain=Boolean(draft.tradePending);
  if(!manager()) throw Error('A manager must issue trade-in credit.');
  if(!draft.tradePending) {
    if(!confirmed) throw Error('Confirm the inventory cost and store-credit amount.');
    if(lot.total_cost_cents<1) throw Error('The agreed trade-in cost must be greater than zero.');
    const pair=await newCreditKey();
    if(scope!==creditScope() || flow!==receiptDraft()) return;
    draft.tradePending={key:draft.token,body:{lot:{...lot,supplier:'Counter trade-in'},commitment:pair.commitment,confirm:true}};
    keepBearer(creditIssuing,flow.key+draft.token,pair.code);
    saveLotDraft();
  }
  const request=draft.tradePending,index=flow.key+request.key;
  let result;
  try { result=await call('/api/actions/receive_trade_in',request.body,request.key); }
  catch(err) {
    if(err.status>=400 && err.status<500 && !(uncertain && [401,403].includes(err.status))) {
      delete draft.tradePending; creditIssuing.delete(index);
      if(scope===creditScope() && flow===receiptDraft()) saveLotDraft();
    } else if(scope===creditScope()) pendingTradeScreen(flow);
    throw err;
  }
  const code=currentBearer(creditIssuing,index);
  creditIssuing.delete(index);
  clearLotDraft(flow);
  if(scope!==creditScope()) return;
  await creditSlip(result.credit,code);
  try {await refresh();} catch { /* The issued result remains available on this screen. */ }
}
function creditAtCounterFields(draft) {
  return '<div class="credit-tender">'+creditButton(draft.creditId?'Scan voucher again':'Scan voucher','attach','','secondary')+
    (draft.creditId?'<small>'+esc(draft.creditRef)+' · last checked balance '+money(draft.creditBalance)+'</small>':'')+'</div>'+
    input('credit_amount','Store-credit portion (€)',{...eur,value:draft.credit_amount || ''})+
    input('credit_other','Payment method for remaining amount',{list:[['card','Payment card'],['cash','Cash'],['bank','Bank transfer'],['other','Other']],value:draft.credit_other || 'card'});
}
function creditTenderRows(draft,total) {
  if(!draft.creditId || !currentBearer(creditAtTill,draft)) throw Error('Scan the customer voucher before recording this sale.');
  const amount=toCents(draft.credit_amount);
  if(amount<1 || amount>total || amount>draft.creditBalance) throw Error('Enter a credit portion within the basket total and voucher balance.');
  const tenders=[{method:'store_credit',amount_cents:amount}];
  if(amount<total) tenders.push({method:draft.credit_other || 'card',amount_cents:total-amount});
  return tenders;
}
function forgetTillCredit(draft) {
  creditAtTill.delete(draft);
  for(const name of ['creditId','creditRef','creditBalance','credit_amount','credit_other']) delete draft[name];
}
async function postCreditCheckout(draft,uncertain) {
  const request=draft.pending;
  if(uncertain) {
    const previous=await call('/api/credits/checkout-status',{key:request.key});
    if(previous.committed) return {receipt:previous.receipt};
  }
  const code=currentBearer(creditAtTill,draft);
  if(!code) throw Error('The original checkout has no recorded receipt. Scan the same voucher to retry.');
  return await call('/api/actions/checkout',{...request.body,voucher_code:code},request.key);
}
function openCreditScan() {
  creditForm('Scan store credit','credit-attach',input('voucher','Customer voucher code',{...required,
    type:'password',attrs:'maxlength="64" autocomplete="off" autocapitalize="characters" spellcheck="false" autofocus',
    hint:'Scan the printed QR or type the code from the voucher.'}),'Check balance');
}
async function attachCredit(raw) {
  const draft=tillDraft(),scope=creditScope(),code=raw.trim().toUpperCase();
  const result=await call('/api/credits/balance',{voucher_code:code});
  if(scope!==creditScope() || view!=='checkout' || draft!==tillDraft()) return;
  if(!draft.lines.length) {
    dialog.close();
    tillMessage('Voucher balance '+money(result.balance_cents)+'. Scan an item before applying the voucher.');
    return;
  }
  if(draft.pending && draft.creditId!==result.id) throw Error('Scan the voucher reviewed for the pending sale.');
  keepBearer(creditAtTill,draft,code);
  if(!draft.pending) {
    draft.creditId=result.id;draft.creditRef=result.reference;draft.creditBalance=result.balance_cents;
    draft.credit_amount=(Math.min(tillTotal(draft),result.balance_cents)/100).toFixed(2);
  }
  saveTill(draft);dialog.close();render();tillMessage('Voucher balance '+money(result.balance_cents)+'.');
}
document.addEventListener('click',async event=>{
  const b=event.target.closest?.('[data-credit]');
  if(!b || b.disabled || !state.user) return;
  const scope=creditScope(), action=b.dataset.credit;
  b.disabled=true;
  try {
    if(action==='print') {
      if(!manager() || creditPrintSession?.scope!==scope || creditPrintSession?.auth!==creditSession()) {
        dialog.close();throw Error('The voucher print session has ended.');
      }
      window.print();return;
    }
    if(action==='attach') {openCreditScan();return;}
    if(!manager()) throw Error('A manager must review trade-in credit.');
    if(action==='intake') {
      const flow=receiptDraft();
      if(flow.draft.lines.length && !flow.draft.trade_credit)
        throw Error('Finish or discard the current supplier lot before starting a trade-in.');
      flow.draft.trade_credit=true;saveLotDraft();openLot();return;
    }
    if(action==='older') {await loadCredits(true);return;}
    if(action==='resume-intake') {await postTrade(receiptDraft());return;}
    if(action==='resume-replace') {await replaceCredit();return;}
    if(action==='detail' || action==='replace') {
      if(action==='replace' && creditReplacement()) throw Error('Retrieve the pending replacement first.');
      const data=await call('/api/credits/'+encodeURIComponent(b.dataset.id));
      if(scope!==creditScope()) return;
      if(action==='detail') creditDetail(data);else creditReplaceForm(data);
    }
  } catch(err) {if(scope===creditScope()) creditFeedback(err.message);}
  finally {b.disabled=false;}
});
document.addEventListener('submit',async event=>{
  const f=event.target;
  if(!['credit-attach','credit-replace','credit-search'].includes(f.id)) return;
  event.preventDefault();
  const button=f.querySelector('button[type=submit],button:not([type])');
  if(button.disabled) return;
  const scope=creditScope();
  button.disabled=true;
  try {
    if(f.id==='credit-attach') await attachCredit(f.elements.voucher.value);
    else if(f.id==='credit-search') {creditPage.query=f.elements.query.value.trim();await loadCredits();}
    else await replaceCredit({credit_id:f.dataset.id,revision:Number(f.dataset.revision),reason:f.elements.reason.value.trim(),
      invalidate_previous:f.elements.invalidate.checked});
  } catch(err) {
    if(scope===creditScope()) {
      creditFeedback(err.message);
      if(f.id==='credit-replace' && creditReplacement() && view==='credits') render();
    }
  } finally {button.disabled=false;}
});
document.addEventListener('close',event=>{
  if(event.target.id==='dialog' && !event.target.open && event.target.querySelector('.credit-slip,#credit-attach')) {
    creditPrintSession=null;
    event.target.replaceChildren();
  }
},true);
