'use strict';

let valuationRequest=0;
const valuationKinds = {raw:'Ungraded cards',graded:'Graded cards',sealed:'Sealed products',accessory:'Accessories'};
const valuationCustody = {available:'Available',held:'Other holds',transit:'In transit',service:'Out for grading or repair'};
const valuationMovements = {purchases:'Purchases received',returns:'Returns at original sale cost',sales:'Sold at original cost',writeoffs:'Approved write-offs',rafchu_arrivals:'Transfers from Rafchu',rafchu_departures:'Returns to Rafchu'};

function valuationTable(rows, names={}) {
  return '<div class="table-scroll"><table class="register-table"><thead><tr><th>Category</th><th>Opening units</th>'+
    '<th>Opening cost</th><th>Closing units</th><th>Closing cost</th><th>Closing ask</th></tr></thead><tbody>'+
    rows.map(r=>'<tr><td>'+esc(names[r.key] || r.key)+'</td><td>'+r.opening.units+'</td><td>'+money(r.opening.cost_cents)+'</td>'+
      '<td>'+r.closing.units+'</td><td>'+money(r.closing.cost_cents)+'</td><td>'+money(r.closing.ask_cents)+'</td></tr>').join('')+
    '</tbody></table></div>';
}
function valuationBridge(d) {
  const amounts=(label,units,cents)=>'<tr><th scope="row">'+esc(label)+'</th><td>'+esc(units)+'</td><td>'+money(cents)+'</td></tr>';
  return '<div class="table-scroll"><table class="register-table"><thead><tr><th>Inventory at acquisition cost</th><th>Units</th><th>Value</th></tr></thead><tbody>'+
    amounts('Opening inventory',d.opening.units,d.opening.cost_cents)+
    Object.entries(valuationMovements).map(([k,label])=>{
      if ((k==='returns' || k.startsWith('rafchu_')) && !d.movements[k].units && !d.movements[k].cost_cents) return '';
      const sign=k==='sales'||k==='writeoffs'||k==='rafchu_departures'?-1:1;
      return amounts(label,d.movements[k].units*sign,d.movements[k].cost_cents*sign);
    }).join('')+(d.movements.packages_opened?amounts('Sealed packages opened',
      -d.movements.packages_opened.units,-d.movements.packages_opened.cost_cents):'')+
    (d.movements.contents_created?amounts('Contents from opened packages',
      d.movements.contents_created.units,d.movements.contents_created.cost_cents):'')+
    (d.movements.classified_as_consigned?amounts('Previously unclassified copies assigned to consignors',
      -d.movements.classified_as_consigned.units,-d.movements.classified_as_consigned.cost_cents):'')+
    amounts('Calculated closing inventory',d.expected_closing.units,d.expected_closing.cost_cents)+
    amounts('Recorded closing inventory',d.closing.units,d.closing.cost_cents)+
    amounts('Difference',d.difference.units,d.difference.cost_cents)+'</tbody></table></div>';
}
function showValuation(data) {
  const p=data.period,link='/api/valuation.csv?'+new URLSearchParams({start:p.start,end:p.end,through_event:p.through_event});
  const issue=data.balanced?'':('<p role="status" class="till-warning">'+data.mismatch_count+' copies have a valuation discrepancy. '+
    'Use the per-copy export to compare source ledger events.</p>');
  openDialog('Inventory valuation','<div class="dialog-body"><form data-valuation-form><div class="form-grid">'+
    input('start','Opening date',{type:'date',value:p.start,required:true})+input('end','Closing date',{type:'date',value:p.end,required:true})+
    '</div><button type="submit" class="btn secondary">Calculate period</button><div class="form-error" role="alert" hidden></div></form>'+
    '<p>'+esc(p.start)+' through '+esc(p.end)+' · '+esc(p.timezone)+' · '+esc(p.currency)+' · Ledger #'+p.through_event+'</p>'+
    (p.current_day?'<p>The closing date is today. This report includes entries recorded through the displayed ledger revision.</p>':'')+
    '<h3>Inventory value bridge</h3>'+valuationBridge(data)+issue+
    '<h3>Custody</h3>'+valuationTable(data.custody,valuationCustody)+
    (data.custody.some(c=>c.key==='transit'&&(c.opening.units||c.closing.units))?
      '<p>In-transit copies remain owned at their last confirmed location until the destination accepts them.</p>':'')+
    (data.locations.length?'<h3>Last confirmed location</h3>'+valuationTable(data.locations):'')+
    (data.types.length?'<h3>Inventory type</h3>'+valuationTable(data.types,valuationKinds):'')+
    (data.consigned && (data.consigned.opening.units || data.consigned.closing.units)?
      '<h3>Consignor-owned stock</h3>'+details([['Opening copies',data.consigned.opening.units],
        ['Closing copies',data.consigned.closing.units],['Closing asking prices',money(data.consigned.closing.ask_cents)]])+
        '<p>These copies are excluded from the shop-owned inventory value above.</p>':'')+
    '<p>Asking prices are the recorded prices at the period boundary. The value bridge uses acquisition costs.</p>'+
    '</div><footer class="dialog-foot"><a class="btn secondary" href="'+esc(link)+'" download="rafchu-register-valuation-'+esc(p.end)+
    '.csv">Download per-copy CSV ('+data.detail_rows+')</a>'+btn('Done','close')+'</footer>',{size:'large'});
}
async function loadValuation(origin,dates) {
  const id=++valuationRequest,scope=state.user?.id;
  const query=dates?'?'+new URLSearchParams(dates):'';
  const data=await call('/api/valuation'+query);
  if (id===valuationRequest && scope===state.user?.id && manager() && (!origin || origin.isConnected)) showValuation(data);
}
document.addEventListener('click',async e=>{
  const b=e.target.closest('[data-act="valuation"]');
  if (!b || !manager()) return;
  try { await loadValuation(b); } catch(error) { toast(error.message); }
});
document.addEventListener('submit',async e=>{
  const f=e.target;
  if (!f.hasAttribute('data-valuation-form')) return;
  e.preventDefault();
  if (f.dataset.busy) return;
  f.dataset.busy='1';
  const button=f.querySelector('button[type="submit"]'), err=f.querySelector('.form-error');
  button.disabled=true;err.hidden=true;
  try { await loadValuation(f,{start:f.elements.start.value,end:f.elements.end.value}); }
  catch(error) { err.textContent=error.message;err.hidden=false; }
  finally { delete f.dataset.busy;button.disabled=false; }
});
