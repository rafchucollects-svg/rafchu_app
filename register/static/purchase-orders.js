'use strict';

const poStatus={open:'Open',partial:'Partially filled',received:'Received',cancelled:'Cancelled',closed:'Closed with cancellations'};
const poSessions=new WeakMap();
let poList={},poDraft={},poGeneration=0;
const poBtn=(text,action,id='',style='secondary')=>'<button type="button" class="btn '+style+'" data-po="'+esc(action)+'" data-id="'+esc(id)+'">'+esc(text)+'</button>';
const poError='<div class="form-error" role="alert" hidden></div>';
function poScope() {return (state.demo?'demo:':'store:')+(state.user?.id||'');}
function poFields() {
  if (poDraft.scope!==poScope()) {
    let saved;
    try {saved=JSON.parse(sessionStorage.getItem('po-draft:'+poScope()));} catch {}
    poDraft=saved && saved.scope===poScope() && Array.isArray(saved.lines)?saved:
      {scope:poScope(),reference:'',supplier:'',location:'',expected_date:'',lines:[]};
  }
  return poDraft;
}
function poSaveDraft(f) {
  const draft=poFields();
  if (f) for (const k of ['reference','supplier','location','expected_date']) draft[k]=f.elements[k].value;
  try {sessionStorage.setItem('po-draft:'+poScope(),JSON.stringify(draft));} catch {}
}
function poDesk(filter) {
  if (poList.scope!==poScope()) poList={scope:poScope(),filter:'open',q:'',items:[],cursor:null};
  if (filter) Object.assign(poList,{filter,items:[],cursor:null});
  openDialog('Supplier purchase orders','<form data-po-form="list"><div class="dialog-body"><div class="form-grid">'+
    input('filter','View',{value:poList.filter,list:[['open','Open orders'],['overdue','Past expected date'],['closed','Closed orders'],['all','All orders'],['needs','Low stock'],['incoming','Products on order'],['all-products','All store products']]})+
    input('q','Search supplier, order, invoice, or product',{value:poList.q,attrs:'maxlength="150"'})+'</div>'+
    '<button type="submit" class="btn secondary">Search</button><div data-po-results aria-live="polite">Loading…</div>'+poError+
    '</div><footer class="dialog-foot">'+(manager()?poBtn('New purchase order','new','','primary'):'')+btn('Done','close')+'</footer></form>',{size:'large'});
  return poLoad(dialog.querySelector('[data-po-form="list"]'));
}
async function poLoad(f, more=false) {
  const filter=f.elements.filter.value,q=f.elements.q.value.trim(),products=['needs','incoming','all-products'].includes(filter);
  if (poList.filter!==filter || poList.q!==q) more=false;
  Object.assign(poList,{filter,q});
  const n=++poGeneration,scope=poScope(),params=new URLSearchParams({filter:filter==='all-products'?'all':filter,q});
  if (more && poList.cursor) params.set(products?'after':'before',poList.cursor);
  const result=await call((products?'/api/replenishment?':'/api/purchase-orders?')+params);
  if (!f.isConnected || n!==poGeneration || scope!==poScope()) return;
  poList.items=more?poList.items.concat(result.items):result.items;
  poList.cursor=products?result.after:result.before;
  const items=poList.items;
  const table=products?'<div class="table-scroll"><table class="register-table"><thead><tr><th>Product</th><th>Available / owned</th><th>Reorder point</th><th>On order</th><th>Available + on order</th><th></th></tr></thead><tbody>'+
    items.map(p=>'<tr><th scope="row">'+esc(p.name)+'<small class="sub">'+esc(p.sku)+'</small></th><td>'+p.available+' / '+p.on_hand+'</td><td>'+(p.reorder_point??'—')+'</td>'+
      '<td>'+(p.on_order?poBtn(String(p.on_order),'for-sku',p.sku,'small-btn'):'0')+'</td><td>'+p.projected_available+'</td><td>'+
      (manager()?poBtn('Order','new',p.sku,'small-btn'):'')+'</td></tr>').join('')+'</tbody></table></div>':
    items.map(p=>'<button type="button" class="list-row" data-po="detail" data-id="'+esc(p.order_id)+'"><span class="row-main"><strong>'+esc(p.reference)+' · '+
      esc(p.supplier)+'</strong><small>'+esc(poStatus[p.status])+' · '+p.remaining+' of '+p.quantity+' outstanding'+(p.expected_date?' · '+(p.overdue?'past expected date ':'expected ')+esc(p.expected_date):'')+
      '</small></span>'+icon('chevron',16)+'</button>').join('');
  f.querySelector('[data-po-results]').innerHTML=(items.length?table:'<p>No matching '+(products?'store products.':'purchase orders.')+'</p>')+
    (poList.cursor?poBtn('More results','more'):'');
}
function poShowNew(sku='') {
  const d=poFields();
  openDialog('New internal purchase order','<form data-po-form="open"><div class="dialog-body"><div class="form-grid">'+
    input('reference','Internal order reference',{value:d.reference,required:true,hint:'Unique across the shop.'})+
    input('supplier','Supplier',{value:d.supplier,required:true})+input('expected_date','Expected date',{type:'date',value:d.expected_date})+
    input('location','Expected receiving location',{value:d.location})+'</div><h3>Products ordered</h3><div data-po-draft-lines></div>'+
    '<div class="form-grid">'+input('sku','Store SKU',{value:sku,attrs:'list="po-product-hints" autocomplete="off" maxlength="48"'})+'<datalist id="po-product-hints"></datalist>'+
    input('quantity','Order quantity',{type:'number',value:'1',attrs:'min="1" step="1"'})+
    input('cost','Expected cost per unit (€)',{attrs:'inputmode="decimal" placeholder="0.00"'})+'</div>'+
    poBtn('Add product line','add-line')+poError+'<p>Recording this order tracks the commitment internally. Place the order with the supplier separately.</p>'+
    '</div><footer class="dialog-foot">'+poBtn('Back','back')+'<button type="submit" class="btn primary">Record order</button></footer></form>',{size:'large'});
  poDraftLines(dialog.querySelector('[data-po-form="open"]'));
}
function poDraftLines(f) {
  const d=poFields();
  f.querySelector('[data-po-draft-lines]').innerHTML=d.lines.length?'<ul class="till-lines">'+d.lines.map((r,i)=>'<li class="till-line"><div><strong>'+esc(r.name)+
    '</strong><small>'+esc(r.sku)+' · '+r.quantity+' × '+money(r.unit_cost_cents)+'</small></div>'+poBtn('Remove','remove',String(i),'small-btn')+'</li>').join('')+'</ul>':'<p>Add the products listed on the supplier order.</p>';
}
async function poAdd(f) {
  const d=poFields(),sku=f.elements.sku.value.trim().toUpperCase(),quantity=Number(f.elements.quantity.value),cost=toCents(f.elements.cost.value);
  if (!sku || !Number.isSafeInteger(quantity) || quantity<1) throw Error('Enter a store SKU, whole order quantity and expected unit cost.');
  if (d.lines.some(r=>r.sku===sku)) throw Error('This product is already on the order.');
  const product=(await call('/api/products/'+encodeURIComponent(sku))).product;
  if (!f.isConnected || d!==poFields()) return;
  if (d.lines.some(r=>r.sku===product.sku)) throw Error('This product is already on the order.');
  d.lines.push({sku:product.sku,name:product.name,quantity,unit_cost_cents:cost});poSaveDraft(f);poDraftLines(f);
  f.elements.sku.value='';f.elements.quantity.value='1';f.elements.cost.value='';f.elements.sku.focus();
}
function poShow(data) {
  const o=data.order,financial='expected_cost_cents' in o;
  const rows=data.lines.map(r=>'<tr><th scope="row">'+esc(r.name)+'<small class="sub">'+esc(r.sku)+'</small></th><td>'+r.quantity+'</td><td>'+r.received+
    '</td><td>'+r.cancelled+'</td><td>'+r.remaining+'</td>'+(financial?'<td>'+money(r.unit_cost_cents)+'</td>':'')+'</tr>').join('');
  const history=data.history.map(h=>'<li class="till-line"><div><strong>'+esc(h.action==='delivery'?(h.linked_existing?'Matched receipt ':'Received ')+h.invoice_reference:'Cancelled order quantities')+
    '</strong><small>'+h.quantity+' units · '+esc(h.actor_name)+' · '+esc(dateFmt(h.created_at,true))+' · #'+h.event_id+'</small>'+
    '<small>'+esc(h.lines.map(l=>l.sku+' × '+l.quantity).join(', '))+'</small>'+
    '<small>'+esc([h.reason,h.match_note,h.variance_reason].filter(Boolean).join(' · '))+'</small>'+
    (h.copy_ids?'<details><summary>'+h.quantity+' of '+h.receipt_quantity+' receipt labels matched'+
      (financial?' · '+money(h.invoice_cost_cents)+' of '+money(h.receipt_total_cost_cents):'')+'</summary><p><code>'+
      h.copy_ids.map(esc).join('</code><br><code>')+'</code></p></details>':'')+
    (financial && h.variance_cents?'<small>Invoice cost difference '+money(h.variance_cents)+'</small>':'')+
    '</div>'+(h.lot_id?poBtn('Receipt & labels','lot',h.lot_id,'small-btn'):'')+'</li>').join('');
  openDialog(o.reference,'<div class="dialog-body" data-po-detail>'+details([['Supplier',o.supplier],['Order ID',o.order_id],['Status',poStatus[o.status]],
    ['Ordered by',o.actor_name+' · '+dateFmt(o.created_at,true)],['Expected location',o.location||'—'],['Expected date',o.expected_date||'—'],
    ...(financial?[['Expected total',money(o.expected_cost_cents)]]:[])])+
    '<div class="table-scroll"><table class="register-table"><thead><tr><th>Product</th><th>Ordered</th><th>Received</th><th>Cancelled</th><th>Remaining</th>'+
    (financial?'<th>Expected unit cost</th>':'')+'</tr></thead><tbody>'+rows+'</tbody></table></div>'+
    '<div class="detail-actions">'+(o.remaining?poBtn('Receive delivery','receive',o.order_id,'primary')+
      (manager()?poBtn('Match existing receipt','match',o.order_id)+poBtn('Cancel quantities','cancel',o.order_id):''):'')+'</div>'+
    '<h3>Order history</h3>'+(history?'<ul class="till-lines">'+history+'</ul>':'<p>No deliveries or cancellations recorded.</p>')+
    '</div><footer class="dialog-foot">'+poBtn('Orders','back')+btn('Done','close')+'</footer>',{size:'large'});
  poSessions.set(dialog.querySelector('[data-po-detail]'),data);
}
async function poDetail(id,origin) {
  const seq=++poGeneration,scope=poScope(),result=await call('/api/purchase-orders/detail?'+new URLSearchParams({order_id:id}));
  if (seq===poGeneration && scope===poScope() && (!origin||origin.isConnected)) poShow(result);
}
function poChange(data, action) {
  const o=data.order,receive=action==='receive',match=action==='match';
  const financial=manager(),lines=data.lines.filter(r=>r.remaining);
  const items=lines.map((r,i)=>'<tr data-po-line="'+i+'"><th scope="row">'+esc(r.name)+'<small class="sub">'+esc(r.sku)+' · '+r.remaining+' outstanding</small></th>'+
    '<td><input type="number" aria-label="Quantity for '+esc(r.sku)+'" name="qty'+i+'" min="0" max="'+r.remaining+'" step="1" value="0"></td>'+
    (receive?'<td><input aria-label="Invoice unit cost for '+esc(r.sku)+'" inputmode="decimal" name="cost'+i+'" value="'+
      (financial?(r.unit_cost_cents/100).toFixed(2):'')+'"></td><td><select name="class'+i+'" aria-label="Stock class for '+esc(r.sku)+'">'+
      '<option value="">Choose class</option><option value="used">Used · margin scheme</option><option value="new">New · normal VAT</option></select></td>':'')+'</tr>').join('');
  openDialog(match?'Match an existing receipt':receive?'Receive purchase order':'Cancel order quantities',
    '<form data-po-form="'+action+'"><div class="dialog-body"><p>'+esc(o.reference)+' · '+esc(o.supplier)+'</p>'+
    (match?input('existing_lot_id','Received lot ID',{required:true,attrs:'placeholder="LOT-…" maxlength="20"'})+
      poBtn('Preview receipt','preview')+'<div data-po-preview aria-live="polite"></div>'+
      input('match_note','Reason for matching this earlier receipt',{required:true,attrs:'maxlength="600"'}):
      (receive?'<div class="form-grid">'+input('invoice_reference','Supplier invoice reference',{required:true})+
        input('location','Actual receiving location',{required:true,value:o.location})+
        input('cost_mode','Enter invoice amounts as',{list:[['unit','Cost per unit'],['line','Line subtotals']],
          hint:'Line subtotals distribute any remaining cents across the individual units.'})+'</div>':'')+
      '<div class="table-scroll"><table class="register-table"><thead><tr><th>Product</th><th>Quantity</th>'+(receive?'<th data-po-cost-label>Invoice unit cost (€)</th><th>Stock class</th>':'')+
      '</tr></thead><tbody>'+items+'</tbody></table></div>'+poBtn('Use remaining quantities','fill')+
      (receive?input('total','Total cost of these invoice lines (€)',{required:true,attrs:'inputmode="decimal"',hint:'One receiving lot can contain up to 5,000 individual units.'}):
        input('reason','Cancellation reason',{required:true,attrs:'maxlength="600"'})))+
    ((receive||match)&&financial?input('variance_reason','Reason for changed unit costs',{attrs:'maxlength="600"'}):'')+
    poError+'</div><footer class="dialog-foot">'+poBtn('Back to order','detail',o.order_id)+
    '<button type="submit" class="btn primary" '+(match?'disabled':'')+'>'+(match?'Match reviewed receipt':receive?'Receive invoiced units':'Confirm cancellation')+
    '</button></footer></form>',{size:'large'});
  poSessions.set(dialog.querySelector('[data-po-form="'+action+'"]'),{data,lines,preview:null});
}
async function poPreview(f) {
  const session=poSessions.get(f),id=f.elements.existing_lot_id.value.trim().toUpperCase();
  const n=session.generation=(session.generation||0)+1;
  f.querySelector('button[type="submit"]').disabled=true;session.preview=null;
  const result=await call('/api/purchase-orders/detail?'+new URLSearchParams({order_id:session.data.order.order_id,lot_id:id}));
  if (!f.isConnected || session.generation!==n || f.elements.existing_lot_id.value.trim().toUpperCase()!==id) return;
  if (result.revision!==session.data.order.revision) throw Error('The order changed. Reopen it to review the remaining quantities.');
  const lot=result.lot,units=result.units,counts=new Map();
  let full=true;
  for (const u of units) {
    const count=(counts.get(u.sku)||0)+1;
    counts.set(u.sku,count);
    if(u.assigned_order||count>u.remaining) full=false;
  }
  session.preview=lot.lot_id;
  session.candidates=units;
  session.selected=new Set(full?units.map(u=>u.card_id):[]);
  f.querySelector('[data-po-preview]').innerHTML=details([['Supplier',lot.supplier],['Invoice',lot.reference],
    ['Receipt units',lot.copy_count],['Full receipt cost',money(lot.total_cost_cents)],['Received',dateFmt(lot.created_at,true)]])+
    '<h3>Labels for this order</h3>'+poBtn('Select first available up to order quantity','fill-match')+
    poBtn('Clear selection','clear-match')+
    (units.length>poCopyPageSize?input('copy_search','Find a label, product name or SKU',{attrs:'maxlength="100" autocomplete="off"'}):'')+
    '<div data-po-pages></div><div data-po-choices></div><p data-po-selected role="status"></p>';
  poFilterCopies(f,'');
  poMatchSelection(f);
}
const poCopyPageSize=60;
function poFilterCopies(f,query) {
  const session=poSessions.get(f),q=query.trim().toLowerCase();
  session.filtered=q?session.candidates.filter(u=>[u.card_id,u.sku,u.name].some(v=>v.toLowerCase().includes(q))):session.candidates;
  const total=session.filtered.length,ranges=[];
  for(let start=0;start<total;start+=poCopyPageSize)
    ranges.push('<option value="'+start+'">'+(start+1)+'–'+Math.min(total,start+poCopyPageSize)+'</option>');
  f.querySelector('[data-po-pages]').innerHTML=total>poCopyPageSize?
    '<label>Receipt labels <select name="copy_page">'+ranges.join('')+'</select></label>':'';
  poRenderCopies(f,0);
}
function poRenderCopies(f,start) {
  const session=poSessions.get(f);
  session.start=start;
  f.querySelector('[data-po-choices]').innerHTML=session.filtered.slice(start,start+poCopyPageSize).map(u=>
    '<label class="credit-check"><input type="checkbox" data-po-copy value="'+esc(u.card_id)+'" '+
    (u.assigned_order||!u.remaining?'disabled':session.selected.has(u.card_id)?'checked':'')+'> <code>'+esc(u.card_id)+
    '</code> · '+esc(u.name)+(u.sku?' · '+esc(u.sku):'')+' · '+money(u.cost_cents)+
    (u.assigned_order?' · matched to '+esc(u.assigned_order):!u.remaining?' · outside remaining order':
      ' · '+u.remaining+' outstanding')+'</label>').join('')||'<p>No matching receipt labels.</p>';
}
function poMatchSelection(f,action) {
  const session=poSessions.get(f),counts=new Map(),ids=[];
  if(action==='clear'||action==='fill') session.selected.clear();
  let cost=0,over=false;
  for (const unit of session.candidates) {
    if (unit.assigned_order || !unit.remaining) continue;
    const used=counts.get(unit.sku)||0;
    if (action==='fill' && used<unit.remaining) session.selected.add(unit.card_id);
    if (session.selected.has(unit.card_id)) {
      counts.set(unit.sku,used+1);
      if (used+1>unit.remaining) over=true;
      ids.push(unit.card_id);cost+=unit.cost_cents;
    }
  }
  if(action) poRenderCopies(f,session.start);
  f.querySelector('[data-po-selected]').textContent=over?'Selected quantities exceed the outstanding order.':
    ids.length+' selected · '+money(cost);
  f.querySelector('button[type="submit"]').disabled=over||!ids.length;
  return over?[]:ids;
}
async function poSubmit(f) {
  const action=f.dataset.poForm;
  if (action==='list') return poLoad(f);
  let payload,endpoint;
  if (action==='open') {
    poSaveDraft(f);const d=poFields();
    if (!d.lines.length || f.elements.sku.value.trim()) throw Error('Add the product line before recording the order.');
    payload={reference:d.reference,supplier:d.supplier,expected_date:d.expected_date,location:d.location,
      lines:d.lines.map(({sku,quantity,unit_cost_cents})=>({sku,quantity,unit_cost_cents}))};endpoint='open_purchase_order';
  } else {
    const {data,lines,preview}=poSessions.get(f);
    payload={order_id:data.order.order_id,revision:data.order.revision};
    endpoint=action==='cancel'?'cancel_purchase_lines':'receive_purchase_order';
    if (action==='match') {
      if (preview!==f.elements.existing_lot_id.value.trim().toUpperCase()) throw Error('Preview the receipt before matching.');
      const ids=poMatchSelection(f);
      if (!ids.length) throw Error('Choose receipt labels within the outstanding quantities.');
      Object.assign(payload,{existing_lot_id:preview,copy_ids:ids,match_note:f.elements.match_note.value,variance_reason:f.elements.variance_reason.value});
    } else {
      const chosen=[];
      const costKey=f.elements.cost_mode?.value==='line'?'line_cost_cents':'unit_cost_cents';
      lines.forEach((r,i)=>{
        const quantity=Number(f.elements['qty'+i].value);
        if (!Number.isSafeInteger(quantity)||quantity<0||quantity>r.remaining) throw Error('Choose quantities within the outstanding order.');
        if (quantity) {
          const stockClass=f.elements['class'+i]?.value;
          if (action==='receive' && !['used','new'].includes(stockClass)) throw Error('Choose the stock class for each received product.');
          chosen.push({sku:r.sku,quantity,...(action==='receive'?{[costKey]:toCents(f.elements['cost'+i].value),stock_class:stockClass}:{})});
        }
      });
      if (!chosen.length) throw Error('Enter the quantities physically received or cancelled.');
      payload.lines=chosen;
      if (action==='cancel') payload.reason=f.elements.reason.value;
      else Object.assign(payload,{invoice_reference:f.elements.invoice_reference.value,location:f.elements.location.value,
        total_cost_cents:toCents(f.elements.total.value),variance_reason:f.elements.variance_reason?.value||''});
    }
  }
  const res=await call('/api/actions/'+endpoint,payload,tokenFor('po:'+poScope()+':'+endpoint+':'+(payload.order_id||'new'),payload));
  if (action==='open') {
    try {sessionStorage.removeItem('po-draft:'+poScope());} catch {}
    poDraft={};
  }
  if (document.getElementById('product-list')) await mountProducts();
  if (f.isConnected) await poDetail(res.order_id,f);
}
document.addEventListener('click',async e=>{
  const b=e.target.closest('[data-po],[data-act="purchase-orders"]');
  if (!b) return;
  const act=b.dataset.po,f=b.closest('form'),id=b.dataset.id;
  try {
    if (b.dataset.act==='purchase-orders'||act==='back') return await poDesk();
    if (act==='for-sku') {poList.q=id;return await poDesk('open');}
    if (act==='new') return poShowNew(id);
    if (act==='add-line') return await poAdd(f);
    if (act==='remove') {poFields().lines.splice(Number(id),1);poSaveDraft(f);return poDraftLines(f);}
    if (act==='more') return await poLoad(f,true);
    if (act==='detail') return await poDetail(id,b);
    if (act==='lot') {const r=await call('/api/receiving/lots/'+encodeURIComponent(id));if (b.isConnected) showReceivedLot(r.lot);return;}
    if (['receive','cancel','match'].includes(act)) return poChange(poSessions.get(b.closest('[data-po-detail]')),act);
    if (act==='fill') {poSessions.get(f).lines.forEach((r,i)=>f.elements['qty'+i].value=r.remaining);return;}
    if (act==='preview') return await poPreview(f);
    if (act==='fill-match'||act==='clear-match') return poMatchSelection(f,act==='fill-match'?'fill':'clear');
  } catch(error) {if (f?.querySelector('.form-error')) formError(f,error.message);else toast(error.message);}
});
document.addEventListener('input',async e=>{
  const f=e.target.closest('[data-po-form]');
  if (!f) return;
  if (f.dataset.poForm==='receive' && e.target.name==='cost_mode') {
    const label=e.target.value==='line'?'Invoice line subtotal':'Invoice unit cost';
    f.querySelector('[data-po-cost-label]').textContent=label+' (€)';
    poSessions.get(f).lines.forEach((r,i)=>{
      const cost=f.elements['cost'+i];
      cost.value='';cost.setAttribute('aria-label',label+' for '+r.sku);
    });
  } else if (f.dataset.poForm==='match' && e.target.name==='existing_lot_id') {
    const session=poSessions.get(f);
    session.preview=null;session.generation=(session.generation||0)+1;
    f.querySelector('button[type="submit"]').disabled=true;f.querySelector('[data-po-preview]').textContent='';
  } else if (f.dataset.poForm==='match' && e.target.matches('[data-po-copy]')) {
    const selected=poSessions.get(f).selected;
    if(e.target.checked) selected.add(e.target.value); else selected.delete(e.target.value);
    poMatchSelection(f);
  } else if (f.dataset.poForm==='match' && e.target.name==='copy_page') {
    poRenderCopies(f,Number(e.target.value));
  } else if (f.dataset.poForm==='match' && e.target.name==='copy_search') {
    poFilterCopies(f,e.target.value);
  } else if (f.dataset.poForm==='open') {
    poSaveDraft(f);
    if (e.target.name==='sku' && e.target.value.trim().length>=2) {
      const q=e.target.value.trim(),n=++poGeneration;
      try {
        const r=await call('/api/products?'+new URLSearchParams({q}));
        if (f.isConnected && n===poGeneration) f.querySelector('datalist').innerHTML=r.products.map(p=>'<option value="'+esc(p.sku)+'">'+esc(p.name)+'</option>').join('');
      } catch {}
    }
  }
});
document.addEventListener('keydown',e=>{
  if(e.key==='Enter' && e.target.name==='copy_search' && e.target.closest('[data-po-form="match"]')) e.preventDefault();
});
document.addEventListener('submit',async e=>{
  const f=e.target;
  if (!f.dataset.poForm) return;
  e.preventDefault();if (f.dataset.busy) return;
  f.dataset.busy='1';const b=f.querySelector('[type="submit"]');b.disabled=true;f.querySelector('.form-error').hidden=true;
  try {await poSubmit(f);} catch(error) {formError(f,error.message);}
  finally {delete f.dataset.busy;b.disabled=false;}
});
