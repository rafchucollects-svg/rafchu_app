"""Blind shelf totals for interchangeable loose units, retained separately from copy scans."""
import json

import ledger
import products


KIND = 'stocktake.quantity'


def init_db(db):
    if 'quantity_skus' not in {row[1] for row in db.execute('PRAGMA table_info(stocktakes)')}:
        db.execute('ALTER TABLE stocktakes ADD COLUMN quantity_skus TEXT')
    db.execute("""CREATE INDEX IF NOT EXISTS count_quantity_observations
               ON events(json_extract(data,'$.stocktake_id'),id) WHERE kind='stocktake.quantity'""")


def observations(db, count_id):
    latest = {}
    revision = 0
    for row in db.execute("""SELECT id,data,actor_name FROM events WHERE kind='stocktake.quantity'
                          AND json_extract(data,'$.stocktake_id')=? ORDER BY id""",(count_id,)):
        data = json.loads(row['data'])
        revision = row['id']
        if data['quantity'] is None:
            latest.pop(data['sku'],None)
        else:
            latest[data['sku']] = dict(data,operator=row['actor_name'])
    return revision,latest


def _group(db, count, sku):
    opening = set(json.loads(count['expected_ids']))
    current = set(ledger._expected(db,count['location']))
    # Candidate IDs include units moved out since opening as well as later arrivals.
    rows = db.execute("""SELECT c.id,c.status,c.name,c.cost_cents,c.stock_class,c.language,c.price_cents,
        EXISTS(SELECT 1 FROM label_print_units WHERE card_id=c.id) AS labelled
        FROM cards c WHERE c.product_sku=? AND c.id IN (SELECT value FROM json_each(?)) ORDER BY c.id""",
        (sku,json.dumps(sorted(opening|current)))).fetchall()
    ids,classes = [],set()
    for row in rows:
        if row['labelled']:
            continue
        uid = row['id']
        if (row['status']!='in_stock' or row['stock_class']=='consigned' or uid not in opening or uid not in current):
            raise ledger.LedgerError('Custody differs within this group. Count these units by individual Keep ID.',409)
        ids.append(uid)
        classes.add((row['cost_cents'],row['stock_class'],row['language'],row['price_cents'],row['name']))
    if len(classes)>1 or (rows and not ids):
        raise ledger.LedgerError('Use exact Keep IDs for labelled units or units with different costs, prices or editions.',409)
    if ids:
        changed = db.execute("""SELECT 1 FROM events WHERE card_id IN (SELECT value FROM json_each(?))
                AND id>? AND kind<>'price' LIMIT 1""",(json.dumps(ids),count['start_event'])).fetchone()
        if changed:
            raise ledger.LedgerError('Stock changed during this count. Scan the individual Keep IDs.',409)
    return ids


def check_individual_scans(db, count_id, codes):
    """Keep manufacturer barcodes out of copy evidence and prevent overlapping shelf observations."""
    if not codes:
        return
    possible = [code for code in codes if not code.startswith(('TK-','CC-'))]
    if possible:
        gtins = [gtin for code in possible if (gtin := products.canonical_gtin(code))]
        product = db.execute("""SELECT sku FROM shop_products WHERE sku IN (SELECT value FROM json_each(?))
            OR gtin IN (SELECT value FROM json_each(?)) LIMIT 1""",
            (json.dumps(possible),json.dumps(gtins))).fetchone()
        if product:
            raise ledger.LedgerError(f"Count {product['sku']} in the loose-stock form. Individual scans need sticker IDs.",422)
    _,groups = observations(db,count_id)
    if groups:
        scanned = set(codes)
        for sku,group in groups.items():
            if not scanned.isdisjoint(group['unit_ids']):
                raise ledger.LedgerError(f'Remove the shelf total for {sku} before scanning an individual unit it covers.',409)


def record(db,actor,p,at):
    import count_scans
    count_id = ledger._text(p,'stocktake_id',required=True).upper()
    count = db.execute('SELECT * FROM stocktakes WHERE id=?',(count_id,)).fetchone()
    if not count or count['status']!='open':
        raise ledger.LedgerError('Choose an open stocktake.',409)
    code = ledger._text(p,'code',required=True,limit=80).upper()
    product = db.execute('SELECT sku FROM shop_products WHERE sku=? OR gtin=?',(code,products.canonical_gtin(code))).fetchone()
    if not product:
        raise ledger.LedgerError('No store product matches this SKU or manufacturer barcode.',404)
    sku = product['sku']
    quantity = p.get('quantity')
    if 'quantity' not in p or (quantity is not None and (type(quantity) is not int or not 0<=quantity<=count_scans.MAX_SCANS)):
        raise ledger.LedgerError('Enter a whole-number shelf total from zero to 100,000.')
    revision,latest = observations(db,count_id)
    scan_revision,_ = count_scans._latest(db,count_id)
    reviewed = p.get('scan_revision')
    if type(reviewed) is not int or reviewed!=max(revision,scan_revision):
        raise ledger.LedgerError('The count changed. Refresh before saving the shelf total.',409)
    if quantity is None and sku not in latest:
        raise ledger.LedgerError('There is no saved shelf total for this SKU.',409)
    ids = _group(db,count,sku) if quantity is not None else []
    if ids and db.execute("""SELECT 1 FROM events e JOIN json_each(e.data,'$.card_ids') s WHERE e.kind='scan_stocktake'
                AND json_extract(e.data,'$.stocktake_id')=? AND s.value IN (SELECT value FROM json_each(?)) LIMIT 1""",
                (count_id,json.dumps(ids))).fetchone():
        raise ledger.LedgerError('Individual scans already cover this loose stock. Finish scanning by Keep ID.',409)
    event = ledger._record(db,actor,KIND,dict(stocktake_id=count_id,sku=sku,quantity=quantity,unit_ids=ids),at)
    return dict(stocktake_id=count_id,sku=sku,quantity=quantity,event_id=event)


def closing(db,count,seen,changed):
    covered,results = set(),[]
    _,latest = observations(db,count['id'])
    for sku,obs in sorted(latest.items()):
        try:
            ids = _group(db,count,sku)
        except ledger.LedgerError:
            ids = None
        if ids!=obs['unit_ids'] or seen.intersection(obs['unit_ids']) or changed.intersection(obs['unit_ids']):
            raise ledger.LedgerError(f'Remove the shelf total for {sku} and recount by Keep ID. Stock or scans changed.',409)
        covered.update(ids)
        results.append(dict(sku=sku,counted=obs['quantity'],expected=len(ids),difference=obs['quantity']-len(ids)))
    return covered,results
