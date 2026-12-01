"""Query the physical register without loading every unit into the till browser."""
import csv
import io
import json
import re
import unicodedata
from functools import lru_cache

import accounting
import catalog
import checkout
import inventory_artwork
import label_issues
import ledger
import products
import receiving
import shop_locations


PAGE_SIZE = 12
KINDS = ('raw','graded','sealed','accessory')
STATUSES = ('in_stock','held','sold','written_off','returned_to_owner','opened')
SORTS = {'recent':'received_at DESC, id', 'name':'name COLLATE NOCASE, id', 'price':'price_cents DESC, id'}
CSV_COLUMNS = ('id','name','kind','stock_class','product_sku','set_name','number','language','condition','finish',
               'grading_company','grade','cert_number','location','status','cost_cents','price_cents',
               'currency','catalog_id','cardmarket_id','cardladder_id','received_at','updated_at')
_EXPLICIT_NUMBER=re.compile(r'(?<!\S)(?:#([A-Za-z0-9!?]+)(?:/([A-Za-z0-9]+))?|([A-Za-z]*[0-9]+)/(\w*[0-9]+))(?=\s|$)')
_GRADE_NUMBER=re.compile(r'(?<![\w.,])(?:10|[0-9])(?:[.,][0-9])?(?![\w.,])')
_SEARCH_FIELDS=("name","set_name","location","kind","condition","finish","language","grading_company","grade","number",
                "COALESCE(product_sku,'')")
_SEARCH_TEXT="||' '||".join(_SEARCH_FIELDS)


@lru_cache(maxsize=4096)
def _search_key(text):
    return catalog._fold(text)


@lru_cache(maxsize=4096)
def _collector_matches(printed,catalog_id,numerator,denominator):
    number,_,total=printed.partition('/')
    if catalog._number(number)!=numerator:
        return False
    if not denominator:
        return True
    if total:
        return catalog._number(total)==denominator
    if catalog_id:
        try:
            return catalog._denominator(denominator,catalog.get(catalog_id)['official_count'],numerator)
        except catalog.CatalogError:
            pass
    return False


def _grade_terms(db,written):
    if not _GRADE_NUMBER.search(written):
        return None
    spans=list(re.finditer(r'[\w]+(?:[.,][\w]+)*',written))
    parts=tuple(receiving.grader_key(m[0]) for m in spans)
    numbers={i:s.replace(',','.').removesuffix('.0') for i,s in enumerate(parts) if _GRADE_NUMBER.fullmatch(s)}
    if not numbers:
        return None
    known={receiving.grader_key(r[0]) for r in db.execute(
        "SELECT DISTINCT grading_company FROM cards WHERE kind='graded' AND grading_company<>''")}
    detected=set()
    def selection(issuer,index):
        return (issuer,numbers[index]),spans[index].span()
    for issuer in sorted(known):
        forms=[tuple(_search_key(issuer).split())]
        if issuer.isascii() and issuer.isalpha() and 2<=len(issuer)<=6:
            forms.append(tuple(issuer))
        for form in forms:
            if not form:
                continue
            for start in range(len(parts)-len(form)+1):
                end=start+len(form)
                if parts[start:end]!=form:
                    continue
                detected.add(issuer)
                for adjacent in (end,start-1):
                    if adjacent in numbers:
                        return selection(issuer,adjacent)
    if len(detected)==1 and len(numbers)==1:
        return selection(next(iter(detected)),next(iter(numbers)))
    return None


@lru_cache(maxsize=200)
def _numeric_grade(grade):
    values=_GRADE_NUMBER.findall(grade)
    return values[0].replace(',','.').removesuffix('.0') if len(values)==1 else ''


def _register_match(db,needle):
    marker=_EXPLICIT_NUMBER.search(needle)
    written=needle
    numerator=denominator=''
    if marker:
        numerator=catalog._number(marker[1] or marker[3])
        denominator=catalog._number(marker[2] or marker[4] or '')
        written=(needle[:marker.start()]+' '+needle[marker.end():]).strip()
    grade_filter=None
    requested=_grade_terms(db,written)
    if requested:
        grade_filter,(begin,end)=requested
        written=written[:begin]+' '+written[end:]
    terms=tuple(dict.fromkeys(_search_key(written).split()))
    short_numbers={term:(term.lstrip('0') or '0') for term in terms if len(terms)>1 and re.fullmatch(r'[0-9]{1,4}',term)}
    words=tuple(term for term in terms if term not in short_numbers)
    literal=needle.casefold()
    def matches(description,cert,serial,number,product_sku,catalog_id,grader,grade):
        issuer=receiving.grader_key(grader) if grader else ''
        if grade_filter and (issuer,_numeric_grade(grade))!=grade_filter:
            return False
        if numerator and not _collector_matches(number,catalog_id,numerator,denominator):
            return False
        if not terms:
            return bool(numerator) or any(literal in value.casefold() for value in (serial,number,cert,product_sku or ''))
        if not numerator and literal in serial.lower():
            return True
        text=description.lower() if description.isascii() else _search_key(description)
        certificate=cert.casefold()
        compact=''.join(certificate.split())
        if compact and compact.isascii() and compact.isdigit():
            certificate+=' '+compact
        if any(term not in text and term not in certificate and term not in issuer for term in words):
            return False
        if short_numbers:
            # A collector number in a name search is a whole number on the card or
            # sleeve. A sequence buried inside some other slab's certificate is not a match.
            numbers={n.lstrip('0') or '0' for n in re.findall(r'[0-9]+',text)}
            return all(n in numbers or term==compact for term,n in short_numbers.items())
        return True
    return matches


def init_db(db):
    inventory_artwork.init_db(db)
    db.execute('CREATE INDEX IF NOT EXISTS cards_received ON cards(received_at DESC,id)')
    db.execute('CREATE INDEX IF NOT EXISTS cards_name ON cards(name COLLATE NOCASE,id)')
    db.execute('CREATE INDEX IF NOT EXISTS cards_asking_price ON cards(price_cents DESC,id)')
    db.execute('CREATE INDEX IF NOT EXISTS cards_location_status ON cards(location,status)')
    db.execute("CREATE INDEX IF NOT EXISTS stock_register_graders ON cards(grading_company) WHERE kind='graded' AND grading_company<>''")


def _arg(query, key):
    value = query.get(key, [''])
    if not isinstance(value,list) or len(value) != 1:
        raise ledger.LedgerError('Choose one value for ' + key + '.')
    return ledger._text({key:value[0]},key)


def _filters(db, query):
    clauses, values = [], []
    sku = _arg(query, 'product_sku').upper()
    if sku:
        if not products.SKU.fullmatch(sku):
            raise ledger.LedgerError('Choose a valid store SKU.')
        clauses.append('product_sku=?')
        values.append(sku)
    for column, options in (('kind', KINDS), ('status', STATUSES), ('location', None)):
        value = _arg(query, column)
        if value:
            if options and value not in options:
                raise ledger.LedgerError('Unknown inventory ' + column + '.')
            if column=='location':
                clauses.append('location IN (SELECT value FROM json_each(?))')
                values.append(shop_locations.matching(db,value))
            else:
                clauses.append(column + '=?')
                values.append(value)
    stock_class=_arg(query,'stock_class')
    if stock_class=='unclassified':
        clauses.append('stock_class IS NULL')
    elif stock_class:
        if stock_class not in ('used','new','consigned'):
            raise ledger.LedgerError('Unknown inventory class.')
        clauses.append('stock_class=?')
        values.append(stock_class)
    needle = unicodedata.normalize('NFKC',_arg(query,'q'))
    if needle:
        if re.fullmatch(ledger.SKU_PATTERN, needle.upper()):
            clauses.append('id=?')
            values.append(needle.upper())
        else:
            db.create_function('keep_register_match',8,_register_match(db,needle),deterministic=True)
            clauses.append(f"keep_register_match({_SEARCH_TEXT},cert_number,id,number,product_sku,catalog_id,grading_company,grade)")
    return ' WHERE ' + ' AND '.join(clauses) if clauses else '', values


def _scan_fields(db,row):
    card=dict(row)
    card['scan_stock_event']=checkout.stock_revision(db,card['id'])
    card['outdated_sticker']=label_issues.outdated_sticker(db,card)
    return card


def scan_record(db,row):
    return inventory_artwork.attach(db, [_scan_fields(db,row)])[0]


def _scan_records(db,rows):
    return inventory_artwork.attach(db, [_scan_fields(db,row) for row in rows])


def _page_order(query):
    sort = _arg(query, 'sort') or 'recent'
    if sort not in SORTS:
        raise ledger.LedgerError('Unknown inventory sort.')
    raw = _arg(query, 'page') or '1'
    if not re.fullmatch(r'[1-9][0-9]{0,8}',raw):
        raise ledger.LedgerError('Choose a positive page number.')
    return sort, int(raw)


def page(db, query):
    where, params = _filters(db,query)
    sort, requested = _page_order(query)
    count = db.execute('SELECT COUNT(*) FROM cards' + where,params).fetchone()[0]
    pages = max(1, (count + PAGE_SIZE - 1)//PAGE_SIZE)
    number = min(requested,pages)
    items = db.execute('SELECT * FROM cards' + where + ' ORDER BY ' + SORTS[sort] + ' LIMIT ? OFFSET ?',
                       [*params,PAGE_SIZE,(number-1)*PAGE_SIZE])
    return dict(cards=_scan_records(db,items),total=count,page=number,pages=pages,page_size=PAGE_SIZE)



@lru_cache(maxsize=8192)
def _manual_printing(name, set_name, number, language):
    # The catalog matcher checks the complete name, set, collector number and language.
    # A suggested or visually similar image never establishes a printing identity.
    art = catalog.artwork(dict(kind='raw', name=name, set_name=set_name, number=number, language=language))
    return (art or {}).get('catalog_id') or ''


def _printing_key(card_id, kind, sku, linked, name, set_name, number, language, finish, variant):
    if kind in ('sealed', 'accessory'):
        parts = ('product', kind, sku) if sku else ('copy', card_id)
    else:
        name, set_name, number, language, finish, variant = (
            catalog._identity_text(value or '') for value in (name, set_name, number, language, finish, variant))
        if language:
            try:
                language = catalog._lang(language)
            except catalog.CatalogError:
                pass  # Unsupported languages keep their full recorded identity.
        complete = bool(name and set_name and number and language)
        if not linked and complete:
            linked = _manual_printing(name, set_name, number, language)
        if linked:
            parts = ('catalog', linked, language, finish, variant)
        elif complete and finish:
            parts = ('physical', name, set_name, number, language, finish, variant)
        else:
            parts = ('copy', card_id)
    return json.dumps(parts, ensure_ascii=False, separators=(',', ':'))


_GROUP = 'keep_printing(id,kind,product_sku,catalog_id,name,set_name,number,language,finish,catalog_variant)'


def gallery(db, query, *, copies=False):
    """Page whole printings across matching stock, or the individual units of one printing."""
    sort, requested = _page_order(query)
    where, params = _filters(db, query)
    db.create_function('keep_printing', 10, _printing_key, deterministic=True)
    if copies:
        representative = _arg(query, 'id')
        if not re.fullmatch(ledger.SKU_PATTERN, representative):
            raise ledger.LedgerError('Choose a gallery printing.')
        key = db.execute('SELECT ' + _GROUP + ' FROM cards WHERE id=?', (representative,)).fetchone()
        if key is None:
            raise ledger.LedgerError('The gallery printing has changed. Refresh the gallery.', 404)
        where += (' AND ' if where else ' WHERE ') + _GROUP + '=?'
        params.append(key[0])
        total = db.execute('SELECT count(*) FROM cards' + where, params).fetchone()[0]
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        number = min(requested, pages)
        result = db.execute('SELECT * FROM cards' + where + ' ORDER BY ' + SORTS[sort] + ' LIMIT ? OFFSET ?',
                            [*params, PAGE_SIZE, (number-1)*PAGE_SIZE])
        return dict(cards=[dict(row) for row in result], total=total, page=number, pages=pages)
    grouped = (' FROM cards' + where + ' GROUP BY ' + _GROUP)
    total = db.execute('SELECT COUNT(*) FROM (SELECT 1' + grouped + ')', params).fetchone()[0]
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    number = min(requested, pages)
    order = {'name': 'title COLLATE NOCASE, sample', 'price': 'maximum DESC, sample', 'recent': 'recent DESC, sample'}
    rows = db.execute('SELECT min(id) sample, min(name) title, max(received_at) recent, count(*) copies, '
                      'min(price_cents) minimum, max(price_cents) maximum, group_concat(DISTINCT stock_class) classes'
                      + grouped + ' ORDER BY ' + order[sort] + ' LIMIT ? OFFSET ?', [*params, PAGE_SIZE, (number-1)*PAGE_SIZE]).fetchall()
    ids = json.dumps([row['sample'] for row in rows])
    cards = db.execute('SELECT * FROM cards WHERE id IN (SELECT value FROM json_each(?))', (ids,))
    samples = {card['id']: card for card in inventory_artwork.attach(db, [dict(card) for card in cards])}
    items = [dict(card=samples[row['sample']], count=row['copies'], min_cents=row['minimum'], max_cents=row['maximum'],
                  classes=sorted((row['classes'] or '').split(',')) if row['classes'] else []) for row in rows]
    return dict(items=items, total=total, page=number, pages=pages)


def summary(db):
    row = db.execute("""
        SELECT COUNT(*) AS total,
          COUNT(CASE WHEN status='in_stock' THEN 1 END) AS available,
          COUNT(CASE WHEN status IN ('in_stock','held') THEN 1 END) AS on_hand,
          COUNT(CASE WHEN status IN ('in_stock','held') AND stock_class='consigned' THEN 1 END) AS consigned_on_hand,
          COALESCE(SUM(CASE WHEN status IN ('in_stock','held') AND stock_class='consigned' THEN price_cents END),0) AS consigned_ask_cents,
          COUNT(CASE WHEN kind='graded' AND status IN ('in_stock','held') THEN 1 END) AS graded,
          COUNT(CASE WHEN kind='raw' AND status IN ('in_stock','held') THEN 1 END) AS raw,
          COALESCE(SUM(CASE WHEN status IN ('in_stock','held') THEN cost_cents END),0) AS cost_cents,
          COALESCE(SUM(CASE WHEN status IN ('in_stock','held') THEN price_cents END),0) AS ask_cents
        FROM cards""").fetchone()
    return dict(dict(row),locations=shop_locations.names(db))


def pinned(db, query):
    ids = query.get('pin',[])
    if len(ids)>205 or any(not isinstance(i,str) or not re.fullmatch(ledger.SKU_PATTERN,i) for i in ids):
        raise ledger.LedgerError('Invalid inventory IDs for this workspace.')
    if not ids:
        return []
    placeholders=','.join('?' for _ in ids)
    return _scan_records(db,db.execute(f'SELECT * FROM cards WHERE id IN ({placeholders})',ids))


def export(db, query):
    """Export the filtered register and record its immutable ledger cut-off in each row."""
    where, params = _filters(db,query)
    cutoff = db.execute('SELECT COALESCE(MAX(id),0) FROM events').fetchone()[0]
    stream = io.StringIO(newline='')
    fields = (*CSV_COLUMNS,'as_of_event')
    writer = csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore')
    writer.writeheader()
    for row in db.execute('SELECT * FROM cards' + where + ' ORDER BY location,name COLLATE NOCASE,id',params):
        data = dict(row,currency='EUR',as_of_event=cutoff)
        writer.writerow({key:accounting.csv_cell(value) for key,value in data.items()})
    return stream.getvalue().encode('utf-8-sig')


def counts(db):
    lengths = ','.join('json_array_length('+field+') AS '+field+'_count' for field in ledger._COUNT_ARRAYS)
    quantity_units = """COALESCE((SELECT SUM(json_extract(q.value,'$.counted')) FROM events e
        JOIN json_each(e.data,'$.quantity_counts') q WHERE e.kind='stocktake'
        AND json_extract(e.data,'$.stocktake.id')=stocktakes.id),0) AS quantity_units"""
    return [dict(row) for row in db.execute('SELECT id,location,reference,status,created_at,completed_at,'+quantity_units+','
              'created_name,completed_name,coalesce(json_array_length(quantity_skus),0) AS quantity_skus_count,'+lengths+' FROM stocktakes ORDER BY created_at DESC,id')]


def count_results(db, count_id, params):
    row = db.execute('SELECT status FROM stocktakes WHERE id=?',(count_id,)).fetchone()
    if row is None:
        raise ledger.LedgerError('Stocktake not found.',404)
    field = _arg(params,'field') or 'missing_ids'
    if field not in ('missing_ids','unexpected_ids','changed_ids','duplicate_ids'):
        raise ledger.LedgerError('Choose a discrepancy type.')
    raw = _arg(params,'offset') or '0'
    if not re.fullmatch(r'0|[1-9][0-9]{0,8}',raw):
        raise ledger.LedgerError('Invalid result cursor.')
    if row['status'] != 'completed':
        raise ledger.LedgerError('Finish the stocktake to view its discrepancies.',409)
    offset = int(raw)
    found = db.execute(f"""SELECT scan.value AS id,c.name FROM stocktakes t
        JOIN json_each(t.{field}) scan LEFT JOIN cards c ON c.id=scan.value
        WHERE t.id=? LIMIT 41 OFFSET ?""",(count_id,offset)).fetchall()
    return dict(field=field,items=[dict(item) for item in found[:40]],next_offset=offset+40 if len(found)>40 else None)
