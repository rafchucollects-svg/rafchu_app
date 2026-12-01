"""Atomic physical till sales and itemised receipts backed by the stock ledger."""
import json
import re
from collections import namedtuple
from datetime import datetime
from html import escape

import ledger
import products
import shifts
import store_credit


MAX_LINES = 100
TENDER_NAMES = {"cash":"Cash", "card":"Payment card", "bank":"Bank transfer", "other":"Other", "store_credit":"Store credit", "trade_in":"Cards received in trade"}
RECEIPT_KIND = "checkout.receipt"
SaleLine = namedtuple("SaleLine","card_id expected amount reason barcode_allocation expected_stock_event")


def init_db(db):
    db.executescript("""
        CREATE INDEX IF NOT EXISTS till_stock_revision ON events(card_id,id)
          WHERE card_id IS NOT NULL AND kind<>'price';
        CREATE UNIQUE INDEX IF NOT EXISTS till_receipt_reference
          ON events(json_extract(data, '$.reference') COLLATE NOCASE)
          WHERE kind='checkout.receipt';
        CREATE INDEX IF NOT EXISTS till_receipt_events ON events(id)
          WHERE kind='checkout.receipt';
        CREATE INDEX IF NOT EXISTS store_reference_nocase ON sale_refs(reference COLLATE NOCASE)
          WHERE channel='store';
        CREATE TRIGGER IF NOT EXISTS protect_till_receipt_number
          BEFORE INSERT ON sale_refs WHEN NEW.channel='store' COLLATE NOCASE
            AND EXISTS (SELECT 1 FROM events WHERE kind='checkout.receipt'
              AND json_extract(data,'$.reference')=NEW.reference COLLATE NOCASE)
          BEGIN SELECT RAISE(ABORT,'Till receipt number already used'); END;
    """)


def stock_revision(db,card_id,*,before_event=None):
    """Last custody or identity event for the exact copy, excluding price-only refreshes."""
    sql="SELECT id FROM events WHERE card_id=? AND kind<>'price'"
    args=[card_id]
    if before_event is not None:
        sql+=" AND id<?"
        args.append(before_event)
    row=db.execute(sql+" ORDER BY id DESC LIMIT 1",args).fetchone()
    return row[0] if row else None


def require_stock_revision(db,card_id,expected):
    if type(expected) is not int or not 1<=expected<=2**63-1:
        raise ledger.LedgerError("Scan the physical item again to obtain a valid stock event.")
    if stock_revision(db,card_id)!=expected:
        raise ledger.LedgerError(f"The custody or identity of {card_id} changed. Review the copy and rescan the physical item.",409)
    return expected


def _line_reference(reference, index):
    return f"{reference}#{index:02d}"


def _lines(payload):
    rows = payload.get("lines")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_LINES:
        raise ledger.LedgerError(f"Scan between 1 and {MAX_LINES} copies.")
    seen = set()
    lines = []
    for row in rows:
        if not isinstance(row, dict):
            raise ledger.LedgerError("Each checkout line needs a copy and a price.")
        copy_id = ledger._text(row, "card_id", required=True).upper()
        if not re.fullmatch(ledger.SKU_PATTERN, copy_id):
            raise ledger.LedgerError("Scan a valid copy ID.")
        if copy_id in seen:
            raise ledger.LedgerError("The same copy was scanned twice.", 409)
        seen.add(copy_id)
        expected = ledger._money(row, "expected_price_cents")
        amount = ledger._money(row, "amount_cents", minimum=1) if "amount_cents" in row else expected
        if amount < 1:
            raise ledger.LedgerError("Enter a selling price of at least one cent for each copy.")
        allocation = row.get("barcode_allocation")
        if "barcode_allocation" in row and not isinstance(allocation, dict):
            raise ledger.LedgerError("Review the product barcode allocation and rescan the item.")
        stock_event=row.get("expected_stock_event")
        if "expected_stock_event" in row and (type(stock_event) is not int or not 1<=stock_event<=2**63-1):
            raise ledger.LedgerError("Scan the physical item again to obtain a valid stock event.")
        lines.append(SaleLine(copy_id,expected,amount,ledger._text(row,"reason",limit=600),allocation,stock_event))
    return lines


def _tenders(payload, total, *, trade=False):
    rows = payload.get("tenders")
    if not isinstance(rows, list) or not 1 <= len(rows) <= len(TENDER_NAMES):
        raise ledger.LedgerError("Select at least one payment method.")
    amounts = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ledger.LedgerError("Each payment needs a method and an amount.")
        method = ledger._text(row, "method", required=True)
        if method not in TENDER_NAMES or method in amounts or (method == "trade_in" and not trade):
            raise ledger.LedgerError("Use each supported payment method once.")
        amounts[method] = ledger._money(row, "amount_cents", minimum=1)
    if sum(amounts.values()) != total:
        raise ledger.LedgerError("Payments must add up to the total of the scanned copies.")
    return [{"method": method, "amount_cents": amount} for method, amount in amounts.items()]


def _cash_change(payload, tenders):
    if "change_cents" in payload:
        raise ledger.LedgerError("The register calculates change from the cash received.")
    if "cash_received_cents" not in payload:
        return {}
    due=next((t["amount_cents"] for t in tenders if t["method"]=="cash"),0)
    if not due:
        raise ledger.LedgerError("Cash received requires a cash portion in this sale.")
    given=ledger._money(payload,"cash_received_cents",minimum=1)
    if given<due:
        raise ledger.LedgerError("The cash received is below the cash portion due.")
    return {"cash_received_cents":given,"change_cents":given-due}


def record(db, actor, payload, at, *, trade_lot_id=None):
    """Called under ledger.run's transaction and idempotency key."""
    if not db.in_transaction:
        raise RuntimeError("Till checkout requires a ledger transaction")
    reference = ledger._text(payload, "reference", required=True, limit=128)
    lines = _lines(payload)
    total = sum(line.amount for line in lines)
    tenders = _tenders(payload, total, trade=trade_lot_id is not None)
    cash_change=_cash_change(payload,tenders)
    credit = store_credit.redemption(db,payload,tenders)
    used = db.execute("""
        SELECT 1 FROM events WHERE kind='checkout.receipt'
          AND json_extract(data,'$.reference')=? COLLATE NOCASE
        UNION ALL
        SELECT 1 FROM sale_refs WHERE channel='store' AND reference=? COLLATE NOCASE LIMIT 1
    """, (reference, reference)).fetchone()
    if used:
        raise ledger.LedgerError("This till receipt number is already in use.", 409)
    till = shifts.basket_context(db,actor,payload,cash=any(t["method"]=="cash" for t in tenders))
    pickup = None
    reserved_ids = set()
    if "reservation_id" in payload:
        import reservations
        pickup = reservations.collection(db, payload["reservation_id"], {line.card_id for line in lines}, at)
        reserved_ids = set(pickup["card_ids"])
    # Check the whole basket before its first sale changes the shelf. An earlier
    # line in this checkout could itself be a newly stickered sibling.
    allocations={}
    shelf_checks={}
    for line in lines:
        if line.expected_stock_event is not None:
            require_stock_revision(db,line.card_id,line.expected_stock_event)
        if line.barcode_allocation is not None:
            unit=ledger.get_card(db,line.card_id)
            allocations[line.card_id]=products.verify_barcode_allocation(db,unit,line.barcode_allocation,shelf_checks=shelf_checks)
    event_ids = []
    for index, line in enumerate(lines, 1):
        card = ledger.get_card(db, line.card_id)
        if card["price_cents"] != line.expected:
            raise ledger.LedgerError(f"The asking price for {line.card_id} changed. Review the basket.", 409)
        sale_payload = {
            "card_id": line.card_id, "amount_cents": line.amount, "reason": line.reason, "channel": "store",
            "reference": _line_reference(reference, index),
        }
        hold = "pickup:"+pickup["id"] if line.card_id in reserved_ids else None
        sale = ledger._sell(db,actor,sale_payload,at,held_for=hold,till_line=True,barcode_allocation=allocations.get(line.card_id),
                            scanned_stock_event=line.expected_stock_event)
        event_ids.append(sale["event_id"])
    header = {"reference": reference, "currency": "EUR", "total_cents": total, "final_sale": True,
              "tenders": tenders, "sale_events": event_ids, **till, **cash_change}
    if trade_lot_id:
        header["trade_lot_id"] = trade_lot_id
    if pickup:
        header.update(reservation_id=pickup["id"], pickup_reference=pickup["reference"])
    event_id = ledger._record(db, actor, RECEIPT_KIND, header, at)
    if credit:
        store_credit.redeem(db,actor,credit,header,event_id,[line.amount for line in lines],at)
    if pickup:
        reservations.collected(db, actor, pickup, event_id, at)
    return {"receipt": get_receipt(db, event_id), "event_id": event_id}


def _summary(row):
    data = json.loads(row["data"])
    value = {
        "id": row["id"], "reference": data["reference"], "currency": data["currency"], "created_at": row["created_at"],
        "operator": row["actor_name"], "total_cents": data["total_cents"],
        "count": len(data["sale_events"]), "tenders": data["tenders"],
    }
    if data.get("final_sale") is True:
        value["final_sale"] = True
    if "trade_lot_id" in data:
        value["trade_lot_id"] = data["trade_lot_id"]
    if "reservation_id" in data:
        value.update(reservation_id=data["reservation_id"], pickup_reference=data["pickup_reference"])
    if "shift_id" in data:
        value.update(shift_id=data["shift_id"],till_name=data["till_name"])
    if "cash_received_cents" in data:
        value.update(cash_received_cents=data["cash_received_cents"],change_cents=data["change_cents"])
    return value


def _identification(db, sale_id, data):
    method=data.get("identification")
    evidence={}
    if "scanned_stock_event" in data:
        scanned=data["scanned_stock_event"]
        if (method not in ("copy_id","product_code") or type(scanned) is not int or not 1<=scanned<sale_id
                or scanned!=stock_revision(db,data["card"]["id"],before_event=sale_id)):
            raise ledger.LedgerError("The recorded scan differs from this copy's custody history before sale.",409)
        evidence["scanned_stock_event"]=scanned
    if ("identification" not in data or method=="copy_id") and "barcode_allocation" not in data:
        # Historical receipts recorded their unit IDs without a lookup method.
        return dict(evidence,identification=method) if method else {}
    a=data.get("barcode_allocation")
    card=data["card"]
    if (method!="product_code" or not isinstance(a,dict) or not card.get("product_sku")
            or set(a)!={"product_sku","location","price_cents","unlabelled_confirmed"}
            or a["product_sku"]!=card["product_sku"] or a["location"]!=card["location"]
            or type(a["price_cents"]) is not int or a["price_cents"]!=card["price_cents"]
            or type(a["unlabelled_confirmed"]) is not bool or data.get("collected_hold")
            or db.execute("SELECT 1 FROM label_print_units WHERE card_id=? AND event_id<? LIMIT 1",
                          (card["id"],sale_id)).fetchone()):
        raise ledger.LedgerError("The receipt's product allocation differs from its sale or sticker history.",409)
    return dict(evidence,identification=method,barcode_allocation=a)


def _receipt_vat(data):
    vat=data.get('vat')
    if not vat or vat['status']!='calculated':
        return {}
    if vat['scheme']=='margin':
        return {'vat_note':'Margin scheme – Second-hand goods'}
    rate=f"{vat['rate_bps']/100:g}%"
    return {'vat_note':f"VAT {rate} · Net {_euro(vat['taxable_base_cents'])} · VAT {_euro(vat['vat_cents'])}"}


def get_receipt(db, event_id):
    if type(event_id) is not int or not 1 <= event_id <= 2**63 - 1:
        raise ledger.LedgerError("Use a valid till receipt ID.")
    row = db.execute("SELECT * FROM events WHERE id=? AND kind='checkout.receipt'", (event_id,)).fetchone()
    if not row:
        raise ledger.LedgerError("Till receipt not found.", 404)
    header=json.loads(row["data"])
    try:
        events=header["sale_events"]
        if (header.get("currency")!="EUR" or type(header["total_cents"]) is not int or header["total_cents"]<1
                or not isinstance(events,list) or not 1<=len(events)<=MAX_LINES
                or any(type(i) is not int or not 1<=i<event_id for i in events) or len(events)!=len(set(events))):
            raise ValueError
        tenders=_tenders(header,header["total_cents"],trade="trade_lot_id" in header)
        if "cash_received_cents" in header or "change_cents" in header:
            cash_change=_cash_change({"cash_received_cents":header.get("cash_received_cents")},tenders)
            if type(header.get("change_cents")) is not int or cash_change["change_cents"]!=header["change_cents"]:
                raise ValueError
    except (ledger.LedgerError,KeyError,ValueError,TypeError) as exc:
        raise ledger.LedgerError("Receipt payments or cash change differ from the recorded tender.",409) from exc
    receipt = _summary(row)
    event_ids = header["sale_events"]
    placeholders = ",".join("?" for _ in event_ids)
    sales = db.execute(f"SELECT * FROM events WHERE kind='sell' AND id IN ({placeholders}) ORDER BY id", event_ids)
    items = []
    for index, sale in enumerate(sales, 1):
        data = json.loads(sale["data"])
        card = data["card"]
        if (sale["id"] != event_ids[index-1] or sale["actor_id"] != row["actor_id"]
                or sale["created_at"] != row["created_at"] or data["channel"] != "store"
                or data["reference"] != _line_reference(receipt["reference"], index)):
            raise ledger.LedgerError("Receipt lines differ from the recorded sales.", 409)
        items.append({
            "line": index, "event_id": sale["id"], "card_id": card["id"], "name": card["name"],
            "set_name": card["set_name"], "number": card["number"], "condition": card["condition"],
            "language": card["language"], "finish": card["finish"], "grading_company": card["grading_company"],
            "grade": card["grade"], "reference": data["reference"], "amount_cents": data["amount_cents"],
            **_receipt_vat(data),
            **_identification(db,sale["id"],data),
        })
    if not items or len(items) != len(event_ids) or sum(i["amount_cents"] for i in items) != receipt["total_cents"]:
        raise ledger.LedgerError("Receipt totals differ from the recorded sales.", 409)
    return dict(receipt, items=items)


def verify(db):
    """Check every receipt against its posted sales, tender allocation and optional cash received."""
    for row in db.execute("SELECT id FROM events WHERE kind='checkout.receipt' ORDER BY id"):
        try:
            receipt = get_receipt(db,row["id"])
            if "trade_lot_id" in receipt and not db.execute("""SELECT 1 FROM events WHERE kind='buy_in.settled'
                    AND json_extract(data,'$.lot_id')=? AND json_extract(data,'$.trade.receipt_id')=?""",
                    (receipt["trade_lot_id"],row["id"])).fetchone():
                raise ValueError("Unlinked inventory trade receipt")
        except (ledger.LedgerError,KeyError,TypeError,ValueError,IndexError) as exc:
            return f"Till receipt at event {row['id']} differs from its payment or sold copies: {exc}"
    return None


def list_receipts(db, before=None, query=""):
    where = ["kind='checkout.receipt'"]
    args = []
    if before not in (None, ""):
        if not re.fullmatch(r"[1-9][0-9]{0,17}", str(before)):
            raise ledger.LedgerError("Use a valid receipt cursor.")
        where.append("id < ?")
        args.append(int(before))
    search = ledger._text({"query": query}, "query", limit=128)
    if search:
        where.append("instr(lower(json_extract(data,'$.reference')),lower(?)) > 0")
        args.append(search)
    rows = db.execute("SELECT * FROM events WHERE " + " AND ".join(where) +
                      " ORDER BY id DESC LIMIT 26", args).fetchall()
    return {"receipts": [_summary(row) for row in rows[:25]], "before": rows[24]["id"] if len(rows)>25 else None}


def _euro(cents):
    return f"€{cents // 100}.{cents % 100:02d}"


def print_html(receipt, demo=False):
    from brand_settings import managed_workspace
    register = 'Iida Register' if managed_workspace() == 'iida' else 'Rafchu Register'
    cells = []
    for item in receipt["items"]:
        details = " · ".join(filter(None, (
            item["set_name"], "#" + item["number"] if item["number"] else "", item["language"],
            item["finish"], " ".join(filter(None, (item["grading_company"], item["grade"]))) or item["condition"],
        )))
        cells.append(f'<tr><td><strong>{escape(item["name"])}</strong><small>{escape(details)}</small>'
                     f'<code>{escape(item["card_id"])}</code>'
                     + (f'<small>{escape(item["vat_note"])}</small>' if item.get('vat_note') else '')
                     + f'</td><td>{_euro(item["amount_cents"])}</td></tr>')
    tenders = "".join(f'<div><span>{TENDER_NAMES[t["method"]]}</span><b>{_euro(t["amount_cents"])}</b></div>'
                      for t in receipt["tenders"])
    if "cash_received_cents" in receipt:
        tenders += f'<div><span>Cash received</span><b>{_euro(receipt["cash_received_cents"])}</b></div>'
        tenders += f'<div><span>Change due</span><b>{_euro(receipt["change_cents"])}</b></div>'
    date = datetime.fromisoformat(receipt["created_at"].replace("Z","+00:00")).strftime("%d %b %Y · %H:%M UTC")
    ref = escape(receipt["reference"])
    demo_label = '<strong>Demo receipt</strong>' if demo else ''
    sale_terms = '<p>All sales are final.</p>' if receipt.get("final_sale") else ''
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Receipt {ref} · {register}</title>
<link rel="stylesheet" href="/static/checkout.css"><link rel="stylesheet" href="/static/feedback.css"><script defer src="/static/feedback.js"></script></head><body class="till-paper">
<main><header><h1>{register}</h1>{demo_label}<h2>Sale receipt</h2><p>{ref}</p></header>
<p>{date}<br>Served by {escape(receipt['operator'])}</p><table><thead><tr><th>Copy</th><th>EUR</th></tr></thead>
<tbody>{''.join(cells)}</tbody></table><section><div><strong>Total</strong><strong>{_euro(receipt['total_cents'])}</strong></div>
{tenders}</section>{sale_terms}<div class="print-actions"><button id="print" type="button">Print receipt</button><button type="button" data-feedback-page="Sale receipt">Feedback</button></div></main><script src="/static/labels.js"></script></body></html>"""
