'use strict';

const scanConditions=[['MT','Mint'],['NM','Near Mint'],['EX','Excellent'],['GD','Good'],['LP','Light Played'],['PL','Played'],['PO','Poor']];

function scanJpeg(source,width,height) {
  if (!width || !height) throw Error('The image has no readable dimensions.');
  const canvas=document.createElement('canvas');
  try {
    for (const edge of [960,720]) {
      const scale=Math.min(1,edge/Math.max(width,height));
      canvas.width=Math.max(1,Math.round(width*scale));
      canvas.height=Math.max(1,Math.round(height*scale));
      const ctx=canvas.getContext('2d');
      if(!ctx) throw Error('This browser cannot prepare images. Try another browser or find the card below.');
      ctx.fillStyle='#fff';
      ctx.fillRect(0,0,canvas.width,canvas.height);
      ctx.drawImage(source,0,0,canvas.width,canvas.height);
      for (const quality of [0.86,0.68]) {
        const url=canvas.toDataURL('image/jpeg',quality), prefix='data:image/jpeg;base64,';
        if(url.startsWith(prefix) && url.length>prefix.length && url.length-prefix.length<=666664) return url.slice(prefix.length);
      }
    }
    throw Error('This image is too large to scan. Crop the photo and try again.');
  } finally {canvas.width=canvas.height=1;}
}

function scanMediaEvent(media,event,signal,start) {
  return new Promise((resolve,reject)=>{
    const stop=()=>{
      clearTimeout(timer);
      media.removeEventListener(event,ready);
      media.removeEventListener('error',failed);
      signal.removeEventListener('abort',abort);
    };
    const ready=()=>{stop();resolve();};
    const failed=()=>{stop();reject(Error('This phone could not read that file. Try a JPEG photo.'));};
    const abort=()=>{stop();reject(Error('Scan cancelled.'));};
    const timer=setTimeout(failed,12000);
    media.addEventListener(event,ready);
    media.addEventListener('error',failed);
    signal.addEventListener('abort',abort,{once:true});
    if(signal.aborted) return abort();
    try { start(); } catch(error) { stop();reject(error); }
  });
}

async function scanPhoto(file,signal) {
  if(!file || !file.size) throw Error('Choose a photo that shows the cards.');
  if(!(file.type.startsWith('image/') || (!file.type && /\.(jpg|jpeg|png|webp|avif|heic|heif)$/i.test(file.name))))
    throw Error('Choose a photo, such as a JPEG or PNG.');
  if(file.size>32*1024*1024) throw Error('Choose a photo smaller than 32 MiB.');
  if(typeof URL.createObjectURL!=='function') throw Error('This browser cannot read local photos. Use the catalog search.');
  const media=document.createElement('img'),url=URL.createObjectURL(file);
  try {
    await scanMediaEvent(media,'load',signal,()=>{media.src=url;});
    return scanJpeg(media,media.naturalWidth,media.naturalHeight);
  } finally {media.removeAttribute('src');URL.revokeObjectURL(url);}
}

function scanOptions(options,selected,placeholder) {
  return (placeholder?'<option value="">'+esc(placeholder)+'</option>':'')+
    options.map(([value,label])=>'<option value="'+esc(value)+'"'+(String(value)===String(selected)?' selected':'')+'>'+esc(label)+'</option>').join('');
}

function scanRows(cards) {
  return (cards || []).slice(0,40).map(card=>{
    const candidates=(card.candidates || []).filter(c=>c.id && c.name).slice(0,3);
    const finish=checkerFinishes.find(f=>f.toLowerCase()===String(card.finish).toLowerCase()) || '';
    return {id:newActionToken(),reading:[card.name,card.set_name,card.number].filter(Boolean).join(' · ') || 'Unidentified card',
      candidates,selected:candidates.length===1 && !card.ambiguous?candidates[0].id:'',
      note:card.note || '',quantity:Number.isInteger(card.quantity) && card.quantity>0?String(card.quantity):'',
      kind:'raw',finish,condition:'',grading_company:'',grade:'',confirmed:false,searchOpen:!candidates.length,
      query:[card.name,card.number].filter(Boolean).join(' '),language:card.language || 'English'};
  });
}

function scanDefaultCondition(ui) {
  try {
    const saved=localStorage.getItem(ui.scope+':scan-condition');
    if(scanConditions.some(([key])=>key===saved)) return saved;
  } catch {}
  return ui.scanCondition || 'NM';
}

function checkerScanRows(cards,condition) {
  return scanRows(cards).map((row,i)=>{
    const card=cards[i];
    row.condition=condition;
    row.identityConfident=card.identity_confident===true && row.candidates.length===1;
    row.auto=row.identityConfident && card.quantity_certain===true && card.card_type==='Ungraded';
    if(card.card_type==='Graded') {row.kind='graded';row.quantity='1';}
    else if(card.card_type!=='Ungraded') row.note=[row.note,'Check whether this card is graded.'].filter(Boolean).join(' ');
    if(row.identityConfident) row.selected=row.candidates[0].id;
    row.assumedFinish=!row.finish;
    if(row.assumedFinish) {
      row.finish='Normal';
      if(!row.auto) row.note=[row.note,'Normal finish is assumed. Correct it if needed.'].filter(Boolean).join(' ');
    }
    return row;
  });
}

function scanReady(row) {
  return row.candidates.some(c=>c.id===row.selected) && checkerFinishes.includes(row.finish) &&
    Number.isSafeInteger(Number(row.quantity)) && Number(row.quantity)>=1 && Number(row.quantity)<=checkerMaxCopies &&
    (row.kind==='graded' ? Number(row.quantity)===1 && Boolean(row.grading_company.trim() && row.grade.trim()) :
      scanConditions.some(([condition])=>condition===row.condition));
}

function scanSelect(key,title,options,value,placeholder) {
  return '<label class="field"><span>'+esc(title)+'</span><select data-scan-field="'+key+'">'+scanOptions(options,value,placeholder)+'</select></label>';
}

function scanRow(row,index) {
  const languages=state.catalog_languages?.length?state.catalog_languages:['English'];
  const matches=row.candidates.map(c=>[c.id,[c.name,c.set_name,checkerNumber(c),c.language].filter(Boolean).join(' · ')]);
  const slab=row.kind==='graded';
  return '<li data-scan-row="'+esc(row.id)+'"><h3>'+esc((index+1)+'. '+row.reading)+'</h3>'+
    (row.note?'<p class="pc-scan-note">'+esc(row.note)+'</p>':'')+
    scanSelect('selected','Catalog printing',matches,row.selected,matches.length?'Choose the matching printing':'Find the printing below')+
    '<details class="pc-scan-search" '+(row.searchOpen?'open':'')+'><summary>Search for a different printing</summary>'+
    '<label class="field"><span>Card name, set or collector number</span><input data-scan-field="query" value="'+esc(row.query)+'" maxlength="160"></label>'+
    scanSelect('language','Printed language',languages.map(l=>[l,l]),row.language)+
    '<button type="button" class="btn small-btn" data-scan-action="find">Find printings</button>'+
    '<span class="pc-scan-note" role="status" data-scan-search-status>'+esc(row.searchMessage || '')+'</span></details>'+
    '<div class="pc-scan-fields">'+scanSelect('kind','Card type',[['raw','Ungraded'],['graded','Graded']],row.kind)+
    scanSelect('finish','Finish',checkerFinishes.map(f=>[f,f]),row.finish,'Choose finish')+
    (slab?'<label class="field"><span>Grader</span><input data-scan-field="grading_company" maxlength="60" value="'+esc(row.grading_company)+'" placeholder="e.g. PSA"></label>'+
      '<label class="field"><span>Grade</span><input data-scan-field="grade" maxlength="40" value="'+esc(row.grade)+'" placeholder="e.g. 10"></label>':
      scanSelect('condition','Condition',scanConditions,row.condition,'Choose condition'))+
    '<label class="field"><span>Copies</span><input type="number" inputmode="numeric" step="1" min="1" max="'+(slab?'1':checkerMaxCopies)+
    '" data-scan-field="quantity" value="'+esc(row.quantity)+'"></label></div>'+
    '<label class="pc-scan-confirm"><input type="checkbox" data-scan-field="confirmed" '+(row.confirmed?'checked ':'')+(!scanReady(row)?'disabled':'')+
    '><span>I checked the printing, '+(slab?'grade':'condition')+', finish and number of copies.</span></label>'+
    '<button type="button" class="btn small-btn" data-scan-action="omit">Skip this card</button></li>';
}

function scanButton(action,label,style='secondary') {
  return '<button type="button" class="btn '+style+'" data-scan-action="'+action+'">'+esc(label)+'</button>';
}

// Receiving owns an in-memory review and writes confirmed matches into its existing intake form.
function scanActive(ui) { return ui.intake ? ui.intake.active() : checkerActive(ui); }
function scanLocked(ui) { return ui.intake ? !ui.intake.active() : checkerLocked(ui); }
function saveScanReview(ui) { if (!ui.intake) checkerSave(ui); }
function paintScanTotals(ui) { if (!ui.intake) checkerPaintTotals(ui); }

function scanSetConditions(ui,condition) {
  const rows=ui.draft.scanReview?.cards.filter(r=>r.kind==='raw') || [];
  if(scanLocked(ui) || rows.length<2 || !scanConditions.some(([key])=>key===condition)) return;
  for(const row of rows) {row.condition=condition;row.confirmed=false;}
  ui.scanMessage='Condition applied to '+rows.length+' ungraded cards. Check each row before adding it.';
  saveScanReview(ui);paintCheckerScan(ui);
  ui.root.querySelector('[data-scan-condition-all]')?.focus({preventScroll:true});
}

function paintCheckerScan(ui) {
  const host=ui.root?.querySelector('[data-checker-scan]');
  if(!host) return;
  if(ui.camera) { paintCheckerCamera(ui,host);return; }
  const review=ui.draft.scanReview, job=ui.scanJob;
  const count=review?.cards.filter(r=>r.confirmed && scanReady(r)).length || 0;
  const controls=state.demo?'<p>Open the signed-in store register to scan cards.</p>':
    review?.cards.length ? '<p>Check each match against the cards in front of you.</p>'+
      (review.notice?'<p class="pc-scan-note">'+esc(review.notice)+'</p>':'')+
      (review.cards.filter(r=>r.kind==='raw').length>1?'<label class="field"><span>Set condition for all ungraded cards</span>'+
        '<select data-scan-condition-all>'+scanOptions(scanConditions,'','Choose to apply to all')+'</select></label>':'')+
      '<ol class="pc-scan-list">'+review.cards.map(scanRow).join('')+'</ol><div class="pc-scan-actions">'+
      '<button type="button" class="btn primary" data-scan-action="add" '+(!count?'disabled':'')+'>Add reviewed cards'+(count?' ('+count+')':'')+'</button>'+
      scanButton('discard','Discard remaining scan')+'</div>':
    job?'<p role="status">'+esc(job.status)+'</p>'+scanButton('cancel','Cancel scan'):
    (ui.intake?'<p>Choose a photo that shows the card fronts and collector numbers, then review the matches.</p>':
      '<p>Choose a photo that shows the card fronts and collector numbers. Clear matches go straight into the editable deal draft.</p>'+
      '<label class="field"><span>Default scan condition</span><select data-scan-default>'+scanOptions(scanConditions,scanDefaultCondition(ui))+'</select></label>')+
    '<div class="pc-scan-actions">'+(ui.intake?'':scanButton('camera','Open price-check camera'))+scanButton('photo','Take photo')+scanButton('library','Choose photo')+'</div>'+
    '<input type="file" accept="image/*" capture="environment" data-scan-file="photo" hidden>'+
    '<input type="file" accept="image/*" data-scan-file="library" hidden>'+
    (ui.scanRetry?scanButton('retry','Retry matching'):'');
  host.innerHTML=(ui.intake?'':'<h2>Scan cards</h2>')+'<fieldset '+(scanLocked(ui)?'disabled':'')+'>'+controls+'</fieldset>'+
    '<p data-scan-status role="status" tabindex="-1" class="pc-scan-status">'+esc(ui.scanMessage || '')+'</p>';
}

async function startCheckerScan(ui,file) {
  if(scanLocked(ui) || ui.camera || ui.scanJob || ui.draft.scanReview?.cards.length || state.demo) return;
  const job={controller:new AbortController(),status:'Preparing the image…'};
  ui.scanJob=job;ui.scanMessage='';
  const active=()=>scanActive(ui) && ui.scanJob===job && !scanLocked(ui);
  try {
    paintCheckerScan(ui);paintScanTotals(ui);
    if(file) ui.scanRetry=null;
    if(!ui.scanRetry) {
      const photo=await scanPhoto(file,job.controller.signal);
      if(!active()) return;
      ui.scanRetry={photo,condition:ui.intake?'':scanDefaultCondition(ui)};
    }
    const {photo,condition}=ui.scanRetry;
    job.status='Matching the photo to the catalog…';
    paintCheckerScan(ui);
    const result=await call('/api/price-checker/scan',{photo});
    if(active()) finishScanPhoto(ui,result,condition);
  } catch(error) {
    if(active()) {
      ui.scanMessage=error.message || 'The scan could not be completed. Try again or find the printing below.';
      if([400,403,413,415,422].includes(error.status)) ui.scanRetry=null;
    }
  } finally {
    if(ui.scanJob===job) {
      ui.scanJob=null;
      if(scanActive(ui)) {
        paintCheckerScan(ui);paintScanTotals(ui);
        ui.root.querySelector(ui.draft.scanReview?'[data-scan-field="selected"]':'[data-scan-status]')?.focus({preventScroll:true});
      }
    }
  }
}

function finishScanPhoto(ui,result,condition) {
  ui.scanRetry=null;
  const notice=result.notice || '';
  const cards=ui.intake?scanRows(result.cards):checkerScanRows(result.cards,condition);
  if(!cards.length) {
    ui.scanMessage=notice || 'No readable cards found. Try a closer photo with the collector numbers in focus.';
    return;
  }
  ui.draft.scanReview={cards,notice};
  if(!ui.intake) {
    const ready=cards.filter(row=>row.auto && scanReady(row));
    if(ready.length) {
      for(const row of ready) row.confirmed=true;
      scanAdd(ui);
      if(!ui.draft.scanReview && notice) ui.scanMessage+=' '+notice;
    } else ui.scanMessage='Check the uncertain matches below.';
  }
  saveScanReview(ui);
}

async function scanFind(ui,row) {
  if(!row.query.trim()) {row.searchMessage='Enter a name, set or collector number.';paintCheckerScan(ui);return;}
  const key=newActionToken(),query=row.query,language=row.language;
  row.searchKey=key;row.searchOpen=true;row.searchMessage='Searching the catalog…';
  paintCheckerScan(ui);
  const current=()=>scanActive(ui) && ui.draft.scanReview?.cards.includes(row) && row.searchKey===key && !scanLocked(ui);
  try {
    const result=await call('/api/catalog/search?'+new URLSearchParams({q:query.trim(),language}));
    if(!current()) return;
    row.candidates=(result.items || []).slice(0,24);row.selected='';row.confirmed=false;
    row.searchMessage=row.candidates.length?'Choose the matching printing above.':'No matches. Try a different name, language or collector number.';
  } catch(error) { if(!current()) return;row.searchMessage=error.message; }
  delete row.searchKey;
  saveScanReview(ui);paintCheckerScan(ui);
  ui.root.querySelector('[data-scan-row="'+row.id+'"] [data-scan-field="'+(row.candidates.length?'selected':'query')+'"]')?.focus({preventScroll:true});
}

function scanAdd(ui) {
  if(scanLocked(ui) || !ui.draft.scanReview) return;
  const rows=ui.draft.scanReview.cards, ready=rows.filter(r=>r.confirmed && scanReady(r));
  if(!ready.length) return;
  const quantity=ready.reduce((n,r)=>n+Number(r.quantity),0);
  if(ui.intake) {
    try { ui.scanMessage=ui.intake.apply(ready,quantity); }
    catch(error) { ui.scanMessage=error.message;paintCheckerScan(ui);return; }
  } else {
    if(ui.draft.lines.length+ready.length>checkerMaxLines || checkerTotals(ui).count+quantity>checkerMaxCopies) {
      ui.scanMessage='These cards would exceed the deal limit. Reduce the quantities or add fewer lines.';
      paintCheckerScan(ui);return;
    }
    const lines=ready.map(row=>{
      const item=row.candidates.find(c=>c.id===row.selected),line=checkerNewLine(item);
      return Object.assign(line,{kind:row.kind,condition:row.condition,finish:row.finish,editedFinish:!row.assumedFinish,
        scanDefaults:row.auto?{condition:row.condition,finish:row.assumedFinish}:null,
        grading_company:row.grading_company,grade:row.grade,quantity:Number(row.quantity)});
    });
    ui.draft.lines.push(...lines);
    ui.draft.reference ||= 'BUY-'+newActionToken().slice(0,12).toUpperCase();
    checkerChangedPrints(ui);
    ui.scanMessage=quantity+' '+(quantity===1?'card added':'cards added')+' to the deal.';
  }
  ui.draft.scanReview.cards=rows.filter(row=>!ready.includes(row));
  if(!ui.draft.scanReview.cards.length) delete ui.draft.scanReview;
  saveScanReview(ui);
  if(ui.intake) paintCheckerScan(ui);
  else render();
}

function mountCheckerScan(ui) {
  const host=ui.root.querySelector('[data-checker-scan]');
  if(!host) return;
  paintCheckerScan(ui);
  if(host.dataset.mounted) return;
  host.dataset.mounted='true';
  const getRow=el=>ui.draft.scanReview?.cards.find(r=>r.id===el.closest('[data-scan-row]')?.dataset.scanRow);
  function edit(field,changed) {
    const row=getRow(field),key=field.dataset.scanField;
    if(scanLocked(ui) || !row || !key) return;
    if(key==='confirmed') row.confirmed=field.checked && Boolean(scanReady(row));
    else {
      row[key]=field.value;row.confirmed=false;
      if(key==='finish') row.assumedFinish=false;
      if(key==='kind' && row.kind==='graded') row.quantity='1';
      if(key==='query' || key==='language') {delete row.searchKey;row.searchMessage='';}
    }
    saveScanReview(ui);
    if(key==='kind' && changed) {
      paintCheckerScan(ui);
      host.querySelector('[data-scan-row="'+row.id+'"] [data-scan-field="kind"]')?.focus({preventScroll:true});
    } else {
      const check=field.closest('[data-scan-row]').querySelector('[data-scan-field="confirmed"]');
      check.disabled=!scanReady(row);check.checked=row.confirmed;
      const count=ui.draft.scanReview.cards.filter(r=>r.confirmed && scanReady(r)).length;
      const add=host.querySelector('[data-scan-action="add"]');
      add.disabled=!count;add.textContent='Add reviewed cards'+(count?' ('+count+')':'');
    }
  }
  host.addEventListener('toggle',e=>{const row=getRow(e.target);if(row && e.target.matches('details'))row.searchOpen=e.target.open;},true);
  host.addEventListener('input',e=>{if(e.target.tagName==='INPUT' && e.target.type!=='checkbox' && e.target.dataset.scanField) edit(e.target,false);});
  host.addEventListener('change',e=>{
    const field=e.target;
    if(field.hasAttribute('data-scan-default') && !ui.intake && !scanLocked(ui) && scanConditions.some(([key])=>key===field.value)) {
      ui.scanCondition=field.value;
      try { localStorage.setItem(ui.scope+':scan-condition',field.value); } catch {}
      return;
    }
    if(field.hasAttribute('data-scan-condition-all')) return scanSetConditions(ui,field.value);
    if(field.dataset.scanFile) {
      const file=field.files[0];
      field.value='';
      if(file) startCheckerScan(ui,file);
    } else if(field.tagName==='SELECT' || field.type==='checkbox') edit(field,true);
  });
  host.addEventListener('click',e=>{
    const button=e.target.closest('[data-scan-action]');
    if(!button || scanLocked(ui)) return;
    const action=button.dataset.scanAction,row=getRow(button);
    if(['photo','library'].includes(action)) return host.querySelector('[data-scan-file="'+action+'"]').click();
    if(action==='camera' && !ui.intake) return startCheckerCamera(ui);
    if(action==='capture-camera') {
      try {captureCheckerPhoto(ui);}
      catch {stopCheckerCamera(ui,'Could not read the camera. Try a photo instead.');}
      return;
    }
    if(action==='next-photo') return nextCheckerPhoto(ui);
    if(action==='camera-choice') return selectCameraChoice(ui,button);
    if(action==='stop-camera') return stopCheckerCamera(ui,'Camera stopped.');
    if(action==='retry') return startCheckerScan(ui);
    if(action==='find' && row) return scanFind(ui,row);
    if(action==='add') return scanAdd(ui);
    if(action==='cancel') {ui.scanJob?.controller.abort();ui.scanJob=null;ui.scanRetry=null;ui.scanMessage='Scan cancelled.';}
    if(action==='discard' || action==='omit') {
      if(action==='omit' && row) ui.draft.scanReview.cards=ui.draft.scanReview.cards.filter(r=>r!==row);
      if(action==='discard' || !ui.draft.scanReview?.cards.length) delete ui.draft.scanReview;
      ui.scanMessage=action==='discard'?'Scan discarded.':'Card skipped.';
      saveScanReview(ui);
    }
    paintCheckerScan(ui);paintScanTotals(ui);
  });
}
