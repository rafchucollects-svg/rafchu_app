"""Release unsold owner stock to its original Rafchu account with replayable proof."""
import json
import re

import ledger
import rafchu_handoff

UNIT = re.compile(r'(?:TK|CC)-[A-F0-9]{16}')
REQUEST = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
PRINTING = ('name', 'set_name', 'number', 'condition', 'language', 'finish', 'kind',
            'grading_company', 'grade', 'cert_number', 'cost_cents', 'price_cents')


def init_db(db):
    rafchu_handoff._schema(db)
    db.execute('''CREATE TABLE IF NOT EXISTS rafchu_returns(
        id TEXT PRIMARY KEY, transfer_id TEXT NOT NULL REFERENCES rafchu_transfers(id),
        created_at TEXT NOT NULL, selected TEXT NOT NULL, receipt TEXT NOT NULL)''')
    for op in ('UPDATE', 'DELETE'):
        db.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_rafchu_returns_{op} BEFORE {op} ON rafchu_returns "
                   "BEGIN SELECT RAISE(ABORT,'Owner returns are append-only'); END")


def _listings(db, uid):
    if db.execute("""SELECT 1 FROM shopify_bindings WHERE card_id=? AND active
             UNION ALL SELECT 1 FROM cm_bindings WHERE card_id=? AND active
             UNION ALL SELECT 1 FROM channel_stock_checks WHERE card_id=? AND tracked AND native_id IS NOT NULL
             UNION ALL SELECT 1 FROM order_conflicts o WHERE card_id=? AND NOT EXISTS
                  (SELECT 1 FROM conflict_resolutions r WHERE r.fingerprint=o.fingerprint)
             UNION ALL SELECT 1 FROM channel_delivery WHERE card_id=? AND
                  (lease IS NOT NULL OR error IS NOT NULL OR (delivered>0 AND NOT EXISTS
                  (SELECT 1 FROM channel_stock_checks s WHERE s.channel=channel_delivery.channel
                   AND s.card_id=channel_delivery.card_id AND s.tracked=0)))
             LIMIT 1""", (uid, uid, uid, uid, uid)).fetchone():
        return 'Review or withdraw this copy’s connected listings and resolve open channel conflicts.'
    return None


def _blocked(db, card):
    if card['status'] != 'in_stock' or card.get('hold_key') or card.get('service_listing_review'):
        return 'This copy is unavailable or awaiting a listing review.'
    if card.get('stock_class') not in (None, 'used', 'new'):
        # An unclassified transfer still belongs to the source Rafchu account.
        return 'This copy is no longer recorded as owner stock.'
    if db.execute("SELECT 1 FROM events WHERE card_id=? AND kind='sell' LIMIT 1", (card['id'],)).fetchone():
        return 'A sale already exists for this copy. Review it in the register.'
    return _listings(db, card['id'])


def overview(db):
    rows = db.execute("""SELECT u.transfer_id,u.source_entry,c.* FROM rafchu_units u JOIN cards c ON c.id=u.card_id
                         WHERE c.status='in_stock' ORDER BY u.transfer_id,c.name,c.id""")
    units = []
    for row in rows:
        card = dict(row)
        if _blocked(db, card):
            continue
        units.append(dict(unitId=card['id'], entryId=card['source_entry'], transferId=card['transfer_id'],
                          name=card['name'], setName=card['set_name'], number=card['number'], language=card['language'],
                          condition=card['condition'], finish=card['finish'], grade=card['grade'],
                          gradingCompany=card['grading_company'], certificate=card['cert_number']))
    history = [dict(returnId=row['id'], transferId=row['transfer_id'], createdAt=row['created_at'],
                    count=len(json.loads(row['selected']))) for row in db.execute(
                       'SELECT id,transfer_id,created_at,selected FROM rafchu_returns ORDER BY created_at DESC,id')]
    return dict(units=units, returns=history)


def proof(db, return_id):
    row = db.execute('SELECT receipt FROM rafchu_returns WHERE id=?', (return_id,)).fetchone()
    if not row:
        raise ledger.LedgerError('The return receipt was not found.', 404)
    return json.loads(row['receipt'])


def release(db, operator, payload):
    if operator.get('role') not in ('owner', 'manager') or not db.in_transaction:
        raise ledger.LedgerError('An owner or manager must release stock inside a register transaction.', 403)
    return_id, ids = payload.get('returnId'), payload.get('unitIds')
    if not isinstance(return_id, str) or not REQUEST.fullmatch(return_id):
        raise ledger.LedgerError('Supply a unique return reference.')
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 250 or
            not all(isinstance(uid, str) and UNIT.fullmatch(uid) for uid in ids) or len(set(ids)) != len(ids)):
        raise ledger.LedgerError('Select 1–250 distinct physical register IDs from one transfer.')
    selected = rafchu_handoff._json(sorted(ids))
    prior = db.execute('SELECT selected,receipt FROM rafchu_returns WHERE id=?', (return_id,)).fetchone()
    if prior:
        if prior['selected'] != selected:
            raise ledger.LedgerError('This return reference already belongs to a different selection.', 409)
        return json.loads(prior['receipt'])
    candidates = []
    for uid in sorted(ids):
        row = db.execute("""SELECT t.envelope,u.source_entry,c.* FROM rafchu_units u
            JOIN rafchu_transfers t ON t.id=u.transfer_id JOIN cards c ON c.id=u.card_id
            WHERE u.card_id=? AND t.state='received'""", (uid,)).fetchone()
        if not row:
            raise ledger.LedgerError('Select copies received from the original Rafchu account.', 409)
        card = ledger.get_card(db, uid)
        blocked = _blocked(db, card)
        if blocked:
            raise ledger.LedgerError(blocked, 409)
        envelope = json.loads(row['envelope'])
        candidates.append((envelope, row['source_entry'], card))
    packet = candidates[0][0]
    transfer_id = packet['transferId']
    if any(row[0]['transferId'] != transfer_id for row in candidates):
        raise ledger.LedgerError('Select copies from just one stock transfer.')
    receiving = rafchu_handoff.receive(db, operator, packet)
    at = ledger._now()
    units = []
    for _, entry, card in candidates:
        uid = card['id']
        units.append([uid, entry, [card[key] for key in PRINTING]])
        db.execute("UPDATE cards SET status='returned_to_owner',updated_at=? WHERE id=?", (at, uid))
        card.update(status='returned_to_owner', updated_at=at)
        ledger._record(db, operator, 'rafchu.return', dict(transfer_id=transfer_id, return_id=return_id,
                       source_entry=entry, reference=return_id), at, card)
    statement = ['return', transfer_id, packet['registerId'], packet['ownerUid'], return_id, units]
    receipt = dict(format='rafchu-stock-return-v1', returnId=return_id, statement=statement,
                   proof=rafchu_handoff._proof(packet, statement),
                   receiving=dict(statement=receiving['statement'], proof=receiving['proof']))
    db.execute('INSERT INTO rafchu_returns VALUES (?,?,?,?,?)',
               (return_id, transfer_id, at, selected, rafchu_handoff._json(receipt)))
    return receipt
