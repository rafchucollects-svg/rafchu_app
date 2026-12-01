"""Named physical tills, independently counted shifts and permanent cash movements."""
import csv
import io
import json
import re
import unicodedata
from contextlib import contextmanager

import ledger
from fulfillment import LOCAL_CHANNELS


METHODS = ("cash", "card", "bank", "other")
ACTIVITY_KINDS = "'checkout.receipt','sell','return_sale','till.cash_movement','consignment.payout','consignment.repayment'"
SHIFTS = """
    SELECT o.id AS opened_id,o.created_at AS opened_at,o.data AS opening,
           o.actor_name AS cashier,o.actor_id AS cashier_id,c.id AS closed_id,
           c.data AS closing,c.actor_name AS closed_by,c.actor_id AS closed_by_id,c.created_at AS closed_at
    FROM events o LEFT JOIN events c ON c.kind='till.close'
      AND json_extract(c.data,'$.shift_id')=json_extract(o.data,'$.shift_id')
    WHERE o.kind='till.open'
"""


def init_db(db):
    db.executescript(f"""
        CREATE UNIQUE INDEX IF NOT EXISTS till_shift_open ON events(json_extract(data,'$.shift_id')) WHERE kind='till.open';
        CREATE UNIQUE INDEX IF NOT EXISTS till_shift_close ON events(json_extract(data,'$.shift_id')) WHERE kind='till.close';
        CREATE INDEX IF NOT EXISTS till_shift_opener ON events(actor_id) WHERE kind='till.open';
        CREATE INDEX IF NOT EXISTS till_shift_counter ON events(json_extract(data,'$.till_key')) WHERE kind='till.open';
        CREATE INDEX IF NOT EXISTS till_shift_browse ON events(id) WHERE kind='till.open';
        CREATE INDEX IF NOT EXISTS till_drawer_entries ON events(json_extract(data,'$.shift_id'),id)
          WHERE kind IN ({ACTIVITY_KINDS}) AND json_extract(data,'$.shift_id') IS NOT NULL;
    """)


@contextmanager
def _snapshot(db):
    owned = not db.in_transaction
    if owned:
        db.execute("BEGIN")
    try:
        yield
    finally:
        if owned:
            db.rollback()


def _shift_id(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"SH-[0-9A-F]{16}", raw.strip().upper()):
        raise ledger.LedgerError("Choose a valid till shift.")
    return raw.strip().upper()


def _summary(row):
    opened = json.loads(row["opening"])
    return {"id":opened["shift_id"], "till_name":opened["till_name"], "cashier_id":row["cashier_id"],
            "shared":opened.get("shared",False),
            "cashier":row["cashier"], "opened_at":row["opened_at"], "closed_at":row["closed_at"],
            "opening_event_id":row["opened_id"], "closing_event_id":row["closed_id"],
            "closed_by":row["closed_by"], "closed_by_id":row["closed_by_id"],
            "status":"closed" if row["closed_id"] is not None else "open"}


def _get(db, shift_id):
    row = db.execute(SHIFTS + " AND json_extract(o.data,'$.shift_id')=?", (_shift_id(shift_id),)).fetchone()
    if not row:
        raise ledger.LedgerError("Till shift not found.",404)
    return row


def _allowed(actor, row):
    if actor["id"] != row["cashier_id"] and actor["role"] not in ("owner","manager"):
        raise ledger.LedgerError("This drawer belongs to a different cashier.",403)


def _own(db, actor):
    row = db.execute(SHIFTS + " AND c.id IS NULL AND o.actor_id=?", (actor["id"],)).fetchone()
    return _summary(row) if row else None


def workspace(db, actor):
    # The till picker only needs the current assignment and visible open till names.
    rows = db.execute(SHIFTS + " AND c.id IS NULL ORDER BY o.id").fetchall()
    visible = [_summary(row) for row in rows
               if actor["id"] == row["cashier_id"] or actor["role"] in ("owner","manager")]
    shared = [_summary(row) for row in rows if json.loads(row["opening"]).get("shared") is True]
    return {"mine":next((s for s in visible if s["cashier_id"] == actor["id"]),None), "open":visible,
            "shared":shared,"physical_channels":LOCAL_CHANNELS}


def open_shift(db, actor, payload, at):
    label = " ".join(ledger._text(payload,"till_name",required=True,limit=80).split())
    key = unicodedata.normalize("NFKC",label).casefold()
    opening_float = ledger._money(payload,"opening_float_cents") if "opening_float_cents" in payload else 0
    shared = payload.get("shared", False)
    if type(shared) is not bool:
        raise ledger.LedgerError("Choose whether other cashiers can use this drawer.")
    existing = db.execute(SHIFTS + """ AND c.id IS NULL AND
                          (o.actor_id=? OR json_extract(o.data,'$.till_key')=?) LIMIT 1""",(actor["id"],key)).fetchone()
    if existing:
        raise ledger.LedgerError("The till or cashier already has an open shift.",409)
    shift_id = ledger._id("SH")
    number = ledger._record(db,actor,"till.open",{
        "shift_id":shift_id,"till_key":key,"till_name":label,"currency":"EUR","opening_float_cents":opening_float,
        **({"shared":True} if shared else {}),
    },at)
    return {"shift":get_shift(db,actor,shift_id),"event_id":number}


def _assignment(db, actor, payload, *, settlement=False):
    """Validate the drawer captured by the cashier while the posting holds the writer lock."""
    supplied = payload.get("shift_id")
    chosen = None if supplied in (None,"") else _shift_id(supplied)
    current = _own(db,actor)
    if chosen and (current is None or settlement and chosen!=current["id"]):
        row = _get(db,chosen)
        if row["closed_id"] is not None:
            raise ledger.LedgerError("This till shift has closed. Choose an open drawer.",409)
        selected = _summary(row)
        if not selected["shared"] and not (settlement and actor["role"] in ("owner","manager")):
            raise ledger.LedgerError("Select your own drawer or an open shared drawer.",403)
        return selected
    if "shift_id" in payload and chosen != (current["id"] if current else None):
        raise ledger.LedgerError("The cashier's active shift changed. Review the till before posting.",409)
    return current


def basket_context(db, actor, payload, *, cash=False, settlement=False):
    current = _assignment(db,actor,payload,settlement=settlement)
    if cash and not current:
        raise ledger.LedgerError("Open a till shift or choose an open drawer before recording cash.",409)
    return {"shift_id":current["id"],"till_name":current["till_name"]} if current else {}


def payment_context(db, actor, payload, channel):
    if actor["role"] == "system":
        return {}
    method = ledger._text(payload,"tender_method",limit=20)
    if channel.strip().casefold() not in LOCAL_CHANNELS:
        if method=="cash":
            raise ledger.LedgerError("Choose a physical sale channel to record a cash payment.")
        if method and method not in METHODS:
            raise ledger.LedgerError("Choose a payment method shown on the order or leave it unrecorded.")
        return {"tender_method":method} if method else {}
    if method not in METHODS:
        raise ledger.LedgerError("Choose the physical payment method for the till.")
    return {"tender_method":method,**basket_context(db,actor,payload,cash=method=="cash")}


def _open_for_action(db,actor,raw):
    row = _get(db,raw)
    _allowed(actor,row)
    if row["closed_id"] is not None:
        raise ledger.LedgerError("This till shift is already closed.",409)
    return row


def cash_movement(db,actor,payload,at):
    row = _open_for_action(db,actor,payload.get("shift_id"))
    shift = _summary(row)
    direction = ledger._text(payload,"direction",required=True)
    if direction not in ("in","out"):
        raise ledger.LedgerError("Choose cash paid in or cash paid out.")
    amount = ledger._money(payload,"amount_cents",minimum=1)
    reason = ledger._text(payload,"reason",required=True,limit=500)
    number = ledger._record(db,actor,"till.cash_movement",{
        "shift_id":shift["id"],"till_name":shift["till_name"],"direction":direction,
        "amount_cents":amount,"reason":reason,"currency":"EUR",
    },at)
    return {"event_id":number,"shift":get_shift(db,actor,shift["id"])}


def purchase_outflow(db,actor,payload,amount,reference,at,*,trade=False):
    drawer=basket_context(db,actor,payload,cash=True)
    event=ledger._record(db,actor,"till.cash_movement",dict(drawer,amount_cents=amount,direction="out",
                         reason=("Inventory trade " if trade else "Card buyout ")+reference,purchase_reference=reference,currency="EUR"),at)
    return drawer["shift_id"],event


def _activity_query():
    return (f" FROM events WHERE kind IN ({ACTIVITY_KINDS})"
            " AND json_extract(data,'$.shift_id') IS NOT NULL AND json_extract(data,'$.shift_id')=?")


def _summary_fields():
    return {"sales_cents":0,"refunds_cents":0,"cash_in_cents":0,"cash_out_cents":0}


def _entries(db, shift_id):
    rows = db.execute("SELECT *" + _activity_query() + " ORDER BY id", (shift_id,))
    for event in rows:
        data = json.loads(event["data"])
        kind = event["kind"]
        if kind == "checkout.receipt":
            method_amounts = [(t["method"],t["amount_cents"]) for t in data["tenders"]]
            movement = "sale"
        elif kind in ("sell","return_sale"):
            if "refund_tenders" in data:
                method_amounts = [(t["method"],t["amount_cents"]) for t in data["refund_tenders"]]
            else:
                method_amounts = [(data["tender_method"],data["amount_cents"])]
            movement = "sale" if kind == "sell" else "refund"
        elif kind.startswith("consignment."):
            method_amounts = [("cash",data["amount_cents"])]
            movement = "cash_out" if kind=="consignment.payout" else "cash_in"
        else:
            method_amounts = [("cash",data["amount_cents"])]
            movement = "cash_" + data["direction"]
        for method,amount in method_amounts:
            yield {"event_id":event["id"],"created_at":event["created_at"],"kind":movement,
                   "reference":data.get("reference",""),"method":method,"amount_cents":amount,
                   "actor_id":event["actor_id"],"actor_name":event["actor_name"],"reason":data.get("reason","")}


def _totals(db,shift):
    sums = _summary_fields()
    by_method = {m:{"sales_cents":0,"refunds_cents":0,"net_cents":0} for m in METHODS}
    by_actor = {}
    for line in _entries(db,shift["id"]):
        actor = by_actor.setdefault(line["actor_id"],dict(_summary_fields(),name=line["actor_name"],id=line["actor_id"]))
        amount = line["amount_cents"]
        if line["kind"] in ("sale","refund"):
            column = "sales_cents" if line["kind"] == "sale" else "refunds_cents"
            method = by_method.setdefault(line["method"],{"sales_cents":0,"refunds_cents":0,"net_cents":0})
            method[column] += amount
            method["net_cents"] += amount if line["kind"] == "sale" else -amount
        else:
            column = line["kind"] + "_cents"
        sums[column] += amount
        actor[column] += amount
    cash = shift["opening_float_cents"] + by_method["cash"]["net_cents"] + sums["cash_in_cents"] - sums["cash_out_cents"]
    return dict(sums,methods=by_method,operators=sorted(by_actor.values(),key=lambda a:a["id"]),
                expected_cash_cents=cash,expected_card_cents=by_method["card"]["net_cents"])


def _activity_revision(db, row):
    shift_id = json.loads(row["opening"])["shift_id"]
    count, last = db.execute("SELECT count(*),max(id)" + _activity_query(),(shift_id,)).fetchone()
    return count, last or row["opened_id"]


def close_shift(db,actor,payload,at):
    _open_for_action(db,actor,payload.get("shift_id"))
    current = get_shift(db,actor,payload["shift_id"])
    revision = payload.get("revision")
    if type(revision) is not int or current["revision"] != revision:
        raise ledger.LedgerError("The drawer activity changed. Reopen the close form and count again.",409)
    observed = ledger._money(payload,"counted_cash_cents")
    card_observed = payload.get("counted_card_cents")
    if card_observed is not None and (type(card_observed) is not int or abs(card_observed) > 999999999999):
        raise ledger.LedgerError("Enter the signed net card total in cents.")
    batch = ledger._text(payload,"terminal_reference",limit=140)
    if card_observed is not None and not batch:
        raise ledger.LedgerError("Enter the batch reference for the terminal total.")
    if card_observed is None and batch:
        raise ledger.LedgerError("Enter the terminal total for this batch reference.")
    reason = ledger._text(payload,"variance_reason",limit=600)
    summary = _totals(db,current)
    cash_diff = observed - summary["expected_cash_cents"]
    card_diff = None if card_observed is None else card_observed-summary["expected_card_cents"]
    if (cash_diff or card_diff) and not reason:
        raise ledger.LedgerError("The counted totals differ from the register. Enter a variance reason.")
    note = {
        "shift_id":current["id"],"till_name":current["till_name"],"currency":"EUR","revision":revision,
        "counted_cash_cents":observed,"cash_variance_cents":cash_diff,"counted_card_cents":card_observed,
        "card_variance_cents":card_diff,"terminal_reference":batch,"variance_reason":reason,
        "expected_cash_cents":summary["expected_cash_cents"],"expected_card_cents":summary["expected_card_cents"],
        "summary_hash":ledger._digest(summary),
    }
    number = ledger._record(db,actor,"till.close",note,at)
    return {"event_id":number,"shift":get_shift(db,actor,current["id"])}


def list_shifts(db,actor,status="open",before=None,query=""):
    conditions,params = [],[]
    if actor["role"] not in ("owner","manager"):
        conditions.append("o.actor_id=?")
        params.append(actor["id"])
    if status in ("open","closed"):
        conditions.append("c.id IS " + ("NULL" if status=="open" else "NOT NULL"))
    elif status != "all":
        raise ledger.LedgerError("Choose open, closed or all shifts.")
    term = ledger._text({"query":query},"query",limit=100)
    if term:
        conditions.append("(instr(lower(json_extract(o.data,'$.till_name')),lower(?))>0 OR instr(lower(o.actor_name),lower(?))>0)")
        params.extend((term,term))
    if before not in (None,""):
        if not re.fullmatch(r"[1-9][0-9]{0,17}",str(before)):
            raise ledger.LedgerError("Use a valid shift cursor.")
        conditions.append("o.id<?")
        params.append(int(before))
    rows=db.execute(SHIFTS + "".join(" AND "+term for term in conditions) + " ORDER BY o.id DESC LIMIT 26",params).fetchall()
    return {"shifts":[_summary(row) for row in rows[:25]],"before":rows[24]["opened_id"] if len(rows)>25 else None}


def get_shift(db,actor,shift_id):
    with _snapshot(db):
        row = _get(db,shift_id)
        _allowed(actor,row)
        result = _summary(row)
        result["opening_float_cents"] = json.loads(row["opening"])["opening_float_cents"]
        result["activity_count"],result["revision"] = _activity_revision(db,row)
        recent = db.execute("SELECT id,created_at,actor_name,kind,data" + _activity_query() +
                            " AND kind IN ('till.cash_movement','consignment.payout','consignment.repayment') ORDER BY id DESC LIMIT 10",(result["id"],))
        result["recent_cash_movements"] = []
        for r in recent:
            data=json.loads(r["data"])
            if r["kind"].startswith("consignment."):
                data=dict(direction="out" if r["kind"]=="consignment.payout" else "in",
                          amount_cents=data["amount_cents"],reason="Consignor payment · "+data["reference"])
            result["recent_cash_movements"].append(dict(data,event_id=r["id"],created_at=r["created_at"],operator=r["actor_name"]))
        if row["closed_id"] is not None:
            closed = json.loads(row["closing"])
            totals = _totals(db,result)
            if not _matches_close(result,closed,totals):
                raise ledger.LedgerError("The shift close differs from recorded payments and movements.",409)
            result.update(totals=totals,count=closed)
        return result


def _matches_close(shift,closed,totals):
    cash,card=closed.get("counted_cash_cents"),closed.get("counted_card_cents")
    if type(cash) is not int or not 0<=cash<=999999999999:
        return False
    if card is not None and (type(card) is not int or abs(card)>999999999999):
        return False
    cash_diff=cash-totals["expected_cash_cents"]
    card_diff=None if card is None else card-totals["expected_card_cents"]
    return (closed.get("currency")=="EUR" and closed.get("summary_hash")==ledger._digest(totals)
            and shift["revision"]==closed.get("revision") and closed.get("expected_cash_cents")==totals["expected_cash_cents"]
            and closed.get("expected_card_cents")==totals["expected_card_cents"] and closed.get("cash_variance_cents")==cash_diff
            and closed.get("card_variance_cents")==card_diff and bool(closed.get("terminal_reference"))==(card is not None)
            and (not cash_diff and not card_diff or bool(closed.get("variance_reason"))))


def verify(db):
    """Check chronological exclusive assignments, who used them and signed close summaries."""
    active,seen,counters,operators={},{},set(),set()
    closed=[]
    current=0
    try:
        rows=db.execute(f"""SELECT id,actor_id,actor_role,kind,data FROM events WHERE kind IN ('till.open','till.close')
            OR (kind IN ({ACTIVITY_KINDS}) AND json_extract(data,'$.shift_id') IS NOT NULL) ORDER BY id""")
        for row in rows:
            current,kind=row["id"],row["kind"]
            data=json.loads(row["data"])
            sid=_shift_id(data["shift_id"])
            actor=row["actor_id"]
            manager=row["actor_role"] in ("manager","owner")
            if kind=="till.open":
                name=data["till_name"]
                key=unicodedata.normalize("NFKC"," ".join(name.split())).casefold()
                if (not key or key!=data["till_key"] or sid in seen or key in counters or actor in operators
                        or data["currency"]!="EUR" or row["actor_role"] not in ("owner","manager","staff")):
                    raise ValueError
                ledger._money(data,"opening_float_cents")
                seen[sid]=current
                if type(data.get("shared",False)) is not bool:
                    raise ValueError
                active[sid]=(name,key,actor,data.get("shared",False))
                counters.add(key);operators.add(actor)
                continue
            name,key,cashier,shared=active[sid]
            admin_entry = manager and kind in ("till.close","till.cash_movement","return_sale","consignment.payout","consignment.repayment")
            shared_entry = shared and actor not in operators and row["actor_role"] in ("staff","manager","owner") and (
                kind in ("sell","checkout.receipt") or kind=="till.cash_movement" and data.get("purchase_reference"))
            if data["till_name"]!=name or actor!=cashier and not (admin_entry or shared_entry):
                raise ValueError
            if kind=="till.close":
                if data["revision"]!=seen[sid]:
                    raise ValueError
                closed.append((sid,current))
                del active[sid]
                counters.remove(key);operators.remove(cashier)
            else:
                seen[sid]=current
                if kind=="till.cash_movement":
                    ledger._money(data,"amount_cents",minimum=1)
                    if data["direction"] not in ("in","out") or not data["reason"].strip() or data["currency"]!="EUR":
                        raise ValueError
                elif kind in ("sell","return_sale"):
                    methods=[t["method"] for t in data["refund_tenders"]] if "refund_tenders" in data else [data["tender_method"]]
                    if data["channel"].strip().casefold() not in LOCAL_CHANNELS or not methods or any(m not in METHODS+("store_credit",) for m in methods):
                        raise ValueError
        verifier={"id":"audit","role":"owner"}
        for sid,current in closed:
            get_shift(db,verifier,sid)
    except (ledger.LedgerError,AttributeError,KeyError,TypeError,ValueError,IndexError):
        return f"Till shift history or counted totals differ from their postings at event {current}."
    return None


def export(db, actor, shift_id):
    with _snapshot(db):
        shift = get_shift(db,actor,shift_id)
        if shift["status"] != "closed":
            raise ledger.LedgerError("Close the shift before exporting its counted statement.",409)
        stream = io.StringIO(newline="")
        keys = ("shift_id","till_name","currency","event_id","created_at","kind","reference","method","amount_cents",
                "actor_id","actor_name","reason")
        writer = csv.DictWriter(stream,fieldnames=keys)
        writer.writeheader()
        def write(row):
            for key,val in row.items():
                if isinstance(val,str) and val.lstrip()[:1] in ("=","+","-","@"):
                    row[key]="'"+val
            writer.writerow(row)
        context = {"shift_id":shift["id"],"till_name":shift["till_name"],"currency":"EUR"}
        write(dict(context,kind="opening_float",method="cash",amount_cents=shift["opening_float_cents"],
                   event_id=shift["opening_event_id"],created_at=shift["opened_at"],
                   actor_name=shift["cashier"],actor_id=shift["cashier_id"]))
        for item in _entries(db,shift["id"]):
            write(dict(context,**item))
        for name,method,amount,reference in (
            ("expected_cash","cash",shift["totals"]["expected_cash_cents"],""),
            ("expected_card","card",shift["totals"]["expected_card_cents"],""),
            ("counted_cash","cash",shift["count"]["counted_cash_cents"],""),
            ("cash_variance","cash",shift["count"]["cash_variance_cents"],""),
            ("terminal_card_net","card",shift["count"]["counted_card_cents"],shift["count"]["terminal_reference"]),
            ("card_variance","card",shift["count"]["card_variance_cents"],shift["count"]["terminal_reference"]),
        ):
            if amount is not None:
                write(dict(context,kind=name,method=method,amount_cents=amount,reference=reference,
                           event_id=shift["closing_event_id"],created_at=shift["closed_at"],
                           actor_id=shift["closed_by_id"],actor_name=shift["closed_by"],
                           reason=shift["count"]["variance_reason"] if "variance" in name else ""))
        return stream.getvalue().encode("utf-8-sig")
