"""Card Ladder evidence for a graded card offered at the counter."""
import csv
from io import StringIO
from urllib.parse import urlsplit

import bot_pricing
import integrations
import ledger


SALE_FIELDS = ('cardladder_id', 'grading_company', 'grade', 'sale_id', 'sold_at', 'amount',
               'currency', 'eur_per_unit', 'fx_source')
PRINTING_FIELDS = ('name', 'set_name', 'number', 'language', 'finish', 'variant')


def printing_matches(match, printing):
    def normalized(value):
        if value is None:
            return ''
        if isinstance(value,str):
            return ' '.join(value.casefold().split())
        return None
    return all(field in match and normalized(match[field]) == normalized(printing.get(field)) for field in PRINTING_FIELDS)


def _feed_printing(content, printing):
    """An enriched supplier export can identify a printing without a previously mapped ID."""
    rows = csv.DictReader(StringIO(content))
    if not set(PRINTING_FIELDS).issubset(rows.fieldnames or ()):
        return printing if printing.get('cardladder_id') else None
    requested = printing.get('cardladder_id')
    matches = set()
    conflicts = set()
    for row in rows:
        source_id = (row.get('cardladder_id') or '').strip()
        if not source_id or (requested and source_id != requested):
            continue
        if printing_matches(row,printing):
            matches.add(source_id)
        else:
            conflicts.add(source_id)
    if len(matches) == 1 and matches.isdisjoint(conflicts):
        return dict(printing,cardladder_id=matches.pop())
    return None


def snapshot(printing, detail, status='unavailable'):
    return dict(status=status, provider='Card Ladder', detail=detail, median_cents=None,
                cardladder_id=printing.get('cardladder_id', ''), sales=[])


def _match(content, printing, now):
    matches, _ = integrations._slab_quotes(content, [dict(printing, id='quote')], now)
    if not matches:
        return snapshot(printing, 'No matching completed sales in the past 90 days.', 'no_comparables')
    cents, observed, evidence = matches['quote']
    return dict(status='available', provider='Card Ladder', median_cents=cents, as_of=integrations._iso(observed),
                detail='Median of the latest matching completed sales in the past 90 days, up to five.',
                **evidence)


def feed_snapshot(printing):
    if not integrations.env('CARDLADDER_FEED'):
        return snapshot(printing, 'The register has no connected Card Ladder sales feed.')
    try:
        content = integrations._read_feed('cardladder')
        if len(content) > integrations.FEED_LIMIT:
            raise ValueError()
        content = content.decode('utf-8-sig')
        target = _feed_printing(content,printing)
        if not target:
            return snapshot(printing, 'The sales feed has no unique match for this printing and edition.')
        return _match(content,target,integrations._date(ledger._now()))
    except (ValueError, OSError, csv.Error, ArithmeticError):
        return snapshot(printing, 'The connected Card Ladder sales feed could not supply comparable sales.')


def _sale_url(value):
    if not value:
        return ''
    url = ledger._text({'url': value}, 'url', required=True, limit=1500)
    try:
        parts = urlsplit(url)
    except ValueError:
        raise ledger.LedgerError('Use the specific HTTPS Card Ladder sale URL.') from None
    host = parts.netloc.casefold()
    if (parts.scheme != 'https' or not (host == 'cardladder.com' or host.endswith('.cardladder.com'))
            or '@' in host or '\\' in url or not parts.path.strip('/') or any(c.isspace() for c in url)):
        raise ledger.LedgerError('Use the specific HTTPS Card Ladder sale URL.')
    return url


def observe(payload, printing, observed):
    """Validate the assistant's completed-sale sample using the register's feed pricing rules."""
    rows = payload.get('sales')
    if not isinstance(rows, list) or len(rows) > 100:
        raise ledger.LedgerError('Submit up to 100 observed Card Ladder sales.')
    source_id = ledger._text(payload, 'cardladder_id', required=bool(rows))
    if printing.get('cardladder_id') and source_id and source_id != printing['cardladder_id']:
        raise ledger.LedgerError('The Card Ladder printing differs from the requested reference.', 409)
    target = dict(printing, cardladder_id=source_id or printing.get('cardladder_id', ''))
    stream = StringIO()
    writer = csv.DictWriter(stream, fieldnames=SALE_FIELDS)
    writer.writeheader()
    urls = {}
    for row in rows:
        bot_pricing._fields(row, set(SALE_FIELDS) | {'sale_url'}, 'Card Ladder sale')
        item = {field:ledger._text(row, field, required=True)
                for field in ('cardladder_id', 'grading_company', 'grade', 'sale_id', 'sold_at', 'currency')}
        if (item['cardladder_id'] != target['cardladder_id']
                or item['grading_company'].casefold() != printing['grading_company'].casefold()
                or integrations._grade(item['grade']) != integrations._grade(printing['grade'])):
            raise ledger.LedgerError('Each completed sale must match the Card Ladder printing, grader and grade.', 409)
        if item['sale_id'] in urls:
            raise ledger.LedgerError('Each Card Ladder sale ID must appear once.')
        urls[item['sale_id']] = _sale_url(row.get('sale_url'))
        item.update(amount=row.get('amount'), eur_per_unit=row.get('eur_per_unit'),
                    fx_source=ledger._text(row, 'fx_source'))
        writer.writerow(item)
    try:
        result = _match(stream.getvalue(), target, integrations._date(observed))
    except (integrations.IntegrationError, csv.Error, ArithmeticError) as exc:
        raise ledger.LedgerError(str(exc)) from None
    for sale in result['sales']:
        if urls[sale['sale_id']]:
            sale['sale_url'] = urls[sale['sale_id']]
    return result


def combined(feed, observation, sales):
    """Use the latest distinct sales across the supplier and the assistant's current sample."""
    if not feed.get('sales'):
        return dict(observation,sales=sales)
    if not sales:
        return feed
    by_id={sale['sale_id']:sale for sale in feed['sales']}
    for sale in sales:
        previous=by_id.get(sale['sale_id'])
        if previous and any(sale[k]!=previous[k] for k in ('sold_at','currency','eur_cents')):
            raise ledger.LedgerError('The submitted sale conflicts with the licensed feed for that sale ID.',409)
        by_id[sale['sale_id']]=sale
    sample=sorted(by_id.values(),key=lambda sale:(integrations._date(sale['sold_at']),sale['sale_id']),reverse=True)[:5]
    cents=sorted(sale['eur_cents'] for sale in sample)
    median=(cents[len(cents)//2]+cents[(len(cents)-1)//2]+1)//2
    return dict(observation,sales=sample,median_cents=median,as_of=sample[0]['sold_at'])
