'use strict';

(() => {
  const byId = id => document.getElementById(id);
  const form = byId('offer-form'), search = byId('find-card'), manual = byId('manual-card');
  const cards = byId('cards'), matches = byId('matches'), submit = byId('send');
  const storageKey = 'rafchu-register:pending-customer-offer';
  const gradeNames = {MT:'Mint', NM:'Near Mint', EX:'Excellent', GD:'Good', LP:'Light Played', PL:'Played', PO:'Poor'};
  const finishNames = {Normal:'Normal (non-holo)'};
  let options, pending, busy = false, version = 0, timer;
  const printings = new Map();

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  async function request(url, init) {
    const response = await fetch(url, {credentials:'same-origin', ...init});
    const data = await response.json();
    if (!response.ok) {
      const error = Error(data.error || 'The shop could not complete this request.');
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function printingInfo(card) {
    const number = card.number && '#' + card.number + (card.official_count && !String(card.number).includes('/') ? '/' + card.official_count : '');
    return [card.set_name, number, card.language].filter(Boolean).join(' · ');
  }

  function fillSelect(node, values, labels = {}) {
    node.replaceChildren(...values.map(value => new Option(labels[value] || value, value)));
  }

  function setPendingState() {
    const locked = Boolean(pending || busy);
    for (const control of document.querySelectorAll('#intake input,#intake select,#intake button')) {
      control.disabled = locked && control !== submit;
    }
    submit.disabled = busy;
    submit.textContent = busy ? 'Submitting…' : pending ? 'Retrieve my offer reference' : 'Request an offer';
    if (locked) clearSearch();
  }

  function clearSearch() {
    ++version;
    clearTimeout(timer);
    matches.replaceChildren();
    matches.hidden = true;
    byId('search-status').textContent = '';
  }

  async function searchCards() {
    clearSearch();
    const query = search.elements.query.value.trim();
    if (busy || pending || !query) return;
    const current = version;
    byId('search-status').textContent = 'Looking for matching printings…';
    try {
      const params = new URLSearchParams({q:query, language:search.elements.language.value});
      const result = await request('/api/customer-offers/catalog?' + params);
      if (current !== version) return;
      const rows = result.items.map(item => {
        const row = element('li'), button = element('button'), label = element('span');
        button.type = 'button';
        label.append(element('b', item.name), element('small', printingInfo(item)));
        button.append(label, element('span', 'Add', 'add'));
        button.setAttribute('aria-label', 'Add ' + item.name + ', ' + printingInfo(item));
        button.addEventListener('click', () => { if (addCard(item)) search.elements.query.value = ''; });
        row.append(button);
        return row;
      });
      matches.replaceChildren(...rows);
      matches.hidden = !rows.length;
      byId('search-status').textContent = !rows.length ? 'No matching printing. Try another search or enter the printing manually.' :
        result.more ? 'Showing the first ' + rows.length + ' matches. Add the set or number to narrow your search.' :
        rows.length + (rows.length === 1 ? ' matching printing.' : ' matching printings.');
    } catch (error) {
      if (current === version) byId('search-status').textContent = 'The catalog lookup failed. Try again or enter the printing manually.';
    }
  }

  function updateCount() {
    const total = [...cards.querySelectorAll('[name=quantity]')].reduce((count, field) => count + (Number(field.value) || 0), 0);
    byId('count').textContent = total + (total === 1 ? ' card' : ' cards');
    byId('empty-list').hidden = Boolean(cards.children.length);
  }

  function addCard(item, restored = null) {
    if (cards.children.length >= 50) {
      byId('form-error').textContent = 'One offer can include up to 50 card entries. Use quantity for identical copies.';
      return false;
    }
    const row = element('li', undefined, 'card'), title = element('div'), head = element('div', undefined, 'card-head');
    title.append(element('h4', item.name), element('p', printingInfo(item), 'printing'));
    const remove = element('button', 'Remove', 'remove');
    remove.type = 'button';
    remove.setAttribute('aria-label', 'Remove ' + item.name);
    remove.addEventListener('click', () => {
      printings.delete(row);
      row.remove();
      updateCount();
      search.elements.query.focus();
    });
    head.append(title, remove);
    const fields = element('div', undefined, 'line-fields');
    const field = (caption, name, node) => {
      const label = element('label', caption);
      node.name = name;
      node.setAttribute('aria-label', caption);
      node.setAttribute('form', 'offer-form');
      node.required = name !== 'variant';
      label.append(node);
      fields.append(label);
      return node;
    };
    const condition = field('Reported condition', 'condition', element('select'));
    fillSelect(condition, ['', ...options.conditions], {'':'Choose condition', ...gradeNames});
    const finish = field('Finish', 'finish', element('select'));
    fillSelect(finish, ['', ...options.finishes], {'':'Choose finish', ...finishNames});
    const qty = field('Quantity', 'quantity', element('input'));
    Object.assign(qty, {type:'number', inputMode:'numeric', min:'1', max:'5000', step:'1', value:'1'});
    qty.addEventListener('input', updateCount);
    const variant = field('Edition or stamp (optional)', 'variant', element('input'));
    variant.maxLength = 160;
    variant.placeholder = 'e.g. 1st Edition';
    variant.parentElement.className = 'edition';
    for (const node of [condition, finish, qty, variant]) if (restored) node.value = restored[node.name] ?? '';
    row.append(head, fields);
    cards.append(row);
    printings.set(row, item);
    updateCount();
    clearSearch();
    byId('form-error').textContent = '';
    if (!restored) condition.focus();
    return true;
  }

  function payload() {
    if (!cards.children.length) throw Error('Add at least one card to request an offer.');
    let copies = 0;
    const lines = [...cards.children].map(row => {
      const item = printings.get(row), val = name => row.querySelector('[name='+name+']').value.trim();
      const identity = item.id ? {catalog_id:item.id} : {name:item.name,set_name:item.set_name,number:item.number,language:item.language};
      const quantity = Number(val('quantity'));
      copies += quantity;
      return {...identity, condition:val('condition'), finish:val('finish'), quantity, variant:val('variant')};
    });
    if (copies > 5000) throw Error('One offer can include up to 5,000 copies.');
    return {name:form.elements.namedItem('name').value.trim(), email:form.elements.email.value.trim(), method:form.elements.method.value, lines};
  }

  function restoreAttempt() {
    try { pending = JSON.parse(sessionStorage.getItem(storageKey)); } catch { return; }
    if (!pending?.key || !Array.isArray(pending.body?.lines) || pending.items?.length !== pending.body.lines.length) {
      pending = null;
      return;
    }
    pending.items.forEach((item,i) => addCard(item, pending.body.lines[i]));
    form.elements.namedItem('name').value = pending.body.name;
    form.elements.email.value = pending.body.email;
    form.elements.method.value = pending.body.method;
    setPendingState();
    byId('form-error').textContent = 'A previous submission is awaiting confirmation. Retrieve its reference to continue.';
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy) return;
    const errorSlot = byId('form-error');
    try {
      if (!pending) {
        const body = payload();
        const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2,'0')).join('');
        pending = {key, body, items:[...printings.values()]};
        try { sessionStorage.setItem(storageKey, JSON.stringify(pending)); } catch { /* Retries in this tab still use the original request. */ }
      }
      busy = true;
      setPendingState();
      errorSlot.textContent = '';
      const result = await request('/api/customer-offers', {method:'POST', headers:{'Content-Type':'application/json','Idempotency-Key':pending.key}, body:JSON.stringify(pending.body)});
      if (!result.offer_id) throw Error('The shop response is missing your reference.');
      byId('result-message').textContent = 'We’ll send your conditional offer to ' + pending.body.email + ' once each card has been price checked.';
      byId('reference').textContent = result.offer_id;
      byId('intake').hidden = true;
      byId('confirmation').hidden = false;
      byId('result-title').focus();
      pending = null;
      try { sessionStorage.removeItem(storageKey); } catch {}
    } catch (error) {
      if (error.status >= 400 && error.status < 500) {
        pending = null;
        try { sessionStorage.removeItem(storageKey); } catch {}
      }
      errorSlot.textContent = pending ? 'We couldn’t confirm your submission. Retrieve your reference to check the original request.' : error.message;
    } finally {
      busy = false;
      setPendingState();
    }
  });

  search.addEventListener('submit', event => {event.preventDefault(); searchCards();});
  search.addEventListener('input', () => {
    clearSearch();
    if (search.elements.query.value.trim().length >= 2) timer = setTimeout(searchCards, 300);
  });
  manual.addEventListener('submit', event => {
    event.preventDefault();
    const item = Object.fromEntries([...new FormData(manual)].map(([key,value]) => [key,value.trim()]));
    if (!item.name || !item.set_name || !item.language) {
      byId('search-status').textContent = 'Enter the name, set and language printed on the card.';
      return;
    }
    if (addCard(item)) {manual.reset(); byId('manual').open = false;}
  });

  async function load() {
    const errorSlot = byId('load-error');
    errorSlot.hidden = true;
    try {
      options = await request('/api/customer-offers/options');
      if (options.demo) {
        errorSlot.textContent = 'This register is in demo mode. Open the live store to submit a customer offer.';
        errorSlot.hidden = false;
        return;
      }
      fillSelect(search.elements.language, options.languages);
      search.elements.language.value = 'English';
      fillSelect(byId('languages'), options.languages);
      byId('intake').hidden = false;
      restoreAttempt();
    } catch {
      const retry = element('button', 'Try again', 'secondary');
      retry.type = 'button';
      retry.addEventListener('click', load);
      errorSlot.replaceChildren('The offer form could not load. ', retry);
      errorSlot.hidden = false;
    }
  }
  load();
})();
