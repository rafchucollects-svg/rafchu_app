"""Staff review of catalog scans. A recommendation only becomes copy artwork on confirmation."""
import base64
import binascii
from contextlib import nullcontext
import hashlib
import json
import os
import time

import accounts
import artwork_ai
import inventory_artwork
import ledger


TEAM = ('owner', 'manager', 'staff')
MAX_PHOTO_BYTES = 320 * 1024
CLAIM_SECONDS = 120
PRINTING_FIELDS = ('name', 'set_name', 'number', 'language', 'finish', 'catalog_variant', 'catalog_id')
EXPIRED_MESSAGE = 'The previous match did not finish. Retry the match to continue.'


def init_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS price_checker_scan_usage (
            day INTEGER PRIMARY KEY, attempts INTEGER NOT NULL CHECK(attempts>0));
        CREATE TABLE IF NOT EXISTS artwork_reviews (
            id INTEGER PRIMARY KEY, card_id TEXT NOT NULL REFERENCES cards(id), printing TEXT NOT NULL,
            started_at INTEGER NOT NULL, actor_id TEXT NOT NULL, request_key TEXT, request_digest TEXT NOT NULL,
            photo_digest TEXT NOT NULL, model TEXT NOT NULL, invoked INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL CHECK(status IN ('working','suggested','abstained','failed','confirmed','rejected')),
            summary TEXT NOT NULL DEFAULT '', candidates TEXT NOT NULL DEFAULT '[]',
            selected_id TEXT NOT NULL DEFAULT '', decided_by TEXT NOT NULL DEFAULT '', event_id INTEGER REFERENCES events(id),
            UNIQUE(actor_id,request_key));
        CREATE INDEX IF NOT EXISTS artwork_by_printing ON artwork_reviews(card_id,printing,id DESC);
        CREATE INDEX IF NOT EXISTS artwork_daily_usage ON artwork_reviews(started_at) WHERE invoked=1;
        CREATE TRIGGER IF NOT EXISTS artwork_decision_no_update BEFORE UPDATE ON artwork_reviews
            WHEN OLD.status IN ('confirmed','rejected') BEGIN SELECT RAISE(ABORT,'closed artwork review'); END;
        CREATE TRIGGER IF NOT EXISTS artwork_decision_no_delete BEFORE DELETE ON artwork_reviews
            WHEN OLD.status IN ('confirmed','rejected') BEGIN SELECT RAISE(ABORT,'closed artwork review'); END;
    """)


def printing(card):
    return ledger._digest([card.get(key) or '' for key in PRINTING_FIELDS])


def _card(db, card_id):
    card = ledger.get_card(db, card_id)
    if card['kind'] not in ('raw','graded') or card.get('product_sku'):
        raise ledger.LedgerError('Artwork review is available for individual card copies.')
    return inventory_artwork.attach(db, [card])[0]


def _latest(db, card):
    return db.execute('SELECT * FROM artwork_reviews WHERE card_id=? AND printing=? ORDER BY id DESC LIMIT 1',
                      (card['id'],printing(card))).fetchone()


def _status(row, now):
    if row is None:
        return 'idle'
    if row['status'] == 'working' and now - row['started_at'] >= CLAIM_SECONDS:
        return 'failed'
    return row['status']


def _photo_usage(db,day):
    row = db.execute('SELECT attempts FROM price_checker_scan_usage WHERE day=?', (day,)).fetchone()
    return row['attempts'] if row else 0


def _remaining(db, now, *, founders=False):
    try:
        limit = max(0, min(int(os.environ.get('RAFCHU_REGISTER_ART_AI_DAILY_LIMIT', '20')), 1000))
    except ValueError:
        limit = 0
    day = now - now % 86400
    used = db.execute('SELECT COUNT(*) FROM artwork_reviews WHERE invoked=1 AND started_at>=? AND started_at<?',
                      (day,day+86400)).fetchone()[0]
    return limit, max(0,limit-used)


def photo_allowance(db, *, founders=False, now=None):
    now = int(time.time()) if now is None else now
    day = now - now % 86400
    try:
        limit = max(0,int(os.environ.get('RAFCHU_REGISTER_PHOTO_SCAN_DAILY_LIMIT','1000')))
    except ValueError:
        limit = 0
    remaining = max(0,limit-_photo_usage(db,day))
    return dict(daily_limit=limit,remaining_today=remaining,
                resets_at=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime(day+86400)))


def reserve_checker_scan(db, *, founders=False):
    """Charge one photo recognition attempt to this register's UTC day before provider I/O."""
    with accounts.transaction(db):
        now = int(time.time())
        if photo_allowance(db,now=now,founders=founders)['remaining_today']==0:
            raise ledger.LedgerError('The daily card-photo allowance is used up or paused. It resets at midnight UTC.',429)
        db.execute('INSERT INTO price_checker_scan_usage(day,attempts) VALUES(?,1) '
                   'ON CONFLICT(day) DO UPDATE SET attempts=attempts+1',(now-now%86400,))



def _view(db, card, *, founders=False):
    now = int(time.time())
    row = _latest(db, card)
    status = _status(row, now)
    art = card['artwork']
    limit, remaining = _remaining(db,now,founders=founders)
    options = json.loads(row['candidates']) if row else []
    summary = (EXPIRED_MESSAGE if row and status!=row['status'] else row['summary']) if row else ''
    if status == 'suggested':
        summary,options = artwork_ai.language_evidence(card,summary,options,bool(row['photo_digest']))
    return dict(card_id=card['id'], eligible=not art or bool(art.get('match_note')), enabled=artwork_ai.enabled(),
                daily_limit=limit, remaining_today=remaining, status=status, review_id=row['id'] if row else None,
                candidates=options, used_photo=bool(row and row['photo_digest']), summary=summary,
                model=row['model'] if row else '', decided_by=row['decided_by'] if row else '',
                selected_id=row['selected_id'] if row else '')


def get(db, card_id, *, founders=False):
    return _view(db,_card(db,card_id),founders=founders)


def validate_photo(photo):
    if photo is None:
        return None
    if not isinstance(photo,str):
        raise ledger.LedgerError('Attach a JPEG card photo.')
    encoded = photo.removeprefix('data:image/jpeg;base64,')
    if not encoded or len(encoded) > ((MAX_PHOTO_BYTES+2)//3)*4:
        raise ledger.LedgerError('Choose a JPEG card photo of 320 KiB or less.')
    try:
        data = base64.b64decode(encoded,validate=True)
    except (binascii.Error,ValueError):
        raise ledger.LedgerError('Choose a valid JPEG card photo.') from None
    if len(data)>MAX_PHOTO_BYTES:
        raise ledger.LedgerError('Choose a JPEG card photo of 320 KiB or less.')
    return artwork_ai.normalize_photo(data)


def _operator(actor):
    accounts.check_role(actor, TEAM)
    if actor.get('must_change_password'):
        raise ledger.LedgerError('Set a personal password before reviewing artwork.',403)
    return ledger._actor(actor)


def _complete(db, review_id, card, status, summary, candidates):
    """A timed-out caller or an old printing cannot publish over a newer review."""
    latest = _latest(db,card)
    if latest and latest['id'] == review_id and latest['status'] == 'working':
        db.execute('UPDATE artwork_reviews SET status=?,summary=?,candidates=? WHERE id=?',
                   (status,summary,ledger._json(candidates),review_id))


def suggest(db, actor, card_id, *, photo=None, retry=False, request_key='', defer=None, founders=False):
    """Reserve quota under a short write lock, then release it for provider I/O."""
    actor = _operator(actor)
    if type(retry) is not bool:
        raise ledger.LedgerError('The retry option must be true or false.')
    request_key = ledger._text({'key':request_key},'key',limit=160)
    if db.in_transaction:
        raise RuntimeError('Suggest artwork outside any inventory transaction.')
    photo = validate_photo(photo)
    photo_digest = hashlib.sha256(photo).hexdigest() if photo is not None else ''
    with accounts.transaction(db):
        card = _card(db,card_id)
        view = _view(db,card,founders=founders)
        signature = printing(card)
        digest = ledger._digest([card['id'],signature,photo_digest,retry])
        if request_key:
            prior = db.execute('SELECT request_digest FROM artwork_reviews WHERE actor_id=? AND request_key=?',
                               (actor['id'],request_key)).fetchone()
            if prior:
                if prior[0] != digest:
                    raise ledger.LedgerError('This request key already belongs to a different artwork request.',409)
                return view
        row = _latest(db,card)
        status = view['status']
        if not view['eligible'] or status in ('confirmed','working'):
            return view
        new_photo = bool(photo_digest and row and photo_digest != row['photo_digest'])
        if status != 'idle' and not new_photo and not (retry and status=='failed'):
            return view
        if not view['enabled']:
            raise ledger.LedgerError('AI artwork matching is not configured for this register.',503)
        if row and row['status']=='working':
            db.execute("UPDATE artwork_reviews SET status='failed',summary=? WHERE id=?", (EXPIRED_MESSAGE,row['id']))
        # Catalog lookup is local and bounded. Empty catalogs consume no provider quota.
        candidates = artwork_ai.candidates(card)
        if candidates and view['remaining_today']==0:
            raise ledger.LedgerError('The daily AI artwork limit has been reached. Try again after midnight UTC.',429)
        status = 'working' if candidates else 'abstained'
        summary = '' if candidates else 'No catalog scan matched the available printing details.'
        review_id = db.execute("""INSERT INTO artwork_reviews
            (card_id,printing,started_at,actor_id,request_key,request_digest,photo_digest,model,invoked,status,summary)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (card['id'],signature,int(time.time()),actor['id'],request_key or None,
            digest,photo_digest,artwork_ai.model_name(),int(bool(candidates)),status,summary)).lastrowid
        if not candidates:
            return _view(db,card,founders=founders)
    work = (review_id,card,candidates,photo)
    if defer is not None:
        defer(work)
        return _view(db,card,founders=founders)
    return finish(db,card_id,evaluate(work),founders=founders)


def evaluate(work):
    review_id, card, candidates, photo = work
    try:
        result = artwork_ai.rank(card,candidates,photo=photo)
        by_id = {candidate['id']:candidate for candidate in candidates}
        ranked = [dict(by_id[item['id']],reason=item['reason']) for item in result['ranked']]
        summary = result['summary']
        status = 'suggested' if ranked else 'abstained'
        if ranked:
            summary,ranked = artwork_ai.language_evidence(card,summary,ranked,bool(photo))
    except ledger.LedgerError as exc:
        # The provider surfaces sanitized, actionable messages. Never persist upstream HTTP bodies or photos.
        status,summary,ranked = 'failed',str(exc),[]
    return review_id,status,summary,ranked


def finish(db, card_id, result, *, founders=False):
    review_id,status,summary,ranked = result
    with accounts.transaction(db):
        card = _card(db,card_id)
        _complete(db,review_id,card,status,summary,ranked)
        return _view(db,card,founders=founders)


def decide(db, actor, card_id, review_id, decision, candidate_id='', *, founders=False):
    actor = _operator(actor)
    if type(review_id) is not int or not 0 < review_id < 2**63:
        raise ledger.LedgerError('Select a valid artwork review.')
    if decision not in ('confirm','reject'):
        raise ledger.LedgerError('Choose whether to confirm or reject the artwork.')
    candidate_id = ledger._text({'candidate':candidate_id},'candidate',required=decision=='confirm',limit=240)
    if decision=='reject' and candidate_id:
        raise ledger.LedgerError('A rejection cannot select a scan.')
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        card = _card(db,card_id)
        row = _latest(db,card)
        if not row or row['id'] != review_id:
            raise ledger.LedgerError('The printing or artwork review has changed. Reopen the copy.',409)
        status = 'confirmed' if decision=='confirm' else 'rejected'
        if row['status']==status and row['selected_id']==candidate_id:
            return _view(db,card,founders=founders)
        if row['status'] != 'suggested':
            raise ledger.LedgerError('This review is no longer awaiting a decision.',409)
        presentation = _view(db,card,founders=founders)
        payload = dict(card_id=card['id'],review_id=review_id,printing=row['printing'],model=row['model'],
                       used_photo=bool(row['photo_digest']),summary=presentation['summary'])
        if decision=='confirm':
            match = next((c for c in presentation['candidates'] if c['id']==candidate_id),None)
            if not match:
                raise ledger.LedgerError('Select a catalog scan from this review.')
            for field in ('image_url','thumbnail_url'):
                inventory_artwork._validate_url(match.get(field),match['source'])
            inventory_artwork._reference_url(match,match['source'])
            payload['reference'] = match
        event = ledger.append_admin_event(db,actor,'artwork.'+status,payload)
        db.execute('UPDATE artwork_reviews SET status=?,selected_id=?,decided_by=?,event_id=?,summary=?,candidates=? WHERE id=?',
                   (status,candidate_id,actor['name'],event,presentation['summary'],ledger._json(presentation['candidates']),review_id))
        return _view(db,_card(db,card_id),founders=founders)


def verify(db):
    """Verify each displayed staff decision against its immutable assessment and catalog evidence."""
    events = "SELECT * FROM events WHERE kind IN ('artwork.confirmed','artwork.rejected')"
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='artwork_reviews'").fetchone():
        return 'Artwork review records are missing.' if db.execute(events+' LIMIT 1').fetchone() else None
    count = 0
    try:
        for event in db.execute(events):
            data = json.loads(event['data'])
            row = db.execute('SELECT * FROM artwork_reviews WHERE id=?',(data['review_id'],)).fetchone()
            if (not row or row['event_id']!=event['id'] or row['status']!=event['kind'].split('.')[1]
                    or row['card_id']!=data['card_id'] or row['printing']!=data['printing']
                    or row['model']!=data['model'] or bool(row['photo_digest'])!=data['used_photo']
                    or row['summary']!=data['summary'] or row['decided_by']!=event['actor_name']):
                return f'Artwork decision differs at event {event["id"]}.'
            if row['status']=='confirmed':
                choice=next((c for c in json.loads(row['candidates']) if c['id']==row['selected_id']),None)
                if not choice or choice!=data.get('reference'):
                    return f'Approved artwork differs at event {event["id"]}.'
            count+=1
        if count!=db.execute("SELECT count(*) FROM artwork_reviews WHERE status IN ('confirmed','rejected')").fetchone()[0]:
            return 'An artwork decision has no matching register event.'
    except (ValueError,KeyError,TypeError):
        return 'Artwork decision evidence is unreadable.'
    return None
