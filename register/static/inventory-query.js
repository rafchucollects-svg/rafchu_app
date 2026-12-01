'use strict';

let inventoryRequest = 0, inventoryTimer;
function copyStickerNotice(card) {
  const issue=card.outdated_sticker;
  return 'Sticker request #'+issue.event_id+' described '+issue.description+
    '. Compare the physical copy with its current inventory record.';
}
function registerQuery() {
  return new URLSearchParams({q,kind,status,location:place,stock_class:stockClassFilter,sort,page:String(page)});
}
function pinnedCopies() {
  if (!state.user) return [];
  const ids = [
    ...tillDraft().lines.map(line => line.card_id), ...pickupDraft().ids,
    activeCard, shelfSession().draft.cardId,
  ];
  return [...new Set(ids.filter(id => typeof id==='string' && /^(TK|CC)-[0-9A-F]{16}$/.test(id)))];
}
function saveRegisterPage(value) {
  const pins = new Set(pinnedCopies());
  state.cards = cards().filter(card => pins.has(card.id));
  for (const item of value.cards) rememberCard(item);
  page = value.page;
  state.register = {ids:value.cards.map(c=>c.id),total:value.total,page,pages:value.pages,page_size:value.page_size,
    key:registerQuery().toString()};
}
async function lookupCopy(id) {
  if (!/^(TK|CC)-[0-9A-F]{16}$/.test(id)) throw Error('Scan or enter a valid inventory ID.');
  const actor = state.user?.id, demo = state.demo;
  const {card} = await call('/api/inventory/' + encodeURIComponent(id));
  if (!actor || state.user?.id !== actor || state.demo !== demo) throw Error('The register session changed.');
  rememberCard(card);
  return card;
}
function registerPageRows() {
  return state.register ? state.register.ids.map(findCard).filter(Boolean) : results().slice((page-1)*12,page*12);
}
function inventoryExportUrl() {
  return '/api/inventory.csv?' + registerQuery().toString();
}
function requestRegister() {
  const target = document.getElementById('register');
  if (!target) return;
  const args = registerQuery().toString(), seq = ++inventoryRequest;
  const download = document.getElementById('inventory-export');
  if (download) download.href = inventoryExportUrl();
  clearTimeout(inventoryTimer);
  if (document.getElementById('inventory-mode')?.value === 'gallery') {
    inventoryTimer = setTimeout(() => { if (target.isConnected && seq === inventoryRequest) loadInventoryGallery(target); },100);
    return;
  }
  const local=!state.register;
  if ((local && !q.trim()) || state.register?.key === args) {
    target.innerHTML = register();
    return;
  }
  target.innerHTML = '<p class="form-intro" role="status">Loading stock…</p>';
  inventoryTimer = setTimeout(async () => {
    try {
      const value = await call('/api/inventory?' + args);
      if (seq !== inventoryRequest || !target.isConnected || args !== registerQuery().toString()) return;
      saveRegisterPage(value);
      target.innerHTML = register();
    } catch (error) {
      if (seq === inventoryRequest && target.isConnected) {
        if (local && error.status===404) target.innerHTML=register();
        else target.textContent = error.message;
      }
    }
  },100);
}

function openCountResultPages(count) {
  const choices = [['missing_ids','Missing copies'],['unexpected_ids','Unexpected copies'],
    ['changed_ids','Moved during count'],['duplicate_ids','Repeated scans']];
  const totals = choices.map(([key,name]) => [name,count[key+'_count']]);
  const available = choices.filter(([key])=>count[key+'_count']);
  openDialog('Stocktake results','<div class="dialog-body">'+details([
    ['Location',count.location],['Count reference',count.reference || count.id],
    ['Expected at opening',count.expected_ids_count],['Individual IDs scanned',count.card_ids_count],...(count.quantity_units || count.quantity_skus_count ? [['Counted by SKU',count.quantity_units],['SKU discrepancies',count.quantity_skus_count]]:[]),
    ['Completed',dateFmt(count.completed_at,true)],...totals]) +
    (available.length ? input('result-kind','Discrepancies',{list:available,attrs:'id="result-kind"'}) +
      '<div id="count-page" aria-live="polite"></div>' : '') + '</div><footer class="dialog-foot">' +
    btn('Review discrepancies','count-cases','audit','secondary',`data-count-id="${esc(count.id)}"`) +
    btn('Scan history','count-scan-history','audit','secondary',`data-count-id="${esc(count.id)}"`) +
    btn('Done','close','','primary') + '</footer>',{kicker:count.id});
  const picker = dialog.querySelector('#result-kind'), box = dialog.querySelector('#count-page');
  if (!picker) return;
  let sequence = 0;
  async function show(offset) {
    const seq = ++sequence;
    if (!offset) box.textContent = 'Loading copies…';
    try {
      const params = new URLSearchParams({field:picker.value,offset:String(offset)});
      const batch = await call('/api/stocktakes/'+count.id+'/results?'+params);
      if (!box.isConnected || seq!==sequence) return;
      if (!offset) box.replaceChildren();
      box.querySelector('[data-result-more]')?.remove();
      for(const item of batch.items) {
        const row = document.createElement(item.name ? 'button' : 'div');
        row.textContent = item.name ? item.id + ' · ' + item.name : item.id;
        if(item.name) {row.type='button';row.dataset.detail=item.id;row.className='record-link';}
        const line=document.createElement('div');
        line.append(row);box.append(line);
      }
      if (batch.next_offset != null) {
        const more = document.createElement('button');
        more.type='button';more.className='small-btn';more.dataset.resultMore='1';more.textContent='Show more copies';
        more.addEventListener('click',()=>{more.disabled=true;show(batch.next_offset);});
        box.append(more);
      }
    } catch(error) {if (box.isConnected && seq===sequence) box.textContent=error.message;}
  }
  picker.addEventListener('change',()=>show(0));
  show(0);
}
