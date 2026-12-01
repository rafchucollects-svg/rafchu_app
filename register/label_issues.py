"""Named requests for inventory label sheets, including the prior issue of every serial."""
import json
import re

import labels
import ledger


LIMIT = 120
LAYOUT = labels.LAYOUT


def init_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS label_print_units (
            card_id TEXT NOT NULL REFERENCES cards(id), event_id INTEGER NOT NULL REFERENCES events(id),
            position INTEGER NOT NULL CHECK(position>=0), request_no INTEGER NOT NULL CHECK(request_no>0),
            stock_event INTEGER NOT NULL REFERENCES events(id),
            PRIMARY KEY(card_id,event_id), UNIQUE(event_id,position), UNIQUE(card_id,request_no)
        ) WITHOUT ROWID;
        CREATE TRIGGER IF NOT EXISTS save_print_members AFTER INSERT ON events WHEN NEW.kind='labels.request' BEGIN
            INSERT INTO label_print_units(card_id,event_id,position,request_no,stock_event)
            SELECT json_extract(j.value,'$.card_id'),NEW.id,j.key,json_extract(j.value,'$.request_no'),
                   json_extract(j.value,'$.stock_event') FROM json_each(NEW.data,'$.copies') j;
        END;
        CREATE TRIGGER IF NOT EXISTS immutable_print_members BEFORE UPDATE ON label_print_units BEGIN
            SELECT RAISE(ABORT,'Immutable label issue');
        END;
        CREATE TRIGGER IF NOT EXISTS retained_print_members BEFORE DELETE ON label_print_units BEGIN
            SELECT RAISE(ABORT,'Immutable label issue');
        END;
    """)


def prior(db, ids):
    rows = db.execute("""WITH last AS (
        SELECT card_id,max(event_id) event_id FROM label_print_units WHERE card_id IN (SELECT value FROM json_each(?))
        GROUP BY card_id)
        SELECT u.card_id,u.event_id,u.request_no,e.actor_name,e.created_at FROM last
        JOIN label_print_units u ON u.card_id=last.card_id AND u.event_id=last.event_id
        JOIN events e ON e.id=u.event_id""",(json.dumps(ids),))
    return {r['card_id']:dict(r) for r in rows}


def outdated_sticker(db, card):
    row=db.execute("""SELECT u.event_id,u.stock_event,json_extract(e.data,'$.layout') layout,
            json_extract(e.data,'$.copies['||u.position||'].label_hash') requested_hash
        FROM label_print_units u JOIN events e ON e.id=u.event_id
        WHERE u.card_id=? ORDER BY u.event_id DESC LIMIT 1""",(card['id'],)).fetchone()
    if not row:
        return None
    missing_class = card.get('stock_class') and row['layout'] != labels.LAYOUT
    if not missing_class and labels.identity_hash(card,row['layout'])==row['requested_hash']:
        return None
    previous=db.execute("SELECT json_extract(data,'$.card') FROM events WHERE id=?",(row['stock_event'],)).fetchone()
    return dict(event_id=row['event_id'],description=labels.description(json.loads(previous[0]),row['layout']))


def request(db, actor, payload, at):
    if not db.in_transaction:
        raise RuntimeError('Request label printing through the register')
    if payload.get('layout')!=LAYOUT:
        raise ledger.LedgerError('The sticker layout changed. Reopen the sheet before printing.',409)
    copies = payload.get('copies')
    if not isinstance(copies,list) or not 1<=len(copies)<=LIMIT or not all(isinstance(c,dict) for c in copies):
        raise ledger.LedgerError(f'Choose between one and {LIMIT} inventory labels.')
    ids = [c.get('card_id') for c in copies]
    if any(not isinstance(s,str) or not re.fullmatch(ledger.SKU_PATTERN,s) for s in ids) or len(set(ids))!=len(ids):
        raise ledger.LedgerError('Choose each valid inventory ID once per sheet.')
    note = ledger._text(payload,'note',limit=300)
    previous = prior(db,ids)
    snapshots = {r['card_id']:r for r in db.execute("""SELECT e.id,e.card_id,e.data FROM json_each(?) j
        JOIN events e ON e.id=(SELECT max(id) FROM events WHERE card_id=j.value)""",(json.dumps(ids),))}
    reviewed = []
    for c in copies:
        sku = c['card_id']
        if sku not in snapshots:
            raise ledger.LedgerError('A selected inventory record is unavailable.',404)
        last = previous.get(sku,{})
        if type(c.get('last_request')) is not int or c['last_request']!=last.get('event_id',0):
            raise ledger.LedgerError('A label request changed. Reload the sheet to review its latest issue.',409)
        row = snapshots[sku]
        digest = labels.identity_hash(json.loads(row['data'])['card'])
        if c.get('label_hash')!=digest:
            raise ledger.LedgerError('Inventory label details changed. Reload the sheet before printing.',409)
        reviewed.append(dict(card_id=sku,stock_event=row['id'],label_hash=digest,
                             prior_event=c['last_request'],request_no=last.get('request_no',0)+1))
    repeat = sum(c['request_no']>1 for c in reviewed)
    event = ledger.append_admin_event(db,actor,'labels.request',
        dict(layout=LAYOUT,copies=reviewed,quantity=len(reviewed),previously_requested=repeat,note=note),at=at)
    return dict(event_id=event,quantity=len(reviewed),previously_requested=repeat,created_at=at,actor_name=actor['name'])


def print_ready(db, actor, event):
    """Check a named receipt against current label issues and printable identities in one database snapshot."""
    rows = db.execute("""SELECT request.actor_id,json_extract(request.data,'$.layout') AS layout,entry.value AS reviewed,
        (SELECT max(event_id) FROM label_print_units WHERE card_id=json_extract(entry.value,'$.card_id')) AS last_issue,
        stock.id AS latest_stock,
        CASE WHEN stock.id<>json_extract(entry.value,'$.stock_event') THEN json_extract(stock.data,'$.card') END AS card
        FROM events request JOIN json_each(request.data,'$.copies') entry
        LEFT JOIN events stock ON stock.id=(SELECT max(id) FROM events WHERE card_id=json_extract(entry.value,'$.card_id'))
        WHERE request.id=? AND request.kind='labels.request'""",(event,)).fetchall()
    if not rows:
        raise ledger.LedgerError('This label print receipt is unavailable. Reopen the sheet.',404)
    if rows[0]['actor_id'] != actor['id']:
        raise ledger.LedgerError('Reopen the sheet under the operator who requested the print.',403)
    if rows[0]['layout']!=LAYOUT:
        raise ledger.LedgerError('The sticker layout changed. Reopen the sheet before printing.',409)
    for row in rows:
        if row['last_issue']!=event:
            raise ledger.LedgerError('A newer print request exists for this sheet. Reload it before requesting another print.',409)
        copy=json.loads(row['reviewed'])
        if row['latest_stock'] is None or (row['latest_stock']!=copy['stock_event'] and
                (not row['card'] or labels.identity_hash(json.loads(row['card']))!=copy['label_hash'])):
            raise ledger.LedgerError('Inventory label details changed after this request. Reload the sheet before printing.',409)
    return {'event_id':event,'quantity':len(rows),'ready':True}


def verify(db):
    """Check each printed identity, previous request and lookup against the committed sheet."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='label_print_units'").fetchone():
        evidence=db.execute("SELECT 1 FROM events WHERE kind='labels.request' LIMIT 1").fetchone()
        return 'Label print evidence is missing its lookup.' if evidence else None
    members = iter(db.execute("""SELECT u.*,s.card_id evidence_card,s.data snapshot,
        (SELECT max(id) FROM events WHERE card_id=u.card_id AND id<u.event_id) latest_stock_event
        FROM label_print_units u JOIN events s ON s.id=u.stock_event ORDER BY u.event_id,u.position"""))
    last = {}
    for row in db.execute("SELECT id,actor_role,card_id,data FROM events WHERE kind='labels.request' ORDER BY id"):
        event = row['id']
        error = f'Label print evidence differs at event {event}.'
        data = json.loads(row['data'])
        copies = data.get('copies')
        if (row['actor_role'] not in ('owner','manager','staff') or row['card_id'] is not None or data.get('layout') not in labels.SUPPORTED_LAYOUTS
                or not isinstance(copies,list) or not 1<=len(copies)<=LIMIT or len(copies)!=data.get('quantity')
                or not isinstance(data.get('note'),str) or len(data['note'])>300):
            return error
        seen = set()
        repeats = 0
        for pos,copy in enumerate(copies):
            member = next(members,None)
            if not isinstance(copy,dict) or not member:
                return error
            sku = copy.get('card_id')
            if not isinstance(sku,str) or sku in seen:
                return error
            seen.add(sku)
            prior_event, prior_no = last.get(sku,(0,0))
            if (copy.get('prior_event')!=prior_event or copy.get('request_no')!=prior_no+1 or member['card_id']!=sku
                    or member['event_id']!=event or member['position']!=pos or member['request_no']!=prior_no+1
                    or member['stock_event']!=copy.get('stock_event') or member['evidence_card']!=sku
                    or member['stock_event']!=member['latest_stock_event']
                    or labels.identity_hash(json.loads(member['snapshot'])['card'],data['layout'])!=copy.get('label_hash')):
                return error
            last[sku]=(event,prior_no+1)
            repeats+=bool(prior_no)
        if data.get('previously_requested')!=repeats:
            return error
    if next(members,None) is not None:
        return 'Label print lookup differs from the ledger.'
    return None
