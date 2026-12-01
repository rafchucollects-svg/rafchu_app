"""Market evidence used to price a customer's conditional offer after Instinct checks it."""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import json
import re

import bot_pricing
import buy_in_graded
import catalog
import catalog_mapping
import ledger
import tcgplayer_benchmark


ACTOR_ID = 'system:customer-offers'
# Shop comparison policy. TCGplayer has no separate Mint tier. Its LP is a
# different grade from Cardmarket's LP, so never match these codes literally.
_CONDITIONS = {
    'MT': ('Mint', None),
    'NM': ('Near Mint', 'Near Mint'),
    'EX': ('Excellent', 'Lightly Played'),
    'GD': ('Good', 'Moderately Played'),
    'LP': ('Light Played', 'Moderately Played'),
    'PL': ('Played', 'Heavily Played'),
    'PO': ('Poor', 'Damaged'),
}
_CARDMARKET = {v.casefold(): k for k, (name, _) in _CONDITIONS.items() for v in (k, name)}
_CARDMARKET['m'] = 'MT'
_TCGPLAYER = {'nm':'Near Mint', 'lp':'Lightly Played', 'mp':'Moderately Played',
              'hp':'Heavily Played', 'dm':'Damaged', 'dmg':'Damaged'}
_TCGPLAYER.update({v.casefold(): v for v in tuple(_TCGPLAYER.values())})


def _label(value):
    return ' '.join(value.replace('-', ' ').casefold().split()) if isinstance(value, str) else ''


def normalize_condition(value):
    condition = _CARDMARKET.get(_label(value))
    if not condition:
        raise ledger.LedgerError('Choose a Cardmarket condition from Mint through Poor.')
    return condition


def condition_label(value):
    code = normalize_condition(value)
    return f'{_CONDITIONS[code][0]} ({code})'


def snapshot(printing):
    """Check the exact physical edition against the same cached catalog used at the counter."""
    import buy_in_quotes
    try:
        record = catalog.get(printing['catalog_id']) if printing.get('catalog_id') else tcgplayer_benchmark._printing(printing)
    except catalog.CatalogError:
        record = None
    source_printing = printing
    if record:
        options = catalog_mapping.purchase_editions(record)['candidates']
        finish = catalog_mapping._finish(printing['finish'])
        choices = [row for row in options if catalog_mapping._finish(row['finish']) == finish]
        qualifier = _label(printing.get('variant'))
        if qualifier:
            choices = [row for row in choices if _label(row['variant']) == qualifier]
        if len(choices) == 1 and _label(choices[0]['variant']) == qualifier and choices[0]['cardmarket_id']:
            printing = dict(printing, cardmarket_id=choices[0]['cardmarket_id'])
        # A uniquely identified manual entry can also use TCGGO's language-specific condition low.
        source_printing = dict(printing, catalog_id=record['id'])
    guide, secondary = buy_in_quotes.market_snapshot(source_printing)
    return printing, guide, secondary


def research_fields(actor_id, printing, secondary):
    if actor_id != ACTOR_ID or printing.get('kind', 'raw') != 'raw':
        return {}
    condition = normalize_condition(printing.get('condition'))
    product = (secondary or {}).get('product_id')
    return {'tcgplayer_lookup': {
        'condition': _CONDITIONS[condition][1], 'product_id': product,
        'product_url': 'https://www.tcgplayer.com/product/'+str(product) if product else None,
    }}


def check_researcher(db, actor, quote_id, observed, now):
    """Only the addressed assistant can attach a source product or price to this quote."""
    request = db.execute("""SELECT r.created_at FROM instinct_research_requests r JOIN json_each(r.quote_ids) j
        WHERE r.target_id=? AND r.actor_id=? AND r.expires_at>? AND j.value=? ORDER BY r.event_id DESC LIMIT 1""",
        (actor['id'].removeprefix('bot:'), ACTOR_ID, now, quote_id)).fetchone()
    if actor['role'] != 'system' or not actor['id'].startswith('bot:') or not request:
        raise ledger.LedgerError('Only the assistant assigned to this customer request can submit research.', 403)
    if observed < request['created_at']:
        raise ledger.LedgerError('Check the card again after the customer research request was issued.', 409)


def _exchange_rate(reference, sample, observed):
    # The opening snapshot includes the ECB conversion for a matched US number.
    # An assistant identifying a previously unmapped product can supply a dated rate.
    fx = (reference or {}).get('fx')
    observation_day = date.fromisoformat(observed[:10])
    if fx and not 0 <= (observation_day - date.fromisoformat(fx['as_of'])).days <= tcgplayer_benchmark.ECB_MAX_AGE.days:
        fx = None
    fx = fx or sample.get('fx')
    bot_pricing._fields(fx, {'source','source_url','as_of','usd_per_eur'}, 'USD exchange rate')
    source = ledger._text(fx, 'source', required=True)
    rate = fx.get('usd_per_eur')
    if not isinstance(rate, str) or not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,8})?', rate) or Decimal(rate) <= 0:
        raise ledger.LedgerError('Supply the documented positive USD per EUR exchange rate.')
    try:
        day = date.fromisoformat(fx['as_of'])
        age = (observation_day - day).days
        if not 0 <= age <= tcgplayer_benchmark.ECB_MAX_AGE.days:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ledger.LedgerError('Supply an exchange rate dated within seven days of the observation.') from None
    return dict(source=source, as_of=day.isoformat(), usd_per_eur=rate)


def tcgplayer_sample(sample, printing, reference, observed):
    bot_pricing._fields(sample, {'product_id','matched_printing','currency','offers','fx'}, 'TCGplayer sample')
    product = bot_pricing._id(sample.get('product_id'), 'product_id')
    expected = (reference or {}).get('product_id')
    if expected and str(expected) != product:
        raise ledger.LedgerError('The observed TCGplayer product differs from the matched edition.', 409)
    match = sample.get('matched_printing')
    bot_pricing._fields(match, set(buy_in_graded.PRINTING_FIELDS), 'TCGplayer printing')
    if not buy_in_graded.printing_matches(match, printing):
        raise ledger.LedgerError('The observed TCGplayer printing differs from the requested card.', 409)
    if sample.get('currency') != 'USD':
        raise ledger.LedgerError('Submit TCGplayer item prices in USD cents, excluding shipping.')
    rows = sample.get('offers')
    if not isinstance(rows, list) or len(rows) > bot_pricing.MAX_OFFERS:
        raise ledger.LedgerError('Submit up to 100 TCGplayer listings.')
    target_grade = _CONDITIONS[normalize_condition(printing['condition'])][1]
    target = bot_pricing._edition(printing)
    seen = set()
    eligible = []
    for row in rows:
        bot_pricing._fields(row, {'listing_id','seller_name','price_cents','condition','language','finish','variant',
                                 'own_listing','available','graded','signed','altered'}, 'TCGplayer listing')
        listing_id = bot_pricing._id(row.get('listing_id'), 'listing_id')
        if listing_id in seen:
            raise ledger.LedgerError('Each TCGplayer listing ID must occur only once.')
        seen.add(listing_id)
        seller = ledger._text(row, 'seller_name', required=True, limit=100)
        cents = ledger._money(row, 'price_cents', minimum=1)
        grade = _TCGPLAYER.get(_label(row.get('condition')))
        if not grade:
            raise ledger.LedgerError('Choose a supported TCGplayer listing condition.')
        if 'variant' not in row:
            raise ledger.LedgerError('Supply the TCGplayer variant or null for an unqualified printing.')
        details = {k:ledger._text(row,k,required=True) for k in ('language','finish')}
        details.update(condition=grade, variant=ledger._text(row,'variant',required=True,limit=300)
                       if row['variant'] is not None else None)
        actual = bot_pricing._edition(details)
        flags = {k: row.get(k, k == 'available') for k in ('available','graded','signed','altered')}
        if type(row.get('own_listing')) is not bool or any(type(v) is not bool for v in flags.values()):
            raise ledger.LedgerError('Confirm listing ownership and use boolean listing flags.')
        if (grade == target_grade and actual[0] == target[0] and actual[2:] == target[2:]
                and flags['available'] and not row['own_listing'] and not any(flags[k] for k in ('graded','signed','altered'))):
            eligible.append(dict(listing_id=listing_id,seller_name=seller,usd_cents=cents))
    result = dict(product_id=product, product_url='https://www.tcgplayer.com/product/'+product,
                  condition=target_grade, eligible_offers=len(eligible), sampled_offers=len(rows), lowest=None)
    if eligible:
        fx = _exchange_rate(reference, sample, observed)
        winner = min(eligible, key=lambda item:(item['usd_cents'], int(item['listing_id'])))
        eur = int((Decimal(winner['usd_cents']) / Decimal(fx['usd_per_eur'])).quantize(1, rounding=ROUND_HALF_UP))
        ledger._money({'eur_cents':eur}, 'eur_cents', minimum=1)
        result['lowest'] = dict(winner, eur_cents=eur, fx=fx)
    return result


def market(printing, live, api, us):
    grade = normalize_condition(printing['condition'])
    evidence = dict(reported_condition=grade,tcgplayer_condition=_CONDITIONS[grade][1])
    if not live:
        return dict(market_cents=None,market_source=None,market_inputs=[],conditional_evidence=evidence)
    api = api or {}
    sample = live.get('tcgplayer_sample') or {}
    lowest = sample.get('lowest')
    cents = source = marketplace = None
    if live.get('lowest_cents'):
        marketplace = 'Cardmarket'
        cents, source = live['lowest_cents'], 'Cardmarket lowest comparable listing'
        evidence.update(article_id=live['article_id'], source_url=live['listing_url'])
    elif lowest:
        marketplace = 'TCGplayer'
        cents, source = lowest['eur_cents'], 'TCGplayer lowest '+sample['condition']+' listing'
        evidence.update(lowest, product_id=sample['product_id'], source_url=sample['product_url'])
    elif (api.get('currency') == 'EUR' and _CARDMARKET.get(_label(api.get('condition'))) == grade
            and api.get('low_cents')):
        cents, source = api['low_cents'], 'Cardmarket '+grade+' low via '+api['source']
        marketplace = 'Cardmarket'
        evidence.update(api)
    elif grade == 'NM' and us and us.get('status') == 'available' and us.get('eur_cents'):
        cents, source = us['eur_cents'], 'TCGplayer edition Market Price'
        marketplace = 'TCGplayer'
        evidence.update(us)
    inputs = [dict(marketplace=marketplace,source=source,amount_cents=cents,currency='EUR')] if cents else []
    return dict(market_cents=cents, market_source=source, market_inputs=inputs, conditional_evidence=evidence)


def result(db, request_id, quote_id):
    """Only the requested assistant's observation can unlock this particular quote."""
    row = db.execute("""SELECT q.printing,q.guide,q.tcgplayer,o.details,o.observed_at,o.event_id,
                        r.target_id FROM instinct_research_requests r
        JOIN json_each(r.quote_ids) j ON j.value=?
        JOIN buy_in_quotes q ON q.quote_id=j.value
        JOIN buy_in_observations o ON o.quote_id=q.quote_id
        JOIN events e ON e.id=o.event_id
        WHERE r.id=? AND e.actor_id='bot:' || r.target_id
          AND o.event_id>r.event_id AND o.observed_at>=r.created_at
        ORDER BY o.observed_at DESC LIMIT 1""", (quote_id, request_id)).fetchone()
    if not row:
        return None
    us = json.loads(row['tcgplayer']) if row['tcgplayer'] else None
    chosen = market(json.loads(row['printing']), json.loads(row['details']),
                    json.loads(row['guide']).get('condition_low'), us)
    evidence = chosen.pop('conditional_evidence')
    evidence.update(quote_id=quote_id,request_id=request_id,observation_event_id=row['event_id'],assistant=row['target_id'])
    return dict(chosen,observed_at=row['observed_at'],evidence=evidence)
