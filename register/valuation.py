"""Inventory at recorded acquisition cost, reconstructed from immutable per-copy ledger evidence."""
import csv
import io
import json
import re
from collections import namedtuple
from contextlib import contextmanager
from datetime import date, datetime

import accounting
import ledger
import shop_locations


MOVEMENTS = ('purchases','returns','sales','writeoffs','rafchu_arrivals','rafchu_departures')
PACKAGING = ('packages_opened','contents_created')
CLASSIFIED = 'classified_as_consigned'
CUSTODY = {'available':'Available','held':'Held','transit':'In transit','service':'Out for grading or repair'}
Snapshot = namedtuple('Snapshot','id time hash card')


def _param(params, key):
    raw = params.get(key)
    if isinstance(raw,list) and len(raw)==1:
        raw = raw[0]
    if raw is not None and not isinstance(raw,str):
        raise ledger.LedgerError('Provide each valuation parameter once.')
    return raw


def _day(raw):
    if not raw or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}',raw):
        raise ledger.LedgerError('Choose calendar dates in YYYY-MM-DD format.')
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ledger.LedgerError('Choose a valid calendar date.') from None


def _period(db, params):
    zone = accounting.shop_zone()
    today = datetime.now(zone).date()
    raw_end,raw_start = _param(params,'end'),_param(params,'start')
    end = _day(raw_end) if raw_end is not None else today
    start = _day(raw_start) if raw_start is not None else end.replace(day=1)
    if start > end:
        raise ledger.LedgerError('The opening date must be on or before the closing date.')
    if end > today:
        raise ledger.LedgerError('Choose a closing date no later than today in the shop.')
    try:
        first = accounting._window(start.isoformat(),zone)[0]
        last = accounting._window(end.isoformat(),zone)[1]
    except (ValueError,OverflowError):
        raise ledger.LedgerError('The valuation dates are outside the supported calendar.') from None
    raw_anchor = _param(params,'through_event')
    if raw_anchor is None:
        row = db.execute('SELECT id,hash FROM events WHERE created_at<? ORDER BY id DESC LIMIT 1',(last,)).fetchone()
    else:
        if not re.fullmatch(r'0|[1-9][0-9]{0,18}',raw_anchor) or int(raw_anchor)>2**63-1:
            raise ledger.LedgerError('Invalid valuation ledger revision.')
        n = int(raw_anchor)
        row = db.execute('SELECT id,hash FROM events WHERE id=?',(n,)).fetchone()
        if n and not row:
            raise ledger.LedgerError('This ledger revision is unavailable.',404)
        # An opening and its consecutive child events commit as one stock movement.
        # Only expose revisions a reader could actually have observed.
        incomplete = db.execute("""SELECT p.id + json_extract(p.data,'$.quantity')
            FROM events c JOIN events p ON p.id=json_extract(c.data,'$.opening_event')
            WHERE c.id=?+1 AND c.kind='package.created' AND p.kind='package.opened'""",(n,)).fetchone()
        if incomplete:
            raise ledger.LedgerError(f'This revision is inside a packaging opening. Use event {incomplete[0]} for the complete opening.',409)
    return dict(start=start.isoformat(),end=end.isoformat(),timezone=str(zone),start_utc=first,end_exclusive_utc=last,
                through_event=row[0] if row else 0,through_hash=row[1] if row else '0'*64,
                current_day=end==today,currency='EUR')


def _cents(value, event):
    if type(value) is not int or value<0:
        raise ledger.LedgerError(f'Invalid acquisition or asking price in ledger event {event}.',409)
    return value


def _snapshot(row, prefix):
    event = row[prefix+'_id']
    if not event:
        return None
    card = json.loads(row[prefix+'_data'])['card']
    _cents(card.get('cost_cents'),event)
    _cents(card.get('price_cents'),event)
    return Snapshot(event,row[prefix+'_at'],row[prefix+'_hash'],card)


def _category(snap):
    if snap is None:
        return None
    status = snap.card['status']
    if status=='held':
        owner = (snap.card.get('hold_key') or '').partition(':')[0]
        return {'service':'service','transfer':'transit'}.get(owner,'held')
    if status=='in_stock':
        return 'available'
    if status in ('written_off','sold','returned_to_owner','opened'):
        return None
    raise ledger.LedgerError(f'Unrecognized inventory status in ledger event {snap.id}.',409)


def _consigned(snap):
    return snap is not None and snap.card.get('stock_class')=='consigned'


def _owned(snap,custody):
    return bool(custody) and not _consigned(snap)


def _owned_basis(snap,custody):
    owned=_owned(snap,custody)
    return dict(units=int(owned),cost_cents=snap.card['cost_cents'] if owned else 0)


# Apply the calendar cutoff, then take the last committed event for each copy.
# A shop clock adjustment cannot reverse the ledger order of custody mutations.
UNIT_SQL = """
WITH last_events AS (
    SELECT card_id,max(CASE WHEN created_at<:start THEN id END) o,max(id) c
    FROM events WHERE card_id IS NOT NULL AND created_at<:end AND id<=:anchor
    GROUP BY card_id
)
SELECT p.card_id,o.id o_id,o.created_at o_at,o.hash o_hash,o.data o_data,
       c.id c_id,c.created_at c_at,c.hash c_hash,c.data c_data FROM last_events p
LEFT JOIN events o ON o.id=p.o LEFT JOIN events c ON c.id=p.c AND (p.o IS NULL OR p.o<>p.c) ORDER BY p.card_id
"""

MOVE_SQL = """
SELECT e.card_id,e.id,CASE WHEN u.card_id IS NOT NULL THEN 'rafchu.receive' ELSE e.kind END kind,e.data,original.id original_sale,original.data original_data FROM events e
LEFT JOIN rafchu_units u ON u.card_id=e.card_id AND e.kind='receive'
LEFT JOIN events original ON e.kind='return_sale' AND original.id=json_extract(e.data,'$.sale_event_id')
    AND original.kind='sell' AND original.card_id=e.card_id AND original.id<e.id
WHERE (e.kind IN ('receive','rafchu.return','sell','return_sale','writeoff','return_consignment','package.opened','package.created') OR
       (e.kind='classify_stock' AND json_extract(e.data,'$.card.stock_class')='consigned'))
    AND e.id<=:anchor AND e.created_at>=:start AND e.created_at<:end
ORDER BY e.card_id,e.id
"""
FLOW_NAME = {'rafchu.receive':'rafchu_arrivals','rafchu.return':'rafchu_departures','receive':'purchases','return_sale':'returns','sell':'sales','writeoff':'writeoffs',
             'package.opened':'packages_opened','package.created':'contents_created'}


def _amounts():
    return {'units':0,'cost_cents':0}


def _value():
    return dict(units=0,cost_cents=0,ask_cents=0)


def _bump(bucket, snap):
    bucket['units'] += 1
    bucket['cost_cents'] += snap.card['cost_cents']
    bucket['ask_cents'] += snap.card['price_cents']


def _flows():
    return {name:_amounts() for name in (*MOVEMENTS,CLASSIFIED,*PACKAGING)}


def _move(flow, row):
    kind = row['kind']
    d = json.loads(row['data'])
    if kind=='classify_stock':
        # A previously unclassified copy is now known to belong to a consignor.
        flow[CLASSIFIED]['units']+=1
        flow[CLASSIFIED]['cost_cents']+=_cents(d['card']['cost_cents'],row['id'])
        return
    if kind=='return_sale':
        if not row['original_sale']:
            raise ledger.LedgerError(f"Return event {row['id']} has no matching original sale.",409)
        # The cost on the original paid sale is the basis for reversing cost of sales.
        d = json.loads(row['original_data'])
    if d['card'].get('stock_class')=='consigned':
        return
    cents = _cents(d.get('cost_cents',d['card'].get('cost_cents')),row['id'])
    item = flow[FLOW_NAME[kind]]
    item['units'] += 1
    item['cost_cents'] += cents


def _units(db, period):
    args = {'start':period['start_utc'],'end':period['end_exclusive_utc'],'anchor':period['through_event']}
    movements = iter(db.execute(MOVE_SQL,args))
    move = next(movements,None)
    for r in db.execute(UNIT_SQL,args):
        opening = _snapshot(r,'o')
        closing = _snapshot(r,'c') or opening
        begin,end = _category(opening),_category(closing)
        flow = _flows()
        refs = []
        while move is not None and move['card_id']==r['card_id']:
            _move(flow,move)
            refs.append(str(move['id']))
            move = next(movements,None)
        if begin or end or refs:
            yield r['card_id'],opening,closing,begin,end,flow,refs
    if move is not None:
        raise ledger.LedgerError('A financial movement is missing its per-copy inventory evidence.',409)


def _bridge(opening, closing, movement):
    expected = {}
    difference = {}
    for k in ('units','cost_cents'):
        expected[k] = opening[k]+movement['purchases'][k]+movement['returns'][k]-movement['sales'][k]-movement['writeoffs'][k]
        expected[k] += movement['rafchu_arrivals'][k] - movement['rafchu_departures'][k]
        expected[k] += movement['contents_created'][k] - movement['packages_opened'][k]
        expected[k] -= movement[CLASSIFIED][k]
        difference[k] = closing[k]-expected[k]
    return expected,difference


def _rollup(group, key, side, snap):
    if key not in group:
        group[key] = {'opening':_value(),'closing':_value()}
    _bump(group[key][side],snap)


@contextmanager
def _read_snapshot(db):
    own = not db.in_transaction
    if own:
        db.execute('BEGIN')
    try:
        yield
    finally:
        if own:
            db.rollback()


def report(db, params):
    with _read_snapshot(db):
        period = _period(db,params)
        opening,closing,movements = _value(),_value(),_flows()
        consigned={'opening':_value(),'closing':_value()}
        locations,types,custody = {},{},{k:{'opening':_value(),'closing':_value()} for k in CUSTODY}
        location_labels = {}
        rows = mismatch_count = 0
        differences = []
        for sku,op,cl,begin,end,flow,refs in _units(db,period):
            rows += 1
            for kind in movements:
                for k in ('units','cost_cents'):
                    movements[kind][k] += flow[kind][k]
            for side,status,snap,total in (('opening',begin,op,opening),('closing',end,cl,closing)):
                if status:
                    if _consigned(snap):
                        _bump(consigned[side],snap)
                        continue
                    _bump(total,snap)
                    name = shop_locations.display(snap.card.get('location') or 'Unspecified')
                    place = shop_locations.key(name)
                    location_labels[place] = min(location_labels.get(place,name),name)
                    _rollup(locations,place,side,snap)
                    _rollup(types,snap.card.get('kind') or 'Unspecified',side,snap)
                    _rollup(custody,status,side,snap)
            _,diff = _bridge(_owned_basis(op,begin),_owned_basis(cl,end),flow)
            if any(diff.values()):
                mismatch_count += 1
                if len(differences)<20:
                    differences.append(dict(card_id=sku,**diff))
        expected,diff = _bridge(opening,closing,movements)
        for name in (CLASSIFIED, *PACKAGING):
            if not movements[name]['units']:
                del movements[name]
        def groups(values,labels=None):
            return [dict(key=labels[k] if labels else k,**values[k]) for k in sorted(values,key=str.casefold)]
        return dict(period=period,opening=opening,closing=closing,movements=movements,expected_closing=expected,
                    consigned=consigned,
                    difference=diff,balanced=not mismatch_count and not any(diff.values()),mismatch_count=mismatch_count,
                    differences=differences,locations=groups(locations,location_labels),types=groups(types),custody=groups(custody),detail_rows=rows)


def _safe(value):
    text = '' if value is None else str(value)
    if text.lstrip().startswith(('=','+','-','@')) or text.startswith(('\r','\n','\t')):
        return "'"+text
    return text


def _euros(cents):
    sign = '-' if cents<0 else ''
    major,minor = divmod(abs(cents),100)
    return f'{sign}{major}.{minor:02d}'


def _csv_snapshot(snap, custody):
    if not snap:
        return ['', '', '', '', '', '', '', '', '', '', '', '', '', '0.00', '0.00']
    card = snap.card
    return [snap.id,snap.time,snap.hash,_safe(card.get('name')),_safe(card.get('set_name')),_safe(card.get('number')),
            _safe(card.get('kind')),_safe(card.get('product_sku')),_safe(card.get('location')),
            _safe(card.get('status')),custody or '',_euros(card['cost_cents']),_euros(card['price_cents']),
            _euros(card['cost_cents'] if _owned(snap,custody) else 0),
            _euros(card['price_cents'] if _owned(snap,custody) else 0)]


def export(db, params):
    with _read_snapshot(db):
        period = _period(db,params)
        out = io.StringIO(newline='')
        writer = csv.writer(out)
        boundary = ('event_id','recorded_utc','event_sha256','name','set','number','kind','product_sku','last_confirmed_location',
                    'status','custody','unit_acquisition_cost_eur','unit_ask_eur','owned_cost_eur','owned_ask_eur')
        writer.writerow(['start_shop_date','end_shop_date','timezone','currency','through_event','through_hash','copy_id']+
                        [side+'_'+k for side in ('opening','closing') for k in boundary]+
                        [kind+'_'+k for kind in MOVEMENTS for k in ('units','cost_eur')]+
                        ['bridge_closing_units','bridge_closing_cost_eur','difference_units','difference_cost_eur','movement_event_ids',
                         'opening_stock_class','closing_stock_class','opening_consigned_units','closing_consigned_units',
                         'classified_as_consigned_units','classified_as_consigned_cost_eur']+
                        [kind+'_'+k for kind in PACKAGING for k in ('units','cost_eur')])
        for sku,op,cl,begin,end,flow,refs in _units(db,period):
            expected,diff = _bridge(_owned_basis(op,begin),_owned_basis(cl,end),flow)
            delta = []
            for k in MOVEMENTS:
                delta.extend([flow[k]['units'],_euros(flow[k]['cost_cents'])])
            writer.writerow([period[k] for k in ('start','end','timezone','currency','through_event','through_hash')]+
                            [_safe(sku)]+_csv_snapshot(op,begin)+_csv_snapshot(cl,end)+delta+
                            [expected['units'],_euros(expected['cost_cents']),diff['units'],_euros(diff['cost_cents']),' '.join(refs),
                             (op.card.get('stock_class') or 'unclassified') if op else '',
                             (cl.card.get('stock_class') or 'unclassified') if cl else '',
                             int(bool(begin) and _consigned(op)),int(bool(end) and _consigned(cl)),
                             flow[CLASSIFIED]['units'],_euros(flow[CLASSIFIED]['cost_cents'])]+
                            [v for kind in PACKAGING for v in (flow[kind]['units'],_euros(flow[kind]['cost_cents']))])
        return out.getvalue().encode('utf-8-sig')
