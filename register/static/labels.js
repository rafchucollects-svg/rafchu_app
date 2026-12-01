'use strict';

const labelPrintButton=document.getElementById('print'), labelSheet=document.querySelector('main');
const tracked=labelSheet.classList.contains('tracked-labels');
const labelArticles=Array.from(labelSheet.querySelectorAll('article[data-copy]'));
const labelNote=document.getElementById('print-note'), labelStatus=document.getElementById('print-state');
const pendingKey=tracked?'rafchu-register:label-print:'+labelSheet.dataset.register+':'+labelSheet.dataset.operator+':'+
  labelArticles.map(el=>el.dataset.copy).join(','):'';
let pendingLabelRequest=null, printingLabels=false;
if (tracked) {
  try {
    const saved=JSON.parse(sessionStorage.getItem(pendingKey));
    if (saved?.token && Array.isArray(saved.payload?.copies)) {
      pendingLabelRequest=saved;
      labelNote.value=saved.payload.note;
      labelNote.disabled=true;
      labelStatus.textContent='Retry the pending print request to check its receipt.';
    }
  } catch {}
}
function clearLabelRequest() {
  pendingLabelRequest=null;
  try {sessionStorage.removeItem(pendingKey);} catch {}
  labelNote.disabled=false;
}
function updatePrintHistory(receipt) {
  const history=document.getElementById('previous-prints'), rows=history.querySelector('ul');
  rows.replaceChildren();
  for (const el of labelArticles) {
    // A retry on a reloaded sheet can already show the committed receipt.
    if (Number(el.dataset.lastRequest)!==receipt.event_id) el.dataset.requestNo=String(Number(el.dataset.requestNo)+1);
    el.dataset.lastRequest=String(receipt.event_id);
    const item=document.createElement('li');
    item.textContent=el.dataset.copy+' · '+el.dataset.requestNo+(el.dataset.requestNo==='1'?' request':' requests')+
      ' · last by '+receipt.actor_name+' at '+receipt.created_at+' · event #'+receipt.event_id;
    rows.append(item);
  }
  history.hidden=false;
  history.querySelector('summary').textContent='Recorded label requests for '+labelArticles.length+
    (labelArticles.length===1?' copy':' copies');
}
async function printInventoryLabels() {
  if (!tracked) {window.print();return;}
  if (printingLabels) return;
  printingLabels=true;
  labelPrintButton.disabled=true;
  try {
    const account=await fetch('/api/session',{credentials:'same-origin',cache:'no-store'});
    if (!account.ok) throw Error('Sign in to the store and reopen this sheet.');
    const session=await account.json();
    if (!session.csrf || session.user?.id!==labelSheet.dataset.operator ||
        Boolean(session.demo)!==(labelSheet.dataset.register==='demo'))
      throw Error('This sheet belongs to another register session. Sign in and reopen it.');
    if (!pendingLabelRequest) {
      const copies=labelArticles.map(el=>({card_id:el.dataset.copy,label_hash:el.dataset.labelHash,
        last_request:Number(el.dataset.lastRequest)}));
      const token=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('');
      pendingLabelRequest={token,payload:{copies,layout:labelSheet.dataset.layout,note:labelNote.value.trim()}};
      try {sessionStorage.setItem(pendingKey,JSON.stringify(pendingLabelRequest));} catch {}
    }
    labelNote.disabled=true;
    const response=await fetch('/api/actions/request_label_print',{method:'POST',credentials:'same-origin',
      headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf,'Idempotency-Key':pendingLabelRequest.token},
      body:JSON.stringify(pendingLabelRequest.payload)});
    const receipt=await response.json();
    if (!response.ok) {
      if (response.status>=400 && response.status<500) clearLabelRequest();
      throw Error(receipt.error || 'The register could not record this print request.');
    }
    const current=pendingLabelRequest.payload.copies.every((copy,i)=>{
      const el=labelArticles[i];
      return el && copy.card_id===el.dataset.copy && copy.label_hash===el.dataset.labelHash &&
        Number(el.dataset.lastRequest)<=receipt.event_id;
    }) && pendingLabelRequest.payload.copies.length===labelArticles.length;
    if (!current) {
      clearLabelRequest();
      throw Error('Earlier print request #'+receipt.event_id+' was recorded. Review this updated sheet before requesting a new print.');
    }
    // A lost response can replay an older receipt without re-running the
    // issuance transaction. Check live identities even if this tab stayed open.
    const ready=await fetch('/api/label-print-requests/'+receipt.event_id+'/ready',
      {credentials:'same-origin',cache:'no-store'});
    const confirmed=await ready.json();
    if (!ready.ok) {
      if (ready.status===409 || ready.status===404) clearLabelRequest();
      throw Error(confirmed.error || 'Could not confirm this label receipt. Retry the print request.');
    }
    if (confirmed.ready!==true || confirmed.event_id!==receipt.event_id || confirmed.quantity!==labelArticles.length)
      throw Error('Could not confirm the current label sheet. Retry the print request.');
    updatePrintHistory(receipt);
    clearLabelRequest();
    labelNote.value='';
    labelStatus.textContent='Print request #'+receipt.event_id+' recorded for '+receipt.quantity+
      (receipt.quantity===1?' copy':' copies')+' · '+receipt.previously_requested+' previously requested.';
    labelPrintButton.textContent='Request another print';
    labelSheet.classList.add('print-ready');
    window.print();
  } catch(error) {
    labelSheet.classList.remove('print-ready');
    labelStatus.textContent=error.message || 'Check the connection and retry the print request.';
  } finally {
    printingLabels=false;
    labelPrintButton.disabled=false;
  }
}
labelPrintButton.addEventListener('click',printInventoryLabels);
window.addEventListener('afterprint',()=>labelSheet.classList.remove('print-ready'));
document.addEventListener('keydown',event=>{
  if (tracked && (event.metaKey || event.ctrlKey) && event.key.toLowerCase()==='p') {
    event.preventDefault();
    printInventoryLabels();
  }
});
