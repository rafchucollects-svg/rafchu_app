"""Receive inventory already dispatched from Rafchu; export auditable, retryable sale receipts."""
import hashlib
import hmac
import json
import re
import uuid

import ledger

FORMAT = 'rafchu-stock-transfer-v1'


def _schema(db):
    db.execute('CREATE TABLE IF NOT EXISTS rafchu_register (singleton INTEGER PRIMARY KEY CHECK(singleton=1), id TEXT NOT NULL, owner_uid TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS rafchu_transfers (id TEXT PRIMARY KEY, digest TEXT NOT NULL, envelope TEXT NOT NULL, state TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS rafchu_units (card_id TEXT PRIMARY KEY REFERENCES cards(id), transfer_id TEXT NOT NULL REFERENCES rafchu_transfers(id), source_entry TEXT NOT NULL)')


def register_id(db):
    _schema(db)
    db.execute('INSERT OR IGNORE INTO rafchu_register(singleton,id) VALUES (1,?)', (uuid.uuid4().hex,))
    return db.execute('SELECT id FROM rafchu_register WHERE singleton=1').fetchone()[0]


def _json(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def packet_hash(packet):
    fields = {k:v for k,v in packet.items() if k != 'contentHash'}
    raw = json.dumps(fields, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _proof(packet, values):
    key = packet['proofKey'] + ':' + packet['contentHash']
    return hmac.new(key.encode(), _json(values).encode(), hashlib.sha256).hexdigest()


def _validate(db, operator, payload):
    if operator.get('role') not in ('owner', 'manager') or not db.in_transaction:
        raise ledger.LedgerError('Receive a stock transfer as an owner or manager.', 403)
    target = register_id(db)
    if not isinstance(payload, dict) or payload.get('format') != FORMAT or payload.get('registerId') != target:
        raise ledger.LedgerError('Select the Rafchu transfer addressed to this register.')
    marker = db.execute('SELECT name FROM companion_workspace').fetchone() if db.execute("SELECT 1 FROM sqlite_master WHERE name='companion_workspace'").fetchone() else None
    if payload.get('workspace', 'rafchu') != (marker[0] if marker else 'rafchu'):
        raise ledger.LedgerError('Open the register for the workspace that exported this stock.', 409)
    transfer_id = payload.get('transferId')
    secret = payload.get('proofKey')
    if not isinstance(transfer_id, str) or not re.fullmatch(r'[0-9a-f-]{36}', transfer_id):
        raise ledger.LedgerError('Invalid transfer ID.')
    if not isinstance(secret, str) or not re.fullmatch(r'[0-9a-f]{64}', secret):
        raise ledger.LedgerError('Invalid transfer proof key.')
    if payload.get('contentHash') != packet_hash(payload):
        raise ledger.LedgerError('The transfer file changed. Download it again from Rafchu transfer history.')
    uid = payload.get('ownerUid')
    if not isinstance(uid, str) or not uid.strip() or len(uid) > 128:
        raise ledger.LedgerError('Missing Rafchu account.')
    owner = db.execute('SELECT owner_uid FROM rafchu_register WHERE singleton=1').fetchone()[0]
    if owner and uid != owner:
        raise ledger.LedgerError('This register is paired to another Rafchu account.', 409)
    db.execute('UPDATE rafchu_register SET owner_uid=? WHERE singleton=1 AND owner_uid IS NULL', (uid,))
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    prior = db.execute('SELECT digest,state FROM rafchu_transfers WHERE id=?', (transfer_id,)).fetchone()
    if prior and prior['digest'] != digest:
        raise ledger.LedgerError('This transfer ID was already used with different details.', 409)
    return prior, digest


def receive(db, operator, payload):
    prior, digest = _validate(db, operator, payload)
    transfer_id = payload['transferId']
    if prior and prior['state'] == 'cancelled':
        raise ledger.LedgerError('This transfer was cancelled.', 409)
    if not prior:
        lines = payload.get('lines')
        if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
            raise ledger.LedgerError('Choose a transfer with 1–100 stock lines.')
        db.execute('INSERT INTO rafchu_transfers VALUES (?,?,?,?)', (transfer_id, digest, _json(payload), 'received'))
        ids = set()
        copies = 0
        for line in lines:
            if not isinstance(line, dict):
                raise ledger.LedgerError('Invalid transfer line.')
            entry = line.get('entryId')
            qty = line.get('quantity')
            if not isinstance(entry, str) or not entry or entry in ids or type(qty) is not int or qty < 1:
                raise ledger.LedgerError('Invalid stock identity or quantity.')
            ids.add(entry)
            copies += qty
            if copies > 250:
                raise ledger.LedgerError('A transfer can contain up to 250 copies.')
            for index in range(qty):
                received = ledger.run_in_transaction(db, operator, 'receive', dict(
                    name=line['name'], set_name=line.get('setName',''), number=line.get('number',''),
                    condition=line.get('condition',''), finish=line.get('finish',''), language=line.get('language',''),
                    kind=line['kind'], grading_company=line.get('gradingCompany',''), grade=line.get('grade',''),
                    cert_number=line.get('certificate',''), location=payload.get('location') or 'Rafchu',
                    price_cents=line['askCents'], cost_cents=line['costCents'],
                    reference='Rafchu transfer ' + transfer_id
                ), f'rafchu:{transfer_id}:{len(ids)}:{index}')
                db.execute('INSERT INTO rafchu_units VALUES (?,?,?)', (received['card']['id'], transfer_id, entry))
    copies = db.execute('SELECT card_id,source_entry FROM rafchu_units WHERE transfer_id=? ORDER BY rowid', (transfer_id,))
    units = [[row['card_id'], row['source_entry']] for row in copies]
    statement = ['receive', transfer_id, payload['registerId'], payload['ownerUid'], units]
    return dict(format='rafchu-stock-received-v1', transferId=transfer_id, registerId=payload['registerId'],
                inventoryIds=[unit[0] for unit in units], received=len(units), statement=statement,
                proof=_proof(payload, statement))


def cancel(db, operator, payload):
    prior, digest = _validate(db, operator, payload)
    if prior and prior['state'] != 'cancelled':
        raise ledger.LedgerError('The register already received these copies. They remain in this register.', 409)
    if not prior:
        db.execute('INSERT INTO rafchu_transfers VALUES (?,?,?,?)', (payload['transferId'], digest, _json(payload), 'cancelled'))
    statement = ['cancel', payload['transferId'], payload['registerId'], payload['ownerUid']]
    return dict(format='rafchu-stock-cancel-v1', statement=statement, proof=_proof(payload, statement))


def sales_export(db):
    target = register_id(db)
    results = []
    receipts = {}
    for header in db.execute("SELECT id,data FROM events WHERE kind='checkout.receipt'"):
        receipt = json.loads(header['data'])
        tenders = [[t['method'], t['amount_cents']] for t in receipt['tenders']]
        for sale_id in receipt['sale_events']:
            receipts[sale_id] = [header['id'], receipt['reference'], receipt['total_cents'], tenders]
    for row in db.execute("""SELECT e.id,e.created_at,e.data,u.card_id,u.source_entry,u.transfer_id,t.envelope
            FROM rafchu_units u JOIN events e ON e.card_id=u.card_id AND e.kind='sell'
            JOIN rafchu_transfers t ON t.id=u.transfer_id ORDER BY e.id"""):
        data = json.loads(row['data'])
        transfer = json.loads(row['envelope'])
        # Use the event's physical copy and negotiated amount, including manual/channel sales.
        receipt = receipts.get(row['id'])
        tender = data.get('tender_method','')
        if receipt:
            tender = receipt[3][0][0] if len(receipt[3]) == 1 else 'mixed'
        card = data['card']
        statement = ['sale', row['transfer_id'], target, transfer['ownerUid'], row['source_entry'], row['card_id'],
                     row['id'], row['created_at'], data['amount_cents'], data.get('channel',''),
                     data.get('reference',''), tender, card['name'], receipt,
                     [card['set_name'], card['number'], card['condition'], card['language'], card['kind'],
                      card['grading_company'], card['grade'], card['cert_number'], card['location']]]
        results.append(dict(statement=statement, proof=_proof(transfer, statement)))
    return dict(format='rafchu-register-sales-v1', registerId=target, sales=results)
