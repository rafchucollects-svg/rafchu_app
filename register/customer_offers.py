"""Customer-submitted card lists, addressed pricing research and conditional counter offers."""
from contextlib import nullcontext
from datetime import timedelta
import hashlib
import json
import re
import secrets

import accounts
import buy_in_agents
import buy_in_deals
import buy_in_quotes
import catalog_mapping
import customer_offer_mail
import customer_offer_pricing
import instinct_research
import integrations
import ledger
import receiving
import shifts
from brand_settings import env


ACTOR = {'id': customer_offer_pricing.ACTOR_ID, 'name': 'Customer offer queue', 'role': 'system'}
MAX_LINES = 50
ID_PATTERN = r'CO-[0-9A-F]{16}'
MAX_ATTEMPTS = 3
LEASE = timedelta(minutes=3)
WAITING = 'Waiting for an active Instinct research assistant.'
EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")


def init_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS customer_offers(
            offer_id TEXT PRIMARY KEY, submission_key TEXT NOT NULL UNIQUE, digest TEXT NOT NULL, peer_hash TEXT NOT NULL,
            name TEXT NOT NULL, email TEXT NOT NULL COLLATE NOCASE, method TEXT NOT NULL, created_at TEXT NOT NULL,
            status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', line_count INTEGER NOT NULL, copy_count INTEGER NOT NULL,
            ready_event INTEGER REFERENCES events(id), rates TEXT, total_cents INTEGER, settled_event INTEGER REFERENCES events(id));
        CREATE INDEX IF NOT EXISTS customer_offer_intake ON customer_offers(created_at);
        CREATE INDEX IF NOT EXISTS customer_offer_recipient ON customer_offers(email,created_at);
        CREATE INDEX IF NOT EXISTS customer_offer_peer ON customer_offers(peer_hash,created_at);
        CREATE TABLE IF NOT EXISTS customer_offer_lines(
            offer_id TEXT NOT NULL REFERENCES customer_offers, line_number INTEGER NOT NULL, printing TEXT NOT NULL,
            quantity INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'queued', detail TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0, lease TEXT, lease_until TEXT,
            quote_id TEXT UNIQUE REFERENCES buy_in_quotes, request_id TEXT UNIQUE REFERENCES instinct_research_requests,
            market_cents INTEGER, market_source TEXT, unit_offer_cents INTEGER, quote_evidence TEXT,
            PRIMARY KEY(offer_id,line_number));
        CREATE INDEX IF NOT EXISTS customer_offer_work ON customer_offer_lines(status,lease_until);
    """)


def _tx(db):
    return nullcontext() if db.in_transaction else accounts.transaction(db)


def _printing(line):
    fields = {'catalog_id','name','set_name','number','language','condition','finish','variant','quantity'}
    buy_in_deals._fields(line, fields, 'the submitted card')
    item = {k:ledger._text(line,k,limit=300 if k=='variant' else 200)
            for k in line if k!='quantity' and not (k=='variant' and line[k] is None)}
    if item.get('catalog_id'):
        receiving._csv_printing(item)
    finish = ledger._text(item,'finish',required=True)
    normalized = catalog_mapping._finish(finish)
    if not normalized:
        raise ledger.LedgerError('Choose Normal, Holo or Reverse holo.')
    item['finish'] = {'normal':'Normal','holo':'Holo','reverse':'Reverse holo'}[normalized]
    item['condition'] = customer_offer_pricing.normalize_condition(item.get('condition'))
    quantity = line.get('quantity',1)
    if type(quantity) is not int or not 1 <= quantity <= receiving.MAX_COPIES:
        raise ledger.LedgerError('Enter a whole number of copies between 1 and 5,000.')
    return buy_in_quotes._printing(dict(item,kind='raw')), quantity


def submit(db,payload,key,*,peer=''):
    buy_in_deals._fields(payload,{'name','email','method','lines'},'the offer request')
    if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{8,160}',key):
        raise ledger.LedgerError('Supply a unique submission key of 8 to 160 characters.')
    name = accounts.valid_name(payload.get('name'))
    email = ledger._text(payload,'email',required=True,limit=254)
    local = email.partition('@')[0]
    if not EMAIL.fullmatch(email) or len(local)>64 or local.startswith('.') or local.endswith('.') or '..' in local:
        raise ledger.LedgerError('Enter a valid email address for the offer.')
    method = payload.get('method')
    if method not in ('cash','store_credit'):
        raise ledger.LedgerError('Choose a cash buyout or store credit.')
    lines = payload.get('lines')
    if not isinstance(lines,list) or not 1 <= len(lines) <= MAX_LINES:
        raise ledger.LedgerError(f'Enter between 1 and {MAX_LINES} card lines.')
    try:
        digest = ledger._digest(payload)
    except (TypeError, ValueError, RecursionError):
        raise ledger.LedgerError('Invalid card list values.') from None
    # A caller retrying after losing the receipt gets the same public acknowledgement even after pricing.
    with _tx(db):
        prior = db.execute('SELECT offer_id,digest FROM customer_offers WHERE submission_key=?',(key,)).fetchone()
        if prior:
            if prior['digest'] != digest:
                raise ledger.LedgerError('This submission key belongs to a different list.',409)
            return dict(offer_id=prior['offer_id'],status='queued')
        now = ledger._now()
        since = ledger._iso((integrations._date(now)-timedelta(hours=1)).isoformat())
        peer_hash = hashlib.sha256(peer.encode()).hexdigest() if peer else ''
        counts = db.execute("""SELECT count(*),coalesce(sum(email=? COLLATE NOCASE),0),
            coalesce(sum(peer_hash=?),0) FROM customer_offers WHERE created_at>=?""",(email,peer_hash,since)).fetchone()
        if counts[0]>=240 or counts[1]>=5 or (peer_hash and counts[2]>=30):
            raise ledger.LedgerError('Too many offer requests. Please try again in an hour.',429)
        items = [_printing(line) for line in lines]
        copies = sum(quantity for _,quantity in items)
        if copies > receiving.MAX_COPIES:
            raise ledger.LedgerError('One offer can contain up to 5,000 copies.')
        offer_id = ledger._id('CO')
        db.execute("""INSERT INTO customer_offers
            (offer_id,submission_key,digest,peer_hash,name,email,method,created_at,status,line_count,copy_count)
            VALUES(?,?,?,?,?,?,?,?,'queued',?,?)""",(offer_id,key,digest,peer_hash,name,email,method,now,len(items),copies))
        db.executemany("INSERT INTO customer_offer_lines(offer_id,line_number,printing,quantity) VALUES(?,?,?,?)",
            [(offer_id,i,ledger._json(p),q) for i,(p,q) in enumerate(items,1)])
        ledger.append_admin_event(db,ACTOR,'customer_offer.submitted',dict(offer_id=offer_id,line_count=len(items),copy_count=copies))
        return dict(offer_id=offer_id,status='queued')


def _row(db,offer_id):
    row = db.execute('SELECT * FROM customer_offers WHERE offer_id=?',(offer_id,)).fetchone()
    if not row:
        raise ledger.LedgerError('Customer offer not found.',404)
    return row


def _summary(db,row):
    out = {k:row[k] for k in ('offer_id','name','email','method','created_at','status','detail','total_cents',
                              'line_count','copy_count','settled_event')}
    notice = customer_offer_mail.status(db,row['offer_id'])
    return dict(out,email_status=notice.get('status') if notice else None,notification=notice)


def _detail(db,row):
    offer = _summary(db,row)
    lines = db.execute("""SELECT line_number,printing,quantity,status,detail,market_cents,market_source,unit_offer_cents,
        quote_id,request_id FROM customer_offer_lines WHERE offer_id=? ORDER BY line_number""",(row['offer_id'],))
    if row['settled_event']:
        event = db.execute('SELECT data FROM events WHERE id=?',(row['settled_event'],)).fetchone()
        offer['deal'] = dict(json.loads(event['data']),event_id=row['settled_event'])
    return dict(offer,lines=[dict(dict(line),printing=json.loads(line['printing'])) for line in lines],
                rates=json.loads(row['rates']) if row['rates'] else None)


def get(db,actor,offer_id):
    accounts.check_role(actor,buy_in_quotes.TEAM)
    with shifts._snapshot(db):
        return _detail(db,_row(db,offer_id))


def listing(db,actor,query=''):
    accounts.check_role(actor,buy_in_quotes.TEAM)
    term = ledger._text({'query':query},'query',limit=254)
    rows = db.execute("""SELECT * FROM customer_offers WHERE ?='' OR instr(lower(offer_id),lower(?))>0
        OR instr(lower(name),lower(?))>0 OR instr(lower(email),lower(?))>0
        ORDER BY CASE status WHEN 'ready' THEN 0 WHEN 'needs_review' THEN 1 WHEN 'researching' THEN 2
                             WHEN 'queued' THEN 3 ELSE 4 END,created_at DESC LIMIT 100""",(term,)*4)
    return dict(offers=[_summary(db,row) for row in rows])


def _update_status(db,offer_id):
    rows = db.execute("SELECT status,detail FROM customer_offer_lines WHERE offer_id=? ORDER BY line_number",(offer_id,)).fetchall()
    statuses = {r['status'] for r in rows}
    if 'needs_review' in statuses:
        status,detail = 'needs_review',next(r['detail'] for r in rows if r['status']=='needs_review')
    elif statuses=={'queued'}:
        status,detail = 'queued',next((r['detail'] for r in rows if r['detail']),'')
    else:
        status,detail = 'researching','Waiting for card price checks.'
    db.execute("UPDATE customer_offers SET status=?,detail=? WHERE offer_id=?",(status,detail,offer_id))


def _finish(db,offer_id):
    if db.execute("SELECT 1 FROM customer_offer_lines WHERE offer_id=? AND status!='priced'",(offer_id,)).fetchone():
        _update_status(db,offer_id)
        return
    row = _row(db,offer_id)
    rates = buy_in_deals.settings(db)
    rate = rates['cash_bps' if row['method']=='cash' else 'credit_bps']
    lines = list(db.execute('SELECT * FROM customer_offer_lines WHERE offer_id=? ORDER BY line_number',(offer_id,)))
    amounts = [buy_in_deals._offer(line['market_cents'],rate) for line in lines]
    total = sum(unit*line['quantity'] for unit,line in zip(amounts,lines))
    if not 0 < total <= 999999999999:
        db.execute("""UPDATE customer_offer_lines SET status='needs_review',detail='The offered total is outside the counter payment range.'
            WHERE offer_id=?""",(offer_id,))
        _update_status(db,offer_id)
        return
    db.executemany('UPDATE customer_offer_lines SET unit_offer_cents=? WHERE offer_id=? AND line_number=?',
                   [(unit,offer_id,line['line_number']) for unit,line in zip(amounts,lines)])
    event = ledger.append_admin_event(db,ACTOR,'customer_offer.ready',dict(offer_id=offer_id,method=row['method'],
        total_cents=total,rates=rates,lines=[dict(quote_id=line['quote_id'],request_id=line['request_id'],
            quantity=line['quantity'],quote_digest=ledger._digest(json.loads(line['quote_evidence']))) for line in lines]))
    db.execute("""UPDATE customer_offers SET status='ready',detail='',rates=?,total_cents=?,ready_event=? WHERE offer_id=?""",
               (ledger._json(rates),total,event,offer_id))
    customer_offer_mail.enqueue(db,_detail(db,_row(db,offer_id)))


def _review_or_retry(db,line,reason,*,retryable):
    status = 'queued' if retryable and line['attempts']<MAX_ATTEMPTS else 'needs_review'
    db.execute("""UPDATE customer_offer_lines SET status=?,detail=?,lease=NULL,lease_until=NULL
        WHERE offer_id=? AND line_number=?""",(status,reason,line['offer_id'],line['line_number']))
    _update_status(db,line['offer_id'])


def _observe(db,line,result):
    if not result['market_cents']:
        _review_or_retry(db,line,'Instinct found no usable price for this printing and condition.',retryable=False)
        return
    # Archive exactly the assigned assistant's observation. Other clients may have since posted checks for this quote.
    result_view = buy_in_quotes._view(db,buy_in_quotes._load(db,line['quote_id']),observed_at=result['observed_at'])
    summary = buy_in_quotes._receipt_summary(result_view)
    summary.update(status='observed',market_cents=result['market_cents'],market_source=result['market_source'],
                   market_inputs=result.get('market_inputs',[]),conditional_evidence=result['evidence'])
    db.execute("""UPDATE customer_offer_lines SET status='priced',detail='',market_cents=?,market_source=?,quote_evidence=?
        WHERE offer_id=? AND line_number=?""",(result['market_cents'],result['market_source'],ledger._json(summary),
                                            line['offer_id'],line['line_number']))
    _finish(db,line['offer_id'])


def prepare_work(db,client_file,origin):
    """Claim at most one provider lookup or apply one completed/expired Instinct check."""
    with _tx(db):
        now = ledger._now()
        configured = env('CUSTOMER_OFFER_INSTINCT_CLIENT','').strip()
        eligible = buy_in_agents.research_clients(db,client_file)
        active = ([ident for ident in eligible if ident==configured] if configured else
                  [ident for ident in eligible if 'instinct' in re.split('[-_]',ident.rsplit(':',1)[-1])])
        completed = db.execute("""SELECT l.*,r.target_id,r.expires_at FROM customer_offer_lines l
            JOIN customer_offers c USING(offer_id) JOIN instinct_research_requests r ON r.id=l.request_id
            WHERE l.status='researching' AND c.status IN ('researching','needs_review')
            AND (r.expires_at<=? OR r.target_id NOT IN (SELECT value FROM json_each(?)) OR EXISTS(
                 SELECT 1 FROM buy_in_observations o JOIN events e ON e.id=o.event_id
                 WHERE o.quote_id=l.quote_id AND o.event_id>r.event_id AND o.observed_at>=r.created_at
                 AND e.actor_id='bot:' || r.target_id))
            ORDER BY c.created_at,l.line_number LIMIT 1""",(now,ledger._json(active))).fetchone()
        if completed:
            result = customer_offer_pricing.result(db,completed['request_id'],completed['quote_id'])
            if result:
                _observe(db,completed,result)
            else:
                _review_or_retry(db,completed,'The Instinct check expired or its assistant was disconnected.',retryable=True)
            return {'action':'advanced'}
        line = db.execute("""SELECT l.* FROM customer_offer_lines l JOIN customer_offers c USING(offer_id)
            WHERE c.status IN ('queued','researching','needs_review') AND
            (l.status='queued' OR (l.status='pricing' AND l.lease_until<=?))
            AND (? OR l.detail!=?) ORDER BY c.created_at,l.line_number LIMIT 1""",(now,bool(active),WAITING)).fetchone()
        if not line:
            return None
        if not active:
            db.execute("""UPDATE customer_offer_lines SET detail=?,status='queued',lease=NULL,lease_until=NULL
                WHERE offer_id=? AND line_number=?""",(WAITING,line['offer_id'],line['line_number']))
            _update_status(db,line['offer_id'])
            return {'action':'advanced'}
        if line['status']=='pricing' and line['attempts']>=MAX_ATTEMPTS:
            _review_or_retry(db,line,'The automatic price check repeatedly timed out.',retryable=False)
            return {'action':'advanced'}
        until = ledger._iso((integrations._date(now)+LEASE).isoformat())
        lease = secrets.token_hex(16)
        db.execute("""UPDATE customer_offer_lines SET status='pricing',detail='',attempts=attempts+1,lease=?,lease_until=?
            WHERE offer_id=? AND line_number=?""",(lease,until,line['offer_id'],line['line_number']))
        _update_status(db,line['offer_id'])
        return dict(action='price',offer_id=line['offer_id'],line_number=line['line_number'],printing=json.loads(line['printing']),
                    target_id=active[0],lease=lease)


def fetch_work(work):
    if work['action']=='price':
        return customer_offer_pricing.snapshot(work['printing'])


def apply_work(db,work,snapshot,origin):
    if work['action']!='price':
        return True
    with _tx(db):
        line = db.execute("""SELECT l.* FROM customer_offer_lines l JOIN customer_offers c USING(offer_id)
            WHERE l.offer_id=? AND l.line_number=? AND l.status='pricing' AND l.lease=?
            AND c.status IN ('researching','needs_review')""",(work['offer_id'],work['line_number'],work['lease'])).fetchone()
        if not line:
            return False
        if not snapshot:
            _review_or_retry(db,line,'The automatic price check could not finish.',retryable=True)
            return True
        quote = buy_in_quotes.save_snapshot(db,ACTOR,*snapshot)
        request_id = instinct_research.save_request(db,ACTOR,[quote['quote_id']],work['target_id'],ledger._now(),quote['expires_at'])
        db.execute("""UPDATE customer_offer_lines SET status='researching',detail='Awaiting Instinct research.',
            quote_id=?,request_id=?,lease=NULL,lease_until=NULL WHERE offer_id=? AND line_number=?""",
            (quote['quote_id'],request_id,line['offer_id'],line['line_number']))
        _update_status(db,line['offer_id'])
        return True


def process_one(db,client_file,origin):
    work = prepare_work(db,client_file,origin)
    if not work:
        return None
    return apply_work(db,work,fetch_work(work),origin)


def pending_deliveries(db):
    return [dict(r) for r in db.execute("""SELECT r.id,r.target_id FROM instinct_research_requests r
        JOIN customer_offer_lines l ON l.request_id=r.id JOIN customer_offers c USING(offer_id)
        JOIN instinct_webhooks h ON h.client_id=r.target_id AND h.url!=''
        WHERE l.status='researching' AND c.status IN ('researching','needs_review') AND r.expires_at>?
        AND (r.delivery='queued' OR (r.delivery IN ('sending','failed') AND coalesce(r.lease_until,'')<=?))
        ORDER BY r.created_at""",(ledger._now(),ledger._now()))]


def retry(db,actor,offer_id):
    accounts.check_role(actor,buy_in_quotes.TEAM)
    with _tx(db):
        if _row(db,offer_id)['status']!='needs_review':
            raise ledger.LedgerError('Only a submission needing review can be retried.',409)
        db.execute("""UPDATE customer_offer_lines SET status='queued',detail='',attempts=0,lease=NULL,lease_until=NULL
            WHERE offer_id=? AND status='needs_review'""",(offer_id,))
        _update_status(db,offer_id)
        ledger.append_admin_event(db,actor,'customer_offer.retried',dict(offer_id=offer_id))
        return _detail(db,_row(db,offer_id))


def decline(db,actor,offer_id,reason=''):
    accounts.check_role(actor,buy_in_quotes.TEAM)
    with _tx(db):
        reason = ledger._text({'reason':reason},'reason',required=True,limit=500)
        row = _row(db,offer_id)
        if row['status']=='declined' and row['detail']==reason:
            return _detail(db,row)
        if row['status'] in ('declined','settled'):
            raise ledger.LedgerError('This offer has already been closed.',409)
        db.execute("UPDATE customer_offers SET status='declined',detail=? WHERE offer_id=?",(reason,offer_id))
        ledger.append_admin_event(db,actor,'customer_offer.declined',dict(offer_id=offer_id,reason=reason))
        customer_offer_mail.cancel(db,offer_id)
        return _detail(db,_row(db,offer_id))


def approve(db,actor,payload,at):
    """Approve the physical cards against the frozen offer, then use normal counter settlement."""
    if not db.in_transaction:
        raise RuntimeError('Approve customer offers through the deal settlement command.')
    accounts.check_role(actor,buy_in_quotes.TEAM)
    buy_in_deals._fields(payload,{'customer_offer','confirm_condition','location','commitment','shift_id'},'the counter approval')
    if payload.get('confirm_condition') is not True:
        raise ledger.LedgerError('Confirm that every physical card matches its offered condition and printing.')
    row = _row(db,ledger._text(payload,'customer_offer',required=True))
    if row['status']!='ready':
        raise ledger.LedgerError('Only a ready customer offer can be approved at the counter.',409)
    if row['method']!='store_credit' and 'commitment' in payload:
        raise ledger.LedgerError('Only store-credit offers issue a voucher.')
    ready = json.loads(db.execute("SELECT data FROM events WHERE id=? AND kind='customer_offer.ready'",
                                  (row['ready_event'],)).fetchone()[0])
    lines,offers,approved = [],[],{}
    stored = list(db.execute('SELECT * FROM customer_offer_lines WHERE offer_id=? ORDER BY line_number',(row['offer_id'],)))
    if (ready['offer_id']!=row['offer_id'] or ready['method']!=row['method'] or ready['total_cents']!=row['total_cents']
            or len(ready['lines'])!=len(stored)):
        raise ledger.LedgerError('The saved offer differs from its pricing record.',409)
    rate = ready['rates']['credit_bps' if row['method']=='store_credit' else 'cash_bps']
    for line,frozen in zip(stored,ready['lines']):
        evidence = json.loads(line['quote_evidence'])
        qid = line['quote_id']
        if (frozen['quote_digest']!=ledger._digest(evidence) or qid!=frozen['quote_id']
                or qid!=evidence['quote_id'] or frozen['quantity']!=line['quantity']):
            raise ledger.LedgerError('The saved card differs from the conditional offer.',409)
        p = evidence['printing']
        market = evidence['market_cents']
        unit = buy_in_deals._offer(market,rate)
        approved[qid] = evidence
        card = {k:p[k] for k in ('name','set_name','number','language','condition','finish','catalog_id')}
        lines.append(dict(card,quantity=line['quantity'],kind='raw',stock_class='used',buy_in_quote_id=qid,
                          buy_in_variant=p.get('variant') or '',price_cents=market,unit_cost_cents=unit))
        offers.append(dict(quote_id=qid,quantity=line['quantity'],market_cents=market,
                           market_source=evidence['market_source'],unit_offer_cents=unit,
                           suggested_market_cents=market,suggested_market_source=evidence['market_source']))
    result = buy_in_deals.book_deal(db,actor,payload,at,row['offer_id'],row['method'],ready['rates'],lines,offers,
                                    approved_quotes=approved,ready_event=row['ready_event'])
    db.execute("UPDATE customer_offers SET status='settled',settled_event=? WHERE offer_id=?",
               (result['event_id'],row['offer_id']))
    customer_offer_mail.cancel(db,row['offer_id'])
    return result
