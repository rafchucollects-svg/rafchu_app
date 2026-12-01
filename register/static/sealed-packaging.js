'use strict';

const packageMemory = new Map();
const packageScope = () => ['keep.packaging',state.demo?'demo':'store',state.user.id].join('.');
function pendingPackageOpening(key=packageScope()) {
  try { return packageMemory.get(key) || JSON.parse(sessionStorage.getItem(key)); }
  catch { return null; }
}
function savePackageOpening(key, value) {
  if (value) packageMemory.set(key,value); else packageMemory.delete(key);
  try {
    if (value) sessionStorage.setItem(key,JSON.stringify(value)); else sessionStorage.removeItem(key);
  } catch { /* The current tab can still retry an uncertain response. */ }
  const recover=document.querySelector('[data-act="package-retry"]');
  if (recover && state.user && key===packageScope()) recover.hidden=!value;
}

function packagingFields(p) {
  return input('package_level','Packaging',{value:p?.package_level || '',list:[
    ['','Unspecified'],['pack','Pack'],['box','Box'],['case','Case']]}) +
    input('contents_sku','Contents SKU',{value:p?.contents_sku || '',attrs:'maxlength="48" list="packaging-suggestions" autocomplete="off"',
      hint:'Create the inner product first. A case contains boxes and a box contains packs.'}) +
    '<datalist id="packaging-suggestions"></datalist>' +
    input('contents_quantity','Units inside one container',{type:'number',value:p?.contents_quantity || '',
      attrs:'min="1" max="'+lotUnitLimit+'" step="1"'});
}
function packagingValues(f) {
  const level = f.elements.kind.value==='sealed' ? f.elements.package_level.value : '';
  const sku = ['box','case'].includes(level) ? f.elements.contents_sku.value.trim().toUpperCase() : '';
  return {package_level:level, contents_sku:sku, contents_quantity:sku?Number(f.elements.contents_quantity.value):null};
}
function bindPackagingFields(f) {
  const {kind,package_level:level,contents_sku:sku,contents_quantity:quantity}=f.elements;
  const choices=f.querySelector('#packaging-suggestions');
  let sequence=0, timer;
  function suggestions() {
    clearTimeout(timer);
    const seq=++sequence;
    choices.replaceChildren();
    if (sku.disabled) return;
    timer=setTimeout(async()=>{
      try {
        const child=level.value==='case'?'box':'pack';
        const result=await call('/api/products?'+new URLSearchParams({q:sku.value.trim()}));
        if (!f.isConnected || seq!==sequence) return;
        choices.replaceChildren(...result.products.filter(p=>p.package_level===child).map(p=>new Option(p.name,p.sku)));
      } catch { /* A registered SKU can also be entered directly. */ }
    },160);
  }
  function sync() {
    const sealed=kind.value==='sealed', container=sealed && ['box','case'].includes(level.value);
    for (const [field,visible] of [[level,sealed],[sku,container],[quantity,container]]) {
      field.disabled=!visible;
      field.closest('label').hidden=!visible;
    }
    quantity.required=container && Boolean(sku.value.trim());
    suggestions();
  }
  kind.addEventListener('change',sync); level.addEventListener('change',sync);
  sku.addEventListener('input',sync); sync();
}

function allocationSummary(total, quantity) {
  const low=Math.floor(total/quantity), remainder=total%quantity;
  return (quantity-remainder)+' × '+money(low)+(remainder?' and '+remainder+' × '+money(low+1):'');
}
function packagingHistory(card) {
  const p=card.packaging, history=p.lineage;
  if (!history) return '';
  const steps=history.chain||[], children=history.children||[];
  if (steps.length<2 && !children.length && !p.contents_sku) return '';
  const facts=[
    ...(card.status!=='opened' && p.contents_sku ? [['Contents',p.contents_quantity+' × '+p.contents_sku]] : []),
    ...(history.supplier ? [['Supplier',history.supplier]] : []),
  ];
  return '<h3 class="detail-h">Packaging &amp; cost</h3>'+(facts.length ? details(facts) : '')+
    (steps.length>1?'<ol>'+steps.map(unit=>'<li>'+esc(unit.sku)+' · '+money(unit.cost_cents)+' · '+
    (unit.card_id===card.id?'<code>'+esc(unit.card_id)+'</code>':
      btn(unit.card_id,'detail','','small-btn','data-id="'+esc(unit.card_id)+'"'))+'</li>').join('')+'</ol>':'')+
    (history.lot_id ? btn('Supplier receipt','lot-view','','small-btn','data-lot="'+esc(history.lot_id)+'"') : '')+
    (children.length ? ' '+btn('View '+children.length+' unpacked units','package-children','box','small-btn','data-id="'+esc(card.id)+'"') : '');
}
function showPackageChildren(parentId,children,total,sku) {
  const costs=new Map();
  for(const child of children) costs.set(child.cost_cents,(costs.get(child.cost_cents)||0)+1);
  const allocation=[...costs.entries()].sort((a,b)=>a[0]-b[0]).map(([cost,count])=>count+' × '+money(cost)).join(' and ');
  openDialog('Unpacked units','<div class="dialog-body">'+details([['Container',parentId],
    ['Units created',sku?children.length+' × '+sku:children.length],['Cost allocated',money(total)],['Unit costs',allocation]])+
    (children.length>lotPageSize?'<label>Units <select data-package-range>'+lotRanges(children.length)+'</select></label>':'')+
    '<div data-package-list></div><a class="btn secondary" data-package-print target="_blank" rel="noopener">Print QR labels for these units</a></div>'+
    '<footer class="dialog-foot">'+btn('Container record','detail','','secondary','data-id="'+esc(parentId)+'"')+btn('Done','close','','primary')+'</footer>',
    {size:'large'});
  function show(start) {
    dialog.querySelector('[data-package-list]').innerHTML=lotCopyList(children,start);
    const ids=children.slice(start,start+lotPageSize).map(unit=>unit.card_id);
    dialog.querySelector('[data-package-print]').href='/labels?ids='+encodeURIComponent(ids.join(','));
  }
  dialog.querySelector('[data-package-range]')?.addEventListener('change',event=>show(Number(event.target.value)));
  show(0);
}

function choosePackage(sku) {
  openDialog('Choose the container to open','<form data-package-choose><div class="dialog-body"><div class="form-grid">'+
    input('id','Scan or enter the container’s Keep ID',{...required,wide:true,attrs:'autofocus autocomplete="off" spellcheck="false"'})+
    '</div><button class="btn secondary" type="submit">Review scanned container</button><div class="form-error" role="alert" hidden></div>'+
    '<h3>Available units</h3><div data-package-units aria-live="polite"></div></div></form>',{kicker:sku,size:'large'});
  const f=dialog.querySelector('[data-package-choose]'), box=f.querySelector('[data-package-units]');
  let seq=0;
  async function load(page) {
    const revision=++seq;
    box.textContent='Loading units…';
    try {
      const query=new URLSearchParams({product_sku:sku,status:'in_stock',page:String(page)});
      const data=await call('/api/inventory?'+query);
      if (!f.isConnected || revision!==seq) return;
      const rows=data.cards.map(c=>'<tr><th scope="row"><code>'+esc(c.id)+'</code></th><td>'+esc(c.location)+
        '</td><td>'+money(c.cost_cents)+'</td><td>'+(c.stock_class==='consigned'?'Consigned':
        btn('Review','package-review','box','small-btn','data-id="'+esc(c.id)+'" data-sku="'+esc(sku)+'"'))+'</td></tr>').join('');
      box.innerHTML=rows?'<div class="table-scroll"><table class="register-table"><thead><tr><th>Keep ID</th><th>Location</th><th>Cost</th><th></th></tr></thead><tbody>'+
        rows+'</tbody></table></div>':'<p>No unopened units are available.</p>';
      if(data.pages>1) box.innerHTML+='<div class="detail-actions">'+
        (data.page>1?'<button type="button" class="small-btn" data-package-page="'+(data.page-1)+'">Previous</button>':'')+
        '<span>Page '+data.page+' / '+data.pages+'</span>'+
        (data.page<data.pages?'<button type="button" class="small-btn" data-package-page="'+(data.page+1)+'">Next</button>':'')+'</div>';
    } catch(error) { if (f.isConnected && revision===seq) box.textContent=error.message; }
  }
  box.addEventListener('click',event=>{
    const button=event.target.closest('[data-package-page]');
    if(button) load(Number(button.dataset.packagePage));
  });
  f.addEventListener('submit',async event=>{
    event.preventDefault();
    try {await reviewPackage(shelfCardId(f.elements.id.value),sku);}
    catch(error){formError(f,error.message);}
  });
  load(1);
}
async function reviewPackage(id, sku) {
  const c=await lookupCopy(id), p=c.packaging;
  if (sku && c.product_sku!==sku) throw Error('That unit belongs to another SKU. Scan the intended container.');
  if (!p?.contents_sku || !p.contents_quantity) throw Error('Define the contents SKU and quantity on this sealed product first.');
  if (c.status!=='in_stock' || c.stock_class==='consigned') throw Error('Choose an available shop-owned container.');
  const body={card_id:c.id,expected_stock_event:c.scan_stock_event,expected_contents_sku:p.contents_sku,expected_quantity:p.contents_quantity};
  openDialog('Open '+p.package_level,'<form data-package-open><div class="dialog-body">'+details([
    ['Container',c.name+' · '+c.product_sku],['Keep ID',c.id],['Location',c.location],
    ['Source reference',p.lineage?.reference],['Acquisition cost',money(c.cost_cents)],
    ['Units to create',p.contents_quantity+' × '+p.contents_sku],['Cost per unit',allocationSummary(c.cost_cents,p.contents_quantity)],
  ])+'<label><input required type="checkbox"> I matched this physical container and its contents.</label>'+
    '<div class="form-error" role="alert" hidden></div></div><footer class="dialog-foot">'+btn('Cancel','close')+
    '<button type="submit" class="btn primary">Confirm opening</button></footer></form>',{kicker:c.product_sku});
  const f=dialog.querySelector('[data-package-open]'), submit=f.querySelector('[type=submit]');
  f.addEventListener('submit',async event=>{
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled=true;
    try {await commitPackage(body);}
    catch(error){formError(f,error.message);}
    finally {submit.disabled=false;}
  });
}
async function commitPackage(body) {
  const key=packageScope(), saved=pendingPackageOpening(key);
  if (saved && body && JSON.stringify(saved.body)!==JSON.stringify(body))
    throw Error('Recover the pending opening in Store products first.');
  if (!saved && !body) throw Error('No opening is awaiting confirmation.');
  const request=saved || {body,token:newActionToken()};
  savePackageOpening(key,request);
  let result;
  try { result=await call('/api/actions/open_package',request.body,request.token); }
  catch(error) {
    if ([400,404,409,422].includes(error.status)) savePackageOpening(key,null);
    throw error;
  }
  savePackageOpening(key,null);
  if (!state.user || packageScope()!==key) return;
  try { await refresh(); } catch { /* The committed receipt remains available below. */ }
  if (!state.user || packageScope()!==key) return;
  render();
  showPackageChildren(result.parent_id,result.children,result.total_cost_cents,result.contents_sku);
}
document.addEventListener('click',async event=>{
  const b=event.target.closest?.('[data-act]');
  if(!b) return;
  try {
    if (b.dataset.act==='package-pick') choosePackage(b.dataset.sku);
    if (b.dataset.act==='package-review') await reviewPackage(b.dataset.id,b.dataset.sku);
    if (b.dataset.act==='package-retry') await commitPackage();
    if (b.dataset.act==='package-children') {
      const c=await lookupCopy(b.dataset.id);
      const children=c.packaging.lineage.children;
      showPackageChildren(c.id,children,c.cost_cents,children[0]?.sku);
    }
  } catch(error){toast(error.message);}
});
