'use strict';

const fulfillmentStatuses = {waiting:'Awaiting pick',picking:'Picking',packed:'Ready for handover',
  dispatched:'Handover recorded',external:'Channel reports fulfilled',older:'Earlier sale · handover unknown',
  archived:'Earlier sale archived',review:'Needs review'};
const fulfillmentTypes = {carrier:'Carrier dispatch',collection:'Customer collection',delivery:'Shop delivery'};
const fulfillmentActions = {include:'Included for picking',archive:'Archived earlier sale',pick:'Scanned for packing',dispatch:'Recorded handover'};
let fulfillmentList = {}, fulfillmentGeneration = 0;
const fulfillmentDialogs = new WeakMap();
const postagePreviews = new WeakMap();

function fulfillmentScope() {
  return (state.demo ? 'demo:' : 'store:') + state.user.id;
}
function fulfillmentButton(text,action,id='',style='secondary') {
  return '<button type="button" class="btn '+style+'" data-fulfill="'+esc(action)+'" data-group="'+esc(id)+'">'+esc(text)+'</button>';
}
function fulfillmentView() {
  if (fulfillmentList.scope !== fulfillmentScope()) {
    fulfillmentList = {scope:fulfillmentScope(),filter:'work',q:'',items:[],before:null};
  }
  return heading('Order fulfillment','Pick and hand over paid external sales.',fulfillmentButton('Refresh worklist','refresh') + (manager()?fulfillmentButton('Shipping rates','rates'):'')) +
    '<div id="fulfillment-activation" aria-live="polite"></div>' +
    section('Paid orders','<form id="fulfillment-list" class="pickup-toolbar">'+
      input('filter','Worklist',{value:fulfillmentList.filter,list:[['work','Pick and hand over'],['review','Needs review'],
        ['older','Earlier sales'],['history','Handover and archive history'],['all','All paid sales']]})+
      input('q','Find channel, order, or inventory ID',{value:fulfillmentList.q,attrs:'maxlength="120"'})+
      '<button class="btn secondary" type="submit">Search</button></form>'+
      '<div id="fulfillment-results" aria-live="polite">Loading paid orders…</div>');
}
async function mountFulfillment(more=false) {
  const f=document.getElementById('fulfillment-list'), target=document.getElementById('fulfillment-results');
  if (!f || !target) return;
  const filter=f.elements.filter.value, q=f.elements.q.value.trim(), generation=++fulfillmentGeneration;
  if (fulfillmentList.q!==q || fulfillmentList.filter!==filter) more=false;
  Object.assign(fulfillmentList,{filter,q});
  const params=new URLSearchParams({filter,q});
  if (more && fulfillmentList.before) params.set('before',fulfillmentList.before);
  let data;
  try { data=await call('/api/fulfillment?'+params); }
  catch(error) {
    if (generation===fulfillmentGeneration && target.isConnected) target.textContent=error.message;
    return;
  }
  if (generation!==fulfillmentGeneration || !target.isConnected) return;
  fulfillmentList.items=more ? fulfillmentList.items.concat(data.items) : data.items;
  fulfillmentList.before=data.before;
  const a=document.getElementById('fulfillment-activation');
  if (a) a.innerHTML=data.activation?'<p>Tracking since '+esc(dateFmt(data.activation.created_at,true))+' · '+esc(data.activation.actor_name)+'</p>':
    '<div class="notice"><p>Earlier sales have unknown handover status. Start tracking to create a pick list for new paid sales.</p>'+
    (manager()?fulfillmentButton('Start tracking new sales','enable'):'<p>A manager can start tracking.</p>')+'</div>';
  target.innerHTML=fulfillmentList.items.map(g=>'<button type="button" class="list-row" data-fulfill="detail" data-group="'+esc(g.group_id)+'">'+
    '<span class="row-icon">'+icon('cards')+'</span><span class="row-main"><strong>'+esc(g.channel)+' · '+esc(g.reference)+'</strong>'+
    '<small>'+esc(fulfillmentStatuses[g.status])+' · '+g.picked+'/'+g.units+' scanned · '+esc(dateFmt(g.sold_at,true))+'</small>'+
    (g.reason?'<small>'+esc(g.reason)+'</small>':'')+'</span>'+icon('chevron',15)+'</button>').join('') ||
    '<p class="till-empty">No paid orders match this worklist.</p>';
  if (data.before) target.insertAdjacentHTML('beforeend',fulfillmentButton('Earlier orders','more'));
}

function fulfillmentEnable() {
  openDialog('Start tracking new sales','<form data-fulfillment-form="enable"><div class="dialog-body">'+
    '<p>Paid external sales received after this point enter the pick list. Earlier sales remain available for a manager to check and include or archive.</p>'+
    '<div class="form-error" role="alert" hidden></div></div><footer class="dialog-foot">'+btn('Cancel','close')+
    '<button type="submit" class="btn primary">Start tracking</button></footer></form>');
}
function fulfillmentHistory(history) {
  return history.length?'<ul class="till-lines">'+history.map(v=>'<li class="till-line"><div><strong>'+esc(fulfillmentActions[v.action])+
    '</strong><small>'+esc(v.actor_name)+' · '+esc(dateFmt(v.created_at,true))+' · #'+v.event_id+'</small><small>'+
    esc([v.card_id,fulfillmentTypes[v.handover],v.method,v.tracking,v.note].filter(Boolean).join(' · '))+'</small></div></li>').join('')+
    '</ul>':'<p>No local picking or handover has been recorded.</p>';
}
function fulfillmentUnitStatus(unit,status) {
  if (unit.returned) return 'Returned';
  if (unit.dispatched) return 'Handover recorded';
  if (status==='external') return 'Channel reports fulfilled';
  if (status==='older'||status==='archived') return 'Handover unknown';
  if (status==='review') return unit.picked?'Scanned · needs review':'Needs review';
  return unit.picked?'Scanned':'To locate';
}
function checkoutPostage(record) {
  if (record.charged_money) return record.charged_money.amount+' '+record.charged_money.currency;
  return record.charged_cents == null?'Unknown':money(record.charged_cents);
}
function postageSummary(check) {
  if (!check) return '';
  const billed=checkoutPostage(check);
  return (check.membership_changed?'<p class="till-warning">The paid copies changed after this check. Reweigh the parcel.</p>':'')+
    details([['Packed weight',check.weight_g+' g'],['Destination',check.country],
    ['Packed parcel rate',money(check.amount_cents)+' · '+check.basis],['Charged at checkout',billed],
    ...(check.charge_source?[['Charge source',check.charge_source]]:[])]);
}
function packingPostage(data) {
  const delivery=data.delivery || {}, saved=data.postage_check;
  if (delivery.mode==='pickup') return '<p>Customer pickup · no carrier postage.</p>';
  const checking=data.activation && ['waiting','picking','packed'].includes(data.group.status);
  if (!checking && !saved && !delivery.mode && !delivery.charged_money) return '';
  const domestic=['FI','AX'].includes(delivery.country || saved?.country || '');
  return '<h3>Parcel postage</h3>'+(saved?postageSummary(saved):
    ((delivery.charged_cents!=null || delivery.charged_money)?details([['Charged at checkout',checkoutPostage(delivery)+' · '+delivery.source]]):'')) +
    (checking?'<details><summary>Check a carrier shipment</summary><form data-fulfillment-form="postage"><div class="form-grid">'+
      input('country','Destination country code',{required:true,value:delivery.country || saved?.country || '',
        attrs:'maxlength="2" pattern="[A-Za-z]{2}" '+(delivery.country?'readonly':''),hint:'Use AX for Åland.'})+
      input('weight_g','Actual packed weight (g)',{type:'number',required:true,attrs:'min="1" step="1"'})+
      '<div data-domestic-postage '+(domestic?'':'hidden')+'>'+
      input('domestic_source','Postage cost source',{list:[['','Select a source'],['shipit','Shipit account · Posti quote'],['posti','Posti receipt or invoice']]})+
      input('domestic_cost','Actual parcel price including VAT (€)',{...eur,required:false,
        hint:'Use the amount for this destination, measured weight and outside dimensions; include any booked extras.'})+'</div>'+
      (delivery.charged_cents==null && !delivery.charged_money?input('charged','Shipping on the original receipt (€)',{...eur,required:false,
        hint:'Leave blank if the amount is unknown.'}):'')+
      '</div><p role="status" data-postage-preview></p><button class="btn secondary" type="submit">Check packed rate</button></form></details>':'');
}
async function editParcelRates() {
  const scope=fulfillmentScope(), rates=await call('/api/fulfillment/rates');
  if (scope!==fulfillmentScope()) return;
  const options=Object.keys(rates.countries).sort();
  const table=options.map(c=>'<li>'+esc(c)+' · '+esc(rates.countries[c].map(b=>b.max_g+' g / '+money(b.amount_cents)).join(', '))+'</li>').join('');
  openDialog('International shipping rates','<form data-fulfillment-form="rates"><div class="dialog-body">'+
    (table?'<ul>'+table+'</ul>':'<p>No international destinations have rates yet.</p>')+
    input('country','Destination country code',{required:true,attrs:'maxlength="2" pattern="[A-Za-z]{2}"'})+
    '<label>Weight bands<textarea name="bands" rows="5"></textarea><small>Enter one maximum weight in grams and euro price per line, separated by a space. An empty list removes the destination.</small></label>'+
    '<div class="form-error" role="alert" hidden></div></div><footer class="dialog-foot">'+btn('Cancel','close')+
    '<button class="btn primary" type="submit">Save rates</button></footer></form>');
  const f=dialog.querySelector('[data-fulfillment-form="rates"]');
  f.dataset.revision=String(rates.revision);
  f.elements.country.addEventListener('input',()=>{
    f.elements.bands.value=(rates.countries[f.elements.country.value.trim().toUpperCase()] || [])
      .map(b=>b.max_g+' '+(b.amount_cents/100).toFixed(2)).join('\n');
  });
}
function internationalBands(raw) {
  return raw.trim()?raw.trim().split(/\r?\n/).map(line=>{
    const match=/^([1-9][0-9]*)\s+(\d+(?:[.,]\d{1,2})?)$/.exec(line.trim());
    if (!match) throw Error('Enter the maximum weight and price on each line.');
    return {max_g:Number(match[1]),amount_cents:toCents(match[2])};
  }):[];
}
function showFulfillment(data) {
  const g=data.group, rows=data.units.map(u=>'<li class="till-line"><div><strong>'+esc(u.name)+'</strong><small>'+
    esc([u.set_name,u.number?('#'+u.number):'',u.cert_number?('Cert. '+u.cert_number):''].filter(Boolean).join(' · '))+'</small>'+
    '<code>'+esc(u.card_id)+'</code><small>'+esc(u.location || 'No recorded location')+' · '+esc(u.reference)+' · sale #'+u.sale_id+
    '</small></div><strong>'+esc(fulfillmentUnitStatus(u,g.status))+'</strong></li>').join('');
  let form='';
  if (data.activation && ['waiting','picking'].includes(g.status)) {
    form='<form data-fulfillment-form="pick">'+input('code','Scan the copy QR or enter its full inventory ID',{required:true,attrs:'autocomplete="off" autofocus'})+
      '<button type="submit" class="btn primary">Confirm copy for packing</button>'+liveLabelField('code')+'</form>';
  } else if (data.activation && g.status==='packed') {
    form='<form data-fulfillment-form="dispatch"><div class="form-grid">'+
      input('handover','Handover type',{list:Object.entries(fulfillmentTypes)})+
      input('method','Carrier, pickup desk, or delivery method',{required:true,attrs:'maxlength="80"'})+
      input('tracking','Tracking or collection reference',{attrs:'maxlength="120"',wide:true,
        hint:'Use a tracking number or collection code. Keep customer names, addresses and contact details in the sales channel.'})+
      (g.other_count?'<label><input type="checkbox" name="other_checked" required> I checked the '+g.other_count+' other channel line(s) before handover.</label>':'')+
      '</div><button type="submit" class="btn primary">Record physical handover</button></form>';
  } else if (data.activation && g.status==='older' && manager()) {
    const options=[['include','Confirmed still awaiting pickup or dispatch']];
    if (g.legacy===g.units) options.push(['archive','Archive outside the tracked handover period']);
    form='<form data-fulfillment-form="legacy">'+
      (g.legacy<g.units?'<p>This order also contains tracked units. Confirm the earlier copies are still physically present before picking.</p>':'')+
      input('action','Review earlier sale',{list:options})+
      input('note','Review reference or reason',{required:true,attrs:'maxlength="300"',hint:'Use an internal reference without customer details.'})+
      '<button type="submit" class="btn primary">Save review</button></form>';
  }
  openDialog('Order '+g.reference,'<div class="dialog-body" data-fulfillment-detail>'+
    details([['Channel',g.channel],['Status',fulfillmentStatuses[g.status]],['First paid sale',dateFmt(g.sold_at,true)],
      ['Copies scanned',g.picked+' / '+g.units]])+
    (g.reason?'<p class="till-warning" role="status">'+esc(g.reason)+'</p>':'')+
    (g.other_count?'<p>'+g.other_count+' other channel line(s) are outside this register.</p>':'')+
    '<h3>Paid copies</h3><ul class="till-lines">'+rows+'</ul>'+form+packingPostage(data)+
    '<div class="form-error" role="alert" hidden></div><h3>Handover history</h3>'+fulfillmentHistory(data.history)+
    '</div><footer class="dialog-foot">'+fulfillmentButton('Refresh order','detail',g.group_id)+btn('Done','close')+'</footer>',
    {size:'large',kicker:g.channel});
  const body=dialog.querySelector('[data-fulfillment-detail]');
  fulfillmentDialogs.set(body,data);
  body.querySelector('input[name="code"]')?.focus();
}
async function openFulfillment(group,origin) {
  const scope=fulfillmentScope(), uniq=++fulfillmentGeneration;
  const data=await call('/api/fulfillment/detail?'+new URLSearchParams({group_id:group}));
  if (scope===fulfillmentScope() && uniq===fulfillmentGeneration && (!origin || origin.isConnected)) showFulfillment(data);
}
async function submitFulfillment(f) {
  const kind=f.dataset.fulfillmentForm;
  if (kind==='rates') {
    const p={revision:Number(f.dataset.revision),country:f.elements.country.value.toUpperCase(),bands:internationalBands(f.elements.bands.value)};
    await call('/api/actions/set_parcel_rates',p,tokenFor('parcel-rates:'+fulfillmentScope(),p));
    if (f.isConnected) dialog.close();
    return;
  }
  if (kind==='enable') {
    await call('/api/actions/enable_fulfillment',{},tokenFor('fulfillment-enable:'+fulfillmentScope(),{}));
    if (f.isConnected) dialog.close();
    await mountFulfillment();
    return;
  }
  const body=f.closest('[data-fulfillment-detail]'), data=fulfillmentDialogs.get(body);
  const payload={group_id:data.group.group_id,revision:data.revision,action:kind};
  if (kind==='postage') {
    const country=f.elements.country.value.toUpperCase(), weight=Number(f.elements.weight_g.value);
    const entered=f.elements.charged?.value, charged=entered?toCents(entered):null;
    const domestic=['FI','AX'].includes(country);
    const source=domestic?f.elements.domestic_source.value:'';
    const cost=domestic?toCents(f.elements.domestic_cost.value):null;
    if(domestic && !source) throw Error('Select the source of the domestic Posti price.');
    const extra=domestic?{domestic_source:source,domestic_cents:cost}:{};
    const key=JSON.stringify([country,weight,charged,source,cost]);
    let preview=postagePreviews.get(f);
    if (!preview || preview.key!==key) {
      const rate=await call('/api/fulfillment/postage?'+new URLSearchParams({country,weight_g:String(weight),...extra}));
      if (!f.isConnected) return;
      preview={key,rate}; postagePreviews.set(f,preview);
      f.querySelector('[data-postage-preview]').textContent=rate.basis+' · '+money(rate.amount_cents)+
        '. Saving this check records the measurement. The customer payment stays the same.';
      f.querySelector('button[type="submit"]').textContent='Record postage check';
      return;
    }
    Object.assign(payload,{handover:'carrier',country,weight_g:weight,charged_cents:charged,
      expected_cents:preview.rate.amount_cents,rate_revision:preview.rate.rate_revision,...extra});
  }
  if (kind==='legacy') Object.assign(payload,{action:f.elements.action.value,note:f.elements.note.value});
  if (kind==='pick') payload.card_id=shelfCardId(f.elements.code.value);
  if (kind==='dispatch') Object.assign(payload,{handover:f.elements.handover.value,method:f.elements.method.value,
    tracking:f.elements.tracking.value,other_checked:!!f.elements.other_checked?.checked});
  await call('/api/actions/work_fulfillment',payload,tokenFor('fulfillment:'+fulfillmentScope()+':'+payload.group_id,payload));
  await mountFulfillment();
  if (body.isConnected && dialog.open) await openFulfillment(payload.group_id,body);
}
document.addEventListener('submit',async e=>{
  const f=e.target;
  if (f.id==='fulfillment-list') {e.preventDefault();await mountFulfillment();return;}
  if (!f.dataset.fulfillmentForm) return;
  e.preventDefault();
  if (f.dataset.busy) return;
  f.dataset.busy='1';
  const button=f.querySelector('button[type="submit"]'),err=f.closest('[data-fulfillment-detail]')?.querySelector('.form-error') || f.querySelector('.form-error');
  button.disabled=true;
  err.hidden=true;
  try { await submitFulfillment(f); }
  catch(error) { err.textContent=error.message;err.hidden=false; }
  finally { delete f.dataset.busy;button.disabled=false; }
});
document.addEventListener('input', e=>{
  const f=e.target.form;
  if (f?.dataset.fulfillmentForm!=='postage') return;
  f.querySelector('[data-domestic-postage]').hidden=!['FI','AX'].includes(f.elements.country.value.trim().toUpperCase());
  postagePreviews.delete(f);
  f.querySelector('[data-postage-preview]').textContent='';
  f.querySelector('button[type="submit"]').textContent='Check packed rate';
});
document.addEventListener('click',async e=>{
  const b=e.target.closest('[data-fulfill],[data-act="fulfillment"]');
  if (!b) return;
  try {
    if (b.dataset.act==='fulfillment') setView('fulfillment');
    else if (b.dataset.fulfill==='enable') fulfillmentEnable();
    else if (b.dataset.fulfill==='rates') await editParcelRates();
    else if (b.dataset.fulfill==='detail') await openFulfillment(b.dataset.group,b);
    else await mountFulfillment(b.dataset.fulfill==='more');
  } catch(error) { toast(error.message); }
});
