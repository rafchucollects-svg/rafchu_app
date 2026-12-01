"""Off-site grading and repair custody for individually identified physical cards."""
import json
import re
import sqlite3

import checkout
import ledger
import pricing_control
import receiving
import stock_holds


SERVICE_ID = r'SV-[0-9A-F]{16}'
CORRECTION_ID = r'GC-[0-9A-F]{16}'
PROFILE = ('kind', 'condition', 'grading_company', 'grade', 'cert_number')
SNAPSHOT = (*PROFILE, 'location', 'price_cents')
PAGE_SIZE = 40


def init_db(db):
    for name, kind in (('dispatch', 'service.sent'), ('receipt', 'service.returned')):
        db.execute(f"""CREATE UNIQUE INDEX IF NOT EXISTS service_{name}_id
            ON events(json_extract(data,'$.service_id')) WHERE kind='{kind}'""")


def _before(card):
    return {key: card[key] for key in SNAPSHOT}


def _profile(payload, prior_condition=''):
    kind = ledger._text(payload, 'kind', required=True)
    if kind not in ('raw', 'graded'):
        raise ledger.LedgerError('Choose raw or graded for the returned card.')
    result = dict(kind=kind, condition=ledger._text(payload, 'condition', prior_condition if kind == 'graded' else '',
                                                     required=kind == 'raw'))
    for key in ('grading_company', 'grade', 'cert_number'):
        result[key] = ledger._text(payload, key, required=kind == 'graded' and key != 'cert_number')
    if kind == 'raw' and any(result[key] for key in ('grading_company', 'grade', 'cert_number')):
        raise ledger.LedgerError('Choose graded to record slab details.')
    return result


def send(db, actor, p, at):
    card = ledger._available(db, p)
    if card['kind'] not in ('raw', 'graded') or card.get('product_sku'):
        raise ledger.LedgerError('Choose an individual raw or graded card.', 409)
    service_type = ledger._text(p, 'service_type', required=True)
    if service_type not in ('grading', 'repair'):
        raise ledger.LedgerError('Choose grading or repair.')
    service_id = ledger._id('SV')
    details = dict(service_id=service_id, service_type=service_type, provider=ledger._text(p, 'provider', required=True),
                   reference=ledger._text(p, 'reference', required=True), notes=ledger._text(p, 'notes', limit=600),
                   before=_before(card))
    movement = stock_holds.hold_copy(db, actor, card['id'], 'service:' + service_id, at, 'service.sent', details)
    return dict(movement, service_id=service_id)


def _returned_fields(card, profile, location, price, service_id, at):
    changed = any(card[key] != profile[key] for key in PROFILE)
    fields = dict(profile, location=location, price_cents=price, price_source='manual', market_as_of=at, priced_at=at)
    if changed:
        fields.update(cardmarket_id='', cardladder_id='', raw_factor_bps=None,
                      service_listing_review=service_id)
    return fields, changed


def _corrected_fields(payload, correction_id, at):
    fields = {key: ledger._text(payload, key, required=key != 'cert_number')
              for key in ('grading_company', 'grade', 'cert_number')}
    if not any(c.isalpha() for c in fields['grading_company']) or not any(c.isalnum() for c in fields['grade']):
        raise ledger.LedgerError('Enter the grading company and grade printed on the slab.')
    return dict(fields, kind='graded', condition='', cardmarket_id='', cardladder_id='', raw_factor_bps=None,
                price_source='manual', market_as_of='', service_listing_review=correction_id, updated_at=at)


def correct_grading(db, actor, payload, at):
    card = ledger._available(db, payload)
    checkout.require_stock_revision(db, card['id'], payload.get('expected_stock_event'))
    if card['kind'] != 'raw' or card.get('product_sku') or card.get('hold_key'):
        raise ledger.LedgerError('Choose an available individual card currently recorded as ungraded.', 409)
    correction_id = ledger._id('GC')
    fields = _corrected_fields(payload, correction_id, at)
    previous = receiving.prior_certificate(db, dict(fields, id=card['id']))
    try:
        db.execute('UPDATE cards SET ' + ', '.join(f'{key}=?' for key in fields) + ' WHERE id=?',
                   (*fields.values(), card['id']))
    except sqlite3.IntegrityError as exc:
        raise ledger.LedgerError('This certificate is already in custody on another copy.', 409) from exc
    updated = ledger.get_card(db, card['id'])
    event_id = ledger._record(db, actor, 'grading.corrected', dict(correction_id=correction_id,
                              before=_before(card), expected_stock_event=payload['expected_stock_event'], **previous), at, updated)
    rule = pricing_control.rule(db, card['id'])
    if rule['market_source'] == 'cardmarket_listings':
        pricing_control.set_rule(db, actor, dict(rule, card_id=card['id'], market_source='default',
                                 reason='Slab intake correction ' + correction_id), at)
    return dict(card=updated, event_id=event_id)


def receive(db, actor, p, at):
    card = ledger.get_card(db, ledger._text(p, 'card_id', required=True))
    service_id = ledger._text(p, 'service_id', required=True)
    if not re.fullmatch(SERVICE_ID, service_id):
        raise ledger.LedgerError('Choose a valid grading or repair dispatch.')
    key = 'service:' + service_id
    if card['status'] != 'held' or card.get('hold_key') != key:
        raise ledger.LedgerError('This copy is not away on the selected dispatch.', 409)
    opening = db.execute("""SELECT id,data FROM events WHERE kind='service.sent' AND card_id=?
                            AND json_extract(data,'$.service_id')=?""", (card['id'], service_id)).fetchone()
    if not opening:
        raise ledger.LedgerError('The dispatch is missing from the custody history.', 409)
    sent = json.loads(opening['data'])
    profile = _profile(p, card['condition'])
    fields, changed = _returned_fields(card, profile, ledger._text(p, 'location', card['location'], required=True),
                                       ledger._money(p, 'price_cents'), service_id, at)
    certificate = receiving.prior_certificate(db, dict(profile, id=card['id']))
    if certificate and receiving._cert_identity(card['grading_company'], card['cert_number']) == receiving._cert_identity(
            profile['grading_company'], profile['cert_number']):
        certificate = {}
    details = dict(service_id=service_id, service_type=sent['service_type'], provider=sent['provider'],
                   reference=ledger._text(p, 'reference', required=True), notes=ledger._text(p, 'notes', limit=600),
                   before=_before(card), dispatch_event_id=opening['id'], pricing_mapping_reset=changed, **certificate)
    try:
        db.execute('UPDATE cards SET ' + ', '.join(f'{key}=?' for key in fields) + ' WHERE id=?',
                   (*fields.values(), card['id']))
    except sqlite3.IntegrityError as exc:
        raise ledger.LedgerError('The returned grading certificate conflicts with another copy in custody.', 409) from exc
    movement = stock_holds.release_copy(db, actor, card['id'], key, at, 'service.returned', details)
    rule = pricing_control.rule(db, card['id'])
    if profile['kind'] == 'graded' and rule['market_source'] == 'cardmarket_listings':
        pricing_control.set_rule(db, actor, dict(rule, card_id=card['id'], market_source='default',
                                 reason='Returned graded from ' + service_id), at)
    return dict(movement, service_id=service_id)


def listing(db, status='open', before=None):
    if status not in ('open', 'returned', 'history', 'all'):
        raise ledger.LedgerError('Choose outstanding jobs, returned jobs, or all jobs.')
    filters = ["s.kind='service.sent'"]
    args = []
    if status != 'all':
        filters.append('r.id IS NULL' if status == 'open' else 'r.id IS NOT NULL')
    if before is not None:
        if isinstance(before, str) and re.fullmatch(r'[1-9][0-9]{0,18}', before):
            before = int(before)
        if type(before) is not int or not 1 <= before < 2**63:
            raise ledger.LedgerError('Invalid service history cursor.')
        filters.append('s.id < ?')
        args.append(before)
    rows = [dict(row) for row in db.execute("""
        SELECT s.id event_id, s.card_id, json_extract(s.data,'$.card.name') name,
            json_extract(s.data,'$.service_id') service_id, json_extract(s.data,'$.service_type') service_type,
            json_extract(s.data,'$.provider') provider, json_extract(s.data,'$.reference') reference,
            json_extract(s.data,'$.notes') notes, s.created_at sent_at, s.actor_name sender,
            CASE WHEN r.id IS NULL THEN 'out' ELSE 'returned' END status,
            r.id return_event_id, r.created_at returned_at, r.actor_name receiver,
            json_extract(r.data,'$.reference') return_reference
        FROM events s LEFT JOIN events r ON r.kind='service.returned'
            AND json_extract(r.data,'$.service_id')=json_extract(s.data,'$.service_id')
        WHERE """ + ' AND '.join(filters) + ' ORDER BY s.id DESC LIMIT ?', (*args, PAGE_SIZE + 1))]
    return dict(services=rows[:PAGE_SIZE], next_before=rows[PAGE_SIZE-1]['event_id'] if len(rows) > PAGE_SIZE else None)


def verify_event(db, event, outstanding, reviews):
    kind, data, uid = event['kind'], event['data'], event['card_id']
    card = data['card']
    service_key = (card.get('hold_key') or '').startswith('service:')
    if kind in ('grading.corrected', 'grading.listings_reviewed'):
        previous = ledger._previous_unit_event(db, event)
        if not previous or uid in outstanding:
            return False
        old = previous['data']['card']
        correction = data.get('correction_id')
        if (not isinstance(correction, str) or not re.fullmatch(CORRECTION_ID, correction) or
                old['status'] != 'in_stock' or old.get('hold_key') or old.get('product_sku')):
            return False
        if kind == 'grading.listings_reviewed':
            return (event['actor_role'] in ('manager','owner') and reviews.pop(uid,None) == correction
                    and old.get('service_listing_review') == correction and bool(data['reference'])
                    and card == ledger._card_snapshot(dict(old, updated_at=event['created_at'], service_listing_review=None)))
        if (old['kind'] != 'raw' or event['actor_role'] not in ('staff','manager','owner') or
                data['before'] != _before(old) or data['expected_stock_event'] != checkout.stock_revision(db, uid, before_event=event['id'])):
            return False
        reviews[uid] = correction
        fields = _corrected_fields(card, correction, event['created_at'])
        return card == ledger._card_snapshot(dict(old, **fields))
    if kind not in ('service.returned', 'service.listings_reviewed') and card.get('service_listing_review') != reviews.get(uid):
        return False
    if kind not in ('service.sent', 'service.returned', 'service.listings_reviewed'):
        return uid not in outstanding and not service_key
    if event['actor_role'] not in ('owner', 'manager'):
        return False
    previous = ledger._previous_unit_event(db, event)
    if not previous:
        return False
    old = previous['data']['card']
    job = data['service_id']
    if not isinstance(job, str) or not re.fullmatch(SERVICE_ID, job):
        return False
    at = event['created_at']
    if kind == 'service.listings_reviewed':
        return (uid not in outstanding and reviews.pop(uid, None) == job and bool(data['reference']) and
                old['status'] == 'in_stock' and old.get('service_listing_review') == job and
                card == ledger._card_snapshot(dict(old, updated_at=at, service_listing_review=None)))
    key = 'service:' + job
    if (data['hold_key'] != key or data['before'] != _before(old) or data['service_type'] not in ('repair', 'grading')
            or not data['provider'] or not data['reference'] or not isinstance(data['notes'], str)):
        return False
    if kind == 'service.sent':
        if (uid in outstanding or old['kind'] not in ('raw', 'graded') or old.get('product_sku')
                or old['status'] != 'in_stock' or old.get('hold_key')
                or card != dict(old, status='held', hold_key=key, updated_at=at)):
            return False
        outstanding[uid] = (job, event['id'], data['service_type'], data['provider'])
        return True
    if (outstanding.pop(uid, None) != (job, data['dispatch_event_id'], data['service_type'], data['provider'])
            or old['status'] != 'held' or old.get('hold_key') != key):
        return False
    fields, changed = _returned_fields(old, _profile(card), ledger._text(card, 'location', required=True),
                                       ledger._money(card, 'price_cents'), job, at)
    if changed:
        reviews[uid] = job
    return (data['pricing_mapping_reset'] is changed and
            card == ledger._card_snapshot(dict(old, **fields, updated_at=at, status='in_stock', hold_key=None)))
