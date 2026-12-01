'use strict';

const feedbackStatuses = {
  review: 'Needs review', new: 'Awaiting triage', approved: 'Approved for development',
  working: 'In progress', deployed: 'Deployed', dismissed: 'Dismissed',
};
const feedbackCategories = {bug: 'Bug report', idea: 'Suggestion', other: 'Other feedback'};

function feedbackQueueView() {
  return heading('Feedback queue', 'Review reports and clarify what should be developed.') +
    section('Reports', `<div class="feedback-filters">
      <label>Status <select id="feedback-filter" aria-label="Status">${Object.entries({...feedbackStatuses, all: 'All reports'})
        .map(([id, name]) => '<option value="' + id + '">' + name + '</option>').join('')}</select></label>
      <button type="button" class="btn secondary" data-feedback-refresh>Refresh</button></div>
      <p class="feedback-confirmation" role="status" id="feedback-confirmation"></p>
      <div id="feedback-items" aria-live="polite"></div>`);
}

function feedbackReport(item) {
  const title = '#' + item.id + ' · ' + (feedbackCategories[item.category] || 'Feedback');
  const note = item.note ? '<p class="feedback-note"><b>Latest note</b>' + esc(item.note) + '</p>' : '';
  const release = item.release ? '<p class="feedback-release">Release ' + esc(item.release) + '</p>' : '';
  const actions = item.status === 'review' ? `<details class="feedback-decision"><summary>Review report</summary>
    <form data-feedback-review="${esc(item.id)}" data-revision="${esc(item.revision)}">
      <label class="field"><span>Decision note</span><textarea name="note" required maxlength="1600" rows="3"
        placeholder="Describe the change to make or why this report can be closed."></textarea></label>
      <div class="feedback-buttons"><button type="submit" class="btn primary" value="approve">Approve for development</button>
        <button type="submit" class="btn secondary" value="dismiss">Dismiss</button></div>
      <div class="form-error" role="alert" hidden></div></form></details>` : '';
  return `<article class="feedback-report" data-report="${esc(item.id)}">
    <div class="feedback-report-heading"><h3>${esc(title)}</h3><span class="chip">${esc(feedbackStatuses[item.status] || item.status)}</span></div>
    <p class="feedback-source">${esc(item.page)} · ${esc(item.reporter || 'Signed-out visitor')} · ${esc(dateFmt(item.created_at, true))}</p>
    <p class="feedback-description">${esc(item.message)}</p>${note}${release}${actions}</article>`;
}

function mountFeedbackQueue() {
  const results = document.getElementById('feedback-items');
  const filter = document.getElementById('feedback-filter');
  const refresh = document.querySelector('[data-feedback-refresh]');
  const confirmation = document.getElementById('feedback-confirmation');
  let generation = 0;
  let before = null;
  let loading = false;
  async function load(append = false) {
    if (append && (loading || !before)) return;
    const request = ++generation;
    const query = new URLSearchParams({status: filter.value});
    if (append) query.set('before', String(before));
    else {
      confirmation.textContent = '';
      results.textContent = 'Loading feedback…';
    }
    loading = true;
    refresh.disabled = true;
    const more = results.querySelector('[data-feedback-more]');
    if (more) more.disabled = true;
    try {
      const page = await call('/api/feedback?' + query);
      if (!results.isConnected || generation !== request) return;
      if (!append) results.replaceChildren();
      more?.remove();
      results.querySelector('.feedback-load-error')?.remove();
      results.insertAdjacentHTML('beforeend', page.items.map(feedbackReport).join(''));
      before = page.next_before;
      if (!results.querySelector('[data-report]')) {
        results.innerHTML = '<p class="feedback-empty">No reports with this status.</p>';
      }
      if (before) results.insertAdjacentHTML('beforeend',
        '<button type="button" class="btn secondary" data-feedback-more>Load earlier reports</button>');
    } catch (error) {
      if (!results.isConnected || generation !== request) return;
      if (!append) results.replaceChildren();
      results.querySelector('.feedback-load-error')?.remove();
      results.insertAdjacentHTML('beforeend', '<p class="form-error feedback-load-error" role="alert">' + esc(error.message) + '</p>');
    } finally {
      if (generation === request) {
        loading = false;
        refresh.disabled = false;
        if (more) more.disabled = false;
      }
    }
  }

  filter.addEventListener('change', () => load());
  refresh.addEventListener('click', () => load());
  results.addEventListener('click', event => {
    if (event.target.closest('[data-feedback-more]')) load(true);
  });
  results.addEventListener('submit', async event => {
    const form = event.target.closest('[data-feedback-review]');
    if (!form) return;
    event.preventDefault();
    const action = event.submitter?.value;
    if (!['approve', 'dismiss'].includes(action) || form.dataset.busy) return;
    const note = form.elements.note.value.trim();
    const errorBox = form.querySelector('.form-error');
    if (!note) {
      errorBox.textContent = 'Add a decision note before continuing.';
      errorBox.hidden = false;
      form.elements.note.focus();
      return;
    }
    form.dataset.busy = '1';
    errorBox.hidden = true;
    for (const control of form.elements) control.disabled = true;
    try {
      const updated = await call('/api/feedback/' + form.dataset.feedbackReview + '/review',
        {action, note, revision: Number(form.dataset.revision)});
      if (!form.isConnected) return;
      const article = form.closest('[data-report]');
      confirmation.textContent = 'Report #' + updated.id + (action === 'approve' ? ' approved for development.' : ' dismissed.');
      if (filter.value === 'all' || filter.value === updated.status) article.outerHTML = feedbackReport(updated);
      else {
        article.remove();
        if (!before && !results.querySelector('[data-report]')) {
          results.innerHTML = '<p class="feedback-empty">No reports with this status.</p>';
        }
      }
      refresh.focus({preventScroll:true});
    } catch (error) {
      if (!form.isConnected) return;
      errorBox.textContent = error.status === 409 ? 'This report changed. Refresh to review the latest decision.' : error.message;
      errorBox.hidden = false;
    } finally {
      delete form.dataset.busy;
      for (const control of form.elements) control.disabled = false;
    }
  });
  load();
}
