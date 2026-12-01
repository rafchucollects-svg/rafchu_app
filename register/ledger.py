"""Transactional stock register. Money is EUR cents. Each sticker identifies one copy."""
import hashlib
import importlib
import json
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone
import shop_locations

FINAL_SALE_MESSAGE = "All sales are final."
SKU_PATTERN = r"(?:TK|CC)-[0-9A-F]{16}"


class LedgerError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def connect(path):
    conn = sqlite3.connect(str(path), timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA recursive_triggers=ON")
    conn.execute("PRAGMA synchronous=FULL")
    return conn


_SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, set_name TEXT NOT NULL,
    number TEXT NOT NULL, condition TEXT NOT NULL, language TEXT NOT NULL,
    finish TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('raw','graded','sealed','accessory')),
    grading_company TEXT NOT NULL, grade TEXT NOT NULL, cert_number TEXT NOT NULL,
    location TEXT NOT NULL COLLATE NOCASE, cost_cents INTEGER NOT NULL CHECK(cost_cents>=0),
    price_cents INTEGER NOT NULL CHECK(price_cents>=0), status TEXT NOT NULL
    CHECK(status IN ('in_stock','sold','held','written_off','returned_to_owner','opened')), cardmarket_id TEXT NOT NULL,
    cardladder_id TEXT NOT NULL, received_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    price_source TEXT NOT NULL, priced_at TEXT NOT NULL, market_as_of TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS live_cert ON cards (
    grading_company COLLATE NOCASE, cert_number COLLATE NOCASE
) WHERE cert_number <> '' AND status IN ('in_stock','held');
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, card_id TEXT REFERENCES cards(id),
    actor_id TEXT NOT NULL, actor_name TEXT NOT NULL, actor_role TEXT NOT NULL,
    created_at TEXT NOT NULL, data TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_by_card ON events(card_id,id);
CREATE INDEX IF NOT EXISTS events_by_time ON events(created_at,id);
CREATE TABLE IF NOT EXISTS commands (
    actor_id TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL,
    response TEXT NOT NULL, PRIMARY KEY(actor_id,key)
);
CREATE TABLE IF NOT EXISTS sale_refs (
    channel TEXT COLLATE NOCASE NOT NULL, reference TEXT NOT NULL,
    card_id TEXT NOT NULL REFERENCES cards(id), PRIMARY KEY(channel,reference)
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL UNIQUE REFERENCES events(id),
    card_id TEXT NOT NULL REFERENCES cards(id), payload TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS outbox_by_card ON outbox(card_id,id);
CREATE TABLE IF NOT EXISTS writeoff_requests (
    id TEXT PRIMARY KEY, card_id TEXT NOT NULL REFERENCES cards(id), reason TEXT NOT NULL,
    requested_by TEXT NOT NULL, requested_name TEXT NOT NULL, created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected')),
    resolved_by TEXT, resolved_name TEXT, resolved_at TEXT, resolution_reason TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_writeoff ON writeoff_requests(card_id) WHERE status='pending';
CREATE TABLE IF NOT EXISTS stocktakes (
    id TEXT PRIMARY KEY, location TEXT NOT NULL, reference TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('open','completed')), created_at TEXT NOT NULL,
    created_by TEXT NOT NULL, created_name TEXT NOT NULL, completed_at TEXT,
    completed_by TEXT, completed_name TEXT, start_event INTEGER NOT NULL,
    expected_ids TEXT NOT NULL, card_ids TEXT NOT NULL DEFAULT '[]',
    missing_ids TEXT NOT NULL DEFAULT '[]', unexpected_ids TEXT NOT NULL DEFAULT '[]',
    changed_ids TEXT NOT NULL DEFAULT '[]', duplicate_ids TEXT NOT NULL DEFAULT '[]'
);
"""

_FACTOR_COLUMN = """raw_factor_bps INTEGER CHECK(raw_factor_bps IS NULL OR
    (kind='raw' AND typeof(raw_factor_bps)='integer' AND raw_factor_bps BETWEEN 1 AND 50000))"""
_CATALOG_COLUMNS = ("catalog_id","catalog_source","catalog_revision","catalog_variant")
_PRINTING_FIELDS = ("name","set_name","number","language")


def init_db(conn):
    import products
    # Two new processes can both read a rollback-journal database before either
    # obtains the exclusive lock needed to enter WAL mode.
    deadline = time.monotonic() + 15
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            break
        except sqlite3.OperationalError as exc:
            if 'locked' not in str(exc).lower() or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    conn.executescript(_SCHEMA)
    products.migrate_kinds(conn)
    # Serialize schema checks so two starting processes can upgrade the same store.
    conn.execute("BEGIN IMMEDIATE")
    try:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(cards)")}
        if "raw_factor_bps" not in columns:
            conn.execute("ALTER TABLE cards ADD COLUMN " + _FACTOR_COLUMN)
        for column in _CATALOG_COLUMNS:
            if column not in columns:
                conn.execute(f"ALTER TABLE cards ADD COLUMN {column} TEXT")
        if "hold_key" not in columns:
            conn.execute("ALTER TABLE cards ADD COLUMN hold_key TEXT CHECK(hold_key IS NULL OR status='held')")
        if "product_sku" not in columns:
            conn.execute("ALTER TABLE cards ADD COLUMN product_sku TEXT")
        if "stock_class" not in columns:
            conn.execute("ALTER TABLE cards ADD COLUMN stock_class TEXT CHECK(stock_class IN ('used','new','consigned'))")
        if "service_listing_review" not in columns:
            conn.execute("ALTER TABLE cards ADD COLUMN service_listing_review TEXT")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    # Protect the audit trail and replay keys even against accidental maintenance SQL.
    for table in ("events", "commands", "sale_refs", "outbox"):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation} "
                f"BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT,'append-only table'); END"
            )
    import buy_in_deals
    import card_service
    import checkout
    import consignment
    import count_scans
    import count_cases
    import fulfillment
    import store_credit
    import pricing_control
    import purchase_orders
    import label_issues
    import transfers
    import shifts
    import receiving
    import reservations
    import rafchu_return
    rafchu_return.init_db(conn)
    buy_in_deals.init_db(conn)
    card_service.init_db(conn)
    purchase_orders.init_db(conn)
    consignment.init_db(conn)
    label_issues.init_db(conn)
    transfers.init_db(conn)
    pricing_control.init_db(conn)
    store_credit.init_db(conn)
    fulfillment.init_db(conn)
    shifts.init_db(conn)
    checkout.init_db(conn)
    count_scans.init_db(conn)
    import stocktake_quantities
    stocktake_quantities.init_db(conn)
    count_cases.init_db(conn)
    receiving.init_db(conn)
    products.init_db(conn)
    reservations.init_db(conn)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _text(payload, key, default="", required=False, limit=200):
    value = payload.get(key, default)
    if not isinstance(value, str):
        raise LedgerError(f"{key} must be text")
    value = value.strip()
    if required and not value:
        raise LedgerError(f"Enter {key.replace('_', ' ')}")
    if len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise LedgerError(f"Invalid {key.replace('_', ' ')}")
    return value


def _money(payload, key, minimum=0):
    value = payload.get(key)
    if type(value) is not int or not minimum <= value <= 999999999999:
        raise LedgerError(f"{key} must be an integer in cents, at least {minimum}")
    return value


def _iso(value):
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.utcoffset() is None:
            raise ValueError()
        return timestamp.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        raise LedgerError("as_of must be an ISO 8601 timestamp with a timezone")


def _id(prefix):
    return prefix + "-" + uuid.uuid4().hex[:16].upper()


def get_card(conn, card_id):
    if not isinstance(card_id, str):
        raise LedgerError("Invalid card ID")
    row = conn.execute("SELECT * FROM cards WHERE id=?", (card_id.strip().upper(),)).fetchone()
    if row is None:
        raise LedgerError("Card not found", 404)
    return dict(row)


def list_cards(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM cards ORDER BY received_at DESC, id")]


def _event_dict(row):
    result = dict(row)
    result["data"] = json.loads(result["data"])
    return result


def list_events(conn):
    return [_event_dict(r) for r in conn.execute("SELECT * FROM events ORDER BY id DESC")]


def list_events_page(conn, before=None, card_id=None, limit=100, *, compact=False):
    """Return newest events first. The exclusive ID cursor remains stable across new writes."""
    if type(limit) is not int or not 1 <= limit <= 200:
        raise LedgerError("Event page limit must be between 1 and 200")
    clauses, values = [], []
    if before is not None:
        if type(before) is not int or not 1 <= before <= 2**63 - 1:
            raise LedgerError("Event cursor must be a positive event ID")
        clauses.append("id < ?")
        values.append(before)
    if card_id is not None:
        if not isinstance(card_id, str) or not re.fullmatch(SKU_PATTERN, card_id.strip().upper()):
            raise LedgerError("Invalid inventory ID")
        sku=card_id.strip().upper()
        membership="card_id=? OR (kind IN ('pricing.rule','pricing.review','pricing.decision') AND json_extract(data,'$.unit_id')=?)"
        membership+=" OR (kind='receive' AND json_extract(data,'$.previous_cert_record.card_id')=?)"
        membership+=" OR (kind='service.returned' AND json_extract(data,'$.previous_cert_record.card_id')=?)"
        membership+=" OR (kind IN ('artwork.confirmed','artwork.rejected') AND json_extract(data,'$.card_id')=?)"
        membership+=" OR (kind='grading.corrected' AND json_extract(data,'$.previous_cert_record.card_id')=?)"
        values.extend([sku]*6)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='label_print_units'").fetchone():
            membership+=" OR id IN (SELECT event_id FROM label_print_units WHERE card_id=?)"
            values.append(sku)
        clauses.append("("+membership+")")
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    columns = "*"
    if compact:
        # Full stocktakes, invoices and receipts remain available under their immutable event ID.
        columns = """id,kind,card_id,actor_id,actor_name,actor_role,created_at,prev_hash,hash,
            length(data)>8192 AS abbreviated,
            CASE WHEN length(data)>8192 AND kind='labels.request' THEN json_object(
                'quantity',json_extract(data,'$.quantity'),'previously_requested',json_extract(data,'$.previously_requested'))
            WHEN length(data)>8192 THEN json_object('reference',json_extract(data,'$.reference'),
                'channel',json_extract(data,'$.channel'),'name',json_extract(data,'$.card.name'),
                'stock_class',json_extract(data,'$.card.stock_class'))
            ELSE data END AS data"""
    rows = conn.execute("SELECT " + columns + " FROM events" + where + " ORDER BY id DESC LIMIT ?", [*values, limit+1]).fetchall()
    return {"events": [_event_dict(row) for row in rows[:limit]],
            "next_before": rows[limit-1]["id"] if len(rows) > limit else None}


def list_requests(conn):
    return [dict(r) for r in conn.execute("""SELECT w.*, (SELECT json_extract(e.data,'$.transfer_id')
        FROM events e WHERE e.card_id=w.card_id AND e.kind='request_writeoff'
        AND json_extract(e.data,'$.request.id')=w.id) AS transfer_id
        FROM writeoff_requests w ORDER BY w.created_at DESC,w.id""")]


_COUNT_ARRAYS = ("expected_ids", "card_ids", "missing_ids", "unexpected_ids", "changed_ids", "duplicate_ids")


def _stocktake(row):
    result = dict(row)
    quantity_skus = result.pop('quantity_skus',None)
    if quantity_skus:
        result['quantity_skus'] = json.loads(quantity_skus)
    for key in _COUNT_ARRAYS:
        result[key] = json.loads(result[key])
    return result


def list_stocktakes(conn):
    return [_stocktake(r) for r in conn.execute("SELECT * FROM stocktakes ORDER BY created_at DESC, id")]


def _card_snapshot(row):
    card = dict(row)
    # A null benchmark is the original pricing policy. Keep its historical
    # event and outbox representation compatible with stores created before this field.
    for column in ("raw_factor_bps", "hold_key", "product_sku", "stock_class", "service_listing_review", *_CATALOG_COLUMNS):
        if card.get(column) is None:
            card.pop(column, None)
    return card


def _record(conn, actor, kind, data, at, card=None):
    previous = conn.execute("SELECT id,hash FROM events ORDER BY id DESC LIMIT 1").fetchone()
    number = previous["id"] + 1 if previous else 1
    if card:
        card = _card_snapshot(card)
        data = dict(data, card=card)
    record = {
        "id": number, "kind": kind, "card_id": card["id"] if card else None,
        "actor_id": actor["id"], "actor_name": actor["name"], "actor_role": actor["role"],
        "created_at": at, "data": data, "prev_hash": previous["hash"] if previous else "0" * 64,
    }
    digest = _digest(record)
    fields = dict(record, data=_json(data), hash=digest)
    conn.execute(
        "INSERT INTO events VALUES (:id,:kind,:card_id,:actor_id,:actor_name,:actor_role,"
        ":created_at,:data,:prev_hash,:hash)", fields
    )
    if card:
        conn.execute("INSERT INTO outbox(event_id,card_id,payload,created_at) VALUES (?,?,?,?)",
                     (number, card["id"], _json(card), at))
    return number


def _matches_projection(rows, expected, decode=dict, fingerprint=_digest):
    for row in rows:
        if expected.pop(row["id"], None) != fingerprint(decode(row)):
            return False
    return not expected


def _previous_unit_event(conn, record):
    row=conn.execute("SELECT id,kind,data FROM events WHERE card_id=? AND id<? ORDER BY id DESC LIMIT 1",
                     (record["card_id"],record["id"])).fetchone()
    return _event_dict(row) if row else None


def _valid_sale(conn, record):
    import vat_report
    data=record["data"]
    card=data["card"]
    previous=_previous_unit_event(conn,record)
    if not previous or card["id"]!=record["card_id"]:
        return False
    before=previous["data"]["card"]
    amount=data["amount_cents"]
    if (type(amount) is not int or amount<=0 or card.get("hold_key") or card["price_cents"]!=before["price_cents"]
            or card["cost_cents"]!=before["cost_cents"] or data.get("cost_cents",card["cost_cents"])!=card["cost_cents"]):
        return False
    if record["kind"]=="sell":
        if 'web_product' in data:
            import web_product_orders
            if not web_product_orders.valid_sale(conn,record['actor_id'],data,card,before=record['id']):
                return False
        if not vat_report.matches_sale(data,external=record['actor_role']=='system'):
            return False
        if before.get("service_listing_review") and (data["channel"] != "store" or record["actor_role"] == "system"):
            return False
        hold=data.get("collected_hold")
        variance=amount-before["price_cents"]
        return (record["actor_role"] in ("owner","manager","staff","system") and card["status"]=="sold"
                and card["location"]==before["location"] and before.get("hold_key")==hold
                and before["status"]==("held" if hold else "in_stock")
                and data.get("price_cents",before["price_cents"])==before["price_cents"]
                and data.get("variance_cents",variance)==variance
                and (not variance or record["actor_role"]=="system" or (record["actor_role"]!="staff" and bool(data.get("reason")))))
    if (record["actor_role"] not in ("manager","owner") or before["status"]!="sold" or card["status"]!="in_stock"
            or not data["reason"] or ("sale_location" in data)!=("return_location" in data)):
        return False
    # A physical return must reverse the active sale of this serial, even if another
    # non-financial snapshot was recorded between selling and receiving it back.
    sale=previous
    if sale["kind"]!="sell":
        prior=conn.execute("SELECT id,kind,data FROM events WHERE kind='sell' AND card_id=? AND id<? ORDER BY id DESC LIMIT 1",
                           (record["card_id"],record["id"])).fetchone()
        if not prior:
            return False
        sale=_event_dict(prior)
    evidence=sale["data"]
    return (vat_report.matches_refund(evidence,data) and type(data["sale_event_id"]) is int and data["sale_event_id"]==sale["id"]
            and data["sale_reference"]==evidence["reference"] and data["channel"]==evidence["channel"]
            and amount==evidence["amount_cents"] and card["cost_cents"]==evidence["card"]["cost_cents"]
            and data.get("return_location",before["location"])==card["location"]
            and data.get("sale_location",evidence["card"]["location"])==evidence["card"]["location"])


def _valid_writeoff(conn, record, known, pending):
    data,kind=record["data"],record["kind"]
    request,card=data["request"],data["card"]
    key=request["id"]
    transfer=data.get("transfer_id")
    hold="transfer:"+transfer if transfer else None
    before=_previous_unit_event(conn,record)
    if not before or not key or not request["reason"] or request["reason"]!=data["reason"]:
        return False
    previous=before["data"]["card"]
    if (request["card_id"]!=record["card_id"] or card["id"]!=record["card_id"]
            or previous["cost_cents"]!=card["cost_cents"] or previous["location"]!=card["location"]
            or previous.get("hold_key")!=hold):
        return False
    requester=(key,request["requested_by"],request["requested_name"],request["created_at"],request["reason"],transfer)
    custody=(requester,card["cost_cents"],card["location"],hold)
    if kind=="request_writeoff":
        if (key in known or card["id"] in pending or record["actor_role"] not in ("staff","manager","owner") or request["status"]!="pending"
                or tuple(request[k] for k in ("requested_by","requested_name","created_at")) !=
                   tuple(record[k] for k in ("actor_id","actor_name","created_at"))
                or any(request.get(k) for k in ("resolved_by","resolved_name","resolved_at","resolution_reason"))
                or previous["status"]!=("held" if transfer else "in_stock") or card["status"]!="held"
                or card.get("hold_key")!=hold):
            return False
        pending[card["id"]]=custody
        return True
    approved=kind=="writeoff"
    return (pending.pop(card["id"],None)==custody and record["actor_role"] in ("manager","owner")
            and record["actor_id"]!=request["requested_by"] and previous["status"]=="held"
            and tuple(request[k] for k in ("resolved_by","resolved_name","resolved_at"))==
                tuple(record[k] for k in ("actor_id","actor_name","created_at"))
            and request["status"]==("approved" if approved else "rejected")
            and data["reference"]==key and data["cost_cents"]==card["cost_cents"]
            and (data.get("resolution_reason") or "")==(request.get("resolution_reason") or "")
            and (not transfer or bool(data.get("resolution_reason")))
            and card["status"]==("written_off" if approved else ("held" if transfer else "in_stock"))
            and card.get("hold_key")== (None if approved else hold))


def verify_chain(conn):
    """Verify event hashes, operational register snapshots and the ordered delivery log."""
    import card_service
    import receiving
    import reservations
    import consignment
    import count_scans
    import sealed_packaging
    # Use one SQLite snapshot, so a concurrent receipt cannot look like tampering.
    owns_snapshot = not conn.in_transaction
    if owns_snapshot:
        conn.execute("BEGIN")
    try:
        count, previous = 0, "0" * 64
        cards, requests, counts, products = {}, {}, {}, {}
        pending_lot = []
        pending_writeoffs = {}
        service_dispatches = {}
        service_reviews = {}
        scan_sessions = {}
        owners=consignment.OwnershipAudit(conn)
        sale_count, outbox_count = 0, 0
        outbox = conn.execute("SELECT * FROM outbox ORDER BY id")
        for row in conn.execute("SELECT * FROM events ORDER BY id"):
            record = _event_dict(row)
            digest = record.pop("hash")
            count += 1
            if record["id"] != count or record["prev_hash"] != previous or _digest(record) != digest:
                return {"ok": False, "events": count, "error": f"Audit mismatch at event {count}"}
            previous = digest
            lot_error = receiving.verify_event(record, pending_lot)
            if lot_error:
                return {"ok": False, "events": count, "error": lot_error}
            if record['kind'] in ('receive','service.returned','grading.corrected') and 'previous_cert_record' in record['data'] and not receiving.valid_prior_certificate(conn,record):
                return {"ok":False,"events":count,"error":f"Previous grading certificate evidence differs at event {count}."}
            data, kind = record["data"], record["kind"]
            if not owners.check(record):
                return {"ok":False,"events":count,"error":f"Ownership, handover or owner settlement differs at event {count}."}
            if kind in count_scans.AUDIT_KINDS:
                scan_error = count_scans.verify_event(record,scan_sessions)
                if scan_error:
                    return {"ok":False,"events":count,"error":scan_error}
            if kind in ('product.create','product.update'):
                product = data["product"]
                products[product["sku"]] = _digest(sealed_packaging.product_snapshot(product))
            if record["card_id"]:
                card = data["card"]
                unit_id=record["card_id"]
                if not card_service.verify_event(conn,record,service_dispatches,service_reviews):
                    return {"ok":False,"events":count,"error":f"Grading or repair custody differs at event {count}."}
                cost=card["cost_cents"]
                if card["id"]!=unit_id:
                    return {"ok":False,"events":count,"error":f"Physical copy ID differs at event {count}."}
                if kind in ("receive","package.created"):
                    if (unit_id in cards or type(cost) is not int or cost<0 or cost!=data["cost_cents"]
                            or card["status"]!="in_stock" or card.get("hold_key") or card["received_at"]!=record["created_at"]):
                        return {"ok":False,"events":count,"error":f"Original physical receipt differs at event {count}."}
                elif unit_id not in cards or cost!=cards[unit_id][0]:
                    return {"ok":False,"events":count,"error":f"Original acquisition cost or receipt differs at event {count}."}
                active_hold=pending_writeoffs.get(record["card_id"])
                if active_hold and kind not in ("writeoff","reject_writeoff") and (
                        card["status"]!="held" or (card["cost_cents"],card["location"],card.get("hold_key"))!=active_hold[1:]):
                    return {"ok":False,"events":count,"error":f"Pending write-off custody differs at event {count}."}
                serialized = _json(card)
                cards[unit_id] = (cost,hashlib.sha256(serialized.encode()).hexdigest())
                queued = next(outbox, None)
                outbox_count += 1
                if (not queued or queued["id"] != outbox_count or queued["event_id"] != count
                        or queued["card_id"] != record["card_id"] or queued["payload"] != serialized
                        or queued["created_at"] != record["created_at"]):
                    return {"ok": False, "events": count, "error": f"Outbox differs from audit event {count}"}
            if kind in ("request_writeoff", "reject_writeoff", "writeoff"):
                request = data["request"]
                if not _valid_writeoff(conn,record,requests,pending_writeoffs):
                    return {"ok":False,"events":count,"error":f"Write-off custody or approval differs at event {count}."}
                requests[request["id"]] = _digest(request)
            if kind in ("start_stocktake", "stocktake"):
                stocktake = data["stocktake"]
                counts[stocktake["id"]] = _digest(stocktake)
            if kind in ("sell", "return_sale"):
                sale_count += 1
                if not _valid_sale(conn,record):
                    return {"ok":False,"events":count,"error":f"Sale or refund evidence differs from this unit's custody or amount at event {count}."}
                expected_ref = (data["channel"], data["reference"], record["card_id"])
                found = conn.execute("SELECT channel,reference,card_id FROM sale_refs WHERE channel=? AND reference=?",
                                     expected_ref[:2]).fetchone()
                if not found or tuple(found) != expected_ref:
                    return {"ok": False, "events": count, "error": f"Sale reference differs from audit event {count}"}
        if pending_lot:
            return {"ok": False, "events": count, "error": "Receiving lot has no closing receipt"}
        if next(outbox, None) is not None:
            return {"ok": False, "events": count, "error": "Outbox contains an extra entry"}
        if sale_count != conn.execute("SELECT COUNT(*) FROM sale_refs").fetchone()[0]:
            return {"ok": False, "events": count, "error": "Sale reference count differs from audit events"}
        if not _matches_projection(conn.execute("SELECT * FROM cards"),cards,_card_snapshot,
                                   lambda card:(card["cost_cents"],_digest(card))):
            return {"ok": False, "events": count, "error": "Stock register differs from audit snapshots"}
        if not _matches_projection(conn.execute("SELECT * FROM writeoff_requests"), requests):
            return {"ok": False, "events": count, "error": "Write-off requests differ from audit snapshots"}
        if not _matches_projection(conn.execute("SELECT * FROM stocktakes"), counts, _stocktake):
            return {"ok": False, "events": count, "error": "Stocktakes differ from audit snapshots"}
        # Historical checkpoints created before the store-product catalogue have no projection.
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shop_products'").fetchone():
            for row in conn.execute("SELECT * FROM shop_products"):
                if products.pop(row["sku"],None) != _digest(sealed_packaging.product_snapshot(row)):
                    return {"ok": False, "events": count, "error": "Store product differs from audit snapshots"}
        if products:
            return {"ok": False, "events": count, "error": "Store product missing from catalog"}
        pickup_error = reservations.verify_open(conn)
        if pickup_error:
            return {"ok": False, "events": count, "error": pickup_error}
        import checkout
        import bot_pricing
        import artwork_review
        import buy_in_quotes
        import buy_in_deals
        import count_cases
        import fulfillment
        import label_issues
        import purchase_orders
        import shifts
        import store_credit
        checks=(sealed_packaging.verify,bot_pricing.verify,artwork_review.verify,buy_in_quotes.verify,buy_in_deals.verify,checkout.verify,shifts.verify,fulfillment.verify,purchase_orders.verify,
                label_issues.verify,store_credit.verify,count_cases.verify)
        for verify in checks:
            problem=verify(conn)
            if problem:
                return {"ok":False,"events":count,"error":problem}
        # SQLite's integrity_check examines pages and indexes but omits foreign keys.
        # An older import or external maintenance tool may have written with enforcement off.
        orphan=conn.execute("PRAGMA foreign_key_check").fetchone()
        if orphan:
            return {"ok":False,"events":count,"error":f"Broken reference from {orphan[0]} to {orphan[2]}."}
        return {"ok": True, "events": count, "error": None}
    except (KeyError, ValueError, TypeError):
        return {"ok": False, "events": count, "error": "Unreadable audit record"}
    finally:
        if owns_snapshot:
            conn.rollback()


def _printing(catalog_id):
    import catalog
    record = catalog.get(catalog_id)
    fields = {k:record[k] for k in _PRINTING_FIELDS}
    fields.update(catalog_id=record["id"],catalog_source=record["source"],catalog_revision=record["source_revision"])
    return fields


def _receive(conn, actor, p, at, *, intake=None, quote_cache=None, package_child=None):
    import consignment
    reference = _text(p, "reference", required=True)
    selected = _text(p, "catalog_id")
    printing = {}
    product_sku = _text(p, "product_sku")
    if product_sku:
        import products
        product = products.get(conn,product_sku)
        if selected or any(p.get(k) for k in ('cardmarket_id','cardladder_id','grading_company','grade','cert_number','finish','condition','set_name','number')):
            raise LedgerError("Use the product SKU for sealed items and accessories.")
        if p.get('kind',product['kind']) != product['kind'] or p.get('name',product['name']) != product['name']:
            raise LedgerError("Product details changed. Reopen the SKU before receiving it.",409)
        printing['product_sku'] = product['sku']
        p = {**p, 'name':product['name'], 'kind':product['kind']}
        if product['kind'] == 'sealed':
            import sealed_market
            sealed_market.check_language(conn,product,_text(p,'language'))
    if selected:
        printing = _printing(selected)
        if any(p.get(k) and p[k] != printing[k] for k in _PRINTING_FIELDS):
            raise LedgerError("The entered details differ from the selected printing. Select the printing again.",409)
        if p.get("cardmarket_id"):
            raise LedgerError("Receive this printing first, then match the Cardmarket product to its physical edition.")
        p = {**p,**printing}
    card = {k: _text(p, k) for k in ("set_name", "number", "condition", "language", "finish",
                                      "grading_company", "grade", "cert_number", "cardmarket_id", "cardladder_id")}
    kind = _text(p, "kind", "graded" if card["grading_company"] else "raw").lower()
    if kind not in ("raw", "graded") and not product_sku:
        raise LedgerError("Choose a card type or a registered store product.")
    if selected and kind == "raw" and not (card["finish"] and card["condition"]):
        raise LedgerError("Confirm the physical copy's finish and condition before receiving this printing.")
    if kind == "graded" and not (card["grading_company"] and card["grade"]):
        raise LedgerError("Enter the grading company and grade")
    if kind == "raw" and any(card[k] for k in ("grading_company", "grade", "cert_number")):
        raise LedgerError("Choose graded to record slab details")
    previous_cert = {}
    if card["cert_number"]:
        import receiving
        previous_cert = receiving.prior_certificate(conn,card)
    card.update(id=_id("TK"), name=_text(p, "name", required=True), kind=kind, raw_factor_bps=None,
                location=_text(p, "location", "Main store", required=True),
                cost_cents=_money(p, "cost_cents"), price_cents=_money(p, "price_cents"),
                status="in_stock", received_at=at, updated_at=at, priced_at=at,
                price_source="intake", market_as_of="")
    card.update(printing)
    stock_class, contract = consignment.intake_terms(p,card['cost_cents'],kind=kind)
    if stock_class:
        card['stock_class']=stock_class
    quote = {}
    if p.get('buy_in_quote_id'):
        import buy_in_quotes
        variant = _text(p,'buy_in_variant',limit=300)
        if variant:
            card['catalog_variant'] = variant
        quote['buy_in_quote'] = buy_in_quotes.evidence(conn, actor, _text(p,'buy_in_quote_id'), card,
                                                      receipt_cache=quote_cache if quote_cache is not None else {})
    columns = ", ".join(card)
    params = ", ".join(":" + k for k in card)
    try:
        conn.execute(f"INSERT INTO cards ({columns}) VALUES ({params})", card)
    except sqlite3.IntegrityError as exc:
        raise LedgerError("A card with that label or grading certificate is already in stock", 409) from exc
    event = _record(conn, actor, "package.created" if package_child else "receive",
                    {**(intake or {}), **(package_child or {}), **previous_cert, **quote,
                                              **({'consignment':contract} if contract else {}), "reference": reference,
                                              "cost_cents": card["cost_cents"]}, at, card)
    return {"card": card, "event_id": event}


def _available(conn, p):
    card = get_card(conn, _text(p, "card_id", required=True))
    if card["status"] != "in_stock":
        raise LedgerError(f"Card is {card['status'].replace('_',' ')}", 409)
    return card


def _link_catalog(conn,actor,p,at):
    card = _available(conn,p)
    if card["kind"] not in ("raw","graded"):
        raise LedgerError("Choose a card to link a printing.",409)
    printing = _printing(_text(p,"catalog_id",required=True))
    reason = _text(p,"reason",required=True,limit=600)
    if all(card[k] == v for k,v in printing.items()):
        raise LedgerError("This copy already uses that catalogue record.")
    changed_identity = (card["catalog_id"] not in (None, printing["catalog_id"]) or
                        any(card[k].casefold() != printing[k].casefold() for k in _PRINTING_FIELDS))
    if changed_identity and (card["cardmarket_id"] or card["cardladder_id"]):
        raise LedgerError("The copy has a price mapping for its recorded identity. Review and clear the old mapping before changing the printing.",409)
    previous = {k:card[k] for k in (*_PRINTING_FIELDS,*_CATALOG_COLUMNS)}
    conn.execute("""UPDATE cards SET name=:name,set_name=:set_name,number=:number,language=:language,
                 catalog_id=:catalog_id,catalog_source=:catalog_source,catalog_revision=:catalog_revision,
                 updated_at=:at WHERE id=:id""",dict(printing,at=at,id=card["id"]))
    refreshed = get_card(conn,card["id"])
    event = _record(conn,actor,"link_catalog",{"previous":previous,"reason":reason},at,refreshed)
    return {"card":refreshed,"event_id":event}


def _sell(conn, actor, p, at, *, held_for=None, till_line=False, barcode_allocation=None, scanned_stock_event=None):
    import shifts
    import consignment
    if held_for is None:
        card = _available(conn, p)
    else:
        card = get_card(conn, _text(p, "card_id", required=True))
        if not isinstance(held_for,str) or not held_for or card["status"] != "held" or card["hold_key"] != held_for:
            raise LedgerError("This copy is not held for this transaction", 409)
    amount = _money(p, "amount_cents", minimum=1)
    channel = _text(p, "channel", required=True)
    if card.get("service_listing_review") and (channel != "store" or actor["role"] == "system"):
        raise LedgerError("Review the serviced card's listings before recording a channel sale.", 409)
    reference = _text(p, "reference", required=True)
    reason = _text(p, "reason", limit=600)
    if any(k in p for k in ("barcode_allocation","identification","scanned_stock_event")):
        raise LedgerError("Submit scan or product allocation evidence through till checkout lines.")
    identification = {"identification":"copy_id"} if till_line else {}
    if barcode_allocation is not None:
        if not till_line or channel!="store" or held_for is not None:
            raise LedgerError("Scan the individual copy ID for this sale.",409)
        # Checkout revalidated every allocation under this same write transaction
        # before its first line could change physical availability.
        identification = {"identification":"product_code","barcode_allocation":barcode_allocation}
    if scanned_stock_event is not None:
        if not till_line:
            raise LedgerError("Record scan evidence through till checkout.")
        identification["scanned_stock_event"]=scanned_stock_event
    payment = {} if till_line else shifts.payment_context(conn,actor,p,channel)
    if "web_product" in p:
        evidence = p["web_product"]
        import web_product_orders
        if actor["role"] != "system" or not web_product_orders.valid_sale(conn,actor["id"],p,card):
            raise LedgerError("Use a verified product order to record a web quantity allocation.",403)
        identification["web_product"] = evidence
    variance = amount - card["price_cents"]
    if variance:
        if actor["role"] == "staff":
            raise LedgerError("A manager must record a sale at a different price", 403)
        if actor["role"] != "system" and not reason:
            raise LedgerError("Enter the reason for the price difference")
    try:
        conn.execute("INSERT INTO sale_refs VALUES (?,?,?)", (channel, reference, card["id"]))
    except sqlite3.IntegrityError as exc:
        raise LedgerError("This channel sale reference has already been recorded", 409) from exc
    conn.execute("UPDATE cards SET status='sold', hold_key=NULL, updated_at=? WHERE id=?", (at, card["id"]))
    card.update(status="sold", hold_key=None, updated_at=at)
    event = _record(conn, actor, "sell", {"amount_cents": amount, "reference": reference, "channel": channel,
                    "reason": reason, "price_cents": card["price_cents"], "cost_cents": card["cost_cents"],
                    "variance_cents": variance, **payment, **identification,
                    **consignment.sell_fields(conn,card,amount,channel,external=actor['role']=='system'),
                    **({"collected_hold":held_for} if held_for is not None else {})}, at, card)
    return {"card": card, "event_id": event}


def comparable_price_time(card, source):
    # The guide and the observed listings have independent publication clocks.
    switching = {card['price_source'],source} == {'cardmarket','cardmarket_listings'}
    return card['market_as_of'] if not switching else ''


def _price(conn, actor, p, at, *, approved_review=None, sealed_approval=None):
    card = _available(conn, p)
    amount = _money(p, "price_cents")
    reference = _text(p, "reference")
    source = _text(p, "source", "manual", required=True)
    if sealed_approval is not None:
        source, observed = "sealed_market", at
    elif actor["role"] == "system" or source in ("cardmarket", "cardladder", "cardmarket_listings"):
        if card["kind"] not in ("raw", "graded"):
            raise LedgerError("Store products use manual asking prices.")
        expected = "cardladder" if card["kind"] == "graded" else "cardmarket"
        provider = "cardmarket" if source == "cardmarket_listings" else source
        if provider != expected:
            raise LedgerError(f"This card uses the {expected} price source")
        if "expected_provider_id" in p and p["expected_provider_id"] != card[expected + "_id"]:
            raise LedgerError("The mapped product changed during the import", 409)
        if "mapping_event" in p:
            revision = conn.execute("SELECT COALESCE(MAX(id),0) FROM events WHERE card_id=? "
                                    "AND kind IN ('map_price_source','link_catalog','accept_catalog_mapping','service.returned','grading.corrected')", (card["id"],)).fetchone()[0]
            if p["mapping_event"] != revision:
                raise LedgerError("The pricing mapping changed during the import", 409)
        observed = _iso(_text(p, "as_of", required=True))
        if observed > at:
            raise LedgerError("Price timestamp is in the future")
        if comparable_price_time(card,source) and observed <= card["market_as_of"]:
            raise LedgerError("A price from this time or later is already recorded", 409)
        if approved_review is None:
            import pricing_control
            guarded = pricing_control.check_quote(conn,actor,card,p,observed,at)
            if guarded:
                return guarded
    else:
        source, observed = "manual", at
    old = card["price_cents"]
    conn.execute("UPDATE cards SET price_cents=?,price_source=?,market_as_of=?,priced_at=?,updated_at=? WHERE id=?",
                 (amount, source, observed, at, at, card["id"]))
    card.update(price_cents=amount, price_source=source, market_as_of=observed, priced_at=at, updated_at=at)
    event = _record(conn, actor, "price", {"old_price_cents": old, "price_cents": amount,
                    "source": source, "as_of": observed, "reference": reference,
                    **({"approved_review":approved_review} if approved_review else {}),
                    **({"sealed_approval":sealed_approval} if sealed_approval else {})}, at, card)
    return {"card": card, "event_id": event}


def _request_writeoff(conn, actor, p, at, *, held_for=None):
    if held_for is None:
        card = _available(conn, p)
        context = {}
    else:
        card = get_card(conn, _text(p,"card_id",required=True))
        if (not isinstance(held_for,str) or not re.fullmatch(r"transfer:TR-[0-9A-F]{16}",held_for)
                or card["status"] != "held" or card.get("hold_key") != held_for):
            raise LedgerError("This copy is not held on the investigated transfer.",409)
        context = {"transfer_id":held_for.removeprefix("transfer:")}
    request_id, reason = _id("WR"), _text(p, "reason", required=True, limit=600)
    conn.execute("INSERT INTO writeoff_requests"
                 "(id,card_id,reason,requested_by,requested_name,created_at,status) VALUES (?,?,?,?,?,?,'pending')",
                 (request_id, card["id"], reason, actor["id"], actor["name"], at))
    conn.execute("UPDATE cards SET status='held',updated_at=? WHERE id=?", (at, card["id"]))
    card.update(status="held", updated_at=at)
    request = dict(conn.execute("SELECT * FROM writeoff_requests WHERE id=?", (request_id,)).fetchone())
    event = _record(conn, actor, "request_writeoff", {"request": request, "reason": reason, **context}, at, card)
    return {"request": request, "card": card, "event_id": event}


def _map_price_source(conn, actor, p, at, evidence=None):
    card = _available(conn, p)
    if card["kind"] not in ("raw","graded"):
        raise LedgerError("Market card pricing is available for singles and graded cards.",409)
    field = "cardmarket_id" if card["kind"] == "raw" else "cardladder_id"
    provider_id = _text(p, "provider_id", card[field])
    reason = _text(p, "reason", required=True, limit=600)
    previous_factor = card["raw_factor_bps"]
    factor = p.get("raw_factor_bps", previous_factor if provider_id else None)
    if factor is not None:
        if card["kind"] != "raw" or not provider_id:
            raise LedgerError("Set a Cardmarket product ID on a raw copy to apply a benchmark percentage")
        if type(factor) is not int or not 1 <= factor <= 50000:
            raise LedgerError("Enter a benchmark percentage between 0.01% and 500%")
    if provider_id == card[field] and factor == previous_factor:
        raise LedgerError("The pricing mapping already has these settings")
    if field == "cardmarket_id" and provider_id and not re.fullmatch(r"[1-9][0-9]{0,11}", provider_id):
        raise LedgerError("Enter a numeric Cardmarket product ID")
    old = card[field]
    variant = card["catalog_variant"] if old == provider_id else None
    if evidence:
        variant = evidence["label"]
    conn.execute(f"UPDATE cards SET {field}=?, raw_factor_bps=?, market_as_of='', price_source='manual', updated_at=?, catalog_variant=? WHERE id=?",
                 (provider_id, factor, at, variant, card["id"]))
    card.update({field:provider_id, "raw_factor_bps":factor, "market_as_of":"", "price_source":"manual", "updated_at":at, "catalog_variant":variant})
    data = {"field":field, "previous_id":old, "provider_id":provider_id, "previous_factor_bps":previous_factor,
            "raw_factor_bps":factor, "reason":reason}
    if evidence:
        data["evidence"] = evidence
    event = _record(conn,actor,"accept_catalog_mapping" if evidence else "map_price_source",data,at,card)
    return {"card":card, "event_id":event}


def _accept_catalog_mapping(conn,actor,p,at):
    from catalog_mapping import reviewed
    card = _available(conn,p)
    evidence = reviewed(conn,actor,card,_text(p,"review_id",required=True))
    if card["kind"] != "raw" or card["cardmarket_id"]:
        raise LedgerError("Review the current copy and price mapping before continuing.",409)
    change = {"card_id":card["id"],"provider_id":evidence["cardmarket_id"],"reason":p.get("reason")}
    return _map_price_source(conn,actor,change,at,evidence=evidence)


def _resolve_writeoff(conn, actor, p, at):
    import consignment
    request_id = _text(p, "request_id", required=True).upper()
    row = conn.execute("SELECT * FROM writeoff_requests WHERE id=?", (request_id,)).fetchone()
    if row is None:
        raise LedgerError("Write-off request not found", 404)
    if row["status"] != "pending":
        raise LedgerError("Request already resolved", 409)
    if row["requested_by"] == actor["id"]:
        raise LedgerError("A second person must review this request", 403)
    approve = p.get("approve")
    if type(approve) is not bool:
        raise LedgerError("Choose approval or rejection")
    card = get_card(conn, row["card_id"])
    opening = conn.execute("""SELECT json_extract(data,'$.transfer_id') FROM events
        WHERE card_id=? AND kind='request_writeoff' AND json_extract(data,'$.request.id')=?""",
        (card['id'],request_id)).fetchone()
    transfer_id = opening[0] if opening else None
    expected_hold = "transfer:"+transfer_id if transfer_id else None
    if card["status"] != "held" or card.get("hold_key") != expected_hold:
        raise LedgerError("Card is no longer held for review", 409)
    resolution_reason = _text(p, "reason", required=bool(transfer_id), limit=600)
    decision = "approved" if approve else "rejected"
    status = "written_off" if approve else ("held" if transfer_id else "in_stock")
    remaining_hold = expected_hold if status == "held" else None
    conn.execute("UPDATE writeoff_requests SET status=?,resolved_by=?,resolved_name=?,resolved_at=?,resolution_reason=? WHERE id=?",
                 (decision, actor["id"], actor["name"], at, resolution_reason, request_id))
    conn.execute("UPDATE cards SET status=?,hold_key=?,updated_at=? WHERE id=?", (status, remaining_hold, at, card["id"]))
    card.update(status=status, hold_key=remaining_hold, updated_at=at)
    request = dict(conn.execute("SELECT * FROM writeoff_requests WHERE id=?", (request_id,)).fetchone())
    event = _record(conn, actor, "writeoff" if approve else "reject_writeoff",
                    {"request": request, "reference": request_id, "reason": row["reason"],
                     "resolution_reason": resolution_reason, "cost_cents": card["cost_cents"],
                     **({"consignment":consignment._terms_for(conn,card)} if approve and card.get('stock_class')=='consigned' else {}),
                     **({"transfer_id":transfer_id} if transfer_id else {})}, at, card)
    return {"request": request, "card": card, "event_id": event}


def _move(conn, actor, p, at):
    card = _available(conn, p)
    location = _text(p, "location", required=True)
    reason = _text(p, "reason", required=True, limit=600)
    old = card["location"]
    if shop_locations.key(old) == shop_locations.key(location):
        raise LedgerError("Choose a different destination")
    conn.execute("UPDATE cards SET location=?,updated_at=? WHERE id=?", (location, at, card["id"]))
    card.update(location=location, updated_at=at)
    event = _record(conn, actor, "move", {"from_location": old, "location": location, "reason": reason}, at, card)
    return {"card": card, "event_id": event}


def _expected(conn, location, paid=None):
    if paid is None:
        import fulfillment
        paid = fulfillment.paid_in_custody(conn,location)
    owned_here = {r["id"] for r in conn.execute(
        "SELECT id FROM cards WHERE location IN (SELECT value FROM json_each(?)) AND status IN ('held','in_stock') "
        "AND (hold_key IS NULL OR (hold_key NOT GLOB 'transfer:*' AND hold_key NOT GLOB 'service:*'))",
        (shop_locations.matching(conn,location),)
    )}
    return sorted(owned_here.union(paid))


def _count_result(count,event,payload):
    if payload.get('compact_result') is True:
        # The complete opening and closing lists stay in the immutable event
        # and paged report. A phone only needs counts and the ID after saving.
        summary = {k:v for k,v in count.items() if k not in _COUNT_ARRAYS}
        summary.update({k+'_count':len(count[k]) for k in _COUNT_ARRAYS})
        return {'stocktake':summary,'event_id':event}
    return {'stocktake':count,'event_id':event}


def _start_stocktake(conn, actor, p, at):
    import fulfillment
    location = _text(p, "location", required=True)
    reference = _text(p, "reference")
    last = conn.execute("SELECT COALESCE(MAX(id),0) FROM events").fetchone()[0]
    paid = fulfillment.paid_in_custody(conn,location)
    expected = _expected(conn,location,paid)
    count_id = _id("CT")
    conn.execute("INSERT INTO stocktakes"
                 "(id,location,reference,status,created_at,created_by,created_name,start_event,expected_ids) "
                 "VALUES (?,?,?,'open',?,?,?,?,?)",
                 (count_id, location, reference, at, actor["id"], actor["name"], last, _json(expected)))
    count = _stocktake(conn.execute("SELECT * FROM stocktakes WHERE id=?", (count_id,)).fetchone())
    evidence = {"stocktake":count}
    if paid:
        evidence["paid_awaiting_handover_ids"] = paid
    event = _record(conn, actor, "start_stocktake", evidence, at)
    return _count_result(count,event,p)


def _finish_stocktake(conn, actor, p, at):
    import count_scans
    import fulfillment
    count_id = _text(p, "stocktake_id", required=True).upper()
    row = conn.execute("SELECT * FROM stocktakes WHERE id=?", (count_id,)).fetchone()
    if not row:
        raise LedgerError("Stocktake not found", 404)
    if row["status"] != "open":
        raise LedgerError("Stocktake has already been completed", 409)
    values = p.get("card_ids")
    if not isinstance(values, list) or len(values) > 100000:
        raise LedgerError("Provide a list of scanned card IDs")
    values = count_scans.for_finish(conn,count_id,values,p)
    seen, duplicates = set(), set()
    for val in values:
        scan = _text({"id": val}, "id", required=True, limit=80).upper()
        if scan in seen:
            duplicates.add(scan)
        seen.add(scan)
    expected = set(json.loads(row["expected_ids"]))
    paid = set(fulfillment.paid_in_custody(conn,row["location"]))
    current = set(_expected(conn,row["location"],paid))
    # Cards received, sold, written off, returned or moved while counting require
    # separate review. A paid online sale awaiting physical handover leaves the copy present.
    relevant = expected | current | seen
    changed = count_scans.physical_changes(conn,row["start_event"],row["location"],relevant,paid)
    # Direct or channel-confirmed handovers can change physical custody without an
    # additional sale or stock publication. The opening snapshot remains immutable.
    changed.update(expected.symmetric_difference(current))
    import stocktake_quantities
    covered, quantities = stocktake_quantities.closing(conn,row,seen,changed)
    missing = sorted(expected - seen - changed - covered)
    differences = [q['sku'] for q in quantities if q['difference']]
    if differences:
        conn.execute('UPDATE stocktakes SET quantity_skus=? WHERE id=?',(_json(differences),count_id))
    unexpected = sorted(seen - expected - changed)
    conn.execute("UPDATE stocktakes SET status='completed',completed_at=?,completed_by=?,completed_name=?,"
                 "card_ids=?,missing_ids=?,unexpected_ids=?,duplicate_ids=?,changed_ids=? WHERE id=?",
                 (at, actor["id"], actor["name"], _json(sorted(seen)), _json(missing), _json(unexpected),
                  _json(sorted(duplicates)), _json(sorted(changed)), count_id))
    count = _stocktake(conn.execute("SELECT * FROM stocktakes WHERE id=?", (count_id,)).fetchone())
    evidence = {"stocktake": count}
    if quantities:
        evidence['quantity_counts'] = quantities
    event = _record(conn, actor, "stocktake", evidence, at)
    return _count_result(count,event,p)


def _count_now(conn, actor, p, at):
    start = _start_stocktake(conn, actor, p, at)
    return _finish_stocktake(conn, actor, dict(p, stocktake_id=start["stocktake"]["id"]), at)


def _handler(module, method):
    # Each domain uses the same transaction. Bind after ledger initialization to avoid circular imports.
    def execute(conn,actor,payload,at):
        return getattr(importlib.import_module(module),method)(conn,actor,payload,at)
    return execute


_MANAGERS = {"owner", "manager"}
_TEAM = _MANAGERS | {"staff"}
_COMMANDS = {
    "correct_grading": (_TEAM, _handler("card_service","correct_grading")),
    "send_card_service": (_MANAGERS, _handler("card_service","send")),
    "receive_card_service": (_MANAGERS, _handler("card_service","receive")),
    "approve_service_listings": (_MANAGERS, _handler("channel_service_review","approve")),
    "classify_stock": (_MANAGERS, _handler("consignment","classify")),
    "return_consignment": (_MANAGERS, _handler("consignment","handover")),
    "record_consignment_payout": (_MANAGERS, _handler("consignment","payout")),
    "record_consignment_repayment": (_MANAGERS, _handler("consignment","repayment")),
    "receive": (_TEAM, _receive), "sell": (_TEAM | {"system"}, _sell),
    "agent_receive_copy": ({"system"}, _receive),
    "receive_lot": (_TEAM, _handler("receiving","receive_lot")),
    "request_label_print": (_TEAM, _handler("label_issues","request")),
    "record_late_stocktake": (_TEAM, _handler("count_scans","record_late")),
    "open_purchase_order": (_MANAGERS, _handler("purchase_orders","open_order")),
    "receive_purchase_order": (_TEAM, _handler("purchase_orders","receive_order")),
    "cancel_purchase_lines": (_MANAGERS, _handler("purchase_orders","cancel_lines")),
    "release_cardmarket_holds": (_MANAGERS, _handler("cardmarket_seller","release_holds")),
    "return_transfer": (_TEAM, _handler("transfers","return_to_source")),
    "send_transfer": (_TEAM, _handler("transfers","send")),
    "receive_transfer": (_TEAM, _handler("transfers","receive")),
    "flag_transfer": (_TEAM, _handler("transfers","flag")),
    "investigate_transfer": (_TEAM, _handler("transfers","investigate")),
    "set_pricing_rule": (_MANAGERS, _handler("pricing_control","set_rule")),
    "recheck_listing": (_MANAGERS, _handler("channel_stock","request_recheck")),
    "review_market_price": (_MANAGERS, _handler("pricing_control","decide")),
    "receive_trade_in": (_MANAGERS, _handler("store_credit","receive_trade_in")),
    "set_buy_in_rates": (_MANAGERS, _handler("buy_in_deals","set_rates")),
    "settle_buy_in": (_TEAM, _handler("buy_in_deals","settle")),
    "replace_credit": (_MANAGERS, _handler("store_credit","replace_credit")),
    "enable_fulfillment": (_MANAGERS, _handler("fulfillment","enable")),
    "set_parcel_rates": (_MANAGERS, _handler("parcel_rates","save")),
    "work_fulfillment": (_TEAM, _handler("fulfillment","work")),
    "open_shift": (_TEAM, _handler("shifts","open_shift")),
    "cash_movement": (_TEAM, _handler("shifts","cash_movement")),
    "close_shift": (_TEAM, _handler("shifts","close_shift")),
    "checkout": (_TEAM, _handler("checkout","record")),
    "save_product": (_MANAGERS, _handler("products","save")),
    "link_sealed_market": (_MANAGERS, _handler("sealed_market","link")),
    "approve_sealed_price": (_MANAGERS, _handler("sealed_market","approve")),
    "open_package": (_TEAM, _handler("sealed_packaging","open_package")),
    "reserve_pickup": (_TEAM, _handler("reservations","reserve")),
    "cancel_pickup": (_TEAM, _handler("reservations","cancel")),
    "expire_pickup": (_TEAM | {"system"}, _handler("reservations","expire")),
    "release_shopify_holds": (_MANAGERS, _handler("shopify_channel","release_holds")),
    "map_web_product": (_MANAGERS, _handler("web_product_orders","save")),
    "release_woo_holds": (_MANAGERS, _handler("woocommerce_orders","release_holds")),
    "review_stocktake_case": (_TEAM, _handler("count_cases","review")),
    "scan_stocktake": (_TEAM, _handler("count_scans","record")),
    "reconcile_processor": (_MANAGERS,_handler("weekly_close","compare")),
    "count_sku_quantity": (_TEAM, _handler("stocktake_quantities","record")),
    "price": (_MANAGERS | {"system"}, _price), "move": (_TEAM, _move),
    "map_price_source": (_MANAGERS, _map_price_source),
    "link_catalog": (_MANAGERS, _link_catalog), "accept_catalog_mapping": (_MANAGERS, _accept_catalog_mapping),
    "request_writeoff": (_TEAM, _request_writeoff), "resolve_writeoff": (_MANAGERS, _resolve_writeoff),
    "start_stocktake": (_TEAM, _start_stocktake),
    "finish_stocktake": (_TEAM, _finish_stocktake), "stocktake": (_TEAM, _count_now),
}


def _actor(actor):
    if not isinstance(actor, dict):
        raise LedgerError("An authenticated operator is required", 403)
    return {key: _text(actor, key, required=True) for key in ("id", "name", "role")}


def append_admin_event(conn, actor, kind, data, *, at=None):
    """Append an auxiliary event in the same transaction as its domain mutation."""
    if not conn.in_transaction:
        raise ValueError("An active transaction is required for an administrative event")
    actor = _actor(actor)
    if not isinstance(kind, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", kind):
        raise ValueError("Invalid administrative event kind")
    if kind in set(_COMMANDS) | {"writeoff", "reject_writeoff", "return_sale", "credit.restore"}:
        raise ValueError("Reserved stock event kind")
    if not isinstance(data, dict):
        raise ValueError("Event data must be an object")
    return _record(conn, actor, kind, data, at or _now())


def run(conn, actor, action, payload, key):
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = run_in_transaction(conn, actor, action, payload, key)
        conn.commit()
        return result
    except BaseException:
        conn.rollback()
        raise


def run_in_transaction(conn, actor, action, payload, key, *, held_for=None):
    """Perform one retryable command inside the caller's stock transaction."""
    if not conn.in_transaction:
        raise ValueError("A stock transaction must be open")
    actor = _actor(actor)
    if action == "return_sale":
        raise LedgerError(FINAL_SALE_MESSAGE, 410)
    if not isinstance(action, str) or action not in _COMMANDS:
        raise LedgerError("Unknown stock action")
    roles, handler = _COMMANDS[action]
    if actor["role"] not in roles:
        raise LedgerError("This action requires a different role", 403)
    if held_for is not None and (action != "sell" or actor["role"] != "system" or
                                 not isinstance(held_for,str) or not held_for.startswith("order:")):
        raise LedgerError("Only a linked channel order may consume this hold", 403)
    if not isinstance(payload, dict):
        raise LedgerError("Expected a stock action object")
    key = _text({"key": key}, "key", required=True, limit=255)
    try:
        digest = _digest({"action": action, "payload": payload})
    except (ValueError, TypeError):
        raise LedgerError("Invalid stock action payload")
    prior = conn.execute("SELECT digest,response FROM commands WHERE actor_id=? AND key=?",
                         (actor["id"], key)).fetchone()
    if prior:
        if prior["digest"] != digest:
            raise LedgerError("This request key is already in use for a different transaction", 409)
        return json.loads(prior["response"])
    if action in ('sell','move','request_writeoff','send_card_service','receive_card_service') and 'expected_stock_event' in payload:
        import checkout
        checkout.require_stock_revision(conn,_text(payload,'card_id',required=True).upper(),payload['expected_stock_event'])
    response = (handler(conn, actor, payload, _now(), held_for=held_for) if held_for is not None
                else handler(conn, actor, payload, _now()))
    conn.execute("INSERT INTO commands VALUES (?,?,?,?)", (actor["id"], key, digest, _json(response)))
    return response


def accounting_rows(conn, start_at=None, end_at=None):
    """Item-level financial movements. Gross amounts are recorded tenders, before fees or tax allocation."""
    import vat_report
    result = []
    sql = """SELECT events.*, u.card_id transferred_unit FROM events LEFT JOIN rafchu_units u
              ON u.card_id=events.card_id AND events.kind='receive'
              WHERE kind IN ('receive','rafchu.return','sell','writeoff','return_sale','package.opened','package.created',
              'return_consignment','consignment.payout','consignment.repayment','classify_stock')"""
    params = []
    if start_at is not None:
        sql += " AND created_at>=?"
        params.append(start_at)
    if end_at is not None:
        sql += " AND created_at<?"
        params.append(end_at)
    for row in conn.execute(sql + " ORDER BY id", params):
        event = _event_dict(row)
        data, kind = event["data"], event["kind"]
        if row["transferred_unit"]:
            kind = "rafchu.receive"
        if kind in ('consignment.payout','consignment.repayment'):
            paid=data['amount_cents'] if kind=='consignment.payout' else -data['amount_cents']
            result.append(dict(event_id=event['id'],created_at=event['created_at'],kind=kind,currency='EUR',
                stock_class='consigned',gross_cents=0,cost_cents=0,inventory_delta_cents=0,quantity_delta=0,
                owner_paid_cents=paid,owner_balance_delta_cents=-paid,consignor_ref=data['consignor_ref'],
                tender_method=data.get('tender_method',''),shift_id=data.get('shift_id',''),till_name=data.get('till_name',''),
                reference=data['reference'],actor_id=event['actor_id'],actor_name=event['actor_name'],actor_role=event['actor_role']))
            continue
        card = data["card"]
        units = 0 if kind=='classify_stock' else (1 if kind in ("receive", "rafchu.receive", "return_sale", "package.created") else -1)
        gross = data.get("amount_cents", 0)
        if kind == "return_sale":
            gross = -gross
        result.append({
            "event_id": event["id"], "created_at": event["created_at"], "kind": kind, "card_id": card["id"],
            "name": card["name"], "set_name": card["set_name"], "currency": "EUR", "location": card["location"],
            "channel": data.get("channel", ""), "reference": data.get("reference",""), "actor_id": event["actor_id"],
            "actor_name": event["actor_name"], "actor_role": event["actor_role"], "cost_cents": card["cost_cents"],
            "gross_cents": gross, "inventory_delta_cents": units * card["cost_cents"], "quantity_delta": units,
            "refund_tenders":data.get("refund_tenders",[]),
            "tender_method": data.get("tender_method",""), "shift_id": data.get("shift_id",""),
            "till_name": data.get("till_name",""), "product_sku":card.get("product_sku",""),
            "notes": data.get("reason", ""), "supplier": data.get("supplier",""), "lot_id": data.get("lot_id",""),
            "parent_card_id": data.get("parent_id") if kind == "package.created" else None,
            "package_opening_event": event["id"] if kind == "package.opened" else data.get("opening_event"),
            "owner_balance_delta_cents":data.get("consignment",{}).get("owner_due_cents"),
            **vat_report.fields(data,kind),
        })
    return result
