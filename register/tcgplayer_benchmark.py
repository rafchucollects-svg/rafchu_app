"""TCGplayer Market Price for an exact English printing, with a dated ECB EUR equivalent."""
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from http.client import HTTPException
import re
import ssl
import subprocess
import sys
from threading import Lock
import time
from urllib.error import URLError
from urllib.request import Request, build_opener
from xml.etree import ElementTree

import catalog
import catalog_mapping
import integrations

PROVIDER = 'TCGplayer via TCGdex'
MAX_AGE = timedelta(hours=72)
ECB_URL = 'https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml'
ECB_NAMESPACE = 'http://www.ecb.int/vocabulary/2002-08-01/eurofxref'
ECB_MAX_AGE = timedelta(days=7)  # Covers weekends and consecutive TARGET holidays.
ECB_SIZE_LIMIT = 32 * 1024
_FINISH = {'normal': 'normal', 'holo': 'holofoil', 'reverse': 'reverse-holofoil'}
_cache = OrderedDict()
_lock = Lock()
_fx_lock = Lock()
_fx_cache = None


def _read_ecb():
    request = Request(ECB_URL, headers={'Accept':'application/xml', 'User-Agent':'RafchuRegister-Counter/1'})
    try:
        with build_opener(catalog_mapping.NoRedirect()).open(request, timeout=3) as response:
            return response.read(ECB_SIZE_LIMIT + 1)
    except URLError as exc:
        # Some Mac Python installations lack an issuer trusted by the macOS system keychain.
        if (sys.platform != 'darwin' or not isinstance(exc.reason, ssl.SSLCertVerificationError)
                or getattr(exc.reason, 'verify_code', None) not in (20, 21)):
            raise
    return _read_ecb_macos()


def _read_ecb_macos():
    # Apple ships curl with native certificate verification. Disable user config and redirects.
    # The fixed write-out trailer lets us verify both HTTP status and media type.
    command = ['/usr/bin/curl', '--disable', '--fail', '--silent', '--proto', '=https',
               '--max-redirs', '0', '--max-time', '3', '--max-filesize', str(ECB_SIZE_LIMIT),
               '--header', 'Accept: application/xml', '--user-agent', 'RafchuRegister-Counter/1',
               '--write-out', '\n%{http_code}\n%{content_type}', ECB_URL]
    limit = ECB_SIZE_LIMIT + 256
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env={}) as child:
        data = child.stdout.read(limit + 1)
        if len(data) > limit:
            child.kill()
            raise ValueError('Oversized ECB reference response.')
        if child.wait() != 0:
            raise OSError('macOS could not fetch the ECB reference document.')
    parts = data.rsplit(b'\n', 2)
    if len(parts) != 3:
        raise ValueError('Incomplete ECB reference response.')
    body, status, media_type = parts
    if (status != b'200' or len(body) > ECB_SIZE_LIMIT or
            media_type.lower().partition(b';')[0].strip() not in (b'text/xml', b'application/xml')):
        raise ValueError('Unexpected ECB reference response.')
    return body


def _ecb_day(content, today):
    if len(content) > ECB_SIZE_LIMIT or b'<!DOCTYPE' in content.upper() or b'<!ENTITY' in content.upper():
        raise ValueError('Unexpected ECB reference document.')
    root = ElementTree.fromstring(content)
    if root.tag != '{http://www.gesmes.org/xml/2002-08-01}Envelope':
        raise ValueError('Unexpected ECB reference envelope.')
    cube = '{' + ECB_NAMESPACE + '}Cube'
    days = root.findall(f'{cube}/{cube}')
    if len(days) != 1:
        raise ValueError('Expected a single ECB reference date.')
    day = date.fromisoformat(days[0].get('time',''))
    if day.weekday() >= 5 or day > today:
        raise ValueError('The ECB reference date is outside the business-day window.')
    return day, days[0]


def _currency_rate(table, code):
    matches = table.findall(f"{{{ECB_NAMESPACE}}}Cube[@currency='{code}']")
    rate = matches[0].get('rate', '') if len(matches) == 1 else ''
    if not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,8})?',rate) or Decimal(rate) <= 0:
        raise ValueError('Expected one positive currency rate per EUR.')
    return rate


def _parse_ecb(content, today):
    day, table = _ecb_day(content, today)
    if day < today - ECB_MAX_AGE:
        raise ValueError('The ECB reference date is outside the business-day window.')
    rate = _currency_rate(table, 'USD')
    return dict(source='European Central Bank', source_url=ECB_URL, as_of=day.isoformat(), usd_per_eur=rate)


def _ecb_rate(today):
    global _fx_cache
    with _fx_lock:
        now = time.monotonic()
        next_check, last = _fx_cache or (0,None)
        if last and not today - ECB_MAX_AGE <= date.fromisoformat(last['as_of']) <= today:
            last = None
            next_check = 0
        if now >= next_check:
            try:
                fresh = _parse_ecb(_read_ecb(), today)
                if not last or fresh['as_of'] >= last['as_of']:
                    last = fresh
                delay = 900
            except (OSError, ValueError, LookupError, HTTPException, ElementTree.ParseError):
                delay = 45
            _fx_cache = (now + delay,last)
        return dict(last) if last else None



_display_lock = Lock()
_display_cache = None


def inventory_display_rates():
    """The ECB quotes units of foreign currency per euro. Read-only, independent of sale amounts."""
    global _display_cache
    now = datetime.now(timezone.utc)
    today = now.date()
    with _display_lock:
        expiry, previous, failed = _display_cache or (0, None, False)
        clock = time.monotonic()
        if clock >= expiry:
            try:
                day, table = _ecb_day(_read_ecb(), today)
                rates = {code: _currency_rate(table, code) for code in ('NOK', 'SEK')}
                if previous and day.isoformat() < previous['as_of']:
                    raise ValueError('The ECB feed is older than the cached observation.')
                previous = dict(as_of=day.isoformat(), rates=rates, checked_at=now.isoformat(timespec='seconds'))
                failed = False
            except (OSError, ValueError, LookupError, HTTPException, ElementTree.ParseError):
                failed = True
            _display_cache = (clock + (45 if failed else 900), previous, failed)
        result = dict(source='European Central Bank', source_url=ECB_URL, base='EUR', status='unavailable', rates={})
        if previous:
            result.update(previous, rates=dict(previous['rates']))
            if date.fromisoformat(previous['as_of']) < today - ECB_MAX_AGE:
                result.update(status='stale', rates={})
            else:
                result['status'] = 'cached' if failed else 'current'
        return result

def convert_usd(cents):
    """Capture the current dated EUR equivalent of an existing USD-cent amount."""
    unavailable = dict(eur_cents=None,fx=None)
    if type(cents) is not int or not 0 < cents <= 999999999999:
        return unavailable
    fx = _ecb_rate(datetime.now(timezone.utc).date())
    if not fx:
        return unavailable
    # ECB publishes USD per one EUR. Preserve the quoted decimal and round the EUR value only once.
    converted = int((Decimal(cents) / Decimal(fx['usd_per_eur'])).quantize(1,rounding=ROUND_HALF_UP))
    return dict(eur_cents=converted,fx=fx) if 0 < converted <= 999999999999 else unavailable


def _text(value):
    return catalog._identity_text(value) if isinstance(value, str) else ''


def _edition(value):
    return ' '.join(_text(value).replace('-', ' ').replace('·', ' ').split())


def _printing(value):
    """Use the same name, set, denominator and language checks for linked and manual intake."""
    if not all(isinstance(value.get(k), str) and 0 < len(value[k].strip()) <= 200
               for k in ('name','set_name','number','language')):
        return None
    if catalog._lang(value['language']) != 'en':
        return None
    title = _text(value['set_name'])
    number, slash, total = value['number'].partition('/')
    number, total = catalog._number(number), catalog._number(total)
    if not number or (slash and not total):
        return None
    sets, _, cards, _, by_number = catalog._index('en')
    linked = value.get('catalog_id')
    if linked and (not isinstance(linked, str) or not linked.startswith('tcgdex:en:')):
        return None
    possible = [linked[len('tcgdex:en:'):]] if linked else by_number.get(number, ())
    found = []
    for rid in possible:
        row = cards.get(rid)
        if not row:
            continue
        set_name, total_cards = sets[row[3]]
        if (_text(row[1]) == _text(value['name']) and catalog._number(row[0]) == number and
                catalog._matches_art_set('en', title, set_name, row) and catalog._denominator(total, total_cards, number)):
            found.append(rid)
    return catalog.get('tcgdex:en:'+found[0]) if len(found) == 1 else None


def _detail(record):
    key = (record['id'],record['source_revision'])
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() < hit[0]:
            _cache.move_to_end(key)
            return hit[1]
    try:
        detail, _ = catalog_mapping._details(record)
    except (catalog_mapping.MappingError, HTTPException):
        detail = None
    with _lock:
        _cache[key] = (time.monotonic() + (300 if detail else 30), detail)
        _cache.move_to_end(key)
        if len(_cache) > 96:
            _cache.popitem(last=False)
    return detail


def _ids(row):
    refs = row.get('thirdParty')
    return refs if isinstance(refs, dict) else {}


def _us_prices(row):
    pricing = row.get('pricing')
    us = pricing.get('tcgplayer') if isinstance(pricing, dict) else None
    return us if isinstance(us, dict) else {}


def _price_field(row, compare_fields):
    # A single TCGplayer product can sell separate first-edition and unlimited printings,
    # just as another can expose normal and reverse prices. Check the concrete price column.
    base = _FINISH.get(row.get('type'))
    if not base:
        return None
    stamp = row.get('stamp') or []
    if isinstance(stamp, str):
        stamp = [stamp]
    subtype = _edition(row.get('subtype'))
    stamps = {_edition(s) for s in stamp} if isinstance(stamp, list) else set()
    if '1st edition' in stamps or subtype in ('1st edition','first edition'):
        first = '1st-edition-'+base
        return first if first in compare_fields else base
    if subtype == 'unlimited' or (not stamps and not any(row.get(k) for k in ('subtype','foil','variation'))):
        if 'unlimited-'+base in compare_fields:
            return 'unlimited-'+base
    return base


def _select(rows, printing):
    if not isinstance(rows, list) or not 0 < len(rows) <= 200 or not all(isinstance(r,dict) for r in rows):
        return None
    finish = catalog_mapping._finish(printing.get('finish') or '')
    cm = catalog_mapping._product(printing.get('cardmarket_id'))
    qualifier = _edition(printing.get('variant'))
    if not finish or (printing.get('cardmarket_id') and not cm):
        return None
    raw = [r for r in rows if r.get('type')==finish
           and (not cm or catalog_mapping._product(_ids(r).get('cardmarket'))==cm)]
    if not qualifier and len(raw)!=1:
        return None
    choices = []
    for r in raw:
        info = catalog_mapping._variant_candidate(r,include_unlinked=not cm)
        if not info or not info['eligible']:
            continue
        if not cm and not qualifier and info['variant']:
            continue
        if qualifier and qualifier not in (_edition(info['variant']), _edition(info['label'])):
            continue
        choices.append(r)
    if len(choices) != 1:
        return None
    row = choices[0]
    product = catalog_mapping._product(_ids(row).get('tcgplayer'))
    if not product:
        return None
    prices = _us_prices(row)
    field = _price_field(row, prices)
    value = prices.get(field)
    if not isinstance(value,dict) or catalog_mapping._product(value.get('productId'))!=product:
        return None
    # Several catalog variants sometimes point to one US product and indistinguishable finish.
    # A second potential claimant disqualifies the price, even if its cardmarket link is missing.
    related = [r for r in rows if r.get('type')==finish and catalog_mapping._product(_ids(r).get('tcgplayer'))==product]
    if sum(_price_field(r, prices)==field for r in related)!=1:
        return None
    return row, product, field, prices, value


def benchmark(printing):
    result = dict(status='unavailable', market_cents=None, currency='USD', eur_cents=None, fx=None,
                  as_of=None, provider=PROVIDER,
                  source_url=None, price_type='Market Price',
                  detail='A unique English catalog printing, edition and price are required.')
    try:
        record = _printing(printing)
    except catalog.CatalogError:
        return result
    if not record:
        return result
    result['source_url'] = record['source_url']
    detail = _detail(record)
    if not detail:
        return dict(result, detail='TCGdex could not supply pricing details for this printing.')
    selected = _select(detail.get('variants_detailed'), printing)
    if selected is None:
        return dict(result, detail='No distinct TCGplayer price matches this printing, finish and edition.')
    row, product, field, prices, bucket = selected
    result.update(product_id=product, product_url='https://www.tcgplayer.com/product/'+product,
                  variant_id=row['variantId'], price_field=field)
    try:
        if prices.get('unit') != 'USD':
            return dict(result, detail='The source did not specify a USD price.')
        observed = integrations._date(prices.get('updated'))
        result['as_of'] = observed.isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        now = datetime.now(timezone.utc)
        if not now-MAX_AGE <= observed <= now:
            return dict(result, detail='The source timestamp is outside the 72-hour benchmark window.')
        market = bucket.get('marketPrice')
        if type(market) not in (int, float):
            return dict(result, detail='TCGplayer has no numeric Market Price for this edition.')
        cents = integrations._cents(integrations._number(market))
        if not cents:
            return dict(result, detail='TCGplayer has no positive Market Price for this edition.')
    except integrations.IntegrationError:
        return dict(result, detail='The source did not supply a valid timestamp and Market Price.')
    result.update(convert_usd(cents))
    return dict(result, status='available', market_cents=cents,
                detail='US edition-level Market Price. The source does not break this price down by card condition.')
