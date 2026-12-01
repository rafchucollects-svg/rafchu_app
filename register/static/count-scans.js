'use strict';

let countScanFlow;
const countScanSessions = new Map();
function recoverCountBatches(flow) {
  const prefix = flow.key + ':batch:';
  const known = new Set(flow.queue.map(batch=>batch.key));
  try {
    for (let i=0; i<localStorage.length; i++) {
      const name = localStorage.key(i);
      if (!name?.startsWith(prefix)) continue;
      const key = name.slice(prefix.length);
      if (!key || known.has(key)) continue;
      const batch = JSON.parse(localStorage.getItem(name));
      if (batch?.key === key && Array.isArray(batch.card_ids) && batch.card_ids.length) {
        flow.queue.push(batch);
        known.add(key);
      }
    }
    flow.queue.sort((a,b)=>(a.queued_at || 0)-(b.queued_at || 0));
  } catch {}
}
function countScanState(id) {
  const key = 'keep:count-scans:' + (state.demo ? 'demo' : 'store') + ':' + state.user.id + ':' + id;
  for (const [other,session] of countScanSessions) {
    if (other===key) continue;
    if (!session.busy && !session.queue.length) countScanSessions.delete(other);
    else {
      session.status=session.summary?.status || session.status;
      session.history=[];
      session.lateHistory=[];
      session.summary=null;
    }
  }
  if (countScanSessions.has(key)) {
    countScanFlow = countScanSessions.get(key);
    recoverCountBatches(countScanFlow);
    return countScanFlow;
  }
  let queue = [];
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    if (Array.isArray(saved)) queue = saved;
  } catch {}
  countScanFlow = {id,key,actor:state.user.id,demo:Boolean(state.demo),queue,sessionOnly:new Set(),busy:false,error:'',
    summary:null,history:[],lateHistory:[],lateRevision:0,lateEpoch:0,before:null,epoch:0};
  if (queue.length) saveCountQueue(countScanFlow,queue);
  recoverCountBatches(countScanFlow);
  countScanSessions.set(key,countScanFlow);
  return countScanFlow;
}
function saveCountQueue(flow, added=[]) {
  // Each browser-persistent batch has its own key. Two tabs can accept scans or
  // acknowledge them concurrently without overwriting either tab's outstanding work.
  for (const batch of added) {
    try {
      localStorage.setItem(flow.key+':batch:'+batch.key,JSON.stringify(batch));
      flow.sessionOnly.delete(batch.key);
    } catch {flow.sessionOnly.add(batch.key);}
  }
  try {
    if (flow.sessionOnly.size) {
      const fallback=flow.queue.filter(batch=>flow.sessionOnly.has(batch.key));
      sessionStorage.setItem(flow.key,JSON.stringify(fallback));
    }
    else sessionStorage.removeItem(flow.key);
    flow.memoryOnly=false;
  } catch {flow.memoryOnly=Boolean(flow.sessionOnly.size);}
  flow.storageWarning = flow.sessionOnly.size ? 'Keep this page open until waiting scans have been saved to the register.' : '';
}
function confirmCountBatch(flow, batch) {
  if (flow.rejectedInput===batch.key) flow.rejectedInput=null;
  try {localStorage.removeItem(flow.key+':batch:'+batch.key);} catch {}
  flow.sessionOnly.delete(batch.key);
  const index = flow.queue.findIndex(item=>item.key===batch.key);
  if (index>=0) flow.queue.splice(index,1);
  saveCountQueue(flow);
  const draft=flow.draftRecovery;
  if (draft?.keys.delete(batch.key)) {
    const remaining=flow.queue.filter(item=>draft.keys.has(item.key)).map(item=>item.card_ids.join('\n')).join('\n');
    try {
      if (sessionStorage.getItem(draft.key)===draft.text) {
        if (remaining) sessionStorage.setItem(draft.key,remaining);
        else sessionStorage.removeItem(draft.key);
        draft.text=remaining;
      }
    } catch {}
    if (!draft.keys.size) flow.draftRecovery=null;
  }
}
function countScanCode(raw) {
  let text = raw.trim();
  if (text.startsWith('/') || /^https?:/i.test(text)) {
    let url;
    try { url = new URL(text, location.origin); }
    catch { throw Error('The scanned URL could not be read.'); }
    const route = state.demo ? '/demo' : '/store';
    if (url.origin !== location.origin || url.username || url.password || ![route,'/'].includes(url.pathname) ||
        url.hash || [...url.searchParams.keys()].length !== 1 || !url.searchParams.has('card'))
      throw Error('Scan a label from this register or enter the printed copy ID.');
    text = url.searchParams.get('card').trim();
  }
  const id = text.toUpperCase();
  if (!id || [...id].length > 80 || /[\s\x00-\x1f\x7f/?]/.test(id)) throw Error('Enter one short sticker ID for each scan.');
  if (/^(?:[0-9]{8}|[0-9]{12,14})$/.test(id)) throw Error('Enter manufacturer barcodes in the loose-stock form. Paste individual sticker IDs here.');
  return id;
}
function countScanDialog(flow) {
  const node = dialog.querySelector('[data-count-session]');
  return node?.dataset.countSession === flow.id && countScanFlow === flow && dialog.open ? node : null;
}
function countDraftText(id) {
  try { return sessionStorage.getItem(countDraftKey(id)) || ''; } catch { return ''; }
}
function storeCountText(id, text) {
  try {
    if (text) sessionStorage.setItem(countDraftKey(id),text);
    else sessionStorage.removeItem(countDraftKey(id));
  } catch {}
}
function releaseCountDraft(flow, batches, text) {
  if (!flow.memoryOnly) {storeCountText(flow.id,'');return;}
  flow.draftRecovery={keys:new Set(batches.map(batch=>batch.key)),key:countDraftKey(flow.id),text};
}
function editRejectedCountBatch(flow) {
  const rejected=flow.queue.find(batch=>batch.key===flow.rejectedInput);
  if (!rejected || flow.busy) return;
  const recovery=flow.draftRecovery?.keys.has(rejected.key) ? flow.draftRecovery : null;
  const batches=recovery ? flow.queue.filter(batch=>recovery.keys.has(batch.key)) : [rejected];
  const old=countDraftText(flow.id);
  const text=[old===recovery?.text ? '' : old,...batches.map(batch=>batch.card_ids.join('\n'))].filter(Boolean).join('\n');
  storeCountText(flow.id,text);
  if (countDraftText(flow.id)!==text) throw Error('The draft could not be stored. The scan batch is still waiting on this till.');
  if (recovery) flow.draftRecovery=null;
  for (const batch of batches) confirmCountBatch(flow,batch);
  flow.rejectedInput=null;
  flow.error='';
  return text;
}
function drawLocalScans(queued, flow, closed, count) {
  const draft = closed ? countDraftText(flow.id) : '';
  queued.hidden = !count && !draft;
  const output = queued.querySelector('pre');
  if (!queued.open || queued.hidden) {
    if (output.textContent) output.textContent = '';
    return;
  }
  const batches = flow.queue.map(batch=>batch.card_ids.join('\n'));
  if (draft) batches.push(draft);
  output.textContent = batches.join('\n');
}
function renderCountBatches(node, rows, late=false) {
  if (node.countHistory===rows && node.countHistoryLength===rows.length) return;
  node.countHistory=rows;
  node.countHistoryLength=rows.length;
  const title=late?'Post-close observations':'Saved scan history';
  node.innerHTML = rows.length ? '<h3>'+title+'</h3>' +
    (late?'<p>These observations were received after the count closed. The recorded count totals exclude them.</p>':'')+
    rows.map(row=>'<details data-scan-event="'+esc(row.event_id)+'"'+(late?' data-late-event':'')+'><summary>'+
      esc(row.actor_name)+' · '+esc(dateFmt(row.created_at,true))+' · '+row.card_ids.length+
      (row.card_ids.length===1?' scan':' scans')+'</summary>'+
      (late && row.queued_at?'<p>Device-reported queue time · '+esc(dateFmt(row.queued_at,true))+'</p>':'')+
      '<pre></pre></details>').join('') : (late?'':'<p>No individually saved scans in this count.</p>');
}
function drawCountLive(flow) {
  const node = countScanDialog(flow);
  if (!node) return;
  const s = flow.summary;
  const closed = (s?.status || flow.status) === 'completed';
  if (closed && node.querySelector('[data-field-camera][data-scanning]')) stopCamera();
  const left = flow.queue.reduce((sum,batch)=>sum+batch.card_ids.length,0);
  const status = node.querySelector('[data-count-pending]');
  status.textContent = [left ? left + (left === 1 ? ' scan waiting on this till.' : ' scans waiting on this till.') : '',
    flow.busy ? 'Saving scans…' : '', flow.error, flow.storageWarning].filter(Boolean).join(' ');
  const retry = node.querySelector('[data-act="count-retry-save"]');
  retry.hidden = !left || flow.busy;
  retry.textContent = closed ? 'Check waiting scan receipts' : 'Retry saving';
  const edit=node.querySelector('[data-act="count-edit-rejected"]');
  if (edit) edit.hidden=closed || !flow.rejectedInput || flow.busy;
  node.querySelector('[data-act="count-attach-late"]').hidden=!closed || !left || flow.busy;
  node.querySelector('[data-act="count-attach-draft"]').hidden=!closed || !countDraftText(flow.id).trim() || flow.busy || Boolean(flow.draftRecovery);
  drawLocalScans(node.querySelector('[data-local-scans]'),flow,closed,left);
  const dark = node.querySelector('[data-count-overview]');
  if (!s) {
    dark.textContent = 'Loading the count…';
  } else {
    dark.innerHTML = details([['Location',s.location],...(closed ? [['Expected at opening',s.expected_count]] : []),
      ...(s.paid_awaiting_handover_count?[['Paid copies in store custody at opening',s.paid_awaiting_handover_count]]:[]),
      ['Saved scans',s.total_scans],['Distinct IDs',s.unique_copies],['Repeated scans',s.repeat_scans]]);
    const groups=node.querySelector('[data-sku-quantities]');
    if (groups) groups.innerHTML=(s.quantities || []).map(q => '<p><strong>'+esc(q.sku)+'</strong> · '+
      esc(q.counted)+' counted · '+esc(q.operator)+(closed?' · '+esc(q.expected)+' expected':
      ' '+btn('Remove total','clear-quantity','','small-btn','data-sku="'+esc(q.sku)+'"'))+'</p>').join('');
    const who = node.querySelector('[data-count-operators]');
    who.innerHTML = s.operators.length ? '<h3>Counted by</h3><ul>' +
      s.operators.map(person => '<li>' + esc(person.actor_name) + ' · ' + person.scans +
        (person.scans === 1 ? ' scan' : ' scans') + '</li>').join('') + '</ul>' : '';
    renderCountBatches(node.querySelector('[data-count-history]'),flow.history);
    renderCountBatches(node.querySelector('[data-count-late]'),flow.lateHistory,true);
    node.querySelector('[data-act="count-older-late"]').hidden=!flow.lateBefore;
    node.querySelector('[data-act="count-older-scans"]').hidden = !flow.before;
  }
  node.querySelector('[data-count-entry]').hidden = closed;
  const quantityEntry=node.querySelector('[data-quantity-entry]');
  if (quantityEntry) quantityEntry.hidden=closed;
  node.querySelector('[data-count-finish]').hidden = closed;
  node.querySelector('[data-act="count-report"]').hidden = !closed;
  const finish = node.querySelector('[data-count-finish] button[type=submit]');
  finish.disabled = !s || closed || Boolean(left) || flow.busy || Boolean(flow.error);
}
async function loadLateScans(flow, older=false) {
  if (!countScanDialog(flow)) return;
  const epoch=++flow.lateEpoch;
  let path='/api/stocktakes/'+encodeURIComponent(flow.id)+'/late-scans';
  if (older && flow.lateBefore) path+='?before='+flow.lateBefore;
  const data=await call(path);
  if (flow.lateEpoch!==epoch || !countScanDialog(flow)) return;
  if (older && data.revision!==flow.lateRevision) return loadLateScans(flow);
  flow.lateHistory=older?flow.lateHistory.concat(data.items):data.items;
  flow.lateRevision=data.revision;
  flow.lateBefore=data.before;
}
async function loadCountScans(flow, older=false) {
  const node = countScanDialog(flow);
  if (!node) return;
  const epoch = ++flow.epoch;
  let path = '/api/stocktakes/' + encodeURIComponent(flow.id) + '/scans';
  if (older && flow.before) path += '?before=' + flow.before;
  else if (flow.summary) path += '?after=' + flow.summary.revision;
  try {
    const data = await call(path);
    if (flow.epoch !== epoch || !countScanDialog(flow)) return;
    if (data.unchanged && flow.summary) {
      flow.summary.status = data.status;
      flow.summary.late_total=data.late_total;
      flow.summary.late_revision=data.late_revision;
    } else {
      const prev = flow.summary;
      if (older && prev && prev.revision !== data.revision) {
        node.querySelector('[name="confirmed"]').checked = false;
        flow.summary = null;
        await loadCountScans(flow);
        return;
      }
      flow.summary = data;
      if (prev && (prev.revision !== data.revision || prev.status !== data.status))
        node.querySelector('[name="confirmed"]').checked = false;
      if (older) {
        const ids = new Set(flow.history.map(e=>e.event_id));
        flow.history.push(...data.history.filter(e=>!ids.has(e.event_id)));
      } else flow.history = data.history;
      flow.before = data.before;
    }
    if ((data.late_revision || 0)!==flow.lateRevision) await loadLateScans(flow);
    if (!flow.queue.length) flow.error = '';
  } catch (error) {
    if (flow.epoch === epoch) flow.error = error.message;
  }
  drawCountLive(flow);
}
async function flushCountScans(flow, late=false) {
  if (flow.busy || !flow.queue.length) return;
  flow.busy = true;
  flow.error = '';
  drawCountLive(flow);
  try {
    const rejected = new Set();
    while (state.user?.id === flow.actor && Boolean(state.demo) === flow.demo) {
      const batch = flow.queue.find(item=>!rejected.has(item.key));
      if (!batch) break;
      try {
        const payload={stocktake_id:flow.id,card_ids:batch.card_ids};
        if (late) {
          payload.source_key=batch.key;
          if (!batch.draft && Number.isFinite(batch.queued_at)) payload.queued_at=new Date(batch.queued_at).toISOString();
          await call('/api/actions/record_late_stocktake',payload,'late:'+batch.key);
        } else await call('/api/actions/scan_stocktake',payload,batch.key);
        confirmCountBatch(flow,batch);
      } catch (error) {
        if (error.status===422) flow.rejectedInput=batch.key;
        // A committed batch replays even after a second till closes the count.
        // Retain any uncommitted scans for the clerk to review against the final report.
        if ((flow.summary?.status || flow.status) !== 'completed' || error.status !== 409) throw error;
        rejected.add(batch.key);
        flow.error = error.message;
      }
    }
  } catch (error) { flow.error = error.message; }
  finally {
    flow.busy = false;
    if (countScanDialog(flow)) await loadCountScans(flow);
  }
}
function queueCountInput(flow, raw, lateDraft=false) {
  if ((flow.summary?.status || flow.status) === 'completed' && !lateDraft) throw Error('This count has closed. Review the saved scan history.');
  const codes = raw.trim().split(/\s+/).filter(Boolean).map(countScanCode);
  if (!codes.length) throw Error('Scan a label, enter its ID, or paste a list.');
  const queued = flow.queue.reduce((sum,batch)=>sum+batch.card_ids.length,0);
  if (codes.length + queued > 100000) throw Error('Save up to 100,000 local scans per count.');
  const batches = [];
  let queuedAt = Math.max(Date.now(),(flow.queue.at(-1)?.queued_at || 0)+1);
  for (let i=0; i<codes.length; i+=250)
    batches.push({key:newActionToken(),card_ids:codes.slice(i,i+250),queued_at:queuedAt++,...(lateDraft?{draft:true}:{})});
  flow.queue.push(...batches);
  saveCountQueue(flow,batches);
  return batches;
}
function openCountScanning(count) {
  const flow = countScanState(count.id);
  flow.epoch++;
  flow.status = count.status;
  flow.summary = null;
  flow.history = [];
  flow.lateHistory=[];
  flow.lateRevision=0;
  flow.lateBefore=null;
  flow.before = null;
  const oldText = countDraftText(flow.id);
  openDialog(count.status === 'completed' ? 'Stocktake scan history' : 'Count physical copies',
    '<div class="dialog-body" data-count-session="' + esc(flow.id) + '">' +
    '<div data-count-overview aria-live="polite"></div><div data-count-entry' + (count.status === 'completed' ? ' hidden' : '') + '>' +
    '<form data-count-form="one">' + input('code','Scan or enter a sticker ID',{required:true,
      attrs:'autocomplete="off" spellcheck="false" autocapitalize="off"',placeholder:'TK-…'}) +
    '<button type="submit" class="btn primary">Save scan</button>'+liveLabelField('code',true)+'</form>' +
    '<details' + (oldText ? ' open' : '') + '><summary>Paste a list or resume an earlier draft</summary><form data-count-form="many">' +
    input('codes','Sticker IDs or QR links',{type:'textarea',value:oldText,attrs:'rows="4" spellcheck="false"',
      hint:'Separate scans with a space or new line. Repeated physical scans appear in the count.'}) +
    '<button type="submit" class="btn secondary">Save list</button></form></details></div>' +
    '<details data-quantity-entry'+(count.status==='completed'?' hidden':'')+'><summary>Count loose stock by SKU or manufacturer barcode</summary>'+
    '<form data-count-form="quantity">'+input('product_code','SKU or manufacturer barcode',{required:true})+
    input('quantity','Total unlabelled units on this shelf',{required:true,type:'number',attrs:'min="0" step="1" max="100000"',
      hint:'Enter the full shelf count for this SKU. Scan stickered units separately.'})+
    '<button type="submit" class="btn secondary">Save shelf total</button></form></details><div data-sku-quantities></div>'+
    '<p data-count-pending role="status"></p>' + btn('Retry saving','count-retry-save','','small-btn','hidden') +
    btn('Edit rejected sticker list','count-edit-rejected','','small-btn','hidden')+
    btn('Save waiting scans as post-close evidence','count-attach-late','','small-btn','hidden')+
    btn('Save this till’s earlier draft as post-close evidence','count-attach-draft','','small-btn','hidden')+
    '<details data-local-scans hidden><summary>Local scans waiting to be saved</summary><pre></pre></details>' +
    '<div data-count-operators></div><div data-count-history></div>' +
    btn('Earlier scans','count-older-scans','','small-btn','hidden') +
    '<div data-count-late></div>'+btn('Earlier post-close observations','count-older-late','','small-btn','hidden')+
    '<form data-count-form="finish" data-count-finish' + (count.status === 'completed' ? ' hidden' : '') + '>' +
    '<label class="catalog-confirm wide"><input type="checkbox" name="confirmed" required> All counters have saved their scans and finished counting this location.</label>' +
    '<button type="submit" class="btn secondary" disabled>Complete count</button></form>' +
    '<div class="form-error" role="alert" hidden></div>' + btn('View count report','count-report','','secondary','hidden') +
    '</div><footer class="dialog-foot">' + btn('Refresh counts','count-refresh-scans') + btn('Close','close') + '</footer>',
    {size:'large',kicker:count.location});
  const node = countScanDialog(flow);
  if (count.status === 'open') node.querySelector('[name="code"]').focus();
  const poll = async () => {
    if (!node.isConnected || !countScanDialog(flow)) return;
    if (!flow.busy) await loadCountScans(flow);
    if (node.isConnected && countScanDialog(flow) && flow.summary?.status !== 'completed') setTimeout(poll,5000);
  };
  poll();
  if (flow.queue.length) flushCountScans(flow);
}

document.addEventListener('toggle',e=>{
  const pane = e.target;
  if (!pane.matches?.('[data-local-scans],[data-scan-event]')) return;
  const flow = countScanFlow, node = flow && countScanDialog(flow);
  if (!node?.contains(pane)) return;
  if (pane.hasAttribute('data-local-scans')) {
    const count=flow.queue.reduce((sum,batch)=>sum+batch.card_ids.length,0);
    drawLocalScans(pane,flow,(flow.summary?.status || flow.status)==='completed',count);
  } else {
    const history=pane.hasAttribute('data-late-event')?flow.lateHistory:flow.history;
    const batch=pane.open && history.find(row=>String(row.event_id)===pane.dataset.scanEvent);
    pane.querySelector('pre').textContent=batch ? batch.card_ids.join('\n') : '';
  }
},true);
document.addEventListener('click', async e => {
  const button = e.target.closest?.('[data-act]');
  if (!button) return;
  if (button.dataset.act === 'count-scan-history') {
    const count = state.stocktakes.find(t=>t.id===button.dataset.countId);
    if (count) openCountScanning(count);
    return;
  }
  const flow = countScanFlow;
  if (!flow || !countScanDialog(flow)) return;
  if (button.dataset.act === 'clear-quantity' && flow.summary) {
    const p={stocktake_id:flow.id,code:button.dataset.sku,quantity:null,scan_revision:flow.summary.revision};
    try {await call('/api/actions/count_sku_quantity',p,tokenFor('stocktake-quantity:'+flow.id,p));}
    catch(error) {formError(countScanDialog(flow),error.message);}
    await loadCountScans(flow);
  }
  if (button.dataset.act === 'count-retry-save') await flushCountScans(flow);
  if (button.dataset.act === 'count-edit-rejected') {
    try {
      const text=editRejectedCountBatch(flow);
      if (text) {
        const entry=countScanDialog(flow).querySelector('[name="codes"]');
        entry.value=text;
        entry.closest('details').open=true;
        entry.focus();
        drawCountLive(flow);
      }
    } catch(error) {formError(countScanDialog(flow),error.message);}
  }
  if (button.dataset.act === 'count-attach-late') await flushCountScans(flow,true);
  if (button.dataset.act === 'count-attach-draft') {
    try {
      const text=countDraftText(flow.id),batches=queueCountInput(flow,text,true);
      releaseCountDraft(flow,batches,text);
      await flushCountScans(flow,true);
    } catch(error) {formError(countScanDialog(flow),error.message);}
  }
  if (button.dataset.act === 'count-older-late') {
    try {await loadLateScans(flow,true);drawCountLive(flow);}
    catch(error) {formError(countScanDialog(flow),error.message);}
  }
  if (button.dataset.act === 'count-refresh-scans') await loadCountScans(flow);
  if (button.dataset.act === 'count-older-scans') await loadCountScans(flow,true);
  if (button.dataset.act === 'count-report') { await refresh(); countDetail(flow.id); }
});
document.addEventListener('input', e => {
  const f = e.target.form;
  if (f?.dataset.countForm === 'many' && countScanFlow) storeCountText(countScanFlow.id,e.target.value);
});
document.addEventListener('submit', async e => {
  const f = e.target;
  const action = f.dataset.countForm;
  if (!action) return;
  e.preventDefault();
  const flow = countScanFlow, node = countScanDialog(flow);
  if (!node || f.dataset.busy) return;
  f.dataset.busy = '1';
  node.querySelector('.form-error').hidden = true;
  try {
    if (action==='quantity') {
      if (!flow.summary || flow.queue.length) throw Error('Save queued scans and refresh before counting loose stock.');
      const p={stocktake_id:flow.id,code:f.elements.product_code.value.trim(),quantity:Number(f.elements.quantity.value),scan_revision:flow.summary.revision};
      await call('/api/actions/count_sku_quantity',p,tokenFor('stocktake-quantity:'+flow.id,p));
      f.reset();
      await loadCountScans(flow);
    }
    if (action === 'one' || action === 'many') {
      const entry = f.elements.namedItem(action === 'one' ? 'code' : 'codes');
      const text=entry.value;
      if (action==='one' && /^(?:[0-9]{8}|[0-9]{12,14})$/.test(text.trim())) {
        const pane=node.querySelector('[data-quantity-entry]');
        pane.open=true;
        const form=pane.querySelector('form');
        form.elements.product_code.value=text.trim();
        form.elements.quantity.focus();
        entry.value='';
        return;
      }
      const batches=queueCountInput(flow,text);
      entry.value = '';
      if (action === 'many') releaseCountDraft(flow,batches,text);
      else entry.focus();
      drawCountLive(flow);
      // Handheld scanners may send the next label while the last request is still in flight.
      flushCountScans(flow);
    }
    if (action === 'finish') {
      if (!f.elements.confirmed.checked || !flow.summary) throw Error('Review and confirm the saved count.');
      if (flow.queue.length || node.querySelector('[name="code"]').value.trim() || node.querySelector('[name="codes"]').value.trim())
        throw Error('Save the scans on this till before completing the count.');
      if (node.querySelector('[name="product_code"]')?.value || node.querySelector('[name="quantity"]')?.value)
        throw Error('Save or clear the loose-stock count before finishing.');
      const p = {stocktake_id:flow.id,card_ids:[],scan_revision:flow.summary.revision,compact_result:true};
      await call('/api/actions/finish_stocktake',p,tokenFor('close-count:'+flow.id,p));
      storeCountText(flow.id,'');
      await refresh();
      countDetail(flow.id);
    }
  } catch (error) {
    if (action==='quantity' && error.status===409) await loadCountScans(flow);
    if (action === 'finish' && error.status === 409) {
      f.elements.confirmed.checked = false;
      await loadCountScans(flow);
    }
    formError(node,error.message);
  } finally { delete f.dataset.busy; }
});
