function shopifyPanel(integrations) {
  const channels = (integrations.channels || []).filter(channel => channel.configured && channel.type === 'shopify');
  if (state.demo || !channels.length) return '';
  const rows = channels.map(channel => {
    const attrs = `data-channel="${esc(channel.id)}"`;
    const activity = `${channel.bound_copies} linked ${channel.bound_copies === 1 ? 'copy' : 'copies'} · ${channel.pending_orders} ${channel.pending_orders === 1 ? 'order' : 'orders'} awaiting verification`;
    return `<div class="list-row"><div class="row-main"><strong>${esc(channel.name)}</strong><small>${esc(activity)}</small>${channel.order_error ? `<small class="error-text">${esc(channel.order_error)}</small>` : ''}</div>${manager() ? btn('Inspect copy', 'shopify-inspect', 'scan', 'small-btn', attrs) + btn('Recover order','shopify-recover','refresh','small-btn',attrs) : ''}</div>`;
  }).join('');
  return section('Shopify inventory', rows);
}

function onShopifySubmit(callback) {
  const panel = dialog.querySelector('form');
  panel.addEventListener('submit', async event => {
    event.preventDefault();
    event.stopPropagation();
    const submit = panel.querySelector('[type=submit]');
    if (submit.disabled) return;
    submit.disabled = true;
    try {
      await callback(panel);
    } catch (error) {
      formError(panel,error.message);
    } finally {
      submit.disabled = false;
    }
  });
}

function shopifyInspect(channel, knownCard = '') {
  const numericID = {attrs:'inputmode="numeric" pattern="[1-9][0-9]*" maxlength="19"',required:!!knownCard};
  form('Inspect a Shopify copy','shopify-inspect',
    input('card_id','Scan or enter the physical copy ID',{value:knownCard,wide:true,required:true}) +
    input('variant_id','Shopify variant ID',numericID) + input('location_id','Shopify location ID',numericID),
    'Read current stock',{intro:knownCard ? 'This copy has no binding. Enter its existing variant and location in Shopify.' :
      'For a new binding, enter the existing variant and location IDs. For a linked copy, scan its inventory label.'});
  onShopifySubmit(async panel => {
    const p = {channel:channel.id,card_id:shelfCardId(panel.elements.card_id.value)};
    for (const k of ['variant_id','location_id']) {
      const value = panel.elements[k].value.trim();
      if (value) p[k] = value;
    }
    const result = await call('/api/shopify/preview',p);
    if (!result.remote) return shopifyInspect(channel,result.local.card_id);
    shopifyReview(channel,result);
  });
}

function shopifyReview(channel, result) {
  const {local,remote,target} = result;
  const choices = [];
  if (result.can_bind) choices.push(['bind','Link this copy']);
  if (result.can_restore) choices.push(['restore','Restore one available unit on Shopify']);
  if (result.can_unbind) choices.push(['unbind','Unlink this copy']);
  const facts = [
    ['Physical copy', `${local.name} · ${local.card_id}`],
    ['Store availability', label(local.status)], ['Last confirmed store location',local.location],
    ['Shopify variant', `${remote.title} · ${target.variant_id.split('/').pop()}`],
    ['Inventory item',target.inventory_item_id.split('/').pop()],
    ['Location',`${remote.location_name} · ${target.location_id.split('/').pop()}`],
    ['Shopify units',`${remote.available} available · ${remote.committed} committed · ${remote.on_hand} on hand`],
  ].map(([key,value])=>`<div class="feed-meta"><span>${esc(key)}</span><strong>${esc(value)}</strong></div>`).join('');
  if (result.pending_restore) {
    if (!result.restore_retry_key) {
      openDialog('Shopify restoration pending',`<div class="dialog-body">${facts}<p>Another manager has an unfinished restoration for this copy. The original manager can inspect it to resume that request.</p></div>`);
      return;
    }
    form('Resume Shopify restoration','shopify-resume',`<div class="wide">${facts}</div>`,'Check original restoration',
      {intro:'Resume the earlier request for this copy using its original Shopify transaction reference.'});
    onShopifySubmit(async () => {
      await call('/api/shopify/restore',{channel:channel.id,card_id:local.card_id,resume:true},result.restore_retry_key);
      await refresh();
      dialog.close();
      render();
      toast('Shopify confirmed the restoration request.');
    });
    return;
  }
  const notes = result.can_restore ? 'Before restoring a unit, check open orders and physically verify the copy.' :
    !result.binding && local.quantity === 0 && remote.available === 1 ? 'Linking this copy queues a withdrawal of the available Shopify unit.' : '';
  if (!choices.length) {
    openDialog('Shopify copy',`<div class="dialog-body">${facts}<p>${result.binding ? 'This binding is active. Reconcile outstanding Shopify orders before restoring or unlinking a copy.' : 'Check the quantities at this location before linking this copy.'}</p></div>`);
    return;
  }
  form('Review Shopify stock','shopify-confirm',
    `<div class="wide">${facts}</div>` +
    input('operation','Stock action',{list:choices,required:true,wide:true}) +
    input('reason','Reason or reconciliation reference',{type:'textarea',required:true,wide:true}),
    'Confirm action',{intro:notes});
  onShopifySubmit(async panel => {
    const action = panel.elements.operation.value;
    const p = {channel:channel.id,card_id:local.card_id,variant_id:target.variant_id,inventory_item_id:target.inventory_item_id,
               location_id:target.location_id,expected_version:local.version,reason:panel.elements.reason.value.trim()};
    const path = '/api/shopify/' + action;
    await call(path,p,tokenFor(path,p));
    attempts.delete(path);
    await refresh();
    dialog.close();
    render();
    toast({bind:'Shopify copy linked.',unbind:'Shopify copy unlinked.',restore:'Shopify availability restored.'}[action]);
  });
}

document.addEventListener('click', event => {
  const trigger = event.target.closest?.('[data-act="shopify-inspect"],[data-act="shopify-recover"]');
  if (!trigger || !manager() || state.demo) return;
  const channel = state.integrations.channels.find(c=>c.type==='shopify' && c.id===trigger.dataset.channel);
  if (!channel) return;
  if (trigger.dataset.act === 'shopify-inspect') return shopifyInspect(channel);
  form('Recover a Shopify order','shopify-recover',input('order_id','Shopify order ID',{wide:true,required:true,value:trigger.dataset.order || '',
    attrs:'inputmode="numeric" pattern="[1-9][0-9]*" maxlength="19"'}),'Read and reconcile order',
    {intro:'Use the numeric order ID from Shopify Admin. Review any existing exceptions before recovering the order.'});
  submitWooForm(async panel => {
    const path='/api/shopify/recover', p={channel:channel.id,order_id:panel.elements.order_id.value.trim(),
      ...(trigger.dataset.sku ? {expected_card_id:trigger.dataset.sku} : {})};
    const result=await call(path,p,tokenFor(path,p));
    attempts.delete(path);
    if (result.status==='test_order') return 'Shopify identified a test order.';
    if (result.status==='awaiting_payment') return 'Order is awaiting payment.';
    if (result.status==='older_delivery') return 'A newer Shopify update is already recorded.';
    if (result.conflicts) return `Order requires review. ${result.conflicts} line exceptions.`;
    return `${result.recorded} managed lines recorded. ${result.unmanaged} other lines.`;
  });
});
