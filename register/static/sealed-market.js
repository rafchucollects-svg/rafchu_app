'use strict';

const sealedLanguages = { en:'English', de:'German', fr:'French', es:'Spanish', it:'Italian',
  ja:'Japanese', ko:'Korean', 'zh-tw':'Traditional Chinese' };

function sealedPriceRange(min, max) {
  if (min == null) return '—';
  return min === max ? money(min) : money(min) + ' – ' + money(max);
}

function sealedBenchmarks(s) {
  const rows = [], add = (quote,key,label,amount) => {
    if (quote) rows.push({key,label,amount,at:quote.observed_at,fresh:quote.fresh});
  };
  const q=s.quote, g=s.guide;
  if (q) {
    add(q,'low','TCGGO · '+sealedLanguages[q.language]+' Cardmarket low',q.low_cents);
    add(q,'avg30','TCGGO · Product 30-day average',q.avg30_cents);
  }
  if (g) {
    add(g,'guide_trend','Cardmarket daily guide · All-language product trend',g.trend_cents);
    add(g,'guide_low','Cardmarket daily guide · All-language product low',g.low_cents);
    add(g,'guide_avg30','Cardmarket daily guide · All-language product 30-day average',g.avg30_cents);
  }
  return rows;
}

function sealedPriceReview(s, rows) {
  const eligible = rows.filter(row => row.fresh && row.amount != null);
  if (!eligible.length) return '';
  return '<form data-sealed-approve><h3>Approve a retail price</h3><div class="form-grid">'+
    input('basis','Market reference',{list:eligible.map(r=>[r.key,r.label+' · '+money(r.amount)]),wide:true})+
    input('amount','New asking price (€)',{...eur,value:(eligible[0].amount/100).toFixed(2)})+
    input('reason','Reason for price decision',{...required,attrs:'maxlength="500"'})+'</div>'+
    '<p>The new ask will apply to the SKU default and '+s.stock.eligible+' available shop-owned unit(s) at that default. '+
    'Individually priced and held units keep their current ask.</p><div class="form-error" role="alert" hidden></div>'+
    '<button class="btn primary" type="submit">Approve asking price</button></form>';
}

function sealedSearchResults(result) {
  if(!result.products.length) return '<p>No matching sealed product. Try the set name or a shorter phrase.</p>';
  return '<ul>'+result.products.map(item=>'<li><button class="small-btn" type="button" data-pick-cardmarket="'+
    esc(item.provider_id)+'">'+esc(item.name)+'</button> · '+esc(item.category)+' · #'+esc(item.provider_id)+'</li>').join('')+
    '</ul>'+(result.more?'<p>Showing 25 matches. Add more of the printed name to narrow the list.</p>':'');
}

async function showSealedMarket(sku) {
  const s=await call('/api/products/'+encodeURIComponent(sku)+'/market');
  const p=s.product, m=s.mapping, rows=sealedBenchmarks(s);
  const bench=rows.map(r=>'<tr><th scope="row">'+esc(r.label)+'</th><td>'+esc(r.amount==null?'No quote':money(r.amount))+
    '</td><td>'+esc(dateFmt(r.at,true))+(r.fresh?'':' · Stale')+'</td></tr>').join('');
  const stock=details([['SKU',p.sku],['Packaging',p.package_level || 'Unspecified'],
    ['Contents',p.contents_sku?p.contents_quantity+' × '+p.contents_sku:'—'],
    ['SKU asking price',money(p.default_price_cents)],['Available unit asks',sealedPriceRange(s.stock.ask_min,s.stock.ask_max)],
    ['Available unit costs',sealedPriceRange(s.stock.cost_min,s.stock.cost_max)]]);
  const mapping=m?details([['Matched product',m.name],['Printed language of this SKU',sealedLanguages[m.language]],
    ...(m.source==='cardmarket'?[['Catalog category',m.category]]:[['TCGGO ID',m.provider_id]]),
    ['Cardmarket ID',m.cardmarket_id || 'Unavailable']]):'<p>No market product linked.</p>';
  const search='<details data-sealed-search'+(m && (m.source||'tcggo')!=='cardmarket'?' hidden':'')+
    '><summary>Find a Cardmarket product by name</summary><form>'+input('query','Printed product or set name',{
      required:true,attrs:'minlength="2" maxlength="100"',placeholder:'Evolving Skies',value:p.name.slice(0,100)})+
    '<div class="form-error" role="alert" hidden></div><button type="submit" class="btn secondary">Search catalog</button></form>'+
    '<div data-sealed-results aria-live="polite"></div></details>';
  const lookup='<h3>'+ (m?'Refresh or change match':'Match a Pokémon product')+'</h3>'+search+'<form data-sealed-lookup>'+
    '<div class="form-grid">'+input('source','Product catalog',{list:[['cardmarket','Cardmarket · public guide'],['tcggo','TCGGO · store subscription']],value:m?(m.source||'tcggo'):'cardmarket'})+
    input('provider','Exact product ID in chosen catalog',{...required,value:m?.provider_id||'',
        attrs:'inputmode="numeric" pattern="[1-9][0-9]{0,11}" maxlength="12"'})+
    input('language','Printed language',{list:Object.entries(sealedLanguages),value:m?.language||'en'})+
    '</div><div class="form-error" role="alert" hidden></div><button type="submit" class="btn secondary">Look up product</button></form>';
  openDialog('Sealed market pricing','<div class="dialog-body">'+stock+mapping+
    (bench?'<div class="table-scroll"><table class="register-table"><thead><tr><th>Benchmark</th><th>EUR</th><th>Checked / guide date</th></tr></thead><tbody>'+bench+'</tbody></table></div>':'')+
    (m?.needs_confirmation?'<p role="alert">The provider record changed. Look up the exact product and confirm its new match.</p>':'')+
    (m?.source==='cardmarket' && !m.needs_confirmation && !s.guide?'<p>No dated guide is available for this product. Refresh the match or import the daily guide.</p>':'')+
    sealedPriceReview(s,rows)+(state.demo?'<p>Live lookups are available in the connected store.</p>':lookup)+
    (m?'<button type="button" class="small-btn" data-sealed-unlink>Remove market match</button>':'')+
    '</div><footer class="dialog-foot">'+btn('Close','close')+'</footer>',{kicker:p.name,size:'large'});
  const f=dialog.querySelector('[data-sealed-lookup]');
  if (f) {
    let last='', key='';
    const search=dialog.querySelector('[data-sealed-search]'), searchForm=search.querySelector('form');
    f.elements.source.addEventListener('change',()=>{
      f.elements.provider.value=m && f.elements.source.value===(m.source||'tcggo')?m.provider_id:'';
      search.hidden=f.elements.source.value!=='cardmarket';
    });
    searchForm.addEventListener('submit',async event=>{
      event.preventDefault();
      const submit=searchForm.querySelector('[type=submit]'), results=search.querySelector('[data-sealed-results]');
      if(submit.disabled) return;
      submit.disabled=true;
      results.textContent='Searching the public Pokémon catalog…';
      searchForm.querySelector('.form-error').hidden=true;
      try{
        const matches=await call('/api/sealed-market/search',{query:searchForm.elements.query.value.trim()});
        if(search.isConnected) results.innerHTML=sealedSearchResults(matches);
      } catch(err){results.textContent='';formError(searchForm,err.message);}
      finally{submit.disabled=false;}
    });
    search.addEventListener('click',event=>{
      const item=event.target.closest('[data-pick-cardmarket]');
      if(!item) return;
      f.elements.provider.value=item.dataset.pickCardmarket;
      search.open=false;
      f.elements.language.focus();
    });
    f.addEventListener('submit',async e=>{
      e.preventDefault();
      const submit=f.querySelector('[type=submit]');
      if(submit.disabled) return;
      submit.disabled=true;
      try {
        const payload={sku,source:f.elements.source.value,provider_id:f.elements.provider.value.trim(),language:f.elements.language.value};
        if(last!==JSON.stringify(payload)){last=JSON.stringify(payload);key=newActionToken();}
        const {sample}=await call('/api/sealed-market/lookup',payload,key);
        if(!f.isConnected) return;
        if(m && (m.source||'tcggo')===sample.source && m.provider_id===sample.provider_id && m.cardmarket_id===sample.cardmarket_id &&
            m.name===sample.name && m.language===sample.language && m.category===sample.category){
          await showSealedMarket(sku);
        } else {
          confirmSealedMatch(s,sample);
        }
      } catch(err){formError(f,err.message);} finally{submit.disabled=false;}
    });
  }
  const approve=dialog.querySelector('[data-sealed-approve]');
  if(approve){
    approve.elements.basis.addEventListener('change',()=>{
      approve.elements.amount.value=(rows.find(r=>r.key===approve.elements.basis.value).amount/100).toFixed(2);
    });
    bindSealedAction(approve,'approve_sealed_price',()=>({sku,review_token:s.review_token,basis:approve.elements.basis.value,
      price_cents:toCents(approve.elements.amount.value),reason:approve.elements.reason.value}),sku,'Retail price approved.');
  }
  dialog.querySelector('[data-sealed-unlink]')?.addEventListener('click',()=>{
    openDialog('Remove market match','<form data-unlink><div class="dialog-body">'+
      input('reason','Reason for removing the match',{...required})+
      '<div class="form-error" role="alert" hidden></div></div><footer class="dialog-foot">'+btn('Cancel','close')+
      '<button type="submit" class="btn primary">Remove match</button></footer></form>',{kicker:sku});
    const form=dialog.querySelector('[data-unlink]');
    bindSealedAction(form,'link_sealed_market',()=>({sku,revision:s.revision,unlink:true,reason:form.elements.reason.value}),
      sku,'Market match removed.');
  });
}

function confirmSealedMatch(s,sample) {
  const p=s.product;
  const direct=sample.source==='cardmarket', guide=sample.public_guide;
  const benchmarks=direct?[
    ['Cardmarket catalog product',sample.name],['Catalog category',sample.category],['Catalog date',dateFmt(sample.catalog_at,true)],
    ['Daily EUR guide',guide?dateFmt(guide.observed_at,true):'Guide unavailable'],
    ['All-language product low',guide?.low_cents==null?'No quote':money(guide.low_cents)],
    ['All-language product trend',guide?.trend_cents==null?'No quote':money(guide.trend_cents)],
    ['All-language 30-day average',guide?.avg30_cents==null?'No quote':money(guide.avg30_cents)],
  ]:[
    ['TCGGO product',sample.name+' · #'+sample.provider_id],['Language low',sample.low_cents==null?'No quote':money(sample.low_cents)],
    ['Product 30-day average',sample.avg30_cents==null?'No quote':money(sample.avg30_cents)],
  ];
  openDialog('Confirm sealed product match','<form data-confirm-sealed><div class="dialog-body">'+details([
    ['Store product',p.name+' · '+p.sku],['Local package',p.package_level||'Unspecified'],
    ['Units inside',p.contents_sku?p.contents_quantity+' × '+p.contents_sku:'—'],
    ['Printed language of this SKU',sealedLanguages[sample.language]],['Cardmarket ID',sample.cardmarket_id],...benchmarks,
  ])+'<label><input required type="checkbox"> I checked the product, package size, edition and printed language against this SKU.</label>'+
    '<div class="form-error" role="alert" hidden></div></div><footer class="dialog-foot">'+btn('Cancel','close')+
    '<button type="submit" class="btn primary">Link product</button></footer></form>',{kicker:p.sku});
  bindSealedAction(dialog.querySelector('[data-confirm-sealed]'),'link_sealed_market',()=>({
    sku:p.sku,revision:s.revision,sample_id:sample.event_id,confirmed:true}),p.sku,'Sealed product linked.');
}

function bindSealedAction(form, action, payload, sku, message) {
  let last='', key='';
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    const submit=form.querySelector('[type=submit]');
    if(submit.disabled) return;
    submit.disabled=true;
    try{
      const body=payload(), encoded=JSON.stringify(body);
      if(last!==encoded){last=encoded;key=newActionToken();}
      await call('/api/actions/'+action,body,key);
      if(!form.isConnected) return;
      toast(message);
      if(view==='products') await mountProducts();
      await showSealedMarket(sku);
    } catch(err){formError(form,err.message);} finally{submit.disabled=false;}
  });
}
document.addEventListener('click',event=>{
  const button=event.target.closest?.('[data-act="sealed-market"]');
  if(button) showSealedMarket(button.dataset.sku).catch(err=>toast(err.message));
});
