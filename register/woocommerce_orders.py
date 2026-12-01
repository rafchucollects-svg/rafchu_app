"""Verify WooCommerce order line data before booking it in the stock register."""
import datetime
import re
from decimal import Decimal, InvalidOperation

import ledger
import web_order_custody as custody
from integrations import IntegrationError, _cents

def _timestamp(order, field):
    raw = order.get(field)
    if raw is None or raw == '':
        return None
    try:
        dt = datetime.datetime.fromisoformat(raw.replace('Z','+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc).isoformat(timespec='microseconds')
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise IntegrationError('Invalid WooCommerce order timestamp.') from None


def _amount(line):
    try:
        net = Decimal(str(line['total']))
        tax = Decimal(str(line['total_tax']))
        if any(not v.is_finite() or not 0 <= v <= 100000000 for v in (net, tax)):
            raise ValueError
        cents = _cents(net + tax)
        if not 0 < cents <= 10000000000:
            raise ValueError
        return cents
    except (InvalidOperation, KeyError, ValueError):
        raise IntegrationError('Invalid order line amount.',409) from None


def _managed_lines(order):
    """Validate the whole envelope before touching inventory; keep no customer data."""
    lines, issues, ids, copies = {}, {}, set(), set()
    unmanaged = 0
    for row in order['line_items']:
        if not isinstance(row,dict) or not custody.valid_id(row.get('id')) or row['id'] in ids:
            raise IntegrationError('Every WooCommerce line needs a unique positive line ID.')
        ids.add(row['id'])
        sku = row.get('sku') or ''
        if not isinstance(sku,str):
            raise IntegrationError('Invalid WooCommerce SKU.')
        sku = sku.strip().upper()
        if not sku.startswith(('TK-','CC-')):
            unmanaged += 1
            continue
        ref = f"{order['id']}/{row['id']}"
        line = {'reference':ref,'card_id':sku[:200]}
        lines[ref] = line
        if not re.fullmatch(ledger.SKU_PATTERN,sku):
            issues[ref] = 'Unknown physical copy identifier.'
        elif sku in copies:
            issues[ref] = 'Two order lines name the same physical copy.'
        elif type(row.get('quantity')) is not int or row['quantity'] != 1:
            issues[ref] = 'A physical copy must have a quantity of one.'
        elif order.get('currency') != 'EUR':
            issues[ref] = 'An EUR order is required for this register.'
        copies.add(sku)
        try:
            line['amount_cents'] = _amount(row)
        except IntegrationError as exc:
            issues.setdefault(ref,str(exc))
    return lines, issues, unmanaged


def _check_listing_identity(conn, channel, order, lines, issues):
    from channel_stock import known_product
    claimable=set()
    for row in order['line_items']:
        ref=f"{order['id']}/{row['id']}"
        if ref not in lines:
            continue
        sku=lines[ref]['card_id']
        pinned=known_product(conn,channel,sku)
        variation=row.get('variation_id',0)
        if type(variation) is not int or variation!=0:
            issues[ref]='This WooCommerce line identifies a variation. Review the physical copy and its simple listing.'
        elif pinned is not None and (type(row.get('product_id')) is not int or row['product_id']!=pinned):
            issues[ref]='The WooCommerce order names a different product for this physical copy. Verify the original listing.'
        else:
            claimable.add(sku)
    return claimable



def release_holds(conn, actor, payload, at):
    return custody.release_holds(conn, actor, payload, at, 'woo')


def normalize(order):
    if (not isinstance(order,dict) or not custody.valid_id(order.get('id'))
            or not isinstance(order.get('status'),str) or not isinstance(order.get('line_items'),list)
            or ('refunds' in order and not isinstance(order['refunds'],list))):
        raise IntegrationError('Invalid WooCommerce order.')
    lines, issues, unmanaged = _managed_lines(order)
    status = order['status']
    # WooCommerce puts cash-on-delivery orders into processing before collection.
    # An explicit empty native payment date also signals unconfirmed settlement.
    payment_time = _timestamp(order,'date_paid_gmt')
    awaiting_collection = status == 'processing' and (
        order.get('payment_method') == 'cod' or
        ('date_paid_gmt' in order and payment_time is None))
    snapshot = dict(id=order['id'], status=status, shipping_state=status, modified=_timestamp(order,'date_modified_gmt'),
                    paid=status == 'completed' or (status == 'processing' and not awaiting_collection),
                    reserve_unpaid=status == 'on-hold' or awaiting_collection,
                    closed=status in ('cancelled','refunded','trash') or bool(order.get('refunds')))
    # Woo totals exclude the separately stated shipping tax. Do not retain recipient details.
    methods = order.get('shipping_lines')
    if isinstance(methods,list) and methods and all(isinstance(m,dict) for m in methods):
        if all(m.get('method_id') in ('local_pickup','pickup_location') for m in methods):
            snapshot['delivery'] = {'mode':'pickup'}
        elif (all(isinstance(m.get('method_id'),str) and m['method_id'] and
                  m['method_id'] not in ('local_pickup','pickup_location') for m in methods) and
              order.get('currency') == 'EUR' and
              all(isinstance(order.get(k),str) and re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,2})?',order[k])
                  for k in ('shipping_total','shipping_tax'))):
            location = order.get('shipping')
            country = location.get('country') if isinstance(location,dict) else None
            # Some Woo shops address Åland with country FI and a 22xxx postcode.
            if country == 'FI' and re.fullmatch(r'(?:(?:FI|AX)\s*-\s*)?22[0-9]{3}',str(location.get('postcode','')).strip(),re.I):
                country = 'AX'
            cents = _cents(Decimal(order['shipping_total']) + Decimal(order['shipping_tax']))
            snapshot['delivery'] = {'mode':'carrier','charged_cents':cents,'source':'WooCommerce'}
            if isinstance(country,str) and re.fullmatch('[A-Z]{2}',country):
                snapshot['delivery']['country'] = country
    return snapshot,lines,issues,unmanaged


def book(conn,channel,order,normalized,reviewer=None):
    snapshot,lines,issues,unmanaged=normalized
    claimable=_check_listing_identity(conn,channel,order,lines,issues)
    import web_product_orders
    allocation = None
    for row in order['line_items']:
        sku = (row.get('sku') or '').strip().upper()
        ref = f"{order['id']}/{row['id']}"
        binding,error = web_product_orders.lookup(conn,channel,row.get('product_id'),row.get('variation_id',0),sku)
        if ref in lines:
            if binding:
                issues[ref] = 'This external listing is mapped to a store product. Review its physical label and online SKU.'
                claimable.discard(lines[ref]['card_id'])
            continue
        if not binding and not error:
            continue
        if allocation is None:
            allocation = web_product_orders.Allocation(conn,channel,order['id'],'woo',{x['card_id'] for x in lines.values()})
        unmanaged -= 1
        total = None
        if order.get('currency') != 'EUR':
            error = 'An EUR order is required for this register.'
        else:
            try:
                total = _amount(row)
            except IntegrationError as exc:
                error = str(exc)
        allocation.expand(ref,sku,binding,error,row.get('quantity'),total,lines,issues,claimable)
    return custody.book(conn,'woo',channel,snapshot,lines,issues,unmanaged,reviewer,claimable=claimable)


def apply(conn,channel,order,reviewer=None):
    normalized=normalize(order)
    conn.execute('BEGIN IMMEDIATE')
    try:
        result=book(conn,channel,order,normalized,reviewer)
        conn.commit()
        return result
    except BaseException:
        conn.rollback()
        raise
