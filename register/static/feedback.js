'use strict';

// Shared by the register and its independently rendered print pages.
(() => {
  function pageContext(button) {
    const parentDialog = button.closest('dialog');
    if (!parentDialog) return button.dataset.feedbackPage;
    const context = parentDialog.querySelector('form[data-form]')?.dataset.form ||
      parentDialog.dataset.context?.split(':')[0];
    const name = /^[a-z][a-z-]{0,48}$/.test(context || '') ? context.replaceAll('-', ' ') : 'dialog';
    return button.dataset.feedbackPage + ' · ' + name;
  }

  async function currentSession() {
    const response = await fetch('/api/session', {credentials: 'same-origin', cache: 'no-store'});
    if (!response.ok) throw Error('Could not connect to the register. Try sending again.');
    return response.json();
  }

  function compose(button) {
    if (document.querySelector('.feedback-compose[open]')) return;
    const page = pageContext(button);
    const panel = document.createElement('dialog');
    panel.className = 'feedback-compose';
    panel.setAttribute('aria-labelledby', 'feedback-title');
    panel.innerHTML = `<form>
      <div class="feedback-head"><h2 id="feedback-title">Send feedback</h2>
        <button type="button" class="feedback-close" aria-label="Close feedback">×</button></div>
      <div class="feedback-fields">
        <p>Page <b data-feedback-context></b></p>
        <label>Feedback type<select name="category">
          <option value="bug">Bug report</option><option value="idea">Suggestion</option><option value="other">Other feedback</option>
        </select></label>
        <label>Feedback<textarea name="message" required maxlength="3000" rows="5" autofocus
          placeholder="Describe what happened and what you expected."></textarea></label>
        <div class="feedback-error" role="alert" hidden></div>
      </div><div class="feedback-actions"><button type="submit">Send feedback</button></div></form>`;
    const form = panel.querySelector('form');
    const fields = form.elements;
    const errorBox = form.querySelector('.feedback-error');
    panel.querySelector('[data-feedback-context]').textContent = page;
    let pending = null, busy = false;
    const openingSession = typeof session === 'undefined' ? null : session;
    panel.addEventListener('close', () => panel.remove(), {once: true});
    panel.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
    panel.addEventListener('keydown', event => event.stopPropagation());
    panel.addEventListener('click', event => {
      if (!busy && event.target.closest('.feedback-close')) panel.close();
    });
    fields.category.addEventListener('change', () => {
      fields.message.placeholder = fields.category.value === 'bug' ?
        'Describe what happened and what you expected.' : 'What would you like us to know?';
    });
    fields.message.addEventListener('input', () => fields.message.setCustomValidity(''));
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (busy) return;
      const message = fields.message.value.trim();
      if (!message) {
        fields.message.setCustomValidity('Enter your feedback.');
        fields.message.reportValidity();
        return;
      }
      const body = JSON.stringify({page, category: fields.category.value, message});
      if (!pending || pending.body !== body) {
        const bytes = crypto.getRandomValues(new Uint8Array(16));
        pending = {body, key: Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')};
      }
      busy = true;
      errorBox.hidden = true;
      const submit = form.querySelector('[type=submit]');
      const close = panel.querySelector('.feedback-close');
      submit.textContent = 'Sending…';
      submit.disabled = close.disabled = fields.category.disabled = fields.message.disabled = true;
      try {
        const account = await currentSession();
        if (openingSession && (openingSession.user?.id !== account.user?.id ||
            Boolean(openingSession.demo) !== Boolean(account.demo))) {
          throw Error('The register session changed. Reopen the page to send feedback from your current session.');
        }
        const headers = {'Content-Type': 'application/json', 'Idempotency-Key': pending.key};
        if (account.csrf) headers['X-CSRF-Token'] = account.csrf;
        const response = await fetch('/api/feedback', {method: 'POST', credentials: 'same-origin',
          headers, body, cache: 'no-store'});
        const data = await response.json();
        if (!response.ok) throw Error(data.error || 'Could not save your feedback. Try sending again.');
        panel.innerHTML = `<div class="feedback-head"><h2 id="feedback-title">Feedback received</h2></div>
          <div class="feedback-fields"><p role="status" data-feedback-saved></p></div>
          <div class="feedback-actions"><button type="button" class="feedback-close">Done</button></div>`;
        panel.querySelector('[data-feedback-saved]').textContent = 'Your report was saved as #' + data.id + '.';
        panel.querySelector('button').focus();
      } catch (error) {
        errorBox.textContent = error instanceof TypeError || error instanceof SyntaxError ?
          'Could not confirm delivery. Check your connection and try sending again.' : error.message;
        errorBox.hidden = false;
        submit.textContent = 'Send feedback';
        submit.disabled = close.disabled = fields.category.disabled = fields.message.disabled = false;
      } finally {
        busy = false;
      }
    });
    document.body.append(panel);
    panel.showModal();
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-feedback-page]');
    if (button) compose(button);
  });
})();
