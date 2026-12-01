'use strict';

const stockType = (c) => ({raw:'Ungraded', graded:'Graded', sealed:'Sealed product', accessory:'Accessory'})[c.kind] || c.kind;
let catalogQuery = '', productLow = false, productFetch = 0;

function productsView() {
  return heading('Store products','Manage sealed stock and accessories by store SKU or manufacturer barcode.',
    btn('Recover last opening','package-retry','refresh','secondary',pendingPackageOpening()?'':'hidden') +
    btn('Purchase orders','purchase-orders','box') + (manager() ? btn('New product','product-new','plus','primary') : '')) +
    section('Product catalog', `<div class="toolbar"><label class="searchbox">${icon('search',16)}
    <input id="product-search" aria-label="Search product catalog" value="${esc(catalogQuery)}" placeholder="Search name, SKU or barcode"></label>
    <label><input type="checkbox" id="product-low" ${productLow?'checked':''}> At or below reorder point</label></div><div id="product-list" aria-live="polite"></div>`);
}
async function mountProducts() {
  const target = document.getElementById('product-list');
  if (!target) return;
  const seq = ++productFetch;
  try {
    const query = new URLSearchParams({q:catalogQuery,low:productLow?'1':'0'});
    const result = await call('/api/products?' + query);
    if (!target.isConnected || seq !== productFetch) return;
    target.innerHTML = result.products.length ? '<div class="table-scroll"><table class="register-table"><thead><tr><th>Product</th><th>Available / on hand</th><th>Reorder point</th><th>Default ask</th><th>Actions</th></tr></thead><tbody>' +
      result.products.map(p => {
        const attr = `data-sku="${esc(p.sku)}"`;
        const contents=p.contents_sku ? `<small class="sub">${p.contents_quantity} × ${esc(p.contents_sku)}</small>` : '';
        return `<tr><th scope="row">${esc(p.name)}<small class="sub">${esc(p.sku)} · ${esc(p.package_level ? pretty(p.package_level) : stockType(p))}</small>${contents}</th><td>${p.available} / ${p.on_hand}</td>
          <td>${p.reorder_point??'—'}</td><td>${money(p.default_price_cents)}</td><td>${btn('Receive','product-receive','box','small-btn',attr)}
          ${manager() ? btn('Online listings','product-online-listings','box','small-btn',attr) : ''}
          ${p.contents_sku && p.available ? btn('Open '+p.package_level,'package-pick','box','small-btn',attr) : ''}
          ${p.kind==='sealed' && manager()?btn('Market price','sealed-market','','small-btn',attr):''}
          ${manager()?btn('Edit','product-edit','','small-btn',attr):''}</td></tr>`;
      }).join('') + '</tbody></table></div>' + (result.more?'<p class="form-intro">Showing 100 products. Narrow your search to see more.</p>':'')
      : empty('box',productLow?'No products need reordering':'No matching products',productLow?'Quantities use available stock across all locations.':'Create a product or search by a different name, SKU or barcode.');
  } catch (error) { if (target.isConnected && seq===productFetch) target.textContent=error.message; }
}
function editProduct(p) {
  openDialog(p?'Edit store product':'New store product',`<form data-product-form="edit"><div class="dialog-body"><div class="form-grid">
    ${input('sku','Store SKU',{...required,value:p?.sku||'',attrs:p?'readonly':'maxlength="48" placeholder="e.g. OBF-BOOSTER-EN"'})}
    ${input('kind','Product type',{value:p?.kind||'sealed',list:[['sealed','Sealed product'],['accessory','Accessory']],attrs:p?'disabled':''})}
    ${input('name','Product name',{...required,wide:true,value:p?.name||'',attrs:'maxlength="200"'})}
    ${input('brand','Brand',{value:p?.brand||''})}
    ${input('barcode','Manufacturer barcode',{value:p?.barcode||'',attrs:'inputmode="numeric" maxlength="14"',hint:'EAN, UPC or GTIN, including its check digit.'})}
    ${input('ask','Default asking price (€)',{...eur,value:p?(p.default_price_cents/100).toFixed(2):'',hint:'Used when receiving new units.'})}
    ${input('reorder','Reorder point',{type:'number',value:p?.reorder_point??'',attrs:'min="0" max="1000000" step="1"'})}
    ${packagingFields(p)}
    ${p?input('reason','Reason for change',{...required,wide:true}):''}</div><div class="form-error" role="alert" hidden></div></div>
    <footer class="dialog-foot">${btn('Cancel','close')}<button type="submit" class="btn primary">Save product</button></footer></form>`);
  const f = dialog.querySelector('[data-product-form]');
  bindPackagingFields(f);
  const key = newActionToken();
  f.addEventListener('submit', async event => {
    event.preventDefault();
    const submit = f.querySelector('[type=submit]');
    if (submit.disabled) return;
    submit.disabled=true;
    try {
      const body = {sku:f.elements.sku.value,kind:f.elements.kind.value,name:f.elements.name.value,brand:f.elements.brand.value,
        barcode:f.elements.barcode.value,default_price_cents:toCents(f.elements.ask.value),
        reorder_point:f.elements.reorder.value===''?null:Number(f.elements.reorder.value),
        ...packagingValues(f),
        ...(p?{expected_version:p.updated_at,reason:f.elements.reason.value}:{})};
      await call('/api/actions/save_product',body,key);
      if (f.isConnected) dialog.close(); await mountProducts(); toast('Store product saved.');
    } catch (e) { formError(f,e.message); }
    finally { submit.disabled=false; }
  });
}

async function productLotLine(sku='', index=-1) {
  const flow = receiptDraft(), line = flow.draft.lines[index] || {};
  const result = sku ? await call('/api/products/'+encodeURIComponent(sku)):null;
  const p = result?.product;
  openDialog('Add a product to the lot', `<form data-product-form="lot"><div class="dialog-body"><div class="form-grid">
    ${input('sku','Registered store SKU',{...required,value:p?.sku||'',attrs:p?'readonly':'maxlength="48"'})}
    ${stockClassField(line.stock_class||'',!flow.draft.trade_credit && flow.draft.allocation==='per_unit')}
    ${lotConsignmentFields(line,flow.draft.lines,false)}
    ${input('quantity','Units',{...required,type:'number',attrs:'min="1" max="'+lotUnitLimit+'" step="1"',value:line.quantity||1})}
    ${input('ask','Asking price per unit (€)',{...eur,value:line.price_cents!=null?(line.price_cents/100).toFixed(2):p?(p.default_price_cents/100).toFixed(2):''})}
    ${flow.draft.allocation==='per_unit'?input('cost','Acquisition cost per unit (€)',{...eur,value:line.unit_cost_cents!=null?(line.unit_cost_cents/100).toFixed(2):''}):''}
    </div><div class="form-error" role="alert" hidden></div></div><footer class="dialog-foot">${btn('Back to lot','receive-lot')}<button type="submit" class="btn primary">Add to lot</button></footer></form>`);
  const f=dialog.querySelector('[data-product-form="lot"]');
  bindStockClass(f,'cost');
  f.addEventListener('submit',async event=>{
    event.preventDefault();
    const button = f.querySelector('[type=submit]');
    if (button.disabled) return;
    button.disabled=true;
    try {
      const item=p || (await call('/api/products/'+encodeURIComponent(f.elements.sku.value.trim().toUpperCase()))).product;
      if (!f.isConnected || flow!==receiptDraft()) return;
      const qty=Number(f.elements.quantity.value);
      checkLotSize(flow.draft,index,qty);
      const row={...lotClassInput(f),product_sku:item.sku,name:item.name,kind:item.kind,quantity:qty,price_cents:toCents(f.elements.ask.value),
        ...(flow.draft.allocation==='per_unit'?{unit_cost_cents:toCents(f.elements.cost.value)}:{})};
      if(index<0) flow.draft.lines.push(row); else flow.draft.lines[index]=row;
      saveLotDraft();openLot();
    } catch(e) {formError(f,e.message);} finally {button.disabled=false;}
  });
}
async function chooseSaleUnit(code, draft, confirmedSticker) {
  const body={code,excluded:draft.lines.map(line=>line.card_id)};
  const result=await call('/api/products/scan',body);
  if (result.card) return result.card;
  const needsSticker=result.options.some(option=>option.has_issued_labels||option.exact_copy_required);
  const canPickUnlabelled=result.options.some(option=>!option.exact_copy_required && (!option.has_issued_labels || option.unlabelled_units));
  if (needsSticker && result.options.every(option=>option.has_issued_labels && !option.unlabelled_units))
    throw Error('Scan the exact Rafchu Register inventory sticker on the product being handed over.');
  openDialog('Choose the stock to hand over',`<div class="dialog-body"><h3>${esc(result.product.name)}</h3>`+
    (needsSticker?'<form data-product-exact><label>Inventory sticker <input name="sticker" required autofocus autocomplete="off" placeholder="Scan the sticker on this unit"></label> <button type="submit" class="btn secondary">Add by sticker</button></form>'+
      (canPickUnlabelled?'<p>For an unlabelled unit, select an available shelf and price below.</p>':''):'')+
    result.options.map((opt,i)=>{
      const place=opt.location+' · '+money(opt.price_cents);
      if (opt.exact_copy_required || (opt.has_issued_labels && !opt.unlabelled_units))
        return '<p>'+esc(place)+' · '+(opt.exact_copy_reason==='different_costs'?'different unit costs · ':'')+'scan the exact sticker</p>';
      const title=opt.has_issued_labels?'This unit has no sticker · '+place:place+' · '+opt.units+' available';
      return btn(title,'product-pick-unit','box','secondary','data-option="'+i+'"');
    }).join(' ')+'</div><footer class="dialog-foot">'+btn('Return to scanner','close')+'</footer>');
  const bodyElement=dialog.querySelector('.dialog-body');
  return new Promise(resolve => {
    let selectionPending = false;
    const current = () => bodyElement.isConnected && dialog.open && view === 'checkout' && draft === tillDraft();
    dialog.addEventListener('close', () => resolve(null), {once:true});
    const exactForm=bodyElement.querySelector('[data-product-exact]');
    exactForm?.addEventListener('submit',async event=>{
      event.preventDefault();
      if (selectionPending) return;
      selectionPending=true;
      const field=exactForm.elements.sticker;
      try {
        const id=shelfCardId(field.value);
        const item=(await call('/api/inventory/'+encodeURIComponent(id))).card;
        if (!current()) { resolve(null); return; }
        if (item.product_sku!==result.product.sku) throw Error('That sticker belongs to a different product. Scan the unit in hand.');
        if (item.status!=='in_stock') throw Error('This unit is unavailable. Scan another unit or review its stock record.');
        if (draft.lines.some(line=>line.card_id===id)) throw Error('This copy is already in the basket.');
        confirmedSticker?.();
        resolve(item);
        dialog.close();
      } catch (error) {
        if (current()) { toast(error.message); field.select(); }
      } finally { selectionPending=false; }
    });
    bodyElement.addEventListener('click', async event => {
      const button = event.target.closest('[data-option]');
      if (!button || selectionPending) return;
      selectionPending = true;
      button.disabled = true;
      try {
        const option = result.options[Number(button.dataset.option)];
        const next = await call('/api/products/scan', {
          ...body, excluded:draft.lines.map(line => line.card_id),
          location:option.location, price_cents:option.price_cents,
          unlabelled_confirmed:Boolean(option.has_issued_labels),
        });
        if (!current()) {
          resolve(null);
          return;
        }
        if (!next.card) toast('The shelf changed. Scan the physical unit again.');
        resolve(next.card);
        dialog.close();
      } catch(error) {
        toast(error.message);
      } finally {
        selectionPending = false;
        button.disabled = false;
      }
    });
  });
}
let productSearchTimer;
document.addEventListener('input',e=>{
  if(e.target.id==='product-search'){catalogQuery=e.target.value;clearTimeout(productSearchTimer);productSearchTimer=setTimeout(mountProducts,140);}
  if(e.target.id==='product-low'){productLow=e.target.checked;mountProducts();}
});
document.addEventListener('click',async e=>{
  const b=e.target.closest?.('[data-act]');if(!b)return;
  try{
    if(b.dataset.act==='receive-sealed'){
      if(dialog.open) dialog.close(); catalogQuery=''; productLow=false; setView('products');
    }
    if(b.dataset.act==='product-new') editProduct(null);
    if(b.dataset.act==='product-edit') editProduct((await call('/api/products/'+encodeURIComponent(b.dataset.sku))).product);
    if(b.dataset.act==='product-receive') await productLotLine(b.dataset.sku);
    if(b.dataset.act==='lot-product-line'){syncLotHeader(b.form);await productLotLine();}
  }catch(error){toast(error.message);}
});
