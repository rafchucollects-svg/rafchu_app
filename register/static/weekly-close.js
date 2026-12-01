'use strict';

function weekTable(headings,rows) {
  return '<div class="table-scroll"><table class="register-table"><thead><tr>'+
    headings.map(h=>'<th>'+esc(h)+'</th>').join('')+'</tr></thead><tbody>'+
    rows.map(row=>'<tr>'+row.map(cell=>'<td>'+esc(cell)+'</td>').join('')+'</tr>').join('')+
    '</tbody></table></div>';
}

async function saveProcessorComparison(payload) {
  const operation='processor:'+payload.day, token=tokenFor(operation,payload);
  const result=await call('/api/actions/reconcile_processor',payload,token);
  if (attempts.get(operation)?.token===token) attempts.delete(operation);
  return result;
}

function showProcessorResult(host,result) {
  const s=result.summary;
  host.innerHTML='<h3>'+esc(pretty(result.method))+' settlement</h3>'+details([
    ['Matched receipts',s.matched_receipts],['Receipt differences',s.receipt_differences],
    ['Processor gross',money(s.statement_gross_cents)],['Fees',money(s.fee_cents)],
    ['Expected deposits',money(s.expected_deposit_cents)],['Bank deposits',money(s.bank_deposit_cents)],
    ['Payout differences',s.payout_differences]])+'<div data-detail-tables></div>';
  const box=host.querySelector('[data-detail-tables]');
  const tables=[
    ['Receipt differences',['Channel','Receipt','Issue','Receipt total','Recorded tenders','Expected tender','Processor','Till batch','Processor batch'],
      result.differences.map(r=>[r.channel,r.reference,r.issue,r.receipt_net_cents==null?'—':money(r.receipt_net_cents),
        (r.registered_methods || []).map(pretty).join(', ') || '—',r.expected_cents===null?'—':money(r.expected_cents),
        r.processor_cents===null?'—':money(r.processor_cents),r.expected_batch || '—',r.batch || '—'])],
    ['Processor batches',['Batch','Receipts','Gross','Fees','Payout'],
      result.batches.map(r=>[r.reference,r.receipts,money(r.gross_cents),money(r.fee_cents),r.payout_reference])],
    ['Bank deposits',['Payout','Expected date','Bank date','Expected','Received','Result'],
      result.deposits.map(r=>[r.reference,r.expected_date || '—',r.deposit_date || '—',
        r.expected_cents===null?'—':money(r.expected_cents),r.deposit_cents===null?'—':money(r.deposit_cents),
        r.matched?'Matched':(r.issues || []).join(' · ') || 'Review'])]
  ];
  for (const [title,columns,rows] of tables) {
    if (!rows.length) continue;
    const group=document.createElement('section');
    box.append(group);
    let offset=0;
    function render() {
      group.innerHTML='<h3>'+esc(title)+'</h3>'+weekTable(columns,rows.slice(offset,offset+50))+
        (rows.length>50?'<button type="button" class="btn secondary" data-prev>Previous</button> '+
        '<button type="button" class="btn secondary" data-next>Next</button>':'');
      const prev=group.querySelector('[data-prev]'),next=group.querySelector('[data-next]');
      if (prev) {prev.disabled=offset===0;prev.onclick=()=>{offset-=50;render();};}
      if (next) {next.disabled=offset+50>=rows.length;next.onclick=()=>{offset+=50;render();};}
    }
    render();
  }
}

function openWeeklyClose(day=state.practice_week || shopDate()) {
  openDialog('Weekly close','<div class="dialog-body">'+input('day','Shop date within the week',{value:day,type:'date',required:true,
    attrs:'id="weekly-shop-day"'})+'<div id="weekly-numbers" aria-live="polite"></div>'+
    '<details><summary>Compare a processor statement and bank deposits</summary><form data-processor>'+
    input('method','Processor tender',{list:[['card','Payment card'],['bank','Bank transfer'],['other','Other']]})+
    '<label>Processor statement CSV<input type="file" accept=".csv,text/csv" name="statement" required></label>'+
    '<p><code>channel,receipt_reference,batch_reference,payout_reference,payout_date,gross_eur,fee_eur</code></p>'+
    '<label>Bank deposits CSV<input type="file" accept=".csv,text/csv" name="deposits"></label>'+
    '<p><code>payout_reference,deposit_date,deposit_eur</code></p><p>Use EUR amounts and YYYY-MM-DD dates. Each file supports 10,000 rows and 2 MB. Include all receipts for this payment method and all rows for each payout, including receipts across the week boundary. Omit the bank file while deposits are pending.</p>'+
    '<button class="btn primary" type="submit">Compare and save</button><div class="form-error" role="alert" hidden></div></form></details>'+
    '<div id="processor-results" aria-live="polite"></div></div><footer class="dialog-foot">'+btn('Done','close','','primary')+'</footer>',
    {size:'large',kicker:state.business_timezone});
  const picker=dialog.querySelector('#weekly-shop-day'),host=dialog.querySelector('#weekly-numbers');
  const output=dialog.querySelector('#processor-results'),form=dialog.querySelector('[data-processor]');
  let revision=0;
  async function load() {
    const request=++revision;
    output.innerHTML='';
    try {
      const r=await call('/api/accounting/week?day='+encodeURIComponent(picker.value));
      if (!host.isConnected || request!==revision) return;
      const t=r.totals;
      const charged=Object.entries(r.tenders).filter(([,v])=>v).map(([k,v])=>[pretty(k),money(v)]);
      host.innerHTML='<h3>'+esc(r.period.start)+' – '+esc(r.period.end)+'</h3>'+details([
        ['Sales',money(t.net_sales_cents)],['Cost of goods sold',money(t.net_cost_of_sales_cents)],
        ['Write-offs at cost',money(t.writeoff_cost_cents)],['Closing stock at cost',money(r.closing.cost_cents)],
        ['Closing owned units',r.closing.units],['Stock reconciliation',r.stock_balanced?'Balanced':'Review stock valuation'],
        ['Stock difference in units',r.stock_difference.units],['Stock cost difference',money(r.stock_difference.cost_cents)],
        ['Outstanding store credit',money(r.closing_credit_cents)],['Net cash variance',money(r.cash_variance_cents)],
        ['Drawers closed',r.closed_drawers],['Drawers with a cash difference',r.cash_variance_count],
        ['Terminal batches compared',r.compared_terminal_batches],['Net terminal variance',money(r.terminal_variance_cents)],
        ['Drawers with a terminal difference',r.terminal_variance_count]])+
        (r.open_drawers.length?'<h3>Drawers open at period end</h3>'+weekTable(['Drawer','Cashier'],
          r.open_drawers.map(d=>[d.till_name,d.cashier])):'')+
        (r.drawer_differences.length?'<h3>Drawer differences</h3>'+weekTable(['Drawer','Cash','Terminal','Explanation'],
          r.drawer_differences.map(d=>[d.till_name,money(d.cash_variance_cents),
            d.card_variance_cents===null?'—':money(d.card_variance_cents),d.variance_reason])):'')+
        '<h3>Payments</h3>'+details(charged)+weekTable(['Shop date','Sales','Cost of goods sold'],
        r.days.map(d=>[d.day,money(d.sales_cents),money(d.cost_cents)]))+
        Object.entries(r.processor).map(([method,summary])=>'<button class="btn secondary" type="button" data-settlement="'+
          esc(summary.event_id)+'">View saved '+esc(pretty(method))+' comparison · '+esc(dateFmt(summary.compared_at,true))+'</button>').join('');
      for (const b of host.querySelectorAll('[data-settlement]')) b.onclick=async()=>{
        try {const e=await call('/api/events/'+b.dataset.settlement);
          if (output.isConnected && request===revision) showProcessorResult(output,e.data);
        } catch(error) {if (request===revision) output.textContent=error.message;}
      };
    } catch(error) {if (request===revision) host.textContent=error.message;}
  }
  picker.addEventListener('change',load);
  form.addEventListener('submit',async e=>{
    e.preventDefault();
    if (form.dataset.busy) return;
    form.dataset.busy='1';
    const submit=form.querySelector('button[type="submit"]'),day=picker.value;
    const method=form.elements.method.value, statement=form.elements.statement.files[0],
          deposits=form.elements.deposits.files[0];
    submit.disabled=true;
    try {
      form.querySelector('.form-error').hidden=true;
      const p={day,method,statement:await fileText(statement),
        deposits:deposits?await fileText(deposits):'payout_reference,deposit_date,deposit_eur\n'};
      const result=await saveProcessorComparison(p);
      if (output.isConnected && day===picker.value) {
        await load();
        if (day===picker.value && output.isConnected) showProcessorResult(output,result);
      }
    } catch(error) {formError(form,error.message);}
    finally {delete form.dataset.busy;submit.disabled=false;}
  });
  load();
}
document.addEventListener('click',event=>{
  if (event.target.closest?.('[data-act="weekly-close"]')) openWeeklyClose();
});
