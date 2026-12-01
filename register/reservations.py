"""Time-limited pickup reservations. References identify customers' pickups; copies stay on premises."""
import json
import re
from datetime import datetime, timedelta, timezone

import ledger
import stock_holds


MAX_COPIES = 100
MAX_HOURS = 30 * 24
_OPEN_ROWS = """
    SELECT o.id AS opening_event, o.data AS opening, o.actor_name AS creator, o.created_at AS opened_at,
           c.data AS closing, c.actor_name AS closer, c.created_at AS closed_at
    FROM events o LEFT JOIN events c
      ON c.kind='pickup.close' AND json_extract(c.data,'$.pickup_id')=json_extract(o.data,'$.pickup_id')
    WHERE o.kind='pickup.open'
"""


def init_db(db):
    db.executescript("""
        CREATE UNIQUE INDEX IF NOT EXISTS unique_pickup_open ON events(json_extract(data,'$.pickup_id'))
            WHERE kind='pickup.open';
        CREATE UNIQUE INDEX IF NOT EXISTS unique_pickup_close ON events(json_extract(data,'$.pickup_id'))
            WHERE kind='pickup.close';
        CREATE INDEX IF NOT EXISTS pickup_reference ON events(json_extract(data,'$.reference') COLLATE NOCASE)
            WHERE kind='pickup.open';
        CREATE INDEX IF NOT EXISTS pickup_expiry ON events(json_extract(data,'$.expires_at'))
            WHERE kind='pickup.open';
        CREATE INDEX IF NOT EXISTS pickup_opened ON events(id) WHERE kind='pickup.open';
        CREATE INDEX IF NOT EXISTS card_hold_ownership ON cards(hold_key) WHERE hold_key IS NOT NULL;
    """)


def _id(raw):
    if not isinstance(raw,str) or not re.fullmatch(r"PU-[0-9A-F]{16}", raw.strip().upper()):
        raise ledger.LedgerError("Choose a valid pickup reservation.")
    return raw.strip().upper()


def _hold_key(pickup_id):
    return "pickup:" + pickup_id


def _parse_time(value):
    return datetime.fromisoformat(value.replace("Z","+00:00"))


def _reservation(row, now):
    opened = json.loads(row["opening"])
    closed = json.loads(row["closing"]) if row["closing"] else {}
    return {
        "id":opened["pickup_id"], "reference":opened["reference"], "card_ids":opened["card_ids"],
        "total_cents":opened["total_cents"], "count":len(opened["card_ids"]),
        "expires_at":opened["expires_at"], "created_at":row["opened_at"], "created_by":row["creator"],
        "status":closed.get("status","open"), "is_overdue":not closed and opened["expires_at"] <= now,
        "closed_at":row["closed_at"], "closed_by":row["closer"], "reason":closed.get("reason",""),
        "receipt_id":closed.get("receipt_id"),
    }


def _row(db, pickup_id):
    row = db.execute(_OPEN_ROWS + " AND json_extract(o.data,'$.pickup_id')=?",(_id(pickup_id),)).fetchone()
    if not row:
        raise ledger.LedgerError("Pickup reservation not found.",404)
    return row


def _open(db, pickup_id, at):
    item = _reservation(_row(db,pickup_id),at)
    if item["status"] != "open":
        raise ledger.LedgerError("This pickup was already " + item["status"] + ".",409)
    return item


def reserve(db, actor, payload, at):
    reference = ledger._text(payload,"reference",required=True,limit=100)
    hours = payload.get("hours",24)
    if type(hours) is not int or not 1 <= hours <= MAX_HOURS:
        raise ledger.LedgerError("Choose a pickup duration from 1 to 720 hours.")
    cards = payload.get("card_ids")
    if not isinstance(cards,list) or not 1 <= len(cards) <= MAX_COPIES:
        raise ledger.LedgerError("Select between 1 and 100 copies for pickup.")
    ids = []
    for value in cards:
        if not isinstance(value,str) or not re.fullmatch(ledger.SKU_PATTERN,value.strip().upper()):
            raise ledger.LedgerError("Scan a valid copy ID.")
        ids.append(value.strip().upper())
    if len(set(ids)) != len(ids):
        raise ledger.LedgerError("A copy was scanned more than once.",409)
    existing = db.execute(_OPEN_ROWS + " AND json_extract(o.data,'$.reference')=? COLLATE NOCASE AND c.id IS NULL LIMIT 1",
                          (reference,)).fetchone()
    if existing:
        raise ledger.LedgerError("An open pickup already uses this reference.",409)

    pickup_id = ledger._id("PU")
    cutoff = _parse_time(at) + timedelta(hours=hours)
    expires_at = cutoff.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00","Z")
    detail = {"pickup_id":pickup_id, "reference":reference, "expires_at":expires_at}
    event_ids, total = [], 0
    for card_id in ids:
        line = stock_holds.hold_copy(db,actor,card_id,_hold_key(pickup_id),at,"pickup.hold",detail)
        event_ids.append(line["event_id"])
        total += line["card"]["price_cents"]
    number = ledger._record(db,actor,"pickup.open",dict(detail,card_ids=ids,hold_events=event_ids,
                                                        total_cents=total),at)
    return {"pickup":get_pickup(db,pickup_id,at),"event_id":number}


def _close(db, actor, pickup, status, at, reason="", receipt_id=None):
    detail = {"pickup_id":pickup["id"],"reference":pickup["reference"],"status":status,"reason":reason}
    if receipt_id is not None:
        detail["receipt_id"] = receipt_id
    return ledger._record(db,actor,"pickup.close",detail,at)


def _release(db, actor, pickup, at, status, reason):
    detail = {"pickup_id":pickup["id"],"reference":pickup["reference"],"reason":reason}
    for card_id in pickup["card_ids"]:
        stock_holds.release_copy(db,actor,card_id,_hold_key(pickup["id"]),at,"pickup.release",detail)
    number = _close(db,actor,pickup,status,at,reason)
    return {"pickup":get_pickup(db,pickup["id"],at),"event_id":number}


def cancel(db, actor, payload, at):
    pickup = _open(db,payload.get("reservation_id"),at)
    reason = ledger._text(payload,"reason",required=True,limit=600)
    return _release(db,actor,pickup,at,"cancelled",reason)


def expire(db, actor, payload, at):
    pickup = _open(db,payload.get("reservation_id"),at)
    if not pickup["is_overdue"]:
        raise ledger.LedgerError("The pickup deadline has not passed.",409)
    return _release(db,actor,pickup,at,"expired","Pickup deadline passed")


def expire_due(db, maximum=100):
    """Run through the same replay-safe action as an explicit staff release."""
    if type(maximum) is not int or not 1 <= maximum <= 1000:
        raise ValueError("Expiry batch size must be 1–1000")
    now = ledger._now()
    rows = db.execute(_OPEN_ROWS + """ AND c.id IS NULL AND json_extract(o.data,'$.expires_at')<=?
        ORDER BY json_extract(o.data,'$.expires_at'),o.id LIMIT ?""",(now,maximum)).fetchall()
    completed = 0
    actor = {"id":"system:pickup-expiry","name":"Pickup expiry","role":"system"}
    for row in rows:
        pickup_id = json.loads(row["opening"])["pickup_id"]
        try:
            ledger.run(db,actor,"expire_pickup",{"reservation_id":pickup_id},"expire:"+pickup_id)
            completed += 1
        except ledger.LedgerError as err:
            # A cashier can cancel/release the group between selection and our transaction.
            if err.status != 409 or _reservation(_row(db,pickup_id),now)["status"] == "open":
                raise
    return completed


def collection(db, pickup_id, basket_ids, at):
    """Validate all reserved copies before any sale in the transaction."""
    pickup = _open(db,pickup_id,at)
    if pickup["is_overdue"]:
        raise ledger.LedgerError("The pickup deadline passed. Release the expired reservation.",409)
    if not set(pickup["card_ids"]).issubset(basket_ids):
        raise ledger.LedgerError("Scan every reserved copy before completing pickup.",409)
    return pickup


def collected(db, actor, pickup, receipt_id, at):
    _close(db,actor,pickup,"collected",at,receipt_id=receipt_id)


def list_pickups(db, query="", status="open", before=None):
    search = ledger._text({"query":query},"query",limit=100)
    clauses, args = [], []
    if status == "open":
        clauses.append("c.id IS NULL")
    elif status == "closed":
        clauses.append("c.id IS NOT NULL")
    elif status != "all":
        raise ledger.LedgerError("Choose open, closed or all pickup reservations.")
    if search:
        clauses.append("(instr(lower(json_extract(o.data,'$.reference')),lower(?))>0 OR json_extract(o.data,'$.pickup_id')=?)")
        args.extend((search,search.upper()))
    if before not in (None,""):
        if not re.fullmatch(r"[1-9][0-9]{0,17}",str(before)):
            raise ledger.LedgerError("Use a valid pickup cursor.")
        clauses.append("o.id<?")
        args.append(int(before))
    where = "".join(" AND " + clause for clause in clauses)
    rows = db.execute(_OPEN_ROWS + where + " ORDER BY o.id DESC LIMIT 26",args).fetchall()
    now = ledger._now()
    return {"pickups":[_reservation(row,now) for row in rows[:25]],
            "before":rows[24]["opening_event"] if len(rows)>25 else None}


def get_pickup(db, pickup_id, at=None):
    row = _row(db,pickup_id)
    pickup = _reservation(row,at or ledger._now())
    event_ids = json.loads(row["opening"])["hold_events"]
    sql = "SELECT data FROM events WHERE kind='pickup.hold' AND id IN (" + ",".join("?" for _ in event_ids) + ") ORDER BY id"
    items = []
    for saved in db.execute(sql,event_ids):
        data = json.loads(saved["data"])
        card = data["card"]
        if data["pickup_id"] != pickup["id"] or card["hold_key"] != _hold_key(pickup["id"]):
            raise ledger.LedgerError("The pickup lines differ from their hold records.",409)
        items.append({key:card[key] for key in ("id","name","set_name","number","language","finish","condition",
                                                "grading_company","grade","price_cents","location")})
    if [item["id"] for item in items] != pickup["card_ids"] or sum(i["price_cents"] for i in items) != pickup["total_cents"]:
        raise ledger.LedgerError("The pickup copies differ from their original hold.",409)
    return dict(pickup,items=items)


def verify_open(db):
    """Check active pickup groups against their held physical copies in the existing audit snapshot."""
    expected = {}
    for row in db.execute(_OPEN_ROWS + " AND c.id IS NULL"):
        pickup = json.loads(row["opening"])
        token = _hold_key(pickup["pickup_id"])
        for card_id in pickup["card_ids"]:
            if card_id in expected:
                return "A copy is assigned to more than one open pickup"
            expected[card_id] = token
    # Historical read-only backups can be verified before their first schema migration.
    if "hold_key" not in {col["name"] for col in db.execute("PRAGMA table_info(cards)")}:
        return "Pickup ownership is missing from the stock register" if expected else None
    actual = {row["id"]:row["hold_key"] for row in db.execute(
        "SELECT id,hold_key FROM cards WHERE status='held' AND hold_key LIKE 'pickup:%'"
    )}
    if actual != expected:
        return "Open pickup reservations differ from held copies"
    return None
