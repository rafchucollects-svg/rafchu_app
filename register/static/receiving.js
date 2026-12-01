'use strict';

// A lot draft belongs to one operator on one register and contains no stock until posted.
let lotSession;
const lotUnitLimit=5000, lotLineLimit=1000;
function receiptDraft() {
  const key = 'keep:receiving:' + (state.demo ? 'demo:' : 'store:') + state.user.id;
  if (lotSession?.key === key) return lotSession;
  let saved;
  try { saved = JSON.parse(sessionStorage.getItem(key)); } catch {}
  const draft = saved && Array.isArray(saved.lines) ? saved : {
    supplier: '', reference: '', location: 'Main store', allocation: 'per_unit',
    total_eur: '', lines: [], token: newActionToken(),
  };
  lotSession = { key, draft };
  return lotSession;
}
function saveLotDraft() {
  const { key, draft } = receiptDraft();
  try { sessionStorage.setItem(key, JSON.stringify(draft)); } catch {}
}
function clearLotDraft(flow = receiptDraft()) {
  try { sessionStorage.removeItem(flow.key); } catch {}
  if (lotSession === flow) lotSession = null;
}
function syncLotHeader(f) {
  const { draft } = receiptDraft();
  for (const key of ['supplier', 'reference', 'location', 'allocation', 'total_eur']) {
    draft[key] = f.elements.namedItem(key).value;
  }
  if(f.elements.namedItem('intake_type')) draft.trade_credit=f.elements.namedItem('intake_type').value==='trade';
  saveLotDraft();
}
function lotCopies(draft) {
  return draft.lines.reduce((total, row) => total + row.quantity, 0);
}
function checkLotSize(draft,index,quantity,lineCount=1) {
  if (!Number.isInteger(quantity) || quantity<1 ||
      lotCopies(draft)-(draft.lines[index]?.quantity || 0)+quantity>lotUnitLimit)
    throw Error('One receiving lot can hold up to 5,000 individual units.');
  if (draft.lines.length+(index<0?lineCount:0)>lotLineLimit)
    throw Error('One receiving lot can contain up to 1,000 lines.');
}
function lotTable(headings, body) {
  return '<div class="table-scroll"><table class="register-table"><thead><tr>' +
    headings.map(heading => '<th scope="col">' + esc(heading) + '</th>').join('') +
    '</tr></thead><tbody>' + body + '</tbody></table></div>';
}
function consignmentLotDescription(row) {
  if(row.stock_class!=='consigned') return '';
  const type=Number.isInteger(row.owner_bps)?(row.owner_bps/100)+'% to owner':'Enter owner share';
  return [type,row.appraised_market_cents!=null?'Appraised '+money(row.appraised_market_cents)+' each':''].filter(Boolean).join(' · ');
}

function lotBreakdown(draft) {
  const quantity = lotCopies(draft);
  if (!quantity) return '<p>Add a card line to begin this lot.</p>';
  const equal = draft.allocation === 'equal';
  let invoice = null;
  try { invoice = toCents(draft.total_eur); } catch {}
  const base = invoice === null ? 0 : Math.floor(invoice / quantity);
  let extra = invoice === null ? 0 : invoice % quantity;
  let allocated = 0;
  const rows = draft.lines.map((row, i) => {
    const share = Math.min(extra, row.quantity);
    extra -= share;
    const lineCost = equal ? base * row.quantity + share : (row.unit_cost_cents ?? 0) * row.quantity;
    allocated += lineCost;
    const showCost = equal ? invoice !== null : row.unit_cost_cents != null;
    const desc = [row.stock_class && stockClassLabels[row.stock_class],consignmentLotDescription(row),row.set_name, row.number && '#' + row.number, row.kind === 'graded'
      ? [row.grading_company, row.grade, row.cert_number].filter(Boolean).join(' ') : [row.finish, row.condition].filter(Boolean).join(' · ')].filter(Boolean).join(' · ');
    const comparison = row.buyInComparison && (freshBuyIn(row.buyInComparison) ?
      buyInStatus(row.buyInComparison) : 'Purchase comparison expired. Edit to renew it or remove it to proceed.');
    return '<tr><td><strong>' + esc(row.name) + '</strong><small class="sub">' + esc(desc) + '</small>' +
      (comparison ? '<small class="sub">'+esc(comparison)+'</small>' : '') + '</td>' +
      '<td>' + row.quantity + '</td><td>' + (showCost ? esc(money(lineCost)) : 'Enter cost') + '</td><td>' +
      btn('Edit', 'lot-edit-line', '', 'small-btn', 'data-row="' + i + '"') + ' ' +
      btn('Remove', 'lot-remove-line', '', 'small-btn', 'data-row="' + i + '"') +
      (row.buyInComparison && !freshBuyIn(row.buyInComparison) ? ' '+btn('Remove expired comparison','lot-remove-comparison','','small-btn','data-row="'+i+'"') : '') + '</td></tr>';
  }).join('');
  let text = quantity + (quantity === 1 ? ' copy' : ' copies') + ' · ' + money(allocated) + ' allocated';
  if (invoice !== null && allocated !== invoice) text += ' · Difference ' + money(invoice - allocated);
  return lotTable(['Card', 'Qty', 'Allocated cost', ''], rows) + '<p role="status"><strong>' + esc(text) + '</strong></p>';
}
function mountReceivingScan(f, lot = null) {
  if (state.demo) return;
  const panel = document.createElement('details');
  panel.className = 'receiving-scan pc-scan';
  panel.innerHTML = '<summary>Scan cards from a photo</summary><div data-checker-scan></div>';
  f.before(panel);
  const operator = state.user.id;
  const ui = {root:panel, draft:{}, intake:{
    active:() => f.isConnected && dialog.open && !f.dataset.busy && !state.demo && state.user?.id === operator,
    apply:(rows,quantity) => applyReceivingScan(f,lot,rows,quantity),
  }};
  mountCheckerScan(ui);
  // Leaving the dialog or collapsing the scanner invalidates any in-flight media or catalog response.
  const cancel = () => {
    ui.scanJob?.controller.abort();
    ui.scanJob = ui.scanRetry = null;
    delete ui.draft.scanReview;
    ui.scanMessage = '';
  };
  panel.addEventListener('toggle',event => {
    if (event.target === panel && !panel.open) {cancel();paintCheckerScan(ui);}
  });
  // The common dialog is also reused in place, without a close event.
  const observer = new MutationObserver(() => {
    if (!f.isConnected || !dialog.open) {
      cancel();observer.disconnect();
    }
  });
  observer.observe(dialog,{childList:true,attributes:true,attributeFilter:['open']});
}

function applyReceivingScan(f,lot,rows,quantity) {
  if (!lot && quantity !== 1) throw Error('Choose one physical copy here. For multiple copies, use Receive a lot.');
  const lines = rows.map(row => {
    const printing = row.candidates.find(item => item.id === row.selected);
    if (!printing || !row.confirmed || !scanReady(row)) throw Error('Confirm the physical printing before adding it.');
    return {printing,catalog_id:printing.id,name:printing.name,set_name:printing.set_name,number:printing.number,
      language:printing.language,kind:row.kind,quantity:Number(row.quantity),finish:row.finish,
      condition:row.kind === 'raw' ? row.condition : '',
      grading_company:row.kind === 'graded' ? row.grading_company : '',grade:row.kind === 'graded' ? row.grade : ''};
  });
  if (lot) {
    if (receiptDraft() !== lot || lot.draft.trade_credit) throw Error('Reopen the supplier lot before adding these cards.');
    checkLotSize(lot.draft,-1,quantity,lines.length);
    syncLotHeader(f);
    lot.draft.lines.push(...lines);
    saveLotDraft();
    f.querySelector('.lot-breakdown').innerHTML = lotBreakdown(lot.draft);
    return 'Added to the receiving draft. Edit each line to choose its stock class and enter prices before receiving the lot.';
  }
  const line = lines[0], selection = catalogState(f);
  if (selection.chosen) removeCatalogChoice(f);
  selection.results = [line.printing];
  chooseCatalogPrinting(f,0);
  for (const name of ['kind','finish','condition','grading_company','grade']) f.elements.namedItem(name).value = line[name];
  f.elements.cert_number.value = '';
  f.elements.cardladder_id.value = '';
  toggleKind();
  f.dispatchEvent(new Event('printingchange'));
  return 'Printing added to the receiving form. Check the acquisition details and price, then receive the card.';
}

function openLot() {
  const flow=receiptDraft(), draft=flow.draft;
  if(draft.tradePending) return pendingTradeScreen(flow);
  const trade=Boolean(draft.trade_credit) && manager();
  const mode=manager()?input('intake_type','Acquisition',{wide:true,value:trade?'trade':'supplier',
    list:[['supplier','Supplier invoice'],['trade','Counter trade-in for store credit']]}):'';
  openDialog(trade?'Receive a trade-in':'Receive a lot', '<form data-lot-form="header"><div class="dialog-body"><div class="form-grid">' +mode+
    (trade?'<input type="hidden" name="supplier" value="Counter trade-in">':
      input('supplier', 'Supplier or consignor account', { ...required, value: draft.supplier, attrs:'maxlength="200"' })) +
    input('reference', trade?'Unique trade-in reference':'Supplier invoice or acquisition reference', {
      ...required, value: draft.reference, attrs:trade?'maxlength="128"':'maxlength="200"' }) +
    input('location', 'Receiving location', { ...required, value: draft.location, attrs:'maxlength="200"' }) +
    input('total_eur', trade?'Agreed trade-in credit (€)':'Acquisition cost for the lot (€)', { ...eur, value: draft.total_eur,
      hint:trade?'':'For consignment, enter zero and use per-copy allocation for one owner and agreement.' }) +
    input('allocation', 'Allocate acquisition cost', { wide: true, value: draft.allocation,
      list: [['per_unit','Enter a cost for each copy'],['equal','Split the invoice total equally across copies']],
      hint: 'Equal allocation assigns any remaining cents to the first copies in line order.' }) +
    '<div class="wide"><h3>Invoice lines</h3><div class="lot-breakdown">' + lotBreakdown(draft) + '</div>' +
    btn('Add card line', 'lot-add-line', 'plus', 'secondary') + ' ' + btn('Add store product','lot-product-line','box') + ' ' + btn('Import CSV','lot-csv') +
    '</div>'+(trade?'<label class="credit-check wide"><input type="checkbox" name="authorize_credit" required> I have checked the physical items and approve issuing the full agreed cost as store credit.</label>':'')+
    '</div><div class="form-error" role="alert" hidden></div></div>' +
    '<footer class="dialog-foot">' + btn('Recent lots', 'lot-history') +
    (draft.lines.length ? btn('Discard draft','lot-discard','','small-btn') : '') +
    '<button type="submit" class="btn primary">'+(trade?'Receive and issue credit':'Receive lot')+'</button></footer></form>', {size:'large'});
  if (!trade) mountReceivingScan(dialog.querySelector('[data-lot-form="header"]'),flow);
}
function editLotLine(index) {
  const { draft } = receiptDraft();
  const line = draft.lines[index] || {};
  if (line.product_sku) return productLotLine(line.product_sku,index);
  const moneyField = n => n == null ? '' : (n/100).toFixed(2);
  openDialog(index < 0 ? 'Add a card line' : 'Edit card line',
    '<form data-lot-form="line" data-row="' + index + '"><div class="dialog-body"><div class="form-grid">' +
    printingPicker(line) + input('kind', 'Card type', {value:line.kind || 'raw',list:[['raw','Ungraded'],['graded','Graded']]}) +
    stockClassField(line.stock_class||'',!draft.trade_credit && draft.allocation==='per_unit')+
    lotConsignmentFields(line,draft.lines,true)+
    input('quantity', 'Copies', { ...required, type:'number', attrs:'min="1" max="'+lotUnitLimit+'" step="1"', value:line.quantity || 1 }) +
    input('finish', 'Finish', { ...required, value:line.finish || '', list:[['','Choose finish'],'Normal','Holo','Reverse holo','Other'] }) +
    input('condition', 'Condition', { ...required, value:line.condition || '', list:[['','Choose condition'],'NM','MT','EX','GD','LP','PL','PO'] }) +
    input('grading_company','Grader',{ value:line.grading_company || '', attrs:'maxlength="200"' }) +
    input('grade','Grade',{ value:line.grade || '', attrs:'maxlength="200"' }) +
    input('cert_number','Certificate number',{ value:line.cert_number || '', attrs:'maxlength="200"' }) +
    input('price_eur','Asking price per copy (€)',{ ...eur,value:moneyField(line.price_cents) }) +
    (draft.allocation === 'per_unit' ? input('unit_eur','Acquisition cost per copy (€)',{ ...eur,value:moneyField(line.unit_cost_cents) }) : '') +
    buyInPanel() +
    '</div><div class="form-error" role="alert" hidden></div></div><footer class="dialog-foot">' +
    btn('Back to lot','receive-lot') + '<button type="submit" class="btn primary">Save line</button></footer></form>', {size:'large'});
  const f = dialog.querySelector('[data-lot-form="line"]');
  bindStockClass(f,'unit_eur');
  setLotLineKind(f);
  if (line.printing) {
    catalogState(f).results = [line.printing];
    chooseCatalogPrinting(f,0);
  }
  bindBuyIn(f,line.buyInComparison);
}
function setLotLineKind(f) {
  const graded = f.elements.kind.value === 'graded';
  for (const key of ['finish','condition','grading_company','grade','cert_number']) {
    const el = f.elements.namedItem(key);
    const visible = ['finish','condition'].includes(key) ? !graded : graded;
    el.disabled = !visible;
    el.required = visible && key !== 'cert_number';
    el.closest('label').hidden = !visible;
  }
}
async function storeLotLine(f) {
  const { draft } = receiptDraft();
  const index = Number(f.dataset.row);
  const quantity = Number(f.elements.quantity.value);
  checkLotSize(draft,index,quantity);
  const row = { ...lotClassInput(f),quantity, price_cents:toCents(f.elements.price_eur.value), printing:catalogState(f).chosen };
  for (const key of ['name','set_name','number','language','kind','finish','condition','grading_company','grade','cert_number']) {
    const el = f.elements.namedItem(key);
    if (!el.disabled || key === 'language') row[key] = el.value.trim();
  }
  if (row.printing) row.catalog_id = row.printing.id;
  if (row.cert_number && quantity > 1) throw Error('Enter each certified slab on its own line.');
  if (draft.allocation === 'per_unit') row.unit_cost_cents = toCents(f.elements.unit_eur.value);
  const quoteFields = await buyInReceipt(f);
  if (quoteFields.buy_in_quote_id) Object.assign(row,quoteFields,{buyInComparison:buyInSessions.get(f).quote});
  if (index < 0) draft.lines.push(row);
  else draft.lines[index] = row;
  saveLotDraft();
  openLot();
}
async function submitLot(f) {
  syncLotHeader(f);
  const flow = receiptDraft(), draft = flow.draft;
  const submitted = JSON.stringify(draft);
  const lines = draft.lines.map(row => {
    const { printing, unit_cost_cents, buyInComparison, ...fields } = row;
    if (buyInComparison && !freshBuyIn(buyInComparison)) {
      f.querySelector('.lot-breakdown').innerHTML = lotBreakdown(draft);
      throw Error('The purchase comparison for '+row.name+' expired. Edit the line to renew it or choose Remove expired comparison.');
    }
    if (draft.allocation === 'per_unit') {
      if (unit_cost_cents == null) throw Error('Edit each line to enter its acquisition cost per copy.');
      fields.unit_cost_cents = unit_cost_cents;
    }
    return fields;
  });
  if (!lines.length) throw Error('Add at least one card line before receiving the lot.');
  if (lines.some(row=>!row.stock_class)) throw Error('Choose a stock class for each line before receiving this lot.');
  const total = toCents(draft.total_eur);
  if (draft.allocation === 'per_unit' && lines.reduce((cents,line) => cents + line.quantity * line.unit_cost_cents, 0) !== total)
    throw Error('The sum of all unit costs must equal the supplier invoice total.');
  const payload = { supplier:draft.supplier, reference:draft.reference, location:draft.location,
    allocation:draft.allocation, total_cost_cents:total, lines };
  if(draft.trade_credit) return postTrade(flow,payload,f.elements.authorize_credit?.checked);
  const result = await call('/api/actions/receive_lot',payload,draft.token);
  if (lotSession === flow && JSON.stringify(draft) === submitted) clearLotDraft(flow);
  if (f.isConnected && dialog.open) showReceivedLot(result.lot);
  else toast('Received lot ' + result.lot.lot_id + '.');
  await refresh();
}

const lotPreviews = new WeakMap();
function decodeLotCsv(bytes, encoding) {
  if (!bytes.length || bytes.length > 400 * 1024) throw Error('Choose a non-empty CSV of up to 200 KiB of decoded text.');
  let codec = encoding === 'windows-1252' ? encoding : 'utf-8';
  if (bytes[0] === 0xff && bytes[1] === 0xfe) codec = 'utf-16le';
  if (bytes[0] === 0xfe && bytes[1] === 0xff) codec = 'utf-16be';
  let content;
  try { content = new TextDecoder(codec, {fatal:true}).decode(bytes); }
  catch { throw Error('Check the text encoding or save the CSV as UTF-8.'); }
  if (new TextEncoder().encode(content).length > 200 * 1024) throw Error('The supplier CSV exceeds 200 KiB of decoded text.');
  return content;
}
function importLotDialog() {
  openDialog('Import supplier CSV','<form data-lot-form="csv"><div class="dialog-body"><div class="form-grid">' +
    '<p class="form-intro wide">Use one line per card printing, with a quantity and asking price in euros. You can review and edit the lines before receiving the lot.</p>' +
    '<a class="catalog-art wide" href="/static/receiving-template.csv" download>Download the receiving template</a>' +
    input('supplier_file','Supplier CSV',{type:'file',required:true,wide:true,attrs:'accept=".csv,.tsv,text/csv,text/tab-separated-values"',
      hint:'Comma, semicolon and tab delimiters are supported.'}) +
    input('encoding','Text encoding',{list:[['auto','UTF-8 or Unicode with BOM'],['windows-1252','Western European (Windows-1252)']]}) +
    input('fallback_class','When a CSV row has no stock class',{list:[['','Review each line'],['used','Used · margin scheme'],['new','New · normal VAT']],
      hint:'Consigned rows need consignor_ref, agreement_ref, owner_bps (8250 for an 82.5% owner share), and zero unit cost.'})+
    '<div class="wide"><button type="submit" class="btn secondary">Preview rows</button></div></div>' +
    '<div class="lot-csv-preview" role="status"></div><div class="form-error" role="alert" hidden></div></div>' +
    '<footer class="dialog-foot">' + btn('Back to lot','receive-lot') +
    btn('Add previewed lines to draft','lot-use-csv','','primary','disabled') + '</footer></form>',{size:'large'});
}
function resetLotPreview(f) {
  lotPreviews.delete(f);
  f.dataset.revision = newActionToken();
  f.querySelector('.lot-csv-preview').replaceChildren();
  f.querySelector('[data-act="lot-use-csv"]').disabled = true;
}
async function previewLotFile(f) {
  resetLotPreview(f);
  const revision = f.dataset.revision;
  const file = f.elements.supplier_file.files[0];
  if (!file || !file.size || file.size > 400 * 1024) throw Error('Choose a non-empty CSV of up to 200 KiB of decoded text.');
  const content = decodeLotCsv(new Uint8Array(await file.arrayBuffer()),f.elements.encoding.value);
  const draft = receiptDraft().draft;
  const result = await call('/api/receiving/preview',{content,allocation:draft.allocation,fallback_class:f.elements.fallback_class?.value||''});
  if (!f.isConnected || f.dataset.revision !== revision) return;
  const box = f.querySelector('.lot-csv-preview');
  if (result.issues.length) {
    box.innerHTML = '<h3>Check these rows</h3><ul>' + result.issues.map(issue =>
      '<li>Row ' + esc(issue.row) + ' · ' + esc(issue.message) + '</li>').join('') + '</ul>';
    return;
  }
  checkLotSize(draft,-1,result.copy_count,result.lines.length);
  const total = draft.allocation === 'per_unit' ? ' · Cost ' + money(result.line_cost_cents) : '';
  const linesText = result.lines.length === 1 ? '1 line' : result.lines.length + ' lines';
  const copiesText = result.copy_count === 1 ? '1 copy' : result.copy_count + ' copies';
  box.innerHTML = '<h3>' + linesText + ' · ' + copiesText + esc(total) + '</h3>' +
    lotTable(['Card printing','Qty','Ask per copy'],result.lines.map(row => '<tr><td><strong>' + esc(row.name) +
      '</strong><small class="sub">' + esc([row.stock_class && stockClassLabels[row.stock_class],consignmentLotDescription(row),row.set_name,row.number && '#' + row.number,row.language,
        row.kind === 'graded' ? [row.grading_company,row.grade,row.cert_number].filter(Boolean).join(' ') :
          [row.finish,row.condition].filter(Boolean).join(' ')].filter(Boolean).join(' · ')) + '</small></td><td>' +
      row.quantity + '</td><td>' + esc(money(row.price_cents)) + '</td></tr>').join(''));
  lotPreviews.set(f,result.lines);
  f.querySelector('[data-act="lot-use-csv"]').disabled = false;
}
const lotPageSize=120;
function lotRanges(count) {
  const options=[];
  for(let start=0;start<count;start+=lotPageSize) {
    options.push('<option value="'+start+'">'+(start+1)+'–'+Math.min(start+lotPageSize,count)+'</option>');
  }
  return options.join('');
}
function lotLabelsUrl(lot,start) {
  return '/labels?lot='+encodeURIComponent(lot.lot_id)+'&sheet='+(1+Math.floor(start/lotPageSize));
}
function lotCopyList(copies,start) {
  return '<ul>'+copies.slice(start,start+lotPageSize).map(copy => '<li><button type="button" class="small-btn" data-detail="'+
    esc(copy.card_id)+'">'+esc(copy.card_id)+'</button> · '+esc(money(copy.cost_cents))+'</li>').join('')+'</ul>';
}
function showReceivedLot(lot) {
  const sheets = (lot.copy_count>lotPageSize?'<label>Sticker sheet <select data-lot-print-range>'+lotRanges(lot.copy_count)+'</select></label> ':'')+
    '<a class="btn secondary" data-lot-print href="'+esc(lotLabelsUrl(lot,0))+'" target="_blank" rel="noopener">Print QR labels</a>';
  const lines = lot.lines.map((line,index) => '<details data-lot-line="'+index+'"><summary><strong>' + esc(line.name) + '</strong> · ' +
    line.quantity + (line.quantity === 1 ? ' copy' : ' copies') + ' · ' + esc(money(line.line_cost_cents)) +
    (line.stock_class?' · '+esc(stockClassLabels[line.stock_class]):'')+
    '</summary><div data-lot-line-content></div></details>').join('');
  openDialog('Received lot', '<div class="dialog-body">' + details([['Lot',lot.lot_id],['Supplier',lot.supplier],
    ['Invoice or reference',lot.reference],['Received',dateFmt(lot.created_at,true)],['Received by',lot.actor_name],
    ['Location',lot.location],['Copies',lot.copy_count],['Acquisition cost',money(lot.total_cost_cents)]]) +
    '<div data-lot-units><h3>Copies and cost allocation</h3>' + lines + '<div class="detail-actions">' + sheets + '</div></div></div>' +
    '<footer class="dialog-foot">' + btn('Recent lots','lot-history') + btn('Done','close','','primary') + '</footer>', {size:'large'});
  const units=dialog.querySelector('[data-lot-units]');
  units.addEventListener('toggle',event=>{
    const section=event.target;
    if (!section.matches('details[data-lot-line]')) return;
    const content=section.querySelector('[data-lot-line-content]');
    if (!section.open) { content.replaceChildren(); return; }
    const copies=lot.lines[Number(section.dataset.lotLine)].copies;
    content.innerHTML=(copies.length>lotPageSize?'<label>Copies <select data-lot-copy-range>'+lotRanges(copies.length)+'</select></label>':'')+
      '<div data-lot-copy-list>'+lotCopyList(copies,0)+'</div>';
  },true);
  units.addEventListener('change',event=>{
    const field=event.target,start=Number(field.value);
    if (field.matches('[data-lot-print-range]')) units.querySelector('[data-lot-print]').href=lotLabelsUrl(lot,start);
    if (field.matches('[data-lot-copy-range]')) {
      const section=field.closest('details');
      section.querySelector('[data-lot-copy-list]').innerHTML=lotCopyList(lot.lines[Number(section.dataset.lotLine)].copies,start);
    }
  });
}
async function searchLots(f, append=false) {
  const query = f.elements.q.value.trim();
  const params = new URLSearchParams({q:query});
  if (append && f.dataset.before) params.set('before',f.dataset.before);
  const revision = newActionToken();
  f.dataset.revision = revision;
  const result = await call('/api/receiving/lots?' + params);
  if (!f.isConnected || f.dataset.revision !== revision) return;
  const items = f.querySelector('.lot-list');
  if (!append) items.replaceChildren();
  if (!result.lots.length && !append) items.textContent = 'No receiving lots found.';
  for (const lot of result.lots) {
    items.insertAdjacentHTML('beforeend','<p>' +
      btn(lot.reference, 'lot-view','','small-btn','data-lot="' + esc(lot.lot_id) + '"') + ' · ' +
      esc(lot.supplier) + ' · ' + lot.copy_count + ' copies · ' + esc(money(lot.total_cost_cents)) +
      '<small class="sub">' + esc(dateFmt(lot.created_at,true)) + '</small></p>');
  }
  f.dataset.before = result.next_before || '';
  f.querySelector('[data-act="lot-earlier"]').hidden = !result.next_before;
}
async function showLotHistory() {
  openDialog('Recent receiving lots', '<form data-lot-form="history"><div class="dialog-body">' +
    input('q','Find by supplier, invoice or lot ID',{attrs:'maxlength="200"'}) +
    '<button type="submit" class="btn secondary">Search lots</button><div class="lot-list" aria-live="polite">Loading lots…</div>' +
    btn('Earlier lots','lot-earlier','','small-btn','hidden') + '<div class="form-error" role="alert" hidden></div></div>' +
    '<footer class="dialog-foot">' + btn('Receive a lot','receive-lot') + btn('Done','close','','primary') + '</footer></form>',{size:'large'});
  await searchLots(dialog.querySelector('[data-lot-form="history"]'));
}

document.addEventListener('input', e => {
  const f = e.target.form;
  if (f?.dataset.lotForm !== 'header') return;
  syncLotHeader(f);
  if (['allocation','total_eur'].includes(e.target.name)) f.querySelector('.lot-breakdown').innerHTML = lotBreakdown(receiptDraft().draft);
});
document.addEventListener('change', e => {
  if(e.target.form?.dataset.lotForm==='header' && e.target.name==='intake_type') {
    syncLotHeader(e.target.form);
    if(!receiptDraft().draft.trade_credit && receiptDraft().draft.supplier==='Counter trade-in') {
      receiptDraft().draft.supplier='';saveLotDraft();
    }
    openLot();
    return;
  }
  if (e.target.form?.dataset.lotForm === 'line' && e.target.name === 'kind') setLotLineKind(e.target.form);
  if (e.target.form?.dataset.lotForm === 'csv') resetLotPreview(e.target.form);
});
document.addEventListener('click', async e => {
  const b = e.target.closest?.('[data-act]');
  if (!b) return;
  const action = b.dataset.act;
  try {
    if (action === 'receive-lot') openLot();
    if (action === 'lot-csv') {
      syncLotHeader(b.form);
      importLotDialog();
    }
    if (action === 'lot-use-csv') {
      const rows = lotPreviews.get(b.form);
      if (rows) {
        receiptDraft().draft.lines.push(...rows);
        saveLotDraft();
        openLot();
      }
    }
    if (action === 'lot-discard') {
      syncLotHeader(b.form);
      openDialog('Discard this receiving draft?', '<div class="dialog-body"><p>This clears the unposted supplier details and card lines on this till.</p></div>' +
        '<footer class="dialog-foot">' + btn('Keep draft','receive-lot') + btn('Discard draft','lot-confirm-discard','','danger') + '</footer>');
    }
    if (action === 'lot-confirm-discard') { clearLotDraft(); openLot(); }
    if (action === 'lot-add-line' || action === 'lot-edit-line') {
      syncLotHeader(b.form);
      await editLotLine(action === 'lot-add-line' ? -1 : Number(b.dataset.row));
    }
    if (action === 'lot-remove-line') {
      syncLotHeader(b.form);
      receiptDraft().draft.lines.splice(Number(b.dataset.row),1);
      saveLotDraft();
      openLot();
    }
    if (action === 'lot-remove-comparison') {
      const row = receiptDraft().draft.lines[Number(b.dataset.row)];
      if (row?.buyInComparison && !freshBuyIn(row.buyInComparison)) {
        delete row.buyInComparison;
        delete row.buy_in_quote_id;
        delete row.buy_in_variant;
        saveLotDraft();
        b.form.querySelector('.lot-breakdown').innerHTML = lotBreakdown(receiptDraft().draft);
      }
    }
    if (action === 'lot-history') await showLotHistory();
    if (action === 'lot-earlier') await searchLots(b.form,true);
    if (action === 'lot-view') {
      const result = await call('/api/receiving/lots/' + encodeURIComponent(b.dataset.lot));
      if (b.isConnected) showReceivedLot(result.lot);
    }
  } catch (error) { formError(dialog,error.message); }
});
document.addEventListener('submit', async e => {
  const f = e.target;
  const action = f.dataset.lotForm;
  if (!action) return;
  e.preventDefault();
  if (f.dataset.busy) return;
  f.dataset.busy = '1';
  const button=f.querySelector('button[type="submit"]');
  button.disabled = true;
  f.querySelector('.form-error').hidden = true;
  try {
    if (action === 'line') await storeLotLine(f);
    if (action === 'header') await submitLot(f);
    if (action === 'history') await searchLots(f);
    if (action === 'csv') await previewLotFile(f);
  } catch (error) { formError(f,error.message); }
  finally {
    delete f.dataset.busy;
    button.disabled = false;
  }
});
