"""Display printing references alongside physical copies, independently of the accounting ledger."""
import hashlib
import json
import re
from urllib.parse import urlsplit

import catalog
import ledger


PROVIDERS = {'images.tcggo.com':'TCGGO', 'assets.tcgdex.net':'TCGdex',
             'www.pokemon-card.com':'Pokémon Card Game Japan',
             'images.scrydex.com':'Scrydex','tcgplayer-cdn.tcgplayer.com':'TCGplayer',
             'pokumon.com':'Pokumon','www.pokewiki.de':'PokéWiki'}
REFERENCE_SITES = {
    'Scrydex':'scrydex.com','Pokémon Card Game Japan':'www.pokemon-card.com',
    'TCGplayer':'www.tcgplayer.com','Pokumon':'pokumon.com','TCGdex':'api.tcgdex.net','PokéWiki':'www.pokewiki.de',
}
IMAGE_PATHS = {
    'Pokémon Card Game Japan':r'/assets/images/card_images/(?:large|small)/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+\.jpg',
    'Scrydex':r'/pokemon/[A-Za-z0-9_-]+/(?:small|medium|large)',
    'TCGplayer':r'/product/[0-9]+_in_[0-9]+x[0-9]+\.jpg',
    'Pokumon':r'/wp-content/uploads/[0-9]{4}/[0-9]{2}/[A-Za-z0-9_-]+\.jpg',
    'PokéWiki':r'/images/[0-9a-f]/[0-9a-f]{2}/[A-Za-z0-9_%()-]+\.jpg',
}
RECEIPT = re.compile(r'Rafchu founders test / ([0-9a-f]{64}) / copy [1-9][0-9]*(?: / price unavailable)?')
PRINTING = ('name', 'set_name', 'number', 'language')


def init_db(db):
    import artwork_review
    artwork_review.init_db(db)
    db.execute("""CREATE TABLE IF NOT EXISTS copy_reference_art(
        card_id TEXT PRIMARY KEY REFERENCES cards(id), receipt_id INTEGER NOT NULL REFERENCES events(id),
        printing TEXT NOT NULL, source TEXT NOT NULL, image_url TEXT NOT NULL, thumbnail_url TEXT NOT NULL)""")
    with db:
        db.execute('BEGIN IMMEDIATE')
        columns = {r[1] for r in db.execute('PRAGMA table_info(copy_reference_art)')}
        for name in ('match_note','reference_url'):
            if name not in columns:
                db.execute(f"ALTER TABLE copy_reference_art ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")


def _printing(card):
    return json.dumps([card.get(key, '') for key in PRINTING], ensure_ascii=False, separators=(',', ':'))


def _validate_url(url, source):
    if not isinstance(source,str) or source not in PROVIDERS.values():
        raise ledger.LedgerError('Unknown artwork source.')
    if not isinstance(url, str) or len(url) > 900 or not url.isascii() or not url.isprintable():
        raise ledger.LedgerError('Supply a public printing image URL.')
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise ledger.LedgerError('Supply a valid printing image URL.') from None
    if (parsed.scheme != 'https' or PROVIDERS.get(parsed.netloc) != source or
            not re.fullmatch(r'/[A-Za-z0-9/_.%~+()-]+', parsed.path) or
            parsed.query or parsed.fragment or '..' in parsed.path.split('/')):
        raise ledger.LedgerError('Use the public image address from the named card catalog.')
    if source in IMAGE_PATHS and not re.fullmatch(IMAGE_PATHS[source],parsed.path):
        raise ledger.LedgerError('Use a card image from the named catalog.')
    return url


def _reference_url(row, source):
    url = ledger._text(row,'reference_url',limit=900)
    if url:
        try:
            parsed = urlsplit(url)
        except ValueError:
            raise ledger.LedgerError('Use a catalog page for this printing.') from None
        if (parsed.scheme != 'https' or parsed.netloc != REFERENCE_SITES.get(source) or
                not parsed.path.startswith('/') or not url.isascii() or not url.isprintable()):
            raise ledger.LedgerError('Use a catalog page from the artwork source.')
    return url


def attach(db, cards):
    """Decorate response copies only. Read stored references in a single statement per page."""
    if not cards:
        return cards
    import artwork_review
    ids = json.dumps([card['id'] for card in cards])
    printings = json.dumps({c['id']:artwork_review.printing(c) for c in cards})
    confirmed = {}
    for result in db.execute("""
        SELECT r.card_id,r.id,r.selected_id,r.candidates FROM json_each(?) AS p
        JOIN artwork_reviews AS r ON r.card_id=p.key AND r.printing=p.value
        WHERE r.status='confirmed' ORDER BY r.id""",(printings,)):
        selected = next((c for c in json.loads(result['candidates']) if c['id']==result['selected_id']),None)
        if not selected:
            continue
        confirmed[result['card_id']] = dict(
            {key:selected[key] for key in ('source','image_url','thumbnail_url','reference_url') if selected.get(key)},
            review_id=result['id'])
    saved = {row['card_id']:row for row in db.execute("""
        SELECT card_id,printing,source,image_url,thumbnail_url,match_note,reference_url FROM copy_reference_art
        WHERE card_id IN (SELECT value FROM json_each(?))""",(ids,))}
    for card in cards:
        row = saved.get(card['id'])
        if card.get('kind') in ('raw','graded') and card['id'] in confirmed:
            card['artwork'] = confirmed[card['id']]
        elif (card.get('kind') in ('raw','graded') and not card.get('catalog_id') and
                row and row['printing'] == _printing(card)):
            card['artwork'] = {key:row[key] for key in ('source','image_url','thumbnail_url','reference_url','match_note') if row[key]}
        else:
            card['artwork'] = catalog.artwork(card) or catalog.suggested_artwork(card)
    return cards


def import_founder_references(db, actor, rows):
    """Match a reviewed image to the immutable source row from original consignment intake."""
    if not db.in_transaction:
        raise RuntimeError('Import references in a register transaction.')
    if not isinstance(rows,list) or not 1 <= len(rows) <= 1000:
        raise ledger.LedgerError('Supply between one and 1000 reviewed image references.')
    receipts = {}
    for event in db.execute("""SELECT id,card_id,data FROM events WHERE actor_id='system:rafchu-founders-import'
                              AND kind='receive'"""):
        data = json.loads(event['data'])
        ref = RECEIPT.fullmatch(data.get('reference',''))
        if ref:
            receipts.setdefault(ref[1], []).append((event['card_id'], event['id'], _printing(data['card'])))
    seen = set()
    changed = 0
    for row in rows:
        if not isinstance(row,dict) or row.keys() - {'source_key','source','image_url','thumbnail_url','match_note','reference_url'}:
            raise ledger.LedgerError('Unexpected fields in an artwork reference.')
        key, source = row.get('source_key'), row.get('source')
        if not isinstance(key,str) or key not in receipts or key in seen:
            raise ledger.LedgerError('Each image must identify one confirmed Rafchu source row.',409)
        if not isinstance(source,str) or source not in PROVIDERS.values():
            raise ledger.LedgerError('Unknown artwork source.')
        seen.add(key)
        image = _validate_url(row.get('image_url'), source)
        thumb = _validate_url(row.get('thumbnail_url') or image, source)
        note = ledger._text(row,'match_note',limit=240)
        page = _reference_url(row,source)
        for card_id, receipt, printing in receipts[key]:
            changed += db.execute("""INSERT INTO copy_reference_art
                (card_id,receipt_id,printing,source,image_url,thumbnail_url,match_note,reference_url)
                VALUES(?,?,?,?,?,?,?,?)
                ON CONFLICT(card_id) DO UPDATE SET source=excluded.source,image_url=excluded.image_url,
                thumbnail_url=excluded.thumbnail_url,match_note=excluded.match_note,reference_url=excluded.reference_url
                WHERE (source,image_url,thumbnail_url,match_note,reference_url) <>
                (excluded.source,excluded.image_url,excluded.thumbnail_url,excluded.match_note,excluded.reference_url)""",
                (card_id,receipt,printing,source,image,thumb,note,page)).rowcount
    if changed:
        digest = hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest()
        ledger.append_admin_event(db,actor,'catalog.artwork_import',dict(updated=changed, manifest_sha256=digest))
    return dict(updated=changed, source_rows=len(seen))
