'use strict';

function rafchuHandoffView() {
  return heading('Receive Rafchu stock','Move selected copies between the Rafchu app and this register.') +
    section('This register', '<p>Copy this register ID into Stock transfer in your Rafchu app.</p><code data-register-id>Loading…</code>') +
    section('Stock transfer file','<form data-handoff-form><label class="field">Transfer file<input type="file" accept=".json,application/json" required></label>' +
      '<p>Receive the copies here, or cancel a transfer that has not been received. Import the resulting file in Rafchu to confirm the outcome.</p>' +
      '<button class="btn primary" value="receive">Receive stock</button> <button class="btn secondary" value="cancel">Cancel unreceived transfer</button>' +
      '<p role="status" data-handoff-message></p><a class="btn secondary" data-handoff-proof hidden>Download receipt</a></form>') +
    section('Return unsold stock','<div data-rafchu-returns role="region" aria-label="Stock returns">Loading…</div>') +
    section('Register sales','<p>Download sales of transferred stock, then import the file on the same Stock transfer page in Rafchu.</p>' +
      '<a class="btn secondary" href="/api/rafchu/sales-export" download>Export register sales</a>');
}

function mountRafchuHandoff() {
  const returns=document.querySelector('[data-rafchu-returns]');
  const refreshReturns=mountRafchuReturns(returns);
  const id=document.querySelector('[data-register-id]');
  call('/api/rafchu/register-id').then(result=>{id.textContent=result.registerId;}).catch(err=>{id.textContent=err.message;});
  const form=document.querySelector('[data-handoff-form]');
  const proof=form.querySelector('[data-handoff-proof]');
  const status=form.querySelector('[data-handoff-message]');
  let saved=null;
  proof.addEventListener('click',event=>{
    event.preventDefault();
    if (!saved) return;
    const url=URL.createObjectURL(new Blob([JSON.stringify(saved,null,2)],{type:'application/json'}));
    const a=document.createElement('a');
    a.href=url; a.download=proof.download;
    document.body.append(a); a.click(); a.remove(); setTimeout(()=>URL.revokeObjectURL(url),2000);
  });
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    const controls=form.querySelectorAll('button,input');
    if (!event.submitter || event.submitter.disabled) return;
    const cancel=event.submitter.value==='cancel';
    const file=form.querySelector('input').files[0];
    if (!file) return;
    controls.forEach(control=>{control.disabled=true;});
    proof.hidden=true; saved=null;
    try {
      if (file.size>16*1024*1024) throw Error('Choose a transfer file smaller than 16 MiB.');
      let payload;
      try { payload=JSON.parse(await file.text()); } catch { throw Error('Choose a valid Rafchu transfer JSON file.'); }
      const result=await call('/api/rafchu/'+(cancel?'cancel-handoff':'receive-handoff'),payload);
      saved=result;
      refreshReturns();
      status.textContent=cancel?'Cancellation recorded. Download the proof for Rafchu.':String(result.received)+' copies received. Download the receipt for Rafchu.';
      proof.download='rafchu-'+(cancel?'cancellation':'receipt')+'-'+String(result.transferId||'transfer')+'.json';
      proof.textContent=cancel?'Download cancellation proof':'Download receipt'; proof.href='#'; proof.hidden=false;
    } catch (error) {status.textContent=error.message;}
    finally {controls.forEach(control=>{control.disabled=false;});}
  });
}

function mountRafchuReturns(panel) {
  let records={units:[],returns:[]};
  let transfer='';
  let selected=new Set();
  let pending=null;
  let busy=false;
  let message='';

  function draw() {
    const groups=[...new Set(records.units.map(item=>item.transferId))];
    if (!groups.includes(transfer)) { transfer=groups[0] || ''; selected.clear(); }
    const units=records.units.filter(item=>item.transferId===transfer);
    const list=records.returns.map(item=>'<li><a href="/api/rafchu/return-proof?id='+encodeURIComponent(item.returnId)+
      '" download>Download return '+esc(item.returnId)+'</a> · '+esc(item.count)+' copies · '+esc(dateFmt(item.createdAt,true))+'</li>').join('');
    panel.innerHTML=(groups.length ?
      '<form><label class="field">Transfer<select name="transfer">'+groups.map(id=>'<option '+(transfer===id?'selected ':'')+
        'value="'+esc(id)+'">'+esc(id)+'</option>').join('')+'</select></label>'+
      '<fieldset><legend>Select physical copies leaving the register</legend>'+units.map(unit=>
        '<label class="field"><span><input type="checkbox" name="unitId" value="'+esc(unit.unitId)+'" '+(selected.has(unit.unitId)?'checked':'')+'> '+
          esc([unit.name,unit.setName,unit.number,unit.language,unit.finish,unit.grade||unit.condition,unit.unitId].filter(Boolean).join(' · '))+
        '</span></label>').join('')+'</fieldset><button class="btn primary" type="submit" '+(busy||!selected.size?'disabled':'')+
        '>Release selected copies</button></form>' :
      '<p>No eligible transferred copies on hand.</p>')+
      '<p role="status">'+esc(message)+'</p>'+(list?'<h3>Return files</h3><ul>'+list+'</ul>':'');
  }
  async function load() {
    try { records=await call('/api/rafchu/returns'); if(panel.isConnected) draw(); }
    catch (error) {if(panel.isConnected) panel.textContent=error.message;}
  }
  panel.addEventListener('change',event=>{
    if (busy) return;
    if (event.target.name==='transfer') {
      transfer=event.target.value;selected.clear();pending=null;message='';draw();
    } else if (event.target.name==='unitId') {
      if(event.target.checked) selected.add(event.target.value); else selected.delete(event.target.value);
      pending=null;
      panel.querySelector('button').disabled=!selected.size;
    }
  });
  panel.addEventListener('submit',async event=>{
    event.preventDefault();
    if (busy || !selected.size) return;
    if (!pending) pending={returnId:crypto.randomUUID(),unitIds:[...selected]};
    busy=true;
    for(const input of event.target.elements) input.disabled=true;
    try {
      await call('/api/rafchu/return-stock',pending);
      message='Copies released. Download the return file below and import it in Rafchu.';
      selected.clear();pending=null;
    } catch (error) { message=error.message; }
    finally { busy=false; await load(); }
  });
  load();
  return load;
}
