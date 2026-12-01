"""Pre-purchase market research and immutable receipt evidence for shop-owned cards."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import json
import re
from threading import Lock
import time
import unicodedata
from urllib.error import URLError
from urllib.request import Request, urlopen

import accounts
import bot_pricing
import buy_in_graded
import catalog
import customer_offer_pricing
import integrations
import ledger


TEAM = ('owner','manager','staff')
WINDOW = timedelta(minutes=15)
GUIDE_MAX_AGE = timedelta(hours=36)
MINIMUM_SELLERS = 3
FIELDS = ('name','set_name','number','language','condition','finish')
GUIDE_ROWS = re.compile(r'"priceGuides"\s*:\s*\[')
SPACE = re.compile(r'\s*')
GUIDE_FIELDS = ('trend','low','trend-holo','low-holo','avg30')
_GUIDE_LOCK = Lock()
_guide_cache = None


def init_db(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS buy_in_quotes(
        quote_id TEXT PRIMARY KEY,actor_id TEXT NOT NULL,created_at TEXT NOT NULL,expires_at TEXT NOT NULL,
        printing TEXT NOT NULL,guide TEXT NOT NULL,tcgplayer TEXT);
      CREATE TABLE IF NOT EXISTS buy_in_observations(
        id INTEGER PRIMARY KEY,quote_id TEXT NOT NULL REFERENCES buy_in_quotes(quote_id),
        observed_at TEXT NOT NULL,details TEXT NOT NULL,offers TEXT NOT NULL,event_id INTEGER REFERENCES events(id),
        UNIQUE(quote_id,observed_at));
      CREATE INDEX IF NOT EXISTS buy_in_open_quotes ON buy_in_quotes(expires_at,quote_id);
      CREATE INDEX IF NOT EXISTS buy_in_latest ON buy_in_observations(quote_id,observed_at DESC);
      CREATE UNIQUE INDEX IF NOT EXISTS buy_in_fx_per_quote ON events(json_extract(data,'$.quote_id'))
        WHERE kind='buy_in.fx_enriched';
    """)
    # Older quotes keep their original evidence. Additional providers apply to new openings.
    with accounts.transaction(db):
        if 'tcgplayer' not in {col['name'] for col in db.execute('PRAGMA table_info(buy_in_quotes)')}:
            db.execute('ALTER TABLE buy_in_quotes ADD COLUMN tcgplayer TEXT')
    for table in ('buy_in_quotes','buy_in_observations'):
        for operation in ('UPDATE','DELETE'):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation}
                BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT,'append-only quote evidence'); END""")


def _read_guide():
    deadline = time.monotonic()+10
    body = bytearray()
    request = Request(integrations.GUIDE_URL,headers={'User-Agent':'RafchuRegister-BuyIn/1','Accept':'application/json'})
    with urlopen(request,timeout=4) as response:
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError()
            chunk = response.read(128*1024)
            if not chunk:
                return body.decode('utf8')
            if len(body)+len(chunk)>integrations.FEED_LIMIT:
                raise ValueError('Guide exceeds the supported size.')
            body.extend(chunk)


def _index_guide(text):
    """Decode one price row at a time for counter quotes and sealed retail reviews."""
    start = GUIDE_ROWS.search(text,0,8192)
    if not start:
        raise ValueError('No price guide array.')
    pos = SPACE.match(text,start.end()).end()
    index = {}
    decode = json.JSONDecoder().raw_decode
    if text[pos:pos+1] != ']':
        while True:
            row,end = decode(text,pos)
            if not isinstance(row,dict) or type(row.get('idProduct')) is not int or len(index)>=200000:
                raise ValueError('Unexpected price guide row.')
            product = row['idProduct']
            if product in index:
                raise ValueError('Duplicate product in guide.')
            index[product] = tuple(row.get(k) for k in GUIDE_FIELDS)
            pos = SPACE.match(text,end).end()
            if text[pos:pos+1] == ']':
                break
            if text[pos:pos+1] != ',':
                raise ValueError('Unexpected price guide delimiter.')
            pos = SPACE.match(text,pos+1).end()
    # Validate the complete envelope, including source date and any fields after the array.
    metadata=json.loads(text[:start.end()]+text[pos:])
    if (not isinstance(metadata,dict) or type(metadata.get('version')) is not int or metadata['version']!=1
            or metadata.get('priceGuides')!=[] or not index):
        raise ValueError('Unsupported guide.')
    return integrations._date(metadata.get('createdAt')),index


def _guide_index():
    global _guide_cache
    with _GUIDE_LOCK:
        if _guide_cache and time.monotonic() < _guide_cache[0]:
            return _guide_cache[1]
        try:
            data = _index_guide(_read_guide())
        except (URLError,HTTPException,OSError,ValueError,RecursionError,TypeError,OverflowError):
            data = None
        _guide_cache = (time.monotonic()+(1800 if data else 45),data)
        return data


def _price(value):
    if value is None or value==0:
        return None
    try:
        return integrations._cents(integrations._number(value))
    except integrations.IntegrationError:
        return None


def guide_for(printing, *, local_only=False):
    import price_snapshot

    result=dict(status='unavailable',source_url=integrations.GUIDE_URL,trend_cents=None,low_cents=None,
                as_of=None,detail='The Cardmarket daily guide is unavailable.')
    if not printing.get('cardmarket_id'):
        return dict(result,detail='A matched Cardmarket product is needed for the daily guide.')
    product = int(printing['cardmarket_id'])
    data = price_snapshot.lookup(product)
    if data is None:
        # Registers without a daily snapshot retain their existing full quote lookup.
        index = None if local_only else _guide_index()
        if not index:
            return result
        observed,rows = index
        row = rows.get(product)
    else:
        observed,row = data
    result['as_of'] = ledger._iso(observed.isoformat())
    now = datetime.now(timezone.utc)
    if not now-GUIDE_MAX_AGE<=observed<=now:
        return dict(result,detail='The guide timestamp is outside the 36-hour freshness window.')
    field = integrations.RAW_FINISH_FIELDS.get(printing['finish'].casefold())
    if not row or not field:
        return dict(result,detail='No guide value for this product and finish.')
    offset = 2 if field=='trend-holo' else 0
    trend,low = map(_price,row[offset:offset+2])
    if trend is None and low is None:
        return dict(result,detail='No guide value for this product and finish.')
    return dict(result,status='available',detail='Daily product guide in EUR across languages and conditions.',
                trend_cents=trend,low_cents=low)


def market_snapshot(printing):
    if printing.get('kind') == 'graded':
        return buy_in_graded.feed_snapshot(printing),None
    import tcgplayer_benchmark
    import tcggo
    guide = guide_for(printing)
    low, status = tcggo.condition_low_result(printing)
    guide = dict(guide, condition_low=low, condition_low_status=status)
    return guide,tcgplayer_benchmark.benchmark(printing)


def offline_snapshot(printing):
    message = 'Live pricing is available in the store register.'
    if printing.get('kind') == 'graded':
        return buy_in_graded.snapshot(printing,message,'offline'),None
    return dict(status='offline',detail=message,source_url=integrations.GUIDE_URL,
                trend_cents=None,low_cents=None,as_of=None),None


def _printing(payload):
    allowed = set(FIELDS)|{'variant','catalog_id','kind','cardmarket_id'}
    if isinstance(payload,dict) and payload.get('kind') == 'graded':
        allowed.update(('grading_company','grade','cardladder_id'))
    bot_pricing._fields(payload,allowed,'purchase quote')
    kind=payload.get('kind','raw')
    if kind not in ('raw','graded'):
        raise ledger.LedgerError('Choose a raw or graded purchase quote.')
    result = {k:ledger._text(payload,k,required=k!='number' and not (k=='condition' and kind=='graded')) for k in FIELDS}
    if 'kind' in payload:
        result['kind']=kind
    if kind == 'graded':
        result.update({k:ledger._text(payload,k,required=k!='cardladder_id')
                       for k in ('grading_company','grade','cardladder_id')})
        if payload.get('cardmarket_id'):
            raise ledger.LedgerError('Use a Card Ladder reference for a graded purchase quote.')
    else:
        product=payload.get('cardmarket_id')
        # Explicitly typed checker requests can ask the assistant to identify an unmapped edition.
        result['cardmarket_id']=('' if 'kind' in payload and product in ('',None)
                                 else bot_pricing._id(product,'cardmarket_id'))
    result['catalog_id']=ledger._text(payload,'catalog_id')
    result['variant']=ledger._text({'variant':payload.get('variant') or ''},'variant',limit=300) or None
    if result['catalog_id']:
        record = catalog.get(result['catalog_id'])
        if any(result[k].casefold()!=record[k].casefold() for k in ('name','set_name','number','language')):
            raise ledger.LedgerError('The printing details do not match the selected catalog card.',409)
    return result


def _request(db,actor,key,operation,payload):
    key=ledger._text({'key':key},'key',required=True,limit=160)
    digest=ledger._digest(dict(operation=operation,payload=payload))
    row=db.execute('SELECT digest,response FROM commands WHERE actor_id=? AND key=?',(actor['id'],key)).fetchone()
    if row and row['digest']!=digest:
        raise ledger.LedgerError('This idempotency key belongs to a different request.',409)
    return key,digest,json.loads(row['response']) if row else None


def _remember(db,actor,key,digest,response):
    db.execute('INSERT INTO commands VALUES(?,?,?,?)',(actor['id'],key,digest,ledger._json(response)))
    return response


def _load(db,quote_id):
    quote_id = ledger._text({'id':quote_id},'id',required=True,limit=40)
    row = db.execute('SELECT * FROM buy_in_quotes WHERE quote_id=?',(quote_id,)).fetchone()
    if not row:
        raise ledger.LedgerError('Purchase quote not found.',404)
    return row


def _listing_url(product):
    return 'https://www.cardmarket.com/en/Pokemon/Products?idProduct='+product if product else None


def _secondary(row):
    if 'tcgplayer' in row.keys() and row['tcgplayer']:
        return json.loads(row['tcgplayer'])
    return None


def _distinct_sellers(offers):
    """Return a conservative count when some observed sellers have only IDs or only public names."""
    groups = []
    for offer in offers:
        if offer['excluded_reason']:
            continue
        identity = set()
        if offer.get('seller_id'):
            identity.add(('id',offer['seller_id']))
        name = unicodedata.normalize('NFKD',(offer.get('seller_name') or '').casefold())
        name = ''.join(c for c in name if c.isalnum())
        if name:
            identity.add(('name',name))
        if not identity:
            continue
        separate = []
        for group in groups:
            if identity.isdisjoint(group):
                separate.append(group)
            else:
                identity.update(group)
        groups = separate+[identity]
    paired = ids_only = names_only = 0
    for group in groups:
        types = {kind for kind,_ in group}
        if len(types)==2:
            paired+=1
        elif 'id' in types:
            ids_only+=1
        else:
            names_only+=1
    # An unlinked ID and an unlinked name can describe the same seller.
    return paired+max(ids_only,names_only)


def _listing_rows(entries):
    ordered=sorted((offer for offer in entries if not offer['excluded_reason']),
                   key=lambda offer:(offer['price_cents'],int(offer['article_id'])))
    return [{k:offer.get(k) for k in ('price_cents','article_id','seller_id','seller_name','listing_url')}
            for offer in ordered]


def _market_input(marketplace, source, cents):
    return dict(marketplace=marketplace,source=source,amount_cents=cents,currency='EUR')


def _raw_market(printing, low, condition_low, secondary):
    inputs=[]
    if low is not None:
        inputs.append(_market_input('Cardmarket','Cardmarket lowest comparable listing',low))
    elif condition_low:
        source=f"Cardmarket {printing['condition']} low via {condition_low['source']}"
        inputs.append(_market_input('Cardmarket',source,condition_low['low_cents']))
    # The US Market Price is matched to the physical edition, but pools conditions.
    # Use it as a comparison for Near Mint and keep it informational for other conditions.
    if (printing['condition'].casefold() in ('nm','near mint') and secondary and secondary.get('status')=='available'
            and type(secondary.get('eur_cents')) is int and secondary['eur_cents']>0):
        inputs.append(_market_input('TCGplayer','TCGplayer Market Price',secondary['eur_cents']))
    if len(inputs)==2:
        midpoint=(inputs[0]['amount_cents']+inputs[1]['amount_cents']+1)//2
        return dict(market_cents=midpoint,market_source='Median of Cardmarket and TCGplayer',market_inputs=inputs)
    only=inputs[0] if inputs else {}
    return dict(market_cents=only.get('amount_cents'),market_source=only.get('source'),market_inputs=inputs)


def _view(db,row,*,observed_at=None,now=None):
    printing=json.loads(row['printing'])
    guide=json.loads(row['guide'])
    if observed_at is None:
        record=db.execute('SELECT details,offers FROM buy_in_observations WHERE quote_id=? ORDER BY observed_at DESC LIMIT 1',
                          (row['quote_id'],)).fetchone()
    else:
        record=db.execute('SELECT details,offers FROM buy_in_observations WHERE quote_id=? AND observed_at=?',
                          (row['quote_id'],observed_at)).fetchone()
    live=json.loads(record[0]) if record else None
    now=now or ledger._now()
    graded = printing.get('kind')=='graded'
    if now >= row['expires_at']:
        status='expired'
    elif guide['status']=='offline':
        status='offline'
    elif live:
        count=live['sale_count'] if graded else live['eligible_offers']
        status='observed' if count else 'no_comparables'
    else:
        status='pending'
    if live:
        live['age_seconds']=max(0,int((integrations._date(now)-integrations._date(live['observed_at'])).total_seconds()))
    base=dict(quote_id=row['quote_id'],status=status,created_at=row['created_at'],expires_at=row['expires_at'],
              printing=printing,live=live)
    entries=json.loads(record['offers']) if record else []
    if graded:
        cardladder=buy_in_graded.combined(guide,live['cardladder'],entries) if live else guide
        market=cardladder.get('median_cents')
        source='Card Ladder completed sales' if market else None
        return dict(base,cardladder=cardladder,cardladder_feed=guide,listing_url=None,market_cents=market,
                    market_source=source,market_inputs=[_market_input('Card Ladder',source,market)] if market else [])
    trend=guide['trend_cents']
    low=live['lowest_cents'] if live else None
    sellers = None
    if live:
        sellers = live.get('distinct_sellers')
        if sellers is None:  # Old observations predate market-depth summaries.
            sellers = _distinct_sellers(entries)
    depth = 'pending' if sellers is None else ('thin' if sellers<MINIMUM_SELLERS else 'sufficient')
    market_depth = dict(status=depth,distinct_sellers=sellers,minimum_sellers=MINIMUM_SELLERS,
                        show_secondary=depth!='sufficient')
    condition_low=guide.pop('condition_low',None)
    low_status=guide.pop('condition_low_status',None)
    secondary=_secondary(row)
    if (secondary and secondary.get('status')=='available' and secondary.get('currency')=='USD'
            and 'eur_cents' not in secondary):
        enriched=db.execute("""SELECT data FROM events WHERE kind='buy_in.fx_enriched'
                               AND json_extract(data,'$.quote_id')=?""",(row['quote_id'],)).fetchone()
        if enriched:
            conversion=json.loads(enriched[0])
            secondary=dict(secondary,eur_cents=conversion['eur_cents'],fx=conversion['fx'])
    product=(live or {}).get('cardmarket_id') or printing['cardmarket_id'] or (condition_low or {}).get('cardmarket_id')
    if row['actor_id']==customer_offer_pricing.ACTOR_ID:
        market=customer_offer_pricing.market(printing,live,condition_low,secondary)
        if base['status']=='no_comparables' and market['market_cents']:
            base['status']='observed'
    else:
        market=_raw_market(printing,low,condition_low,secondary)
    return dict(base,listing_url=_listing_url(product),guide=guide,condition_low=condition_low,
                condition_low_status=low_status,listings=_listing_rows(entries),**market,
                market_depth=market_depth,tcgplayer=secondary,
                difference_cents=low-trend if low is not None and trend is not None else None)


def save_snapshot(db,actor,printing,guide,secondary):
    """Save a validated printing and its provider results inside the caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError('Save the quote and its source event together.')
    now=ledger._now()
    expires=ledger._iso((integrations._date(now)+WINDOW).isoformat())
    quote_id=ledger._id('BQ')
    db.execute('INSERT INTO buy_in_quotes(quote_id,actor_id,created_at,expires_at,printing,guide,tcgplayer) '
               'VALUES(?,?,?,?,?,?,?)',
               (quote_id,actor['id'],now,expires,ledger._json(printing),ledger._json(guide),ledger._json(secondary)))
    result=_view(db,_load(db,quote_id))
    ledger.append_admin_event(db,actor,'buy_in.opened',dict(quote_id=quote_id,printing=printing,guide=guide,tcgplayer=secondary,
                                                            expires_at=expires),at=now)
    return result


def open_quote(db,actor,payload,key,*,defer=None,fetched=None,offline=False):
    accounts.check_role(actor,TEAM)
    return _open_quote(db,actor,payload,key,defer=defer,fetched=fetched,offline=offline)


def open_for_agent(db,actor,payload,key,*,reauthorize,defer=None,fetched=None):
    """Open under the machine identity. Credentials can change during the provider lookup."""
    quote = _open_quote(db,actor,payload,key,defer=defer,fetched=fetched,reauthorize=reauthorize)
    if 'quote_id' not in quote:
        return quote
    return get_for_agent(db,actor,quote['quote_id'])


def _open_quote(db,actor,payload,key,*,defer=None,fetched=None,offline=False,reauthorize=None):
    printing=_printing(payload)
    key,digest,prior=_request(db,actor,key,'open-buy-in',payload)
    if prior:
        if reauthorize:
            reauthorize()
            return prior
        if 'market_inputs' not in prior or prior.get('market_source')=='Cardmarket daily trend':
            return get(db,actor,prior['quote_id'])
        return prior
    if db.in_transaction:
        raise RuntimeError('Look up the market comparison outside a stock transaction.')
    if offline:
        fetched=offline_snapshot(printing)
    if defer is not None and fetched is None:
        defer(printing)
        return {'status':'looking_up'}
    guide,secondary = fetched if fetched is not None else market_snapshot(printing)
    with accounts.transaction(db):
        if reauthorize:
            reauthorize()
        key,digest,prior=_request(db,actor,key,'open-buy-in',payload)
        if prior:
            return prior
        result=save_snapshot(db,actor,printing,guide,secondary)
        return _remember(db,actor,key,digest,result)


def get(db,actor,quote_id):
    accounts.check_role(actor,TEAM)
    return _view(db,_load(db,quote_id))


def _agent_quote(db,actor,quote_id,*,now=None):
    row = db.execute('SELECT * FROM buy_in_quotes WHERE quote_id=? AND actor_id=?',
                     (quote_id,actor['id'])).fetchone()
    if not row:
        raise ledger.LedgerError('Purchase quote not found for this assistant.',404)
    return _view(db,row,now=now)


def get_for_agent(db,actor,quote_id):
    import buy_in_deals
    quote = _agent_quote(db,actor,quote_id)
    return dict(quote,offer=buy_in_deals.offer_for_quote(quote,buy_in_deals.settings(db)))


def totals_for_agent(db,actor,payload):
    import buy_in_deals
    import receiving
    from instinct_research import QUOTE_ID

    if not isinstance(payload,dict) or set(payload) != {'lines'}:
        raise ledger.LedgerError('Supply the quote lines for this collection.')
    lines = payload['lines']
    if not isinstance(lines,list) or not 1 <= len(lines) <= receiving.MAX_LINES:
        raise ledger.LedgerError(f'Choose between 1 and {receiving.MAX_LINES} quote lines.')
    quantities = {}
    for line in lines:
        if not isinstance(line,dict) or set(line) != {'quote_id','quantity'}:
            raise ledger.LedgerError('Supply a quote ID and quantity for each line.')
        quote_id,quantity = line['quote_id'],line['quantity']
        if not isinstance(quote_id,str) or not QUOTE_ID.fullmatch(quote_id) or quote_id in quantities:
            raise ledger.LedgerError('Choose a distinct purchase quote ID for each line.')
        if type(quantity) is not int or not 1 <= quantity <= receiving.MAX_COPIES:
            raise ledger.LedgerError(f'Each quantity must be a whole number between 1 and {receiving.MAX_COPIES}.')
        quantities[quote_id] = quantity
    if sum(quantities.values()) > receiving.MAX_COPIES:
        raise ledger.LedgerError(f'A collection can contain up to {receiving.MAX_COPIES} copies.')

    rates = buy_in_deals.settings(db)
    now = ledger._now()
    cash = credit = 0
    unpriced = []
    for quote_id,quantity in quantities.items():
        quote = _agent_quote(db,actor,quote_id,now=now)
        offer = buy_in_deals.offer_for_quote(quote,rates)
        if offer['cash_cents'] is None:
            unpriced.append(quote_id)
        else:
            cash += offer['cash_cents'] * quantity
            credit += offer['credit_cents'] * quantity
    return dict(currency='EUR',complete=not unpriced,cash_cents=None if unpriced else cash,
                credit_cents=None if unpriced else credit,priced_cash_cents=cash,priced_credit_cents=credit,
                unpriced_quote_ids=unpriced)


def enrich_fx(db, actor, payload, *, defer=None, converted=None):
    """Attach one dated conversion to an open USD-only quote, preserving its original observations."""
    accounts.check_role(actor, TEAM)
    if set(payload) != {'quote_id'}:
        raise ledger.LedgerError('Supply a single purchase quote ID.')
    row = _load(db, payload['quote_id'])
    if row['actor_id'] != actor['id']:
        raise ledger.LedgerError('Choose a purchase quote opened by this operator.', 403)
    quote = _view(db, row)
    reference = quote.get('tcgplayer') or {}
    if (quote['status'] in ('expired', 'offline') or reference.get('status') != 'available'
            or reference.get('currency') != 'USD' or 'eur_cents' in reference):
        return quote
    if converted is None:
        if defer is not None:
            defer((reference['market_cents'], payload))
            return {'status':'looking_up'}
        from tcgplayer_benchmark import convert_usd
        converted = convert_usd(reference['market_cents'])
    if converted['eur_cents'] is None:
        return quote
    with accounts.transaction(db):
        current = _view(db, row)
        if current['status'] != 'expired' and 'eur_cents' not in current['tcgplayer']:
            ledger.append_admin_event(db, actor, 'buy_in.fx_enriched', dict(quote_id=row['quote_id'], **converted))
            return _view(db, row)
        return current


def _queue_window(db,params):
    if set(params)-{'limit','after_id'}:
        raise ledger.LedgerError('Unknown purchase quote queue filter.')
    def arg(key,default=''):
        v=params.get(key,default)
        if isinstance(v,list) and len(v)==1:
            v=v[0]
        if not isinstance(v,str):
            raise ledger.LedgerError('Enter one purchase quote queue filter.')
        return v
    size=arg('limit','30')
    if not re.fullmatch(r'[1-9][0-9]{0,2}',size) or int(size)>100:
        raise ledger.LedgerError('Use a queue limit between 1 and 100.')
    after=arg('after_id')
    cursor=0
    if after:
        row=db.execute('SELECT rowid FROM buy_in_quotes WHERE quote_id=?',(after,)).fetchone()
        if not row:
            raise ledger.LedgerError('Unknown purchase quote cursor.')
        cursor=row[0]
    return cursor,int(size)


def _queue_page(rows,limit):
    quotes=[]
    for r in rows[:limit]:
        printing=json.loads(r['printing'])
        graded=printing.get('kind')=='graded'
        product=printing.get('cardmarket_id') or (json.loads(r['guide']).get('condition_low') or {}).get('cardmarket_id')
        quotes.append(dict(quote_id=r['quote_id'],printing=printing,created_at=r['created_at'],expires_at=r['expires_at'],
                           research_source='cardladder' if graded else 'cardmarket',
                           listing_url=_listing_url(product),
                           **customer_offer_pricing.research_fields(r['actor_id'],printing,_secondary(r))))
    return dict(quotes=quotes,next_after_id=quotes[-1]['quote_id'] if len(rows)>limit else None)


def pending(db,params):
    cursor,limit=_queue_window(db,params)
    rows=db.execute("""SELECT * FROM buy_in_quotes q WHERE q.rowid>? AND q.expires_at>?
        AND coalesce(json_extract(q.guide,'$.status'),'')!='offline'
        AND NOT EXISTS(SELECT 1 FROM buy_in_observations o WHERE o.quote_id=q.quote_id)
        ORDER BY q.rowid LIMIT ?""",(cursor,ledger._now(),limit+1)).fetchall()
    return _queue_page(rows,limit)


def _check_match(payload,printing,required):
    match=payload.get('matched_printing')
    if match is None and not required:
        return
    # An unmapped product requires the assistant to report the printing seen at
    # the source separately from the discovered source ID.
    bot_pricing._fields(match,set(buy_in_graded.PRINTING_FIELDS),'matched printing')
    if not buy_in_graded.printing_matches(match,printing):
        raise ledger.LedgerError('The observed source printing differs from the requested card.',409)


def _raw_observation(db,payload,printing,product,*,customer=False,secondary=None,observed=None):
    fields={'quote_id','observed_at','currency','offers','cardmarket_id','matched_printing'}
    if customer:
        fields.add('tcgplayer_sample')
    bot_pricing._fields(payload,fields,
                        'Cardmarket observation')
    if payload.get('currency')!='EUR':
        raise ledger.LedgerError('Supply EUR item prices excluding shipping.')
    if payload.get('cardmarket_id') is not None:
        supplied=bot_pricing._id(payload['cardmarket_id'],'cardmarket_id')
        if product and product!=supplied:
            raise ledger.LedgerError('The observed Cardmarket product differs from the requested product.',409)
        product=supplied
    if not product and payload.get('offers')!=[]:
        raise ledger.LedgerError('Supply the Cardmarket product ID found for this printing.')
    _check_match(payload,printing,not printing['cardmarket_id'] and bool(payload.get('offers')))
    offers,count,winner=bot_pricing._comparable_offers(db,payload,product,
        dict(printing,catalog_variant=printing['variant']),allow_empty=True)
    prices=sorted(o['price_cents'] for o in offers if not o['excluded_reason'])
    live=dict(eligible_offers=count,sampled_offers=len(offers),cardmarket_id=product,
              distinct_sellers=_distinct_sellers(offers),
              lowest_cents=winner['price_cents'] if winner else None,second_cents=prices[1] if count>1 else None,
              listing_url=winner['listing_url'] if winner else None,article_id=winner['article_id'] if winner else None,
              sample_scope='Submitted offers only. EUR item prices excluding shipping.')
    if 'tcgplayer_sample' in payload:
        live['tcgplayer_sample']=customer_offer_pricing.tcgplayer_sample(payload['tcgplayer_sample'],printing,
                                                                         secondary,observed)
    return live,offers


def observe(db,actor,payload,key):
    actor=ledger._actor(actor)
    if actor['role'] not in TEAM and not (actor['role']=='system' and actor['id'].startswith('bot:')):
        raise ledger.LedgerError('A named staff account or purchase quote agent is required.',403)
    if not isinstance(payload,dict):
        raise ledger.LedgerError('Supply a purchase quote observation.')
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        key,digest,prior=_request(db,actor,key,'observe-buy-in',payload)
        if prior:
            return prior
        row=_load(db,payload.get('quote_id'))
        quote=_view(db,row)
        if quote['status']=='offline':
            raise ledger.LedgerError('Live pricing is available in the store register.',409)
        observed=ledger._iso(ledger._text(payload,'observed_at',required=True,limit=80))
        now=ledger._now()
        if now>=row['expires_at'] or not row['created_at']<=observed<=now:
            raise ledger.LedgerError('Submit a fresh observation taken during this open purchase quote.',409)
        if row['actor_id']==customer_offer_pricing.ACTOR_ID:
            customer_offer_pricing.check_researcher(db,actor,row['quote_id'],observed,now)
        if quote['live'] and observed<=quote['live']['observed_at']:
            raise ledger.LedgerError('A newer or identical observation already exists.',409)
        printing=quote['printing']
        if printing.get('kind')=='graded':
            bot_pricing._fields(payload,{'quote_id','observed_at','cardladder_id','sales','matched_printing'},
                                'Card Ladder observation')
            _check_match(payload,printing,not printing['cardladder_id'] and bool(payload.get('sales')))
            confirmed=quote['cardladder'].get('cardladder_id') or printing['cardladder_id']
            result=buy_in_graded.observe(payload,dict(printing,cardladder_id=confirmed),observed)
            offers=result.pop('sales')
            live=dict(cardladder=result,sale_count=len(offers))
        else:
            previous=(quote['live'] or {}).get('cardmarket_id')
            if previous and 'cardmarket_id' in payload and str(payload['cardmarket_id'])!=previous:
                raise ledger.LedgerError('The Cardmarket product changed. Open a new quote for that printing.',409)
            product=previous or printing['cardmarket_id'] or (quote['condition_low'] or {}).get('cardmarket_id') or ''
            live,offers=_raw_observation(db,payload,printing,product,
                customer=row['actor_id']==customer_offer_pricing.ACTOR_ID,secondary=quote['tcgplayer'],observed=observed)
        live.update(observed_at=observed,submitted_by=actor['name'])
        event=ledger.append_admin_event(db,actor,'buy_in.observed',dict(quote_id=row['quote_id'],live=live,
            offer_digest=ledger._digest(offers)))
        db.execute('INSERT INTO buy_in_observations(quote_id,observed_at,details,offers,event_id) VALUES(?,?,?,?,?)',
                   (row['quote_id'],observed,ledger._json(live),ledger._json(offers),event))
        return _remember(db,actor,key,digest,_view(db,row))


def _receipt_summary(result):
    """The raw offers and graded sales are already archived once per quote/observation."""
    summary = dict(result)
    ref = {"observed_at": (result["live"] or {}).get("observed_at")}
    if result["printing"].get("kind") == "graded":
        ref["sale_ids"] = [s["sale_id"] for s in result["cardladder"].get("sales", [])]
        for key in ("cardladder", "cardladder_feed"):
            summary[key] = {k: v for k, v in result[key].items() if k != "sales"}
    else:
        summary.pop("listings")
    return dict(summary, sample_ref=ref)


def expand_receipt(db, summary):
    """Expand only the immutable source sample referenced when the operator received the copy."""
    if "sample_ref" not in summary:
        return summary
    result = dict(summary)
    ref = result.pop("sample_ref")
    quote_id = result["quote_id"]
    entries = []
    if ref["observed_at"] is not None:
        row = db.execute("SELECT offers FROM buy_in_observations WHERE quote_id=? AND observed_at=?",
                         (quote_id, ref["observed_at"])).fetchone()
        if row is None:
            raise ledger.LedgerError("The archived purchase observation is unavailable.", 409)
        entries = json.loads(row["offers"])
    if result["printing"].get("kind") == "graded":
        feed_sales = json.loads(_load(db, quote_id)["guide"]).get("sales", [])
        by_id = {s["sale_id"]: s for s in feed_sales}
        by_id.update((s["sale_id"], s) for s in entries)
        try:
            selected = [by_id[sale_id] for sale_id in ref["sale_ids"]]
        except KeyError:
            raise ledger.LedgerError("An archived Card Ladder sale is unavailable.", 409) from None
        result["cardladder"] = dict(result["cardladder"], sales=selected)
        result["cardladder_feed"] = dict(result["cardladder_feed"], sales=feed_sales)
    else:
        result["listings"] = _listing_rows(entries)
    return result


def evidence(db,actor,quote_id,card,*,receipt_cache=None):
    """Validate the physical copy and cache its compact sample across identical units in a receipt."""
    accounts.check_role(actor,TEAM)
    cached = receipt_cache.get(quote_id) if receipt_cache is not None else None
    if cached is None:
        row=_load(db,quote_id)
        result=_view(db,row)
        owner=row['actor_id']
        if receipt_cache is not None:
            result = _receipt_summary(result)
            receipt_cache[quote_id] = (owner, result)
    else:
        owner, result = cached
    if owner!=actor['id']:
        raise ledger.LedgerError('Attach a purchase quote opened by this operator.',403)
    if result['status']=='expired':
        raise ledger.LedgerError('The purchase quote expired. Open a fresh comparison.',409)
    printing=result['printing']
    if card.get('kind')!=printing.get('kind','raw') or card.get('stock_class')=='consigned':
        raise ledger.LedgerError('The purchase quote must match the shop-owned card type.',409)
    def text(value):
        return ' '.join((value or '').strip().casefold().split())
    fields=FIELDS+(('grading_company','grade') if card.get('kind')=='graded' else ())
    source_key='cardladder_id' if card.get('kind')=='graded' else 'cardmarket_id'
    if (any(text(card.get(k))!=text(printing[k]) for k in fields)
            or (card.get('catalog_id') or '')!=printing['catalog_id']
            or text(card.get('catalog_variant'))!=text(printing['variant'])
            or card.get(source_key) and str(card[source_key])!=printing.get(source_key)):
        raise ledger.LedgerError('The received printing differs from the purchase quote. Open a new quote.',409)
    return result


def verify(db):
    """Compare stored guide snapshots and observed offers with the signed-off register history."""
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='buy_in_quotes'").fetchone()
    kinds = "('buy_in.opened','buy_in.observed')"
    if not exists:
        return 'Purchase quote records are missing.' if db.execute(
            f'SELECT 1 FROM events WHERE kind IN {kinds} LIMIT 1').fetchone() else None
    opened = set()
    observations = 0
    try:
        for event in db.execute(f'SELECT * FROM events WHERE kind IN {kinds} ORDER BY id'):
            data = json.loads(event['data'])
            quote_id = data['quote_id']
            if event['kind']=='buy_in.opened':
                row = db.execute('SELECT * FROM buy_in_quotes WHERE quote_id=?',(quote_id,)).fetchone()
                if (not row or quote_id in opened or row['actor_id']!=event['actor_id']
                        or row['created_at']!=event['created_at'] or row['expires_at']!=data['expires_at']
                        or json.loads(row['printing'])!=data['printing'] or json.loads(row['guide'])!=data['guide']
                        or _secondary(row)!=data.get('tcgplayer')):
                    return f'Purchase quote differs from opening event {event["id"]}.'
                opened.add(quote_id)
            else:
                row = db.execute('SELECT * FROM buy_in_observations WHERE event_id=?',(event['id'],)).fetchone()
                if (quote_id not in opened or not row or row['quote_id']!=quote_id
                        or row['observed_at']!=data['live']['observed_at'] or json.loads(row['details'])!=data['live']
                        or ledger._digest(json.loads(row['offers']))!=data['offer_digest']):
                    return f'Purchase quote listing evidence differs at event {event["id"]}.'
                observations += 1
        if (len(opened)!=db.execute('SELECT COUNT(*) FROM buy_in_quotes').fetchone()[0] or
                observations!=db.execute('SELECT COUNT(*) FROM buy_in_observations').fetchone()[0]):
            return 'Purchase quote evidence has no matching register event.'
    except (ValueError,KeyError,TypeError):
        return 'Purchase quote evidence is unreadable.'
    return None
