"""Saved counter requests addressed to a configured purchase-research assistant."""
from contextlib import nullcontext
from datetime import timedelta
import json
import re
import secrets

import accounts
from buy_in_agents import research_clients as eligible_clients
import buy_in_quotes
import customer_offer_pricing
import integrations
import ledger
import receiving


REQUEST_PATTERN = r'IR-[0-9A-F]{16}'
QUOTE_ID = re.compile(r'BQ-[0-9A-F]{16}')
DELIVERY_LEASE = timedelta(seconds=60)


def init_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS instinct_research_requests (
            id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, target_id TEXT NOT NULL,
            created_at TEXT NOT NULL, expires_at TEXT NOT NULL, quote_ids TEXT NOT NULL,
            event_id INTEGER NOT NULL REFERENCES events(id),
            delivery TEXT NOT NULL DEFAULT 'queued' CHECK(delivery IN ('queued','sending','delivered','failed')),
            lease_token TEXT, lease_until TEXT);
        CREATE INDEX IF NOT EXISTS instinct_active_requests ON instinct_research_requests(target_id, expires_at);
        CREATE TRIGGER IF NOT EXISTS immutable_instinct_request_identity
            BEFORE UPDATE OF id,actor_id,target_id,created_at,expires_at,quote_ids,event_id ON instinct_research_requests
            BEGIN SELECT RAISE(ABORT,'Saved research requests are immutable'); END;
        CREATE TRIGGER IF NOT EXISTS immutable_instinct_request_delete BEFORE DELETE ON instinct_research_requests
            BEGIN SELECT RAISE(ABORT,'Saved research requests are immutable'); END;
    """)


def _paths(origin, request_id):
    return {'page_url':origin.rstrip('/') + '/price-checker/research/' + request_id,
            'api_url':origin.rstrip('/') + '/api/v1/buy-ins/requests/' + request_id}


def save_request(db,actor,ids,target_id,now,expires_at):
    """Address validated purchase quotes to their assigned assistant in the caller's transaction."""
    request_id = ledger._id('IR')
    event = ledger.append_admin_event(db,actor,'instinct.requested',
        dict(request_id=request_id,target_id=target_id,quote_ids=ids),at=now)
    db.execute("""INSERT INTO instinct_research_requests
        (id,actor_id,target_id,created_at,expires_at,quote_ids,event_id) VALUES(?,?,?,?,?,?,?)""",
        (request_id,actor['id'],target_id,now,expires_at,ledger._json(ids),event))
    return request_id


def create(db, actor, payload, key, target_id, origin):
    accounts.check_role(actor,buy_in_quotes.TEAM)
    if not isinstance(payload,dict) or set(payload) not in ({'quote_ids'},{'quote_ids','target_id'}):
        raise accounts.AppError(400,'Supply the quote IDs for the cards on this page.')
    if 'target_id' in payload and (not isinstance(payload['target_id'],str) or not payload['target_id']):
        raise accounts.AppError(400,'Select a research assistant.')
    ids = payload['quote_ids']
    if (not isinstance(ids,list) or not 1 <= len(ids) <= receiving.MAX_LINES
            or any(not isinstance(q,str) or not QUOTE_ID.fullmatch(q) for q in ids)
            or len(set(ids)) != len(ids)):
        raise accounts.AppError(400,'Supply one distinct open quote ID for each card line.')
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        key,digest,prior = buy_in_quotes._request(db,actor,key,'ask-instinct',payload)
        if prior:
            return get_for_staff(db,actor,prior['id'],origin)
        if not target_id or payload.get('target_id',target_id) != target_id:
            raise accounts.AppError(409,'Select an active assistant with the Research purchase quotes permission.')
        now = ledger._now()
        encoded = ledger._json(ids)
        rows = db.execute("""SELECT q.actor_id,q.expires_at,json_extract(q.guide,'$.status') source_status
            FROM json_each(?) j LEFT JOIN buy_in_quotes q ON q.quote_id=j.value""",(encoded,)).fetchall()
        if any(r['actor_id'] != actor['id'] for r in rows):
            raise accounts.AppError(404,'One or more selected quotes are unavailable to this operator.')
        if any(r['expires_at'] <= now or r['source_status'] == 'offline' for r in rows):
            raise accounts.AppError(409,'Refresh expired price checks in the live register before asking Instinct.')
        request_id = save_request(db,actor,ids,target_id,now,max(r['expires_at'] for r in rows))
        buy_in_quotes._remember(db,actor,key,digest,{'id':request_id})
        return get_for_staff(db,actor,request_id,origin)


# Match the authenticated client recorded on the immutable observation event. Even an earlier
# observation in the same clock tick cannot complete a later request.
_FRESH_OBSERVATION = """SELECT o.observed_at FROM buy_in_observations o JOIN events e ON e.id=o.event_id
    WHERE o.quote_id=j.value AND o.event_id>r.event_id AND o.observed_at>=r.created_at
    AND e.actor_id='bot:' || r.target_id ORDER BY o.observed_at DESC LIMIT 1"""


def _view(db, row, origin):
    now = ledger._now()
    cards = []
    completed = awaiting = 0
    rows = db.execute(f"""SELECT q.quote_id,q.printing,q.actor_id,q.tcgplayer,q.created_at,q.expires_at,
        json_extract(q.guide,'$.condition_low.cardmarket_id') api_product,({_FRESH_OBSERVATION}) observed_at
        FROM instinct_research_requests r JOIN json_each(r.quote_ids) j
        JOIN buy_in_quotes q ON q.quote_id=j.value WHERE r.id=? ORDER BY j.key""",(row['id'],))
    for q in rows:
        printing = json.loads(q['printing'])
        graded = printing.get('kind') == 'graded'
        status = 'completed' if q['observed_at'] else ('expired' if q['expires_at'] <= now else 'pending')
        cards.append(dict(quote_id=q['quote_id'],printing=printing,created_at=q['created_at'],expires_at=q['expires_at'],
            status=status,observed_at=q['observed_at'],research_source='cardladder' if graded else 'cardmarket',
            listing_url=buy_in_quotes._listing_url(printing.get('cardmarket_id') or q['api_product']),
            **customer_offer_pricing.research_fields(q['actor_id'],printing,buy_in_quotes._secondary(q))))
        completed += status == 'completed'
        awaiting += status == 'pending'
    if completed == len(cards):
        status = 'completed'
    elif awaiting:
        status = 'pending' if awaiting == len(cards) else 'partial'
    else:
        status = 'expired'
    delivery = row['delivery']
    if delivery == 'sending' and row['lease_until'] <= now:
        delivery = 'failed'
    return dict(id=row['id'], target_id=row['target_id'], created_at=row['created_at'], expires_at=row['expires_at'],
                delivery=delivery,status=status,completed_count=completed,card_count=len(cards),cards=cards,
                **_paths(origin,row['id']))


def get_for_staff(db, actor, request_id, origin):
    accounts.check_role(actor,buy_in_quotes.TEAM)
    row = db.execute("SELECT * FROM instinct_research_requests WHERE id=? AND actor_id IN (?,?)",
                     (request_id,actor['id'],customer_offer_pricing.ACTOR_ID)).fetchone()
    if not row:
        raise accounts.AppError(404,'Research request not found.')
    return _view(db,row,origin)


def get_for_agent(db, client_id, request_id, origin):
    row = db.execute("SELECT * FROM instinct_research_requests WHERE id=? AND target_id=?",
                     (request_id,client_id)).fetchone()
    if not row:
        raise accounts.AppError(404,'Research request not found for this assistant.')
    return _view(db,row,origin)


def pending(db, client_id, params, origin):
    filters = dict(params)
    mode = filters.pop('requested_only','false')
    if not isinstance(mode,str) or mode.lower() not in ('true','false'):
        raise accounts.AppError(400,'Use true or false for requested_only.')
    requested_only = mode.lower() == 'true'
    cursor,limit = buy_in_quotes._queue_window(db,filters)
    now = ledger._now()
    # An inner join starts at this client's outstanding requests even when the general queue is large.
    join = 'JOIN' if requested_only else 'LEFT JOIN'
    rows = db.execute(f"""WITH outstanding AS (
        SELECT j.value quote_id,r.id request_id,r.created_at requested_at,
               ROW_NUMBER() OVER (PARTITION BY j.value ORDER BY r.event_id DESC) priority
        FROM instinct_research_requests r JOIN json_each(r.quote_ids) j
        WHERE r.target_id=? AND r.expires_at>? AND NOT EXISTS ({_FRESH_OBSERVATION})
    )
    SELECT q.*,s.request_id,s.requested_at FROM buy_in_quotes q
        {join} outstanding s ON s.quote_id=q.quote_id AND s.priority=1
        WHERE q.rowid>? AND q.expires_at>? AND coalesce(json_extract(q.guide,'$.status'),'')!='offline'
        AND (q.actor_id!=? OR s.request_id IS NOT NULL)
        AND (s.request_id IS NOT NULL OR NOT EXISTS (SELECT 1 FROM buy_in_observations o WHERE o.quote_id=q.quote_id))
        ORDER BY q.rowid LIMIT ?""",(client_id,now,cursor,now,customer_offer_pricing.ACTOR_ID,limit+1)).fetchall()
    result = buy_in_quotes._queue_page(rows,limit)
    if requested_only:
        result['poll_after_seconds'] = 10
    for card,row in zip(result['quotes'],rows):
        if row['request_id']:
            card.update(request_id=row['request_id'],requested_at=row['requested_at'],**_paths(origin,row['request_id']))
    return result


def claim_delivery(db, request_id):
    """Fence a single outbound attempt; an interrupted attempt can retry with the original request ID."""
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        now = ledger._now()
        token = secrets.token_hex(16)
        until = ledger._iso((integrations._date(now) + DELIVERY_LEASE).isoformat())
        changed = db.execute(f"""UPDATE instinct_research_requests AS r
            SET delivery='sending',lease_token=?,lease_until=? WHERE id=? AND expires_at>?
            AND (delivery IN ('queued','failed') OR (delivery='sending' AND lease_until<=?))
            AND EXISTS (SELECT 1 FROM json_each(r.quote_ids) j JOIN buy_in_quotes q ON q.quote_id=j.value
                        WHERE q.expires_at>? AND NOT EXISTS ({_FRESH_OBSERVATION}))""",
            (token,until,request_id,now,now,now)).rowcount
        return token if changed else None


def finish_delivery(db, request_id, claim, status):
    if status not in ('delivered','failed') or not claim:
        raise ValueError('Invalid Instinct delivery outcome.')
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        return bool(db.execute("""UPDATE instinct_research_requests SET delivery=?,lease_token=NULL,lease_until=NULL
            WHERE id=? AND delivery='sending' AND lease_token=?""",(status,request_id,claim)).rowcount)
