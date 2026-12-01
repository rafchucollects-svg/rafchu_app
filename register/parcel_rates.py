"""Shop-defined international postage bands. Money is in EUR cents and weights are in grams."""
import json
import re

import ledger


def destination(value):
    if not isinstance(value, str) or not re.fullmatch('[A-Za-z]{2}', value.strip()):
        raise ledger.LedgerError('Enter the two-letter destination country code.')
    return value.strip().upper()


def weight(value):
    if type(value) is not int or not 1 <= value <= 1_000_000:
        raise ledger.LedgerError('Enter a positive packed weight in whole grams.')
    return value


def settings(db):
    row = db.execute("SELECT id,data FROM events WHERE kind='shipping.rates' ORDER BY id DESC LIMIT 1").fetchone()
    return dict(revision=row['id'], countries=json.loads(row['data'])['countries']) if row else dict(revision=0,countries={})


def save(db, actor, payload, at):
    if actor['role'] not in ('owner','manager'):
        raise ledger.LedgerError('A manager must change the shipping rates.',403)
    if set(payload) != {'revision','country','bands'} or type(payload['revision']) is not int:
        raise ledger.LedgerError('Supply the reviewed rates revision, destination and weight bands.')
    country = destination(payload['country'])
    if country in ('FI','AX'):
        raise ledger.LedgerError('Use the domestic Posti tariff for Finland and Åland.')
    bands = payload['bands']
    if not isinstance(bands,list) or len(bands)>50:
        raise ledger.LedgerError('Use up to 50 weight bands per destination.')
    checked = []
    for row in bands:
        if not isinstance(row,dict) or set(row) != {'max_g','amount_cents'}:
            raise ledger.LedgerError('Each band needs a maximum packed weight and a price.')
        ceiling = weight(row['max_g'])
        if checked and ceiling <= checked[-1]['max_g']:
            raise ledger.LedgerError('Weight limits must increase without duplicates.')
        fee = ledger._money(row,'amount_cents')
        checked.append(dict(max_g=ceiling, amount_cents=fee))
    current = settings(db)
    if current['revision'] != payload['revision']:
        raise ledger.LedgerError('Shipping rates changed. Reload the rates before saving.',409)
    countries = current['countries']
    if checked:
        countries[country] = checked
    else:
        countries.pop(country,None)
    event = ledger.append_admin_event(db,actor,'shipping.rates',{'countries':countries},at=at)
    return dict(revision=event,countries=countries)


def quote(db, country, grams, *, domestic_source=None, domestic_cents=None):
    country, grams = destination(country), weight(grams)
    if country in ('FI','AX'):
        sources = {'shipit':'Shipit account · Posti quote', 'posti':'Posti receipt or invoice'}
        if not isinstance(domestic_source,str) or domestic_source not in sources or domestic_cents is None:
            raise ledger.LedgerError('Enter the actual domestic Shipit/Posti quote or invoice total.')
        fee = ledger._money({'amount_cents':domestic_cents},'amount_cents')
        return dict(country=country,weight_g=grams,amount_cents=fee,basis=sources[domestic_source],
                    rate_revision=domestic_source,currency='EUR')
    rates = settings(db)
    for band in rates['countries'].get(country, ()):
        if grams <= band['max_g']:
            return dict(country=country, weight_g=grams, amount_cents=band['amount_cents'], max_g=band['max_g'],
                        basis='Shop international rate', rate_revision=rates['revision'], currency='EUR')
    raise ledger.LedgerError('No shop rate covers this destination and packed weight. Ask a manager to set a rate.')
