'use strict';

const transferStates = {
  in_transit:'In transit', arrived:'Received', returned:'Returned to source', missing:'Reported missing',
  loss_review:'Awaiting write-off review', written_off:'Written off'
};
const transferSteps = {
  'transfer.dispatched':'Dispatched','transfer.received':'Received','transfer.returned':'Returned to source','transfer.missing':'Reported missing',
  request_writeoff:'Loss investigation submitted',reject_writeoff:'Write-off rejected',writeoff:'Write-off approved'
};
const transferMemory = new Map();

function transferPanel() {
  const pending=readTransferDraft(transferDraftKey('pending')).token;
  return section('Stock transfers',
    `<div class="list-row"><span class="row-main">Send copies between locations and confirm their arrival under a second staff account.</span>${pending?btn('Retry pending handoff','transfer-retry','refresh','small-btn'):''}${btn('View manifests','transfer-board','box','small-btn')}${btn('Send transfer','transfer-send','plus','small-btn')}</div>`);
}

function transferActions(manifest) {
  const attrs = `data-transfer="${esc(manifest.id)}"`;
  const actions = [];
  if (manifest.sender_id !== state.user.id && (manifest.counts.in_transit || manifest.counts.missing)) {
    actions.push(btn('Scan arrivals','transfer-receive','scan','primary',attrs));
    actions.push(btn('Receive back at source','transfer-return','scan','secondary',attrs));
  }
  if (manifest.counts.in_transit) actions.push(btn('Report missing','transfer-flag','warn','secondary',attrs));
  if (manifest.counts.missing) actions.push(btn('Submit loss investigation','transfer-investigate','audit','secondary',attrs));
  return actions.join('');
}

async function transferBoard(status='open',before=null,previous=[]) {
  const params = new URLSearchParams({status});
  if (before) params.set('before',before);
  const data = await call('/api/transfers?'+params);
  const items = previous.concat(data.transfers);
  const list = items.map(item=>`<button type="button" class="list-row" data-act="transfer-detail" data-transfer="${esc(item.id)}"><span class="row-main"><strong>${esc(item.source)} → ${esc(item.destination)}</strong><small>${esc(item.reference)} · ${esc(item.sender)} · ${esc(dateFmt(item.sent_at,true))}</small></span><span class="row-end"><strong>${item.outstanding ? esc(item.outstanding)+' outstanding' : 'Closed'}</strong><small>${esc(item.total)} copies</small></span>${icon('chevron',14)}</button>`).join('');
  openDialog('Transfer manifests',`<div class="dialog-body"><div class="detail-actions">${btn('Open','transfer-board-open','','small-btn')}${btn('Completed','transfer-board-history','','small-btn')}${btn('Send transfer','transfer-send','plus','small-btn')}</div><h3>${status==='history'?'Completed transfers':'Open transfers'}</h3>${list || '<p>No matching transfers.</p>'}${data.next_before ? '<button type="button" class="btn secondary" data-transfer-more>Show more</button>' : ''}</div>`,{size:'large'});
  dialog.querySelector('[data-transfer-more]')?.addEventListener('click',()=>transferBoard(status,data.next_before,items).catch(e=>toast(e.message)));
}

async function showTransfer(id) {
  const m=await call('/api/transfers/'+encodeURIComponent(id));
  const rows=m.copies.map(copy=>{
    const history=copy.history.map(e=>`<li><strong>${esc(transferSteps[e.kind] || e.kind)}</strong> · ${esc(e.actor_name)} · ${esc(dateFmt(e.created_at,true))} · #${esc(e.id)}${e.reason?' · '+esc(e.reason):''}${e.request_id?' · '+esc(e.request_id):''}</li>`).join('');
    return `<div class="list-row"><div class="row-main"><strong>${esc(copy.name)}</strong><small>${esc(copy.card_id)} · ${esc(transferStates[copy.status])}</small><details><summary>Custody history</summary><ul>${history}</ul></details></div></div>`;
  }).join('');
  openDialog('Transfer manifest',`<div class="dialog-body">${details([['From',m.source],['To',m.destination],['Handoff reference',m.reference],['Sent by',m.sender],['Sent at',dateFmt(m.sent_at,true)],['Outstanding',m.outstanding+' of '+m.total]])}<div class="detail-actions">${transferActions(m)}</div>${rows}</div><footer class="dialog-foot">${btn('Back to manifests','transfer-board')}</footer>`,{kicker:m.id,size:'large'});
}

function transferDraftKey(kind, id) {
  return ['keep.transfer',state.demo?'demo':'live',state.user.id,kind,id || 'new'].join('.');
}

function readTransferDraft(key) {
  if (transferMemory.has(key)) return transferMemory.get(key);
  try { return JSON.parse(sessionStorage.getItem(key)) || {}; } catch { return {}; }
}

function storeTransferDraft(key,data) {
  if (data) transferMemory.set(key,data); else transferMemory.delete(key);
  try {
    if (data) sessionStorage.setItem(key,JSON.stringify(data));
    else sessionStorage.removeItem(key);
  } catch { /* Scanning still works when session storage is unavailable. */ }
}

async function transferCommit(kind,p) {
  const path='/api/actions/'+kind+'_transfer', pendingKey=transferDraftKey('pending');
  const scope=transferDraftKey(kind,p.transfer_id), old=readTransferDraft(pendingKey);
  if (old.token && (old.kind!==kind || JSON.stringify(old.payload)!==JSON.stringify(p))) {
    throw Error('Retry the pending handoff in Stock transfers before recording another transfer action.');
  }
  const pending=old.token?old:{kind,payload:p,token:newActionToken()};
  storeTransferDraft(pendingKey,pending);
  let result;
  try {
    result=await call(path,p,pending.token);
  } catch(error) {
    if (error.status>=400 && error.status<500) storeTransferDraft(pendingKey,null);
    throw error;
  }
  storeTransferDraft(pendingKey,null);
  storeTransferDraft(scope,null);
  if (state.user && pendingKey===transferDraftKey('pending')) {
    try {
      await refresh();
      if (state.user && pendingKey===transferDraftKey('pending')) {
        render();
        await showTransfer(result.transfer_id);
      }
    } catch { toast('Recorded transfer '+result.transfer_id+'. Reopen its manifest for the current status.'); }
  }
  return result;
}

function transferScanForm(manifest,returned=false) {
  const kind=manifest?(returned?'return':'receive'):'send', key=transferDraftKey(kind,manifest?.id);
  const place=returned?'source':'destination';
  const draft=readTransferDraft(key);
  const scanned=new Map((Array.isArray(draft.scans)?draft.scans:[]).filter(x=>Array.isArray(x) && typeof x[0]==='string'));
  const fields=(manifest?'':input('source','Current source location',{value:draft.source || '',required:true,wide:true})) +
    input(place,manifest?'Confirm the receiving location':'Destination location',{value:draft[place] || '',required:true,wide:true,
      hint:manifest?'Enter the location where you physically received these copies.':''}) +
    (returned?input('reason','Return or correction reason',{value:draft.reason || '',required:true,wide:true,attrs:'maxlength="600"'}):'') +
    (manifest?'':input('reference','Handoff or carton reference',{value:draft.reference || '',required:true,wide:true,attrs:'maxlength="160"'})) +
    input('scan','Scan a copy label',{wide:true,attrs:'autocomplete="off" spellcheck="false"',placeholder:'QR link or physical copy ID'}) +
    `<div class="wide detail-actions"><button type="button" class="btn secondary" data-transfer-add>Add scan</button>${cameraAvailable() ? '<button type="button" class="btn secondary" data-transfer-camera>Use camera</button><video id="camera" muted playsinline hidden></video>':''}<button type="button" class="btn small-btn" data-transfer-dismiss hidden>Dismiss rejected scan</button></div><div class="wide" data-transfer-scans aria-live="polite"></div>`;
  form(returned?'Return copies to source':manifest?'Receive transfer copies':'Send a transfer','physical-transfer',fields,
       returned?'Confirm return to source':manifest?'Confirm physical arrivals':'Dispatch scanned copies',
       {size:'large',kicker:manifest?.id,intro:manifest?`Dispatched by ${manifest.sender} from ${manifest.source}. Scan each label physically received at ${manifest[place]}.`:
        'Scan the physical copies leaving the source. A different operator must confirm their arrival.'});
  const f=dialog.querySelector('form'), feedback=f.querySelector('.form-error'), scan=f.elements.scan;
  let pending=Promise.resolve(), committing=false;
  const dismiss=f.querySelector('[data-transfer-dismiss]');
  dismiss.addEventListener('click',()=>{dismiss.hidden=true;feedback.hidden=true;scan.focus();});
  const payload=()=>({...(manifest?{transfer_id:manifest.id}:{source:f.elements.source.value.trim(),reference:f.elements.reference.value.trim()}),
    [place]:f.elements[place].value.trim(),...(returned?{reason:f.elements.reason.value.trim()}:{}),card_ids:[...scanned.keys()]});
  const save=()=>storeTransferDraft(key,{...payload(),scans:[...scanned]});
  const renderScans=()=>{
    f.querySelector('[data-transfer-scans]').innerHTML=`<h3>${scanned.size} scanned</h3>`+
      [...scanned].map(([sku,name])=>`<div class="list-row"><span class="row-main"><strong>${esc(name)}</strong><small>${esc(sku)}</small></span><button type="button" class="btn small-btn" data-transfer-remove="${esc(sku)}">Remove</button></div>`).join('');
  };
  renderScans();
  f.addEventListener('input',save);
  const add=value=>{
    const raw=String(value || '').trim();
    if (!raw || committing) return;
    scan.value='';
    pending=pending.then(async()=>{
      if (!f.isConnected) return;
      const id=shelfCardId(raw);
      if (scanned.has(id)) throw Error('This copy is already scanned.');
      if (scanned.size>=250) throw Error('This manifest already contains 250 copies.');
      const card=await lookupCopy(id);
      if (!f.isConnected) return;
      if (manifest) {
        const expected=manifest.copies.find(copy=>copy.card_id===id);
        if (!expected || !['in_transit','missing'].includes(expected.status) || card.hold_key!=='transfer:'+manifest.id) {
          throw Error('This copy is not outstanding on this manifest.');
        }
      } else {
        if (card.status!=='in_stock') throw Error('This copy is unavailable for transfer.');
        const source=f.elements.source;
        if (!source.value.trim()) source.value=card.location;
        if (source.value.trim().toLowerCase()!==card.location.toLowerCase()) throw Error(`${id} is recorded at ${card.location}.`);
      }
      scanned.set(id,card.name);
      dismiss.hidden=true;
      feedback.hidden=true;
      save();
      renderScans();
    }).catch(e=>{if (f.isConnected) {dismiss.hidden=false;formError(f,e.message);}});
    return pending;
  };
  scan.addEventListener('keydown',e=>{if (e.key==='Enter') {e.preventDefault();add(scan.value);}});
  f.querySelector('[data-transfer-add]').addEventListener('click',()=>{add(scan.value);scan.focus();});
  f.querySelector('[data-transfer-camera]')?.addEventListener('click',()=>useCamera(async id=>{
    if (f.isConnected) { f.querySelector('video').hidden=true; await add(id); }
  }));
  f.addEventListener('click',e=>{
    const button=e.target.closest('[data-transfer-remove]');
    if (!button || committing) return;
    scanned.delete(button.dataset.transferRemove);
    save();renderScans();
  });
  f.addEventListener('submit',async e=>{
    e.preventDefault();e.stopPropagation();
    if (committing) return;
    committing=true;
    const submit=f.querySelector('[type=submit]');
    submit.disabled=true;
    try {
      await pending;
      if (scan.value.trim()) throw Error('Add the entered label to the scan list before confirming.');
      if (!scanned.size) throw Error('Scan at least one physical copy label.');
      if (!dismiss.hidden) throw Error('Review or dismiss the rejected scan before confirming.');
      await transferCommit(kind,payload());
    } catch(error) {
      formError(f,error.message);
    } finally {
      committing=false;submit.disabled=false;
    }
  });
}

async function transferIssueForm(m,kind) {
  const investigate=kind==='investigate';
  const eligible=m.copies.filter(c=>c.status===(investigate?'missing':'in_transit'));
  if (!eligible.length) return showTransfer(m.id);
  const fields=eligible.map(c=>`<label class="wide"><input type="checkbox" name="copy" value="${esc(c.card_id)}"> ${esc(c.name)} · ${esc(c.card_id)}</label>`).join('') +
    input('reason',investigate?'Investigation findings and reference':'What was missing and where it was checked',
          {type:'textarea',required:true,wide:true,attrs:'maxlength="600"'});
  form(investigate?'Submit loss investigation':'Report missing copies','transfer-review',fields,
    investigate?'Request independent write-off review':'Record missing copies',
    {kicker:m.id,intro:investigate?'Each selected copy stays held pending a separate manager decision.':'Select the outstanding copies you could not locate. They remain on the transfer.'});
  const f=dialog.querySelector('form');
  f.addEventListener('submit',async e=>{
    e.preventDefault();e.stopPropagation();
    const submit=f.querySelector('[type=submit]');
    if (submit.disabled) return;
    submit.disabled=true;
    try {
      const ids=[...f.querySelectorAll('[name=copy]:checked')].map(c=>c.value);
      if (!ids.length) throw Error('Choose the affected copies.');
      await transferCommit(kind,{transfer_id:m.id,card_ids:ids,reason:f.elements.reason.value.trim()});
    } catch(error) { formError(f,error.message); } finally { submit.disabled=false; }
  });
}

document.addEventListener('click',async e=>{
  const b=e.target.closest?.('[data-act^="transfer-"]');
  if (!b) return;
  try {
    const action=b.dataset.act, id=b.dataset.transfer;
    if (action==='transfer-retry') {
      const pending=readTransferDraft(transferDraftKey('pending'));
      if (pending.token) await transferCommit(pending.kind,pending.payload);
      return;
    }
    if (action==='transfer-send') return transferScanForm();
    if (action==='transfer-board' || action==='transfer-board-open') return await transferBoard();
    if (action==='transfer-board-history') return await transferBoard('history');
    if (action==='transfer-detail') return await showTransfer(id);
    const m=await call('/api/transfers/'+encodeURIComponent(id));
    if (action==='transfer-receive') return transferScanForm(m);
    if (action==='transfer-return') return transferScanForm(m,true);
    if (action==='transfer-flag' || action==='transfer-investigate') return await transferIssueForm(m,action.slice('transfer-'.length));
  } catch(error) { toast(error.message); }
});
