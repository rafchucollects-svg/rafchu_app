'use strict';

function shopDate() {
  const fields = new Intl.DateTimeFormat('en-GB', {
    year: 'numeric', month: '2-digit', day: '2-digit', timeZone: state.business_timezone,
  }).formatToParts(new Date());
  const part = (type) => fields.find((field) => field.type === type).value;
  return [part('year'), part('month'), part('day')].join('-');
}

function dayReport() {
  openDialog('Business day', `<div class="dialog-body">
    ${input('report_day', 'Store date · ' + state.business_timezone, {
      value: shopDate(), type: 'date', required: true, attrs: 'id="report-day"',
    })}
    <div id="day-totals" aria-live="polite"></div></div>
    <footer class="dialog-foot">${btn('Done', 'close', '', 'primary')}</footer>`);
  const picker = dialog.querySelector('#report-day');
  const output = dialog.querySelector('#day-totals');
  let revision = 0;
  async function load() {
    const request = ++revision;
    if (!picker.value) { output.textContent = 'Select a store date.'; return; }
    const day = encodeURIComponent(picker.value);
    output.textContent = 'Loading day totals…';
    try {
      const result = await call('/api/accounting/day?day=' + day);
      if (!output.isConnected || request !== revision) return;
      const totals = result.totals;
      const hasReturns = totals.returned_units > 0;
      const channelRows = result.channels.map((row) =>
        `<tr><th scope="row">${esc(row.channel)}</th><td>${row.sold}</td>${hasReturns ? '<td>'+row.returned+'</td>' : ''}<td>${money(row.net_sales_cents)}</td></tr>`
      ).join('');
      const tenders = Object.entries(result.checkout_tenders).map(([name, cents]) => [pretty(name) + ' sales', money(cents)]);
      const refunds = Object.entries(result.refund_tenders || {}).map(([name, cents]) => [pretty(name) + ' refunds', money(cents)]);
      if (result.other_refunds_cents) refunds.push(['Refunds without tender details', money(result.other_refunds_cents)]);
      output.innerHTML = `<h3>Sales</h3>${details([
        ...(hasReturns ? [['Gross sales', money(totals.sales_cents)], ['Refunds', money(totals.refunds_cents)]] : []),
        ['Net sales', money(totals.net_sales_cents)], ['Net acquisition cost of sales', money(totals.net_cost_of_sales_cents)],
      ])}${channelRows ? `<div class="table-scroll"><table class="register-table"><thead><tr><th>Channel</th><th>Sold</th>${hasReturns ? '<th>Returned</th>' : ''}<th>Net sales</th></tr></thead><tbody>${channelRows}</tbody></table></div>` : ''}
      <h3>Till tenders</h3>${details([...tenders, ['Sales without tender details', money(result.other_sales_cents)], ...refunds])}
      <h3>Stock movement</h3>${details([
        ['Received', totals.received_units], ['Acquisition cost received', money(totals.purchase_cost_cents)],
        ['Written off', totals.written_off_units], ['Cost written off', money(totals.writeoff_cost_cents)],
        ...(totals.packages_opened ? [['Sealed packages opened', totals.packages_opened],
          ['Units unpacked', totals.contents_created], ['Cost transferred to contents', money(totals.cost_unpacked_cents)]] : []),
        ['Inventory cost movement', money(totals.inventory_delta_cents)],
      ])}<a class="btn secondary" href="/api/accounting.csv?day=${day}" download>${icon('download',16)} Export stock movements</a> <a class="btn secondary" href="/api/tenders.csv?day=${day}" download>Export tenders</a>
      <h3>VAT and consignment</h3>${details([
        ['Calculated output VAT',money(result.vat.totals.vat_cents)],
        ['Supplier or destination review',result.vat.totals.review_entries+' entries'],
        ['Net owner share earned',money(result.vat.totals.owner_due_cents)],
        ['Payouts less owner repayments',money(totals.owner_paid_cents)],
        ['Rafchu Register’s retained share, before VAT',money(result.vat.totals.keep_retained_cents)],
      ])}<button type="button" class="btn secondary" data-period-vat>Open VAT period report</button>`;
      output.querySelector('[data-period-vat]').addEventListener('click',()=>{
        vatPeriod({start:picker.value,end:picker.value});
      });
    } catch (error) {
      if (output.isConnected && request === revision) output.textContent = error.message;
    }
  }
  picker.addEventListener('change', load);
  load();
}

function vatPeriod(dates) {
  const names={new:'New · normal VAT',used:'Used · margin scheme',consigned:'Consigned · margin scheme',
    unclassified:'Unclassified'};
  openDialog('VAT period report','<div class="dialog-body"><form data-vat-period><div class="form-grid">'+
    input('start','Opening date',{type:'date',value:dates.start,required:true})+
    input('end','Closing date',{type:'date',value:dates.end,required:true})+
    '</div><button type="submit" class="btn secondary">Calculate period</button></form>'+
    '<div data-vat-results aria-live="polite"></div></div><footer class="dialog-foot">'+btn('Done','close')+'</footer>',{size:'large'});
  const form=dialog.querySelector('[data-vat-period]'),out=dialog.querySelector('[data-vat-results]');
  let sequence=0;
  async function load() {
    const seq=++sequence;
    const params=new URLSearchParams({start:form.elements.start.value,end:form.elements.end.value});
    out.textContent='Loading report…';
    try {
      const result=await call('/api/accounting/vat?'+params);
      if(!out.isConnected || seq!==sequence)return;
      const t=result.totals;
      params.set('through_event',result.period.through_event);
      out.innerHTML='<p>'+esc(result.period.start)+' through '+esc(result.period.end)+' · '+esc(result.period.timezone)+
        ' · Ledger #'+esc(result.period.through_event)+'</p>'+details([
        ['Net sales',money(t.gross_cents)],['Calculated taxable base',money(t.taxable_base_cents)],
        ['Calculated output VAT',money(t.vat_cents)],['Entries requiring review',t.review_entries],
        ['Gross amount under review',money(t.review_gross_cents)],['Net owner share earned',money(t.owner_due_cents)],
        ['Retained share including applicable VAT',money(t.keep_retained_cents)],
      ])+(result.categories.length?'<div class="table-scroll"><table class="register-table"><thead><tr><th>Stock class</th>'+
        '<th>Sales</th>'+(t.returns?'<th>Returns</th>':'')+'<th>Output VAT</th><th>For review</th></tr></thead><tbody>'+
        result.categories.map(r=>'<tr><th scope="row">'+esc(names[r.stock_class])+'</th><td>'+r.sales+'</td>'+
          (t.returns?'<td>'+r.returns+'</td>':'')+'<td>'+money(r.vat_cents)+'</td><td>'+r.review_entries+'</td></tr>').join('')+
        '</tbody></table></div>':'<p>No sales in this period.</p>')+
        (t.review_entries?'<p>Review unclassified stock and external-channel supply details in the export. Their VAT is excluded from the calculated total.</p>':'')+
        '<a class="btn secondary" href="/api/accounting/vat.csv?'+esc(params.toString())+'" download>Export VAT entries</a>';
    } catch(error) { if(out.isConnected && seq===sequence)out.textContent=error.message; }
  }
  form.addEventListener('submit',e=>{e.preventDefault();load();});
  load();
}

let financePeriod = 'day';
let financeDate = '';

function financeView() {
  return heading('Finance', 'Sales, returns and gross profit in the shop reporting calendar.') +
    section('Reporting period', '<div class="panel-body form-grid" data-finance-controls>' +
      input('period', 'Period', {value: financePeriod, list: [['day','Day'], ['week','Week'], ['month','Month']]}) +
      input('day', 'Store date · ' + state.business_timezone, {type: 'date', value: financeDate || shopDate()}) +
      '</div>') + '<div data-finance-results aria-live="polite"></div>';
}

function mountFinance() {
  const controls = document.querySelector('[data-finance-controls]');
  const output = document.querySelector('[data-finance-results]');
  const period = controls.querySelector('[name=period]');
  const date = controls.querySelector('[name=day]');
  let sequence = 0;
  async function load() {
    const request = ++sequence;
    financePeriod = period.value;
    financeDate = date.value;
    if (!financeDate) { output.textContent = 'Choose a store date.'; return; }
    output.textContent = 'Loading sales…';
    try {
      const report = await call('/api/accounting/finance?' + new URLSearchParams({period: financePeriod, day: financeDate}));
      if (!output.isConnected || request !== sequence) return;
      const range = report.start === report.end ? report.start : report.start + ' – ' + report.end;
      const pending = report.review_entries;
      const profitNote = pending ? pending + (pending === 1 ? ' entry needs' : ' entries need') + ' VAT review' :
        'After stock cost, consignor shares and recorded VAT';
      const channelRows = report.channels.map(row =>
        '<tr><th scope="row">' + esc(pretty(row.channel)) + '</th><td>' + row.sold + '</td><td>' +
        row.returned + '</td><td>' + money(row.net_sales_cents) + '</td></tr>').join('');
      output.innerHTML = '<p>' + esc(range) + ' · ' + esc(report.timezone) + '</p><div class="metrics three">' +
        metric('Net sales', money(report.net_sales_cents), 'Sales less returns, including VAT', 'cash', true) +
        metric('Gross profit', pending ? 'Pending VAT' : money(report.gross_profit_cents), profitNote, 'chart') +
        metric('Margin before VAT', money(report.margin_before_vat_cents), 'After stock cost and consignor shares', 'wallet') +
        '</div>' + section('Sales by channel', channelRows ?
          '<div class="table-scroll"><table class="register-table"><thead><tr><th>Channel</th><th>Sold</th>' +
          '<th>Returned</th><th>Net sales</th></tr></thead><tbody>' + channelRows + '</tbody></table></div>' :
          '<p class="panel-body">No sales or returns in this period.</p>');
    } catch (error) {
      if (output.isConnected && request === sequence) output.textContent = error.message;
    }
  }
  controls.addEventListener('change', load);
  load();
}
