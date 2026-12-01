"""Ownership terms, owner statements and custody handover for consigned inventory."""
import json
import re
import sqlite3
import unicodedata

import checkout
import ledger
import shifts

STOCK_CLASSES = ('used','new','consigned')
OWNER = re.compile(r'[A-Z0-9][A-Z0-9._-]{0,63}')
CONTRACT_FIELDS = ('consignor_ref','agreement_ref','owner_bps','appraised_market_cents')
SETTLEMENTS = ('consignment.payout','consignment.repayment')
# The original receive or classification carries the terms. Financial postings are immutable events.
OWNER_SQL = "COALESCE(json_extract(data,'$.consignment.consignor_ref'),json_extract(data,'$.consignor_ref'))"
MOVEMENTS = "('receive','classify_stock','sell','return_sale','return_consignment','writeoff','consignment.payout','consignment.repayment')"
OWNED_INTAKE = "(kind='package.created' OR (kind='receive' AND json_extract(data,'$.lot_id') IS NOT NULL))"


def init_db(db):
    db.execute(f"CREATE INDEX IF NOT EXISTS consignment_owner_history ON events({OWNER_SQL},id) "
               f"WHERE kind IN {MOVEMENTS} AND {OWNER_SQL} IS NOT NULL")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS consignment_settlement_reference
        ON events(json_extract(data,'$.reference_key'))
        WHERE kind IN ('consignment.payout','consignment.repayment')""")


def owner_ref(value):
    if not isinstance(value,str) or not value.strip().isascii() or not OWNER.fullmatch(value.strip().upper()):
        raise ledger.LedgerError('Enter a consignor code of 1–64 letters, digits, periods, hyphens or underscores.')
    return value.strip().upper()


def intake_terms(payload, cost_cents, *, kind):
    if 'keep_bps' in payload or 'consignor_type' in payload:
        raise ledger.LedgerError('Enter the agreed owner share in basis points.')
    stock_class=payload.get('stock_class')
    if stock_class in (None,''):
        stock_class=None
    elif stock_class not in STOCK_CLASSES:
        raise ledger.LedgerError('Choose Used, New or Consigned.')
    if stock_class!='consigned':
        if any(payload.get(field) not in (None,'') for field in CONTRACT_FIELDS):
            raise ledger.LedgerError('Consignment terms apply only to consigned stock.')
        return stock_class,None
    if type(cost_cents) is not int or cost_cents!=0:
        raise ledger.LedgerError('Consigned stock has zero shop acquisition cost.')
    owner = owner_ref(payload.get('consignor_ref'))
    agreement = ledger._text(payload,'agreement_ref',required=True,limit=120)
    rate = payload.get('owner_bps')
    if type(rate) is not int or not 0 <= rate <= 10000:
        raise ledger.LedgerError('Specify the agreed owner share from 0 to 10,000 basis points.')
    contract = dict(consignor_ref=owner,agreement_ref=agreement,owner_bps=rate,keep_bps=10000-rate)
    appraisal = payload.get('appraised_market_cents')
    if appraisal not in (None,''):
        appraisal = ledger._money(payload,'appraised_market_cents',minimum=1)
        contract['appraised_market_cents'] = appraisal
    return stock_class,contract


def terms(db, card_id):
    row=db.execute("""SELECT json_extract(data,'$.consignment') FROM events WHERE card_id=?
        AND kind IN ('receive','classify_stock') ORDER BY id DESC LIMIT 1""",(card_id,)).fetchone()
    return json.loads(row[0]) if row and row[0] else None


def visible_event(actor,event):
    """Keep operational stock events visible while reserving settlement and agreement terms for managers."""
    if actor['role'] in ('owner','manager'):
        return event
    data=event['data']
    kind=event['kind']
    if kind in SETTLEMENTS:
        return dict(event,data={},consignment_terms_private=True)
    if 'consignment' not in data and data.get('stock_class')!='consigned':
        return event
    hidden={'consignment','vat'}
    if kind in ('receive','classify_stock','return_consignment'):
        hidden.update(('reference','reason','supplier'))
    return dict(event,data={k:v for k,v in data.items() if k not in hidden},consignment_terms_private=True)


def split(contract, amount):
    # Round the agreed owner's share half up; the shop receives the exact remainder.
    owner=(amount*contract['owner_bps']+5000)//10000
    return dict(contract,gross_cents=amount,owner_due_cents=owner,keep_retained_cents=amount-owner)


def reverse(posting):
    return dict(posting,**{key:-posting[key] for key in ('gross_cents','owner_due_cents','keep_retained_cents')})


def classify(db, actor, p, at):
    card=ledger._available(db,p)
    checkout.require_stock_revision(db,card['id'],p.get('expected_stock_event'))
    if card.get('stock_class') or db.execute(
            "SELECT 1 FROM events WHERE card_id=? AND kind='sell' LIMIT 1",(card['id'],)).fetchone():
        raise ledger.LedgerError('Only never-sold, unclassified copies can receive a stock classification.',409)
    cls,contract=intake_terms(p,card['cost_cents'],kind=card['kind'])
    if not cls:
        raise ledger.LedgerError('Choose a stock classification.')
    if contract and db.execute(f"SELECT 1 FROM events WHERE card_id=? AND {OWNED_INTAKE}",(card['id'],)).fetchone():
        raise ledger.LedgerError('A copy received on a shop purchase lot or from an opened package cannot be reassigned to a consignor.',409)
    data=dict(reason=ledger._text(p,'reason',required=True,limit=600),expected_stock_event=p['expected_stock_event'])
    if contract:
        data['consignment']=contract
    db.execute('UPDATE cards SET stock_class=?,updated_at=? WHERE id=?',(cls,at,card['id']))
    card.update(stock_class=cls,updated_at=at)
    event=ledger._record(db,actor,'classify_stock',data,at,card)
    return dict(card=card,event_id=event)


def _terms_for(db,card):
    contract=terms(db,card['id'])
    if card.get('stock_class')!='consigned' or not contract:
        raise ledger.LedgerError('This copy has no consignment agreement.',409)
    return contract


def sell_fields(db,card,amount,channel,*,external=False):
    if not card.get('stock_class'):
        return {}
    import vat_report
    contract=_terms_for(db,card) if card['stock_class']=='consigned' else None
    posting=split(contract,amount) if contract else None
    vat=vat_report.sale_policy(card,amount,owner_cents=posting['owner_due_cents'] if posting else 0,
                               channel=channel,external=external)
    return dict(vat=vat,**({'consignment':posting} if posting else {}))


def handover(db,actor,p,at):
    card=ledger._available(db,p)
    checkout.require_stock_revision(db,card['id'],p.get('expected_stock_event'))
    contract=_terms_for(db,card)
    if owner_ref(p.get('consignor_ref'))!=contract['consignor_ref']:
        raise ledger.LedgerError('The owner code does not match this physical copy.',409)
    data=dict(consignment=contract,reference=ledger._text(p,'reference',required=True),
              reason=ledger._text(p,'reason',required=True,limit=600),expected_stock_event=p['expected_stock_event'])
    db.execute("UPDATE cards SET status='returned_to_owner',updated_at=? WHERE id=?",(at,card['id']))
    card.update(status='returned_to_owner',updated_at=at)
    event=ledger._record(db,actor,'return_consignment',data,at,card)
    return dict(card=card,event_id=event)


def _financial_delta(kind,data):
    signed=data.get('consignment',{})
    return (signed.get('owner_due_cents',0),signed.get('keep_retained_cents',0),
            data['amount_cents'] if kind=='consignment.payout' else 0,
            data['amount_cents'] if kind=='consignment.repayment' else 0)


def statement(db,consignor_ref=None,before=None):
    owner=owner_ref(consignor_ref) if consignor_ref is not None else None
    if before is not None and (not re.fullmatch(r'[1-9][0-9]{0,18}',str(before)) or int(before)>2**63-1):
        raise ledger.LedgerError('Use an event ID to page the owner statement.')
    where=f"FROM events WHERE kind IN {MOVEMENTS} AND {OWNER_SQL} IS NOT NULL"
    params=[]
    if owner:
        where+=f' AND {OWNER_SQL}=?'
        params.append(owner)
    # Aggregate all historical entries even when the caller requests an older movement page.
    sums=f"""SELECT {OWNER_SQL} consignor_ref,
        COALESCE(SUM(json_extract(data,'$.consignment.owner_due_cents')),0) owner_due_cents,
        COALESCE(SUM(json_extract(data,'$.consignment.keep_retained_cents')),0) keep_retained_cents,
        SUM(CASE WHEN kind='consignment.payout' THEN json_extract(data,'$.amount_cents') ELSE 0 END) paid_cents,
        SUM(CASE WHEN kind='consignment.repayment' THEN json_extract(data,'$.amount_cents') ELSE 0 END) repaid_cents """
    # Keep balances, history and the cursor on one SQLite snapshot, including during payout.
    snapshot=not db.in_transaction
    if snapshot:
        db.execute('BEGIN')
    try:
        accounts=[]
        for row in db.execute(sums+where+' GROUP BY 1 ORDER BY 1',params):
            account=dict(row)
            account['balance_cents']=account['owner_due_cents']-account['paid_cents']+account['repaid_cents']
            accounts.append(account)
        if before:
            where+=' AND id<?'
            params.append(int(before))
        rows=db.execute('SELECT id,kind,card_id,created_at,actor_name,data '+where+' ORDER BY id DESC LIMIT 51',params).fetchall()
        movements=[]
        for row in rows[:50]:
            data=json.loads(row['data'])
            contract=data.get('consignment',{})
            due,keep,paid,repaid=_financial_delta(row['kind'],data)
            movements.append(dict(event_id=row['id'],kind=row['kind'],created_at=row['created_at'],
                                  actor_name=row['actor_name'],card_id=row['card_id'],
                                  tender_method=data.get('tender_method',''),till_name=data.get('till_name',''),
                                  name=data.get('card',{}).get('name',''),channel=data.get('channel',''),
                                  agreement_ref=contract.get('agreement_ref',''),
                                  consignor_ref=contract.get('consignor_ref',data.get('consignor_ref')),
                                  reference=data.get('reference',contract.get('agreement_ref','')),
                                  gross_cents=contract.get('gross_cents',0),owner_due_cents=due,
                                  keep_retained_cents=keep,paid_cents=paid,repaid_cents=repaid,balance_delta_cents=due-paid+repaid))
        return dict(accounts=accounts,movements=movements,before=rows[49]['id'] if len(rows)>50 else None)
    finally:
        if snapshot:
            db.rollback()


def _reference_key(reference):
    return ' '.join(unicodedata.normalize('NFKC',reference).casefold().split())


def _settle(db,actor,p,at,kind):
    owner=owner_ref(p.get('consignor_ref'))
    amount=ledger._money(p,'amount_cents',minimum=1)
    reference=ledger._text(p,'reference',required=True)
    accounts=statement(db,owner)['accounts']
    if not accounts:
        raise ledger.LedgerError('The register has no stock or postings for that consignor.',404)
    balance=accounts[0]['balance_cents']
    payout=kind=='consignment.payout'
    if amount>(balance if payout else -balance):
        raise ledger.LedgerError('The amount exceeds the outstanding balance for this payment direction.',409)
    data=dict(consignor_ref=owner,amount_cents=amount,reference=reference,reference_key=_reference_key(reference),
              balance_before_cents=balance,balance_after_cents=balance+(-amount if payout else amount))
    method=ledger._text(p,'tender_method',required=True)
    if method not in ('cash','bank'):
        raise ledger.LedgerError('Choose cash or bank transfer for the consignor payment.')
    if method=='cash':
        data.update(shifts.basket_context(db,actor,p,cash=True,settlement=True))
    elif p.get('shift_id'):
        raise ledger.LedgerError('A drawer applies only to a cash consignor payment.')
    data.update(tender_method=method)
    try:
        event=ledger.append_admin_event(db,actor,kind,data,at=at)
    except sqlite3.IntegrityError:
        raise ledger.LedgerError('This settlement reference has already been used.',409) from None
    return dict(event_id=event,consignor_ref=owner,balance_cents=data['balance_after_cents'])


def payout(db,actor,p,at):
    return _settle(db,actor,p,at,'consignment.payout')


def repayment(db,actor,p,at):
    return _settle(db,actor,p,at,'consignment.repayment')


class OwnershipAudit:
    """Reconcile classification, physical handovers and owner balances in event order."""

    def __init__(self,db):
        self.db=db
        self.classes={}
        self.balances={}
        self.references=set()

    def check(self,record):
        kind,data=record['kind'],record['data']
        uid=record['card_id']
        card=data.get('card',{}) if uid else {}
        cls=card.get('stock_class')
        if kind in SETTLEMENTS:
            owner=data['consignor_ref']
            amount=data['amount_cents']
            if owner not in self.balances or type(amount) is not int or amount<=0:
                return False
            balance=self.balances[owner]
            available=balance if kind=='consignment.payout' else -balance
            delta=-amount if kind=='consignment.payout' else amount
            ref=_reference_key(data['reference'])
            if (record['actor_role'] not in ('owner','manager') or not ref or ref in self.references or
                    data['reference_key']!=ref or amount>available or data['balance_before_cents']!=balance or
                    data['balance_after_cents']!=balance+delta):
                return False
            method=data.get('tender_method')
            if method not in (None,'bank','cash') or (method=='cash')!=('shift_id' in data) or ('shift_id' in data)!=('till_name' in data):
                return False
            self.references.add(ref)
            self.balances[owner]+=delta
            return True
        if not uid:
            return True
        if kind in ('classify_stock','return_consignment'):
            previous=ledger._previous_unit_event(self.db,record)
            if (not previous or previous['data']['card']['status']!='in_stock'
                    or previous['data']['card']['location']!=card['location']
                    or previous['data']['card']['price_cents']!=card['price_cents']
                    or checkout.stock_revision(self.db,uid,before_event=record['id'])!=data.get('expected_stock_event')):
                return False
            if kind=='classify_stock' and self.db.execute(
                    f"SELECT 1 FROM events WHERE card_id=? AND id<? AND (kind='sell' OR (?='consigned' AND {OWNED_INTAKE})) LIMIT 1",
                    (uid,record['id'],cls)).fetchone():
                return False
        if kind in ('receive','classify_stock','package.created'):
            contract=data.get('consignment')
            if kind=='package.created' and cls=='consigned':
                return False
            if kind=='classify_stock' and (not cls or uid in self.classes or record['actor_role'] not in ('owner','manager')
                    or not data.get('reason') or card['status']!='in_stock'):
                return False
            if cls not in (*STOCK_CLASSES,None):
                return False
            if cls=='consigned':
                if not isinstance(contract,dict):
                    return False
                captured = {key:contract[key] for key in CONTRACT_FIELDS if key in contract}
                _,expected=intake_terms(dict(captured,stock_class=cls),card['cost_cents'],kind=card['kind'])
                if expected!=contract or card['cost_cents']!=0:
                    return False
                self.balances.setdefault(contract['consignor_ref'],0)
            elif contract is not None:
                return False
            if cls:
                self.classes[uid]=(cls,contract)
            return True

        original,contract=self.classes.get(uid,(None,None))
        if cls!=original or (kind=='return_consignment' and not contract):
            return False
        if not contract:
            return 'consignment' not in data
        if kind in ('sell','return_sale'):
            posting=split(contract,data['amount_cents'])
            if kind=='return_sale':
                posting=reverse(posting)
            if posting!=data.get('consignment'):
                return False
            self.balances[contract['consignor_ref']]+=posting['owner_due_cents']
        elif kind in ('return_consignment','writeoff'):
            if data.get('consignment')!=contract:
                return False
            if kind=='return_consignment' and (card['status']!='returned_to_owner'
                    or record['actor_role'] not in ('owner','manager') or not data.get('reason') or not data.get('reference')):
                return False
        elif 'consignment' in data:
            return False
        return True


def export(db,consignor_ref=None):
    """Export every movement in the selected owner's permanent statement."""
    import csv
    import io
    import accounting
    owner=owner_ref(consignor_ref) if consignor_ref is not None else None
    output=io.StringIO(newline='')
    fields=('event_id','kind','created_at','consignor_ref','agreement_ref','card_id','actor_id',
            'actor_name','channel','reference','currency','gross_cents','owner_due_cents',
            'keep_retained_cents','paid_cents','repaid_cents','balance_delta_cents','balance_after_cents',
            'tender_method','shift_id','till_name')
    writer=csv.DictWriter(output,fieldnames=fields)
    writer.writeheader()
    where=f"WHERE kind IN {MOVEMENTS} AND {OWNER_SQL} IS NOT NULL"
    args=[]
    if owner:
        where+=f' AND {OWNER_SQL}=?'
        args=[owner]
    balances={}
    for row in db.execute('SELECT id,kind,created_at,actor_id,actor_name,card_id,data FROM events '+where+' ORDER BY id',args):
        data=json.loads(row['data'])
        terms=data.get('consignment',{})
        ref=terms.get('consignor_ref',data.get('consignor_ref'))
        due,keep,paid,repaid=_financial_delta(row['kind'],data)
        delta=due-paid+repaid
        balances[ref]=balances.get(ref,0)+delta
        item=dict(event_id=row['id'],kind=row['kind'],created_at=row['created_at'],consignor_ref=ref,
                  agreement_ref=terms.get('agreement_ref',''),card_id=row['card_id'],actor_id=row['actor_id'],
                  actor_name=row['actor_name'],channel=data.get('channel',''),currency='EUR',
                  reference=data.get('reference',terms.get('agreement_ref','')),gross_cents=terms.get('gross_cents',0),
                  owner_due_cents=due,keep_retained_cents=keep,paid_cents=paid,repaid_cents=repaid,
                  balance_delta_cents=delta,balance_after_cents=balances[ref],tender_method=data.get('tender_method',''),
                  shift_id=data.get('shift_id',''),till_name=data.get('till_name',''))
        writer.writerow({k:accounting.csv_cell(v) for k,v in item.items()})
    return output.getvalue().encode('utf-8-sig')
