const auditArchive = new Map();
const copyHistory = new Map();
let auditCursor;
function mergeEvents(...groups) {
  return [...new Map(groups.flat().map((event) => [event.id, event])).values()].sort(
    (a, b) => b.id - a.id,
  );
}
function allEvents() {
  return mergeEvents(
    state.events || [],
    [...auditArchive.values()],
    ...[...copyHistory.values()].map((x) => x.events),
  );
}
function auditCursorNow() {
  return auditCursor === undefined ? state.events_before : auditCursor;
}
function stockControl() {
  const requests = state.requests || [],
    counts = state.stocktakes || [],
    waiting = requests.filter((r) => r.status === 'pending');
  const exceptions = counts.filter(
    (t) =>
      t.status === 'completed' &&
      ['missing_ids', 'unexpected_ids', 'duplicate_ids', 'changed_ids','quantity_skus'].some((k) => t[k]?.length || t[k+'_count']),
  );
  return (
    heading(
      'Stock control',
      'Count physical copies and review exceptions against the register.',
      btn('Review discrepancies','count-cases','audit') + btn('Start stocktake', 'start-count', 'plus', 'primary'),
    ) +
    `<div class="metrics three">${metric('Open stocktakes', counts.filter((t) => t.status === 'open').length, 'Counts in progress', 'count', true)}${metric('Counts with exceptions', exceptions.length, 'Completed counts with discrepancies', 'warn')}${metric('Pending write-offs', waiting.length, 'Awaiting independent review', 'shield')}</div>` +
    transferPanel() +
    section(
      'Physical stocktakes',
      counts.length
        ? `<div class="stack-list">${counts.map((t) => `<button type="button" data-count="${esc(t.id)}" class="list-row"><span class="row-icon">${icon('count')}</span><span class="row-main"><strong>${esc(t.location)}</strong><small>${esc(t.reference || t.id)} · ${esc(dateFmt(t.created_at))}</small></span>${chip(t.status)}${icon('chevron', 15)}</button>`).join('')}</div>`
        : empty(
            'count',
            'No stocktakes yet',
            'Start a location count, scan each copy, and compare it with the opening inventory.',
          ),
    ) +
    section(
      'Write-off requests',
      requests.length
        ? `<div class="stack-list">${requests.map((r) => `<button type="button" data-request="${esc(r.id)}" class="list-row"><span class="row-icon">${icon('shield')}</span><span class="row-main"><strong>${esc(findCard(r.card_id)?.name || r.card_id)}</strong><small>${esc(r.reason)} · ${esc(r.requested_name || r.requested_by)}</small></span>${chip(r.status)}${icon('chevron', 15)}</button>`).join('')}</div>`
        : empty(
            'shield',
            'No write-off requests',
            'Requests made from a card record appear here for a second person to review.',
          ),
    )
  );
}
function eventInfo(e) {
  const d = e.data || e.details || {};
  if (e.kind==='processor.reconciled' && d.summary)
    return [d.week_start,pretty(d.method),money(d.summary.bank_deposit_cents)+' deposited'].join(' · ');
  if (e.kind==='stocktake.quantity' && d.sku)
    return d.sku+' · '+(d.quantity===null?'Shelf total cleared':d.quantity+' counted');
  if (e.kind==='web_product.mapping' && d.sku)
    return [d.sku,d.channel,d.location].filter(Boolean).join(' · ');
  if (e.kind === 'buy_in.settled')
    return [d.reference, {cash:'Cash',bank:'Bank transfer',store_credit:'Store credit'}[d.method], money(d.amount_cents)].filter(Boolean).join(' · ');
  if (e.kind === 'buy_in.rates')
    return 'Cash ' + d.cash_bps/100 + '% · Store credit ' + d.credit_bps/100 + '%';
  if (e.kind==='service.sent' || e.kind==='service.returned') return serviceEventSummary(e);
  if (e.kind==='receive' && d.previous_cert_record)
    return 'Matching certificate received as '+e.card_id+(d.reference?' · '+d.reference:'');
  if(e.kind==='labels.request' && Number.isInteger(d.quantity))
    return d.quantity+(d.quantity===1?' copy':' copies')+' · '+d.previously_requested+' previously requested'+(d.note?' · '+d.note:'');
  const c = findCard(e.card_id);
  const words = [c?.name || d.card?.name || e.card_id, d.channel, d.reference, d.reason].filter(Boolean);
  return words.join(' · ') || String(d.name || d.location || '');
}
const eventRows = (events) =>
  events.length
    ? `<div class="stack-list">${events.map((e) => `<button type="button" class="list-row" data-event="${esc(e.id)}"><span class="row-icon">${icon(/sell|sale/.test(e.kind) ? 'cash' : /receiv/.test(e.kind) ? 'box' : 'audit')}</span><span class="row-main"><strong>${esc(eventTitle(e))}</strong><small>${esc(eventInfo(e))}</small></span><span class="row-end"><strong>${esc(e.actor_name || 'System')}</strong><small>${esc(dateFmt(e.created_at, true))}</small></span>${icon('chevron', 14)}</button>`).join('')}</div>`
    : empty(
        'audit',
        'No activity yet',
        'Inventory operations appear here with the responsible staff member and timestamp.',
      );
function auditView() {
  const events = mergeEvents(state.events || [], [...auditArchive.values()]);
  return (
    heading(
      'Activity & accounting',
      'Inspect recorded operations, verify history, and reconcile sales.',
      manager()
        ? `<a class="btn secondary" href="/api/accounting.csv" download>${icon('download', 16)} Accounting CSV</a>` +
            btn('Business day', 'day-report', 'chart') + btn('Weekly close','weekly-close','chart') + btn('Stock valuation','valuation','box') + btn('Reconcile sales', 'reconcile', 'cash', 'primary')
        : '',
    ) +
    section(
      'Activity history',
      eventRows(events) +
        (auditCursorNow()
          ? `<div class="list-footer">${btn('Load earlier activity', 'more-events', 'down', 'small-btn')}</div>`
          : ''),
      manager() ? btn('Verify audit trail', 'verify', 'shield', 'small-btn') : '',
    )
  );
}
function channelView() {
  const integrations = state.integrations || {},
    feeds = integrations.feeds || [],
    channels = integrations.channels || [];
  const issues = integrations.order_conflicts || [];
  return (
    heading(
      'Pricing & channels',
      'Monitor pricing sources and marketplace inventory delivery.',
      manager()
        ? (liveCardmarket() ? btn('Recover order', 'recover-order', 'channels') : '') +
            btn('Import prices', 'import', 'upload', 'primary')
        : '',
    ) +
    pricingControlPanel() +
    (integrations.configuration_error
      ? `<div class="form-error">${esc(integrations.configuration_error)}</div>`
      : '') +
    section(
      'Pricing sources',
      `<div class="feed-grid">${(feeds.length
        ? feeds
        : [
            { source: 'cardmarket', name: 'Cardmarket' },
            { source: 'cardladder', name: 'Card Ladder' },
          ]
      )
        .map(
          (f) =>
            `<article class="feed"><div class="feed-top"><span class="integration-mark ${f.source === 'cardmarket' ? 'market' : 'ladder'}">${icon(f.source === 'cardmarket' ? 'store' : 'chart', 21)}</span><span class="chip ${f.error ? 'held' : f.configured ? 'in_stock' : ''}"><i></i>${f.error ? 'Needs attention' : f.configured ? 'Scheduled' : 'Manual import'}</span></div><h3>${esc(f.name || label(f.source))}</h3><p>${f.source === 'cardmarket' ? 'Market Price Guide for eligible ungraded copies.' : 'Authorized sales comparables for matching graded copies.'}</p><div class="feed-meta"><span>Last successful import</span><strong>${esc(dateFmt(f.last_success, true))}</strong></div>${f.error ? `<small class="error-text">${esc(f.error)}</small>` : ''}</article>`,
        )
        .join('')}</div>`,
    ) +
    section(
      'Sales channels',
      channels.length
        ? channels
            .map(
              (ch) =>
                `<div class="list-row"><span class="row-icon">${icon('channels')}</span><span class="row-main"><strong>${esc(ch.name || ch.id)}</strong><small>${esc(ch.error || (ch.configured ? 'Last delivery · ' + dateFmt(ch.last_success, true) : 'Configure seller credentials on the store server.'))}</small>${nativeStockCheckNote(ch)}</span><span class="chip"><i></i>${ch.configured ? String(ch.pending || 0) + ' pending' : 'Not connected'}</span>${wooRecoverButton(ch)}</div>`,
            )
            .join('')
        : empty(
            'channels',
            'No external channels connected',
            'The store register is active. Configure an authorized channel adapter on the server to exchange stock changes and orders.',
          ),
    ) +
    shopifyPanel(integrations) +
    nativeStockChecksPanel(integrations) +
    wooHoldsPanel(integrations) +
    (issues.length
      ? section(
          'Orders needing attention',
          issues
            .map(
              (it) =>
                `<div class="list-row"><span class="row-icon">${icon('warn')}</span><span class="row-main"><strong>${esc(it.channel || it.channel_id)} · ${esc(it.reference || it.id)}</strong><small>${esc([it.detail, it.card_id, it.amount_cents == null ? '' : money(it.amount_cents), dateFmt(it.observed_at, true)].filter(Boolean).join(' · '))}</small>${wooConflictSummary(it)}</span>${manager() && it.fingerprint ? btn('Resolve', 'resolve-conflict', '', 'small-btn', `data-id="${esc(it.fingerprint)}" data-review="${esc(it.woo_review_event || '')}"`) : ''}</div>`,
            )
            .join(''),
        )
      : '')
  );
}
function teamView() {
  return (
    heading(
      'Team access',
      'Assign each staff member an individual account and role.',
      state.user.role === 'owner' ? btn('Add staff member', 'team', 'plus', 'primary') : '',
    ) +
    section('Service integrations', '<p>Connect an assistant such as Instinct, Dots or Grokbot with its own shop permissions.</p>' +
      '<div class="panel-tools">' +
      (canManageAssistants() ? '<a class="btn primary" href="#assistants" data-nav="assistants">Set up a personal AI assistant</a>' : '') +
      '<a class="btn secondary" href="/agent-guide" target="_blank" rel="noopener">Connection guide</a>' +
      '<a class="btn secondary" href="/api/v1/openapi.json" target="_blank" rel="noopener">OpenAPI specification</a></div>') +
    section(
      'Store team',
      (state.team || [])
        .map(
          (u) =>
            `<div class="list-row"><span class="team-avatar">${esc(shortName(u.name))}</span><span class="row-main"><strong>${esc(u.name)}${u.id === state.user.id ? ' (you)' : ''}</strong><small>${esc(pretty(u.role))}</small></span><span class="chip ${u.active ? 'in_stock' : ''}"><i></i>${u.active ? 'Active' : 'Disabled'}</span>${u.active && u.id !== state.user.id ? btn('Disable', 'disable-user', '', 'small-btn', `data-id="${esc(u.id)}"`) : ''}</div>`,
        )
        .join(''),
    )
  );
}
function resumeSaleButton() {
  return btn('Resume sale', 'resume-sale', 'cash', 'secondary', counterBasketSummary().active ? '' : 'hidden');
}
function openDialog(title, body, options = {}) {
  dialog.dataset.context = '';
  stopCamera();
  dialog.className = `dialog ${options.size || ''}`;
  const shortcut = options.resumeSale ? '<div class="dialog-sale-shortcut">' + resumeSaleButton() + '</div>' : '';
  dialog.innerHTML = `<header class="dialog-head"><div>${options.kicker ? `<div class="eyebrow">${esc(options.kicker)}</div>` : ''}<h2 id="dialog-title">${esc(title)}${options.inventoryClass ? stockClassBadge(options.inventoryClass) : ''}</h2></div><div class="modal-tools"><button type="button" data-feedback-page="${esc(views[view]?.label || 'Workspace')}">Feedback</button><button type="button" data-act="close" class="icon-btn close" aria-label="Close dialog">${icon('x', 19)}</button></div></header>${shortcut}${body}`;
  if (!dialog.open) dialog.showModal();
  const focus = dialog.querySelector('[autofocus],input:not([type=hidden]),select');
  if (focus) focus.focus({ preventScroll: true });
  dialog.scrollTop = 0;
}
function form(title, id, fields, submit, opts = {}) {
  openDialog(
    title,
    `<form data-form="${id}" ${opts.attr || ''}><div class="dialog-body">${opts.intro ? `<p class="form-intro">${esc(opts.intro)}</p>` : ''}<div class="form-grid">${fields}</div><div class="form-error" role="alert" hidden></div></div><footer class="dialog-foot">${btn('Cancel', 'close')}<button type="submit" class="btn ${opts.danger ? 'danger' : 'primary'}">${esc(submit)}</button></footer></form>`,
    opts,
  );
}
dialog.addEventListener('close', stopCamera);
function receive() {
  const conditions = ['NM', 'MT', 'EX', 'GD', 'LP', 'PL', 'PO'];
  form(
    'Receive card',
    'receive',
    `<div class="wide">${btn('Receive a lot', 'receive-lot', 'box', 'small-btn')} ${btn('Receive sealed product','receive-sealed','box','small-btn')}</div>` + printingPicker() +
      input('kind', 'Card type', {
        list: [
          ['raw', 'Ungraded'],
          ['graded', 'Graded'],
        ],
      }) +
      input('location', 'Location', { ...required, value: 'Main store', attrs: 'maxlength="200"' }) +
      input('finish', 'Finish', { value: 'Normal', list: [['', 'Choose finish'], 'Normal', 'Holo', 'Reverse holo', 'Other'] }) +
      input('condition', 'Condition', { value: 'NM', list: [['', 'Choose condition'], ...conditions] }) +
      `<div class="form-divider wide graded-fields" hidden>Grading details</div>` +
      input('grading_company', 'Grader', { attrs: 'data-graded placeholder="e.g. PSA"' }) +
      input('grade', 'Grade', { attrs: 'data-graded placeholder="e.g. 10"' }) +
      input('cert_number', 'Certificate number', { attrs: 'data-graded' }) +
      `<div class="form-divider wide">Intake & pricing</div>` +
      stockClassField()+consignmentFields()+
      input('reference', 'Acquisition reference', {
        ...required,
        wide: true,
        placeholder: 'Invoice, purchase, or intake reference',
      }) +
      input('cost_eur', 'Acquisition cost (€)', eur) +
      input('price_eur', 'Asking price (€)', eur) +
      input('cardmarket_id', 'Cardmarket product ID', {
        attrs: 'data-raw',
        hint: 'Links eligible copies to the Price Guide.',
      }) +
      input('cardladder_id', 'Card Ladder reference ID', {
        attrs: 'data-graded',
        hint: 'Matches licensed sale records.',
      }) + buyInPanel(),
    'Receive card',
    { size: 'large', kicker: 'Inventory intake' },
  );
  toggleKind();
  const intake = dialog.querySelector('form[data-form="receive"]');
  bindStockClass(intake,'cost_eur');
  bindBuyIn(intake);
  mountReceivingScan(intake);
}
function toggleKind() {
  const f = dialog.querySelector('form[data-form="receive"]');
  if (!f) return;
  const grade = f.elements.kind.value === 'graded';
  f.querySelectorAll('[data-graded]').forEach((el) => {
    el.closest('label').hidden = !grade;
    el.disabled = !grade;
    el.required = grade && ['grading_company', 'grade'].includes(el.name);
  });
  f.querySelectorAll('[data-raw]').forEach((el) => {
    el.closest('label').hidden = grade;
    el.disabled = grade;
  });
  f.querySelector('.graded-fields').hidden = !grade;
  setCatalogCopyRequirements(f);
}
function details(rows, inventoryCents) {
  return `<dl class="facts">${rows.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v === undefined || v === null || v === '' ? '—' : v)}${inventoryCents !== undefined && k === 'Asking price' ? inventorySecondary(inventoryCents) : ''}</dd></div>`).join('')}</dl>`;
}
let copyNavigation = 0;
async function cardDetail(id, fetchHistory = true) {
  const seq = ++copyNavigation, originView = view;
  let c = findCard(id);
  const cm = liveCardmarket();
  if ((state.register && (fetchHistory || !c || (cm?.bindings_compact && c.cardmarket_binding === undefined))) ||
      (fetchHistory && c?.kind==='sealed' && !c.packaging)) {
    try { c = await lookupCopy(id); }
    catch(error) { if(seq===copyNavigation && view===originView) toast(error.message); return; }
    if(seq!==copyNavigation || view!==originView) return;
  }
  if (!c) {
    openDialog(
      'Card not found',
      `<div class="dialog-body"><p>No copy with this ID exists in this workspace.</p></div>`,
    );
    return;
  }
  activeCard = c.id;
  const stock = statusOf(c) === 'in_stock';
  const activity = mergeEvents(
    copyHistory.get(c.id)?.events || [],
    (state.events || []).filter((e) => e.card_id === c.id),
  );
  const reacquired=activity.find(e=>['receive','service.returned','grading.corrected'].includes(e.kind) && e.data?.previous_cert_record?.card_id===c.id);
  const recordedShare=consignmentShare(activity.find(e=>e.data?.consignment?.owner_bps!=null)?.data.consignment);
  const scope = 'card:' + c.id;
  const previousReview = !fetchHistory && dialog.open && dialog.dataset.context === scope
    ? dialog.querySelector('.artwork-review') : null;
  const binding = cm?.bindings_compact ? c.cardmarket_binding : cm?.bindings?.find((b) => b.card_id === c.id);
  const cardMeta = [
    c.product_sku || c.set_name,
    c.number ? `#${c.number}` : '',
    c.product_sku ? stockType(c) : graded(c) ? [c.grading_company, c.grade].join(' ') : c.condition,
  ]
    .filter(Boolean)
    .join(' · ');
  const locationRow = [stockLocationLabel(c), c.location];
  const priceRow = ['Asking price', money(c.price_cents)];
  const stockLookup = view === 'inventory';
  const lookupSummary = stockLookup
    ? '<div class="counter-copy-summary">' + details([priceRow, locationRow], c.price_cents) +
      resumeSaleButton() + '</div>'
    : '';
  openDialog(
    c.name,
    `<div class="dialog-body">${lookupSummary}<div class="copy-banner">${illustration(c, true)}<div><strong>${esc(cardMeta || 'Physical copy')}</strong><small class="mono">${esc(c.id)}</small></div>${copyStatusChip(c)}</div>${artworkReviewSlot(c)}${details(
      [
        ...(stockLookup ? [] : [locationRow]),
        ...serviceCustodyRows(c, activity),
        ...(c.service_listing_review ? [['Online availability','Paused pending review of the updated listings']] : []),
        ['Type', stockType(c)],
        ['Stock class',stockClassLabels[c.stock_class]||'Unclassified'],
        ...(c.stock_class==='consigned' && recordedShare?[['Sale proceeds',recordedShare]]:[]),
        ...(c.product_sku ? [['Store SKU', c.product_sku]] : [['Language', c.language], ['Finish', c.finish]]),
        ...(c.catalog_id ? [
          ['Catalog printing', c.catalog_id],
          ['Catalog source', c.catalog_source],
          ['Catalog revision', c.catalog_revision],
          ...(c.catalog_variant ? [['Print variant', c.catalog_variant]] : []),
        ] : []),
        ['Acquisition cost', money(c.cost_cents)],
        ...(stockLookup ? [] : [priceRow]),
        ['Pricing source', label(c.price_source || 'manual')],
        ['Price updated', dateFmt(c.priced_at, true)],
        ...(c.market_as_of && ['cardmarket','cardladder','cardmarket_listings'].includes(c.price_source) ? [['Market data as of', dateFmt(c.market_as_of, true)]] : []),
        ...(c.raw_factor_bps != null ? [['Market benchmark', c.raw_factor_bps / 100 + '%']] : []),
        [
          'Acquisition reference',
          c.reference || c.packaging?.lineage?.reference || activity.find((e) => e.kind === 'receive')?.data?.reference,
        ],
        ['Received', dateFmt(c.received_at, true)],
        ...(graded(c)
          ? [
              ['Grading company', c.grading_company], ['Grade', c.grade],
              ['Certificate number', c.cert_number],
              ['Card Ladder ID', c.cardladder_id],
            ]
          : c.product_sku ? [] : [['Cardmarket product ID', c.cardmarket_id]]),
      ],
    )}${c.packaging ? packagingHistory(c) : ''}${c.outdated_sticker ? '<p class="till-warning">'+esc(copyStickerNotice(c))+'</p>' : ''}<div class="detail-actions">${stock && c.packaging?.contents_sku && c.stock_class!=='consigned' ? btn('Open '+c.packaging.package_level,'package-review','box','secondary',`data-id="${esc(c.id)}"`) : ''}${stock ? btn('Record sale', 'sell', 'cash', 'primary') : ''}${pickupButton(c)}${gradingCorrectionAction(c)}${serviceActions(c)}${reacquired ? btn('Open later copy with this certificate','detail','cards','secondary',`data-id="${esc(reacquired.card_id)}"`) : ''}${c.hold_key?.startsWith('transfer:') ? btn('Open transfer manifest','transfer-detail','box','secondary',`data-transfer="${esc(c.hold_key.slice(9))}"`) : ''}${btn('Print label', 'print-one', 'print')}${c.stock_class==='consigned' && manager() ? btn('Owner & agreement','consign-terms','audit','secondary',`data-id="${esc(c.id)}"`):''}${stock && manager() && !c.stock_class ? btn('Classify copy','classify-stock','tag') : ''}${stock && manager() ? btn('Change price', 'price', 'tag') : ''}${stock && manager() && !c.product_sku ? btn('Pricing rule','pricing-rule','tag','secondary',`data-copy="${esc(c.id)}"`) : ''}${stock && manager() && !c.product_sku ? btn(c.catalog_id ? 'Change catalog printing' : 'Link catalog printing', 'link-catalog', 'cards') + btn('Link pricing source', 'map', 'chart') : ''}${c.catalog_id ? identityCheckButton(c) : ''}${!serviceIdOf(c) && canMatchMarketId(c) ? btn('Match Cardmarket product', 'catalog-market-candidate', 'search') : ''}${stock && manager() && !c.product_sku && cm && !binding ? btn('Link Cardmarket listing', 'bind', 'channels') : ''}${binding ? `<small>Cardmarket article ${esc(binding.article_id)}</small>` : ''}${stock ? btn('Move copy', 'move', 'location') + btn('Request write-off', 'writeoff', 'shield') : ''}</div><h3 class="detail-h">Custody history</h3>${eventRows(activity)}${copyHistory.get(c.id)?.before ? btn('Earlier copy history', 'more-copy', 'down', 'small-btn') : ''}</div>`,
    { size: 'large', kicker: 'Inventory record', inventoryClass: view === 'inventory' ? c.stock_class : null },
  );
  dialog.dataset.context = scope;
  const slot = dialog.querySelector('.artwork-review');
  if (slot && previousReview) slot.replaceWith(previousReview);
  else if (slot) startArtworkReview(slot, c.id);
  if (fetchHistory) loadCardHistory(c.id);
}
async function loadCardHistory(id, older = false) {
  const previous = copyHistory.get(id);
  try {
    const query = new URLSearchParams({ card_id: id });
    if (older && previous?.before) query.set('before', previous.before);
    const batch = await call('/api/events?' + query.toString());
    copyHistory.set(id, {
      events: older ? mergeEvents(previous.events, batch.events) : batch.events,
      before: batch.before,
    });
    if (dialog.open && dialog.dataset.context === 'card:' + id) {
      const pos = dialog.scrollTop;
      const focused = document.activeElement?.dataset?.act;
      cardDetail(id, false);
      dialog.scrollTop = pos;
      if (focused)
        dialog.querySelector('[data-act="' + CSS.escape(focused) + '"]')?.focus({ preventScroll: true });
    }
  } catch (e) {
    if (dialog.open && dialog.dataset.context === 'card:' + id) toast(e.message);
  }
}
function liveCardmarket() {
  return (
    !state.demo &&
    (state.integrations?.channels || []).find((ch) => ch.type === 'cardmarket' && ch.configured)
  );
}
async function cardForm(action) {
  const id=activeCard;
  let c = findCard(id);
  if (!c) return;
  const opt = { kicker: c.id, intro: c.name };
  if ((state.register && ['sell','move','writeoff'].includes(action)) || ['correct-grading','classify-stock','send-card-service','receive-card-service','approve-service-listings'].includes(action)) {
    if (!Number.isSafeInteger(c.scan_stock_event)) c=await lookupCopy(id);
    if (activeCard!==id || !dialog.open) return;
    if (!Number.isSafeInteger(c.scan_stock_event)) throw Error('Reopen this copy to review its custody record.');
    opt.attr=`data-reviewed-copy="${esc(id)}" data-stock-event="${c.scan_stock_event}"`;
  }
  if (['send-card-service','receive-card-service','approve-service-listings'].includes(action)) {
    showCardServiceForm(action,c,opt);
    return;
  }
  if (action === 'correct-grading') {
    return showGradingCorrection(c,opt);
  }
  if (action === 'classify-stock') {
    form('Classify this copy','classify-stock',stockClassField('',c.cost_cents===0)+consignmentFields({},['raw','graded'].includes(c.kind))+
      input('reason','Acquisition evidence and reason',{...required,wide:true,attrs:'maxlength="600"'}),
      'Record classification',opt);
    bindStockClass(dialog.querySelector('form[data-form="classify-stock"]'));
  }
  if (action === 'sell')
    form(
      'Record sale',
      'sell',
      input('amount_eur', 'Sale amount (€)', {
        ...eur,
        value: (c.price_cents / 100).toFixed(2),
        attrs: eur.attrs + (manager() ? '' : ' readonly'),
      }) +
        input('channel', 'Sales channel', {
          ...required,
          value: 'store',
          attrs: 'list="sale-channels"',
        }) +
        `<datalist id="sale-channels"><option value="store"><option value="mail"><option value="cardmarket">${(state.integrations?.channels || []).map((ch) => `<option value="${esc(ch.id)}">`).join('')}</datalist>` +
        input('reference', 'Sale line reference', {
          ...required,
          wide: true,
          placeholder: 'Unique receipt or marketplace order line',
        }) +
        shiftPaymentFields() +
        (manager()
          ? input('reason', 'Price override reason', {
              wide: true,
              hint: 'Required when the sale price differs from the asking price.',
            })
          : ''),
      'Record sale',
      { ...opt, intro: c.name + ' · All sales are final.' },
    );
  if (action === 'price')
    form(
      'Change asking price',
      'price',
      input('price_eur', 'New asking price (€)', {
        ...eur,
        wide: true,
        value: (c.price_cents / 100).toFixed(2),
      }),
      'Save price',
      opt,
    );
  if (action === 'writeoff')
    form(
      'Request write-off',
      'writeoff',
      input('reason', 'Reason', { ...required, wide: true, type: 'textarea' }),
      'Place copy on hold',
      { ...opt, intro: `${c.name} will be held for review by a different owner or manager.` },
    );
  if (action === 'move')
    form(
      'Move copy',
      'move',
      input('location', 'New physical location', { ...required, wide: true, placeholder: c.location }) +
        input('reason', 'Movement reason', { ...required, wide: true }),
      'Record movement',
      opt,
    );
  if (action === 'link-catalog') {
    form(
      'Link catalog printing', 'link-catalog',
      printingPicker(c) +
      (c.cardmarket_id || c.cardladder_id ? `<div class="catalog-mapping-note wide">Current pricing link: ${esc(c.cardmarket_id ? 'Cardmarket ' + c.cardmarket_id : 'Card Ladder ' + c.cardladder_id)}. Review this mapping before changing the catalog printing.</div>` : '') +
      input('reason', 'Reason for linking', { ...required, wide: true }) +
      '<label class="catalog-confirm wide"><input type="checkbox" name="confirmed" required> I checked the printing and language against this physical copy.</label>',
      'Save printing link', { size: 'large', kicker: c.id },
    );
    dialog.querySelector('button[type=submit]').disabled = true;
  }
  if (action === 'map')
    form(
      'Link pricing source',
      'map',
      input('provider_id', graded(c) ? 'Card Ladder reference ID' : 'Cardmarket product ID', {
        wide: true,
        value: (graded(c) ? c.cardladder_id : c.cardmarket_id) || '',
        hint: 'An empty value removes the mapping.',
      }) +
        (graded(c)
          ? ''
          : input('benchmark', 'Market benchmark (%)', {
              type: 'number',
              wide: true,
              value: c.raw_factor_bps == null ? '' : (c.raw_factor_bps / 100).toFixed(2),
              attrs: 'step="0.01" min="0.01" max="500"',
              hint: 'Leave blank for the English Near Mint policy. A percentage explicitly applies the market guide to this copy.',
            })) +
        input('reason', 'Reason', { ...required, wide: true }),
      'Save mapping',
      opt,
    );
  if (action === 'bind')
    form(
      'Link Cardmarket listing',
      'bind',
      input('article_id', 'Cardmarket seller article ID', {
        wide: true,
        ...required,
        attrs: 'inputmode="numeric" pattern="[0-9]+"',
      }),
      'Verify and link',
      {
        ...opt,
        intro: `Use the single-copy EUR listing for this exact card. Its product must match the linked product ID and its listing comment must include [${c.id}].`,
      },
    );
}
function countStart() {
  form(
    'Start stocktake',
    'start-count',
    input('location', 'Location', {
      ...required,
      wide: true,
      attrs: 'list="locations"',
      value: 'Main store',
    }) +
      `<datalist id="locations">${[...new Set(state.stock_summary?.locations || cards().map((c) => c.location))].map((v) => `<option value="${esc(v)}">`).join('')}</datalist>` +
      input('reference', 'Count reference', { wide: true }),
    'Open count',
    {
      intro:
        'Opening a count records which copies are expected at this location. Scan physical labels when you count the cards.',
    },
  );
}
const scannedId = (v) => {
  const s = String(v || '').trim();
  try {
    const url = new URL(s);
    return (url.searchParams.get('card') || '').trim().toUpperCase() || s.toUpperCase();
  } catch {
    return s.toUpperCase();
  }
};
function countDetail(id) {
  const t = (state.stocktakes || []).find((x) => String(x.id) === String(id));
  if (!t) return;
  if (t.status === 'open') {
    openCountScanning(t);
    return;
  }
  if (Object.hasOwn(t,'expected_ids_count')) {
    openCountResultPages(t);
    return;
  }
  const report = [
    ['missing_ids', 'Missing copies'],
    ['unexpected_ids', 'Unexpected copies'],
    ['changed_ids', 'Moved during count'],
    ['duplicate_ids', 'Repeated scans'],
  ];
  openDialog(
    'Stocktake results',
    `<div class="dialog-body">${details([
      ['Location', t.location],
      ['Count reference', t.reference || t.id],
      ['Expected at opening', t.expected_ids?.length || 0],
      ['Physically scanned', t.card_ids?.length || 0],
      ['Completed', dateFmt(t.completed_at, true)],
    ])}${report.map(([k, title]) => `<div class="report-group"><h3>${title}<span>${t[k]?.length || 0}</span></h3>${(t[k] || []).map((id) => `<div>${findCard(id) ? `<button type="button" class="record-link" data-detail="${esc(id)}">${esc(id)} · ${esc(findCard(id).name)}</button>` : esc(id)}</div>`).join('')}</div>`).join('')}</div><footer class="dialog-foot">${btn('Review discrepancies','count-cases','audit','secondary',`data-count-id="${esc(t.id)}"`)}${btn('Scan history','count-scan-history','audit','secondary',`data-count-id="${esc(t.id)}"`)}${btn('Done','close','','primary')}</footer>`,
    { kicker: t.id },
  );
}
function countDraftKey(id) {
  return `cc:count:${state.demo ? 'demo' : 'store'}:${state.user.id}:${id}`;
}
function requestDetail(id) {
  const r = (state.requests || []).find((x) => String(x.id) === String(id));
  if (!r) return;
  const info = details([
    ['Card', findCard(r.card_id)?.name || r.card_id],
    ['Copy ID', r.card_id],
    ...(r.transfer_id ? [['Transfer manifest', r.transfer_id]] : []),
    ['Requested by', r.requested_name],
    ['Reason', r.reason],
    ['Status', label(r.status)],
    ...(r.resolved_at
      ? [
          ['Reviewed by', r.resolved_name],
          ['Decision', r.resolution_reason],
          ['Reviewed', dateFmt(r.resolved_at, true)],
        ]
      : []),
  ]);
  if (r.status === 'pending' && manager() && r.requested_by !== state.user.id) {
    form(
      'Review write-off',
      'resolve',
      `<div class="wide">${info}</div>` +
        input('decision', 'Decision', {
          list: [
            ['', 'Select decision'],
            ['reject', r.transfer_id ? 'Reject and keep transfer hold' : 'Reject and release hold'],
            ['approve', 'Approve write-off'],
          ],
          required: true,
          wide: true,
        }) +
        input('reason', 'Review note', { wide: true, required: !!r.transfer_id }),
      'Record decision',
      { attr: `data-id="${esc(r.id)}"`, kicker: r.id },
    );
  } else
    openDialog(
      'Write-off request',
      `<div class="dialog-body">${info}${r.status === 'pending' ? '<p class="muted">A different owner or manager must review this request.</p>' : ''}</div>`,
      { kicker: r.id },
    );
}
async function eventDetail(id) {
  let e = allEvents().find((x) => String(x.id) === String(id));
  if (!e) return;
  if (e.abbreviated || e.data?.buy_in_quote?.sample_ref) {
    try { e = await call('/api/events/' + encodeURIComponent(id)); }
    catch(error) { toast(error.message); return; }
  }
  openDialog(
    eventTitle(e),
    `<div class="dialog-body">${details([
      ['Recorded at', dateFmt(e.created_at, true)],
      ['Staff member', e.actor_name],
      ['Copy ID', e.card_id],
      ...serviceEventRows(e),
      ['Record ID', e.id],
      ...(e.purchase_terms_private ? [['Expected supplier costs', 'Manager access']] : []),
      ...(e.data?.previous_cert_record ? [['Earlier copy with this grading certificate',e.data.previous_cert_record.card_id],
        ['Earlier disposition','#'+e.data.previous_cert_record.disposal_event+' · '+label(e.data.previous_cert_record.disposal_kind)]] : []),
    ])}${e.kind === 'receive' && e.data?.buy_in_quote ? '<h3 class="detail-h">Purchase comparison at receipt</h3>'+buyInView(e.purchase_comparison || e.data.buy_in_quote,true,e.purchase_offer) : ''}<h3 class="detail-h">Recorded details</h3><pre class="event-json">${esc(JSON.stringify(e.data || e.details || {}, null, 2))}</pre>${e.hash ? `<details class="hash"><summary>Audit fingerprint</summary><code>${esc(e.hash)}</code></details>` : ''}${manager() && /^(cm|cl|cm-list):[a-f0-9]{64}$/.test(e.data?.reference || '') ? btn('Pricing evidence', 'evidence', 'audit', 'secondary', `data-ref="${esc(e.data.reference)}"`) : ''}${e.card_id ? btn('Open card record', 'detail', 'cards', 'secondary', `data-id="${esc(e.card_id)}"`) : ''}</div>`,
    { kicker: 'Audit record' },
  );
}
function scan() {
  form(
    'Scan a label',
    'scan',
    input('id', 'Inventory ID or QR link', {
      ...required,
      wide: true,
      placeholder: 'Scan a label or enter TK-…',
      attrs: 'autocomplete="off" spellcheck="false" autofocus',
    }) +
      imageLabelField() +
      (cameraAvailable()
        ? `<div class="wide">${btn('Use camera', 'camera', 'scan')}<video id="camera" muted playsinline hidden></video></div>`
        : ''),
    'Open card',
    { intro: 'Use a handheld scanner, paste a QR link, or enter the ID printed on the label.' },
  );
}
function importPrices() {
  form(
    'Import market prices',
    'import',
    input('source', 'Pricing source', {
      list: [
        ['cardmarket', 'Cardmarket · Price Guide JSON'],
        ['cardladder', 'Card Ladder · authorized sales CSV'],
      ],
      wide: true,
      required: true,
    }) +
      input('file', 'Pricing file', {
        type: 'file',
        wide: true,
        required: true,
        attrs: 'accept=".csv,.json,text/csv,application/json"',
        hint: 'Upload the Cardmarket Price Guide or a normalized, licensed Card Ladder sales export.',
      }),
    'Import prices',
    {
      intro:
        'Eligible source matches update asking prices. Intake costs and completed sales keep their original amounts.',
    },
  );
}
function reconcile() {
  form(
    'Reconcile sales',
    'reconcile',
    input('day', 'Statement date', { type: 'date', value: shopDate(), ...required }) +
      input('day_basis', 'Day boundary', { list: [['shop', state.business_timezone], ['utc', 'UTC']] }) +
      input('references', 'Statement references', { wide:true, list: [
        ['receipt', 'Whole till receipts and online order lines'], ['line', 'Individual sale lines'],
      ] }) +
      input('file', 'Settlement CSV', {
        type: 'file',
        wide: true,
        ...required,
        attrs: 'accept=".csv,text/csv"',
        hint: 'Required columns: channel, reference, amount_eur. Include all channels for the selected day.',
      }),
    'Compare settlement',
  );
}
function report(title, data) {
  openDialog(
    title,
    `<div class="dialog-body">${data}</div><footer class="dialog-foot">${btn('Done', 'close', '', 'primary')}</footer>`,
  );
}
function teamAdd() {
  form(
    'Add staff member',
    'team',
    input('name', 'Staff name', {
      ...required,
      wide: true,
      attrs: 'autocomplete="off" maxlength="80"',
    }) +
      input('password', 'Temporary password', {
        type: 'password',
        ...required,
        wide: true,
        attrs: 'autocomplete="new-password" minlength="12" maxlength="256"',
        hint: 'Use at least 12 characters.',
      }) +
      input('role', 'Role', {
        list: [
          ['staff', 'Staff'],
          ['manager', 'Manager'],
          ['owner', 'Owner'],
        ],
        wide: true,
        required: true,
      }),
    'Create account',
    {
      intro:
        'Staff can receive, move, sell, and count cards. Managers can adjust prices, review write-offs, and reconcile sales. Owners also manage staff access.',
    },
  );
}
function openLabels(ids) {
  if (ids.length > 120) {
    toast('Select up to 120 copies per sheet.');
    return;
  }
  if (!ids.length) {
    toast('Select one or more copies in the register to print labels.');
    return;
  }
  window.open('/labels?ids=' + encodeURIComponent(ids.join(',')), '_blank', 'noopener');
}
function formError(f, msg) {
  const e = f.querySelector('.form-error');
  if (e) {
    e.textContent = msg;
    e.hidden = false;
  } else toast(msg);
}
function setView(v) {
  v = allowedView(v);
  view = v;
  menu = false;
  history.replaceState(null, '', location.pathname + '#' + v);
  render();
  if (!['shelf-tags', 'checkout', 'price-checker'].includes(v)) document.getElementById('main')?.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}
document.addEventListener('error', (event) => {
  if (event.target instanceof HTMLImageElement && event.target.classList.contains('card-image')) artworkLoadError(event.target);
}, true);
document.addEventListener('click', async (e) => {
  if (!e.target.closest) return;
  const nav = e.target.closest('[data-nav]');
  if (nav) {
    e.preventDefault();
    setView(nav.dataset.nav);
    if (nav.dataset.nav === 'inventory' && nav.closest('.counter-nav')) {
      const search = document.getElementById('search');
      search?.focus({preventScroll:true});
      search?.select();
    }
    return;
  }
  if (e.target.matches('input[type=checkbox]')) return;
  const detail = e.target.closest('[data-detail]'),
    count = e.target.closest('[data-count]'),
    request = e.target.closest('[data-request]'),
    record = e.target.closest('[data-event]'),
    sorter = e.target.closest('[data-sort]');
  if (detail) {
    cardDetail(detail.dataset.detail);
    return;
  }
  if (count) {
    countDetail(count.dataset.count);
    return;
  }
  if (request) {
    requestDetail(request.dataset.request);
    return;
  }
  if (record) {
    eventDetail(record.dataset.event);
    return;
  }
  if (sorter) {
    sort = sort === sorter.dataset.sort ? 'recent' : sorter.dataset.sort;
    page = 1;
    updateRegister();
    return;
  }
  const b = e.target.closest('[data-act]');
  if (!b) {
    const tr = e.target.closest('tr[data-card]');
    if (tr && !e.target.closest('td.check-cell')) cardDetail(tr.dataset.card);
    return;
  }
  const a = b.dataset.act;
  try {
    switch (a) {
      case 'resume-sale':
        dialog.close();
        setView('checkout');
        break;
      case 'shelf-cancel':
        cancelShelfScan();
        break;
      case 'day-report':
        dayReport();
        break;
      case 'shelf-refresh':
        await loadShelfTags(shelfSession());
        break;
      case 'password':
        form(
          'Change password',
          'password',
          input('current_password', 'Current password', {
            type: 'password',
            ...required,
            wide: true,
            attrs: 'autocomplete="current-password"',
          }) +
            input('new_password', 'New password', {
              type: 'password',
              ...required,
              wide: true,
              attrs: 'autocomplete="new-password" minlength="12" maxlength="256"',
              hint: 'Use at least 12 characters.',
            }),
          'Save password',
        );
        break;
      case 'recover-order':
        form(
          'Recover a Cardmarket order',
          'recover-order',
          input('order_id', 'Seller order ID', {
            ...required,
            wide: true,
            attrs: 'inputmode="numeric" pattern="[0-9]+"',
          }),
          'Recover order',
          { intro: 'Check the current seller order and its copies, payment and shipping status.' },
        );
        break;
      case 'resolve-conflict':
        form(
          'Resolve order exception',
          'resolve-conflict',
          input('resolution', 'Resolution and evidence', { ...required, type: 'textarea', wide: true }),
          'Record resolution',
          {
            attr: `data-id="${esc(b.dataset.id)}" data-review="${esc(b.dataset.review || '')}"`,
            intro:
              'Describe the correction and include the receipt, cancellation, or settlement reference.',
          },
        );
        break;
      case 'evidence': {
        const data = await call('/api/pricing/evidence/' + encodeURIComponent(b.dataset.ref));
        report(
          'Pricing evidence',
          `<pre class="event-json">${esc(JSON.stringify(data.details, null, 2))}</pre>`,
        );
        break;
      }
      case 'more-events': {
        const batch = await call('/api/events?compact=1&before=' + encodeURIComponent(auditCursorNow()));
        for (const e of batch.events) auditArchive.set(e.id, e);
        auditCursor = batch.before;
        render();
        break;
      }
      case 'more-copy':
        await loadCardHistory(activeCard, true);
        break;
      case 'price-checker-rates': {
        const rates = await call('/api/price-checker/settings');
        if (view !== 'price-checker' || !manager()) break;
        const percent = (name, caption, value) => input(name, caption, {
          required:true, type:'number', value:value/100, attrs:'min="0.01" max="100" step="0.01" inputmode="decimal"'
        });
        form('Shop offer rates', 'price-checker-rates',
          percent('cash', 'Cash or bank transfer (%)', rates.cash_bps) +
          percent('credit', 'Store credit (%)', rates.credit_bps), 'Save rates', {
            attr:`data-revision="${esc(rates.revision)}"`,
            intro:'Each offer is a percentage of the card’s market value. These rates apply to open and future deals.'
          });
        break;
      }
      case 'reload':
        boot();
        break;
      case 'menu':
        menu = !menu;
        render();
        break;
      case 'close':
        dialog.close();
        break;
      case 'logout':
        openDialog(
          'Sign out?',
          `<div class="dialog-body"><p>End the session for ${esc(state.user.name)} on this device.</p></div><footer class="dialog-foot">${btn('Cancel', 'close')}${btn('Sign out', 'confirm-logout', '', 'primary')}</footer>`,
        );
        break;
      case 'confirm-logout':
        await call('/api/logout', {});
        sessionStorage.removeItem('cc:last');
        location.assign('/store');
        break;
      case 'clear':
        q = '';
        kind = '';
        stockClassFilter='';
        status = '';
        place = '';
        page = 1;
        render();
        break;
      case 'prev':
        page = Math.max(1, page - 1);
        updateRegister();
        break;
      case 'next':
        page++;
        updateRegister();
        break;
      case 'print':
        openLabels([...selected]);
        break;
      case 'print-one':
        openLabels([activeCard]);
        break;
      case 'scan':
        scan();
        break;
      case 'camera':
        useCamera();
        break;
      case 'receive':
        receive();
        break;
      case 'catalog-check-identity':
        await checkCatalogIdentity(b);
        break;
      case 'catalog-market-candidate':
        await reviewCatalogMarketId(activeCard, 'tcgdex', b);
        break;
      case 'catalog-paid-candidate':
        await reviewCatalogMarketId(activeCard, 'tcggo', b);
        break;
      case 'catalog-search':
        await searchCatalog(b.form);
        break;
      case 'catalog-pick':
        chooseCatalogPrinting(b.form, Number(b.dataset.index));
        break;
      case 'catalog-clear':
        removeCatalogChoice(b.form);
        break;
      case 'card-service-board':
        cardServiceBoard();
        break;
      case 'correct-grading':
      case 'approve-service-listings':
      case 'send-card-service':
      case 'receive-card-service':
      case 'link-catalog':
      case 'sell':
      case 'price':
      case 'writeoff':
      case 'classify-stock':
      case 'move':
      case 'map':
      case 'bind':
        await cardForm(a);
        break;
      case 'consign-terms': {
        const id=b.dataset.id;
        const {terms}=await call('/api/consignments/terms?'+new URLSearchParams({card_id:id}));
        if (!dialog.open || dialog.dataset.context!=='card:'+id) break;
        if (!terms) throw Error('This copy has no consignment agreement.');
        report('Consignment agreement',details([['Copy',id],['Owner account',terms.consignor_ref],
          ['Agreement reference',terms.agreement_ref],...(terms.consignor_type?[['Consignor type',pretty(terms.consignor_type)]]:[]),
          ['Sale proceeds',consignmentShare(terms)],...(terms.appraised_market_cents!=null?[['Appraised market value per copy',money(terms.appraised_market_cents)]]:[])])+
          btn('Back to copy','detail','cards','secondary',`data-id="${esc(id)}"`));
        break;
      }
      case 'detail':
        cardDetail(b.dataset.id);
        break;
      case 'start-count':
        countStart();
        break;
      case 'import':
        importPrices();
        break;
      case 'reconcile':
        reconcile();
        break;
      case 'verify': {
        b.disabled = true;
        try {
          const result = await call('/api/audit/verify');
          report(
            'Audit verification',
            details([
              ['Verification', result.ok ? 'Passed' : 'Failed'],
              ['Events checked', result.events ?? result.count],
              ...(result.error ? [['Issue', result.error]] : []),
            ]),
          );
        } finally {
          b.disabled = false;
        }
        break;
      }
      case 'team':
        teamAdd();
        break;
      case 'disable-user': {
        const u = (state.team || []).find((user) => String(user.id) === b.dataset.id);
        if (!u) return;
        form('Disable staff access', 'disable', '', 'Disable account', {
          danger: true,
          attr: `data-id="${esc(u.id)}"`,
          intro: `End access for ${u.name}. Their recorded inventory activity remains in the audit trail.`,
        });
        break;
      }
    }
  } catch (err) {
    if (dialog.open) formError(dialog, err.message);
    else toast(err.message);
  }
});
document.addEventListener('input', (e) => {
  if (e.target.id === 'search') {
    q = e.target.value;
    page = 1;
    updateRegister();
  }
  if (e.target.name === 'card_ids' && e.target.form?.dataset.form === 'finish-count') {
    const f = e.target.form;
    const text = e.target.value;
    sessionStorage.setItem(countDraftKey(f.dataset.id), text);
    const n = text.trim() ? text.trim().split(/\s+/).length : 0;
    document.getElementById('count-summary').textContent = `${n} scan${n === 1 ? '' : 's'} entered`;
  }
});
document.addEventListener('change', (e) => {
  const el = e.target;
  if (el.id === 'kind') {
    kind = el.value;
    page = 1;
    updateRegister();
  }
  if (el.id === 'status' || el.id === 'place' || el.id==='stock-class-filter') {
    if (el.id === 'status') status = el.value;
    else if (el.id==='stock-class-filter') stockClassFilter=el.value;
    else place = el.value;
    page = 1;
    updateRegister();
    const sum = document.querySelector('.filter-pop summary');
    if (sum) sum.innerHTML = icon('filter', 15) + ' Filters' + (status || place || stockClassFilter ? ' •' : '');
  }
  if (el.dataset.select) {
    if (el.checked) selected.add(el.dataset.select);
    else selected.delete(el.dataset.select);
    updateRegister();
  }
  if (el.id === 'select-page') {
    registerPageRows().forEach((c) => (el.checked ? selected.add(c.id) : selected.delete(c.id)));
    updateRegister();
  }
  if (el.name === 'kind' && el.form?.dataset.form === 'receive') toggleKind();
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape')
    document.querySelectorAll('.filter-pop[open]').forEach((d) => (d.open = false));
});
window.addEventListener('hashchange', () => {
  if (state.user) setView(location.hash.slice(1));
});
function toCents(value) {
  const s = String(value).trim();
  if (!/^\d+([.,]\d{1,2})?$/.test(s)) throw Error('Enter a euro amount with up to two decimal places, such as 12.50 or 12,50.');
  const [whole, fraction = ''] = s.split(/[.,]/);
  const cents=Number(whole)*100+Number(fraction.padEnd(2,'0'));
  if (!Number.isSafeInteger(cents) || cents>999999999999) throw Error('The euro amount exceeds the supported range.');
  return cents;
}
function newActionToken() {
  const buffer = new Uint8Array(16);
  crypto.getRandomValues(buffer);
  return Array.from(buffer, (n) => n.toString(16).padStart(2, '0')).join('');
}
function tokenFor(id, payload) {
  const text = JSON.stringify(payload);
  const prior = attempts.get(id);
  if (prior && prior.text === text) return prior.token;
  const token = newActionToken();
  attempts.set(id, { token, text });
  return token;
}
async function fileText(file) {
  if (!file || !file.size) throw Error('Choose a non-empty file.');
  if (file.size > 32 * 1024 * 1024) throw Error('The import file exceeds 32 MiB.');
  return file.text();
}
document.addEventListener('submit', async (e) => {
  const f = e.target;
  if (!f.dataset.form) return;
  e.preventDefault();
  if (f.dataset.busy) return;
  f.dataset.busy = '1';
  const submit = f.querySelector('button[type=submit],.auth-submit');
  if (submit) submit.disabled = true;
  const err = f.querySelector('.form-error');
  if (err) err.hidden = true;
  const id = f.dataset.form,
    formData = new FormData(f),
    p = Object.fromEntries(formData);
  let path = '',
    payload = {},
    message = '',
    after = null;
  const action = (name, data) => {
    path = '/api/actions/' + name;
    payload = f.dataset.stockEvent ? {...data,card_id:f.dataset.reviewedCopy,expected_stock_event:Number(f.dataset.stockEvent)} : data;
  };
  try {
    if (id === 'shelf-scan') {
      await submitShelfScan(f, p.code);
      return;
    }
    if (id === 'password') {
      session = await call('/api/password', p);
      if (dialog.open) dialog.close();
      toast('Password updated.');
      await boot();
      return;
    }
    if (id === 'auth') {
      session = await call(session.needs_setup ? '/api/setup' : '/api/login', p);
      await boot();
      return;
    }
    if (id === 'scan') {
      await cardDetail(shelfCardId(p.id));
      return;
    }
    if (id === 'approve-service-listings') {
      action('approve_service_listings',{service_id:f.dataset.serviceId,reference:p.reference});
      message='Listing review recorded. Online availability can resume.';
      after=()=>cardDetail(f.dataset.reviewedCopy);
    }
    if (id === 'send-card-service' || id === 'receive-card-service') {
      const send = id === 'send-card-service';
      action(send ? 'send_card_service' : 'receive_card_service', send ? p : serviceReturnPayload(p,f.dataset.serviceId));
      message = send ? 'Card sent. Its handoff is in the custody history.' : 'Card returned to stock with its new details and asking price.';
      after = () => cardDetail(f.dataset.reviewedCopy);
    }
    if (id === 'correct-grading') {
      action('correct_grading',p);
      message='Grading correction recorded.';
      after=()=>cardDetail(f.dataset.reviewedCopy);
    }
    if (id === 'classify-stock') {
      const {owner_percent,appraised_market_eur,...fields}=p;
      action('classify_stock',{...fields,...lotClassInput(f)});
      message='Stock classification recorded.';
      after=()=>cardDetail(f.dataset.reviewedCopy);
    }
    if (id === 'receive') {
      const { cost_eur, price_eur, owner_percent, appraised_market_eur, ...fields } = p;
      const printing = catalogState(f).chosen;
      if (printing) {
        fields.catalog_id = printing.id;
        fields.language = printing.language;
      }
      const quote = await buyInReceipt(f);
      action('receive', { ...fields, ...lotClassInput(f), ...quote, cost_cents: toCents(cost_eur), price_cents: toCents(price_eur) });
      message = 'Card received and recorded.';
      after = (r) => {
        const cid = r.card_id || r.card?.id || r.id;
        if (cid) cardDetail(cid);
      };
    }
    if (id === 'sell') {
      action('sell', {
        card_id: activeCard,
        ...shiftPaymentPayload(p),
        amount_cents: toCents(p.amount_eur),
        channel: p.channel,
        reference: p.reference,
        reason: p.reason || '',
      });
      message = 'Sale recorded.';
    }
    if (id === 'price') {
      action('price', { card_id: activeCard, price_cents: toCents(p.price_eur), source: 'manual' });
      message = 'Asking price updated.';
    }
    if (id === 'move') {
      action('move', { card_id: activeCard, ...p });
      message = 'Movement recorded.';
    }
    if (id === 'catalog-market-review') {
      if (!p.confirmed) throw Error('Check the candidate against the physical copy.');
      action('accept_catalog_mapping', { card_id: f.dataset.card, review_id: p.review_id, reason: p.reason });
      message = 'Reviewed Cardmarket pricing ID linked.';
    }
    if (id === 'link-catalog') {
      const printing = catalogState(f).chosen;
      if (!printing || !p.confirmed) throw Error('Choose and check the catalog printing first.');
      action('link_catalog', { card_id: activeCard, catalog_id: printing.id, reason: p.reason });
      message = 'Catalog printing linked.';
    }
    if (id === 'map') {
      const { benchmark, ...mapping } = p;
      action('map_price_source', {
        card_id: activeCard,
        ...mapping,
        ...(benchmark === undefined
          ? {}
          : { raw_factor_bps: benchmark === '' ? null : toCents(benchmark) }),
      });
      message = 'Pricing source updated.';
    }
    if (id === 'bind') {
      path = '/api/cardmarket/bind';
      payload = { card_id: activeCard, ...p };
      message = 'Listing linked.';
    }
    if (id === 'recover-order') {
      path = '/api/cardmarket/order';
      payload = p;
      after = (r) =>
        report(
          'Order recovery',
          details([
            ['Order ID', p.order_id],
            ...(r.status === 'awaiting_payment' ? [['Payment', 'Awaiting Cardmarket payment']] : []),
            ['Recorded lines', r.recorded ?? 0],
            ['Conflicts', r.conflicts ?? 0],
            ['Other lines', r.unmanaged ?? 0],
          ]),
        );
    }
    if (id === 'resolve-conflict') {
      path = '/api/channel-conflicts/resolve';
      payload = { fingerprint: f.dataset.id, resolution: p.resolution,
        ...(f.dataset.review ? {review_event: Number(f.dataset.review)} : {}) };
      message = 'Exception resolution recorded.';
    }
    if (id === 'writeoff') {
      action('request_writeoff', { card_id: activeCard, ...p });
      message = 'Write-off submitted for independent review.';
    }
    if (id === 'resolve') {
      action('resolve_writeoff', {
        request_id: f.dataset.id,
        approve: p.decision === 'approve',
        reason: p.reason || '',
      });
      message = 'Review decision recorded.';
    }
    if (id === 'start-count') {
      action('start_stocktake', {...p,compact_result:true});
      message = 'Stocktake opened.';
      after = (r) => {
        const sid = r.stocktake_id || r.stocktake?.id || r.id;
        if (sid) countDetail(sid);
      };
    }
    if (id === 'finish-count') {
      action('finish_stocktake', {
        stocktake_id: f.dataset.id,
        compact_result: true,
        card_ids: p.card_ids.trim() ? p.card_ids.trim().split(/\s+/).map(scannedId) : [],
      });
      message = 'Stocktake completed.';
      after = () => {
        sessionStorage.removeItem(countDraftKey(f.dataset.id));
        countDetail(f.dataset.id);
      };
    }
    if (id === 'import') {
      path = '/api/prices/import';
      payload = { source: p.source, content: await fileText(p.file) };
      after = (r) =>
        report(
          'Pricing import',
          details([
            ['Source', label(p.source)],
            ['Matched', r.matched],
            ['Prices updated', r.updated],
            ['Skipped', r.skipped],
            ['As of', r.as_of ? dateFmt(r.as_of) : '—'],
          ]),
        );
    }
    if (id === 'reconcile') {
      path = '/api/reconcile';
      payload = { day: p.day, day_basis: p.day_basis, references: p.references, content: await fileText(p.file) };
      after = (r) =>
        report(
          'Settlement comparison',
          details([
            ['Statement day', p.day + ' · ' + (r.timezone || 'UTC')],
            ['Matched lines', r.matched],
            ['Differences', r.differences?.length || 0],
          ]) +
            (r.differences?.length
              ? `<div class="report-group"><h3>Differences</h3>${r.differences.map((it) => `<div class="difference"><strong>${esc(it.channel)} · ${esc(it.reference)}</strong><span>Ledger ${it.expected_cents == null ? 'missing entry' : money(it.expected_cents)} / Settlement ${it.settled_cents == null ? 'missing line' : money(it.settled_cents)}</span></div>`).join('')}</div>`
              : ''),
        );
    }
    if (id === 'team') {
      path = '/api/team';
      payload = p;
      message = 'Staff account created.';
    }
    if (id === 'price-checker-rates') {
      const rates = {cash_bps:Math.round(Number(p.cash)*100), credit_bps:Math.round(Number(p.credit)*100),
        revision:Number(f.dataset.revision)};
      const saved = await call('/api/actions/set_buy_in_rates', rates, tokenFor('set_buy_in_rates',rates));
      attempts.delete('set_buy_in_rates');
      dialog.close();
      document.dispatchEvent(new CustomEvent('price-checker-rates-changed', {detail:saved.settings}));
      toast('Shop offer rates saved.');
      return;
    }
    if (id === 'disable') {
      path = `/api/team/${encodeURIComponent(f.dataset.id)}/disable`;
      payload = {};
      message = 'Staff access disabled.';
    }
    if (!path) return;
    const result = await call(path, payload, tokenFor(path, payload));
    await refresh();
    attempts.delete(path);
    dialog.close();
    render();
    if (message) toast(message);
    if (after) after(result);
    else if (['price', 'move', 'sell', 'writeoff', 'map', 'bind', 'link-catalog', 'catalog-market-review'].includes(id))
      cardDetail(activeCard);
  } catch (error) {
    formError(f, error.message);
    if (id === 'shelf-scan' && f.isConnected) {
      f.elements.code.focus();
      f.elements.code.select();
    }
  } finally {
    delete f.dataset.busy;
    if (submit) submit.disabled = false;
  }
});
dialog.addEventListener('click', (e) => {
  if (e.target === dialog) {
    const r = dialog.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)
      dialog.close();
  }
});
let connection = 'current', pulseBusy = false;
function connectionText() {
  return connection === 'offline' ? 'Server unavailable' : connection === 'changed' ? 'Stock changed' : '';
}
function connectionState(status) {
  connection = status;
  const indicator = document.getElementById('connection-message');
  if (indicator) indicator.textContent = connectionText();
}
async function storePulse() {
  if (pulseBusy || !state.user || document.hidden || ['feedback','price-checker','founder-tickets'].includes(view) || document.querySelector('.feedback-compose[open]')) return;
  pulseBusy=true;
  try {
    const pulse = await call('/api/pulse');
    if (!state.user || state.user.id!==pulse.user_id) return;
    const changed = pulse.event_id !== (state.events?.[0]?.id || 0);
    connectionState(changed ? 'changed' : 'current');
    const editing = dialog.open || menu || document.activeElement?.matches('input,select,textarea') ||
      document.querySelector('details[open]');
    if (!editing && (changed || ['channels','stocktakes','shifts','fulfillment','products'].includes(view))) {
      await refresh();
      if (!dialog.open && !document.activeElement?.matches('input,select,textarea')) render();
    }
  } catch(error) {
    if (error.status!==401 && state.user) connectionState('offline');
  } finally { pulseBusy=false; }
}
setInterval(storePulse,30000);
window.addEventListener('online',storePulse);
window.addEventListener('offline',()=>connectionState('offline'));
document.addEventListener('visibilitychange',()=>{if(!document.hidden)storePulse();});
boot();
