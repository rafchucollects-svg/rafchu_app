"""Finnish per-item VAT treatment, frozen on sale and reversed on a full return."""
import csv
import io
import json

import accounting
import ledger
import valuation


FI_STANDARD_BPS = 2550
CLASSES = ('new','used','consigned','unclassified')
AMOUNTS = ('gross_cents','margin_purchase_cents','owner_due_cents','keep_retained_cents',
           'taxable_incl_vat_cents','taxable_base_cents','vat_cents','keep_after_vat_cents')


def sale_policy(card, amount, *, owner_cents=0, channel, external=False):
    """The Finnish shop uses VAT-inclusive prices and the item-by-item margin method."""
    category=card.get('stock_class')
    if category not in ('new','used','consigned'):
        raise ledger.LedgerError('Choose the stock VAT class before calculating tax.')
    if type(amount) is not int or amount<0 or type(owner_cents) is not int or not 0<=owner_cents<=amount:
        raise ledger.LedgerError('Invalid VAT consideration or owner allocation.')
    if category!='consigned' and owner_cents:
        raise ledger.LedgerError('An owner share applies only to consigned goods.')
    normal=category=='new'
    consigned=category=='consigned'
    purchase=None if normal else (owner_cents if consigned else card['cost_cents'])
    retained=amount-owner_cents if consigned else None
    # External order ingestion records the item consideration but does not establish
    # the delivery country, export evidence, or total taxable shipping charges.
    domestic=not external and channel.strip().casefold()=='store'
    result=dict(version=1,stock_class=category,scheme='normal' if normal else 'margin',
                status='calculated' if domestic else 'review_jurisdiction',
                gross_cents=amount,margin_purchase_cents=purchase,
                owner_due_cents=owner_cents if consigned else None,keep_retained_cents=retained,
                rate_bps=None,taxable_incl_vat_cents=None,taxable_base_cents=None,
                vat_cents=None,keep_after_vat_cents=None)
    if domestic:
        taxable=amount if normal else max(0,amount-purchase)
        divisor=10000+FI_STANDARD_BPS
        vat=(taxable*FI_STANDARD_BPS + divisor//2)//divisor
        result.update(rate_bps=FI_STANDARD_BPS,taxable_incl_vat_cents=taxable,
                      taxable_base_cents=taxable-vat,vat_cents=vat,
                      keep_after_vat_cents=retained-vat if consigned else None)
    return result


def refund_policy(original):
    """Copy the original VAT facts, reversing each monetary component to the cent."""
    return {k:-v if k in AMOUNTS and v is not None else v for k,v in original.items()}


def matches_sale(data, *, external=False):
    card=data['card']
    if not card.get('stock_class'):
        return 'vat' not in data
    # The version-one calculation remains fixed when new rate versions are added.
    expected=sale_policy(card,data['amount_cents'],owner_cents=data.get('consignment',{}).get('owner_due_cents',0),
                         channel=data['channel'],external=external)
    return ledger._json(expected)==ledger._json(data.get('vat'))


def matches_refund(original,data):
    if 'vat' not in original:
        return 'vat' not in data
    return ledger._json(refund_policy(original['vat']))==ledger._json(data.get('vat'))


def fields(data,kind):
    """Separate unclassified historical sales from supplies calculated at zero VAT."""
    vat=data.get('vat',{})
    split=data.get('consignment',{})
    category=data['card'].get('stock_class') or 'unclassified'
    result=dict(stock_class=category,vat_scheme=vat.get('scheme'),vat_status=vat.get('status'),
                vat_rate_bps=vat.get('rate_bps'),consignor_ref=split.get('consignor_ref'),
                agreement_ref=split.get('agreement_ref'))
    result.update({k:vat.get(k) for k in AMOUNTS if k!='gross_cents'})
    if kind in ('sell','return_sale') and not vat:
        result['vat_status']='review_unclassified'
    return result


def _rows(db,period):
    # Date and revision are pinned just like the inventory valuation.
    for row in db.execute("""SELECT id,kind,created_at,card_id,data FROM events
        WHERE kind IN ('sell','return_sale') AND id<=? AND created_at>=? AND created_at<? ORDER BY id""",
        (period['through_event'],period['start_utc'],period['end_exclusive_utc'])):
        record=json.loads(row['data'])
        yield dict(event_id=row['id'],created_at=row['created_at'],kind=row['kind'],card_id=row['card_id'],
                   original_sale_event=record.get('sale_event_id',row['id']),name=record['card']['name'],
                   channel=record['channel'],reference=record['reference'],
                   gross_cents=record['amount_cents']*(-1 if row['kind']=='return_sale' else 1),
                   **fields(record,row['kind']))


def _totals():
    return dict(entries=0,sales=0,returns=0,calculated_entries=0,review_entries=0,
                review_gross_cents=0,**dict.fromkeys(AMOUNTS,0))


def _add(total,row):
    total['entries']+=1
    total['sales' if row['kind']=='sell' else 'returns']+=1
    for k in AMOUNTS:
        if row[k] is not None:
            total[k]+=row[k]
    if row['vat_status']=='calculated':
        total['calculated_entries']+=1
    else:
        total['review_entries']+=1
        total['review_gross_cents']+=row['gross_cents']


def summary(rows):
    totals=_totals()
    classes={k:_totals() for k in CLASSES}
    for row in rows:
        _add(totals,row)
        _add(classes[row['stock_class']],row)
    return dict(totals=totals,categories=[dict(stock_class=k,**t) for k,t in classes.items() if t['entries']])


def report(db,params):
    with valuation._read_snapshot(db):
        period=valuation._period(db,params)
        return dict(period=period,**summary(_rows(db,period)))


def export(db,params):
    with valuation._read_snapshot(db):
        period=valuation._period(db,params)
        out=io.StringIO(newline='')
        columns=('start_shop_date','end_shop_date','through_event','through_hash','event_id',
                 'created_at','kind','original_sale_event','card_id','name','channel','reference','currency',
                 'stock_class','vat_scheme','vat_status','vat_rate_bps','consignor_ref','agreement_ref',*AMOUNTS)
        writer=csv.DictWriter(out,columns)
        writer.writeheader()
        for row in _rows(db,period):
            values=dict(start_shop_date=period['start'],end_shop_date=period['end'],
                        through_event=period['through_event'],through_hash=period['through_hash'],currency='EUR',**row)
            writer.writerow({k:accounting.csv_cell(v) for k,v in values.items()})
        return out.getvalue().encode('utf-8-sig')
