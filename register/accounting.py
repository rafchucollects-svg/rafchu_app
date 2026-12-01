"""Compare independent tender totals to individually identified store receipts."""
import calendar
import csv
import datetime
import hashlib
import io
import json
from decimal import Decimal, DecimalException
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import ledger
from accounts import AppError, transaction
from brand_settings import env


def init_db(db):
    db.execute("""CREATE TABLE IF NOT EXISTS reconciliations(
               actor_id TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL,
               result TEXT NOT NULL, PRIMARY KEY(actor_id,key))""")


def shop_zone():
    name = env('BUSINESS_TIMEZONE', 'Europe/Helsinki')
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise AppError(503, "Configure a valid store business time zone.") from exc


def _window(day, zone):
    try:
        if not isinstance(day, str) or len(day) != 10:
            raise ValueError
        date = datetime.date.fromisoformat(day)
        if date.isoformat() != day:
            raise ValueError
        midnight = datetime.time.min
        bounds = [datetime.datetime.combine(d, midnight, zone) for d in (date, date + datetime.timedelta(days=1))]
        return tuple(bound.astimezone(datetime.timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
                     for bound in bounds)
    except (ValueError, OverflowError):
        raise AppError(400, "Use a calendar date in YYYY-MM-DD format.")


def _receipt_events(db, start, end):
    for row in db.execute("SELECT data FROM events WHERE kind='checkout.receipt' AND created_at>=? AND created_at<?",
                          (start, end)):
        yield json.loads(row['data'])


def day_report(db, day):
    """Read one consistent snapshot for the till totals and corresponding inventory movements."""
    zone = shop_zone()
    start, end = _window(day, zone)
    return dict(day=day, timezone=zone.key, currency='EUR', start_utc=start, end_utc=end,
                **_register_report(db, start, end))


def finance_report(db, period, day):
    """Use the shop calendar and the same posted sales and returns as Business day."""
    if period not in ('day', 'week', 'month'):
        raise AppError(400, 'Choose day, week or month.')
    zone = shop_zone()
    _window(day, zone)  # Validates the anchor using the same rules as the day register.
    first = last = datetime.date.fromisoformat(day)
    try:
        if period == 'week':
            first -= datetime.timedelta(days=first.weekday())
            last = first + datetime.timedelta(days=6)
        elif period == 'month':
            first = first.replace(day=1)
            last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    except OverflowError:
        raise AppError(400, 'Choose a date inside the supported calendar.') from None
    start = _window(first.isoformat(), zone)[0]
    end = _window(last.isoformat(), zone)[1]
    report = _register_report(db, start, end, include_tenders=False)
    total, vat = report['totals'], report['vat']['totals']
    margin = total['net_sales_cents'] - total['net_cost_of_sales_cents'] - vat['owner_due_cents']
    return dict(period=period, start=first.isoformat(), end=last.isoformat(), timezone=zone.key, currency='EUR',
                net_sales_cents=total['net_sales_cents'], margin_before_vat_cents=margin,
                gross_profit_cents=None if vat['review_entries'] else margin - vat['vat_cents'],
                review_entries=vat['review_entries'], channels=report['channels'])


def _register_report(db, start, end, *, include_tenders=True):
    totals = dict(rafchu_arrived_units=0, rafchu_returned_units=0, received_units=0, sold_units=0, returned_units=0, written_off_units=0, purchase_cost_cents=0,
                  sales_cents=0, refunds_cents=0, net_sales_cents=0, net_cost_of_sales_cents=0,
                  writeoff_cost_cents=0, inventory_delta_cents=0,consigned_returned_to_owner_units=0,
                  owner_paid_cents=0, packages_opened=0, contents_created=0, cost_unpacked_cents=0)
    channels, tenders, refund_methods = {}, {}, {}
    import vat_report
    from valuation import _read_snapshot
    with _read_snapshot(db):
        rows=ledger.accounting_rows(db,start,end)
        vat=vat_report.summary(row for row in rows if row['kind'] in ('sell','return_sale'))
        for row in rows:
            kind, cost, gross = row['kind'], row['cost_cents'], row['gross_cents']
            totals['inventory_delta_cents'] += row['inventory_delta_cents']
            if kind in ('consignment.payout','consignment.repayment'):
                totals['owner_paid_cents']+=row['owner_paid_cents']
            elif kind=='return_consignment':
                totals['consigned_returned_to_owner_units']+=1
            elif kind == 'package.opened':
                totals['packages_opened'] += 1
                totals['cost_unpacked_cents'] += cost
            elif kind == 'package.created':
                totals['contents_created'] += 1
            elif kind == 'rafchu.receive':
                totals['rafchu_arrived_units'] += 1
            elif kind == 'rafchu.return':
                totals['rafchu_returned_units'] += 1
            elif kind == 'receive':
                totals['received_units'] += 1
                totals['purchase_cost_cents'] += cost
            elif kind == 'writeoff':
                totals['written_off_units'] += 1
                totals['writeoff_cost_cents'] += cost
            elif kind in ('sell','return_sale'):
                channel = row['channel'].casefold()
                line = channels.setdefault(channel, dict(channel=channel, sold=0, returned=0, net_sales_cents=0))
                line['net_sales_cents'] += gross
                totals['net_sales_cents'] += gross
                method = row['tender_method']
                if kind == 'return_sale' and row['refund_tenders']:
                    for part in row['refund_tenders']:
                        name = part['method']
                        refund_methods[name] = refund_methods.get(name,0) + part['amount_cents']
                elif method:
                    target = tenders if kind == 'sell' else refund_methods
                    target[method] = target.get(method,0) + abs(gross)
                if kind == 'sell':
                    line['sold'] += 1
                    totals['sold_units'] += 1
                    totals['sales_cents'] += gross
                    totals['net_cost_of_sales_cents'] += cost
                else:
                    line['returned'] += 1
                    totals['returned_units'] += 1
                    totals['refunds_cents'] -= gross
                    totals['net_cost_of_sales_cents'] -= cost
        if include_tenders:
            for receipt in _receipt_events(db, start, end):
                for tender in receipt['tenders']:
                    method = tender['method']
                    tenders[method] = tenders.get(method, 0) + tender['amount_cents']
    return dict(totals=totals,
                vat=vat,
                channels=[channels[k] for k in sorted(channels)], checkout_tenders=tenders,
                refund_tenders=refund_methods, other_refunds_cents=totals['refunds_cents'] - sum(refund_methods.values()),
                other_sales_cents=totals['sales_cents'] - sum(tenders.values()))


def compare(db, actor, payload, key):
    raw, day = payload.get('content'), payload.get('day')
    day_basis, references = payload.get('day_basis', 'utc'), payload.get('references', 'line')
    if day_basis not in ('utc', 'shop') or references not in ('line', 'receipt'):
        raise AppError(400, "Choose a supported business day and reference type.")
    zone = shop_zone() if day_basis == 'shop' else ZoneInfo('UTC')
    start, end = _window(day, zone)
    if not isinstance(raw, str) or len(raw) > 4_000_000:
        raise AppError(400, "Provide a settlement CSV of up to 4 MB.")
    actual = {}
    reader = csv.DictReader(io.StringIO(raw.lstrip('\ufeff')))
    if len(reader.fieldnames or ()) != 3 or set(reader.fieldnames) != {'channel', 'reference', 'amount_eur'}:
        raise AppError(400, "Use the CSV header channel,reference,amount_eur.")
    for n, row in enumerate(reader, 2):
        try:
            channel, ref = row['channel'].strip().casefold(), row['reference'].strip()
            cents = Decimal(row['amount_eur']) * 100
            if (not channel or not ref or cents != cents.to_integral_value() or
                    not cents.is_finite() or abs(cents) > 10**12 or None in row):
                raise ValueError
            entry = (channel, ref)
            if entry in actual:
                raise AppError(400, f"Repeated channel and receipt reference on CSV line {n}.")
            actual[entry] = int(cents)
        except (ValueError, AttributeError, DecimalException, TypeError):
            raise AppError(400, f"Check channel, reference and euro amount on CSV line {n}.")
    # Preserve original request fingerprints for existing line-by-line UTC settlements.
    context = '' if (day_basis, references) == ('utc', 'line') else json.dumps([day_basis, zone.key, references]) + '\n'
    fingerprint = hashlib.sha256((context + day + '\n' + raw).encode()).hexdigest()
    with transaction(db):
        previous = db.execute("SELECT * FROM reconciliations WHERE actor_id=? AND key=?",
                              (actor['id'], key)).fetchone()
        if previous:
            if previous['fingerprint'] != fingerprint:
                raise AppError(409, "This request key was already used for a different settlement.")
            return json.loads(previous['result'])
        expected = {}
        grouped = {}
        if references == 'receipt':
            for receipt in _receipt_events(db, start, end):
                grouped.update((event_id, receipt['reference']) for event_id in receipt['sale_events'])
        for row in ledger.accounting_rows(db, start, end):
            if row['kind'] in ('sell', 'return_sale'):
                entry = (row['channel'].casefold(), grouped.get(row['event_id'], row['reference']))
                expected[entry] = expected.get(entry, 0) + row['gross_cents']
        matched, differences = 0, []
        for ch, ref in sorted(expected.keys() | actual.keys()):
            a, b = expected.get((ch,ref)), actual.get((ch,ref))
            if a == b:
                matched += 1
            else:
                differences.append(dict(channel=ch, reference=ref, expected_cents=a, settled_cents=b))
        report = dict(day=day, timezone=zone.key, references=references, matched=matched, differences=differences)
        ledger.append_admin_event(db, actor, 'reconcile', {**report, 'statement_sha256':fingerprint})
        db.execute("INSERT INTO reconciliations VALUES(?,?,?,?)", (
            actor['id'],key,fingerprint,json.dumps(report,separators=(',',':'))))
        return report


CSV_FIELDS = ('event_id','created_at','kind','card_id','name','set_name','currency','location',
              'channel','reference','actor_id','actor_name','actor_role','cost_cents','gross_cents',
              'inventory_delta_cents','quantity_delta','notes','supplier','lot_id','product_sku','tender_method','shift_id','till_name',
              'stock_class','vat_status','vat_scheme','vat_rate_bps','margin_purchase_cents','taxable_incl_vat_cents',
              'taxable_base_cents','vat_cents','owner_due_cents','keep_retained_cents','keep_after_vat_cents','consignor_ref','agreement_ref',
              'owner_paid_cents','owner_balance_delta_cents','parent_card_id','package_opening_event')


def csv_cell(value):
    if isinstance(value,str) and value.lstrip(' \r\n\t')[:1] in ('=','+','-','@'):
        return "'" + value
    return value


def export(db, day=None):
    bounds = _window(day, shop_zone()) if day is not None else ()
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS, extrasaction='ignore')
    writer.writeheader()
    for row in ledger.accounting_rows(db, *bounds):
        writer.writerow({key:csv_cell(value) for key,value in row.items()})
    return stream.getvalue().encode('utf-8-sig')


def tender_export(db, day):
    """One signed row per tender per payment or refund; group basket children under their receipt."""
    start, end = _window(day, shop_zone())
    stream = io.StringIO(newline='')
    fields=('event_id','created_at','actor_id','actor_name','channel','reference','kind','method',
            'currency','amount_cents','shift_id','till_name','card_id')
    writer=csv.DictWriter(stream,fieldnames=fields)
    writer.writeheader()
    from valuation import _read_snapshot
    with _read_snapshot(db):
        for value in tender_rows(db,start,end):
            writer.writerow({key:csv_cell(v) for key,v in value.items()})
    return stream.getvalue().encode('utf-8-sig')


def tender_rows(db,start,end):
    # Receipt and per-copy events from a single checkout share one posting instant.
    children=set()
    for receipt in _receipt_events(db,start,end):
        children.update(receipt['sale_events'])
    for row in db.execute("""SELECT id,created_at,actor_id,actor_name,card_id,kind,data FROM events
        WHERE created_at>=? AND created_at<? AND kind IN ('sell','return_sale','checkout.receipt')
        ORDER BY id""",(start,end)):
        if row['id'] in children: continue
        data=json.loads(row['data'])
        kind=row['kind']
        if kind=='checkout.receipt':
            pieces=data['tenders']
        elif kind=='return_sale' and data.get('refund_tenders'):
            pieces=data['refund_tenders']
        else:
            pieces=[{'method':data.get('tender_method') or 'unrecorded','amount_cents':data['amount_cents']}]
        for part in pieces:
            value=dict(event_id=row['id'],created_at=row['created_at'],actor_id=row['actor_id'],
                       actor_name=row['actor_name'],channel=data.get('channel','store'),reference=data['reference'],
                       kind='refund' if kind=='return_sale' else 'sale',method=part['method'],currency='EUR',
                       amount_cents=part['amount_cents']*(-1 if kind=='return_sale' else 1),
                       shift_id=data.get('shift_id',''),till_name=data.get('till_name',''),card_id=row['card_id'] or '')
            yield value
