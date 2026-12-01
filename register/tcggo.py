"""English card identities and optional variant-level Cardmarket cross-references.

The public schema is at https://www.tcggo.com/api-docs/v1/. TCGGO's
internal numeric ID, Pokémon TCG ID and Cardmarket product ID are distinct.
"""
import datetime
from collections import OrderedDict
import http.client
import json
import re
from threading import Lock
import time
import unicodedata
from urllib.parse import urlencode

from brand_settings import env
from keep_secrets import rapidapi_key


HOST = 'cardmarket-api-tcg.p.rapidapi.com'
MAX_RESPONSE = 1024 * 1024
_BASE_FINISHES = {
    'normal': 'Normal', 'regular': 'Normal', 'non holo': 'Normal', 'non holofoil': 'Normal',
    'holo': 'Holo', 'holofoil': 'Holo',
}
_ID = re.compile(r'[1-9][0-9]{0,11}\Z')
_NUMBER = re.compile(r'[a-z0-9][a-z0-9.-]{0,23}\Z', re.I)
_FINISH_SUFFIX = re.compile(r'\s*\(([^()]*)\)\s*$')
_NM_FIELDS = {'en':'lowest_near_mint', 'de':'lowest_near_mint_DE', 'fr':'lowest_near_mint_FR',
              'es':'lowest_near_mint_ES', 'it':'lowest_near_mint_IT', 'ja':'lowest_near_mint_JP',
              'ko':'lowest_near_mint_KR', 'zh-tw':'lowest_near_mint_TC'}
_low_rows = OrderedDict()
_low_lock = Lock()


class ProviderError(ValueError):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def configured():
    return bool((rapidapi_key() or '').strip())


def variant_access_enabled():
    return env('TCGGO_VARIANT_ACCESS') == '1'


def _key():
    key = (rapidapi_key() or '').strip()
    if not key or not key.isascii() or not key.isprintable():
        raise ProviderError('Check the TCGGO API key configuration.', 503)
    return key


def _read(path, key):
    # HTTPSConnection uses this single host and does not follow redirects.
    conn = http.client.HTTPSConnection(HOST, timeout=6)
    try:
        conn.request('GET', path, headers={
            'Accept': 'application/json', 'X-RapidAPI-Host': HOST, 'X-RapidAPI-Key': key,
        })
        response = conn.getresponse()
        if response.status == 429:
            raise ProviderError('TCGGO lookup quota is temporarily unavailable.', 503)
        if response.status in (401, 403):
            raise ProviderError('Check the TCGGO subscription and API key.', 503)
        if response.status != 200:
            raise ProviderError('TCGGO could not complete the lookup.')
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ProviderError('TCGGO returned an oversized catalog response.')
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ProviderError('TCGGO returned an invalid catalog response.')
        return result
    except (OSError, http.client.HTTPException):
        raise ProviderError('TCGGO could not be reached.') from None
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ProviderError('TCGGO returned an invalid catalog response.') from None
    finally:
        conn.close()


def _text(value):
    if not isinstance(value, str):
        return ''
    return ' '.join(unicodedata.normalize('NFC', value).casefold().split())


def _finish(value):
    return _BASE_FINISHES.get(_text(value).replace('-', ' ').replace('_', ' '))


def _id(value):
    return str(value) if _ID.fullmatch(str(value)) else ''


def _number(value):
    if type(value) not in (int, str):
        return ''
    raw = str(value).strip().casefold()
    if not _NUMBER.fullmatch(raw) or not any(c.isdigit() for c in raw):
        return ''
    return str(int(raw)) if raw.isascii() and raw.isdigit() else raw


def _base_name(name):
    """Return only explicit, whole base-finish suffixes, preserving names like Unown (A)."""
    suffix = _FINISH_SUFFIX.search(name)
    if suffix and _finish(suffix[1]):
        return name[:suffix.start()].strip(), _finish(suffix[1])
    return name, None


def _printing(record):
    catalog_id = record.get('catalog_id') or record.get('id') or ''
    if (not isinstance(catalog_id, str) or not catalog_id.startswith('tcgdex:en:')
            or _text(record.get('language')) not in ('english', 'en')
            or not _text(record.get('set_name')) or not _text(record.get('name'))):
        return None
    parts = str(record.get('number') or '').strip().split('/')
    local_number = _number(parts[0])
    printed_total = _number(parts[1]) if len(parts) == 2 else _number(record.get('official_count') or '')
    if not local_number or len(parts) > 2 or (len(parts) == 2 and not printed_total):
        return None
    # TCGdex and Pokémon TCG API use different spellings for some set IDs
    # (e.g. sv03-223 vs sv3-223, swsh12.5gg-GG69 vs swsh12pt5gg-GG69).
    set_id, sep, number = catalog_id.removeprefix('tcgdex:en:').rpartition('-')
    if not sep or not set_id or _number(number) != local_number:
        return None
    set_id = re.sub(r'^sv0(?=[1-9])', 'sv', set_id)
    set_id = re.sub(r'^((?:swsh|sv)\d+)\.5', r'\1pt5', set_id)
    if number.isascii() and number.isdigit():
        number = str(int(number))
    return f'{set_id}-{number}', local_number, printed_total


def _same_printing(row, record, printing, *, variants, allow_episode_code=False):
    catalog_id, local_number, printed_total = printing
    episode = row.get('episode')
    if not isinstance(episode, dict) or not isinstance(row.get('name'), str):
        return False
    base_name, _ = _base_name(row['name'])
    if (row.get('type') != 'singles' or _text(row.get('lang')) != 'en'
            or _text(episode.get('lang')) != 'en' or _text(base_name) != _text(record['name'])
            or _text(episode.get('name')) != _text(record['set_name'])
            or _number(row.get('card_number')) != local_number):
        return False
    tcgid = _text(row.get('tcgid'))
    if tcgid != _text(catalog_id):
        # Some TCGGO sets use the printed episode code (30C-064 vs TCGdex 30th-064).
        # Only accept that spelling after the catalog's unique edition product ID matched.
        code, separator, number = tcgid.rpartition('-')
        if (not allow_episode_code or not separator or not code or code != _text(episode.get('code'))
                or _number(number) != local_number):
            return False
    if variants:
        # Early editions can share a TCG ID and finish but have different market products.
        try:
            release = datetime.date.fromisoformat(episode.get('released_at', ''))
        except (TypeError, ValueError):
            return False
        if release.year < 2004:
            return False
    return not printed_total or _number(episode.get('cards_printed_total')) == printed_total


def _candidate(record, row, product, proof):
    url = f'https://{HOST}/pokemon/cards/{row["id"]}'
    return {
        'source': 'tcggo', 'source_id': str(row['id']), 'source_url': url, 'cardmarket_id': product,
        'label': f"{record['name']} · {record['finish']}", 'guide_field': 'trend',
        'name': record['name'], 'set_name': record['set_name'], 'number': record['number'],
        'language': record['language'], 'finish': record['finish'],
        'evidence': {
            'source': 'tcggo', 'source_url': url,
            'observed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
            'tcgid': row['tcgid'], 'source_id': str(row['id']), 'cardmarket_id': product,
            'set_name': row['episode']['name'], 'card_name': row['name'],
            'card_number': str(row['card_number']), 'language': row['lang'], 'finish_evidence': proof,
        },
    }


def _search(record, printing, key, *, variants):
    query = {'lang': 'en', 'tcgid': printing[0]}
    if variants:
        query['include_variants'] = '1'
    response = _read('/pokemon/cards/search?' + urlencode(query), key)
    row = _one_search_result(response)
    if not row or not _same_printing(row, record, printing, variants=variants):
        return None
    return row


def _one_search_result(response):
    rows = response.get('data')
    if not isinstance(rows, list):
        raise ProviderError('TCGGO returned an invalid search response.')
    # Search truncation makes apparent uniqueness inconclusive.
    paging = response.get('paging')
    if (not isinstance(paging, dict) or type(paging.get('current')) is not int or paging['current'] != 1
            or type(paging.get('total')) is not int or paging['total'] != 1 or type(response.get('results')) is not int
            or response['results'] != len(rows) or len(rows) != 1):
        return None
    row = rows[0]
    if not isinstance(row, dict) or not _id(row.get('id')):
        return None
    return row


def _low_search(path, key):
    now = time.monotonic()
    with _low_lock:
        hit = _low_rows.get(path)
        if hit and now < hit[0]:
            _low_rows.move_to_end(path)
            return hit[1:]
    row = _one_search_result(_read(path,key))
    observed = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
    with _low_lock:
        _low_rows[path] = (now + 300, row, observed)
        if len(_low_rows) > 128:
            _low_rows.popitem(last=False)
    return row, observed


def _low_edition(detail, record, printing):
    """Establish which physical edition can use the provider's single NM price field."""
    import catalog_mapping
    finish = catalog_mapping._finish(printing['finish'])
    if not finish:
        return None
    variant = _text(printing.get('variant'))
    product = _id(printing.get('cardmarket_id'))
    editions = catalog_mapping._edition_options(detail,record['source_url'])['candidates']
    if editions:
        matches = [e for e in editions if catalog_mapping._finish(e['finish']) == finish
                   and _text(e['variant']) == variant and (not product or product == e['cardmarket_id'])]
        if len(matches) != 1:
            return None
        linked = matches[0]['cardmarket_id']
        if linked and sum(e['cardmarket_id']==linked for e in editions) == 1:
            return {'product':linked,'base':False}
        # TCGGO's base prices are separate from linked reverse/stamped variant prices.
        # A base response cannot price one of multiple editions sharing the same product.
        base_editions = [e for e in editions if catalog_mapping._finish(e['finish']) in ('normal','holo')]
        if len(base_editions) != 1 or matches[0] != base_editions[0]:
            return None
    else:
        flags = detail.get('variants')
        if not isinstance(flags,dict) or [f for f in ('normal','holo') if flags.get(f) is True] != [finish]:
            return None
    if variant or finish == 'reverse' or record['language_code'] != 'en':
        return None
    return {'product':product,'base':True}


def condition_low_result(printing):
    """Return a dated price or the reason this provider could not price the selection."""
    import catalog
    import catalog_mapping
    import integrations
    import tcgplayer_benchmark

    def missing(status, detail):
        return None, dict(source='TCGGO', status=status, detail=detail)

    if _text(printing.get('condition')) not in ('nm','near mint') or printing.get('kind','raw') != 'raw':
        return missing('unsupported', 'TCGGO supplies condition lows for raw Near Mint cards only.')
    if not printing.get('catalog_id'):
        return missing('unverified', 'Select a catalog printing to check its TCGGO price.')
    record = catalog.get(printing['catalog_id'])
    lang = record['language_code']
    field = _NM_FIELDS.get(lang)
    if not field or (lang=='ja' and not variant_access_enabled()):
        return missing('unsupported', 'This TCGGO connection does not cover the selected language.')
    if not configured():
        return missing('unconfigured', 'The store has no TCGGO connection configured.')
    detail = tcgplayer_benchmark._detail(record)
    if not detail:
        return missing('catalog_error', 'TCGdex edition details could not be verified for this lookup.')
    edition = _low_edition(detail, record, printing)
    if not edition:
        return missing('unverified', 'The catalog could not identify a distinct TCGGO price for this edition.')
    product = edition['product']
    identity = _printing(record)
    if not product and not identity:
        return missing('unverified', 'The catalog has no verified identifier for this TCGGO lookup.')
    query = {'cardmarket_id':product} if product else {'tcgid':identity[0]}
    game = 'pokemon-jp' if lang=='ja' else 'pokemon'
    path = f'/{game}/cards/search?' + urlencode(dict(query,currency='EUR'))
    try:
        row, observed = _low_search(path, _key())
    except ProviderError as exc:
        return missing('provider_error', str(exc))
    if (not row or row.get('type') != 'singles' or not _id(row.get('cardmarket_id'))
            or _text(row.get('lang')) not in (('jp','ja') if lang=='ja' else ('en',))
            or not isinstance(row.get('name'),str) or (product and _id(row.get('cardmarket_id')) != product)):
        return missing('unverified', 'TCGGO did not return one matching Cardmarket product.')
    suffix = _FINISH_SUFFIX.search(row['name'])
    stated = catalog_mapping._finish(suffix[1]) if suffix else None
    if stated:
        if stated != catalog_mapping._finish(printing['finish']):
            return missing('unverified', 'The finish on the TCGGO record differs from the selected finish.')
        row = dict(row, name=row['name'][:suffix.start()].strip())
    if lang=='en' and (not identity or not _same_printing(row,record,identity,variants=edition['base'],
                                                          allow_episode_code=bool(product and not edition['base']))):
        return missing('unverified', 'The TCGGO record could not be verified against this printing.')
    prices = row.get('prices')
    market = prices.get('cardmarket') if isinstance(prices,dict) else None
    if not isinstance(market,dict) or market.get('currency')!='EUR' or market.get(field) is None:
        return missing('no_price', 'TCGGO has no Near Mint EUR low for this printing and language.')
    try:
        cents = integrations._cents(integrations._number(market[field]))
    except integrations.IntegrationError:
        cents = None
    if not cents:
        return missing('no_price', 'TCGGO returned no usable Near Mint EUR low for this printing and language.')
    price = dict(low_cents=cents, currency='EUR', condition=printing['condition'], language=printing['language'],
                 source='TCGGO', field=field, observed_at=observed, cardmarket_id=str(row['cardmarket_id']),
                 source_url=f'https://{HOST}/{game}/cards/{row["id"]}')
    return price, None


def condition_low(printing):
    """Read the condition-specific price when available."""
    return condition_low_result(printing)[0]


def lookup_identity(record):
    """Cross-check an English catalog entry using the base search included in Pro."""
    printing = _printing(record)
    if not printing:
        return None
    row = _search(record, printing, _key(), variants=False)
    if not row:
        return None
    # A base identity can be shared by several market products. Only emit
    # fields the base result can establish, even if it also contains prices.
    return {
        'source': 'TCGGO', 'source_id': str(row['id']), 'tcgid': row['tcgid'],
        'source_url': f'https://{HOST}/pokemon/cards/{row["id"]}',
        'name': _base_name(row['name'])[0], 'set_name': row['episode']['name'],
        'number': str(row['card_number']), 'language': 'English',
        'observed_at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),
    }


def lookup(record):
    """Suggest an explicitly identified ordinary EN market product for manager review."""
    physical_finish = _finish(record.get('finish'))
    printing = _printing(record)
    if record.get('kind') != 'raw' or not physical_finish or not printing:
        return None
    if not variant_access_enabled():
        raise ProviderError('TCGGO variant lookups require a configured Ultra or Mega subscription.', 409)
    key = _key()
    row = _search(record, printing, key, variants=True)
    if not row:
        return None
    base_id = str(row['id'])

    # Many search results describe the design without specifying foil/edition.
    # A rarity or a second numeric ID is insufficient evidence of that finish.
    _, suffix = _base_name(row['name'])
    variants = row.get('variants', [])
    if not isinstance(variants, list) or any(not isinstance(v, dict) for v in variants):
        return None
    if suffix == physical_finish and not variants:
        product = _id(row.get('cardmarket_id'))
        return _candidate(record, row, product, row['name']) if product else None

    # A linked variant's id belongs to TCGGO. Read that record to obtain its
    # own explicit cardmarket_id; never substitute either the parent or variant id.
    matches = [v for v in variants if _finish(v.get('type')) == physical_finish
               and _finish(v.get('label')) == physical_finish]
    if suffix or len(matches) != 1:
        return None
    for variant in variants:
        label = _text(variant.get('label')).replace('-', ' ').replace('_', ' ')
        if not _finish(label) and label not in ('reverse holo', 'reverse holofoil'):
            return None
    variant_id = _id(matches[0].get('id'))
    if not variant_id or variant_id == base_id:
        return None
    detail = _read('/pokemon/cards/' + variant_id, key).get('data')
    if (not isinstance(detail, dict) or _id(detail.get('id')) != variant_id
            or not _same_printing(detail, record, printing, variants=True)):
        return None
    _, detail_finish = _base_name(detail['name'])
    if detail_finish and detail_finish != physical_finish:
        return None
    product = _id(detail.get('cardmarket_id'))
    proof = f"TCGGO {base_id} links variant {variant_id} as {matches[0]['label']}"
    return _candidate(record, detail, product, proof) if product else None
