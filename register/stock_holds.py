"""Source-owned card holds. Call only inside the source workflow's ledger transaction."""
import re

import ledger


def _validate(db, hold_key, kind):
    if not db.in_transaction:
        raise RuntimeError("A stock hold needs a ledger transaction")
    if not isinstance(hold_key, str) or not re.fullmatch(
            r"(?:pickup:PU-[0-9A-F]{16}|transfer:TR-[0-9A-F]{16}|service:SV-[0-9A-F]{16}|order:[A-Za-z0-9][A-Za-z0-9_.:-]{0,139})", hold_key):
        raise ledger.LedgerError("Invalid stock hold ownership.")
    namespace = hold_key.split(":", 1)[0]
    if not isinstance(kind, str) or not re.fullmatch(namespace + r"\.[a-z][a-z0-9_.-]{0,56}", kind):
        raise ledger.LedgerError("Stock hold event differs from its owner.")


def hold_copy(db, actor, card_id, hold_key, at, kind, details):
    _validate(db, hold_key, kind)
    card = ledger._available(db, {"card_id":card_id})
    if hold_key.startswith('order:') and card.get('service_listing_review'):
        raise ledger.LedgerError("Review this serviced copy's listings before accepting a channel order.",409)
    if card.get("hold_key") is not None:
        raise ledger.LedgerError("This copy already has a stock hold.", 409)
    db.execute("UPDATE cards SET status='held',hold_key=?,updated_at=? WHERE id=?", (hold_key, at, card["id"]))
    card.update(status="held", hold_key=hold_key, updated_at=at)
    number = ledger._record(db, actor, kind, dict(details,hold_key=hold_key), at, card)
    return {"card":card, "event_id":number}


def release_copy(db, actor, card_id, hold_key, at, kind, details):
    _validate(db, hold_key, kind)
    card = ledger.get_card(db, card_id)
    if card["status"] != "held" or card.get("hold_key") != hold_key:
        raise ledger.LedgerError("This copy is no longer held for this transaction.", 409)
    db.execute("UPDATE cards SET status='in_stock',hold_key=NULL,updated_at=? WHERE id=?", (at, card["id"]))
    card.update(status="in_stock", hold_key=None, updated_at=at)
    number = ledger._record(db, actor, kind, dict(details,hold_key=hold_key), at, card)
    return {"card":card, "event_id":number}
