"""Internal supplier commitments for store SKUs; deliveries enter the physical stock ledger once."""
from datetime import date, datetime
import json
import re

import accounting
import ledger
import products
import receiving


ID = re.compile(r'PO-[0-9A-F]{16}')
KINDS = "('purchase.open','purchase.delivery','purchase.cancel')"
PAGE = 40
MAX_ORDER_LINES = 500
MAX_QUANTITY = 2**31-1


def init_db(db):
    db.executescript(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS purchase_reference ON events(json_extract(data,'$.reference_key')) WHERE kind='purchase.open';
        CREATE UNIQUE INDEX IF NOT EXISTS purchase_id ON events(json_extract(data,'$.order_id')) WHERE kind='purchase.open';
        CREATE INDEX IF NOT EXISTS purchase_timeline ON events(json_extract(data,'$.order_id'),id) WHERE kind IN {KINDS};
        CREATE INDEX IF NOT EXISTS purchase_invoice_lookup ON events(json_extract(data,'$.order_id')) WHERE kind='purchase.delivery';
        CREATE INDEX IF NOT EXISTS purchase_receipt_allocations ON events(json_extract(data,'$.lot_event_id'),id)
            WHERE kind='purchase.delivery';
        CREATE TRIGGER IF NOT EXISTS purchase_distinct_receipt_units BEFORE INSERT ON events
            WHEN NEW.kind='purchase.delivery' AND EXISTS (
                SELECT 1 FROM events prior WHERE prior.kind='purchase.delivery'
                AND json_extract(prior.data,'$.lot_event_id')=json_extract(NEW.data,'$.lot_event_id')
                AND (json_type(prior.data,'$.copy_ids') IS NULL OR json_type(NEW.data,'$.copy_ids') IS NULL
                    OR EXISTS(SELECT 1 FROM json_each(prior.data,'$.copy_ids') assigned
                              WHERE assigned.value IN (SELECT value FROM json_each(NEW.data,'$.copy_ids')))))
            BEGIN SELECT RAISE(ABORT,'A supplier receipt copy already belongs to a purchase order.'); END;
        -- Legacy full-lot matches protect every copy through the trigger above.
        DROP INDEX IF EXISTS purchase_lot;
    """)


def _manager(actor):
    return actor['role'] in ('manager','owner')


def visible_event(actor, event):
    """Apply the same purchase-term visibility to generic activity as to PO detail."""
    if _manager(actor) or event['kind'] not in ('purchase.open','purchase.delivery'):
        return event
    data = dict(event['data'])
    if event['kind']=='purchase.open':
        data.pop('expected_cost_cents',None)
        hidden = 'unit_cost_cents'
    else:
        data.pop('variance_cents',None)
        data.pop('variance_reason',None)
        hidden = 'expected_unit_cost_cents'
    if 'lines' in data:
        data['lines'] = [{k:v for k,v in line.items() if k!=hidden} for line in data['lines']]
    return dict(event,data=data,purchase_terms_private=True)


def _rows(p):
    rows = p.get('lines')
    if not isinstance(rows,list) or not 1<=len(rows)<=MAX_ORDER_LINES:
        raise ledger.LedgerError(f'Choose between 1 and {MAX_ORDER_LINES} store product lines.')
    seen = set()
    for r in rows:
        if not isinstance(r,dict):
            raise ledger.LedgerError('Invalid purchase order line.')
        sku = ledger._text(r,'sku',required=True,limit=48).upper()
        qty = r.get('quantity')
        if not products.SKU.fullmatch(sku) or sku in seen:
            raise ledger.LedgerError('Use each registered product SKU once per entry.')
        if type(qty) is not int or not 1<=qty<=MAX_QUANTITY:
            raise ledger.LedgerError('Enter a positive whole number of units.')
        seen.add(sku)
        yield r,sku,qty


def open_order(db, actor, p, at):
    reference = ledger._text(p,'reference',required=True,limit=200)
    key = receiving._key(reference)
    if db.execute("SELECT 1 FROM events WHERE kind='purchase.open' AND json_extract(data,'$.reference_key')=?",(key,)).fetchone():
        raise ledger.LedgerError('This internal purchase order reference is already in use.',409)
    supplier = ledger._text(p,'supplier',required=True)
    location = ledger._text(p,'location')
    expected = ledger._text(p,'expected_date',limit=10)
    if expected:
        try:
            if date.fromisoformat(expected).isoformat()!=expected:
                raise ValueError()
        except ValueError:
            raise ledger.LedgerError('Choose a valid expected delivery date.') from None
    lines = []
    for row,sku,qty in _rows(p):
        item = products.get(db,sku)
        unit = ledger._money(row,'unit_cost_cents')
        lines.append(dict(sku=sku,name=item['name'],kind=item['kind'],quantity=qty,unit_cost_cents=unit))
    cost = sum(r['quantity']*r['unit_cost_cents'] for r in lines)
    if cost>999999999999:
        raise ledger.LedgerError('The expected purchase total exceeds the supported euro amount.')
    order_id = ledger._id('PO')
    data = dict(order_id=order_id,reference=reference,reference_key=key,supplier=supplier,
                supplier_key=receiving._key(supplier),expected_date=expected,location=location,lines=lines,
                quantity=sum(r['quantity'] for r in lines),expected_cost_cents=cost)
    event = ledger.append_admin_event(db,actor,'purchase.open',data,at=at)
    return dict(order_id=order_id,event_id=event)


def _identifier(value):
    if not isinstance(value,str) or not ID.fullmatch(value):
        raise ledger.LedgerError('Choose a purchase order.')
    return value


def _events(db, order_id):
    return db.execute(f"""SELECT id,kind,created_at,actor_name,actor_role,data FROM events WHERE kind IN {KINDS}
        AND json_extract(data,'$.order_id')=? ORDER BY id""",(order_id,))


def _status(ordered, received, cancelled):
    if received+cancelled<ordered:
        return 'partial' if received or cancelled else 'open'
    if received==ordered:
        return 'received'
    return 'cancelled' if cancelled==ordered else 'closed'


def _read(db, order_id):
    events = iter(_events(db,_identifier(order_id)))
    opening = next(events,None)
    if not opening or opening['kind']!='purchase.open':
        raise ledger.LedgerError('Purchase order not found.',404)
    data = json.loads(opening['data'])
    lines = {r['sku']:dict(r,received=0,cancelled=0,remaining=r['quantity']) for r in data['lines']}
    history = []
    last = opening['id']
    for event in events:
        entry = json.loads(event['data'])
        received = event['kind']=='purchase.delivery'
        for row in entry['lines']:
            line = lines[row['sku']]
            line['received' if received else 'cancelled'] += row['quantity']
            line['remaining'] -= row['quantity']
        history.append(dict(entry,action='delivery' if received else 'cancel',event_id=event['id'],
                            actor_name=event['actor_name'],created_at=event['created_at']))
        last = event['id']
    received = sum(v['received'] for v in lines.values())
    cancelled = sum(v['cancelled'] for v in lines.values())
    order = {k:data[k] for k in ('order_id','reference','supplier','expected_date','location','quantity','expected_cost_cents')}
    order.update(created_at=opening['created_at'],actor_name=opening['actor_name'],opening_event=opening['id'],
                 revision=last,received=received,cancelled=cancelled,remaining=order['quantity']-received-cancelled,
                 status=_status(order['quantity'],received,cancelled))
    return order,lines,history


def _current(db, p):
    order,lines,_ = _read(db,p.get('order_id'))
    if type(p.get('revision')) is not int or p['revision']!=order['revision']:
        raise ledger.LedgerError('The purchase order changed. Refresh the remaining quantities.',409)
    if not order['remaining']:
        raise ledger.LedgerError('This purchase order has no remaining units.',409)
    return order,lines


def _selection(p,lines):
    choices = []
    for raw,sku,qty in _rows(p):
        if sku not in lines or lines[sku]['remaining']<qty:
            raise ledger.LedgerError(f'{sku} exceeds the outstanding purchase order quantity.',409)
        choices.append((raw,lines[sku],qty))
    return choices


def _delivery_evidence(lot,lines):
    used,recorded = {},[]
    promised = 0
    varies = False
    for item in lot['lines']:
        if item.get('stock_class')=='consigned':
            raise ledger.LedgerError('A supplier purchase order accepts only shop-owned stock.')
        sku,qty = item.get('product_sku'),item['quantity']
        used[sku] = used.get(sku,0)+qty
        if sku not in lines or used[sku]>lines[sku]['remaining']:
            raise ledger.LedgerError('The receipt contains a SKU or quantity outside the remaining purchase order.',409)
        expected = lines[sku]['unit_cost_cents']
        costs = {c['cost_cents'] for c in item['copies']}
        promised += expected*qty
        if costs!={expected}:
            varies = True
        recorded.append(dict(sku=sku,quantity=qty,line_cost_cents=item['line_cost_cents'],
                             unit_cost_cents=next(iter(costs)) if len(costs)==1 else None,expected_unit_cost_cents=expected))
    return recorded,promised,varies


def _copy_ids(lot):
    return [unit['card_id'] for line in lot['lines'] for unit in line['copies']]


def _assigned(db, event, lot, before=2**63-1):
    """Original matches covered their entire lot. New selections record the exact copy IDs."""
    results = {}
    for row in db.execute("""SELECT json_extract(data,'$.order_id'),json_extract(data,'$.copy_ids') FROM events
            WHERE kind='purchase.delivery' AND json_extract(data,'$.lot_event_id')=? AND id<?""",(event,before)):
        ids = json.loads(row[1]) if row[1] is not None else _copy_ids(lot)
        results.update(dict.fromkeys(ids,row[0]))
    return results


def _portion(lot, requested):
    if (not isinstance(requested,list) or not 1<=len(requested)<=receiving.MAX_COPIES
            or any(not isinstance(v,str) for v in requested) or len(set(requested))!=len(requested)):
        raise ledger.LedgerError('Choose one or more distinct inventory labels from this supplier receipt.')
    chosen = set(requested)
    lines = []
    for source in lot['lines']:
        copies = [unit for unit in source['copies'] if unit['card_id'] in chosen]
        if copies:
            lines.append(dict(source,copies=copies,quantity=len(copies),line_cost_cents=sum(u['cost_cents'] for u in copies)))
    count = sum(line['quantity'] for line in lines)
    if count!=len(chosen):
        raise ledger.LedgerError('Every selected label must belong to the original supplier receipt.',409)
    return dict(lot,lines=lines,copy_count=count,total_cost_cents=sum(line['line_cost_cents'] for line in lines))


def _source_lot(db, order, lot_id):
    lot = receiving.details(db,lot_id)['lot']
    if receiving._key(lot['supplier'])!=receiving._key(order['supplier']):
        raise ledger.LedgerError('This lot belongs to a different supplier.',409)
    return lot


def receive_order(db, actor, p, at):
    order,lines = _current(db,p)
    reason = ledger._text(p,'variance_reason',limit=600)
    match_note = ''
    allocation = {}
    linked = 'existing_lot_id' in p
    if linked:
        if not _manager(actor):
            raise ledger.LedgerError('A manager must match an existing supplier receipt.',403)
        if set(p)-{'order_id','revision','existing_lot_id','match_note','variance_reason','copy_ids'}:
            raise ledger.LedgerError('Match the existing receipt using its recorded invoice and quantities.')
        match_note = ledger._text(p,'match_note',required=True,limit=600)
        lot = _source_lot(db,order,ledger._text(p,'existing_lot_id',required=True))
        assigned = _assigned(db,lot['event_id'],lot)
        if 'copy_ids' in p:
            source = lot
            lot = _portion(source,p['copy_ids'])
            allocation = dict(copy_ids=_copy_ids(lot),receipt_total_cost_cents=source['total_cost_cents'],
                              receipt_quantity=source['copy_count'])
        if assigned.keys() & set(_copy_ids(lot)):
            raise ledger.LedgerError('A selected supplier receipt copy already belongs to a purchase order. Refresh the receipt.',409)
    else:
        if 'copy_ids' in p:
            raise ledger.LedgerError('Choose serialized receipt labels only when matching an existing invoice.')
        invoice = ledger._text(p,'invoice_reference',required=True)
        location = ledger._text(p,'location',required=True)
        total = ledger._money(p,'total_cost_cents')
        lot_lines = []
        for raw,source,qty in _selection(p,lines):
            stock_class=raw.get('stock_class',p.get('stock_class',''))
            if stock_class not in ('','used','new') or any(raw.get(k) or p.get(k) for k in ('consignor_ref','agreement_ref','owner_bps','appraised_market_cents')):
                raise ledger.LedgerError('Choose Used or New for stock acquired on a purchase order.')
            item = products.get(db,source['sku'])
            if 'line_cost_cents' in raw:
                if 'unit_cost_cents' in raw:
                    raise ledger.LedgerError('Choose an invoice unit cost or a line subtotal for each SKU.')
                base,extra = divmod(ledger._money(raw,'line_cost_cents'),qty)
            else:
                base,extra = ledger._money(raw,'unit_cost_cents'),0
            # An invoice line subtotal need not divide evenly into whole cents. Keep the
            # invoice exact and give the first copies a cent more, as with ordinary lot allocation.
            for copies,cost in ((extra,base+1),(qty-extra,base)):
                if copies:
                    lot_lines.append(dict(product_sku=source['sku'],quantity=copies,price_cents=item['default_price_cents'],
                                          unit_cost_cents=cost,stock_class=stock_class))
        # Receiving reconciles the invoice, prevents duplicate supplier invoices across all intakes,
        # and creates individual QR identities. A later failure rolls back the entire transaction.
        lot = receiving.receive_lot(db,actor,dict(supplier=order['supplier'],reference=invoice,location=location,
                                    allocation='per_unit',total_cost_cents=total,lines=lot_lines),at)['lot']
    actual_lines,promised,varies = _delivery_evidence(lot,lines)
    if varies and not _manager(actor):
        raise ledger.LedgerError('A manager must receive an invoice with a different unit cost and record the reason.',403)
    if varies and not reason:
        raise ledger.LedgerError('Explain the difference between the ordered and invoiced unit costs.')
    entry = dict(order_id=order['order_id'],previous_event_id=order['revision'],quantity=lot['copy_count'],
                 invoice_reference=lot['reference'],lot_id=lot['lot_id'],lot_event_id=lot['event_id'],location=lot['location'],
                 invoice_cost_cents=lot['total_cost_cents'],variance_cents=lot['total_cost_cents']-promised,
                 variance_reason=reason,linked_existing=linked,match_note=match_note,lines=actual_lines,**allocation)
    eid = ledger.append_admin_event(db,actor,'purchase.delivery',entry,at=at)
    return dict(order_id=order['order_id'],event_id=eid,lot_id=lot['lot_id'],lot_event_id=lot['event_id'],quantity=lot['copy_count'])


def cancel_lines(db, actor, p, at):
    order,order_lines = _current(db,p)
    choices = _selection(p,order_lines)
    reason = ledger._text(p,'reason',required=True,limit=600)
    lines = [dict(sku=source['sku'],quantity=qty) for raw,source,qty in choices]
    event = ledger.append_admin_event(db,actor,'purchase.cancel',dict(order_id=order['order_id'],
                    previous_event_id=order['revision'],quantity=sum(r['quantity'] for r in lines),reason=reason,lines=lines),at=at)
    return dict(order_id=order['order_id'],event_id=event)


def _param(p, key, default=''):
    v = p.get(key,default)
    if isinstance(v,list) and len(v)==1:
        v=v[0]
    if not isinstance(v,str):
        raise ledger.LedgerError('Invalid purchase order filter.')
    return v


def detail(db, actor, params):
    if db.in_transaction:
        return _detail(db,actor,params)
    db.execute('BEGIN')
    try:
        return _detail(db,actor,params)
    finally:
        db.rollback()


def _detail(db, actor, params):
    order,lines,history = _read(db,_param(params,'order_id'))
    lot_id = _param(params,'lot_id')
    if lot_id:
        if not _manager(actor):
            raise ledger.LedgerError('A manager must match an existing supplier receipt.',403)
        lot = _source_lot(db,order,lot_id)
        assigned = _assigned(db,lot['event_id'],lot)
        items = []
        for line in lot['lines']:
            sku = line.get('product_sku') or ''
            outstanding = lines.get(sku,{}).get('remaining',0)
            for unit in line['copies']:
                items.append(dict(card_id=unit['card_id'],sku=sku,name=line['name'],cost_cents=unit['cost_cents'],
                                  remaining=outstanding,assigned_order=assigned.get(unit['card_id'])))
        return dict(lot={k:lot[k] for k in ('lot_id','supplier','reference','location','created_at','copy_count','total_cost_cents')},
                    units=items,revision=order['revision'])
    if not _manager(actor):
        order.pop('expected_cost_cents')
        for v in lines.values():
            v.pop('unit_cost_cents')
        for h in history:
            for key in ('variance_cents','variance_reason'):
                h.pop(key,None)
            for v in h['lines']:
                v.pop('expected_unit_cost_cents',None)
    return dict(order=order,lines=list(lines.values()),history=history,currency='EUR')


def list_orders(db, actor, params):
    status = _param(params,'filter','open')
    if status not in ('open','overdue','closed','all'):
        raise ledger.LedgerError('Choose open, overdue, closed or all purchase orders.')
    q = ledger._text({'q':_param(params,'q')},'q',limit=150)
    before = _param(params,'before')
    if before and (not re.fullmatch('[1-9][0-9]{0,18}',before) or int(before)>2**63-1):
        raise ledger.LedgerError('Invalid purchase order cursor.')
    where = ["header.kind='purchase.open'"]
    args = []
    if before:
        where.append('header.id<?')
        args.append(int(before))
    if q:
        db.create_function('keep_purchase_fold',1,receiving._key,deterministic=True)
        key = receiving._key(q)
        where.append("""(instr(json_extract(header.data,'$.supplier_key')||' '||json_extract(header.data,'$.reference_key')||
            ' '||lower(json_extract(header.data,'$.order_id')),?)>0 OR EXISTS(SELECT 1 FROM json_each(header.data,'$.lines') line
            WHERE instr(keep_purchase_fold(json_extract(line.value,'$.sku')||' '||json_extract(line.value,'$.name')),?)>0)
            OR EXISTS(SELECT 1 FROM events e WHERE e.kind='purchase.delivery' AND
                json_extract(e.data,'$.order_id')=json_extract(header.data,'$.order_id')
                AND instr(keep_purchase_fold(json_extract(e.data,'$.invoice_reference')),?)>0))""")
        args.extend([key,key,key])
    today = datetime.now(accounting.shop_zone()).date().isoformat()
    clause = {'open':'WHERE remaining>0','overdue':"WHERE remaining>0 AND expected_date<>'' AND expected_date<?",
              'closed':'WHERE remaining=0','all':''}[status]
    if status=='overdue':
        args.append(today)
    query = f"""WITH head AS (
        SELECT header.id opening_event,header.created_at,header.actor_name,
            json_extract(header.data,'$.order_id') order_id,json_extract(header.data,'$.reference') reference,
            json_extract(header.data,'$.supplier') supplier,json_extract(header.data,'$.location') location,
            json_extract(header.data,'$.expected_date') expected_date,json_extract(header.data,'$.quantity') quantity,
            json_extract(header.data,'$.expected_cost_cents') expected_cost_cents
        FROM events header WHERE {' AND '.join(where)}
    ), totals AS (
        SELECT h.*,COALESCE(sum(CASE WHEN e.kind='purchase.delivery' THEN json_extract(e.data,'$.quantity') END),0) received,
                   COALESCE(sum(CASE WHEN e.kind='purchase.cancel' THEN json_extract(e.data,'$.quantity') END),0) cancelled
        FROM head h JOIN events e ON e.kind IN {KINDS} AND json_extract(e.data,'$.order_id')=h.order_id GROUP BY h.opening_event
    ), labeled AS (SELECT *,quantity-received-cancelled remaining FROM totals)
    SELECT * FROM labeled {clause} ORDER BY opening_event DESC LIMIT ?"""
    rows = [dict(r) for r in db.execute(query,args+[PAGE+1])]
    for r in rows:
        r['status']=_status(r['quantity'],r['received'],r['cancelled'])
        r['overdue']=bool(r['remaining'] and r['expected_date'] and r['expected_date']<today)
        if not _manager(actor):
            r.pop('expected_cost_cents')
    return {'items':rows[:PAGE],'before':rows[PAGE-1]['opening_event'] if len(rows)>PAGE else None}


def replenishment(db, actor, params):
    q = ledger._text({'q':_param(params,'q')},'q',limit=150)
    db.create_function('keep_purchase_fold',1,receiving._key,deterministic=True)
    after = _param(params,'after')
    if after and not products.SKU.fullmatch(after):
        raise ledger.LedgerError('Invalid replenishment page.')
    mode = _param(params,'filter','needs')
    if mode not in ('needs','incoming','all'):
        raise ledger.LedgerError('Choose low stock, incoming, or all products.')
    clause = {'needs':'AND p.reorder_point IS NOT NULL AND COALESCE(c.available,0)<=p.reorder_point',
              'incoming':'AND COALESCE(m.on_order,0)>0','all':''}[mode]
    sql = f"""WITH incoming AS (
        SELECT json_extract(j.value,'$.sku') sku,sum(CASE WHEN e.kind='purchase.open' THEN 1 ELSE -1 END
              *json_extract(j.value,'$.quantity')) on_order FROM events e,json_each(e.data,'$.lines') j
        WHERE e.kind IN {KINDS} GROUP BY 1
    ), stock AS (
        SELECT product_sku sku,count(*) on_hand,count(CASE WHEN status='in_stock' THEN 1 END) available
        FROM cards WHERE product_sku<>'' AND status IN ('held','in_stock') GROUP BY product_sku
    ) SELECT p.sku,p.name,p.kind,p.reorder_point,COALESCE(c.available,0) available,COALESCE(c.on_hand,0) on_hand,
        COALESCE(m.on_order,0) on_order,COALESCE(c.available,0)+COALESCE(m.on_order,0) projected_available
        FROM shop_products p LEFT JOIN incoming m ON m.sku=p.sku LEFT JOIN stock c ON c.sku=p.sku
        WHERE p.sku>? AND (?='' OR instr(keep_purchase_fold(p.sku||' '||p.name||' '||p.barcode||' '||p.brand),?)) {clause}
        ORDER BY p.sku LIMIT ?"""
    rows = [dict(r) for r in db.execute(sql,(after,q,receiving._key(q),PAGE+1))]
    return dict(items=rows[:PAGE],after=rows[PAGE-1]['sku'] if len(rows)>PAGE else None)


def verify(db):
    """Reconcile recorded ordered, received and cancelled quantities to each actual supplier receipt."""
    order_id,revision,lines,supplier = None,None,{},''
    error = 'Invalid purchase order evidence.'
    try:
        for row in db.execute(f"""SELECT id,actor_id,actor_role,kind,data,created_at FROM events WHERE kind IN {KINDS}
                ORDER BY json_extract(data,'$.order_id'),id"""):
            error = f"Purchase order evidence differs at event {row['id']}."
            d = json.loads(row['data'])
            if row['kind']=='purchase.open':
                if (not ID.fullmatch(d['order_id']) or d['order_id']==order_id or row['actor_role'] not in ('owner','manager')
                        or d['reference_key']!=receiving._key(d['reference']) or d['supplier_key']!=receiving._key(d['supplier'])):
                    return error
                order_id,supplier,lines = d['order_id'],d['supplier_key'],{}
                for raw,sku,qty in _rows(d):
                    lines[sku]=dict(remaining=qty,unit_cost_cents=ledger._money(raw,'unit_cost_cents'))
                if (sum(r['remaining'] for r in lines.values())!=d['quantity'] or
                        sum(r['remaining']*r['unit_cost_cents'] for r in lines.values())!=d['expected_cost_cents']):
                    return error
            else:
                if order_id!=d['order_id'] or d['previous_event_id']!=revision:
                    return error
                if row['kind']=='purchase.delivery':
                    if type(d['linked_existing']) is not bool or row['actor_role'] not in ('owner','manager','staff'):
                        return error
                    receipt = db.execute("SELECT * FROM events WHERE kind='receive_lot' AND id=? AND id<?",
                                         (d['lot_event_id'],row['id'])).fetchone()
                    if not receipt:
                        return error
                    lot = json.loads(receipt['data'])
                    if (lot['supplier_key']!=supplier or lot['lot_id']!=d['lot_id'] or lot['reference']!=d['invoice_reference']
                            or lot['location']!=d['location']):
                        return error
                    assigned = _assigned(db,receipt['id'],lot,row['id'])
                    if 'copy_ids' in d:
                        if (not d['linked_existing'] or lot['total_cost_cents']!=d['receipt_total_cost_cents']
                                or lot['copy_count']!=d['receipt_quantity']):
                            return error
                        lot = _portion(lot,d['copy_ids'])
                        if d['copy_ids']!=_copy_ids(lot):
                            return error
                    if (assigned.keys() & set(_copy_ids(lot)) or lot['copy_count']!=d['quantity']
                            or lot['total_cost_cents']!=d['invoice_cost_cents']):
                        return error
                    if d['linked_existing']:
                        if row['actor_role'] not in ('manager','owner') or not d['match_note']:
                            return error
                    elif (receipt['id']+1!=row['id'] or receipt['actor_id']!=row['actor_id'] or receipt['created_at']!=row['created_at']):
                        return error
                    evidence,expected,varies = _delivery_evidence(lot,lines)
                    if (evidence!=d['lines'] or lot['total_cost_cents']-expected!=d['variance_cents'] or
                            (varies and (not d['variance_reason'] or row['actor_role'] not in ('owner','manager')))):
                        return error
                elif not d['reason'] or row['actor_role'] not in ('manager','owner'):
                    return error
                total = 0
                for entry in d['lines']:
                    qty=entry['quantity']
                    line=lines[entry['sku']]
                    if type(qty) is not int or not 1<=qty<=line['remaining']:
                        return error
                    line['remaining']-=qty
                    total+=qty
                if not total or d['quantity']!=total:
                    return error
            revision = row['id']
    except (ValueError,KeyError,TypeError,AttributeError):
        return error
    return None
