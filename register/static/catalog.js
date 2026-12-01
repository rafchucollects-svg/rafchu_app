/* The picker shares the copy's identity fields with manual intake. */
const printingFields = ['name', 'set_name', 'number', 'language'];
const catalogSearches = new WeakMap();
const catalogLanguages = [
  'English', 'Japanese', 'French', 'German', 'Italian', 'Spanish', 'Portuguese', 'Korean',
  'Chinese (Simplified)', 'Chinese (Traditional)', 'Chinese', 'Dutch', 'Other',
];

function printingPicker(card = {}) {
  const language = card.language || 'English';
  return `<section class="catalog-picker wide" aria-label="Printing lookup">
    <div class="catalog-heading">${icon('cards', 19)}<h3>Card printing</h3></div>
    <div class="catalog-fields">
      ${input('name', 'Card name', { ...required, value: card.name || '', placeholder: 'e.g. Umbreon VMAX', attrs: 'maxlength="200"' })}
      ${input('language', 'Printed language', { list: [...new Set([...(state.catalog_languages || []), ...catalogLanguages, language])], value: language })}
      ${input('set_name', 'Set name', { value: card.set_name || '', placeholder: 'e.g. Evolving Skies', attrs: 'maxlength="200"' })}
      ${input('number', 'Collector number', { value: card.number || '', placeholder: 'e.g. 215/203', attrs: 'maxlength="200"' })}
    </div>
    <div class="catalog-controls">${btn('Find printing', 'catalog-search', 'search', 'small-btn')}
      <span class="catalog-status" role="status">Search by name. Add a set or number to narrow the results.</span>
    </div>
    <div class="catalog-results" hidden></div>
    <div class="catalog-choice" hidden></div>
  </section>`;
}

function catalogState(f) {
  if (!catalogSearches.has(f)) catalogSearches.set(f, { revision: 0, results: [], chosen: null });
  return catalogSearches.get(f);
}

function catalogSummary(item) {
  return [
    item.set_name,
    item.number && '#' + item.number + (item.official_count && !String(item.number).includes('/') ? '/' + item.official_count : ''),
    item.language,
    item.variant,
    item.rarity,
    item.artist,
  ].filter(Boolean).join(' · ');
}

function printingArtLink(item) {
  const url = artworkUrl(item.image_url);
  return url ? `<a class="catalog-art" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Reference image ↗</a>` : '';
}

function canMatchMarketId(card) {
  return Boolean(manager() && statusOf(card) === 'in_stock' && card.catalog_id && !card.cardmarket_id && !graded(card));
}

function paidLookupAvailable(card) {
  return canMatchMarketId(card) && state.catalog_tcggo_variants && !state.demo && card.language === 'English';
}

function identityCheckButton(item) {
  if (!manager() || state.demo || !state.catalog_tcggo_configured || item.language !== 'English') return '';
  return btn('Check identity with TCGGO', 'catalog-check-identity', 'search', 'small-btn');
}

async function checkCatalogIdentity(button) {
  const f = button.form;
  const item = f ? catalogState(f).chosen : findCard(activeCard);
  if (!item) return;
  let status;
  if (f) {
    status = f.querySelector('.catalog-identity-status');
  } else {
    openDialog('TCGGO identity check',
      `<div class="dialog-body"><p role="status"></p></div><footer class="dialog-foot">${btn('Back to copy', 'detail', '', 'secondary', `data-id="${esc(item.id)}"`)}</footer>`);
    status = dialog.querySelector('[role="status"]');
  }
  button.disabled = true;
  status.textContent = 'Checking the card name, set, collector number and language…';
  try {
    const result = await call('/api/catalog/tcggo-identity', { catalog_id: f ? item.id : item.catalog_id });
    const hit = result.identity;
    status.textContent = hit
      ? `Matched ${hit.name} · ${hit.set_name} · #${hit.number} · ${hit.language} · TCGGO #${hit.source_id}. Check the finish on the physical card.`
      : 'TCGGO returned no exact match for this catalog printing.';
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

async function reviewCatalogMarketId(cardId, source, button) {
  const c = findCard(cardId);
  if (!c || !canMatchMarketId(c) || (source === 'tcggo' && !paidLookupAvailable(c))) return;
  const context = dialog.dataset.context;
  button.disabled = true;
  try {
    const reply = await call('/api/catalog/cardmarket-candidate', { card_id: c.id, source });
    if (!dialog.open || dialog.dataset.context !== context || activeCard !== c.id) return;
    const candidates = reply.candidates || [];
    const fallback = source === 'tcgdex' && paidLookupAvailable(c)
      ? btn('Search with TCGGO (paid)', 'catalog-paid-candidate', 'search', 'small-btn') : '';
    const name = source === 'tcggo' ? 'TCGGO' : 'TCGdex';
    if (!candidates.length) {
      openDialog('No Cardmarket match', `<div class="dialog-body"><p>${esc(reply.message || ('No product candidate found for ' + c.name + ' in ' + name + '.'))}</p></div><footer class="dialog-foot">${fallback}${btn('Back to copy', 'detail', '', 'secondary', `data-id="${esc(c.id)}"`)}</footer>`);
    } else {
      const options = candidates.map(item =>
        `<label class="market-candidate"><input type="radio" name="review_id" value="${esc(item.review_id)}" required>
          <span><strong>${esc(item.label || item.name || 'Catalog product')}</strong><small>${esc([item.name, item.set_name, item.number && '#' + item.number, item.language, item.finish].filter(Boolean).join(' · '))}</small>
          <small>Cardmarket #${esc(item.cardmarket_id)} · ${esc(item.source || name)}${item.source_id ? ' · ' + esc(item.source_id) : ''}</small>
          ${item.evidence?.finish_evidence ? '<small>' + esc(item.evidence.finish_evidence) + '</small>' : ''}</span></label>`).join('');
      form('Match Cardmarket product', 'catalog-market-review',
        `<div class="wide">${details([['Inventory copy', c.id], ['Confirmed printing', [c.name, c.set_name, c.number, c.language].filter(Boolean).join(' · ')], ['Recorded finish', c.finish]])}</div>
        <fieldset class="market-candidates wide"><legend>Choose the product that matches this copy’s edition and finish</legend>${options}</fieldset>` +
        input('reason', 'Reason for accepting', { ...required, wide: true }) +
        '<label class="catalog-confirm wide"><input type="checkbox" name="confirmed" required> I verified the edition and finish on the physical copy.</label>' +
        (fallback ? `<div class="wide">${fallback}</div>` : ''),
        'Accept pricing ID', { size: 'large', kicker: name + ' catalog lookup', attr: `data-card="${esc(c.id)}"` });
    }
    dialog.dataset.context = 'catalog-match:' + c.id;
  } finally {
    button.disabled = false;
  }
}

function clearCatalogResults(f) {
  const search = catalogState(f);
  search.revision++;
  search.results = [];
  const node = f.querySelector('.catalog-results');
  node.replaceChildren();
  node.hidden = true;
}

async function searchCatalog(f) {
  clearCatalogResults(f);
  const search = catalogState(f);
  const revision = search.revision;
  const status = f.querySelector('.catalog-status');
  const field = (key) => f.elements.namedItem(key).value.trim();
  const q = field('name');
  if (!q && !field('number') && !field('set_name')) {
    status.textContent = 'Enter a card name, set or collector number.';
    f.elements.namedItem('name').focus();
    return;
  }
  const supported = state.catalog_languages;
  if (Array.isArray(supported) && !supported.includes(field('language'))) {
    status.textContent = supported.length ? 'Catalog lookup is unavailable for this language. You can enter the copy manually.' : 'The catalog has no installed languages. Manual intake is available.';
    if (f.dataset.form !== 'receive') status.textContent = 'Catalog lookup is unavailable for this language.';
    return;
  }
  const params = new URLSearchParams({ q, language: field('language'), number: field('number'), set: field('set_name') });
  status.textContent = 'Searching the card catalog…';
  const current = () => f.isConnected && dialog.open && search.revision === revision;
  try {
    const reply = await call('/api/catalog/search?' + params);
    if (!current()) return;
    const items = reply.items || [];
    search.results = items;
    if (!items.length) {
      status.textContent = reply.message || (f.dataset.form === 'receive'
        ? 'No matching printings. Refine the search or receive this copy manually.'
        : 'No matching printings. Check the printed language, name, set and number.');
      return;
    }
    status.textContent = reply.more
      ? 'More results are available. Refine the set or number to narrow the list.'
      : `${items.length} matching printing${items.length === 1 ? '' : 's'}. Check the physical card before choosing.`;
    const node = f.querySelector('.catalog-results');
    node.innerHTML = items.map((item, i) =>
      `<button type="button" class="catalog-result" data-act="catalog-pick" data-index="${i}">
        ${illustration(item)}<span class="catalog-result-text"><strong>${esc(item.name)}</strong><small>${esc(catalogSummary(item))}</small>
        <small class="catalog-source">${esc(item.source)} · ${esc(item.id)}</small></span>
        <span class="catalog-choose">Choose ${icon('chevron', 13)}</span></button>`).join('');
    node.hidden = false;
  } catch (error) {
    if (current()) status.textContent = error.message + (f.dataset.form === 'receive' ? ' Manual intake is available.' : '');
  }
}

function setCatalogCopyRequirements(f) {
  if (f.dataset.form !== 'receive') return;
  const requireInspection = Boolean(catalogState(f).chosen && f.elements.kind.value === 'raw');
  for (const name of ['finish', 'condition']) {
    const el = f.elements.namedItem(name);
    el.required = requireInspection;
    const caption = el.closest('label').querySelector('span');
    const mark = caption.querySelector('b');
    if (requireInspection && !mark) caption.insertAdjacentHTML('beforeend', ' <b aria-hidden="true">*</b>');
    if (!requireInspection && mark) mark.remove();
  }
}

function chooseCatalogPrinting(f, index) {
  const search = catalogState(f);
  const item = search.results[index];
  if (!item) return;
  const fields = [...printingFields];
  if (f.dataset.form === 'receive') fields.push('cardmarket_id');
  search.original = Object.fromEntries(fields.map((key) => [key, f.elements.namedItem(key).value]));
  search.chosen = item;
  clearCatalogResults(f);
  for (const key of fields) {
    const el = f.elements.namedItem(key);
    const value = key === 'cardmarket_id' ? '' : String(item[key] || '');
    if (el instanceof HTMLSelectElement) {
      if (![...el.options].some((opt) => opt.value === value)) el.add(new Option(value, value));
      el.disabled = true;
    } else {
      el.readOnly = true;
    }
    el.value = value;
  }
  if (f.dataset.form === 'receive') {
    const hint = f.elements.namedItem('cardmarket_id').closest('label').querySelector('small');
    search.priceHint = hint.textContent;
    search.manualDefaults = {};
    for (const name of ['finish', 'condition']) {
      const el = f.elements.namedItem(name);
      if (!el.dataset.inspected) {
        search.manualDefaults[name] = el.value;
        el.value = '';
      }
    }
    setCatalogCopyRequirements(f);
    hint.textContent = 'A manager can match the physical edition to a pricing product after intake.';
  }
  f.querySelector('.catalog-controls').hidden = true;
  const selected = f.querySelector('.catalog-choice');
  const check = identityCheckButton(item);
  selected.innerHTML = `${illustration(item)}<div class="catalog-result-text"><strong>Selected printing</strong><small>${esc(catalogSummary(item))}</small><small>${esc(item.source)} · ${esc(item.id)}</small>${printingArtLink(item)}${check ? `<div class="catalog-identity">${check}<small role="status" class="catalog-identity-status"></small></div>` : ''}</div>${btn('Change printing', 'catalog-clear', '', 'small-btn')}`;
  selected.hidden = false;
  selected.querySelector('[data-act="catalog-clear"]').focus({ preventScroll: true });
  if (f.dataset.form === 'link-catalog') f.querySelector('button[type=submit]').disabled = false;
  f.dispatchEvent?.(new Event('printingchange'));
}

function removeCatalogChoice(f) {
  const search = catalogState(f);
  for (const [key, value] of Object.entries(search.original || {})) {
    const el = f.elements.namedItem(key);
    el.value = value;
    if (el instanceof HTMLSelectElement) el.disabled = false;
    else el.readOnly = false;
  }
  if (search.priceHint) {
    f.elements.namedItem('cardmarket_id').closest('label').querySelector('small').textContent = search.priceHint;
  }
  search.chosen = null;
  for (const [name, value] of Object.entries(search.manualDefaults || {})) {
    const el = f.elements.namedItem(name);
    if (!el.dataset.inspected) el.value = value;
  }
  setCatalogCopyRequirements(f);
  const chooser = f.querySelector('.catalog-choice');
  chooser.replaceChildren();
  chooser.hidden = true;
  f.querySelector('.catalog-controls').hidden = false;
  f.querySelector('.catalog-status').textContent = 'Search again to choose another printing.';
  if (f.dataset.form === 'link-catalog') {
    f.querySelector('button[type=submit]').disabled = true;
    f.elements.namedItem('confirmed').checked = false;
  }
  f.elements.namedItem('name').focus();
  f.dispatchEvent?.(new Event('printingchange'));
}

document.addEventListener('change', (e) => {
  if (e.target.form?.dataset.form === 'receive' && ['finish', 'condition'].includes(e.target.name))
    e.target.dataset.inspected = '1';
});
document.addEventListener('input', (e) => {
  const f = e.target.form;
  if (!e.target.closest('.catalog-fields') || !f) return;
  clearCatalogResults(f);
  f.querySelector('.catalog-status').textContent = 'Search the catalog to see matching printings.';
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && e.target.matches('.catalog-fields input') && !e.isComposing) {
    e.preventDefault();
    if (!catalogState(e.target.form).chosen) searchCatalog(e.target.form);
  }
});
