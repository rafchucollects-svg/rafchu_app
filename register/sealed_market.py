"""Sealed-SKU market observations and manager-approved retail prices."""
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import re
from threading import Lock
import time
import unicodedata

import accounts
import ledger
import products
import tcggo


LANGUAGES = {'en':'English', 'de':'German', 'fr':'French', 'es':'Spanish', 'it':'Italian',
             'ja':'Japanese', 'ko':'Korean', 'zh-tw':'Traditional Chinese'}
LOW_FIELDS = {'en':'lowest', 'de':'lowest_DE', 'fr':'lowest_FR', 'es':'lowest_ES', 'it':'lowest_IT',
              'ja':'lowest_JP', 'ko':'lowest_KR', 'zh-tw':'lowest_TC'}
IDENTITY = ('sku','name','brand','barcode','package_level','contents_sku','contents_quantity')
STALE_AFTER = timedelta(days=3)
CATALOG_URL = 'https://downloads.s3.cardmarket.com/productCatalog/productList/products_nonsingles_6.json'
SEALED_CATEGORIES = {'Pokémon Booster','Pokémon Display','Pokémon Box Set','Pokémon Tins','Pokémon Theme Decks',
                     'Pokémon Blisters','Pokémon Elite Trainer Boxes','Pokémon Trainer Kits'}
_catalog_lock = Lock()
_catalog_cache = None


def init_db(db):
    for kind in ('link', 'sample', 'guide'):
        db.execute(f"""CREATE INDEX IF NOT EXISTS sealed_market_{kind}_sku
            ON events(json_extract(data,'$.sku'),id) WHERE kind='sealed.market_{kind}'""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS sealed_market_request
        ON events(actor_id,json_extract(data,'$.request_key')) WHERE kind='sealed.market_sample'""")


def _product(db,sku):
    item = products.get(db,sku)
    if item['kind'] != 'sealed':
        raise ledger.LedgerError('Choose a sealed store product.')
    return item


def _identity(product):
    return {key:product[key] for key in IDENTITY}


def _latest(db, kind, sku):
    row = db.execute(f"""SELECT id,data FROM events WHERE kind='sealed.market_{kind}'
        AND json_extract(data,'$.sku')=? ORDER BY id DESC LIMIT 1""",(sku,)).fetchone()
    return dict(json.loads(row['data']),event_id=row['id']) if row else None


def _sample(db, event_id):
    if type(event_id) is not int or not 0 < event_id < 2**63:
        raise ledger.LedgerError('Choose a verified sealed product quote.')
    row = db.execute("SELECT data FROM events WHERE id=? AND kind='sealed.market_sample'",(event_id,)).fetchone()
    if not row:
        raise ledger.LedgerError('The verified sealed product quote was not found.',404)
    return dict(json.loads(row['data']),event_id=event_id)


def _fresh(observed,at):
    when = datetime.fromisoformat(observed.replace('Z','+00:00'))
    now = datetime.fromisoformat(at.replace('Z','+00:00'))
    return timedelta(0) <= now - when <= STALE_AFTER


def _amount(value):
    if value is None or value == '':
        return None
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > Decimal('9999999999.99'):
            raise ValueError
        return int((amount*100).quantize(Decimal(1),rounding=ROUND_HALF_UP)) or None
    except (ArithmeticError, ValueError, InvalidOperation):
        raise ledger.LedgerError('Invalid EUR price from the sealed pricing provider.',502) from None


def _catalog_index():
    """Share one catalog download between all SKU lookups in this worker."""
    import integrations
    global _catalog_cache
    with _catalog_lock:
        if _catalog_cache is None or time.monotonic() >= _catalog_cache[0]:
            try:
                catalog = json.loads(integrations._request(CATALOG_URL))
                if not isinstance(catalog,dict) or catalog.get('version')!=1 or not isinstance(catalog.get('products'),list):
                    raise ValueError
                observed = integrations._iso(integrations._date(catalog.get('createdAt')))
                records = {}
                for row in catalog['products']:
                    pid,name,category = row['idProduct'],row['name'],row['categoryName']
                    if (type(pid) is not int or pid<=0 or pid in records or not isinstance(name,str) or
                            not name.strip() or len(name)>500 or not isinstance(category,str)):
                        raise ValueError
                    records[pid] = (name,category)
                if not records:
                    raise ValueError
                _catalog_cache = (time.monotonic()+21600,(observed,records))
            except (KeyError,TypeError,ValueError,RecursionError,OSError):
                _catalog_cache = (time.monotonic()+45,None)
        if _catalog_cache[1] is None:
            raise ledger.LedgerError('The public Cardmarket Pokémon catalog could not be loaded. Try again shortly.',502)
        return _catalog_cache[1]


def _current_catalog():
    catalog_at,records = _catalog_index()
    published = datetime.fromisoformat(catalog_at.replace('Z','+00:00'))
    now = datetime.fromisoformat(ledger._now().replace('Z','+00:00'))
    if published > now+timedelta(minutes=5):
        raise ledger.LedgerError('The public Cardmarket catalog has a future publication date.',502)
    return catalog_at,records


def _search_text(name):
    return ''.join(c for c in unicodedata.normalize('NFKD',name.casefold()) if not unicodedata.combining(c))


def search_catalog(payload,*,defer=None,fetched=None):
    value = ledger._text(payload,'query',required=True,limit=100)
    terms = re.findall(r'\w+',_search_text(value))
    if len(''.join(terms))<2:
        raise ledger.LedgerError('Enter at least two letters or digits from the printed product name.')
    if fetched is not None:
        return fetched
    if defer:
        defer({'query':value})
        return {'status':'searching'}
    catalog_at,records = _current_catalog()
    matches = []
    target = ' '.join(terms)
    for product_id,(name,category) in records.items():
        if category in SEALED_CATEGORIES:
            title = _search_text(name)
            if all(term in title for term in terms):
                matches.append((title!=target,not title.startswith(target),len(title),name,category,product_id))
    matches.sort()
    return dict(catalog_at=catalog_at,more=len(matches)>25,products=[
        dict(name=name,category=category,provider_id=str(product_id)) for _,_,_,name,category,product_id in matches[:25]])


def _public_product(provider_id,language):
    import buy_in_quotes
    import integrations
    import price_snapshot
    now = ledger._now()
    catalog_at,products_by_id = _current_catalog()
    record = products_by_id.get(int(provider_id))
    if not record:
        raise ledger.LedgerError('No exact product ID in the public Cardmarket Pokémon non-singles catalog.',404)
    name,category = record
    if category not in SEALED_CATEGORIES:
        raise ledger.LedgerError('This Cardmarket product belongs to a category outside sealed Pokémon merchandise.',409)
    result = dict(source='cardmarket',provider_id=provider_id,cardmarket_id=provider_id,language=language,name=name,
                  category=category,catalog_at=catalog_at,observed_at=now,public_guide=None)
    cached = price_snapshot.lookup(provider_id)
    if cached is None:
        guide = buy_in_quotes._guide_index()
        if guide:
            observed,rows = guide
            cached = observed,rows.get(int(provider_id))
    if cached:
        observed,row = cached
        if observed<=integrations._date(now):
            values = dict(zip(buy_in_quotes.GUIDE_FIELDS,row or ()))
            result['public_guide'] = _guide_prices(values,integrations._iso(observed))
    return result


def fetch(provider_id,language,reader=None,*,source='tcggo'):
    if not isinstance(provider_id,str) or not re.fullmatch(r'[1-9][0-9]{0,11}',provider_id) or language not in LANGUAGES:
        raise ledger.LedgerError('Enter the numeric product ID and choose the language printed on the product.')
    if source=='cardmarket':
        return _public_product(provider_id,language)
    if source!='tcggo':
        raise ledger.LedgerError('Choose Cardmarket or TCGGO as the sealed pricing source.')
    game = 'pokemon-jp' if language == 'ja' else 'pokemon'
    path = f'/{game}/products/{provider_id}'
    try:
        reply = reader(path) if reader else tcggo._read(path,tcggo._key())
    except tcggo.ProviderError as exc:
        raise ledger.LedgerError(str(exc),exc.status) from exc
    item = reply.get('data') if isinstance(reply,dict) else None
    if (not isinstance(item,dict) or str(item.get('id')) != provider_id
            or not isinstance(item.get('name'),str) or not item['name'].strip() or len(item['name'])>250):
        raise ledger.LedgerError('TCGGO did not return the exact sealed product requested.',502)
    prices = item.get('prices') or {}
    market = prices.get('cardmarket') if isinstance(prices,dict) else None
    if market is not None and (not isinstance(market,dict) or market and market.get('currency') != 'EUR'):
        raise ledger.LedgerError('TCGGO did not provide a Cardmarket EUR price record.',502)
    market = market or {}
    cm_id = str(item.get('cardmarket_id') or '')
    if cm_id and not re.fullmatch(r'[1-9][0-9]{0,11}',cm_id):
        raise ledger.LedgerError('TCGGO returned an invalid Cardmarket product ID.',502)
    return dict(source='tcggo',provider_id=provider_id,cardmarket_id=cm_id,language=language,name=item['name'],
                low_cents=_amount(market.get(LOW_FIELDS[language])),avg30_cents=_amount(market.get('30d_average')),
                observed_at=ledger._now())


def _prepared(db,actor,p,key):
    if actor.get('role') not in ('owner','manager'):
        raise ledger.LedgerError('Manager access is required.',403)
    if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9._:-]{1,160}',key):
        raise ledger.LedgerError('A sealed lookup request key is required.')
    item = _product(db,ledger._text(p,'sku',required=True,limit=48))
    provider_id = ledger._text(p,'provider_id',required=True,limit=12)
    language = ledger._text(p,'language',required=True,limit=8)
    source = p.get('source','tcggo')
    if source not in ('tcggo','cardmarket') or not re.fullmatch(r'[1-9][0-9]{0,11}',provider_id) or language not in LANGUAGES:
        raise ledger.LedgerError('Choose a supported source and printed language, and enter the exact product ID.')
    existing = db.execute("""SELECT id FROM events WHERE kind='sealed.market_sample' AND actor_id=?
        AND json_extract(data,'$.request_key')=?""",(actor['id'],key)).fetchone()
    if existing:
        old = _sample(db,existing['id'])
        if (item['sku'],provider_id,language,source)!=(old['sku'],old['provider_id'],old['language'],old.get('source','tcggo')):
            raise ledger.LedgerError('The lookup key already belongs to a different product.',409)
        return item,old
    return item,None


def lookup(db,actor,p,request_key,*,reader=None,fetched=None,defer=None,reauthorize=None):
    item,previous = _prepared(db,actor,p,request_key)
    if previous:
        return {'sample':previous}
    if fetched is None and defer:
        defer((_identity(item),p))
        return {'status':'looking_up'}
    if fetched is None:
        identity = _identity(item)
        quote = fetch(p['provider_id'],p['language'],reader,source=p.get('source','tcggo'))
    else:
        identity,quote = fetched
    with accounts.transaction(db):
        if reauthorize:
            reauthorize()
        item,previous = _prepared(db,actor,p,request_key)
        if previous:
            return {'sample':previous}
        if (identity != _identity(item) or quote.get('source','tcggo')!=p.get('source','tcggo') or
                (quote['provider_id'],quote['language']) != (p['provider_id'],p['language'])):
            raise ledger.LedgerError('The SKU or product changed during the lookup. Review it again.',409)
        data = dict(quote,sku=item['sku'],identity=identity,request_key=request_key)
        event = ledger.append_admin_event(db,actor,'sealed.market_sample',data)
        if quote.get('public_guide'):
            linked = _latest(db,'link',item['sku'])
            if _active(item,linked) and _same_record(linked,quote):
                _save_guide(db,actor,linked,quote['public_guide'])
        return {'sample':dict(data,event_id=event)}


def _revision(link):
    return link['event_id'] if link else 0


def _active(item, link):
    return bool(link and link.get('provider_id') and link['identity'] == _identity(item))


def _same_record(link,sample):
    return link.get('source','tcggo')==sample.get('source','tcggo') and all(
        link.get(key)==sample.get(key) for key in ('provider_id','cardmarket_id','language','name','category'))


def _check_packaging(item,name):
    """Reject contradictions explicitly stated in the provider's name. Other matches need visual review."""
    title = name.casefold()
    level = None
    if re.search(r'\bcase\b',title):
        level = 'case'
    elif re.search(r'\bbooster box\b',title):
        level = 'box'
    elif re.search(r'\bbooster(?: pack)?$',title):
        level = 'pack'
    if level and item['package_level'] and item['package_level']!=level:
        raise ledger.LedgerError('The provider package type differs from this SKU.',409)
    pattern = (r'\b(\d+)[\s-]+(?:booster\s+)?box(?:es)?\b' if level=='case'
               else r'\b(\d+)[\s-]+(?:boosters?|(?:booster\s+)?packs?)\b')
    count = re.search(pattern,title)
    if level in ('case','box') and count and item['contents_quantity'] and int(count[1])!=item['contents_quantity']:
        raise ledger.LedgerError('The provider pack count differs from this SKU’s packaging.',409)


def check_language(db,item,language):
    mapping = _latest(db,'link',item['sku'])
    if not _active(item,mapping):
        return
    code = mapping['language']
    if language and language.lower() not in (code,LANGUAGES[code].lower()):
        raise ledger.LedgerError('This sealed SKU is mapped to another printed language. Choose the matching SKU.',409)


def link(db,actor,p,at):
    item = _product(db,p.get('sku'))
    current = _latest(db,'link',item['sku'])
    if type(p.get('revision')) is not int or p['revision'] != _revision(current):
        raise ledger.LedgerError('The sealed market mapping changed. Reopen the product.',409)
    data = dict(sku=item['sku'],identity=_identity(item))
    if p.get('unlink') is True:
        if not current or not current.get('provider_id'):
            raise ledger.LedgerError('This sealed SKU has no market mapping.',409)
        data.update(provider_id=None,reason=ledger._text(p,'reason',required=True))
    else:
        sample = _sample(db,p.get('sample_id'))
        if p.get('confirmed') is not True or sample['identity'] != data['identity'] or not _fresh(sample['observed_at'],at):
            raise ledger.LedgerError('Check the exact product, packaging, pack count and language against a fresh lookup.',409)
        category = sample.get('category')
        if ((category=='Pokémon Display' and item['package_level']=='pack') or
                (category=='Pokémon Booster' and item['package_level'] in ('box','case'))):
            raise ledger.LedgerError('The Cardmarket catalog category differs from this SKU’s package type.',409)
        _check_packaging(item,sample['name'])
        if db.execute("""SELECT 1 FROM cards WHERE product_sku=? AND status IN ('in_stock','held') AND language<>''
                AND lower(trim(language)) NOT IN (?,?) LIMIT 1""",
                (item['sku'],sample['language'],LANGUAGES[sample['language']].lower())).fetchone():
            raise ledger.LedgerError('Stock under this SKU has a different printed language. Match a single-language SKU.',409)
        data.update({key:sample[key] for key in ('provider_id','cardmarket_id','language','name')})
        data['source'] = sample.get('source','tcggo')
        if category:
            data['category'] = category
        data['sample_id'] = sample['event_id']
    event = ledger.append_admin_event(db,actor,'sealed.market_link',data,at=at)
    if data.get('source')=='cardmarket' and sample.get('public_guide'):
        _save_guide(db,actor,dict(data,event_id=event),sample['public_guide'])
    return {'event_id':event}


def _market_data(db,item,at):
    sku = item['sku']
    link = _latest(db,'link',sku)
    if not _active(item,link):
        return _revision(link),None,None,None
    sample = db.execute("""SELECT id FROM events WHERE kind='sealed.market_sample' AND json_extract(data,'$.sku')=?
        AND id>=? AND json_extract(data,'$.provider_id')=? AND json_extract(data,'$.language')=?
        AND json_extract(data,'$.identity')=json(?) AND COALESCE(json_extract(data,'$.source'),'tcggo')=?
        ORDER BY json_extract(data,'$.observed_at') DESC,id DESC LIMIT 1""",
        (sku,link['sample_id'],link['provider_id'],link['language'],ledger._json(link['identity']),link.get('source','tcggo'))).fetchone()
    quote = _sample(db,sample['id'])
    if not _same_record(link,quote):
        # A changed provider identity must be confirmed even when its numeric TCGGO ID was reused.
        return link['event_id'],dict(link,needs_confirmation=True),None,None
    quote['fresh'] = _fresh(quote['observed_at'],at)
    guide = _latest(db,'guide',sku)
    if guide and guide['link_id'] == link['event_id']:
        guide['fresh'] = _fresh(guide['observed_at'],at)
    else:
        guide = None
    return link['event_id'],link,None if link.get('source')=='cardmarket' else quote,guide


def _stock(db,item,language):
    # A unit with an explicitly different intake ask or a manual copy price keeps that price.
    sql = """SELECT id,price_cents,cost_cents,price_source,stock_class,language FROM cards
             WHERE product_sku=? AND status='in_stock' ORDER BY id"""
    owned = [dict(row) for row in db.execute(sql,(item['sku'],)) if row['stock_class']!='consigned']
    units = [row['id'] for row in owned if row['price_cents']==item['default_price_cents'] and
             row['price_source'] in ('intake','sealed_market') and
             (not row['language'] or row['language'].strip().lower() in (language,LANGUAGES.get(language,'').lower()))]
    costs = [row['cost_cents'] for row in owned]
    asks = [row['price_cents'] for row in owned]
    return dict(owned=len(owned),eligible=len(units),cost_min=min(costs,default=None),cost_max=max(costs,default=None),
                ask_min=min(asks,default=None),ask_max=max(asks,default=None)),units


def view(db,sku,at=None):
    item = _product(db,sku)
    revision,mapping,quote,guide = _market_data(db,item,at or ledger._now())
    stock,units = _stock(db,item,mapping['language'] if mapping else None)
    token = ledger._digest([item['updated_at'],item['default_price_cents'],revision,_revision(quote),_revision(guide),units])
    return dict(product=item,revision=revision,mapping=mapping,quote=quote,guide=guide,stock=stock,review_token=token)


def approve(db,actor,p,at):
    state = view(db,p.get('sku'),at)
    if not state['mapping'] or p.get('review_token') != state['review_token']:
        raise ledger.LedgerError('The stock, quote or product changed. Review the current price.',409)
    basis = ledger._text(p,'basis',required=True)
    reason = ledger._text(p,'reason',required=True,limit=500)
    source = state['guide'] if basis.startswith('guide_') else state['quote']
    fields = {'low':'low_cents','avg30':'avg30_cents','guide_low':'low_cents','guide_trend':'trend_cents','guide_avg30':'avg30_cents'}
    if basis not in fields or not source or not source['fresh'] or not source.get(fields[basis]):
        raise ledger.LedgerError('Select an available, current market observation.',409)
    amount = ledger._money(p,'price_cents',minimum=1) if 'price_cents' in p else source[fields[basis]]
    item = state['product']
    if amount == item['default_price_cents']:
        raise ledger.LedgerError('The default asking price already equals the approved price.',409)
    _,units = _stock(db,item,state['mapping']['language'])
    evidence = dict(sku=item['sku'],basis=basis,quote_event=source['event_id'],link_event=state['revision'],
                    market_cents=source[fields[basis]],old_ask_cents=item['default_price_cents'],price_cents=amount,
                    eligible_units=len(units),reason=reason)
    event = ledger.append_admin_event(db,actor,'sealed.market_approval',evidence,at=at)
    products.save(db,actor,dict(item,expected_version=item['updated_at'],default_price_cents=amount,reason=reason),at)
    for unit in units:
        ledger._price(db,actor,dict(card_id=unit,price_cents=amount,reference=f'Sealed market approval {event}'),at,
                      sealed_approval=event)
    return dict(event_id=event,sku=item['sku'],price_cents=amount,repriced_units=len(units))


def linked_for_guide(db):
    rows=db.execute("""SELECT data,id FROM events WHERE kind='sealed.market_link' AND id IN
        (SELECT max(id) FROM events WHERE kind='sealed.market_link' GROUP BY json_extract(data,'$.sku'))
        AND json_extract(data,'$.cardmarket_id')<>''""")
    links = []
    for row in rows:
        link = dict(json.loads(row['data']),event_id=row['id'])
        if _active(products.get(db,link['sku']),link):
            links.append(link)
    return links


def _guide_prices(row,observed):
    return dict(observed_at=observed,low_cents=_amount(row.get('low')),avg30_cents=_amount(row.get('avg30')),
                trend_cents=_amount(row.get('trend')))


def _save_guide(db,actor,link,prices):
    previous = _latest(db,'guide',link['sku'])
    if previous and previous['link_id']==link['event_id'] and previous['observed_at']>=prices['observed_at']:
        return 0
    data = dict(prices,sku=link['sku'],link_id=link['event_id'],cardmarket_id=link['cardmarket_id'])
    ledger.append_admin_event(db,actor,'sealed.market_guide',data)
    return 1


def import_guide(db,actor,rows,observed):
    with accounts.transaction(db):
        links = linked_for_guide(db)
        wanted = {link['cardmarket_id'] for link in links}
        matched = {}
        for row in rows:
            product_id = str(row.get('idProduct'))
            if product_id in wanted:
                if product_id in matched:
                    raise ledger.LedgerError('The guide contains a duplicate mapped sealed product.',409)
                matched[product_id] = row
        return sum(_save_guide(db,actor,link,_guide_prices(matched.get(link['cardmarket_id'],{}),observed))
                   for link in links)
