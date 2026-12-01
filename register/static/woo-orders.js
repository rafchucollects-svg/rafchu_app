function wooRecoverButton(channel) {
  if (!manager() || state.demo || !channel.configured || channel.type !== 'woocommerce') return '';
  return btn('Recover order', 'woo-order-recover', 'refresh', 'small-btn', `data-channel="${esc(channel.id)}"`);
}

function wooConflictSummary(issue) {
  if (!issue.managed_count) return '';
  return btn('View order lines', 'woo-order-lines', '', 'small-btn', `data-review="${esc(issue.woo_review_event)}"`);
}

function nativeStockChecksPanel(integrations) {
  const channels = (integrations.channels || []).filter(channel => channel.stock_issue_count > 0);
  if (!channels.length) return '';
  const groups = channels.map(channel => {
    const rows = channel.stock_issues.map(issue => {
      const search = issue.order_candidates;
      let candidates = '';
      if (search) {
        const action = channel.type === 'shopify' ? 'shopify-recover' : 'woo-order-recover';
        const matches = search.orders.map(order => {
          const text = `Order ${order.order_id} · ${label(order.status)}`;
          return manager() ? btn(text,action,'','small-btn',`data-channel="${esc(channel.id)}" data-order="${esc(order.order_id)}" data-sku="${esc(issue.card_id)}"`) : `<small>${esc(text)}</small>`;
        });
        candidates = matches.join(' ') + (search.truncated ? '<small>Additional matching orders may exist in the store.</small>' : '');
        if (!matches.length) candidates += '<small>No recent matching order appeared in this search.</small>';
      }
      const retry = manager() ? btn('Recheck','listing-recheck','refresh','small-btn',
        `data-channel="${esc(channel.id)}" data-sku="${esc(issue.card_id)}" data-checked="${esc(issue.checked_at)}"`) : '';
      return `<div class="list-row"><span class="row-main"><strong>${esc(channel.name)} · ${esc(issue.card_id)}</strong><small>${esc(issue.error)}</small><small>Checked ${esc(dateFmt(issue.checked_at,true))}</small>${candidates}</span>${btn('Open copy','detail','','small-btn',`data-id="${esc(issue.card_id)}"`)}${retry}</div>`;
    }).join('');
    const more = channel.stock_issue_count - channel.stock_issues.length;
    return rows + (more > 0 ? `<p>${esc(more)} additional listing checks need review on ${esc(channel.name)}.</p>` : '');
  });
  return section('Listings needing attention',groups.join(''));
}

function nativeStockCheckNote(channel) {
  if (!channel.tracked_listings || !channel.last_stock_check) return '';
  const units = channel.tracked_listings === 1 ? 'listing' : 'listings';
  const recovery = channel.auto_recover_orders ? ' · Automatic order recovery' : '';
  return `<small>Stock checked ${esc(dateFmt(channel.last_stock_check,true))} · ${esc(channel.tracked_listings)} tracked ${units}${recovery}</small>`;
}

document.addEventListener('click', async event => {
  const button=event.target.closest?.('[data-act="listing-recheck"]');
  if (!button || button.disabled || !manager() || state.demo) return;
  const path='/api/actions/recheck_listing';
  const payload={channel:button.dataset.channel,card_id:button.dataset.sku,checked_at:button.dataset.checked};
  button.disabled=true;
  try {
    const result=await call(path,payload,tokenFor(path,payload));
    attempts.delete(path);
    toast(result.status==='in_progress' ? 'This listing check is in progress.' : 'Listing check queued.');
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled=false;
  }
});

function wooHoldsPanel(integrations) {
  const groups = [
    ...(integrations.woo_order_holds || []).map(group => ({...group,provider:'woo'})),
    ...(integrations.shopify_order_holds || []).map(group => ({...group,provider:'shopify'})),
    ...(integrations.cardmarket_order_holds || []).map(group => ({...group,provider:'cardmarket'})),
  ];
  if (!groups.length) return '';
  return section('Web order holds', groups.map(group => {
    const list = group.cards.map(card => `<li>${esc(card.name)} · <code>${esc(card.card_id)}</code></li>`).join('');
    const attrs = `data-order="${esc(group.order_id)}" data-channel="${esc(group.channel)}" data-provider="${group.provider}"`;
    const units = group.cards.length === 1 ? 'held copy' : 'held copies';
    return `<div class="list-row"><div class="row-main"><strong>${esc(group.channel)} · order ${esc(group.order_id)}</strong><details><summary>${group.cards.length} ${units}</summary><ul>${list}</ul></details></div>${manager() ? btn('Release holds', 'woo-order-release', '', 'small-btn', attrs) : ''}</div>`;
  }).join(''));
}

function submitWooForm(callback) {
  const panel = dialog.querySelector('form');
  panel.addEventListener('submit', async event => {
    event.preventDefault();
    event.stopPropagation();
    const submit = panel.querySelector('[type=submit]');
    if (submit.disabled) return;
    submit.disabled = true;
    try {
      const message = await callback(panel);
      await refresh();
      dialog.close();
      render();
      toast(message);
    } catch (error) {
      formError(panel, error.message);
    } finally {
      submit.disabled = false;
    }
  });
}

document.addEventListener('click', event => {
  const review = event.target.closest?.('[data-act="woo-order-lines"]');
  if (review) {
    const lines = state.integrations.woo_order_reviews[review.dataset.review];
    if (!lines) return;
    const rows = lines.map(line =>
      `<li><code>${esc(line.card_id)}</code> · ${esc(line.reference)}${line.amount_cents == null ? '' : ' · ' + money(line.amount_cents)}${line.previously_posted ? ' · original sale' : ''}</li>`
    ).join('');
    openDialog('Managed order lines', `<div class="dialog-body"><ul>${rows}</ul></div>`);
    return;
  }
  const release = event.target.closest?.('[data-act="woo-order-release"]');
  if (release) {
    const provider = release.dataset.provider;
    if (!['woo','shopify','cardmarket'].includes(provider)) return;
    const group = (state.integrations[provider + '_order_holds'] || []).find(g =>
      g.channel === release.dataset.channel && String(g.order_id) === release.dataset.order);
    if (!manager() || !group) return;
    form('Release web order holds', 'woo-order-release',
      input('reason', 'Settlement or review reference and reason', {type:'textarea',required:true,wide:true}),
      'Restore availability', {intro:`Confirm that order ${group.order_id} no longer needs these ${group.cards.length} copies. Releasing the hold returns them to the store and queues their updated channel availability.`});
    submitWooForm(async panel => {
      const path = '/api/actions/release_' + provider + '_holds';
      const payload = {channel:group.channel, order_id:group.order_id, card_ids:group.cards.map(c=>c.card_id),
                       reason:panel.elements.reason.value.trim()};
      const result = await call(path,payload,tokenFor(path,payload));
      attempts.delete(path);
      return `Released ${result.released.length} held copies.`;
    });
    return;
  }
  const button = event.target.closest?.('[data-act="woo-order-recover"]');
  if (!button) return;
  const channel = state.integrations.channels.find(item => item.id === button.dataset.channel);
  if (!channel || !manager() || state.demo) return;
  form(
    'Recover a WooCommerce order',
    'woo-order-recover',
    input('order_id', 'WooCommerce order ID', {
      required: true, wide: true, value:button.dataset.order || '', attrs: 'inputmode="numeric" pattern="[1-9][0-9]*" maxlength="19"'
    }),
    'Fetch and record order',
    {intro: `Read the current order from ${channel.name || channel.id} and record its eligible card sales together. Check any open order exceptions before recovery.`}
  );
  submitWooForm(async panel => {
    const result = await call('/api/channel-orders/woocommerce-recover',
      {channel: channel.id, order_id: panel.elements.order_id.value.trim(),
        ...(button.dataset.sku ? {expected_card_id:button.dataset.sku} : {})});
    if (result.status === 'awaiting_payment') return 'Order is awaiting payment.';
    if (result.status === 'older_delivery') return 'A newer order update is already on file.';
    if (result.conflicts) return `Order requires review. ${result.conflicts} line exceptions.`;
    return `${result.recorded} managed order lines recorded. ${result.unmanaged} other lines.`;
  });
});
