"""Store-week stock close and reconciliation of receipt tenders, processor batches and bank deposits."""
import csv
import datetime as dt
import hashlib
import io
import json
import re
from collections import defaultdict
from decimal import Decimal

import accounting
import ledger
import valuation
from fulfillment import LOCAL_CHANNELS


STATEMENT_FIELDS = ('channel','receipt_reference','batch_reference','payout_reference','payout_date','gross_eur','fee_eur')
BANK_FIELDS = ('payout_reference','deposit_date','deposit_eur')
METHODS = ('card','bank','other')


def _dates(day):
    zone=accounting.shop_zone()
    accounting._window(day,zone)
    chosen=dt.date.fromisoformat(day)
    today=dt.datetime.now(zone).date()
    if chosen>today:
        raise ledger.LedgerError('Choose a shop date through today.')
    try:
        first=chosen-dt.timedelta(days=chosen.weekday())
        last=min(first+dt.timedelta(days=6),today)
    except OverflowError:
        raise ledger.LedgerError('Choose a supported shop date.') from None
    return first,last


def _closes(db,start,end):
    return [json.loads(r[0]) for r in db.execute("""SELECT data FROM events WHERE kind='till.close'
           AND created_at>=? AND created_at<? ORDER BY id""",(start,end))]


def _open_drawers_at(db,end):
    return [dict(r) for r in db.execute("""SELECT json_extract(o.data,'$.shift_id') AS shift_id,
        json_extract(o.data,'$.till_name') AS till_name,o.actor_name AS cashier FROM events o
        WHERE o.kind='till.open' AND o.created_at<? AND NOT EXISTS (
          SELECT 1 FROM events c WHERE c.kind='till.close' AND c.created_at<?
          AND json_extract(c.data,'$.shift_id')=json_extract(o.data,'$.shift_id'))
        ORDER BY o.id""",(end,end))]


def report(db,day):
    first,last = _dates(day)
    with valuation._read_snapshot(db):
        days=[]
        totals=defaultdict(int)
        tenders=defaultdict(int)
        for i in range((last-first).days+1):
            result=accounting.day_report(db,(first+dt.timedelta(days=i)).isoformat())
            t=result['totals']
            for key in ('sales_cents','refunds_cents','net_sales_cents','net_cost_of_sales_cents','writeoff_cost_cents','purchase_cost_cents','owner_paid_cents'):
                totals[key]+=t[key]
            for method,amount in result['checkout_tenders'].items():
                tenders[method]+=amount
            for method,amount in result['refund_tenders'].items():
                tenders[method]-=amount
            tenders['unrecorded']+=result['other_sales_cents']-result['other_refunds_cents']
            days.append(dict(day=result['day'],sales_cents=t['net_sales_cents'],cost_cents=t['net_cost_of_sales_cents']))
        stock=valuation.report(db,dict(start=first.isoformat(),end=last.isoformat()))
        period=stock['period']
        start,end=period['start_utc'],period['end_exclusive_utc']
        closes=_closes(db,start,end)
        drawer_differences=[{k:c[k] for k in ('shift_id','till_name','cash_variance_cents','card_variance_cents','variance_reason')}
                            for c in closes if c['cash_variance_cents'] or c['card_variance_cents']]
        balance=db.execute("""SELECT COALESCE(SUM(json_extract(data,'$.delta_cents')),0) FROM events
                      WHERE kind IN ('credit.issue','credit.redeem','credit.restore','credit.replace')
                      AND created_at<?""",(end,)).fetchone()[0]
        latest={}
        for row in db.execute("""SELECT id,created_at,data FROM events WHERE id IN
            (SELECT MAX(id) FROM events WHERE kind='processor.reconciled' AND json_extract(data,'$.week_start')=?
             GROUP BY json_extract(data,'$.method')) ORDER BY id DESC""",(first.isoformat(),)):
            data=json.loads(row['data'])
            latest[data['method']]=dict(event_id=row['id'],compared_at=row['created_at'],**data['summary'])
        return dict(period=period,days=days,totals=dict(totals),tenders=dict(tenders),opening=stock['opening'],
                    closing=stock['closing'],stock_difference=stock['difference'],stock_balanced=stock['balanced'],
                    closing_credit_cents=balance,closed_drawers=len(closes),open_drawers=_open_drawers_at(db,end),
                    drawer_differences=drawer_differences,
                    cash_variance_cents=sum(c['cash_variance_cents'] for c in closes),
                    cash_variance_count=sum(c['cash_variance_cents']!=0 for c in closes),
                    terminal_variance_cents=sum(c['card_variance_cents'] or 0 for c in closes),
                    terminal_variance_count=sum(bool(c['card_variance_cents']) for c in closes),
                    compared_terminal_batches=sum(c['card_variance_cents'] is not None for c in closes),
                    processor=latest)


def _csv(raw,fields,name):
    if not isinstance(raw,str) or len(raw)>2_000_000:
        raise ledger.LedgerError(f'Provide a {name} CSV of up to 2 MB.')
    reader=csv.DictReader(io.StringIO(raw.lstrip('\ufeff')),strict=True)
    try:
        if len(reader.fieldnames or [])!=len(fields) or set(reader.fieldnames)!=set(fields):
            raise ledger.LedgerError(f'Use the {name} header '+','.join(fields)+'.')
        for n,row in enumerate(reader,2):
            if n>10001 or None in row or any(not value or not value.strip() or len(value)>256 for value in row.values()):
                raise ledger.LedgerError(f'Check the fields on {name} line {n}. Limit each file to 10,000 rows.')
            yield {key:value.strip() for key,value in row.items()}
    except csv.Error:
        raise ledger.LedgerError(f'Check the quoting and field lengths in the {name} CSV.') from None


def _cents(value):
    if not re.fullmatch(r'-?[0-9]{1,10}(?:\.[0-9]{1,2})?',value):
        raise ledger.LedgerError('Use decimal EUR amounts with at most two decimal places.')
    return int(Decimal(value)*100)


def _iso_day(raw):
    try:
        value=dt.date.fromisoformat(raw)
        if raw!=value.isoformat():
            raise ValueError
    except ValueError:
        raise ledger.LedgerError('Use YYYY-MM-DD for payout and deposit dates.') from None
    return raw


def _bank_rows(text):
    bank={}
    for row in _csv(text,BANK_FIELDS,'bank'):
        key=row['payout_reference']
        if key in bank:
            raise ledger.LedgerError('Repeat bank payout reference: '+key)
        bank[key]=(_iso_day(row['deposit_date']),_cents(row['deposit_eur']))
    return bank


def compare(db,actor,p,at):
    first,last=_dates(p.get('day'))
    method=ledger._text(p,'method',required=True)
    if method not in METHODS:
        raise ledger.LedgerError('Choose card, bank or other as the processor tender.')
    start=accounting._window(first.isoformat(),accounting.shop_zone())[0]
    end=accounting._window(last.isoformat(),accounting.shop_zone())[1]
    posted={}
    registered=defaultdict(lambda:defaultdict(int))
    ambiguous=set()

    def include(r):
        key=(r['channel'].casefold(),r['reference'])
        registered[key][r['method']]+=r['amount_cents']
        if r['method']==method:
            if key in posted:
                ambiguous.add(key)
                posted[key]['amount_cents']+=r['amount_cents']
            else:
                posted[key]=r

    for r in accounting.tender_rows(db,start,end):
        include(r)
    dates,statement,payouts,batches={}, {},defaultdict(int),{}
    batch_totals={}
    fees=0
    for row in _csv(p.get('statement'),STATEMENT_FIELDS,'processor'):
        key=(row['channel'].casefold(),row['receipt_reference'])
        if key in statement:
            raise ledger.LedgerError('Repeat processor receipt and channel: '+key[1])
        payout,batch=row['payout_reference'],row['batch_reference']
        date=_iso_day(row['payout_date'])
        if dates.setdefault(payout,date)!=date or batches.setdefault(batch,payout)!=payout:
            raise ledger.LedgerError('Rows for each batch and payout must agree on the payout reference and date.')
        amount,fee=_cents(row['gross_eur']),_cents(row['fee_eur'])
        statement[key]=(amount,batch)
        payouts[payout]+=amount-fee
        line=batch_totals.setdefault(batch,dict(reference=batch,payout_reference=payout,gross_cents=0,fee_cents=0,receipts=0))
        line['gross_cents']+=amount
        line['fee_cents']+=fee
        line['receipts']+=1
        fees+=fee
    bank=_bank_rows(p.get('deposits'))
    # Include identified receipts from adjacent weeks when their processor payout spans the boundary.
    # Unrelated receipts from those days never become missing items in this week's close.
    in_week=set(registered)
    relevant_payouts={payout for payout,date in dates.items() if first.isoformat()<=date<=last.isoformat()}
    relevant_payouts.update(batches[statement[key][1]] for key in set(statement)&in_week)
    outside=set()
    extra=sorted({ref for channel,ref in set(statement)-in_week})
    if extra:
        extra_days=set()
        for row in db.execute("""SELECT created_at FROM events WHERE kind IN ('sell','return_sale','checkout.receipt')
            AND json_extract(data,'$.reference') IN (SELECT value FROM json_each(?)) AND (created_at<? OR created_at>=?)""",
            (json.dumps(extra),start,end)):
            extra_days.add(dt.datetime.fromisoformat(row[0].replace('Z','+00:00')).astimezone(accounting.shop_zone()).date().isoformat())
        for day in sorted(extra_days):
            for r in accounting.tender_rows(db,*accounting._window(day,accounting.shop_zone())):
                key=(r['channel'].casefold(),r['reference'])
                if key in statement and key not in in_week:
                    include(r)
                    if batches[statement[key][1]] not in relevant_payouts:
                        outside.add(key)
    shift_ids=sorted({r['shift_id'] for r in posted.values() if r['shift_id']})
    actual_batches=dict(db.execute("""SELECT json_extract(data,'$.shift_id'),json_extract(data,'$.terminal_reference')
            FROM events WHERE kind='till.close' AND json_extract(data,'$.shift_id') IN (SELECT value FROM json_each(?))""",
            (json.dumps(shift_ids),)))
    differences=[]
    matched=0
    for key in sorted(set(posted)|set(statement)):
        r=posted.get(key)
        gross,batch=statement.get(key,(None,None))
        expected=r['amount_cents'] if r else None
        recorded=actual_batches.get(r['shift_id']) if r and method=='card' else None
        issue=''
        if key in outside:
            issue='Receipt and payout outside the selected week'
        elif key in ambiguous:
            issue='Multiple register entries share this reference'
        elif not r and key in registered:
            issue='Tender method unrecorded' if 'unrecorded' in registered[key] else 'Tender method differs'
        elif not r:
            issue='Missing from register'
        elif gross is None:
            issue='Missing from processor'
        elif gross!=expected:
            issue='Tender amount differs'
        elif method=='card' and r['channel'].strip().casefold() in LOCAL_CHANNELS and not recorded:
            issue='Terminal batch unverified'
        elif recorded and recorded!=batch:
            issue='Terminal batch differs'
        if issue:
            receipts=registered.get(key)
            differences.append(dict(channel=key[0],reference=key[1],expected_cents=expected,processor_cents=gross,
                                    receipt_net_cents=sum(receipts.values()) if receipts else None,
                                    registered_methods=sorted(receipts or ()),
                                    expected_batch=recorded,batch=batch,issue=issue))
        else:
            matched+=1
    deposits=[]
    for ref in sorted(set(payouts)|set(bank)):
        date,received=bank.get(ref,(None,None))
        due=payouts.get(ref)
        issues=[]
        if due is None:
            issues.append('Unexpected bank deposit')
        elif received is None:
            issues.append('Awaiting bank deposit')
        else:
            if due!=received:
                issues.append('Amount differs')
            if dates[ref]!=date:
                issues.append('Date differs')
        deposits.append(dict(reference=ref,expected_date=dates.get(ref),deposit_date=date,expected_cents=due,
                             deposit_cents=received,matched=not issues,issues=issues))
    summary=dict(matched_receipts=matched,receipt_differences=len(differences),fee_cents=fees,
                 statement_gross_cents=sum(item[0] for item in statement.values()),batches=len(batches),
                 expected_deposit_cents=sum(payouts.values()),bank_deposit_cents=sum(v[1] for v in bank.values()),
                 payout_differences=sum(not r['matched'] for r in deposits))
    result=dict(week_start=first.isoformat(),week_end=last.isoformat(),method=method,summary=summary,
                differences=differences,deposits=deposits,batches=[batch_totals[k] for k in sorted(batch_totals)],
                statement_sha256=hashlib.sha256(p['statement'].encode()).hexdigest(),
                deposits_sha256=hashlib.sha256(p['deposits'].encode()).hexdigest())
    event=ledger._record(db,actor,'processor.reconciled',result,at)
    return dict(result,event_id=event)
