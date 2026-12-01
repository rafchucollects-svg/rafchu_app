"""Two-person physical transfers with independently confirmed arrivals and investigated losses."""
from contextlib import contextmanager
import json
import re

import ledger
import shop_locations
import stock_holds


MAX_COPIES = 250
PAGE_SIZE = 40
_STAGES = {
    'transfer.dispatched':'in_transit','transfer.received':'arrived','transfer.returned':'returned','transfer.missing':'missing',
    'request_writeoff':'loss_review','reject_writeoff':'missing','writeoff':'written_off',
}


def init_db(db):
    db.executescript("""
        CREATE UNIQUE INDEX IF NOT EXISTS transfer_opening ON events(json_extract(data,'$.transfer_id'))
            WHERE kind='transfer.sent';
        CREATE INDEX IF NOT EXISTS transfer_board ON events(id) WHERE kind='transfer.sent';
        CREATE INDEX IF NOT EXISTS transfer_activity ON events(json_extract(data,'$.transfer_id'),id)
            WHERE json_extract(data,'$.transfer_id') IS NOT NULL;
        CREATE UNIQUE INDEX IF NOT EXISTS transfer_receipt ON events(json_extract(data,'$.transfer_id'),card_id)
            WHERE kind='transfer.received';
    """)


@contextmanager
def _read(db):
    owns = not db.in_transaction
    if owns:
        db.execute('BEGIN')
    try:
        yield
        if owns:
            db.commit()
    except BaseException:
        if owns:
            db.rollback()
        raise


def _id(value):
    if not isinstance(value,str) or not re.fullmatch(r'TR-[0-9A-F]{16}',value.strip().upper()):
        raise ledger.LedgerError('Choose a valid transfer manifest.')
    return value.strip().upper()


def _scans(p):
    values = p.get('card_ids')
    if not isinstance(values,list) or not 1 <= len(values) <= MAX_COPIES:
        raise ledger.LedgerError(f'Scan between one and {MAX_COPIES} physical copy labels.')
    ids = []
    for value in values:
        if not isinstance(value,str) or not re.fullmatch(ledger.SKU_PATTERN,value.strip().upper()):
            raise ledger.LedgerError('Every scanned item needs an individual Keep copy ID.')
        ids.append(value.strip().upper())
    if len(set(ids)) != len(ids):
        raise ledger.LedgerError('A copy was scanned twice. Review the duplicate label.')
    return ids


def listing(db, status='open', before=None):
    if status not in ('open','history','all'):
        raise ledger.LedgerError('Choose open transfers, completed transfers, or all transfers.')
    where = ["e.kind='transfer.sent'"]
    args = []
    if before is not None:
        if isinstance(before,str) and re.fullmatch(r'[1-9][0-9]{0,18}',before):
            before = int(before)
        if type(before) is not int or not 0 < before < (1 << 63):
            raise ledger.LedgerError('Invalid transfer page cursor.')
        where.append('e.id<?')
        args.append(before)
    held = """(SELECT COUNT(*) FROM cards c WHERE c.hold_key='transfer:'||json_extract(e.data,'$.transfer_id')
              AND c.status='held')"""
    if status != 'all':
        where.append(held + ('>0' if status == 'open' else '=0'))
    query = """SELECT e.id AS event_id,json_extract(e.data,'$.transfer_id') AS id,
        json_extract(e.data,'$.source') AS source,json_extract(e.data,'$.destination') AS destination,
        json_extract(e.data,'$.reference') AS reference,json_array_length(e.data,'$.copies') AS total,
        e.actor_name AS sender,e.created_at AS sent_at,""" + held + " AS outstanding FROM events e WHERE "
    rows = [dict(r) for r in db.execute(query + ' AND '.join(where) + ' ORDER BY e.id DESC LIMIT ?',(*args,PAGE_SIZE+1))]
    return {'transfers':rows[:PAGE_SIZE],'next_before':rows[PAGE_SIZE-1]['event_id'] if len(rows)>PAGE_SIZE else None}


def details(db, transfer_id):
    transfer_id = _id(transfer_id)
    with _read(db):
        opening = db.execute("""SELECT id,data,actor_id,actor_name,created_at FROM events WHERE kind='transfer.sent'
            AND json_extract(data,'$.transfer_id')=?""",(transfer_id,)).fetchone()
        if not opening:
            raise ledger.LedgerError('Transfer manifest not found.',404)
        data = json.loads(opening['data'])
        items = {item['card_id']:dict(item,status='in_transit',history=[]) for item in data['copies']}
        changes = db.execute("""SELECT id,kind,card_id,actor_id,actor_name,created_at,
            json_extract(data,'$.reason') AS reason,json_extract(data,'$.resolution_reason') AS resolution_reason,
            json_extract(data,'$.request.id') AS request_id FROM events
            WHERE json_extract(data,'$.transfer_id')=? AND card_id IS NOT NULL ORDER BY id""",(transfer_id,))
        for event in changes:
            kind = event['kind']
            if kind not in _STAGES:
                continue
            item = items.get(event['card_id'])
            if item is None:
                raise ledger.LedgerError('Transfer activity differs from the signed-out manifest.',409)
            item['status'] = _STAGES[kind]
            detail = dict(event)
            detail['reason'] = detail.pop('resolution_reason') or detail['reason']
            item['history'].append(detail)
            if event['request_id']:
                item['request_id'] = event['request_id']
        counts = {state:0 for state in _STAGES.values()}
        for item in items.values():
            counts[item['status']] += 1
        return {'id':transfer_id,'event_id':opening['id'],'source':data['source'],'destination':data['destination'],
                'reference':data['reference'],'sender_id':opening['actor_id'],'sender':opening['actor_name'],
                'sent_at':opening['created_at'],'counts':counts,'total':len(items),
                'outstanding':len(items)-counts['arrived']-counts['returned']-counts['written_off'],'copies':list(items.values())}


def send(db, actor, p, at):
    source = ledger._text(p,'source',required=True)
    destination = ledger._text(p,'destination',required=True)
    reference = ledger._text(p,'reference',required=True,limit=160)
    if shop_locations.key(source) == shop_locations.key(destination):
        raise ledger.LedgerError('Choose a destination different from the source.')
    ids = _scans(p)
    copies = []
    for sku in ids:
        card = ledger._available(db,{'card_id':sku})
        if shop_locations.key(card['location']) != shop_locations.key(source):
            raise ledger.LedgerError(f"{sku} is recorded at {card['location']}. Check the scanned source.",409)
        copies.append({'card_id':sku,'name':card['name']})
    transfer_id = ledger._id('TR')
    key = 'transfer:'+transfer_id
    context = dict(transfer_id=transfer_id,source=source,destination=destination,reference=reference)
    event = ledger.append_admin_event(db,actor,'transfer.sent',dict(context,copies=copies),at=at)
    for item in copies:
        stock_holds.hold_copy(db,actor,item['card_id'],key,at,'transfer.dispatched',context)
    return {'transfer_id':transfer_id,'event_id':event,'dispatched':ids}


def _selection(db, p, allowed):
    manifest = details(db,p.get('transfer_id'))
    ids = _scans(p)
    items = {item['card_id']:item for item in manifest['copies']}
    key = 'transfer:'+manifest['id']
    for sku in ids:
        if sku not in items or items[sku]['status'] not in allowed:
            raise ledger.LedgerError(f'{sku} is not an eligible outstanding copy on this transfer.',409)
        card = ledger.get_card(db,sku)
        if card['status'] != 'held' or card.get('hold_key') != key:
            raise ledger.LedgerError(f'{sku} has different custody. Review its audit history.',409)
    return manifest,ids,key


def _context(manifest):
    return {'transfer_id':manifest['id'],'source':manifest['source'],'destination':manifest['destination'],
            'reference':manifest['reference'],'sender_id':manifest['sender_id']}


def receive(db, actor, p, at):
    return _confirm_arrival(db,actor,p,at,returned=False)


def return_to_source(db, actor, p, at):
    return _confirm_arrival(db,actor,p,at,returned=True)


def _confirm_arrival(db, actor, p, at, *, returned):
    manifest,ids,key = _selection(db,p,{'in_transit','missing'})
    if actor['id'] == manifest['sender_id']:
        raise ledger.LedgerError('A different named operator must receive this transfer.',403)
    place = 'source' if returned else 'destination'
    location = ledger._text(p,place,required=True)
    if shop_locations.key(location) != shop_locations.key(manifest[place]):
        raise ledger.LedgerError(f'The scanned copies must be received at the manifest {place}.',409)
    context = _context(manifest)
    result = 'returned' if returned else 'received'
    if returned:
        context['reason'] = ledger._text(p,'reason',required=True,limit=600)
    events = []
    for sku in ids:
        if not returned:
            db.execute('UPDATE cards SET location=? WHERE id=?',(manifest['destination'],sku))
        received = stock_holds.release_copy(db,actor,sku,key,at,'transfer.'+result,context)
        events.append(received['event_id'])
    return {'transfer_id':manifest['id'],result:ids,'outstanding':manifest['outstanding']-len(ids),'event_ids':events}


def flag(db, actor, p, at):
    manifest,ids,_ = _selection(db,p,{'in_transit'})
    reason = ledger._text(p,'reason',required=True,limit=600)
    context = dict(_context(manifest),reason=reason)
    events = []
    for sku in ids:
        card = ledger.get_card(db,sku)
        db.execute('UPDATE cards SET updated_at=? WHERE id=?',(at,sku))
        card['updated_at'] = at
        events.append(ledger._record(db,actor,'transfer.missing',context,at,card))
    return {'transfer_id':manifest['id'],'flagged':ids,'event_ids':events}


def investigate(db, actor, p, at):
    manifest,ids,key = _selection(db,p,{'missing'})
    reason = ledger._text(p,'reason',required=True,limit=600)
    requests = []
    for sku in ids:
        result = ledger._request_writeoff(db,actor,{'card_id':sku,'reason':reason},at,held_for=key)
        requests.append({'card_id':sku,'request_id':result['request']['id'],'event_id':result['event_id']})
    return {'transfer_id':manifest['id'],'requests':requests}
