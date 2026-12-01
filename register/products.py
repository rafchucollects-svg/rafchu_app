"""Store-managed products for sealed packs, boxes and accessories tracked as physical units."""
import json
import re
import sqlite3

import ledger
import shop_locations


KINDS = ("sealed", "accessory")
SKU = re.compile(r"[A-Z][A-Z0-9._-]{0,47}")
OLD_KIND_CHECK = "CHECK(kind IN ('raw','graded'))"
NEW_KIND_CHECK = "CHECK(kind IN ('raw','graded','sealed','accessory'))"
OLD_STATUS_CHECK = "CHECK(status IN ('in_stock','sold','held','written_off'))"
PRE_OPENING_STATUS_CHECK = "CHECK(status IN ('in_stock','sold','held','written_off','returned_to_owner'))"
NEW_STATUS_CHECK = "CHECK(status IN ('in_stock','sold','held','written_off','returned_to_owner','opened'))"


def migrate_kinds(db):
    """Widen the old CHECK constraint while retaining column definitions, foreign keys and custom indexes."""
    def definition():
        return db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='cards'").fetchone()[0]
    replacements=((OLD_KIND_CHECK,NEW_KIND_CHECK),(OLD_STATUS_CHECK,NEW_STATUS_CHECK),
                  (PRE_OPENING_STATUS_CHECK,NEW_STATUS_CHECK))
    def needs_upgrade(sql):
        return any(old in sql for old,_ in replacements)
    if not needs_upgrade(definition()):
        return
    if db.in_transaction:
        raise RuntimeError("Stock schema migration requires its own transaction")
    foreign_keys = db.execute("PRAGMA foreign_keys").fetchone()[0]
    legacy_alter = db.execute("PRAGMA legacy_alter_table").fetchone()[0]
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("PRAGMA legacy_alter_table=ON")
    try:
        db.execute("BEGIN IMMEDIATE")
        create = definition()
        if needs_upgrade(create):
            for old,new in replacements:
                if create.count(old)>1:
                    raise ValueError("Cannot identify the stock register constraint")
                create=create.replace(old,new)
            prefix, count = re.subn(r'^CREATE TABLE (?:"cards"|cards)\s*\(', 'CREATE TABLE keep_cards_migration (', create)
            if count != 1:
                raise ValueError("Cannot identify the stock register schema")
            objects = db.execute("""SELECT sql FROM sqlite_master WHERE tbl_name='cards'
                AND type IN ('index','trigger') AND sql IS NOT NULL""").fetchall()
            columns = [row["name"] for row in db.execute("PRAGMA table_xinfo(cards)") if not row["hidden"]]
            names = ",".join('"' + col.replace('"','""') + '"' for col in columns)
            db.execute(prefix)
            db.execute(f"INSERT INTO keep_cards_migration ({names}) SELECT {names} FROM cards")
            db.execute("DROP TABLE cards")
            db.execute("ALTER TABLE keep_cards_migration RENAME TO cards")
            for obj in objects:
                db.execute(obj[0])
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("A stock register relationship failed the migration check")
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.execute(f"PRAGMA legacy_alter_table={int(legacy_alter)}")
        db.execute(f"PRAGMA foreign_keys={int(foreign_keys)}")


def init_db(db):
    db.execute("""CREATE TABLE IF NOT EXISTS shop_products(
        sku TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('sealed','accessory')),
        name TEXT NOT NULL, brand TEXT NOT NULL, barcode TEXT NOT NULL, gtin TEXT UNIQUE,
        default_price_cents INTEGER NOT NULL CHECK(default_price_cents>=0),
        reorder_point INTEGER CHECK(reorder_point>=0),
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS cards_by_product ON cards(product_sku,location,status,received_at,id)")
    import sealed_packaging
    sealed_packaging.init_db(db)
    import sealed_market
    sealed_market.init_db(db)


def canonical_gtin(value):
    if not isinstance(value,str) or len(value) not in (8,12,13,14) or not value.isascii() or not value.isdigit():
        return None
    digits = [int(ch) for ch in value]
    check = sum(d * (3 if index%2 == 0 else 1) for index,d in enumerate(reversed(digits[:-1])))
    if (-check)%10 != digits[-1]:
        return None
    return value.zfill(14)


def get(db, sku):
    if not isinstance(sku,str):
        raise ledger.LedgerError("Choose a store product.")
    row = db.execute("SELECT * FROM shop_products WHERE sku=?", (sku.strip().upper(),)).fetchone()
    if row is None:
        raise ledger.LedgerError("Store product not found.",404)
    return dict(row)


def save(db, actor, p, at):
    import sealed_packaging
    sku = ledger._text(p,"sku",required=True,limit=48).upper()
    if not SKU.fullmatch(sku) or sku.startswith(('TK-','CC-')):
        raise ledger.LedgerError("Use a store SKU starting with a letter. TK- and CC- identify individual copies.")
    kind = p.get('kind')
    if kind not in KINDS:
        raise ledger.LedgerError("Choose a sealed product or accessory.")
    name = ledger._text(p,'name',required=True)
    brand = ledger._text(p,'brand')
    barcode = ledger._text(p,'barcode',limit=14)
    gtin = canonical_gtin(barcode) if barcode else None
    if barcode and not gtin:
        raise ledger.LedgerError("Enter a valid EAN, UPC or GTIN including its check digit.")
    ask = ledger._money(p,'default_price_cents')
    threshold = p.get('reorder_point')
    if threshold is not None and (type(threshold) is not int or not 0 <= threshold <= 1000000):
        raise ledger.LedgerError("Enter a whole reorder point from zero to one million, or leave it blank.")
    previous = db.execute("SELECT * FROM shop_products WHERE sku=?", (sku,)).fetchone()
    if previous and p.get('expected_version') != previous['updated_at']:
        raise ledger.LedgerError("This SKU already exists or its details have changed. Open the current product.",409)
    if not previous and p.get('expected_version') is not None:
        raise ledger.LedgerError("This product is no longer on file.",409)
    if previous and previous['kind'] != kind:
        raise ledger.LedgerError("This product's stock type is permanent. Create a separate SKU for another type.",409)
    reason = ledger._text(p,'reason',required=bool(previous),limit=600)
    level, contents, quantity = sealed_packaging.definition(db, p, previous, sku, kind)
    try:
        db.execute("""INSERT INTO shop_products
            (sku,kind,name,brand,barcode,gtin,default_price_cents,reorder_point,created_at,updated_at,
             package_level,contents_sku,contents_quantity) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(sku) DO UPDATE SET
            name=excluded.name, brand=excluded.brand, barcode=excluded.barcode, gtin=excluded.gtin,
            default_price_cents=excluded.default_price_cents, reorder_point=excluded.reorder_point,
            updated_at=excluded.updated_at,package_level=excluded.package_level,
            contents_sku=excluded.contents_sku,contents_quantity=excluded.contents_quantity""",
            (sku,kind,name,brand,barcode,gtin,ask,threshold,at,at,level,contents,quantity))
    except sqlite3.IntegrityError as exc:
        raise ledger.LedgerError("This barcode belongs to another store product.",409) from exc
    product = get(db,sku)
    event = ledger.append_admin_event(db,actor,'product.update' if previous else 'product.create',
                                      dict(product=product,reason=reason), at=at)
    return {'product':product,'event_id':event}


def inventory(db, q='', low_only=False):
    query = ledger._text({'q':q},'q',limit=160).casefold()
    db.create_function('keep_casefold', 1, str.casefold, deterministic=True)
    rows = db.execute("""SELECT p.*, COUNT(c.id) AS on_hand,
        COUNT(CASE WHEN c.status='in_stock' THEN 1 END) AS available
        FROM shop_products p LEFT JOIN cards c ON c.product_sku=p.sku AND c.status IN ('held','in_stock')
        WHERE ?='' OR instr(keep_casefold(p.name || ' ' || p.sku || ' ' || p.brand || ' ' || p.barcode),?)>0
        GROUP BY p.sku HAVING ?=0 OR (p.reorder_point IS NOT NULL AND available<=p.reorder_point)
        ORDER BY lower(p.name),p.sku LIMIT 101""",(query,query,int(low_only))).fetchall()
    return {'products':[dict(r) for r in rows[:100]],'more':len(rows)>100}


def _labelled_places(db, sku, requested):
    """Sites where stock with separately issued labels could be on the same shelf."""
    import fulfillment
    spellings = [name for (name,) in db.execute('SELECT DISTINCT location FROM cards WHERE product_sku=?',(sku,))
                 if shop_locations.key(name) in requested]
    locations = json.dumps(spellings,ensure_ascii=False)
    issued="EXISTS(SELECT 1 FROM label_print_units l WHERE l.card_id=c.id)"
    places={shop_locations.key(row[0]) for row in db.execute(f"""SELECT DISTINCT c.location FROM cards c
        WHERE c.product_sku=? AND c.location IN (SELECT value FROM json_each(?))
        AND (c.status='in_stock' OR (c.status='held' AND COALESCE(c.hold_key,'') NOT GLOB 'transfer:*' AND COALESCE(c.hold_key,'') NOT GLOB 'service:*'))
        AND {issued}""",(sku,locations))}
    if places==requested:
        return places
    active=fulfillment._activation(db)
    if active:
        channels=','.join('?' for _ in fulfillment.LOCAL_CHANNELS)
        unresolved=json.dumps([name for name in spellings if shop_locations.key(name) not in places],ensure_ascii=False)
        candidates = db.execute(f"""SELECT c.id,c.location,s.sale_id FROM cards c JOIN fulfillment_sales s
            ON s.sale_id=(SELECT max(sale_id) FROM fulfillment_sales WHERE card_id=c.id)
            WHERE c.product_sku=? AND c.location IN (SELECT value FROM json_each(?)) AND c.status='sold'
            AND {issued} AND lower(trim(s.channel)) NOT IN ({channels})
            AND NOT EXISTS(SELECT 1 FROM fulfillment_stages WHERE sale_id=s.sale_id AND step IN ('archive','dispatch'))
            AND (s.sale_id>? OR EXISTS(SELECT 1 FROM fulfillment_stages WHERE sale_id=s.sale_id AND step='include'))""",
            (sku,unresolved,*fulfillment.LOCAL_CHANNELS,active['id']))
        examined=set()
        custody_by_place={}
        for row in candidates:
            place=shop_locations.key(row['location'])
            if place in places:
                continue
            if place not in examined:
                on_site=fulfillment.sold_copy_on_site(db,row['id'],row['sale_id'],row['location'])
                examined.add(place)
            else:
                # One cold order can be checked by its sale ID. With a history of many
                # shipments at this site, decide all of them from one custody snapshot.
                if place not in custody_by_place:
                    custody_by_place[place]=set(fulfillment.paid_in_custody(db,row['location']))
                on_site=row['id'] in custody_by_place[place]
            if on_site:
                places.add(place)
                if places==requested:
                    break
    return places


def _separate_ownership(db,sku,location):
    """A manufacturer code identifies a product, never its owner or VAT treatment."""
    import fulfillment
    spellings=shop_locations.matching(db,location)
    classes={row[0] for row in db.execute("""SELECT DISTINCT stock_class FROM cards
        WHERE product_sku=? AND location IN (SELECT value FROM json_each(?)) AND
        (status='in_stock' OR (status='held' AND COALESCE(hold_key,'') NOT GLOB 'transfer:*' AND COALESCE(hold_key,'') NOT GLOB 'service:*'))""",(sku,spellings))}
    if len(classes)>1 or 'consigned' in classes:
        return True
    # A paid order that is still waiting for handover can be physically on this shelf.
    if fulfillment._activation(db) and db.execute("""SELECT 1 FROM cards WHERE product_sku=?
            AND location IN (SELECT value FROM json_each(?)) AND status='sold' AND
            (stock_class IS NOT ? OR stock_class='consigned') LIMIT 1""",
            (sku,spellings,next(iter(classes),None))).fetchone():
        held=fulfillment.paid_in_custody(db,location)
        if held:
            classes.update(row[0] for row in db.execute("""SELECT DISTINCT stock_class FROM cards
                WHERE product_sku=? AND id IN (SELECT value FROM json_each(?))""",(sku,json.dumps(list(held)))))
    return len(classes)>1 or 'consigned' in classes


PACKAGING_COST_MESSAGE = ('These unlabelled units have different acquisition costs. '
                          'Scan the exact unit’s Keep QR or enter its individual inventory ID.')


def _mixed_packaging_cost(db, sku, location, price):
    # Basket exclusions avoid selecting the same ID twice. They do not identify
    # which cost belongs to an unlabelled physical item presented at the till.
    row = db.execute("""SELECT MIN(c.cost_cents) <> MAX(c.cost_cents) AND
            MAX(EXISTS(SELECT 1 FROM events e WHERE e.card_id=c.id AND e.kind='package.created'))
        FROM cards c WHERE c.product_sku=? AND c.status='in_stock' AND c.price_cents=?
        AND c.location IN (SELECT value FROM json_each(?))
        AND NOT EXISTS(SELECT 1 FROM label_print_units l WHERE l.card_id=c.id)""",
        (sku, price, shop_locations.matching(db, location))).fetchone()
    return bool(row[0])


def verify_barcode_allocation(db,card,allocation,*,shelf_checks=None):
    if (not isinstance(allocation,dict) or not isinstance(allocation.get('location'),str)
            or type(allocation.get('unlabelled_confirmed')) is not bool or type(allocation.get('price_cents')) is not int
            or not card.get('product_sku') or allocation.get('product_sku')!=card['product_sku']
            or shop_locations.key(allocation['location'])!=shop_locations.key(card['location'])
            or allocation['price_cents']!=card['price_cents'] or card['status']!='in_stock'):
        raise ledger.LedgerError('The barcode stock, asking price or location changed. Scan the physical unit again.',409)
    if db.execute('SELECT 1 FROM label_print_units WHERE card_id=? LIMIT 1',(card['id'],)).fetchone():
        raise ledger.LedgerError('A sticker was issued for this unit. Remove it from the basket and scan its exact inventory label.',409)
    if shelf_checks is None:
        shelf_checks={}
    place=shop_locations.key(card['location'])
    ownership_key=('ownership',card['product_sku'],place)
    if ownership_key not in shelf_checks:
        shelf_checks[ownership_key]=_separate_ownership(db,card['product_sku'],card['location'])
    if shelf_checks[ownership_key]:
        raise ledger.LedgerError('Scan the exact inventory label to identify this copy’s owner and stock class.',409)
    cost_key = ('package_cost', card['product_sku'], place, card['price_cents'])
    if cost_key not in shelf_checks:
        shelf_checks[cost_key] = _mixed_packaging_cost(db, card['product_sku'], card['location'], card['price_cents'])
    if shelf_checks[cost_key]:
        raise ledger.LedgerError(PACKAGING_COST_MESSAGE,409)
    if not allocation['unlabelled_confirmed']:
        shelf=(card['product_sku'],place)
        if shelf not in shelf_checks:
            shelf_checks[shelf]=place in _labelled_places(db,card['product_sku'],{place})
        if shelf_checks[shelf]:
            raise ledger.LedgerError('This shelf now has individually labelled stock. Remove the barcode item and rescan it.',409)
    return dict(product_sku=card['product_sku'],location=card['location'],price_cents=card['price_cents'],
                unlabelled_confirmed=allocation['unlabelled_confirmed'])


def resolve(db, code, location, excluded, price_cents=None, *, unlabelled=False):
    """Choose one fungible unit from the specified location at a single unambiguous ask."""
    code = ledger._text({'code':code},'code',required=True,limit=80)
    sku = code.upper()
    gtin = canonical_gtin(code)
    row = db.execute("SELECT * FROM shop_products WHERE sku=? OR gtin=?", (sku,gtin)).fetchone()
    if row is None:
        raise ledger.LedgerError("No store product matches this SKU or barcode.",404)
    if type(unlabelled) is not bool:
        raise ledger.LedgerError('Confirm whether the physical unit has no inventory sticker.')
    if not isinstance(excluded,list) or len(excluded)>100 or any(
            not isinstance(i,str) or not re.fullmatch(ledger.SKU_PATTERN,i) for i in excluded):
        raise ledger.LedgerError("Invalid basket contents.")
    location = ledger._text({'location':location},'location')
    params = [row['sku']]
    where = "product_sku=? AND status='in_stock'"
    if location:
        where += " AND location IN (SELECT value FROM json_each(?))"
        params.append(shop_locations.matching(db,location))
    if price_cents is not None:
        where += " AND price_cents=?"
        params.append(ledger._money({'price_cents':price_cents},'price_cents'))
    if excluded:
        where += " AND id NOT IN (" + ",".join("?" for _ in excluded) + ")"
        params.extend(excluded)
    groups = {}
    for place,price,units,never_issued in db.execute(f"""SELECT location,price_cents,COUNT(*),
            SUM(NOT EXISTS(SELECT 1 FROM label_print_units l WHERE l.card_id=cards.id)) FROM cards
            WHERE {where} GROUP BY location,price_cents""",params):
        key = (shop_locations.key(place),price)
        label = shop_locations.display(place)
        option = groups.setdefault(key,dict(location=label,price_cents=price,units=0,unlabelled_units=0))
        option['location'] = min(option['location'],label)
        option['units'] += units
        option['unlabelled_units'] += never_issued
    options = [groups[key] for key in sorted(groups)]
    if not options:
        raise ledger.LedgerError("No available unit remains at this location.",409)
    labelled=_labelled_places(db,row['sku'],{place for place,_ in groups})
    separate={place for place in {p for p,_ in groups} if _separate_ownership(db,row['sku'],place)}
    for (place,ask),option in groups.items():
        option['has_issued_labels']=place in labelled
        if place in separate:
            option['exact_copy_required']=True
        elif option['unlabelled_units'] and _mixed_packaging_cost(db,row['sku'],option['location'],ask):
            option.update(exact_copy_required=True, exact_copy_reason='different_costs')
    data = {'product':dict(row),'options':options,'card':None}
    if len(options)==1:
        if options[0].get('exact_copy_required'):
            if options[0].get('exact_copy_reason') == 'different_costs':
                raise ledger.LedgerError(PACKAGING_COST_MESSAGE,409)
            raise ledger.LedgerError('Scan the exact inventory label to identify this copy’s owner and stock class.',409)
        if options[0]['has_issued_labels'] and not unlabelled:
            return data
        if options[0]['unlabelled_units']==0:
            raise ledger.LedgerError('Scan the exact inventory sticker on the unit being handed over.',409)
        where+=" AND NOT EXISTS(SELECT 1 FROM label_print_units l WHERE l.card_id=cards.id)"
        unit = db.execute("SELECT * FROM cards WHERE "+where+" ORDER BY received_at,id LIMIT 1", params).fetchone()
        data['card'] = dict(unit)
        data['card']['barcode_allocation']=dict(product_sku=unit['product_sku'],location=unit['location'],
                                               price_cents=unit['price_cents'],unlabelled_confirmed=unlabelled)
    return data
