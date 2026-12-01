"""Apply a named price agent's lowest observed comparable Cardmarket offer."""
from contextlib import nullcontext
from datetime import datetime, timedelta
import json
import re
from urllib.parse import parse_qsl, urlsplit

from accounts import transaction
from brand_settings import env
import cardmarket_account
import catalog
import catalog_mapping
import ledger
import pricing_control


SOURCE = 'cardmarket_listings'
MAX_OFFERS = 100
FRESH_HOURS = 24
_BODY = {'card_id', 'cardmarket_id', 'mapping_revision', 'observed_at', 'currency', 'offers'}
_OFFER = {'article_id', 'seller_id', 'seller_name', 'own_listing', 'price_cents', 'language', 'condition', 'finish',
          'variant', 'listing_url', 'cardmarket_id', 'available', 'graded', 'signed', 'altered'}
_CONDITIONS = {'mint':'m', 'mt':'m', 'near mint':'nm', 'excellent':'ex', 'good':'gd',
               'light played':'lp', 'lightly played':'lp', 'played':'pl', 'poor':'po'}


def init_db(db):
    db.execute("""CREATE INDEX IF NOT EXISTS listings_by_copy_time ON price_evidence(
        json_extract(details,'$.card_id'),json_extract(details,'$.observed_at') DESC)
        WHERE source='cardmarket_listings'""")
    db.execute("""CREATE INDEX IF NOT EXISTS listing_price_refs ON events(json_extract(data,'$.reference'))
        WHERE kind='price' AND json_extract(data,'$.source')='cardmarket_listings'""")
    db.execute("""CREATE INDEX IF NOT EXISTS listing_review_refs ON events(json_extract(data,'$.quote.reference'))
        WHERE kind='pricing.review' AND json_extract(data,'$.quote.source')='cardmarket_listings'""")


def _fields(data, allowed, label):
    if not isinstance(data, dict):
        raise ledger.LedgerError(f'{label} must be a JSON object.')
    unexpected = set(data) - allowed
    if unexpected:
        raise ledger.LedgerError(f'Unrecognized {label} field: {min(unexpected)}.')


def _id(value, name):
    if type(value) not in (str, int) or not re.fullmatch(r'[1-9][0-9]{0,17}', str(value)):
        raise ledger.LedgerError(f'{name} must be a positive decimal identifier.')
    return str(value)


def _url(row, product, article):
    url = ledger._text(row, 'listing_url', required=True, limit=1500)
    try:
        parts = urlsplit(url)
        public = (parts.scheme == 'https' and parts.netloc.casefold() in ('cardmarket.com','www.cardmarket.com')
                  and not re.search(r'[\s\\]',url)
                  and re.fullmatch(r'/[a-z]{2}/Pokemon/Products(?:/[\w%~./-]+)?/?',parts.path,re.I))
        params = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=40)
    except ValueError:
        public = False
    if not public or any(part in ('.','..') for part in parts.path.split('/')):
        raise ledger.LedgerError('Use the public HTTPS Cardmarket Pokémon product listing URL.')
    for key, value in params:
        if ((key.lower() == 'idproduct' and value != product)
                or (key.lower() == 'idarticle' and value != article)):
            raise ledger.LedgerError('The product or article ID in the evidence URL disagrees with the offer.')
    if parts.path.rstrip('/').lower().endswith('/products') and not any(k.lower()=='idproduct' for k,_ in params):
        raise ledger.LedgerError('Use the specific product page or include its idProduct in the listing URL.')
    numeric_anchor = re.fullmatch(r'article[-_]?([0-9]+)',parts.fragment,re.I)
    if numeric_anchor and numeric_anchor[1] != article:
        raise ledger.LedgerError('The article in the listing URL disagrees with the offer.')
    return url


def _edition(row):
    def normalized(k):
        return ' '.join(row[k].casefold().split())
    language = normalized('language')
    for code, name in catalog.LANGUAGES.items():
        if language == name.casefold():
            language = code
            break
    finish = normalized('finish')
    condition = normalized('condition').replace('-',' ')
    variant = row.get('variant')
    return (language, _CONDITIONS.get(condition,condition), catalog_mapping._finish(finish) or finish,
            variant.casefold().strip() if variant else None)


def _offer(row, product):
    _fields(row, _OFFER, 'offer')
    article = _id(row.get('article_id'),'article_id')
    offer_product = _id(row.get('cardmarket_id',product),'cardmarket_id')
    if 'variant' not in row:
        raise ledger.LedgerError('Supply the observed variant, or null for a copy with no variant qualifier.')
    seller_id = _id(row['seller_id'],'seller_id') if 'seller_id' in row else None
    seller_name = ledger._text(row,'seller_name',required=True,limit=100) if 'seller_name' in row else None
    if not (seller_id or seller_name):
        raise ledger.LedgerError('Supply the seller_id or the public seller_name for each article.')
    if 'own_listing' in row and type(row['own_listing']) is not bool:
        raise ledger.LedgerError('own_listing must be a JSON boolean.')
    offer = dict(article_id=article, seller_id=seller_id, seller_name=seller_name, own_listing=row.get('own_listing'),
                 price_cents=ledger._money(row,'price_cents',minimum=1), cardmarket_id=offer_product,
                 listing_url=_url(row,offer_product,article),
                 variant=ledger._text(row,'variant',required=True,limit=300) if row['variant'] is not None else None)
    for k in ('language','condition','finish'):
        offer[k] = ledger._text(row,k,required=True,limit=200)
    for k in ('available','graded','signed','altered'):
        value = row.get(k,k=='available')
        if type(value) is not bool:
            raise ledger.LedgerError(f'{k} must be a JSON boolean.')
        offer[k] = value
    return offer


def _comparable_offers(db, payload, product, card, *, allow_empty=False):
    rows = payload.get('offers')
    if allow_empty and rows == []:
        return [], 0, None
    if not isinstance(rows,list) or not 1 <= len(rows) <= MAX_OFFERS:
        raise ledger.LedgerError(f'Include between one and {MAX_OFFERS} observed offers.')
    offers = [_offer(row,product) for row in rows]
    ids = {row['article_id'] for row in offers}
    if len(ids) != len(rows):
        raise ledger.LedgerError('Each article ID must occur only once in an observation.')
    own_articles = {r[0] for r in db.execute(
        'SELECT article_id FROM cm_bindings WHERE article_id IN ('+','.join('?' for _ in ids)+')',tuple(ids))}
    try:
        own_sellers = {cardmarket_account._saved(db),cardmarket_account._expected()} - {None}
    except cardmarket_account.SellerError as exc:
        raise ledger.LedgerError(str(exc),409) from exc
    own_name = env('CM_SELLER_NAME','').strip().casefold()
    target = _edition(dict(card,variant=card.get('catalog_variant')))
    for offer in offers:
        if (offer['own_listing'] or offer['seller_id'] in own_sellers or offer['article_id'] in own_articles
                or (own_name and (offer['seller_name'] or '').casefold()==own_name)):
            reason = 'own_listing'
        elif (not offer['seller_id'] or not own_sellers) and offer['own_listing'] is None:
            raise ledger.LedgerError('Confirm own_listing for each seller that the register cannot identify by ID.')
        elif not offer['available'] or offer['graded'] or offer['signed'] or offer['altered']:
            reason = 'unavailable_or_nonstandard'
        elif offer['cardmarket_id'] != product or _edition(offer) != target:
            reason = 'different_printing_or_condition'
        else:
            reason = None
        offer['excluded_reason'] = reason
    eligible = [offer for offer in offers if not offer['excluded_reason']]
    if not eligible:
        if allow_empty:
            return offers, 0, None
        raise ledger.LedgerError('No eligible offers match this copy. Its asking price is unchanged.',409)
    winner = min(eligible,key=lambda offer:(offer['price_cents'],int(offer['article_id'])))
    return offers, len(eligible), winner


def submit(db, actor, payload, key):
    """Submit one observed offer set for one physical copy. Retry using the same key."""
    actor = ledger._actor(actor)
    if actor['role'] != 'system' or not actor['id'].startswith('bot:'):
        raise ledger.LedgerError('A named pricing agent is required.',403)
    key = ledger._text({'key':key},'key',required=True,limit=160)
    _fields(payload, _BODY, 'observation')
    try:
        digest = ledger._digest({'action':SOURCE,'payload':payload})
    except (TypeError, ValueError, OverflowError):
        raise ledger.LedgerError('Invalid observation values.') from None
    with (nullcontext() if db.in_transaction else transaction(db)):
        previous = db.execute('SELECT digest,response FROM commands WHERE actor_id=? AND key=?',
                              (actor['id'],key)).fetchone()
        if previous:
            if previous['digest'] != digest:
                raise ledger.LedgerError('This idempotency key belongs to a different request.',409)
            return json.loads(previous['response'])
        card = ledger.get_card(db,ledger._text(payload,'card_id',required=True))
        if card['kind'] != 'raw' or card['status'] != 'in_stock':
            raise ledger.LedgerError('This copy is not an available raw card.',409)
        if not all(card[k].strip() for k in ('language','finish','condition')):
            raise ledger.LedgerError('Confirm the physical language, finish and condition before pricing.',409)
        product = _id(payload.get('cardmarket_id'),'cardmarket_id')
        revision = payload.get('mapping_revision')
        if type(revision) is not int or revision < 0:
            raise ledger.LedgerError('Supply the nonnegative integer mapping_revision from the target.')
        if product != card['cardmarket_id'] or revision != pricing_control.mapping_revision(db,card['id']):
            raise ledger.LedgerError('This copy’s Cardmarket mapping changed. Refresh the target.',409)
        rule = pricing_control.rule(db,card['id'])
        if rule['mode'] != 'follow' or rule.get('market_source') != SOURCE:
            raise ledger.LedgerError('This copy is not following lowest listed Cardmarket offers.',409)
        if payload.get('currency') != 'EUR':
            raise ledger.LedgerError('Submit item prices in EUR cents, excluding shipping.')
        observed = ledger._iso(ledger._text(payload,'observed_at',required=True,limit=80))
        at = ledger._now()
        cutoff = datetime.fromisoformat(at.replace('Z','+00:00')) - timedelta(hours=FRESH_HOURS)
        if observed > at or datetime.fromisoformat(observed.replace('Z','+00:00')) < cutoff:
            raise ledger.LedgerError(f'Use a past observation from the last {FRESH_HOURS} hours.',409)
        latest = db.execute("""SELECT json_extract(details,'$.observed_at') FROM price_evidence
            WHERE source='cardmarket_listings' AND json_extract(details,'$.card_id')=?
            ORDER BY json_extract(details,'$.observed_at') DESC LIMIT 1""",(card['id'],)).fetchone()
        if latest and observed <= latest[0]:
            raise ledger.LedgerError('An equal or newer listing observation already exists for this copy.',409)
        offers, count, winner = _comparable_offers(db,payload,product,card)
        evidence = dict(card_id=card['id'],product_id=product,mapping_revision=revision,
                        method='lowest_observed_comparable_listing',currency='EUR',shipping_included=False,
                        observed_at=observed,submitted_by=actor['id'],language=card['language'],
                        condition=card['condition'],finish=card['finish'],variant=card.get('catalog_variant'),
                        eligible_offers=count,winner_article_id=winner['article_id'],offers=offers)
        reference = 'cm-list:'+ledger._digest(evidence)
        db.execute('INSERT INTO price_evidence(reference,source,details) VALUES(?,?,?)',
                   (reference,SOURCE,ledger._json(evidence)))
        result = ledger._price(db,actor,dict(card_id=card['id'],source=SOURCE,price_cents=winner['price_cents'],
            as_of=observed,reference=reference,expected_provider_id=product,mapping_event=revision,
            pricing_rule_revision=rule['revision']),at)
        review = result.get('queued_for_review')
        response = dict(status='queued_for_review' if review else 'applied',card_id=card['id'],
                        price_cents=winner['price_cents'],asking_price_cents=card['price_cents'] if review else winner['price_cents'],
                        evidence_ref=reference,eligible_offers=count)
        event_key = 'review_id' if review else 'event_id'
        response[event_key] = result[event_key]
        db.execute('INSERT INTO commands VALUES(?,?,?,?)',(actor['id'],key,digest,ledger._json(response)))
        return response


def verify(db):
    """Bind applied and reviewed listing evidence to the immutable source event."""
    events = """SELECT id,actor_id,card_id,data FROM events
        WHERE kind='price' AND json_extract(data,'$.source')='cardmarket_listings'
        UNION ALL SELECT id,actor_id,NULL,data FROM events
        WHERE kind='pricing.review' AND json_extract(data,'$.quote.source')='cardmarket_listings'"""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='price_evidence'").fetchone():
        return 'Cardmarket listing evidence is missing.' if db.execute(events+' LIMIT 1').fetchone() else None
    seen = set()
    try:
        for row in db.execute(events):
            data = json.loads(row['data'])
            quote = data.get('quote',data)
            ref = quote['reference']
            saved = db.execute('SELECT details FROM price_evidence WHERE reference=? AND source=?',
                               (ref,SOURCE)).fetchone()
            if not saved:
                return f'Cardmarket listing evidence is missing at event {row["id"]}.'
            evidence = json.loads(saved[0])
            eligible = [o for o in evidence['offers'] if not o['excluded_reason']]
            winner = min(eligible,key=lambda o:(o['price_cents'],int(o['article_id'])))
            initial = 'approved_review' not in data
            if (ref != 'cm-list:'+ledger._digest(evidence)
                    or evidence['card_id'] != (row['card_id'] or data['unit_id'])
                    or evidence['observed_at'] != quote['as_of'] or winner['price_cents'] != quote['price_cents']
                    or evidence['eligible_offers'] != len(eligible) or evidence['winner_article_id'] != winner['article_id']
                    or (initial and (evidence['submitted_by'] != row['actor_id'] or ref in seen))):
                return f'Cardmarket listing evidence differs at event {row["id"]}.'
            if initial:
                seen.add(ref)
        records = db.execute("SELECT COUNT(*) FROM price_evidence WHERE source='cardmarket_listings'").fetchone()[0]
        if len(seen) != records:
            return 'Cardmarket listing evidence has no original observation event.'
    except (KeyError,TypeError,ValueError):
        return 'Cardmarket listing evidence is unreadable.'
    return None
