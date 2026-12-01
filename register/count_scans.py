"""Durable physical count observations. Stock and valuation change in separate actions."""
import json
import re

import ledger
import shop_locations
import stocktake_quantities


MAX_BATCH = 250
MAX_SCANS = 100000
PAGE_SIZE = 20
AUDIT_KINDS = frozenset(('start_stocktake','scan_stocktake','stocktake','stocktake.late_scan',stocktake_quantities.KIND))


def init_db(conn):
    conn.execute("""CREATE INDEX IF NOT EXISTS scans_by_stocktake
        ON events(json_extract(data,'$.stocktake_id'),id) WHERE kind='scan_stocktake'""")
    conn.execute("""CREATE INDEX IF NOT EXISTS late_scans_by_stocktake
        ON events(json_extract(data,'$.stocktake_id'),id) WHERE kind='stocktake.late_scan'""")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS late_scan_source
        ON events(actor_id,json_extract(data,'$.source_key')) WHERE kind='stocktake.late_scan'""")


_SCAN_EVENTS = "kind='scan_stocktake' AND json_extract(data,'$.stocktake_id')=?"
_LATE_EVENTS = "kind='stocktake.late_scan' AND json_extract(data,'$.stocktake_id')=?"


def _count(conn, count_id, *, opening=False):
    if not isinstance(count_id, str) or not re.fullmatch(r"CT-[0-9A-F]{16}", count_id):
        raise ledger.LedgerError("Invalid stocktake ID.")
    if opening:
        sql = """SELECT t.id,t.location,t.reference,t.status,json_array_length(t.expected_ids) AS expected_count,
            COALESCE(json_array_length(e.data,'$.paid_awaiting_handover_ids'),0) AS paid_awaiting_handover_count
            FROM stocktakes t LEFT JOIN events e ON e.id=t.start_event+1 AND e.kind='start_stocktake' WHERE t.id=?"""
    else:
        # A scan write only needs the current session state. Long opening lists stay out
        # of the write transaction when several operators are scanning concurrently.
        sql = "SELECT id,status FROM stocktakes WHERE id=?"
    row = conn.execute(sql,(count_id,)).fetchone()
    if not row:
        raise ledger.LedgerError("Stocktake not found.",404)
    return dict(row)


def _latest(conn, count_id, *, late=False):
    row = conn.execute("SELECT id,json_extract(data,'$.scan_total') FROM events WHERE " +
                       (_LATE_EVENTS if late else _SCAN_EVENTS) + " ORDER BY id DESC LIMIT 1", (count_id,)).fetchone()
    return tuple(row) if row else (0,0)


def _scan_ids(codes):
    if not isinstance(codes,list) or not 1 <= len(codes) <= MAX_BATCH:
        raise ledger.LedgerError(f"Save between one and {MAX_BATCH} scans at a time.")
    scanned = []
    for value in codes:
        code = ledger._text({"code":value}, "code", required=True, limit=80).upper()
        if len(code)>80 or any(c.isspace() for c in code) or "/" in code or "?" in code:
            raise ledger.LedgerError("Use the copy ID printed on the sticker. Scan URLs through the till.")
        scanned.append(code)
    return scanned


def record(conn, actor, payload, at):
    if not conn.in_transaction:
        raise RuntimeError("Record count observations through the stock ledger")
    count_id = ledger._text(payload,"stocktake_id",required=True).upper()
    count = _count(conn,count_id)
    if count["status"] != "open":
        raise ledger.LedgerError("This stocktake is closed. These new scans were not recorded.",409)
    scanned = _scan_ids(payload.get("card_ids"))
    stocktake_quantities.check_individual_scans(conn,count_id,scanned)
    _, previous = _latest(conn,count_id)
    total = previous + len(scanned)
    if total > MAX_SCANS:
        raise ledger.LedgerError(f"A stocktake can contain up to {MAX_SCANS:,} individual scans.")
    event = ledger._record(conn,actor,"scan_stocktake",{
        "stocktake_id":count_id, "card_ids":scanned, "scan_total":total},at)
    return {"stocktake_id":count_id,"event_id":event,"accepted":len(scanned),"total_scans":total}


def record_late(conn, actor, payload, at):
    if not conn.in_transaction:
        raise RuntimeError("Record late observations through the stock ledger")
    count_id=ledger._text(payload,'stocktake_id',required=True).upper()
    if _count(conn,count_id)['status']!='completed':
        raise ledger.LedgerError('This count is still open. Save the scans in its active session.',409)
    codes=_scan_ids(payload.get('card_ids'))
    source_key=ledger._text(payload,'source_key',required=True,limit=255)
    queued=ledger._iso(ledger._text(payload,'queued_at',required=True,limit=48)) if payload.get('queued_at') is not None else None
    prior=conn.execute("""SELECT id,data FROM events WHERE kind='stocktake.late_scan' AND actor_id=?
        AND json_extract(data,'$.source_key')=?""",(actor['id'],source_key)).fetchone()
    if prior:
        evidence=json.loads(prior['data'])
        if (evidence['stocktake_id'],evidence['card_ids'],evidence['queued_at'])!=(count_id,codes,queued):
            raise ledger.LedgerError('The device batch already identifies different late observations.',409)
        return dict(stocktake_id=count_id,event_id=prior['id'],observations=len(codes),status='late')

    original=conn.execute('SELECT response FROM commands WHERE actor_id=? AND key=?',(actor['id'],source_key)).fetchone()
    if original:
        response=json.loads(original['response'])
        event=conn.execute("SELECT data FROM events WHERE id=? AND kind='scan_stocktake' AND actor_id=?",
                           (response.get('event_id') if isinstance(response,dict) else None,actor['id'])).fetchone()
        saved=json.loads(event['data']) if event else {}
        if saved.get('stocktake_id')!=count_id or saved.get('card_ids')!=codes:
            raise ledger.LedgerError('The original scan receipt belongs to different work. Review the waiting scans.',409)
        return dict(stocktake_id=count_id,event_id=response['event_id'],observations=len(codes),status='already_counted')
    _,total=_latest(conn,count_id,late=True)
    event=ledger._record(conn,actor,'stocktake.late_scan',dict(stocktake_id=count_id,card_ids=codes,source_key=source_key,
                         queued_at=queued,scan_total=total+len(codes)),at)
    return dict(stocktake_id=count_id,event_id=event,observations=len(codes),status='late')


def for_finish(conn, count_id, values, payload):
    """Combine every saved staff observation with legacy one-shot count submissions."""
    if values:
        normalized = [ledger._text({'id':code},'id',required=True,limit=80).upper() for code in values]
        stocktake_quantities.check_individual_scans(conn,count_id,normalized)
    revision, total = _latest(conn,count_id)
    if "scan_revision" in payload:
        expected = payload["scan_revision"]
        if type(expected) is not int or expected < 0:
            raise ledger.LedgerError("Invalid stocktake scan revision.")
        quantity_revision,_ = stocktake_quantities.observations(conn,count_id)
        if expected != max(revision,quantity_revision):
            raise ledger.LedgerError("New scans arrived after your review. Refresh the count and confirm again.",409)
    if not revision:
        return values
    if total + len(values) > MAX_SCANS:
        raise ledger.LedgerError("The combined scans exceed the stocktake limit.")
    merged = []
    for row in conn.execute("SELECT json_extract(data,'$.card_ids') FROM events WHERE " +
                            _SCAN_EVENTS + " ORDER BY id",(count_id,)):
        merged.extend(json.loads(row[0]))
    return merged + values


def physical_changes(conn, start_event, location, relevant, paid):
    """Recognize committed custody changes at the site whose shelves were counted."""
    here = shop_locations.key(location)
    changed = set()
    rows = conn.execute("""SELECT card_id,kind,json_extract(data,'$.card.location') AS site,
        CASE WHEN kind='service.sent' THEN json_extract(data,'$.before.location')
             ELSE json_extract(data,'$.from_location') END AS source FROM events WHERE id>?
        AND kind IN ('receive','sell','writeoff','return_sale','move','transfer.dispatched',
                     'transfer.received','transfer.returned','service.sent','service.returned','package.opened','package.created')
        AND (kind<>'writeoff' OR json_extract(data,'$.transfer_id') IS NULL)""",(start_event,))
    for row in rows:
        sku = row['card_id']
        if sku not in relevant or (row['kind']=='sell' and sku in paid):
            continue
        # A plain move records both ends. Transfer legs have their own source
        # dispatch and destination receipt. Writing off a lost parcel leaves
        # its last known origin on the record without moving it back there.
        if shop_locations.key(row['site'])==here or (row['kind'] in ('move','service.sent') and shop_locations.key(row['source'])==here):
            changed.add(sku)
    return changed


def _cursor(value, allow_zero=False):
    if value is None:
        return None
    if not re.fullmatch(r"[0-9]{1,18}",str(value)) or (not allow_zero and int(value)<1):
        raise ledger.LedgerError("Invalid scan history cursor.")
    return int(value)


def verify_event(record, sessions):
    """Reconcile operator observations with the opening snapshot and reported discrepancies."""
    kind,data = record['kind'],record['data']
    error = f"Stocktake scan evidence differs at event {record['id']}."
    if kind=='start_stocktake':
        count = data['stocktake']
        paid = data.get('paid_awaiting_handover_ids',[])
        if (count['id'] in sessions or not isinstance(paid,list) or len(set(paid))!=len(paid)
                or (paid and not set(paid).issubset(count['expected_ids']))):
            return error
        sessions[count['id']] = dict(start=count['start_event'],location=count['location'],creator=count['created_by'],
                                     expected=ledger._digest(count['expected_ids']),total=0,seen=set(),repeated=set())
        return None
    if kind==stocktake_quantities.KIND:
        state = sessions.get(data['stocktake_id'])
        ids,quantity,sku = data['unit_ids'],data['quantity'],data['sku']
        if (not state or state.get('closed') or record['actor_role'] not in ('owner','manager','staff')
                or not isinstance(sku,str) or not isinstance(ids,list) or ids != sorted(set(ids))
                or (quantity is not None and (type(quantity) is not int or not 0<=quantity<=MAX_SCANS))):
            return error
        groups = state.setdefault('quantities',{})
        if quantity is None:
            if ids or sku not in groups:
                return error
            groups.pop(sku)
        else:
            groups[sku]=(ids,quantity)
        return None
    if kind=='scan_stocktake':
        state = sessions.get(data['stocktake_id'])
        batch = data['card_ids']
        if (state is None or state.get('closed') or not isinstance(batch,list) or not 1<=len(batch)<=MAX_BATCH
                or record['actor_role'] not in ('owner','manager','staff') or type(data['scan_total']) is not int
                or data['scan_total']!=state['total']+len(batch) or data['scan_total']>MAX_SCANS):
            return error
        state['total']=data['scan_total']
        for code in batch:
            if not isinstance(code,str) or not 1<=len(code)<=80 or code!=code.upper() or any(
                    ch.isspace() or ch in '/?' or ord(ch)<32 or ord(ch)==127 for ch in code):
                return error
            if code in state['seen']:
                state['repeated'].add(code)
            state['seen'].add(code)
        return None
    if kind=='stocktake':
        count = data['stocktake']
        state = sessions.pop(count['id'],None)
        if state and state.get('closed'):
            return error
        sessions[count['id']]={'closed':True,'late_total':0,'sources':set()}
        # Older single-submission counts carried no individually saved batches.
        if not state or not (state['total'] or state.get('quantities') or data.get('quantity_counts')):
            return None
        if (count['status']!='completed' or count['start_event']!=state['start'] or count['location']!=state['location']
                or count['created_by']!=state['creator'] or ledger._digest(count['expected_ids'])!=state['expected']):
            return error
        fields = ('card_ids','missing_ids','unexpected_ids','changed_ids','duplicate_ids')
        if any(not isinstance(count[k],list) or len(set(count[k]))!=len(count[k]) for k in fields):
            return error
        seen,missing,unexpected,changed,duplicates = (set(count[k]) for k in fields)
        expected = set(count['expected_ids'])
        covered,summary = set(),[]
        for sku,(ids,quantity) in sorted(state.get('quantities',{}).items()):
            group = set(ids)
            if not group.issubset(expected) or group.intersection(covered|seen|changed):
                return error
            covered.update(ids)
            summary.append(dict(sku=sku,counted=quantity,expected=len(ids),difference=quantity-len(ids)))
        if summary!=data.get('quantity_counts',[]) or [q['sku'] for q in summary if q['difference']]!=count.get('quantity_skus',[]):
            return error
        if (not state['seen'].issubset(seen) or not state['repeated'].issubset(duplicates) or not duplicates.issubset(seen)
                or missing!=expected-seen-changed-covered or unexpected!=seen-expected-changed):
            return error
    if kind=='stocktake.late_scan':
        state=sessions.get(data.get('stocktake_id'))
        batch=data.get('card_ids')
        key=data.get('source_key')
        if (not state or not state.get('closed') or record['actor_role'] not in ('owner','manager','staff')
                or not isinstance(key,str) or not key or len(key)>255 or (record['actor_id'],key) in state['sources']
                or not isinstance(batch,list) or not 1<=len(batch)<=MAX_BATCH
                or type(data.get('scan_total')) is not int or data['scan_total']!=state['late_total']+len(batch)):
            return error
        try:
            if _scan_ids(batch)!=batch or (data.get('queued_at') is not None and ledger._iso(data['queued_at'])!=data['queued_at']):
                return error
        except (AttributeError,TypeError,ValueError):
            return error
        state['sources'].add((record['actor_id'],key))
        state['late_total']=data['scan_total']
    return None


def progress(conn, count_id, before=None, after=None):
    before, after = _cursor(before), _cursor(after,allow_zero=True)
    if before is not None and after is not None:
        raise ledger.LedgerError("Choose one scan history cursor at a time.")
    owns = not conn.in_transaction
    if owns:
        conn.execute("BEGIN")
    try:
        count = _count(conn,count_id,opening=True)
        revision, total = _latest(conn,count_id)
        late_revision,late_total=_latest(conn,count_id,late=True) if count['status']=='completed' else (0,0)
        quantity_revision,groups = stocktake_quantities.observations(conn,count_id)
        revision = max(revision,quantity_revision)
        quantities = [dict(sku=k,counted=v['quantity'],operator=v['operator']) for k,v in sorted(groups.items())]
        if count['status']=='completed':
            for row in quantities:
                row['expected']=len(groups[row['sku']]['unit_ids'])
                row['difference']=row['counted']-row['expected']
        summary = dict(count,revision=revision,total_scans=total,late_revision=late_revision,late_total=late_total,
                       quantities=quantities)
        if revision == after:
            return dict(summary,unchanged=True)
        unique = conn.execute("""SELECT COUNT(DISTINCT scan.value) FROM events AS e
            JOIN json_each(e.data,'$.card_ids') AS scan WHERE e.kind='scan_stocktake'
            AND json_extract(e.data,'$.stocktake_id')=?""",(count_id,)).fetchone()[0]
        people = [dict(row) for row in conn.execute("""SELECT actor_id,actor_name,
            SUM(json_array_length(data,'$.card_ids')) AS scans,MAX(created_at) AS last_at
            FROM events WHERE """+_SCAN_EVENTS+" GROUP BY actor_id,actor_name ORDER BY last_at DESC, actor_name",(count_id,))]
        params = [count_id]
        where = _SCAN_EVENTS
        if before is not None:
            where += " AND id<?"
            params.append(before)
        rows = conn.execute("""SELECT id AS event_id,actor_name,created_at,
            json_extract(data,'$.card_ids') AS card_ids FROM events WHERE """+where+
            " ORDER BY id DESC LIMIT ?",[*params,PAGE_SIZE+1]).fetchall()
        history = [dict(dict(row),card_ids=json.loads(row["card_ids"])) for row in rows[:PAGE_SIZE]]
        return dict(summary,unchanged=False,unique_copies=unique,repeat_scans=total-unique,
                    operators=people,history=history,before=history[-1]["event_id"] if len(rows)>PAGE_SIZE else None)
    finally:
        if owns:
            conn.rollback()


def late_history(conn, count_id, before=None):
    before=_cursor(before)
    owns=not conn.in_transaction
    if owns: conn.execute('BEGIN')
    try:
        _count(conn,count_id)
        revision,total=_latest(conn,count_id,late=True)
        rows=conn.execute("""SELECT id AS event_id,actor_name,created_at,json_extract(data,'$.queued_at') queued_at,
            json_extract(data,'$.card_ids') card_ids FROM events WHERE """+_LATE_EVENTS+
            (" AND id<?" if before is not None else "")+" ORDER BY id DESC LIMIT ?",
            [count_id,*([before] if before is not None else []),PAGE_SIZE+1]).fetchall()
        items=[dict(dict(row),card_ids=json.loads(row['card_ids'])) for row in rows[:PAGE_SIZE]]
        return dict(stocktake_id=count_id,items=items,revision=revision,total_scans=total,
                    before=items[-1]['event_id'] if len(rows)>PAGE_SIZE else None)
    finally:
        if owns: conn.rollback()
