'use strict';

const checkerDraftRoute='/api/price-checker/draft';

function checkerFields(obj,keys) {
  return Object.fromEntries(keys.split(' ').filter(k=>Object.hasOwn(obj,k) && obj[k]!==undefined).map(k=>[k,obj[k]]));
}

function checkerPrinting(item) {
  return checkerFields(item,'id name set_name number language official_count source thumbnail_url image_url');
}

// Only editable fields and lookup identifiers travel between devices. The payment recovery
// request, receipt, voucher bearer, camera frames and full provider evidence stay out of this object.
function checkerSharedDraft(d) {
  if(!d.lines.length && !d.scanReview && d.method==='cash' && d.location==='Main store' &&
     !d.transfer_reference && !d.research_target_id && !d.negotiated_total && !d.trade?.outgoing?.length &&
     (!d.trade || (d.trade.cash_direction==='none' && !d.trade.cash_amount))) return null;
  const draft=checkerFields(d,'method location transfer_reference reference research_target_id instinct negotiated_total');
  if(d.trade) draft.trade={...checkerFields(d.trade,'cash_direction cash_amount'),outgoing:d.trade.outgoing.map(c=>
    checkerFields(c,'card_id name expected_price_cents expected_stock_event agreed_value'))};
  draft.lines=d.lines.map(line=>{
    const saved=checkerSavedLine(line);
    const out=checkerFields(saved,'id token kind condition finish variant grading_company grade cert_number cardladder_id cardmarket_id quantity manual edition customEdition editedFinish scanDefaults quote previousQuote refreshToken');
    out.item=checkerPrinting(line.item);
    out.products=line.products?{finishes:line.products.finishes,candidates:line.products.candidates.map(p=>
      checkerFields(p,'finish variant cardmarket_id label'))}:null;
    return out;
  });
  if(d.scanReview) {
    draft.scanReview={notice:d.scanReview.notice || '',cards:d.scanReview.cards.map(row=>({
      ...checkerFields(row,'id reading selected note quantity kind finish condition grading_company grade confirmed searchOpen query language identityConfident auto assumedFinish'),
      candidates:row.candidates.map(checkerPrinting)
    }))};
  }
  return draft;
}

function checkerRestoreDraft(saved) {
  const draft=Object.assign(emptyCheckerDraft(),saved);
  for(const line of draft.lines) if(line.quote) line.quote.restored=true;
  return draft;
}

function checkerReadDraftCache(scope,legacy) {
  const key=scope+':draft-v1';
  let tab,device;
  try {tab=JSON.parse(sessionStorage.getItem(key));} catch {}
  try {device=JSON.parse(localStorage.getItem(key));} catch {}
  const usable=entry=>entry && Number.isSafeInteger(entry.revision) && entry.revision>=0 &&
    typeof entry.dirty==='boolean' && (entry.draft===null || (Array.isArray(entry.draft?.lines) &&
    Object.hasOwn(checkerPayments,entry.draft.method)));
  if(!usable(tab)) tab=null;
  if(!usable(device)) device=null;
  // Another tab may already have upgraded while this tab still has its own legacy draft.
  if(!tab && legacy && device && JSON.stringify(legacy)!==JSON.stringify(device.draft)) return null;
  if(tab?.dirty || !device || (tab && !device.dirty && tab.revision>=device.revision)) return tab;
  return device;
}

function checkerStartDraft(ui,fromMemory) {
  const local=checkerSharedDraft(ui.draft);
  const saved=checkerReadDraftCache(ui.scope,local);
  // Keep the uncertain payment or completed receipt on the device that owns its recovery key.
  if(saved && !ui.draft.pending && !ui.draft.receipt && !ui.draft.settledElsewhere &&
     !(fromMemory && JSON.stringify(local)===JSON.stringify(saved.draft))) {
    ui.draft=checkerRestoreDraft(saved.draft);
  }
  ui.sync={revision:saved?.revision || 0,dirty:saved?Boolean(saved.dirty):Boolean(local),
    text:JSON.stringify(saved?saved.draft:local),operator:state.user.id,started:false};
}

function checkerCacheDraft(ui) {
  const s=ui.sync, key=ui.scope+':draft-v1';
  const value=JSON.stringify({revision:s.revision,dirty:s.dirty,draft:JSON.parse(s.text)});
  try {sessionStorage.setItem(key,value);} catch {}
  try {localStorage.setItem(key,value);s.cacheError=false;} catch {s.cacheError=true;}
}

function checkerNoteDraft(ui) {
  const s=ui.sync;
  if(!s || ui.draft.pending || ui.draft.receipt || ui.draft.settledElsewhere) return;
  const text=JSON.stringify(checkerSharedDraft(ui.draft));
  if(text===s.text) return;
  s.text=text;s.dirty=true;
  checkerCacheDraft(ui);
  if(s.started && !s.conflict) checkerQueueDraft(ui,500);
  checkerDraftStatus(ui);
}

function checkerDraftStatus(ui) {
  if(!checkerActive(ui)) return;
  const host=ui.root.querySelector('[data-draft-status]'),s=ui.sync;
  if(!host || !s || ui.draft.pending) return;
  let message='';
  if(s.conflict) {
    const remote=s.conflict.draft, label=remote?(remote.reference || 'Draft')+' · '+remote.lines.length+' lines':'empty draft';
    message=s.conflict.settled?'This deal has already been recorded. ':'The draft changed on another device. ';
    message+=checkerButton('use-shared','Open saved '+label);
    if(!s.conflict.settled) message+=' '+checkerButton('keep-local','Replace saved draft with this version');
  } else if(s.error) {
    message=esc(s.error)+' '+checkerButton('retry-draft','Retry sync');
  } else if(s.dirty) message='Saving draft…';
  else if(s.ready && s.text!=='null') message='Draft saved to your account.';
  if(s.cacheError && s.dirty) message+=' This browser could not store an offline copy.';
  if(host.innerHTML!==message) host.innerHTML=message;
}

function checkerQueueDraft(ui,delay) {
  clearTimeout(ui.sync.timer);
  ui.sync.timer=setTimeout(()=>checkerSyncDraft(ui),delay);
}

function checkerUseRemote(ui,remote) {
  const s=ui.sync, text=JSON.stringify(remote.draft);
  const changed=s.text!==text;
  s.revision=remote.revision;s.text=text;s.dirty=false;s.conflict=null;
  if(changed) {
    ui.jobs.clear();ui.replace=null;ui.marketEdit=null;ui.preparingAsk=false;
    ui.draft=checkerRestoreDraft(remote.draft);
    checkerDrafts.set(ui.scope,ui.draft);
    checkerSave(ui);
  }
  checkerCacheDraft(ui);
  if(changed && checkerActive(ui)) {
    render();
    checkerRecoverHistory(ui);
  }
}

function checkerCurrentDraft(ui) {
  return checkerSession===ui && checkerScope()===ui.scope && !ui.draft.pending && !ui.draft.receipt && !ui.draft.settledElsewhere;
}

function checkerSyncDraft(ui,read=false) {
  const s=ui.sync;
  if(!s || s.busy || !checkerCurrentDraft(ui) || (!s.dirty && !read) || s.conflict) return s?.busy;
  clearTimeout(s.timer);
  const writing=s.dirty, sent=s.text;
  const body=writing?{operator_id:s.operator,revision:s.revision,draft:JSON.parse(sent)}:undefined;
  s.busy=(async()=>{
    try {
      const remote=await call(checkerDraftRoute,body);
      if(!checkerCurrentDraft(ui)) return;
      if(remote?.operator_id!==s.operator || !Number.isSafeInteger(remote.revision) || !Object.hasOwn(remote,'draft'))
        throw Error('Could not verify the saved draft for this account.');
      s.error='';s.ready=true;s.retries=0;
      if(remote.conflict || (!writing && s.dirty && remote.revision!==s.revision && s.text!==JSON.stringify(remote.draft))) {
        s.conflict=remote;
        if(checkerActive(ui)) render();
      } else if(writing || s.dirty) {
        s.revision=remote.revision;
        if(s.text===JSON.stringify(remote.draft)) s.dirty=false;
        checkerCacheDraft(ui);
      } else checkerUseRemote(ui,remote);
    } catch(err) {
      if(!checkerCurrentDraft(ui)) return;
      s.error=s.dirty?'Changes are waiting to sync. '+err.message:'Could not check the saved draft. '+err.message;
      if(!err.status || err.status>=500) {
        s.retries=(s.retries || 0)+1;
        s.timer=setTimeout(()=>checkerSyncDraft(ui,true),Math.min(60000,2000*2**Math.min(s.retries,5)));
      }
    } finally {
      s.busy=null;
      if(checkerCurrentDraft(ui) && s.dirty && !s.conflict && !s.error) checkerQueueDraft(ui,0);
      checkerDraftStatus(ui);
      if(checkerActive(ui) && s.ready) checkerSchedule(ui,0);
    }
  })();
  return s.busy;
}

function checkerMountDraft(ui) {
  const s=ui.sync;
  if(!s || s.started) return;
  s.started=true;
  checkerSyncDraft(ui,true);
}

function checkerResolveDraft(ui,action) {
  const s=ui.sync;
  if(!s || !checkerCurrentDraft(ui)) return;
  if(action==='retry-draft') return checkerSyncDraft(ui,true);
  if(!s.conflict || ui.saving) return;
  if(action==='use-shared') checkerUseRemote(ui,s.conflict);
  else if(action==='keep-local' && !s.conflict.settled) {
    s.revision=s.conflict.revision;s.conflict=null;s.dirty=true;
    checkerCacheDraft(ui);checkerSyncDraft(ui);
  }
  if(checkerActive(ui)) render();
}

async function checkerDraftForPayment(ui,draft) {
  const s=ui.sync;
  if(!s?.started) return;
  if(s.busy) await s.busy;
  await checkerSyncDraft(ui,true);
  if(!checkerCurrentDraft(ui) || s.conflict || s.dirty || s.error || !s.ready || ui.draft!==draft)
    throw Error('Review the saved draft and sync changes before recording payment.');
  return s.revision;
}

function checkerSettledCache(ui,request) {
  const s=ui.sync;
  if(!s) return;
  clearTimeout(s.timer);
  s.text='null';s.dirty=false;s.conflict=null;s.error='';s.started=false;
  s.revision=Number.isSafeInteger(request.body.draft_revision)?request.body.draft_revision+1:s.revision;
  checkerCacheDraft(ui);
}

function checkerResumeDraft() {
  const ui=checkerSession;
  if(ui?.sync?.started && checkerActive(ui) && !document.hidden && !ui.camera && !ui.scanJob && !ui.saving)
    checkerSyncDraft(ui,true);
}
document.addEventListener('visibilitychange',checkerResumeDraft);
if(typeof window!=='undefined') window.addEventListener('online',checkerResumeDraft);
