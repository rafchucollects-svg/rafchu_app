'use strict';

function artworkReviewSlot(card) {
  if (!['graded', 'raw'].includes(card.kind) || card.product_sku || state.demo) return '';
  const art = card.artwork;
  if (art?.image_url && !art.match_note && !art.review_id) return '';
  return '<section class="artwork-review" aria-label="AI image review">' +
    '<h3>AI image review</h3><p class="art-review-message" role="status">Checking for a saved review…</p>' +
    '<div class="art-review-controls"></div></section>';
}

function artworkReviewCandidate(candidate) {
  const full = artworkUrl(candidate.image_url) || artworkUrl(candidate.thumbnail_url);
  if (!full) return '';
  const meta = [candidate.set_name, candidate.number && '#' + candidate.number,
    candidate.language, candidate.variant || candidate.finish].filter(Boolean).join(' · ');
  const sourcePage = /^https:\/\//.test(candidate.reference_url || '') ?
    `<a href="${esc(candidate.reference_url)}" target="_blank" rel="noopener noreferrer">${esc(candidate.source)} ↗</a>` : esc(candidate.source);
  return `<li class="art-review-candidate"><a class="art-review-scan" href="${esc(full)}" target="_blank" rel="noopener noreferrer" aria-label="${esc('Open scan of ' + candidate.name + ' ' + meta)}">${illustration({...candidate, artwork:candidate})}</a>
    <div><strong>${esc(candidate.name)}</strong><small>${esc(meta)}</small><small>${sourcePage}</small>
    <p>${esc(candidate.reason)}</p><button type="button" class="btn small-btn" data-review-action="confirm" data-candidate="${esc(candidate.id)}">Confirm this image</button></div></li>`;
}

function artworkReviewMessage(result) {
  switch (result.status) {
    case 'working': return 'Comparing catalog scans…';
    case 'confirmed': return (result.decided_by || 'Staff') + ' confirmed the reference image for this copy.';
    case 'rejected': return (result.decided_by || 'Staff') + ' rejected these image suggestions.';
    case 'suggested': return result.used_photo ? 'Compare the suggested scans with the card in your photo.' : 'Compare the suggested scans with the physical card.';
    case 'abstained': return 'The review found no reliable match.';
    case 'failed': return 'The image review could not be completed.';
    default: return result.enabled ? 'Ready to compare catalog scans.' : 'The store’s Google Vertex AI connection is off.';
  }
}

function artworkReviewControls(result) {
  const summary = result.summary && ['suggested', 'abstained', 'failed'].includes(result.status)
    ? `<p>${esc(result.summary)}</p>` : '';
  let actions = '';
  if (result.status === 'suggested') {
    const choices = (result.candidates || []).map(artworkReviewCandidate).join('');
    actions += `<ol class="art-review-candidates">${choices}</ol><button type="button" class="btn small-btn" data-review-action="reject">None of these match</button>`;
  }
  if (result.status === 'working' || result.status === 'confirmed') return summary + actions;
  if (!result.enabled) {
    return summary + actions + (result.status === 'idle' ? '' : '<p>New comparisons require the store’s Google Vertex AI connection.</p>');
  }
  if (result.remaining_today === 0) return summary + actions + '<p>The store has used today’s AI reviews.</p>';
  if (result.status === 'idle' || result.status === 'failed') {
    actions += `<button type="button" class="btn small-btn" data-review-action="suggest">${result.status === 'failed' ? 'Retry image review' : 'Find a reference image'}</button>`;
  }
  return summary + actions + `<details class="art-review-photo"><summary>Compare an intake photo</summary>
    <label class="field"><span>Photo of the card front</span>
    <input type="file" accept="image/jpeg,image/png,image/webp" data-review-photo>
    <small>Choose a JPEG, PNG or WebP. Sending the photo shares a resized copy with Google Vertex AI.</small></label>
    <button type="button" class="btn small-btn" data-review-action="photo" disabled>Send photo for review</button></details>`;
}

async function artworkPhoto(file) {
  if (!file || !['image/jpeg', 'image/png', 'image/webp'].includes(file.type) || !file.size)
    throw Error('Choose a JPEG, PNG or WebP photo of the card.');
  if (file.size > 18 * 1024 * 1024) throw Error('Choose a photo smaller than 18 MiB.');
  let bitmap;
  try { bitmap = await createImageBitmap(file); }
  catch { throw Error('This photo could not be read. Choose another JPEG, PNG or WebP.'); }
  try {
    const canvas = document.createElement('canvas');
    for (const edge of [1024, 768]) {
      const scale = Math.min(1, edge / Math.max(bitmap.width, bitmap.height));
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      const context = canvas.getContext('2d');
      context.fillStyle = '#fff';
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      for (const quality of [0.82, 0.64]) {
        const url = canvas.toDataURL('image/jpeg', quality);
        const prefix = 'data:image/jpeg;base64,';
        if (url.startsWith(prefix) && url.length - prefix.length <= Math.floor(320 * 1024 / 3) * 4) return url;
      }
    }
    throw Error('Crop the photo to the card or choose a smaller image.');
  } finally { bitmap.close(); }
}

function startArtworkReview(slot, cardId) {
  const message = slot.querySelector('.art-review-message');
  const controls = slot.querySelector('.art-review-controls');
  const current = () => slot.isConnected && dialog.open && dialog.dataset.context === 'card:' + cardId;
  let result, busy = false, automatic = true, polls = 0;
  const getState = () => call('/api/artwork/review?' + new URLSearchParams({card_id:cardId}));

  function paint(value) {
    if (!current()) return;
    result = value;
    slot.hidden = !value.eligible && value.status === 'idle';
    message.textContent = artworkReviewMessage(value);
    controls.innerHTML = artworkReviewControls(value);
    if (value.status !== 'working') return;
    if (++polls <= 15) setTimeout(() => { if (current() && !busy) run('load'); }, 3000);
    else controls.innerHTML = '<button type="button" class="btn small-btn" data-review-action="load">Check review status</button>';
  }

  async function run(action, candidateId) {
    if (busy || !current()) return;
    busy = true;
    const file = controls.querySelector('[data-review-photo]')?.files[0];
    for (const field of controls.querySelectorAll('input,button')) field.disabled = true;
    try {
      if (action === 'load') {
        const saved = await getState();
        if (!current()) return;
        if (automatic && saved.status === 'idle' && saved.eligible && saved.enabled && saved.remaining_today !== 0) {
          action = 'suggest';
        } else {
          paint(saved);
          return;
        }
      }
      automatic = false;
      if (action === 'suggest' || action === 'photo') {
        const payload = {card_id:cardId};
        if (action === 'photo') {
          message.textContent = 'Preparing the intake photo…';
          payload.photo = await artworkPhoto(file);
          if (!current()) return;
        } else if (result?.status === 'failed') {
          payload.retry = true;
        }
        polls = 0;
        message.textContent = 'Comparing catalog scans…';
        paint(await call('/api/artwork/suggest', payload, newActionToken()));
      } else if (action === 'confirm' || action === 'reject') {
        const decided = await call('/api/artwork/decide', {
          card_id:cardId, review_id:result.review_id, candidate_id:action === 'confirm' ? candidateId : ''
        }, newActionToken());
        if (!current()) return;
        paint(decided);
        const actor = state.user?.id;
        await lookupCopy(cardId);
        if (!current() || state.user?.id !== actor) return;
        requestRegister();
        await cardDetail(cardId, false);
        if (dialog.open && dialog.dataset.context === 'card:' + cardId) loadCardHistory(cardId);
      }
    } catch (error) {
      if (!current()) return;
      message.textContent = error.message;
      if (!controls.querySelector('[data-review-action="load"]')) {
        controls.insertAdjacentHTML('beforeend', '<button type="button" class="btn small-btn" data-review-action="load">Check review status</button>');
      }
    } finally {
      busy = false;
      if (current()) {
        for (const field of controls.querySelectorAll('input,button')) field.disabled = false;
        const upload = controls.querySelector('[data-review-action="photo"]');
        if (upload) upload.disabled = !controls.querySelector('[data-review-photo]')?.files.length;
      }
    }
  }

  slot.addEventListener('change', event => {
    if (event.target.matches('[data-review-photo]')) {
      controls.querySelector('[data-review-action="photo"]').disabled = !event.target.files.length;
    }
  });
  slot.addEventListener('click', event => {
    const button = event.target.closest('[data-review-action]');
    if (button && !button.disabled) run(button.dataset.reviewAction, button.dataset.candidate);
  });
  run('load');
}
