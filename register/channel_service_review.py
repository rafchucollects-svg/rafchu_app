"""Require a review of online listing details when a physical service changes the card."""
import ledger


def available(card):
    return card['status'] == 'in_stock' and not card.get('service_listing_review')


def approve(db, actor, payload, at):
    card = ledger._available(db, payload)
    service_id = ledger._text(payload, 'service_id', required=True)
    if card.get('service_listing_review') != service_id:
        raise ledger.LedgerError('The listing review changed. Reopen the current copy record.', 409)
    reference = ledger._text(payload, 'reference', required=True, limit=200)
    db.execute('UPDATE cards SET service_listing_review=NULL,updated_at=? WHERE id=?', (at, card['id']))
    card.update(service_listing_review=None, updated_at=at)
    correction = service_id.startswith('GC-')
    kind = 'grading.listings_reviewed' if correction else 'service.listings_reviewed'
    details = {'correction_id' if correction else 'service_id':service_id, 'reference':reference}
    event_id = ledger._record(db, actor, kind, details, at, card)
    return dict(card=card, service_id=service_id, event_id=event_id)
