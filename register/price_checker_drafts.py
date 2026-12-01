"""One editable price-checker draft per operator. Writes run inside the register transaction."""
import json
import re

import checkout
import ledger
import receiving


BODY_LIMIT = 8 * 1024 * 1024
TOKEN = re.compile(r'[a-zA-Z0-9_-]{1,128}\Z')


def init_db(db):
    db.execute("""CREATE TABLE IF NOT EXISTS price_checker_drafts(
        operator_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, draft TEXT)""")


def read(db, actor):
    row = db.execute('SELECT revision,draft FROM price_checker_drafts WHERE operator_id=?', (actor['id'],)).fetchone()
    return dict(operator_id=actor['id'], revision=row['revision'] if row else 0,
                draft=json.loads(row['draft']) if row and row['draft'] else None)


def _require(test):
    if not test:
        raise ledger.LedgerError('The price-checker draft contains invalid or unsupported fields.')


def _fields(obj, allowed):
    _require(isinstance(obj, dict) and set(obj) <= set(allowed.split()))


def _text(value):
    return isinstance(value, str) and len(value) <= 4096


def _flat(obj, fields):
    _fields(obj, fields)
    _require(all(v is None or _text(v) or type(v) in (int, bool) for v in obj.values()))


def _token(value):
    return isinstance(value, str) and bool(TOKEN.fullmatch(value))


def _printing(item):
    _flat(item, 'id name set_name number language official_count source thumbnail_url image_url')
    _require(all(_text(item.get(k)) for k in ('id', 'name', 'set_name', 'number', 'language')))


def _quote(quote):
    if quote is not None:
        _flat(quote, 'quote_id expires_at status market_cents market_source restored')
        _require(_token(quote.get('quote_id')))


def _line(line):
    basic = 'id token kind condition finish variant grading_company grade cert_number cardladder_id cardmarket_id quantity manual'
    _fields(line, basic+' item quote previousQuote refreshToken products edition customEdition editedFinish scanDefaults')
    _require(all(_text(line.get(k)) for k in basic.split() if k != 'quantity'))
    _require(_token(line['id']) and _token(line['token']) and line['kind'] in ('raw', 'graded'))
    _require(type(line.get('quantity')) is int or _text(line.get('quantity')))
    _require('refreshToken' not in line or _token(line['refreshToken']))
    _require(line.get('edition') is None or type(line['edition']) is int)
    _require(all(type(line.get(k, False)) is bool for k in ('customEdition', 'editedFinish')))
    _printing(line.get('item'))
    _quote(line.get('quote'))
    _quote(line.get('previousQuote'))
    if line.get('scanDefaults') is not None:
        _flat(line['scanDefaults'], 'condition finish')
    products = line.get('products')
    if products is not None:
        _fields(products, 'finishes candidates')
        _require(isinstance(products.get('finishes'), list) and all(_text(f) for f in products['finishes']))
        _require(isinstance(products.get('candidates'), list))
        for candidate in products['candidates']:
            _flat(candidate, 'finish variant cardmarket_id label')


def _trade(trade):
    _fields(trade, 'outgoing cash_direction cash_amount')
    _require(trade.get('cash_direction') in ('none','paid','received') and
             _text(trade.get('cash_amount')) and len(trade['cash_amount']) <= 16)
    rows = trade.get('outgoing')
    _require(isinstance(rows,list) and len(rows) <= checkout.MAX_LINES)
    ids = set()
    for row in rows:
        _fields(row, 'card_id name expected_price_cents expected_stock_event agreed_value')
        card = row.get('card_id')
        _require(isinstance(card,str) and re.fullmatch(r'(?:TK|CC)-[0-9A-F]{16}',card) and card not in ids)
        ids.add(card)
        _require(_text(row.get('name')) and len(row['name']) <= 300 and _text(row.get('agreed_value')) and
                 len(row['agreed_value']) <= 16 and type(row.get('expected_price_cents')) is int and
                 0 <= row['expected_price_cents'] <= 999999999999 and type(row.get('expected_stock_event')) is int and
                 0 < row['expected_stock_event'] <= 2**53-1)


def _validate(draft):
    _fields(draft, 'method location transfer_reference reference lines scanReview instinct research_target_id negotiated_total trade')
    lines = draft.get('lines')
    _require(draft.get('method') in ('cash', 'bank', 'store_credit', 'trade') and
             all(_text(draft.get(k)) for k in ('location', 'transfer_reference')) and
             isinstance(lines, list) and len(lines) <= receiving.MAX_LINES)
    if 'negotiated_total' in draft:
        _require(_text(draft['negotiated_total']) and len(draft['negotiated_total']) <= 16)
    if 'trade' in draft:
        _trade(draft['trade'])
    ref = draft.get('reference', '')
    _require(_text(ref) and len(ref) <= 128 and (not lines or ref.strip()))
    for line in lines:
        _line(line)
    _require(len({line['id'] for line in lines}) == len(lines))
    if 'research_target_id' in draft:
        _require(_text(draft['research_target_id']))
    request = draft.get('instinct')
    if request is not None:
        _fields(request, 'key quote_ids lot_ids target_id result')
        _require(_token(request.get('key')) and _text(request.get('target_id', '')))
        for ids in (request.get('quote_ids'), request.get('lot_ids', [])):
            _require(isinstance(ids, list) and len(ids) <= receiving.MAX_LINES and all(_token(q) for q in ids))
        if request.get('result') is not None:
            _flat(request['result'], 'id target_id status delivery completed_count card_count')
    review = draft.get('scanReview')
    if review is not None:
        _fields(review, 'cards notice')
        _require(isinstance(review.get('cards'), list) and len(review['cards']) <= receiving.MAX_LINES and
                 _text(review.get('notice', '')))
        seen = set()
        for row in review['cards']:
            _require(isinstance(row, dict))
            _flat({k:v for k,v in row.items() if k != 'candidates'},
                  'id reading selected note quantity kind finish condition grading_company grade confirmed searchOpen '
                  'query language identityConfident auto assumedFinish')
            _require(_token(row.get('id')) and row['id'] not in seen and
                     all(_text(row.get(k)) for k in ('grade','grading_company','query','language')) and
                     isinstance(row.get('candidates'), list) and len(row['candidates']) <= 24)
            seen.add(row['id'])
            for item in row['candidates']:
                _printing(item)


def write(db, actor, payload):
    _fields(payload, 'operator_id revision draft')
    _require(set(payload) == {'operator_id', 'revision', 'draft'} and type(payload['revision']) is int and
             payload['revision'] >= 0)
    if payload['operator_id'] != actor['id']:
        raise ledger.LedgerError('The signed-in operator changed. Reopen the price checker.', 403)
    draft = payload['draft']
    current = read(db, actor)
    if draft is not None:
        _validate(draft)
        if db.execute("""SELECT 1 FROM events WHERE kind='buy_in.settled'
                         AND json_extract(data,'$.reference_key')=?""", (receiving._key(draft.get('reference','')),)).fetchone():
            return dict(current, conflict=True, settled=True)
    if current['draft'] == draft:
        return current  # Includes replay after a lost response and avoids a hosted snapshot write.
    if payload['revision'] != current['revision']:
        return dict(current, conflict=True)
    revision = current['revision'] + 1
    db.execute("""INSERT INTO price_checker_drafts(operator_id,revision,draft) VALUES(?,?,?)
                  ON CONFLICT(operator_id) DO UPDATE SET revision=excluded.revision,draft=excluded.draft""",
               (actor['id'], revision, json.dumps(draft, separators=(',',':')) if draft is not None else None))
    return dict(operator_id=actor['id'], revision=revision, draft=draft)


def check_settlement(db, actor, revision, reference):
    current = read(db, actor)
    if (type(revision) is not int or revision != current['revision'] or
            (current['draft'] or {}).get('reference') != reference):
        raise ledger.LedgerError('The saved draft changed on another device. Review it before recording payment.', 409)


def clear_settled(db, actor, reference):
    db.execute("""UPDATE price_checker_drafts SET revision=revision+1,draft=NULL
                  WHERE operator_id=? AND json_extract(draft,'$.reference')=?""", (actor['id'], reference))
