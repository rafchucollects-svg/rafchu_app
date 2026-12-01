'use strict';

async function onlineProductListings(sku) {
  const page = await call('/api/products/online-listings?' + new URLSearchParams({sku}));
  const rows = page.bindings.map((item,index) => {
    const target = item.provider === 'shopify' ? 'Variant ' + item.variation_id :
      'Product ' + item.product_id + (item.variation_id !== '0' ? ' / variation ' + item.variation_id : '');
    const edit = page.channels.some(c => c.id === item.channel)
      ? btn('Edit','online-listing-edit','','small-btn','data-index="'+index+'"') : '';
    const check = edit && !state.demo
      ? btn('Check storefront quantity','online-listing-check','','small-btn','data-index="'+index+'"') : '';
    return '<div class="list-row"><div class="row-main"><strong>' + esc(item.remote_sku) +
      '</strong><small>' + esc([item.channel,target,item.location,item.active ? 'Active' : 'Disabled'].join(' · ')) +
      '</small><small>' + esc(item.available)+' units eligible to ship' + (item.mixed_unlabelled?' · Mixed unlabelled stock requires individual Keep labels.':'') +
      '</small><small data-stock-result="'+index+'" role="status"></small></div>' + check + edit + '</div>';
  }).join('');
  const add = page.channels.length ? btn('Map listing','online-listing-new','plus','primary') : '';
  openDialog('Online order listings','<div class="dialog-body"><h3>'+esc(sku)+'</h3>'+rows+
    (!rows ? '<p>'+ (page.channels.length ? 'No listings mapped yet.' :
      state.demo ? 'Online storefront connections are disabled in practice mode.' : 'Configure a WooCommerce or Shopify channel to map its listings.')+'</p>' : '')+
    '</div><footer class="dialog-foot">'+btn('Close','close')+add+'</footer>');
  const create = dialog.querySelector('[data-act="online-listing-new"]');
  if (create) create.onclick = () => editOnlineProductListing(sku,page,null);
  for (const b of dialog.querySelectorAll('[data-act="online-listing-edit"]'))
    b.onclick = () => editOnlineProductListing(sku,page,page.bindings[Number(b.dataset.index)]);
  for (const b of dialog.querySelectorAll('[data-act="online-listing-check"]')) {
    const output=dialog.querySelector('[data-stock-result="'+b.dataset.index+'"]');
    b.onclick=async () => {
      b.disabled=true;
      output.textContent='Checking storefront inventory…';
      try {
        const row=page.bindings[Number(b.dataset.index)];
        const observed=await call('/api/channel-orders/product-quantity',{event_id:row.event_id});
        output.textContent=storefrontQuantityText(observed);
      } catch(error) {output.textContent=error.message;}
      finally {b.disabled=false;}
    };
  }
}

function storefrontQuantityText(o) {
  const text=['Checked '+dateFmt(o.checked_at,true),o.eligible+' eligible at '+o.location];
  if (o.remote!==null) text.push(o.remote+' in storefront inventory'+(o.remote_location?' at '+o.remote_location:''));
  if (o.issue) text.push(o.issue);
  else if (!o.active && o.remote>0) text.push('This disabled mapping cannot fulfill the listed stock.');
  else if (o.remote>o.eligible) text.push('Storefront exceeds the shelf by '+(o.remote-o.eligible)+' units.');
  else if (o.remote<o.eligible) text.push('Storefront is below the shelf by '+(o.eligible-o.remote)+' units.');
  else text.push('The quantities match.');
  return text.join(' · ');
}

function editOnlineProductListing(sku,page,old) {
  const channel = old ? old.channel : page.channels[0].id;
  const fields = input('channel','Online shop',{list:page.channels.map(c=>[c.id,c.name]),value:channel,attrs:old?'disabled':''})+
    input('remote_sku','SKU on the online listing',{required:true,value:old?.remote_sku || sku,attrs:'maxlength="160"'})+
    '<div data-product-id>'+input('product_id','WooCommerce product ID',{value:old?.product_id||'',attrs:'inputmode="numeric"'+(old?' readonly':'')})+'</div>'+
    '<div data-variation-id></div>'+
    input('location','Ship from shop location',{required:true,value:old?.location||'',attrs:'list="web-product-locations" maxlength="200"'})+
    '<datalist id="web-product-locations">'+page.locations.map(s=>'<option value="'+esc(s)+'"></option>').join('')+'</datalist>'+
    (old?input('enabled','Listing status',{list:[['1','Active'],['0','Disabled']],value:old.active?'1':'0'}):'')+
    input('reason','Reason for this mapping',{wide:true,required:true,attrs:'maxlength="600"'});
  openDialog('Map online listing','<form data-online-listing><div class="dialog-body"><h3>'+esc(sku)+'</h3>'+
    '<div class="form-grid">'+fields+'</div><p>Orders allocate individual units of this SKU from the selected location.</p>'+
    '<div class="form-error" role="alert" hidden></div></div><footer class="dialog-foot">'+btn('Cancel','close')+
    '<button type="submit" class="btn primary">Save mapping</button></footer></form>');
  const f = dialog.querySelector('[data-online-listing]');
  function providerFields() {
    const shopify = page.channels.find(c=>c.id===f.elements.channel.value).provider==='shopify';
    f.querySelector('[data-product-id]').hidden=shopify;
    f.elements.product_id.required=!shopify;
    f.querySelector('[data-variation-id]').innerHTML=input('variation_id',shopify?'Shopify variant ID':'WooCommerce variation ID',{
      required:shopify,value:old?.variation_id || '',hint:shopify?'':'Leave blank for a simple product.',
      attrs:'inputmode="numeric"'+(old?' readonly':'')
    });
  }
  providerFields();
  f.elements.channel.onchange=providerFields;
  let retry = null;
  f.onsubmit=async e=>{
    e.preventDefault();
    const vals=f.elements;
    const body={sku,channel:vals.channel.value,remote_sku:vals.remote_sku.value,
      product_id:vals.product_id.required ? vals.product_id.value.trim() : '0',variation_id:vals.variation_id.value.trim()||'0',
      location:vals.location.value,reason:vals.reason.value,active:!old||vals.enabled.value==='1',expected_event:old?.event_id||0};
    const signature=JSON.stringify(body);
    if (!retry || retry.body!==signature) retry={body:signature,key:newActionToken()};
    const submit=f.querySelector('[type="submit"]');
    submit.disabled=true;
    try {
      await call('/api/actions/map_web_product',body,retry.key);
      if (f.isConnected) await onlineProductListings(sku);
      toast('Online listing mapping saved.');
    } catch(err) {formError(f,err.message);}
    finally {submit.disabled=false;}
  };
}

document.addEventListener('click',async e=>{
  const b=e.target.closest('[data-act="product-online-listings"]');
  if (b && manager()) {
    try {await onlineProductListings(b.dataset.sku);} catch(err) {toast(err.message,true);}
  }
});
