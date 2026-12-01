'use strict';

const drawerMethods = {cash:'Cash', card:'Payment card', bank:'Bank transfer', other:'Other'};
const drawerPending = new Map();
let drawerBusy=false, drawerPage={scope:'',status:'open',query:'',rows:[],before:null}, drawerRequest=0;

function paymentDrawers(settlement=false) {
  const tills=state.tills || {};
  if (settlement) return tills.open || [];
  return tills.mine ? [tills.mine] : (tills.shared || []);
}
function paymentDrawerField(selected, {settlement=false,required=false}={}) {
  const choices=paymentDrawers(settlement);
  return input('shift_id','Cash drawer',{value:selected===undefined?(state.tills?.mine?.id || ''):selected || '',
    list:[['', 'Select a drawer'],...choices.map(s=>[s.id,s.till_name+' · '+s.cashier])],required,
    hint:choices.length?'':'Open a shift under Till shifts to record cash.'});
}
function shiftPaymentFields() {
  const method=input('tender_method','Payment received by',{list:[['','Select method'],...Object.entries(drawerMethods)],
    required:true});
  return '<div class="field wide drawer-payment" data-shift-fields>'+method+paymentDrawerField()+'</div>';
}
function shiftPaymentPayload(values) {
  if (!physicalSaleChannel(values.channel)) {
    return ['bank','card','other'].includes(values.tender_method) ? {tender_method:values.tender_method} : {};
  }
  if (!Object.hasOwn(values,'shift_id')) return {};
  return {shift_id:values.shift_id || null,tender_method:values.tender_method || ''};
}
function physicalSaleChannel(channel) {
  return (state.tills?.physical_channels || ['store']).includes(String(channel ?? 'store').trim().toLowerCase());
}
document.addEventListener('input', (event)=>{
  const el=event.target, f=el.form;
  if (f?.dataset.form!=='sell') return;
  if (el.name==='tender_method') {
    f.elements.shift_id.required=el.value==='cash';
    return;
  }
  if (el.name!=='channel') return;
  const physical=physicalSaleChannel(el.value);
  const method=f.elements.tender_method,drawer=f.elements.shift_id;
  method.required=physical;
  method.options[0].textContent=physical?'Select method':'Method unrecorded';
  const cash=method.querySelector('option[value="cash"]');
  cash.disabled=!physical;
  if (!physical && method.value==='cash') method.value='';
  drawer.disabled=!physical;
  drawer.closest('label').hidden=!physical;
  drawer.required=physical && method.value==='cash';
});
function drawerScope() {
  return 'rafchu-register:drawer:'+(state.demo?'demo:':'store:')+(state.user?.id || '');
}
function drawerPrevious(key=drawerScope()) {
  if (!drawerPending.has(key)) {
    let saved;
    try {saved=JSON.parse(sessionStorage.getItem(key));} catch { /* Private browsers can disable storage. */ }
    drawerPending.set(key,saved?.action && saved?.token && saved?.body ? saved : null);
  }
  return drawerPending.get(key);
}
function drawerSave(value,key=drawerScope()) {
  drawerPending.set(key,value);
  try {
    if (value) sessionStorage.setItem(key,JSON.stringify(value)); else sessionStorage.removeItem(key);
  } catch { /* The open tab retains the replay key. */ }
}
function drawerAction(text,action,id='',cls='small-btn') {
  return '<button type="button" data-drawer="'+action+'" data-id="'+esc(id)+'" class="btn '+cls+'">'+esc(text)+'</button>';
}
function shiftView() {
  const scope=drawerScope(), mine=state.tills?.mine;
  if(drawerPage.scope!==scope) drawerPage={scope,status:'open',query:'',rows:[],before:null};
  const primary=mine?drawerAction('My drawer','detail',mine.id,'primary'):drawerAction('Open shift','open','','primary');
  const retry=drawerPrevious()?'<div class="till-pickup">A drawer entry is awaiting confirmation. '+drawerAction('Retry entry','retry')+'</div>':'';
  return heading('Till shifts','Count physical drawers and reconcile terminal totals.',primary)+retry+
    section('Shifts','<form id="drawer-search" class="pickup-toolbar">'+input('query','Till or cashier',{
      value:drawerPage.query,attrs:'maxlength="100"'})+input('status','Shift status',{value:drawerPage.status,
      list:[['open','Open'],['closed','Closed'],['all','All']]})+'<button type="submit" class="btn secondary">Search</button></form>'+
      '<div id="drawer-results" class="drawer-results" aria-live="polite">Loading shifts…</div>');
}
function showDrawerRows() {
  const target=document.getElementById('drawer-results');
  if(!target) return;
  target.innerHTML=(drawerPage.rows.map(s=>'<button type="button" class="till-receipt-row" data-drawer="detail" data-id="'+esc(s.id)+'">'+
    '<span><strong>'+esc(s.till_name)+'</strong><small>'+esc(s.cashier)+' · '+esc(dateFmt(s.opened_at,true))+'</small></span><b>'+
    esc(s.status==='open'?'Open':'Closed')+'</b></button>').join('') || '<p class="till-empty">No matching shifts.</p>')+
    (drawerPage.before?drawerAction('Earlier shifts','older'):'');
}
async function loadDrawers(append=false) {
  const seq=++drawerRequest, scope=drawerScope();
  const params=new URLSearchParams({q:drawerPage.query,status:drawerPage.status});
  if(append && drawerPage.before) params.set('before',drawerPage.before);
  const answer=await call('/api/shifts?'+params);
  if(seq!==drawerRequest || scope!==drawerScope() || view!=='shifts') return;
  drawerPage.rows=append?[...drawerPage.rows,...answer.shifts]:answer.shifts;
  drawerPage.before=answer.before;
  showDrawerRows();
}
function mountShifts() {
  const node=document.getElementById('drawer-results');
  if(drawerPage.rows.length) showDrawerRows();
  loadDrawers().catch(err=>{if(node?.isConnected) node.textContent=err.message;});
}
function drawerForm(title,id,body,submit,attrs='') {
  openDialog(title,'<form id="'+id+'" '+attrs+'><div class="dialog-body">'+body+
    '<p id="drawer-msg" class="till-warning" role="alert"></p></div><footer class="dialog-foot">'+btn('Cancel','close')+
    '<button class="btn primary" type="submit">'+esc(submit)+'</button></footer></form>');
}
function drawerFeedback(message) {
  const el=document.getElementById('drawer-msg');
  if(el) el.textContent=message; else toast(message);
}
function openDrawerForm() {
  drawerForm('Open a till shift','drawer-open','<div class="form-grid">'+
    input('till_name','Till name',{required:true,attrs:'maxlength="80"',placeholder:'Front counter'})+
    input('float','Opening cash float (€)',{...eur,required:false,value:'0.00'})+
    '<label class="credit-check"><input type="checkbox" name="shared"> Allow other cashiers to take payments at this drawer</label></div>','Open shift');
}
function showCashForm(shift) {
  drawerForm('Record drawer cash','drawer-cash','<p>'+esc(shift.till_name)+' · '+esc(shift.cashier)+'</p><div class="form-grid">'+
    input('direction','Movement',{required:true,list:[['out','Cash paid out'],['in','Cash paid in']]})+
    input('amount','Cash amount (€)',eur)+input('reason','Purpose or supporting reference',{required:true,wide:true,attrs:'maxlength="500"'})+
    '</div>','Record cash movement','data-id="'+esc(shift.id)+'"');
}
function showCountForm(shift) {
  drawerForm('Count and close drawer','drawer-close','<p>'+esc(shift.till_name)+' · '+esc(shift.cashier)+'</p><div class="form-grid">'+
    input('counted','Cash counted in the drawer (€)',eur)+
    input('terminal_total','Terminal net card total (€)',{type:'number',attrs:'step="0.01" inputmode="decimal"',hint:'Optional. Use the total from the terminal batch.'})+
    input('terminal_reference','Terminal batch reference',{attrs:'maxlength="140"'})+
    input('variance_reason','Variance explanation',{type:'textarea',wide:true,attrs:'maxlength="600"',hint:'Required if the cash count or terminal total differs from the register.'})+
    '</div>','Save count and close','data-id="'+esc(shift.id)+'" data-revision="'+esc(shift.revision)+'"');
}
function moneyRows(totals,hasRefunds) {
  const names={...drawerMethods,store_credit:'Store credit',trade_in:'Cards received in trade'};
  return Object.entries(totals.methods).map(([method,t])=>'<tr><th>'+esc(names[method])+'</th><td>'+money(t.sales_cents)+'</td>'+
    (hasRefunds?'<td>'+money(t.refunds_cents)+'</td><td>'+money(t.net_cents)+'</td>':'')+'</tr>').join('');
}
function drawerDetail(s) {
  const open=s.status==='open';
  let content=details([['Cashier',s.cashier],['Opened',dateFmt(s.opened_at,true)],['Opening float',money(s.opening_float_cents)],
    ['Payment and cash entries',s.activity_count],...(!open?[['Closed',dateFmt(s.closed_at,true)],['Counted by',s.closed_by]]:[])]);
  if(!open) {
    const t=s.totals,c=s.count;
    const hasRefunds=Object.values(t.methods).some(m=>m.refunds_cents>0);
    content+='<h3>Cash count</h3>'+details([['Recorded cash paid in',money(t.cash_in_cents)],['Recorded cash paid out',money(t.cash_out_cents)],
      ['Expected cash',money(t.expected_cash_cents)],['Cash counted',money(c.counted_cash_cents)],['Cash difference',money(c.cash_variance_cents)],
      ...(c.counted_card_cents===null?[]:[['Terminal batch',c.terminal_reference],['Terminal card net',money(c.counted_card_cents)],['Card difference',money(c.card_variance_cents)]]),
      ...(c.variance_reason?[['Variance explanation',c.variance_reason]]:[])])+
      '<h3>Payments</h3><div class="table-scroll"><table class="drawer-summary"><thead><tr><th>Method</th><th>Received</th>'+
      (hasRefunds?'<th>Refunded</th><th>Net</th>':'')+'</tr></thead><tbody>'+
      moneyRows(t,hasRefunds)+'</tbody></table></div><h3>Operators</h3>'+details(t.operators.map(o=>[o.name,
        money(o.sales_cents)+' received'+(o.refunds_cents?' · '+money(o.refunds_cents)+' refunded':'')]));
  }
  if(s.recent_cash_movements.length) content+='<h3>Recent cash movements</h3>'+s.recent_cash_movements.map(m=>'<p><b>'+
    esc(m.direction==='in'?'Cash in':'Cash out')+' · '+money(m.amount_cents)+'</b><br>'+esc(m.reason)+'<br><small>'+esc(m.operator)+' · '+
    esc(dateFmt(m.created_at,true))+' · #'+esc(m.event_id)+'</small></p>').join('');
  const controls=open?drawerAction('Cash in / out','cash',s.id,'secondary')+drawerAction('Count and close','close-shift',s.id,'primary'):
    '<a class="btn secondary" href="/api/shifts/'+encodeURIComponent(s.id)+'.csv" download>Export shift CSV</a>';
  openDialog(s.till_name+' · '+(open?'Open shift':'Closed shift'),'<div class="dialog-body">'+content+'<p id="drawer-msg" role="alert"></p></div><footer class="dialog-foot">'+controls+'</footer>');
}
async function drawerCommit(action,body) {
  if(drawerBusy) return;
  const scope=drawerScope(), old=drawerPrevious(scope);
  if(old && (old.action!==action || JSON.stringify(old.body)!==JSON.stringify(body))) throw Error('Retry the outstanding drawer entry before recording another.');
  const saved=old || {action,body,token:newActionToken()};
  drawerSave(saved,scope);
  drawerBusy=true;
  let result;
  try {
    result=await call('/api/actions/'+action,body,saved.token);
  } catch(err) {
    if(err.status>=400 && err.status<500 && !(old && [401,403].includes(err.status))) drawerSave(null,scope);
    throw err;
  } finally {drawerBusy=false;}
  drawerSave(null,scope);
  if(scope!==drawerScope()) return;
  try {await refresh();} catch { /* The saved response still contains the recorded shift. */ }
  if(scope!==drawerScope()) return;
  if(view==='shifts') {render();drawerDetail(result.shift);}
}
document.addEventListener('click',async(event)=>{
  const b=event.target.closest?.('[data-drawer]');
  if(!b || !state.user || view!=='shifts') return;
  const action=b.dataset.drawer, scope=drawerScope();
  try {
    if(action==='older') return await loadDrawers(true);
    if(action==='retry') {const prior=drawerPrevious(); if(prior) await drawerCommit(prior.action,prior.body); return;}
    if(action!=='detail' && drawerPrevious()) throw Error('Retry the outstanding drawer entry first.');
    if(action==='open') return openDrawerForm();
    const s=await call('/api/shifts/'+encodeURIComponent(b.dataset.id));
    if(scope!==drawerScope() || view!=='shifts') return;
    if(s.status==='closed' || action==='detail') return drawerDetail(s);
    if(action==='cash') return showCashForm(s);
    if(action==='close-shift') return showCountForm(s);
  } catch(err) {if(scope===drawerScope()) drawerFeedback(err.message);}
});
function signedDrawerCents(value) {
  const text=String(value).trim();
  return text.startsWith('-')?-toCents(text.slice(1)):toCents(text);
}
document.addEventListener('submit',async(event)=>{
  const f=event.target;
  if(!['drawer-search','drawer-open','drawer-cash','drawer-close'].includes(f.id)) return;
  event.preventDefault();
  const b=f.querySelector('button[type=submit]');
  b.disabled=true;
  try {
    const p=Object.fromEntries(new FormData(f));
    if(f.id==='drawer-search') {
      drawerPage.query=p.query.trim();drawerPage.status=p.status;await loadDrawers();
    } else if(f.id==='drawer-open') {
      await drawerCommit('open_shift',{till_name:p.till_name,opening_float_cents:p.float?toCents(p.float):0,shared:Boolean(p.shared)});
    } else if(f.id==='drawer-cash') {
      await drawerCommit('cash_movement',{shift_id:f.dataset.id,direction:p.direction,amount_cents:toCents(p.amount),reason:p.reason.trim()});
    } else {
      await drawerCommit('close_shift',{shift_id:f.dataset.id,revision:Number(f.dataset.revision),counted_cash_cents:toCents(p.counted),
        counted_card_cents:p.terminal_total?signedDrawerCents(p.terminal_total):null,terminal_reference:p.terminal_reference.trim(),variance_reason:p.variance_reason.trim()});
    }
  } catch(err) {
    drawerFeedback(err.message);
    if(drawerPrevious() && view==='shifts') render();
  } finally {b.disabled=false;}
});
