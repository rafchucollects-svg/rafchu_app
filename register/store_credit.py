"""Counter trade-ins settled with bearer store credit. All balances derive from the stock journal."""
import csv
import hashlib
import io
import json
import re

import ledger
import receiving
import shifts


METHOD = "store_credit"
SUPPLIER = "Counter trade-in"
KINDS = "'credit.issue','credit.replace','credit.redeem','credit.restore'"
CAPABILITY = re.compile(r"KC1-[0-9A-F]{48}")


def init_db(db):
    db.executescript(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS store_credit_issue ON events(json_extract(data,'$.credit_id'))
          WHERE kind='credit.issue';
        CREATE UNIQUE INDEX IF NOT EXISTS store_credit_trade_lot ON events(json_extract(data,'$.lot_id'))
          WHERE kind='credit.issue';
        CREATE UNIQUE INDEX IF NOT EXISTS store_credit_trade_ref ON events(json_extract(data,'$.reference_key'))
          WHERE kind='credit.issue';
        CREATE UNIQUE INDEX IF NOT EXISTS store_credit_keys ON events(json_extract(data,'$.commitment'))
          WHERE kind IN ('credit.issue','credit.replace');
        CREATE INDEX IF NOT EXISTS store_credit_history ON events(json_extract(data,'$.credit_id'),id)
          WHERE kind IN ({KINDS});
        CREATE UNIQUE INDEX IF NOT EXISTS store_credit_baskets ON events(json_extract(data,'$.reference'))
          WHERE kind='credit.redeem';
        CREATE UNIQUE INDEX IF NOT EXISTS store_credit_refunds ON events(json_extract(data,'$.sale_event_id'))
          WHERE kind='credit.restore';
    """)


def _manager(actor):
    if actor["role"] not in ("owner","manager"):
        raise ledger.LedgerError("A manager must review the store-credit ledger.",403)


def _credit_id(value):
    if not isinstance(value,str) or not re.fullmatch(r"VC-[0-9A-F]{16}",value.strip().upper()):
        raise ledger.LedgerError("Choose a valid store-credit account.")
    return value.strip().upper()


def _commitment(db, payload):
    value=ledger._text(payload,"commitment",required=True,limit=64)
    if not re.fullmatch("[0-9a-f]{64}",value):
        raise ledger.LedgerError("Generate a fresh voucher code.")
    used=db.execute("""SELECT id FROM events WHERE kind IN ('credit.issue','credit.replace')
                    AND json_extract(data,'$.commitment')=?""",(value,)).fetchone()
    if used:
        raise ledger.LedgerError("Generate a fresh voucher code.",409)
    return value


def _account(db, credit_id):
    rows=db.execute(f"""SELECT id,kind,created_at,actor_name,actor_id,data FROM events
                    WHERE kind IN ({KINDS}) AND json_extract(data,'$.credit_id')=? ORDER BY id""",(_credit_id(credit_id),))
    info=None
    for row in rows:
        data=json.loads(row["data"])
        if row["kind"]=="credit.issue":
            info={"id":data["credit_id"],"reference":data["reference"],"lot_id":data["lot_id"],
                  "issue_event_id":row["id"],"created_at":row["created_at"],"issued_by":row["actor_name"],
                  "issued_cents":data["delta_cents"],"currency":"EUR","balance_cents":0}
        if info is None:
            raise ledger.LedgerError("The credit history has no issuing trade-in.",409)
        info["balance_cents"]+=data["delta_cents"]
        info["revision"]=row["id"]
        if "commitment" in data:
            info["commitment"]=data["commitment"]
    if not info:
        raise ledger.LedgerError("Store-credit account not found.",404)
    return info


def _public(account):
    return {key:value for key,value in account.items() if key!="commitment"}


def receive_trade_in(db,actor,payload,at,*,approved_quotes=None,proportional=False):
    _manager(actor)
    lot=payload.get("lot")
    if not isinstance(lot,dict) or payload.get("confirm") is not True:
        raise ledger.LedgerError("Confirm the agreed inventory cost will be issued as store credit.")
    lines=lot.get('lines')
    if isinstance(lines,list) and any(isinstance(line,dict) and (line.get('stock_class')=='consigned'
            or any(line.get(k) not in (None,'') for k in ('consignor_ref','agreement_ref','owner_bps','appraised_market_cents'))) for line in lines):
        raise ledger.LedgerError("The shop can issue trade-in credit only for goods it acquires.")
    cost=ledger._money(lot,"total_cost_cents",minimum=1)
    reference=ledger._text(lot,"reference",required=True,limit=128)
    reference_key=receiving._key(reference)
    used=db.execute("SELECT id FROM events WHERE kind='credit.issue' AND json_extract(data,'$.reference_key')=?",
                    (reference_key,)).fetchone()
    if used:
        raise ledger.LedgerError("This counter trade-in reference already has a voucher.",409)
    key=_commitment(db,payload)
    result=receiving.receive_lot(db,actor,dict(lot,supplier=SUPPLIER),at,approved_quotes=approved_quotes,proportional=proportional)
    stock=result["lot"]
    credit_id=ledger._id("VC")
    number=ledger._record(db,actor,"credit.issue",{
        "credit_id":credit_id,"reference":reference,"reference_key":reference_key,"currency":"EUR",
        "delta_cents":cost,"commitment":key,"lot_id":stock["lot_id"],"lot_event_id":stock["event_id"],
    },at)
    return dict(result,credit=_public(_account(db,credit_id)),event_id=number)


def replace_credit(db,actor,payload,at):
    _manager(actor)
    account=_account(db,payload.get("credit_id"))
    if type(payload.get("revision")) is not int or payload["revision"]!=account["revision"]:
        raise ledger.LedgerError("The voucher changed. Review its current balance and history.",409)
    if payload.get("invalidate_previous") is not True:
        raise ledger.LedgerError("Confirm the previous printed voucher will stop working.")
    reason=ledger._text(payload,"reason",required=True,limit=500)
    key=_commitment(db,payload)
    number=ledger._record(db,actor,"credit.replace",{
        "credit_id":account["id"],"reference":account["reference"],"delta_cents":0,
        "currency":"EUR","commitment":key,"reason":reason,
    },at)
    return {"event_id":number,"credit":_public(_account(db,account["id"]))}


def _presented(db,payload):
    code=payload.get("voucher_code","")
    if not isinstance(code,str) or not CAPABILITY.fullmatch(code.strip().upper()):
        raise ledger.LedgerError("Scan or enter the complete voucher code.")
    key=hashlib.sha256(code.strip().upper().encode("ascii")).hexdigest()
    record=db.execute("""SELECT json_extract(data,'$.credit_id') FROM events
                      WHERE kind IN ('credit.issue','credit.replace') AND json_extract(data,'$.commitment')=?""",(key,)).fetchone()
    if record:
        account=_account(db,record[0])
        if account["commitment"]==key:
            return account
    raise ledger.LedgerError("The voucher code is unknown or has been replaced.",404)


def balance(db,actor,payload):
    with shifts._snapshot(db):
        account=_presented(db,payload)
        return {k:account[k] for k in ("id","reference","currency","balance_cents")}


def print_code(db,actor,payload):
    from vendor.qrencoder import QRCode, QR8bitByte, QRErrorCorrectLevel
    _manager(actor)
    # Voucher matrices are never cached. Only a current bearer can ask for a printable image.
    current=balance(db,actor,payload)
    qr=QRCode(None,QRErrorCorrectLevel.M)
    qr.addData(QR8bitByte(payload["voucher_code"].strip().upper()))
    qr.make()
    return dict(current,modules=["".join("1" if cell else "0" for cell in row) for row in qr.modules])


def checkout_status(db,actor,payload):
    key=ledger._text(payload,"key",required=True,limit=255)
    row=db.execute("SELECT response FROM commands WHERE actor_id=? AND key=?",(actor["id"],key)).fetchone()
    if row:
        receipt=json.loads(row[0]).get("receipt")
        if isinstance(receipt,dict) and "tenders" in receipt and "items" in receipt:
            return {"committed":True,"receipt":receipt}
        raise ledger.LedgerError("This request key belongs to another action.",409)
    return {"committed":False}


def redemption(db,payload,tenders):
    amounts={row["method"]:row["amount_cents"] for row in tenders}
    if METHOD not in amounts:
        if "voucher_code" in payload:
            raise ledger.LedgerError("Choose store credit to use a voucher.")
        return None
    if len(amounts)>2:
        raise ledger.LedgerError("Use one voucher and at most one other payment method.")
    account=_presented(db,payload)
    if amounts[METHOD]>account["balance_cents"]:
        raise ledger.LedgerError("The voucher balance is below the chosen credit amount.",409)
    return account


def allocations(amounts,credit):
    """Proportional integer cents, largest remainders first, with original scan order breaking ties."""
    total=sum(amounts)
    shares=[divmod(amount*credit,total) for amount in amounts]
    results=[whole for whole,_ in shares]
    remainder=credit-sum(results)
    for i in sorted(range(len(results)),key=lambda index:-shares[index][1])[:remainder]:
        results[i]+=1
    return results


def redeem(db,actor,account,header,receipt_id,amounts,at):
    tenders={row["method"]:row["amount_cents"] for row in header["tenders"]}
    credit=tenders.pop(METHOD)
    shares=allocations(amounts,credit)
    ledger._record(db,actor,"credit.redeem",{
        "credit_id":account["id"],"reference":header["reference"],"currency":"EUR","delta_cents":-credit,
        "receipt_event_id":receipt_id,"other_method":next(iter(tenders),None),
        "lines":[{"sale_event_id":sale,"amount_cents":amount,"credit_cents":share}
                 for sale,amount,share in zip(header["sale_events"],amounts,shares)],
    },at)


def _return_allocation(db,sale_id):
    """Recover the original tender shares when verifying a historical refund."""
    row=db.execute("SELECT data FROM events WHERE id=? AND kind='sell'",(sale_id,)).fetchone()
    if not row:
        return None
    sale=json.loads(row[0])
    prefix,separator,index=sale["reference"].rpartition("#")
    if sale["channel"]!="store" or not separator or not re.fullmatch(r"[0-9]{2,3}",index):
        return None
    redev=db.execute("""SELECT id,data FROM events WHERE kind='credit.redeem'
                     AND json_extract(data,'$.reference')=?""",(prefix,)).fetchone()
    if not redev:
        return None
    used=json.loads(redev["data"])
    position=int(index)-1
    if position<0 or position>=len(used["lines"]) or used["lines"][position]["sale_event_id"]!=sale_id:
        return None
    line=used["lines"][position]
    tenders=[]
    if line["credit_cents"]:
        tenders.append({"method":METHOD,"amount_cents":line["credit_cents"]})
    if line["amount_cents"]-line["credit_cents"]:
        tenders.append({"method":used["other_method"],"amount_cents":line["amount_cents"]-line["credit_cents"]})
    return {"credit_id":used["credit_id"],"credit_redemption_event_id":redev["id"],"refund_tenders":tenders}


def list_credits(db,actor,query="",before=None):
    _manager(actor)
    term=ledger._text({"query":query},"query",limit=128)
    params=[]
    filters=""
    if term:
        filters=" AND (instr(lower(json_extract(data,'$.reference')),lower(?))>0 OR instr(json_extract(data,'$.credit_id'),upper(?))>0)"
        params.extend((term,term))
    if before not in (None,""):
        if not re.fullmatch(r"[1-9][0-9]{0,17}",str(before)):
            raise ledger.LedgerError("Use a valid credit ledger cursor.")
        filters+=" AND id<?"
        params.append(int(before))
    with shifts._snapshot(db):
        rows=db.execute("SELECT id,json_extract(data,'$.credit_id') FROM events WHERE kind='credit.issue'"+filters+
                        " ORDER BY id DESC LIMIT 26",params).fetchall()
        # Lifetime totals can exceed SQLite's signed 64-bit SUM. Keep integer EUR amounts exact.
        totals={"issued_cents":0,"spent_cents":0,"restored_cents":0}
        for kind,delta in db.execute(f"SELECT kind,json_extract(data,'$.delta_cents') FROM events WHERE kind IN ({KINDS})"):
            if kind=="credit.issue":
                totals["issued_cents"]+=delta
            elif kind=="credit.redeem":
                totals["spent_cents"]-=delta
            elif kind=="credit.restore":
                totals["restored_cents"]+=delta
        totals["outstanding_cents"]=totals["issued_cents"]-totals["spent_cents"]+totals["restored_cents"]
        return {"credits":[_public(_account(db,row[1])) for row in rows[:25]],
                "before":rows[24][0] if len(rows)>25 else None,"currency":"EUR","totals":totals}


def _history(row):
    data=json.loads(row["data"])
    return {"event_id":row["id"],"kind":row["kind"],"created_at":row["created_at"],"actor_id":row["actor_id"],
            "actor_name":row["actor_name"],**{k:data[k] for k in (
                "credit_id","currency","delta_cents","reference","lot_id","lot_event_id","receipt_event_id",
                "refund_event_id","sale_event_id","redemption_event_id","reason") if k in data}}


def get_credit(db,actor,credit_id):
    _manager(actor)
    with shifts._snapshot(db):
        info=_public(_account(db,credit_id))
        rows=db.execute(f"""SELECT * FROM events WHERE kind IN ({KINDS})
            AND json_extract(data,'$.credit_id')=? ORDER BY id DESC LIMIT 100""",(info["id"],))
        info["history"]=[_history(r) for r in rows]
        return info


def export(db,actor):
    _manager(actor)
    with shifts._snapshot(db):
        columns=("credit_id","issue_reference","lot_id","event_id","created_at","kind","currency","delta_cents",
                 "balance_cents","actor_id","actor_name","reference","lot_event_id","receipt_event_id","sale_event_id",
                 "refund_event_id","redemption_event_id","reason")
        stream=io.StringIO(newline="")
        writer=csv.DictWriter(stream,fieldnames=columns)
        writer.writeheader()
        accounts={}
        for row in db.execute(f"SELECT * FROM events WHERE kind IN ({KINDS}) ORDER BY id"):
            item=_history(row)
            cid=item["credit_id"]
            if row["kind"]=="credit.issue":
                accounts[cid]={"issue_reference":item["reference"],"lot_id":item["lot_id"],"balance_cents":0}
            accounts[cid]["balance_cents"]+=item["delta_cents"]
            item.update(accounts[cid])
            for key,value in item.items():
                if isinstance(value,str) and value.lstrip()[:1] in ("=","-","+","@"):
                    item[key]="'"+value
            writer.writerow(item)
        return stream.getvalue().encode("utf-8-sig")


def verify(db):
    """Rebuild liabilities and check that their inventory receipt, sale and refund counterparts agree."""
    commitments, trades, redeemed, restored=set(),set(),set(),set()
    balances={}

    def linked(number,kind,current):
        row=db.execute("SELECT * FROM events WHERE id=? AND kind=?",(number,kind)).fetchone()
        if not row or row["id"]>=current["id"] or any(row[k]!=current[k] for k in ("actor_id","created_at")):
            raise ValueError
        return json.loads(row["data"])

    number=0
    try:
        for event in db.execute(f"SELECT * FROM events WHERE kind IN ({KINDS}) ORDER BY id"):
            number=event["id"]
            data=json.loads(event["data"])
            cid,delta=_credit_id(data["credit_id"]),data["delta_cents"]
            kind=event["kind"]
            if data["currency"]!="EUR" or type(delta) is not int:
                raise ValueError
            if kind in ("credit.issue","credit.replace"):
                code=data["commitment"]
                if event["actor_role"] not in ("owner","manager") or not re.fullmatch("[0-9a-f]{64}",code) or code in commitments:
                    raise ValueError
                commitments.add(code)
            if kind=="credit.issue":
                lot=linked(data["lot_event_id"],"receive_lot",event)
                if (cid in balances or data["lot_id"] in trades or delta<=0 or delta!=lot["total_cost_cents"]
                        or lot["supplier"]!=SUPPLIER or lot["lot_id"]!=data["lot_id"] or lot["reference"]!=data["reference"]):
                    raise ValueError
                balances[cid]=0
                trades.add(data["lot_id"])
            elif kind=="credit.replace":
                if delta!=0 or not data["reason"].strip():
                    raise ValueError
            elif kind=="credit.redeem":
                receipt=linked(data["receipt_event_id"],"checkout.receipt",event)
                amounts={t["method"]:t["amount_cents"] for t in receipt["tenders"]}
                credit=amounts.pop(METHOD)
                sale_ids=[line["sale_event_id"] for line in data["lines"]]
                values=[linked(sid,"sell",event)["amount_cents"] for sid in sale_ids]
                if (credit<=0 or delta!=-credit or len(amounts)>1 or data["other_method"]!=next(iter(amounts),None)
                        or data["reference"]!=receipt["reference"] or receipt["sale_events"]!=sale_ids
                        or values!=[line["amount_cents"] for line in data["lines"]]
                        or allocations(values,credit)!=[line["credit_cents"] for line in data["lines"]]
                        or data["receipt_event_id"] in redeemed):
                    raise ValueError
                redeemed.add(data["receipt_event_id"])
            else:
                refund=linked(data["refund_event_id"],"return_sale",event)
                share=_return_allocation(db,data["sale_event_id"])
                credit=next(t["amount_cents"] for t in share["refund_tenders"] if t["method"]==METHOD)
                if (delta!=credit or credit<=0 or share["credit_id"]!=cid or refund["credit_id"]!=cid
                        or refund["refund_tenders"]!=share["refund_tenders"] or refund["sale_event_id"]!=data["sale_event_id"]
                        or share["credit_redemption_event_id"]!=data["redemption_event_id"]
                        or data["refund_event_id"] in restored):
                    raise ValueError
                restored.add(data["refund_event_id"])
            balances[cid]+=delta
            if balances[cid]<0:
                raise ValueError
        payments={r[0] for r in db.execute("""SELECT DISTINCT e.id FROM events e,json_each(e.data,'$.tenders') t
            WHERE e.kind='checkout.receipt' AND json_extract(t.value,'$.method')='store_credit'""")}
        refunds=set()
        for refund in db.execute("SELECT id,data FROM events WHERE kind='return_sale'"):
            number=refund["id"]
            data=json.loads(refund["data"])
            origin=_return_allocation(db,data["sale_event_id"])
            if not origin:
                if data.get("refund_tenders") or data.get("credit_id"):
                    raise ValueError
                continue
            if any(data.get(key)!=value for key,value in origin.items()):
                raise ValueError
            if any(t["method"]==METHOD for t in origin["refund_tenders"]):
                refunds.add(number)
        if payments!=redeemed or refunds!=restored:
            return "A store-credit sale or return differs from its liability posting."
    except (ValueError,TypeError,KeyError,IndexError,StopIteration,ZeroDivisionError,ledger.LedgerError):
        return f"Store-credit history differs from its inventory or payment counterpart at event {number}."
    return None
