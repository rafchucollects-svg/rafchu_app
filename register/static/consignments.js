'use strict';

const consignmentKinds={receive:'Received',classify_stock:'Classified',sell:'Sold',return_sale:'Sale refunded',
  return_consignment:'Returned to owner','consignment.payout':'Payout recorded','consignment.repayment':'Repayment recorded'};
let consignmentOwner='',consignmentSession='',consignmentRead=0;

function consignmentView() {
  const scope=(state.demo?'demo:':'store:')+state.user.id;
  if(scope!==consignmentSession){consignmentOwner='';consignmentSession=scope;}
  return heading('Consignments','Stock held for owners, sale proceeds and posted payments.',
    '<button type="button" class="btn secondary" data-consign-return>Return an unsold copy</button>')+
    section('Owner balances','<div id="consign-balances" aria-live="polite">Loading balances…</div>')+
    section('Owner statement','<form id="consign-filter" class="pickup-toolbar">'+
      input('owner','Owner code',{value:consignmentOwner,attrs:'maxlength="64"',placeholder:'All owners'})+
      '<button class="btn secondary">Show statement</button><a class="btn small-btn" id="consign-csv" href="/api/consignments.csv" download>Export statement CSV</a></form>'+
      '<div id="consign-history" aria-live="polite"></div>');
}

function consignPaymentButton(account) {
  const amount=account.balance_cents;
  if(!amount)return '';
  return '<button type="button" class="btn small-btn" data-consign-settle="'+esc(account.consignor_ref)+
    '" data-balance="'+esc(amount)+'">'+(amount>0?'Record payout':'Record repayment')+'</button>';
}

async function loadConsignmentStatement(before=null) {
  const balances=document.getElementById('consign-balances'), history=document.getElementById('consign-history');
  if(!balances || !history)return;
  const seq=++consignmentRead, query=new URLSearchParams();
  if(consignmentOwner)query.set('consignor_ref',consignmentOwner);
  document.getElementById('consign-csv').href='/api/consignments.csv?'+query;
  if(before)query.set('before',before);
  try {
    const data=await call('/api/consignments?'+query);
    if(seq!==consignmentRead || !balances.isConnected)return;
    balances.innerHTML=data.accounts.length?'<div class="table-scroll"><table class="register-table"><thead><tr>'+
      '<th>Owner</th><th>Owner share</th><th>Shop share incl. VAT</th><th>Paid out</th><th>Repaid</th><th>Balance due</th><th></th></tr></thead><tbody>'+
      data.accounts.map(a=>'<tr><td>'+esc(a.consignor_ref)+'</td><td>'+money(a.owner_due_cents)+'</td><td>'+money(a.keep_retained_cents)+
      '</td><td>'+money(a.paid_cents)+'</td><td>'+money(a.repaid_cents)+'</td><td>'+money(a.balance_cents)+'</td><td>'+
      consignPaymentButton(a)+'</td></tr>').join('')+'</tbody></table></div>':'<p>No consignments for this selection.</p>';
    const markup=data.movements.map(m=>'<tr><td>'+esc(dateFmt(m.created_at,true))+'</td><td>'+esc(m.consignor_ref)+'</td><td>'+
      esc(consignmentKinds[m.kind]||pretty(m.kind))+(m.tender_method?'<small class="sub">'+
      esc((drawerMethods[m.tender_method] || pretty(m.tender_method))+(m.till_name?' · '+m.till_name:''))+'</small>':'')+'</td><td>'+esc(m.card_id||'')+'</td><td>'+esc(m.reference||'')+
      '</td><td>'+money(m.gross_cents)+'</td><td>'+money(m.balance_delta_cents)+'</td></tr>').join('');
    if(!before) history.innerHTML=markup?'<div class="table-scroll"><table class="register-table"><thead><tr><th>Posted</th><th>Owner</th>'+
      '<th>Movement</th><th>Copy</th><th>Reference</th><th>Gross sale amount</th><th>Change in balance</th></tr></thead><tbody></tbody></table></div>':
      '<p>No movements for this selection.</p>';
    history.querySelector('tbody')?.insertAdjacentHTML('beforeend',markup);
    history.querySelector('[data-consign-more]')?.remove();
    if(data.before)history.insertAdjacentHTML('beforeend','<button type="button" class="btn small-btn" data-consign-more="'+esc(data.before)+'">Earlier movements</button>');
  } catch(error){if(seq===consignmentRead && history.isConnected)history.textContent=error.message;}
}

function mountConsignments(){loadConsignmentStatement();}

function consignForm(title,body,button,submit) {
  openDialog(title,'<form data-consign-form><div class="dialog-body">'+body+
    '<div class="form-error" hidden role="alert"></div></div><footer class="dialog-foot">'+btn('Cancel','close')+
    '<button type="submit" class="btn primary">'+esc(button)+'</button></footer></form>');
  const f=dialog.querySelector('[data-consign-form]'),key=newActionToken();
  f.addEventListener('submit',async e=>{
    e.preventDefault();
    const b=f.querySelector('[type=submit]');if(b.disabled)return;b.disabled=true;
    try{await submit(f,key);}catch(error){if(f.isConnected)formError(f,error.message);}
    finally{b.disabled=false;}
  });
}

function consignSettle(owner,balance) {
  const payout=balance>0, maximum=Math.abs(balance)/100;
  const title=payout?'Record owner payout':'Record owner repayment';
  consignForm(title,details([['Owner code',owner],[payout?'Payable':'Recoverable',money(Math.abs(balance))]])+
    '<p>Record a completed payment using the reference from your bank or cash records.</p>'+
    input('tender_method','Payment method',{required:true,list:[['','Select method'],['bank','Bank transfer'],['cash','Cash']]})+
    '<div data-consignor-drawer hidden>'+paymentDrawerField(undefined,{settlement:true})+'</div>'+
    input('amount','Amount (€)',{type:'number',required:true,value:maximum.toFixed(2),
      attrs:'min="0.01" step="0.01" max="'+maximum.toFixed(2)+'"'})+
    input('reference','Payment reference',{required:true,attrs:'maxlength="200"'}),title,async(f,key)=>{
      await call('/api/actions/record_consignment_'+(payout?'payout':'repayment'),{consignor_ref:owner,
        amount_cents:toCents(f.elements.amount.value),reference:f.elements.reference.value,
        tender_method:f.elements.tender_method.value,
        ...(f.elements.tender_method.value==='cash'?{shift_id:f.elements.shift_id.value || null}:{})},key);
      if(f.isConnected)dialog.close();await loadConsignmentStatement();toast('Payment recorded.');
    });
}

document.addEventListener('change',e=>{
  const field=e.target;
  if (field.name!=='tender_method' || !field.form?.hasAttribute('data-consign-form')) return;
  const cash=field.value==='cash';
  field.form.querySelector('[data-consignor-drawer]').hidden=!cash;
  field.form.elements.shift_id.required=cash;
});

function consignReturn() {
  consignForm('Find consigned copy',input('code','Scan the sleeve QR or enter the copy ID',{required:true}),'Find copy',async f=>{
    const id=countScanCode(f.elements.code.value);
    const [record,contract]=await Promise.all([call('/api/inventory/'+encodeURIComponent(id)),
      call('/api/consignments/terms?'+new URLSearchParams({card_id:id}))]);
    if(!f.isConnected)return;
    const c=record.card;
    if(c.stock_class!=='consigned' || c.status!=='in_stock' || !contract.terms)throw Error('Choose an available consigned copy.');
    consignForm('Return unsold copy',details([['Copy',c.name+' · '+c.id],['Location',c.location],
      ['Agreement',contract.terms.agreement_ref]])+
      input('owner','Confirm owner code',{required:true,attrs:'maxlength="64"'})+
      input('reference','Signed handover reference',{required:true,attrs:'maxlength="200"'})+
      input('reason','Reason for return',{required:true,attrs:'maxlength="600"'}),'Record handover',async(form,key)=>{
        await call('/api/actions/return_consignment',{card_id:c.id,expected_stock_event:c.scan_stock_event,
          consignor_ref:form.elements.owner.value,reference:form.elements.reference.value,reason:form.elements.reason.value},key);
        if(form.isConnected)dialog.close();await loadConsignmentStatement();toast('Return to owner recorded.');
      });
  });
}

document.addEventListener('submit',e=>{
  if(e.target.id!=='consign-filter')return;
  e.preventDefault();consignmentOwner=e.target.elements.owner.value.trim().toUpperCase();loadConsignmentStatement();
});
document.addEventListener('click',e=>{
  const b=e.target.closest?.('[data-consign-settle],[data-consign-return],[data-consign-more]');
  if(!b)return;
  if(b.hasAttribute('data-consign-settle'))consignSettle(b.dataset.consignSettle,Number(b.dataset.balance));
  else if(b.hasAttribute('data-consign-return'))consignReturn();
  else loadConsignmentStatement(b.dataset.consignMore);
});
