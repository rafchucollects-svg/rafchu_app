"""Open one specific sealed unit and allocate its acquisition cost to its contents."""
import json

import checkout
import ledger
import products
import receiving


NEXT_LEVEL = {'case': 'box', 'box': 'pack'}
FIELDS = ('package_level', 'contents_sku', 'contents_quantity')


def init_db(db):
    definitions = {
        'package_level': "TEXT CHECK(package_level IN ('case','box','pack'))",
        'contents_sku': 'TEXT REFERENCES shop_products(sku)',
        'contents_quantity': 'INTEGER CHECK(contents_quantity > 0)',
    }
    db.execute('BEGIN IMMEDIATE')
    try:
        existing = {row['name'] for row in db.execute('PRAGMA table_info(shop_products)')}
        for column, declaration in definitions.items():
            if column not in existing:
                db.execute(f'ALTER TABLE shop_products ADD COLUMN {column} {declaration}')
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS sealed_open_once
                      ON events(card_id) WHERE kind='package.opened'""")
        db.execute("""CREATE INDEX IF NOT EXISTS sealed_children
                      ON events(json_extract(data,'$.parent_id'),id) WHERE kind='package.created'""")
        db.execute("""CREATE INDEX IF NOT EXISTS sealed_product_revisions
                      ON events(json_extract(data,'$.product.sku'),id)
                      WHERE kind IN ('product.create','product.update')""")
        db.commit()
    except BaseException:
        db.rollback()
        raise


def product_snapshot(row):
    """Prior catalogue snapshots omit the optional packaging fields entirely."""
    product = dict(row)
    for field in FIELDS:
        if product.get(field) is None:
            product.pop(field, None)
    return product


def definition(db, payload, previous, sku, kind):
    values = {key: payload.get(key, previous[key] if previous else None) for key in FIELDS}
    level = values['package_level']
    level = None if level in (None, '') else level
    contents = ledger._text({'sku': values['contents_sku'] if values['contents_sku'] is not None else ''},
                            'sku', limit=48).upper() or None
    quantity = values['contents_quantity']
    if level not in (None, 'case', 'box', 'pack') or (level and kind != 'sealed'):
        raise ledger.LedgerError('Choose a packaging level for a sealed product.')
    if previous and previous['package_level'] != level:
        in_use = db.execute("""SELECT 1 FROM shop_products WHERE contents_sku=?
            UNION ALL SELECT 1 FROM events WHERE kind IN ('package.opened','package.created')
            AND json_extract(data,'$.card.product_sku')=? LIMIT 1""", (sku, sku)).fetchone()
        if in_use:
            raise ledger.LedgerError('This packaging level is already used by another product or an opening.', 409)
    if contents is None and quantity is None:
        return level, None, None
    if not contents or level not in NEXT_LEVEL:
        raise ledger.LedgerError('Choose a contents SKU and quantity for this case or box.')
    if type(quantity) is not int or not 1 <= quantity <= receiving.MAX_COPIES:
        raise ledger.LedgerError(f'Enter a whole contents quantity between 1 and {receiving.MAX_COPIES}.')
    child = products.get(db, contents)
    if contents == sku or child['kind'] != 'sealed' or child['package_level'] != NEXT_LEVEL[level]:
        raise ledger.LedgerError(f'Choose a sealed {NEXT_LEVEL[level]} SKU for this {level}.')
    return level, contents, quantity


def _origin(db, card_id):
    row = db.execute('SELECT id,kind,data FROM events WHERE card_id=? ORDER BY id LIMIT 1',
                     (card_id,)).fetchone()
    if not row or row['kind'] not in ('receive', 'package.created'):
        raise ledger.LedgerError('The original stock receipt could not be found.', 409)
    return row['id'], json.loads(row['data'])


def lineage(db, card_id):
    """Follow immutable acquisition events, even after sale, return or a recipe edit."""
    unit = ledger.get_card(db, card_id)
    if unit['kind'] != 'sealed':
        raise ledger.LedgerError('Choose a sealed product to see its packaging history.')
    children = [dict(row) for row in db.execute("""SELECT card_id,id AS event_id,json_extract(data,'$.card.product_sku') AS sku,
        json_extract(data,'$.cost_cents') AS cost_cents FROM events
        WHERE kind='package.created' AND json_extract(data,'$.parent_id')=? ORDER BY id""", (unit['id'],))]
    current, chain = unit['id'], []
    while True:
        event, data = _origin(db, current)
        card = data['card']
        chain.append(dict(card_id=current, event_id=event, sku=card['product_sku'], cost_cents=card['cost_cents']))
        if 'parent_id' not in data:
            break
        if len(chain) >= 3:
            raise ledger.LedgerError('The stock history has an invalid packaging relationship.', 409)
        current = data['parent_id']
    # Consignment agreements live on the separate owner statement. They are not packaging invoices.
    receipt = {} if 'consignment' in data else data
    return dict(chain=chain[::-1], children=children, reference=receipt.get('reference', ''),
                supplier=receipt.get('supplier', ''), lot_id=receipt.get('lot_id', ''))


def open_package(db, actor, payload, at):
    parent = ledger._available(db, payload)
    revision = checkout.require_stock_revision(db, parent['id'], payload.get('expected_stock_event'))
    if parent['kind'] != 'sealed' or not parent['product_sku']:
        raise ledger.LedgerError('Choose an unopened sealed case or box.')
    if parent.get('stock_class') == 'consigned':
        raise ledger.LedgerError('Consigned stock must stay intact under its owner agreement.', 409)
    product = products.get(db, parent['product_sku'])
    sku, count = product['contents_sku'], product['contents_quantity']
    if not sku:
        raise ledger.LedgerError('Set the contents SKU and quantity for this packaging first.', 409)
    if (ledger._text(payload, 'expected_contents_sku', required=True).upper() != sku
            or type(payload.get('expected_quantity')) is not int or payload['expected_quantity'] != count):
        raise ledger.LedgerError('The packaging definition changed. Review its contents before opening.', 409)
    child = products.get(db, sku)
    if product['package_level'] not in NEXT_LEVEL or child['package_level'] != NEXT_LEVEL[product['package_level']]:
        raise ledger.LedgerError('The case, box or pack definitions do not match.', 409)
    _, original = _origin(db, parent['id'])
    reference = original['reference']
    db.execute("UPDATE cards SET status='opened',updated_at=? WHERE id=?", (at, parent['id']))
    parent.update(status='opened', updated_at=at)
    opened = ledger._record(db, actor, 'package.opened', dict(expected_stock_event=revision, contents_sku=sku,
        quantity=count, child_price_cents=child['default_price_cents'], reference=reference), at, parent)
    base, remainder = divmod(parent['cost_cents'], count)
    children = []
    for ordinal in range(1, count + 1):
        cost = base + (ordinal <= remainder)
        origin = dict(parent_id=parent['id'], opening_event=opened, ordinal=ordinal)
        unit = ledger._receive(db, actor, dict(product_sku=sku, reference=reference, location=parent['location'],
            stock_class=parent['stock_class'], language=parent['language'], price_cents=child['default_price_cents'],
            cost_cents=cost), at, package_child=origin)
        children.append(dict(card_id=unit['card']['id'], cost_cents=cost, event_id=unit['event_id']))
    return dict(event_id=opened, through_event=children[-1]['event_id'], parent_id=parent['id'],
                contents_sku=sku, total_cost_cents=parent['cost_cents'], children=children)


def _product_before(db, sku, event_id):
    row = db.execute("""SELECT data FROM events WHERE kind IN ('product.create','product.update')
        AND json_extract(data,'$.product.sku')=? AND id<? ORDER BY id DESC LIMIT 1""", (sku, event_id)).fetchone()
    return json.loads(row['data'])['product'] if row else {}


def _valid_opening(db, event, data):
    card = data['card']
    prior = ledger._previous_unit_event(db, event)
    if not prior or not event['card_id']:
        return False
    before = prior['data']['card']
    parent = _product_before(db, card['product_sku'], event['id'])
    child = _product_before(db, data['contents_sku'], event['id'])
    _, acquisition = _origin(db, card['id'])
    return (before['status'] == 'in_stock' and before['kind'] == 'sealed' and before.get('stock_class') != 'consigned'
            and card == dict(before, status='opened', updated_at=event['created_at'])
            and event['actor_role'] in ('staff', 'manager', 'owner')
            and data['expected_stock_event'] == checkout.stock_revision(db, card['id'], before_event=event['id'])
            and parent.get('package_level') in NEXT_LEVEL and child.get('package_level') == NEXT_LEVEL[parent['package_level']]
            and parent['contents_sku'] == child['sku'] and parent['contents_quantity'] == data['quantity']
            and type(data['quantity']) is int and 1 <= data['quantity'] <= receiving.MAX_COPIES
            and child['default_price_cents'] == data['child_price_cents'] and acquisition['reference'] == data['reference']
            and not db.execute('SELECT 1 FROM events WHERE card_id=? AND id>? LIMIT 1',
                               (card['id'], event['id'])).fetchone())


def verify(db):
    """Every opening must consume one available parent and create exactly its configured children."""
    opening = None
    for event in db.execute("""SELECT * FROM events WHERE kind IN ('package.opened','package.created') ORDER BY id"""):
        data = json.loads(event['data'])
        if event['kind'] == 'package.opened':
            if opening is not None or not _valid_opening(db, event, data):
                return f"Sealed parent or contents definition differs at event {event['id']}."
            opening = event
            source = data
            parent = data['card']
            base, remainder = divmod(parent['cost_cents'], data['quantity'])
            ordinal = 1
            continue
        card = data['card']
        if (opening is None or event['id'] != opening['id'] + ordinal or data['ordinal'] != ordinal
                or data['opening_event'] != opening['id'] or data['parent_id'] != parent['id']
                or any(event[k] != opening[k] for k in ('actor_id','actor_name','actor_role','created_at'))
                or card['cost_cents'] != base + (ordinal <= remainder) or card['price_cents'] != source['child_price_cents']
                or card['product_sku'] != source['contents_sku'] or data['reference'] != source['reference']
                or any(card.get(k) != parent.get(k) for k in ('kind','stock_class','location','language'))):
            return f"Sealed child, cost allocation or origin differs at event {event['id']}."
        if ordinal == source['quantity']:
            opening = None
        ordinal += 1
    if opening is not None:
        return f"Sealed opening at event {opening['id']} is missing its contents."
    return None
