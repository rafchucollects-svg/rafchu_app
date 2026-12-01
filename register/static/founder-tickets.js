'use strict';

const founderTicketStatuses = {todo: 'To do', in_progress: 'In progress', done: 'Done'};
const ticketOwnerNames = {rafchu: 'Rafchu', team: 'Shop team'};
const founderTicketPath = '/api/founder-tickets';
const ticketListTitles = {all: 'All tickets', open: 'Open tickets', in_progress: 'Tickets in progress',
  done: 'Closed tickets', stale: 'Tickets needing follow-up'};

function linkedFounderTicket() {
  const id = new URLSearchParams(location.search).get('ticket');
  return /^[1-9][0-9]{0,17}$/.test(id || '') ? id : null;
}

function founderTicketsView() {
  const id = linkedFounderTicket();
  const back = id ? '<a class="btn secondary" href="#founder-tickets" data-nav="founder-tickets">All tickets</a>' : '';
  const filters = `<form class="ticket-search" data-ticket-search role="search">
    <label class="field"><span>Find a ticket</span><input type="search" name="q" maxlength="160" placeholder="Search title or description"></label>
    <label class="field"><span>Assigned to</span><select name="assignee"><option value="">All assignees</option>
      <option value="rafchu">Rafchu</option><option value="team">Shop team</option></select></label>
    <label class="field"><span>Sort by</span><select name="sort"><option value="newest">Newest first</option>
      <option value="assignee">Assignee (A–Z)</option></select></label>
    <button class="btn secondary" type="submit">Apply filters</button></form>`;
  return heading('Shop tickets', 'Track shop tasks, owners and progress.', back) +
    `<fieldset class="founder-tickets" aria-label="Shop tickets">
      ${id ? '' : '<div data-ticket-overview></div><details class="panel"><summary>Add shop ticket</summary><form data-ticket-create class="ticket-search"><label class="field">Task<input name="title" maxlength="160" required></label><label class="field">Details<textarea name="description" maxlength="2000"></textarea></label><label class="field">Assigned to<select name="owner"><option value="rafchu">Rafchu</option><option value="team">Shop team</option><option value="both">Both</option></select></label><button class="btn primary">Add ticket</button></form></details>'}
      <section class="panel">
        <div class="panel-head"><h2 data-ticket-heading tabindex="-1">${id ? 'Ticket #' + esc(id) : 'All tickets'}</h2>
          <button type="button" class="small-btn" data-ticket-refresh>Refresh</button></div>
        ${id ? '' : filters}
        <p class="ticket-message" data-ticket-message role="status"></p>
        <div data-ticket-list></div>
        <button type="button" class="btn secondary" data-ticket-more hidden>Load more tickets</button>
      </section>
    </fieldset>`;
}

function founderOverview(summary, mode, category) {
  const counts = summary.counts;
  function metricButton(key, count, text, ico, detail = '') {
    return `<button type="button" class="ticket-metric" data-ticket-mode="${key}" aria-pressed="${mode === key}">
      <span>${icon(ico, 16)}${text}</span><strong>${esc(count)}</strong>${detail ? '<small>' + esc(detail) + '</small>' : ''}</button>`;
  }
  const metrics =
    metricButton('all', counts.total, 'All tickets', 'count') +
    metricButton('open', counts.open, 'Open', 'audit', counts.todo + ' to do · ' + counts.in_progress + ' in progress') +
    metricButton('in_progress', counts.in_progress, 'In progress', 'chart') +
    metricButton('done', counts.done, 'Closed', 'shield');
  const age = esc(summary.stale_days);
  const followUp = summary.stale_tickets.map(ticket => `<li>
    <a href="?ticket=${esc(ticket.id)}#founder-tickets"><strong>${esc(ticket.title)}</strong>
    <small>${esc(ticket.assignees.map(owner => ticketOwnerNames[owner]).join(' and ') || 'Unassigned')} · Updated ${esc(dateFmt(ticket.updated_at))}</small></a></li>`).join('');
  const categoryButtons = summary.categories.map(item =>
    `<button type="button" data-ticket-category="${esc(item.category)}" aria-pressed="${item.category === category}">
      ${esc(item.category)} <b>${esc(item.count)}</b></button>`).join('');
  return `<div class="ticket-metrics" role="group" aria-label="Ticket totals and status filters">${metrics}</div>
    <div class="ticket-insights">
      <section class="panel ticket-followup"><div class="ticket-insight-title"><h2>Needs follow-up <span>${esc(counts.stale)}</span></h2>
        ${counts.stale || mode === 'stale' ? `<button type="button" class="small-btn" data-ticket-mode="stale" aria-pressed="${mode === 'stale'}">View list</button>` : ''}</div>
        <p>Open tickets with no update in at least ${age} days.</p>
        ${followUp ? '<ul>' + followUp + '</ul>' : '<div class="ticket-insight-empty">No tickets need follow-up.</div>'}
      </section>
      <section class="panel"><div class="ticket-insight-title"><h2>Categories</h2></div>
        <p>Assigned automatically from each ticket’s title and description.</p>
        ${categoryButtons ? `<div class="ticket-categories" role="group" aria-label="Filter by category">
          <button type="button" data-ticket-category="" aria-pressed="${!category}">All categories</button>${categoryButtons}</div>` :
          '<div class="ticket-insight-empty">Categories appear when tickets are created.</div>'}
      </section>
    </div>`;
}

function founderTicketCard(ticket) {
  const id = esc(ticket.id);
  const owners = ticket.assignees.map(owner => ticketOwnerNames[owner]).join(' and ');
  const choices = Object.entries(founderTicketStatuses).map(([key, name]) =>
    `<option value="${key}"${key === ticket.status ? ' selected' : ''}>${name}</option>`).join('');
  return `<article class="founder-ticket" data-ticket-id="${id}">
    <div class="ticket-content">
      <h3><a href="?ticket=${id}#founder-tickets"><span>#${id}</span> ${esc(ticket.title)}</a></h3>
      <p class="ticket-owners">${owners ? 'Assigned to <strong>' + esc(owners) + '</strong>' : 'Unassigned'}</p>
      ${ticket.description ? '<p class="ticket-description">' + esc(ticket.description) + '</p>' : ''}
      <div class="ticket-meta">${ticket.category ? '<span>' + esc(ticket.category) + '</span>' : ''}
        <small>Updated ${esc(dateFmt(ticket.updated_at, true))}</small></div>
    </div>
    <form class="ticket-progress" data-ticket-status="${esc(ticket.status)}" data-revision="${esc(ticket.revision)}">
      <label class="field"><span>Status<span class="sr"> for ticket #${id}</span></span>
        <select name="status">${choices}</select></label>
      <button type="submit" class="btn secondary" disabled>Save<span class="sr"> status for ticket #${id}</span></button>
    </form>
  </article>`;
}

function mountFounderTickets() {
  const board = document.querySelector('.founder-tickets');
  const list = board.querySelector('[data-ticket-list]');
  const message = board.querySelector('[data-ticket-message]');
  const more = board.querySelector('[data-ticket-more]');
  const heading = board.querySelector('[data-ticket-heading]');
  const overview = board.querySelector('[data-ticket-overview]');
  const linked = linkedFounderTicket();
  let before = null, summary = null;
  let loadSequence = 0;
  let mode = 'all', category = '', assignee = '', search = '', sort = 'newest';

  function query() {
    const params = new URLSearchParams();
    if (mode === 'stale') params.set('stale', 'true');
    else if (mode !== 'all') params.set('status', mode);
    if (category) params.set('category', category);
    if (assignee) params.set('assignee', assignee);
    if (search) params.set('q', search);
    if (sort === 'assignee') params.set('sort', sort);
    return params;
  }

  async function load({append = false, refresh = false} = {}) {
    if (board.disabled || (append && (!before || more.disabled))) return;
    const sequence = ++loadSequence;
    more.disabled = true;
    message.textContent = 'Loading tickets…';
    if (!append) {
      before = null;
      more.hidden = true;
      list.replaceChildren();
    }
    try {
      let tickets;
      if (linked) {
        const result = await call(founderTicketPath + '/' + linked);
        tickets = [result.ticket];
      } else {
        const params = query();
        if (append) params.set('before', before);
        const suffix = params.toString();
        const [page, latest] = await Promise.all([
          call(founderTicketPath + (suffix ? '?' + suffix : '')),
          refresh || !summary ? call(founderTicketPath + '/dashboard') : summary,
        ]);
        if (!board.isConnected || sequence !== loadSequence) return;
        tickets = page.tickets;
        before = page.next_before;
        summary = latest;
        if (!append) {
          overview.innerHTML = founderOverview(summary, mode, category);
          const parts = [ticketListTitles[mode], category, ticketOwnerNames[assignee], search && '“' + search + '”'];
          heading.textContent = parts.filter(Boolean).join(' · ');
        }
      }
      if (!board.isConnected || sequence !== loadSequence) return;
      list.insertAdjacentHTML('beforeend', tickets.map(founderTicketCard).join(''));
      more.hidden = !before;
      message.textContent = list.childElementCount ? '' : summary?.counts.total ?
        'No tickets match these filters.' : 'No shop tickets yet. Add your first shop task above.';
      if (append && tickets.length) list.querySelector(`[data-ticket-id="${tickets[0].id}"] h3 a`)?.focus();
      return true;
    } catch (error) {
      if (board.isConnected && sequence === loadSequence) message.textContent = error.message;
    } finally {
      if (sequence === loadSequence) more.disabled = false;
    }
  }

  board.querySelector('[data-ticket-refresh]').addEventListener('click', () => load({refresh: true}));
  more.addEventListener('click', () => load({append: true}));
  board.addEventListener('click', async event => {
    const filter = event.target.closest('[data-ticket-mode], [data-ticket-category]');
    if (!filter || board.disabled) return;
    if (filter.dataset.ticketMode) mode = filter.dataset.ticketMode;
    else category = filter.dataset.ticketCategory;
    if (await load() && board.isConnected) heading.focus();
  });
  board.addEventListener('change', event => {
    const form = event.target.closest('[data-ticket-status]');
    if (form) form.querySelector('button').disabled = form.elements.status.value === form.dataset.ticketStatus;
  });
  board.addEventListener('submit', async event => {
    event.preventDefault();
    if (board.disabled) return;
    const form = event.target;
    if (form.hasAttribute('data-ticket-create')) {
      const owner=form.elements.owner.value;
      const body={title:form.elements.title.value.trim(),description:form.elements.description.value.trim(),
        assignees:owner==='both'?['rafchu','team']:[owner]};
      if (form.dataset.payload !== JSON.stringify(body)) {
        form.dataset.payload=JSON.stringify(body); form.dataset.key=newActionToken();
      }
      board.disabled=true;
      try {
        await call(founderTicketPath,body,form.dataset.key);
        form.reset();delete form.dataset.key;delete form.dataset.payload;
        board.disabled=false; await load({refresh:true});
      } catch(error) { message.textContent=error.message; }
      finally { board.disabled=false; }
      return;
    }
    if (form.hasAttribute('data-ticket-search')) {
      search = form.elements.q.value.trim();
      assignee = form.elements.assignee.value;
      sort = form.elements.sort.value;
      if (await load() && board.isConnected) heading.focus();
      return;
    }
    if (!form.hasAttribute('data-ticket-status')) return;
    const status = form.elements.status.value;
    if (status === form.dataset.ticketStatus) return;
    const card = form.closest('[data-ticket-id]');
    const id = card.dataset.ticketId;
    const path = founderTicketPath + '/' + id;
    ++loadSequence;
    more.disabled = false;
    board.disabled = true;
    message.textContent = '';
    let confirmation;
    try {
      let result;
      try {
        result = await call(path + '/status', {status, revision: Number(form.dataset.revision)});
        confirmation = `Ticket #${id} is now ${founderTicketStatuses[result.ticket.status]}.`;
      } catch (error) {
        if (error.status !== 409) throw error;
        result = await call(path);
        confirmation = `Ticket #${id} changed since you opened it. Review the latest status before saving again.`;
      }
      if (!card.isConnected) return;
      card.outerHTML = founderTicketCard(result.ticket);
    } catch (error) {
      if (board.isConnected) message.textContent = error.message;
      return;
    } finally {
      board.disabled = false;
    }
    if (!linked) await load({refresh: true});
    if (board.isConnected) {
      message.textContent = [confirmation, message.textContent].filter(Boolean).join(' ');
      const focus = list.querySelector(`[data-ticket-id="${id}"] select`) || heading;
      focus.focus({preventScroll: true});
    }
  });
  return load({refresh: true});
}
