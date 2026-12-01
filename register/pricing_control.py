"""Optional per-copy pricing controls backed by the same event ledger as sales."""
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import ledger


def init_db(db):
    for kind in ('pricing.rule','pricing.review'):
        name=kind.replace('.','_')
        db.execute(f"""CREATE INDEX IF NOT EXISTS {name}_by_copy ON events(json_extract(data,'$.unit_id'),id)
                       WHERE kind='{kind}'""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS pricing_decision_once ON events(json_extract(data,'$.review_id'))
                  WHERE kind='pricing.decision'""")


def _latest(db, kind, card_id):
    # kind is chosen by the module so SQLite can use the matching partial index.
    return db.execute(f"""SELECT id,data FROM events WHERE kind='{kind}' AND json_extract(data,'$.unit_id')=?
                          ORDER BY id DESC LIMIT 1""",(card_id,)).fetchone()


def rule(db, card_id):
    row=_latest(db,'pricing.rule',card_id)
    if not row:
        return dict(mode='follow',market_source='default',floor_cents=None,max_change_bps=None,revision=0)
    info=json.loads(row['data'])
    return dict(mode=info['mode'],market_source=info.get('market_source','default'),
                floor_cents=info['floor_cents'],max_change_bps=info['max_change_bps'],
                revision=row['id'],reason=info['reason'])


def set_rule(db, actor, p, at):
    card=ledger.get_card(db,ledger._text(p,'card_id',required=True))
    if card['kind'] not in ('raw','graded') or card['status'] not in ('in_stock','held'):
        raise ledger.LedgerError('Choose a card that the store still owns.',409)
    old=rule(db,card['id'])
    if type(p.get('revision')) is not int or p['revision']!=old['revision']:
        raise ledger.LedgerError('The pricing rule changed. Reopen it before saving.',409)
    mode=p.get('mode')
    if mode not in ('follow','fixed'):
        raise ledger.LedgerError('Choose market following or a fixed price.')
    source=p.get('market_source',old['market_source'])
    if source not in ('default','cardmarket_listings') or (source=='cardmarket_listings' and card['kind']!='raw'):
        raise ledger.LedgerError('Lowest listed pricing requires an ungraded card.')
    floor=p.get('floor_cents')
    if floor is not None:
        floor=ledger._money(p,'floor_cents',minimum=1)
    limit=p.get('max_change_bps')
    if limit is not None and (type(limit) is not int or not 1<=limit<=100000):
        raise ledger.LedgerError('Use a change limit from 0.01% to 1000%.')
    if mode=='fixed' and (floor is not None or limit is not None):
        raise ledger.LedgerError('Price limits apply only when following the market.')
    data=dict(unit_id=card['id'],name=card['name'],mode=mode,market_source=source,floor_cents=floor,max_change_bps=limit,
              previous_revision=old['revision'],reason=ledger._text(p,'reason',required=True,limit=600))
    if all(data[k]==old[k] for k in ('mode','floor_cents','max_change_bps','market_source')):
        raise ledger.LedgerError('Choose a different pricing rule.',409)
    event=ledger.append_admin_event(db,actor,'pricing.rule',data,at=at)
    return dict(rule=rule(db,card['id']),event_id=event)


def _reasons(card, amount, current):
    reasons=[]
    floor=current['floor_cents']
    if floor is not None and amount<floor:
        reasons.append('Below the minimum asking price')
    limit=current['max_change_bps']
    if limit is not None and abs(amount-card['price_cents'])*10000>card['price_cents']*limit:
        reasons.append('Exceeds the allowed price change')
    return reasons


def check_quote(db, actor, card, p, observed, at):
    current=rule(db,card['id'])
    if p.get('pricing_rule_revision',0)!=current['revision']:
        raise ledger.LedgerError('The pricing rule changed during import.',409)
    if current['mode']=='fixed':
        raise ledger.LedgerError('Market following is paused for this copy.',409)
    if (p['source']=='cardmarket_listings') != (current['market_source']=='cardmarket_listings'):
        raise ledger.LedgerError('The copy follows a different market source.',409)
    previous=_latest(db,'pricing.review',card['id'])
    if previous:
        seen=json.loads(previous['data'])
        if (seen['rule_revision']==current['revision'] and seen['quote'].get('mapping_event')==p.get('mapping_event')
                and seen['quote']['as_of']>=observed):
            raise ledger.LedgerError('An equal or newer quote was already reviewed for this pricing rule.',409)
    reasons=_reasons(card,p['price_cents'],current)
    if not reasons:
        return None
    quote={k:p[k] for k in ('source','price_cents','reference','expected_provider_id','mapping_event') if k in p}
    quote['as_of']=observed
    record=dict(unit_id=card['id'],name=card['name'],previous_cents=card['price_cents'],priced_at=card['priced_at'],
                rule_revision=current['revision'],reasons=reasons,quote=quote)
    event=ledger.append_admin_event(db,actor,'pricing.review',record,at=at)
    return dict(review_id=event,queued_for_review=True)


def _current(db, info, card, version):
    quote=info['quote']
    provider='cardmarket' if quote['source']=='cardmarket_listings' else quote['source']
    return (card['status']=='in_stock' and card['priced_at']==info['priced_at'] and
            rule(db,card['id'])['revision']==info['rule_revision'] and
            (not ledger.comparable_price_time(card,quote['source']) or card['market_as_of']<quote['as_of']) and
            card[provider+'_id']==quote.get('expected_provider_id',card[provider+'_id']) and
            quote.get('mapping_event',version)==version)


def mapping_revision(db, card_id):
    return db.execute("""SELECT COALESCE(MAX(id),0) FROM events WHERE card_id=?
        AND kind IN ('map_price_source','link_catalog','accept_catalog_mapping','service.returned','grading.corrected')""",(card_id,)).fetchone()[0]


def decide(db, actor, p, at):
    rid=p.get('review_id')
    if type(rid) is not int or not 1<=rid<=2**63-1:
        raise ledger.LedgerError('Choose a pricing review.')
    row=db.execute("SELECT data FROM events WHERE kind='pricing.review' AND id=?",(rid,)).fetchone()
    if not row: raise ledger.LedgerError('Pricing review not found.',404)
    info=json.loads(row[0])
    card=ledger.get_card(db,info['unit_id'])
    decision=p.get('decision')
    if decision not in ('apply','dismiss'): raise ledger.LedgerError('Choose apply or dismiss.')
    reason=ledger._text(p,'reason',required=True,limit=600)
    if _latest(db,'pricing.review',card['id'])['id']!=rid:
        raise ledger.LedgerError('Open the newest quote for this copy.',409)
    q=info['quote']
    if decision=='apply':
        if not _current(db,info,card,mapping_revision(db,card['id'])):
            raise ledger.LedgerError('The copy, price, mapping or rule changed. Review the current intake.',409)
        as_of=datetime.fromisoformat(q['as_of'].replace('Z','+00:00'))
        limit={'cardmarket_listings':1,'cardmarket':3,'cardladder':90}[q['source']]
        if as_of<datetime.fromisoformat(at.replace('Z','+00:00'))-timedelta(days=limit):
            raise ledger.LedgerError('This observation is too old to apply. Import a fresh quote.',409)
    try:
        event=ledger.append_admin_event(db,actor,'pricing.decision',dict(review_id=rid,unit_id=card['id'],
            name=card['name'],decision=decision,reason=reason),at=at)
    except sqlite3.IntegrityError as exc:
        raise ledger.LedgerError('This pricing review was already closed.',409) from exc
    applied=None
    if decision=='apply':
        applied=ledger._price(db,actor,dict(q,card_id=card['id']),at,approved_review=rid)
    return dict(event_id=event,price_event_id=applied['event_id'] if applied else None)


def reviews(db, before=None):
    if before is not None and (not isinstance(before,str) or not before.isdigit() or len(before)>18 or int(before)<1):
        raise ledger.LedgerError('Invalid pricing review cursor.')
    # Return only the newest unresolved quote for each copy. Obsolete candidates
    # remain inspectable in the history and can be dismissed without changing stock.
    rows=db.execute("""SELECT e.id,e.data FROM events e WHERE e.kind='pricing.review' AND e.id<?
        AND e.id=(SELECT MAX(n.id) FROM events n WHERE n.kind='pricing.review' AND
                  json_extract(n.data,'$.unit_id')=json_extract(e.data,'$.unit_id'))
        AND NOT EXISTS (SELECT 1 FROM events d WHERE d.kind='pricing.decision' AND json_extract(d.data,'$.review_id')=e.id)
        ORDER BY e.id DESC LIMIT 41""",(int(before) if before else 2**63-1,)).fetchall()
    result=[]
    for row in rows[:40]:
        info=json.loads(row['data']);card=ledger.get_card(db,info['unit_id'])
        result.append(dict(info,review_id=row['id'],current=_current(db,info,card,mapping_revision(db,card['id'])),
                           current_cents=card['price_cents']))
    return dict(reviews=result,before=str(rows[39]['id']) if len(rows)>40 else None)


def coverage(db, params):
    """Classify current sellable singles by the evidence supporting their actual asking price."""
    from integrations import RAW_FINISH_FIELDS
    category=params.get('category',[''])[0]
    query=ledger._text({'q':params.get('q',[''])[0]},'q',limit=120)
    names=('fixed','unmapped','variant','awaiting','stale','following')
    if category and category not in names:
        raise ledger.LedgerError('Choose a pricing coverage filter.')
    raw=params.get('offset',['0'])[0]
    if not isinstance(raw,str) or not raw.isdigit() or len(raw)>8:
        raise ledger.LedgerError('Invalid pricing coverage page.')
    offset=int(raw)
    now=datetime.now(timezone.utc)
    raw_at=(now-timedelta(days=3)).isoformat(timespec='microseconds').replace('+00:00','Z')
    listing_at=(now-timedelta(days=1)).isoformat(timespec='microseconds').replace('+00:00','Z')
    slab_at=(now-timedelta(days=90)).isoformat(timespec='microseconds').replace('+00:00','Z')
    finishes=','.join('?' for _ in RAW_FINISH_FIELDS)
    query_sql=f"""WITH copies AS (
        SELECT c.id,c.name,c.set_name,c.number,c.kind,c.location,c.price_cents,c.price_source,c.market_as_of,
        CASE WHEN json_extract(rule.data,'$.mode')='fixed' THEN 'fixed'
             WHEN c.kind='raw' AND c.cardmarket_id='' OR c.kind='graded' AND c.cardladder_id='' THEN 'unmapped'
             WHEN json_extract(rule.data,'$.market_source')='cardmarket_listings' THEN
                  CASE WHEN c.price_source<>'cardmarket_listings' OR c.market_as_of='' THEN 'awaiting'
                       WHEN c.market_as_of<? THEN 'stale' ELSE 'following' END
             WHEN c.kind='raw' AND (lower(trim(c.finish)) NOT IN ({finishes})
                  OR (c.raw_factor_bps IS NULL AND (lower(trim(c.condition)) NOT IN ('near mint','nm')
                      OR lower(trim(c.language)) NOT IN ('english','en')))) THEN 'variant'
             WHEN c.price_source NOT IN ('cardmarket','cardladder') OR c.market_as_of='' THEN 'awaiting'
             WHEN c.market_as_of < CASE WHEN c.kind='graded' THEN ? ELSE ? END THEN 'stale'
             ELSE 'following' END AS coverage
        FROM cards c LEFT JOIN events rule ON rule.id=(SELECT MAX(id) FROM events
          WHERE kind='pricing.rule' AND json_extract(data,'$.unit_id')=c.id)
        WHERE c.status='in_stock' AND c.kind IN ('graded','raw')
        AND (?='' OR instr(lower(c.name||' '||c.set_name||' '||c.id||' '||c.number||' '||c.location),lower(?))>0)) """
    args=[listing_at,*RAW_FINISH_FIELDS,slab_at,raw_at,query,query]
    counts={k:0 for k in names}
    counts.update(dict(db.execute(query_sql+'SELECT coverage,COUNT(*) FROM copies GROUP BY coverage',args)))
    data=db.execute(query_sql+"""SELECT * FROM copies WHERE ?='' OR coverage=?
                     ORDER BY name COLLATE NOCASE,id LIMIT 41 OFFSET ?""",[*args,category,category,offset]).fetchall()
    return dict(counts=counts,items=[dict(row) for row in data[:40]],next_offset=offset+40 if len(data)>40 else None)
