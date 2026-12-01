'use strict';

function serviceIdOf(card) {
  return card.hold_key?.startsWith('service:') ? card.hold_key.slice(8) : '';
}

function copyStatusChip(card) {
  return serviceIdOf(card)
    ? '<span class="chip held"><i></i>Out for service</span>'
    : chip(statusOf(card));
}

function serviceCustodyRows(card, activity) {
  const id = serviceIdOf(card);
  if (!id) return [];
  const sent = activity.find(event => event.kind === 'service.sent' && event.data?.service_id === id);
  return [
    ['Service record', id],
    ...(sent ? [['In the custody of', sent.data.provider], ['Purpose', label(sent.data.service_type)],
      ['Sent by', sent.actor_name], ['Sent on', dateFmt(sent.created_at,true)], ['Dispatch reference', sent.data.reference]] : []),
  ];
}

function gradingCorrectionAction(card) {
  return card.kind === 'raw' && statusOf(card) === 'in_stock' && !card.product_sku && !card.hold_key
    ? btn('Correct to graded slab','correct-grading','cards') : '';
}

function serviceActions(card) {
  if (!manager() || card.product_sku || !['raw','graded'].includes(card.kind)) return '';
  if (serviceIdOf(card)) return btn('Receive back from service', 'receive-card-service', 'box', 'primary');
  if (statusOf(card) === 'in_stock') {
    const review = card.service_listing_review ? btn('Confirm updated listings', 'approve-service-listings', 'channels') : '';
    return btn('Send for grading or repair', 'send-card-service', 'cards') + review;
  }
  return '';
}

function serviceAppearance(card) {
  return [card.kind === 'graded' ? [card.grading_company,card.grade].filter(Boolean).join(' ') || 'Graded' : 'Ungraded',
    card.condition, card.cert_number ? 'cert. ' + card.cert_number : ''].filter(Boolean).join(' · ');
}

function eventTitle(event) {
  const type=event.data?.service_type;
  if (type === 'grading' || type === 'repair') {
    if (event.kind === 'service.sent') return 'Sent for ' + type;
    if (event.kind === 'service.returned') return 'Returned from ' + type;
  }
  return label(event.kind);
}

function serviceEventSummary(event) {
  const d = event.data || {};
  const where = [d.provider, d.reference].filter(Boolean).join(' · ');
  if (event.kind === 'service.returned' && d.card) return [where, serviceAppearance(d.card), money(d.card.price_cents)].join(' · ');
  return where;
}

function serviceEventRows(event) {
  if (event.kind === 'grading.corrected') return [['Before correction',serviceAppearance(event.data.before)],
    ['Corrected to',serviceAppearance(event.data.card)]];
  if (!['service.sent','service.returned'].includes(event.kind)) return [];
  const d = event.data || {};
  const rows = [['Service',label(d.service_type)], ['Provider',d.provider], ['Service record',d.service_id], ['Reference',d.reference]];
  if (d.notes) rows.push(['Notes',d.notes]);
  if (d.before) rows.push(['Before service',serviceAppearance(d.before)], ['Previous asking price',money(d.before.price_cents)]);
  if (event.kind === 'service.returned' && d.card) rows.push(['On return',serviceAppearance(d.card)],
    ['Return asking price',money(d.card.price_cents)], ['Received at',d.card.location]);
  return rows;
}

function showGradingCorrection(card,options) {
  if (card.kind !== 'raw' || card.product_sku || card.hold_key || statusOf(card) !== 'in_stock')
    throw Error('Choose an available copy recorded as ungraded.');
  form('Correct to graded slab','correct-grading',
    input('grading_company','Grading company',{required:true,attrs:'maxlength="200" placeholder="e.g. PSA"'}) +
    input('grade','Grade printed on slab',{required:true,attrs:'maxlength="200" placeholder="e.g. 9.5"'}) +
    input('cert_number','Certificate number (optional)',{wide:true,attrs:'maxlength="200"'}),
    'Save correction',{...options,intro:'Read the grade from the slab for '+card.name+'. Online listings pause for review. The asking price stays '+money(card.price_cents)+'.'});
}

function showCardServiceForm(action, card, options) {
  const serviceId = serviceIdOf(card);
  if (!manager()) throw Error('A manager must record this handoff.');
  if (action === 'approve-service-listings') {
    if (!card.service_listing_review || statusOf(card)!=='in_stock') throw Error('Reopen the copy to check its current listing status.');
    form('Confirm updated listings',action,
      input('reference','Listing references or review note',{required:true,wide:true,attrs:'maxlength="200"'}) +
      '<label class="catalog-confirm wide"><input type="checkbox" required> I checked the condition, grade, asking price and photos on the sales channels for this copy.</label>',
      'Release for online sale',{...options,attr:options.attr+' data-service-id="'+esc(card.service_listing_review)+'"',
        intro:card.name+' can be offered online again after this check.'});
    return;
  }
  if (action === 'send-card-service') {
    if (statusOf(card) !== 'in_stock' || card.product_sku || !['raw','graded'].includes(card.kind))
      throw Error('Choose an available individual card.');
    form('Send for grading or repair',action,
      input('service_type','Service',{required:true,list:[['','Choose service'],['grading','Grading'],['repair','Repair']]}) +
      input('provider','Grader or repair provider',{required:true,attrs:'maxlength="200"'}) +
      input('reference','Submission or tracking reference',{required:true,wide:true,attrs:'maxlength="200"'}) +
      input('notes','Dispatch notes (optional)',{type:'textarea',wide:true,attrs:'maxlength="600"'}),
      'Record dispatch',{...options,intro:card.name+' will be unavailable for sale until its return is recorded.'});
    return;
  }
  if (!serviceId) throw Error('This copy has no open service record. Reopen it to check its current status.');
  const previous = serviceAppearance(card) + ' · ' + money(card.price_cents);
  form('Receive back from service',action,
    '<div class="wide">'+details([['Copy sent',card.name],['At dispatch',previous],['Service record',serviceId]])+'</div>' +
    input('kind','Returned as',{required:true,list:[['','Choose card type'],['raw','Ungraded card'],['graded','Graded slab']]}) +
    input('condition','Returned condition',{value:card.condition || '',attrs:'maxlength="200" placeholder="e.g. NM, EX, LP"'}) +
    input('grading_company','Grading company',{attrs:'data-service-slab maxlength="200"'}) +
    input('grade','Returned grade',{attrs:'data-service-slab maxlength="200"'}) +
    input('cert_number','Certificate number (if issued)',{wide:true,attrs:'data-service-slab maxlength="200"'}) +
    input('price_eur','New asking price (€)',{...eur,placeholder:(card.price_cents / 100).toFixed(2)}) +
    input('location','Receiving location',{required:true,value:card.location,attrs:'maxlength="200"'}) +
    input('reference','Return or submission reference',{required:true,wide:true,attrs:'maxlength="200"'}) +
    input('notes','Return notes (optional)',{type:'textarea',wide:true,attrs:'maxlength="600"'}),
    'Confirm return to stock',{...options,size:'large',attr:options.attr+' data-service-id="'+esc(serviceId)+'"',
      intro:'Record the condition, grade and asking price of the copy in hand. Changed condition or slab details require an online listing review.'});
  const f = dialog.querySelector('form');
  function updateFields() {
    const slab = f.elements.kind.value === 'graded';
    f.elements.condition.required = f.elements.kind.value === 'raw';
    for (const el of f.querySelectorAll('[data-service-slab]')) {
      el.closest('label').hidden = !slab;
      el.disabled = !slab;
      el.required = slab && el.name !== 'cert_number';
    }
  }
  f.elements.kind.addEventListener('change',updateFields);
  updateFields();
}

function serviceReturnPayload(fields, serviceId) {
  const {price_eur, grading_company, grade, cert_number, ...rest} = fields;
  return {...rest, service_id:serviceId, price_cents:toCents(price_eur),
    ...(rest.kind === 'graded' ? {grading_company,grade,cert_number:cert_number || ''} : {})};
}

function cardServiceBoard() {
  openDialog('Grading & repair',
    '<div class="dialog-body"><div class="form-grid">'+input('job_status','Service status',{wide:true,list:[['open','Away with a provider'],['returned','Returned to stock']]})+
    '</div><div data-service-results aria-live="polite"></div></div>',{size:'large',kicker:'Inventory'});
  const filter = dialog.querySelector('[name="job_status"]'), out = dialog.querySelector('[data-service-results]');
  let request = 0;
  async function load(before) {
    const seq = ++request, args = new URLSearchParams({status:filter.value});
    if (before) args.set('before',before);
    else out.textContent = 'Loading service records…';
    const more = out.querySelector('[data-service-more]');
    if (more) more.disabled = true;
    try {
      const data = await call('/api/card-services?' + args);
      if (!out.isConnected || seq !== request) return;
      if (!before) out.replaceChildren();
      more?.remove();
      if (!data.services.length && !before) {
        out.textContent = filter.value === 'open' ? 'No cards are currently away for grading or repair.' : 'No service returns recorded yet.';
        return;
      }
      const rows = data.services.map(job => {
        const returned = job.status === 'returned';
        const caption = returned ? 'Returned ' + dateFmt(job.returned_at,true) : 'Sent ' + dateFmt(job.sent_at,true);
        return '<button type="button" class="list-row" data-detail="'+esc(job.card_id)+'"><span class="row-icon">'+icon('cards')+
          '</span><span class="row-main"><strong>'+esc(job.name)+'</strong><small>'+esc([job.provider,label(job.service_type),job.reference].filter(Boolean).join(' · '))+
          '</small><small>'+esc(job.card_id)+'</small></span><span class="row-end"><small>'+esc(caption)+'</small></span>'+icon('chevron',14)+'</button>';
      });
      out.insertAdjacentHTML('beforeend', rows.join(''));
      if (data.next_before) {
        out.insertAdjacentHTML('beforeend','<button type="button" class="btn small-btn" data-service-more>Earlier records</button>');
        out.querySelector('[data-service-more]').addEventListener('click',()=>load(data.next_before));
      }
    } catch (error) {
      if (out.isConnected && seq === request) {
        if (more) {more.disabled=false; toast(error.message);}
        else out.textContent=error.message;
      }
    }
  }
  filter.addEventListener('change',()=>load());
  load();
}
