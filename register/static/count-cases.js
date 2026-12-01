'use strict';

const caseCategories = {missing:'Missing copy',unexpected:'Unexpected copy',movement:'Moved during count',quantity:'SKU quantity discrepancy'};
const caseStatuses = {unassigned:'Needs assignment',assigned:'Assigned',escalated:'Escalated',closed:'Closed'};
const caseActions = {assign:'Assign operator',note:'Investigation note',escalate:'Escalated for review',
  found:'Found or recounted',stock_event:'Linked custody event',approved_loss:'Linked approved loss',reopen:'Reopened'};
let followupView;
function caseScope() {
  return (state.demo ? 'demo:' : 'live:') + state.user.id;
}
function makeCaseForm(countId='',restore=false) {
  const scope = caseScope();
  const previous = restore && followupView?.scope === scope ? followupView : null;
  followupView = previous || {scope,countId,filter:manager()?'open':'mine',category:'',q:'',items:[],before:null};
  const v = followupView;
  openDialog('Count investigations','<form data-case-form="list"><div class="dialog-body">' +
    (v.countId ? '<p>Stocktake <strong>' + esc(v.countId) + '</strong> ' + btn('All counts','case-all-counts','','small-btn') + '</p>' : '') +
    '<div class="form-grid">' + input('filter','Investigations',{value:v.filter,list:manager() ?
      [['open','All open'],['mine','Assigned to me'],['unassigned','Needs assignment'],['escalated','Escalated'],['closed','Closed'],['all','All statuses']] :
      [['mine','My open cases'],['escalated','My escalations'],['closed','My closed cases'],['all','All my assignments']]}) +
    input('category','Discrepancy',{value:v.category,list:[['','All discrepancies'],...Object.entries(caseCategories)]}) +
    input('q','Find a copy, location, operator or count',{value:v.q,wide:true,attrs:'maxlength="120"'}) +
    '</div><button type="submit" class="btn secondary">Apply filters</button><div class="case-rows" aria-live="polite"></div>' +
    btn('More investigations','case-more','','small-btn','hidden') + '<div class="form-error" role="alert" hidden></div></div>' +
    '<footer class="dialog-foot">' + btn('Close','close') + '</footer></form>',{size:'large'});
  const f = dialog.querySelector('[data-case-form="list"]');
  return loadCases(f);
}
async function loadCases(f, more=false) {
  const v = followupView;
  if (!v || !f.isConnected) return;
  // A changed filter always starts a fresh result set, even when Enter was not pressed.
  const filter=f.elements.filter.value, category=f.elements.category.value, q=f.elements.q.value.trim();
  if (filter !== v.filter || category !== v.category || q !== v.q) more=false;
  Object.assign(v,{filter,category,q});
  const params = new URLSearchParams({filter,category,q});
  if (v.countId) params.set('stocktake_id',v.countId);
  if (more && v.before) params.set('before',v.before);
  const revision = newActionToken();
  f.dataset.lookup = revision;
  const result = await call('/api/count-cases?'+params);
  if (!f.isConnected || f.dataset.lookup !== revision) return;
  v.items = more ? v.items.concat(result.items) : result.items;
  v.before = result.before;
  const html = v.items.map((item,i) =>
    '<div class="list-row"><span class="row-main"><strong>' + esc(item.card_name || item.copy_id) + '</strong><small>' +
    esc([caseCategories[item.category],item.location,item.reference || item.stocktake_id].join(' · ')) + '</small>' +
    '<small>' + esc(item.copy_id) + '</small></span><span class="row-end"><strong>' + esc(caseStatuses[item.status]) + '</strong><small>' +
    esc(item.assignee_name ? item.assignee_name+(item.assignee_active || item.status==='closed'?'':' · inactive') : 'Unassigned') + '</small>' +
    btn('Review','case-review','','small-btn','data-index="'+i+'"') + '</span></div>').join('');
  f.querySelector('.case-rows').innerHTML = '<h3>' + esc(result.total) + (result.total === 1 ? ' investigation' : ' investigations') +
    '</h3>' + (html || '<p>No matching discrepancies.</p>');
  f.querySelector('[data-act="case-more"]').hidden = !v.before;
}
const caseSessions = new WeakMap();
function caseIdQuery(info) {
  return new URLSearchParams({stocktake_id:info.stocktake_id,category:info.category,copy_id:info.copy_id});
}
function caseOptions(data) {
  const info=data.case, isManager=manager();
  if (info.status==='closed') return isManager ? [['reopen','Reopen investigation']] : [];
  const options=[];
  if (isManager) options.push(['assign',info.assignee_id?'Reassign operator':'Assign operator']);
  options.push(['note','Add investigation note']);
  if (info.assignee_active) {
    options.push(['escalate','Escalate for review']);
    if (isManager) {
      options.push(['found','Close as found or recounted']);
      if (info.category!=='quantity') options.push(['stock_event','Close with linked custody event']);
      if (!['unexpected','quantity'].includes(info.category)) options.push(['approved_loss','Close with approved write-off']);
    }
  }
  return options;
}
function caseTimeline(rows,late=[]) {
  if (!rows.length && !late.length) return '<p>This discrepancy has no investigation entries yet.</p>';
  const events=rows.concat(late.map(row=>({...row,late:true}))).sort((a,b)=>b.id-a.id);
  return events.map(item => {
    if (item.late) {
      const title=item.occurrences===1?'Late observation of this copy':item.occurrences+' late scans of this copy';
      return '<div class="list-row"><span class="row-main"><strong>'+esc(title)+'</strong>'+
        '<small>'+esc(item.actor_name)+' · Server received '+esc(dateFmt(item.created_at,true))+' · Event #'+esc(item.id)+'</small>'+
        (item.queued_at?'<small>Device-reported queue time '+esc(dateFmt(item.queued_at,true))+'</small>':'')+'</span></div>';
    }
    const data=item.data;
    const link=data.linked_request_id || (data.linked_event_id ? 'Event '+data.linked_event_id : '');
    return '<div class="list-row"><span class="row-main"><strong>' + esc(caseActions[data.action] || data.action) +
      '</strong><small>' + esc([item.actor_name,dateFmt(item.created_at,true),'Event '+item.id].join(' · ')) + '</small>' +
      (data.action==='assign' ? '<small>Assigned to ' + esc(data.assignee_name) + '</small>' : '') +
      (data.note ? '<p>' + esc(data.note) + '</p>' : '') + (link ? '<small>' + esc(link) + '</small>' : '') + '</span></div>';
  }).join('');
}
function caseActivity(data) {
  const late=data.late_observations || [];
  return (late.length?'<p>The closed count keeps its original result. These observations arrived later and are evidence for this investigation.'+
    (data.more_late_observations?' Showing the latest '+late.length+' matching batches.':'')+'</p>':'')+
    caseTimeline(data.history,late);
}
function adjustCaseAction(f) {
  const action=f.elements.action?.value;
  for (const [name,relevant] of [['assignee_id','assign'],['linked_event_id','stock_event'],['linked_request_id','approved_loss']]) {
    const field=f.elements.namedItem(name);
    if (!field) continue;
    field.closest('label').hidden=action!==relevant;
    field.disabled=action!==relevant;
    field.required=action===relevant;
  }
  if (f.elements.note) {
    f.elements.note.required=action!=='assign';
    f.elements.note.placeholder=action==='assign'?'Handover note (optional)':'Record the evidence, what was checked and the finding.';
  }
}
function showCase(data) {
  const info=data.case, copy=data.copy, options=caseOptions(data);
  const who=info.assignee_name || 'Unassigned';
  const edit = !options.length ? '' :
    '<h3>Record follow-up</h3><div class="form-grid">' +
    input('action','Action',{required:true,list:options,wide:true}) +
    input('assignee_id','Assign to',{list:[['','Choose an active operator'],...data.operators.filter(u=>u.id!==info.assignee_id).map(u=>[u.id,u.name])],wide:true}) +
    input('linked_event_id','Custody event number',{type:'number',attrs:'min="1" step="1" list="case-events"',wide:true,
      hint:info.category==='unexpected'?'Choose physical custody evidence for this copy.':'Choose a movement or handover recorded after this count opened.'}) +
    '<datalist id="case-events">' + data.stock_events.map(e=>'<option value="'+esc(e.id)+'">'+esc((e.kind==='fulfillment.source'?'Channel-reported handover':label(e.kind))+' · '+dateFmt(e.created_at,true))+'</option>').join('') + '</datalist>' +
    input('linked_request_id','Approved write-off',{wide:true,list:[['','Choose an approved write-off'],
      ...data.writeoffs.filter(w=>w.status==='approved').map(w=>[w.id,w.id+' · '+(w.resolved_name || '')])],
      hint:'A different manager or owner must approve the requested write-off through Stock control before loss closure.'}) +
    input('note','Investigation note',{type:'textarea',attrs:'maxlength="1000" rows="3"',wide:true}) +
    '</div><button type="submit" class="btn primary">Record follow-up</button>';
  openDialog(caseCategories[info.category], '<form data-case-form="detail"><div class="dialog-body">' +
    details([...(info.quantity_count ? [['SKU',info.copy_id],['Shelf count',info.quantity_count.counted],['Expected',info.quantity_count.expected]]:
      [['Inventory ID',info.copy_id],['Card',copy?.name || 'Unrecognised label']]),['Count location',info.location],
      ['Count reference',info.reference || info.stocktake_id],['Count completed',dateFmt(info.completed_at,true)],
      ['Investigation',caseStatuses[info.status]],['Assigned to',who+(info.assignee_id&&!info.assignee_active?' · inactive':'')],
      ...(info.outcome?[['Outcome',caseActions[info.outcome]]]:[]),...(info.linked_event_id?[['Linked event','#'+info.linked_event_id]]:[]),
      ...(info.linked_request_id?[['Write-off',info.linked_request_id]]:[])]) +
    (copy ? '<div class="detail-actions">' + btn('Open copy','detail','cards','secondary','data-id="'+esc(copy.id)+'"')+'</div>' : '') +
    edit + '<div class="form-error" role="alert" hidden></div><h3>Investigation history</h3><div data-case-history>' +
    caseActivity(data) + '</div>' + btn('Earlier entries','case-older','','small-btn',data.before?'':'hidden') +
    btn('All scans for this count','count-scan-history','audit','small-btn','data-count-id="'+esc(info.stocktake_id)+'"') +
    '</div><footer class="dialog-foot">' + btn('Back to investigations','case-back') + btn('Done','close') + '</footer></form>',
    {size:'large',kicker:info.stocktake_id});
  const f=dialog.querySelector('[data-case-form="detail"]');
  caseSessions.set(f,data);
  adjustCaseAction(f);
}
async function openCase(info, from) {
  const result=await call('/api/count-cases/detail?'+caseIdQuery(info));
  if (!from || from.isConnected) showCase(result);
}
async function storeCaseAction(f) {
  const data=caseSessions.get(f), info=data.case, action=f.elements.action.value;
  const payload={stocktake_id:info.stocktake_id,category:info.category,copy_id:info.copy_id,
    revision:info.revision,action,note:f.elements.note.value};
  if (action==='assign') payload.assignee_id=f.elements.assignee_id.value;
  if (action==='stock_event') payload.linked_event_id=Number(f.elements.linked_event_id.value);
  if (action==='approved_loss') payload.linked_request_id=f.elements.linked_request_id.value;
  await call('/api/actions/review_stocktake_case',payload,tokenFor('case:'+info.stocktake_id+':'+info.category+':'+info.copy_id,payload));
  if (f.isConnected) await openCase(info,f);
  await refresh();
}
document.addEventListener('change',e=>{
  if (e.target.name==='action' && e.target.form?.dataset.caseForm==='detail') adjustCaseAction(e.target.form);
});
document.addEventListener('click',async e=>{
  const b=e.target.closest?.('[data-act]');
  if (!b) return;
  try {
    if (b.dataset.act==='count-cases') await makeCaseForm(b.dataset.countId || '');
    if (b.dataset.act==='case-all-counts') await makeCaseForm();
    if (b.dataset.act==='case-back') await makeCaseForm('',true);
    if (b.dataset.act==='case-more') await loadCases(b.form,true);
    if (b.dataset.act==='case-review') {
      const item=followupView.items[Number(b.dataset.index)];
      if (item) await openCase(item,b.form);
    }
    if (b.dataset.act==='case-older') {
      const f=b.form, data=caseSessions.get(f);
      if (!data.before || b.disabled) return;
      b.disabled=true;
      try {
        const query=caseIdQuery(data.case);
        query.set('before',data.before);
        const more=await call('/api/count-cases/detail?'+query);
        if (f.isConnected) {
          data.history.push(...more.history);
          data.late_observations=more.late_observations;
          data.more_late_observations=more.more_late_observations;
          f.querySelector('[data-case-history]').innerHTML=caseActivity(data);
          data.before=more.before;
          b.hidden=!data.before;
        }
      } finally { b.disabled=false; }
    }
  } catch(error) { if (dialog.open) formError(dialog,error.message); else toast(error.message); }
});
document.addEventListener('submit',async e=>{
  const f=e.target, kind=f.dataset.caseForm;
  if (!kind) return;
  e.preventDefault();
  if (f.dataset.busy) return;
  const btn=f.querySelector('button[type="submit"]');
  if (!btn) return;
  f.dataset.busy='1'; btn.disabled=true;
  f.querySelector('.form-error').hidden=true;
  try {
    if (kind==='list') await loadCases(f);
    else await storeCaseAction(f);
  } catch(error) {
    formError(f,error.message);
    if (kind==='detail' && error.status===409 && f.isConnected) {
      const box=f.querySelector('.form-error');
      const reload=document.createElement('button');
      reload.type='button'; reload.className='small-btn'; reload.textContent='Reload investigation';
      reload.addEventListener('click',()=>openCase(caseSessions.get(f).case,f).catch(e=>formError(f,e.message)));
      box.append(' ',reload);
    }
  } finally { delete f.dataset.busy; btn.disabled=false; }
});
