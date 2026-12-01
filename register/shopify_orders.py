"""Authenticate Shopify notifications, then book the authoritative order from the bound shop."""
import base64
import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import re
import time
import uuid

import ledger
import stock_holds
import web_product_orders
from integrations import IntegrationError, _channel_actor
from shopify_api import Client, gid, gid_number
import web_order_custody as custody

_TOPICS = {'orders/create', 'orders/paid', 'orders/updated', 'orders/cancelled', 'refunds/create'}


def init_db(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS shopify_notifications(
            channel TEXT NOT NULL,digest TEXT NOT NULL,order_id INTEGER NOT NULL,
            received_at TEXT NOT NULL,PRIMARY KEY(channel,digest));
        CREATE TABLE IF NOT EXISTS shopify_order_queue(
            channel TEXT NOT NULL,order_id INTEGER NOT NULL,pending INTEGER NOT NULL DEFAULT 1,
            applied INTEGER NOT NULL DEFAULT 0,terminal_hint INTEGER NOT NULL DEFAULT 0,
            paid_hint INTEGER NOT NULL DEFAULT 0 CHECK(paid_hint IN (0,1)),
            token TEXT,lease_until REAL NOT NULL DEFAULT 0,next_at REAL NOT NULL DEFAULT 0,
            failures INTEGER NOT NULL DEFAULT 0,error TEXT,last_success TEXT,
            PRIMARY KEY(channel,order_id));
        CREATE INDEX IF NOT EXISTS shopify_pending_orders
            ON shopify_order_queue(channel,next_at) WHERE pending>applied;
    """)
    conn.execute('BEGIN IMMEDIATE')
    try:
        if 'paid_hint' not in {row[1] for row in conn.execute('PRAGMA table_info(shopify_order_queue)')}:
            conn.execute('ALTER TABLE shopify_order_queue ADD COLUMN paid_hint INTEGER NOT NULL DEFAULT 0 CHECK(paid_hint IN (0,1))')
            # Earlier versions could acknowledge a stale unpaid read after a signed paid
            # notification. Only reopen orders with their original, still-owned provisional hold.
            conn.execute("""UPDATE shopify_order_queue AS q SET paid_hint=1,
                pending=MAX(pending,applied+1),next_at=0 WHERE EXISTS (
                    SELECT 1 FROM web_order_state s WHERE s.provider='shopify' AND s.phase='pending'
                    AND s.channel=q.channel AND s.order_id=q.order_id)
                AND EXISTS (SELECT 1 FROM cards c JOIN events e ON e.card_id=c.id
                    WHERE c.status='held' AND c.hold_key='order:shopify:'||q.channel||':'||q.order_id
                    AND e.kind='order.shopify_pending' AND e.actor_role='system' AND e.actor_id='channel:'||q.channel
                    AND json_extract(e.data,'$.hold_key')=c.hold_key)""")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _binding_for_variant(conn, config, variant):
    return conn.execute('SELECT * FROM shopify_bindings WHERE channel=? AND shop=? AND variant_id=?',
                        (config['id'],config['shop'],variant)).fetchone()


def _routing(order, topic):
    if not isinstance(order, dict):
        raise IntegrationError('Invalid Shopify notification.')
    if topic == 'refunds/create':
        refund = gid(order.get('id'), 'Refund')
        if order.get('admin_graphql_api_id',refund) != refund:
            raise IntegrationError('Shopify refund identifiers disagree.')
        order_id = gid_number(order.get('order_id'), 'Order')
        rows = order.get('refund_line_items') or []
        if not isinstance(rows, list):
            raise IntegrationError('Invalid Shopify refund lines.')
        return order_id, [r['line_item'] for r in rows if isinstance(r,dict) and isinstance(r.get('line_item'),dict)], True
    order_id = gid_number(order.get('id'), 'Order')
    order_gid = gid(order_id,'Order')
    if order.get('admin_graphql_api_id',order_gid) != order_gid:
        raise IntegrationError('Shopify order identifiers disagree.')
    rows = order.get('line_items')
    if not isinstance(rows, list) or any(not isinstance(r,dict) for r in rows):
        raise IntegrationError('Invalid Shopify order lines.')
    terminal = bool(order.get('cancelled_at') or order.get('refunds')) or order.get('financial_status') in ('refunded','partially_refunded','voided')
    return order_id,rows,terminal


def accept(conn, config, headers, raw):
    expected = base64.b64encode(hmac.new(config['inbound_secret'].encode(),raw,hashlib.sha256).digest()).decode()
    signature = headers.get('X-Shopify-Hmac-Sha256','')
    if (not isinstance(signature,str) or not re.fullmatch(r'[A-Za-z0-9+/=]{44}',signature)
            or not hmac.compare_digest(signature,expected)):
        raise IntegrationError('Invalid Shopify webhook signature.',401)
    if headers.get('X-Shopify-Shop-Domain') != config['shop']:
        raise IntegrationError('This webhook belongs to a different Shopify store.',403)
    topic = headers.get('X-Shopify-Topic')
    if topic not in _TOPICS:
        raise IntegrationError('Unsupported Shopify webhook topic.')
    try:
        body = json.loads(raw)
    except (ValueError,UnicodeError,RecursionError):
        raise IntegrationError('Invalid Shopify webhook body.') from None
    order_id, rows, terminal = _routing(body,topic)
    if body.get('test') is True:
        return {'status':'test_order'}
    conn.execute('BEGIN IMMEDIATE')
    try:
        result = _queue(conn,config,topic,body,rows,order_id,terminal,hashlib.sha256(raw).hexdigest())
        conn.commit()
        return result
    except BaseException:
        conn.rollback()
        raise


def _queue(conn, config, topic, body, rows, order_id, terminal, digest):
    channel = config['id']
    if conn.execute('SELECT 1 FROM shopify_notifications WHERE channel=? AND digest=?',(channel,digest)).fetchone():
        return {'status':'already_received','order_id':order_id}
    prior = conn.execute('SELECT provider,phase FROM web_order_state WHERE channel=? AND order_id=?',
                         (channel,order_id)).fetchone()
    if prior and prior['provider'] != 'shopify':
        raise IntegrationError('This channel ID belongs to a different order source.',409)
    relevant = bool(prior)
    candidates = []
    quantity_rows = []
    for row in rows:
        sku = row.get('sku')
        if isinstance(sku,str) and sku.upper().startswith(('TK-','CC-')):
            relevant = True
        variant = row.get('variant_id')
        variant_number = gid_number(variant,'ProductVariant') if variant else None
        product,issue = web_product_orders.lookup(conn,channel,0,variant_number,sku)
        if product or issue:
            relevant = True
            if product and not issue and custody.valid_id(row.get('id')) and custody.valid_id(row.get('quantity')):
                quantity_rows.append((row,product))
            continue
        if not variant:
            continue
        binding = _binding_for_variant(conn,config,gid(variant,'ProductVariant'))
        if binding is None:
            continue
        relevant = True
        if (binding['active'] and sku == binding['card_id'] and type(row.get('quantity')) is int
                and row['quantity'] == 1 and custody.valid_id(row.get('id'))):
            candidates.append((binding['card_id'],row['id']))
    if not relevant:
        return {'status':'unmanaged','order_id':order_id}
    from shopify_channel import _scope
    _scope(conn,config,persist=True)
    if not prior:
        conn.execute("INSERT INTO web_order_state(channel,order_id,phase,provider) VALUES(?,?,'pending','shopify')",
                     (channel,order_id))
    conn.execute('INSERT INTO shopify_notifications VALUES(?,?,?,?)',(channel,digest,order_id,ledger._now()))
    # The signed body can reserve a bound copy until the canonical order is read. The
    # unsigned topic never establishes payment, cancellation, or permission to restock.
    paid = (not terminal and topic != 'refunds/create' and body.get('test') is False
            and body.get('financial_status') == 'paid')
    conn.execute("""INSERT INTO shopify_order_queue(channel,order_id,terminal_hint,paid_hint) VALUES(?,?,?,?)
        ON CONFLICT(channel,order_id) DO UPDATE SET pending=pending+1,next_at=0,
        terminal_hint=MAX(terminal_hint,excluded.terminal_hint),paid_hint=MAX(paid_hint,excluded.paid_hint)""",
        (channel,order_id,int(terminal),int(paid)))
    if paid and (not prior or prior['phase'] == 'pending'):
        key = f'order:shopify:{channel}:{order_id}'
        actor = _channel_actor(channel)
        at = ledger._now()
        if quantity_rows:
            allocation = web_product_orders.Allocation(conn,channel,order_id,'shopify',{sku for sku,_ in candidates})
            units,issues,claimable = {},{},set()
            for row,product in quantity_rows:
                ref = f"{order_id}/{row['id']}"
                # The signed notice establishes custody. Money comes only from the canonical order.
                allocation.expand(ref,row['sku'],product,'',row['quantity'],row['quantity'],units,issues,claimable)
            for ref,item in units.items():
                uid = item['card_id']
                if uid in claimable and ledger.get_card(conn,uid)['status']=='in_stock':
                    stock_holds.hold_copy(conn,actor,uid,key,at,'order.shopify_pending',
                        {'channel':channel,'order_id':order_id,'reference':ref,'product_sku':item['web_product']['sku']})
        for sku,line_id in candidates:
            copy = ledger.get_card(conn,sku)
            if copy['status'] == 'in_stock' and not copy.get('service_listing_review'):
                stock_holds.hold_copy(conn,actor,sku,key,at,'order.shopify_pending',
                    {'channel':channel,'order_id':order_id,'reference':f'{order_id}/{line_id}'})
    return {'status':'queued','order_id':order_id}


def _cents(bag):
    try:
        money = bag['shopMoney']
        raw = money['amount']
        if money['currencyCode'] != 'EUR' or not isinstance(raw,str) or len(raw)>32:
            raise ValueError
        value = Decimal(raw)
        if not value.is_finite() or not 0 <= value <= 100000000:
            raise ValueError
        cents = value * 100
        if cents != cents.to_integral_value():
            raise ValueError
        return int(cents)
    except (InvalidOperation, KeyError, TypeError, ValueError):
        raise IntegrationError('Check the Shopify order currency and allocated EUR amounts.',409) from None


def _line_amount(row):
    if not isinstance(row.get('taxLines'),list):
        raise IntegrationError('Shopify did not return this line’s tax allocations.',409)
    try:
        discounted = _cents(row['priceAfterAllDiscountsBeforeTaxesSet'])
        taxes = sum(_cents(t['priceSet']) for t in row['taxLines'])
    except (KeyError,TypeError):
        raise IntegrationError('Shopify returned incomplete line pricing.',409) from None
    amount = discounted + taxes
    if not 0 < amount <= 10000000000:
        raise IntegrationError('Review the discounted Shopify sale amount.',409)
    return amount


def _paid_postage(order):
    """Read only complete shipping lines in the buyer's currency. Missing evidence stays unknown."""
    shipping = order.get('shippingLines')
    if (not isinstance(shipping,dict) or not isinstance(shipping.get('pageInfo'),dict) or
            shipping['pageInfo'].get('hasNextPage') is not False
            or not isinstance(shipping.get('nodes'),list)):
        return None
    total = Decimal(0)
    currency = None
    try:
        for line in shipping['nodes']:
            if type(line['isRemoved']) is not bool:
                return None
            if line['isRemoved']:
                continue
            components = [line['currentDiscountedPriceSet']]
            if not order['taxesIncluded']:
                if not isinstance(line.get('taxLines'),list):
                    return None
                components.extend(t['priceSet'] for t in line['taxLines'])
            for bag in components:
                money = bag['presentmentMoney']
                code, amount = money['currencyCode'],money['amount']
                if (not isinstance(code,str) or not re.fullmatch('[A-Z]{3}',code) or
                        not isinstance(amount,str) or not re.fullmatch(r'[0-9]{1,9}(?:\.[0-9]{1,8})?',amount)
                        or (currency is not None and currency!=code)):
                    return None
                currency = code
                total += Decimal(amount)
    except (AttributeError,TypeError,KeyError):
        return None
    if currency is None:
        return None
    result = {'source':'Shopify', 'charged_money':{'amount':format(total,'f'), 'currency':currency}}
    if currency=='EUR' and total*100==(total*100).to_integral_value():
        result['charged_cents'] = int(total*100)
    return result


def _snapshot(order):
    try:
        order_id = gid_number(order['id'],'Order')
        updated = datetime.datetime.fromisoformat(order['updatedAt'].replace('Z','+00:00'))
        if updated.utcoffset() is None or not isinstance(order['displayFinancialStatus'],str):
            raise ValueError
        if type(order['taxesIncluded']) is not bool or type(order['test']) is not bool or not isinstance(order['refunds'],list):
            raise ValueError
        cancelled = order['cancelledAt'] is not None
        closed = cancelled or bool(order['refunds']) or order['displayFinancialStatus'] in ('REFUNDED','PARTIALLY_REFUNDED','VOIDED')
        return {'delivery':_paid_postage(order),'id':order_id,'status':order['displayFinancialStatus'],'paid':order['displayFinancialStatus']=='PAID',
                'reserve_unpaid':order['displayFinancialStatus'] in ('AUTHORIZED','PARTIALLY_PAID'),
                'closed':closed,'shipping_state':order.get('displayFulfillmentStatus'),
                'modified':updated.astimezone(datetime.timezone.utc).isoformat(timespec='microseconds')}
    except (ValueError,KeyError,TypeError,AttributeError,OverflowError):
        raise IntegrationError('Shopify returned incomplete order status or dates.',502) from None


def _book(conn, config, order, reviewer=None, *, terminal_hint=False, paid_hint=False):
    summary = _snapshot(order)
    if order['test']:
        if paid_hint:
            raise IntegrationError('The signed live payment conflicts with a Shopify test order. Review its source.',409)
        return {'status':'test_order'}
    if terminal_hint and not summary['closed']:
        raise IntegrationError('Waiting for the refund or cancellation to appear in Shopify order history.',503)
    if paid_hint and not summary['paid'] and not summary['closed']:
        raise IntegrationError('Waiting for the signed payment to appear in Shopify order history.',503)
    managed, issues, claimable, seen, used = {}, {}, set(), set(), set()
    unmanaged = 0
    allocation = None
    for row in order['lines']:
        if not isinstance(row,dict):
            raise IntegrationError('Invalid Shopify order line.',502)
        line_id = gid_number(row.get('id'),'LineItem')
        if line_id in seen:
            raise IntegrationError('Shopify returned a repeated order line.',502)
        seen.add(line_id)
        ref = f"{summary['id']}/{line_id}"
        variant = row.get('variant') or {}
        if not isinstance(variant,dict):
            raise IntegrationError('Shopify returned an invalid variant.',502)
        binding = _binding_for_variant(conn,config,variant.get('id'))
        sku = row.get('sku') or ''
        variant_number = gid_number(variant['id'],'ProductVariant') if variant.get('id') else None
        product,issue = web_product_orders.lookup(conn,config['id'],0,variant_number,sku)
        if product or issue:
            if allocation is None:
                exact_ids={r['sku'].strip().upper() for r in order['lines'] if isinstance(r,dict)
                           and isinstance(r.get('sku'),str) and r['sku'].upper().startswith(('TK-','CC-'))}
                allocation=web_product_orders.Allocation(conn,config['id'],summary['id'],'shopify',exact_ids)
            if binding:
                issue = 'This variant also identifies an individual copy. Review its listing.'
            elif row.get('duties') != []:
                issue = 'Review the duties on this Shopify line before posting.'
            elif type(row.get('currentQuantity')) is not int or row.get('quantity')!=row['currentQuantity']:
                issue = 'Review the changed Shopify line quantity before posting.'
            amount = None
            try:
                amount = _line_amount(row)
            except IntegrationError as exc:
                issue = str(exc)
            allocation.expand(ref,sku,product,issue,row.get('quantity'),amount,managed,issues,claimable)
            continue
        if binding is None and (not isinstance(sku,str) or not sku.upper().startswith(('TK-','CC-'))):
            unmanaged += 1
            continue
        card_id = binding['card_id'] if binding else sku[:200]
        item = managed[ref] = {'reference':ref,'card_id':card_id}
        if not binding or not binding['active']:
            issues[ref] = 'This Shopify order line has no active physical-copy binding.'
        else:
            inventory_item = variant.get('inventoryItem')
            if (sku != card_id or not isinstance(inventory_item,dict)
                    or inventory_item.get('id') != binding['inventory_item_id']):
                issues[ref] = 'The Shopify order line differs from its physical-copy binding.'
            else:
                claimable.add(card_id)
                if card_id in used or any(type(row.get(k)) is not int or row[k] != 1 for k in ('quantity','currentQuantity')):
                    issues[ref] = 'A bound physical copy must appear once with a quantity of one.'
                elif row.get('duties') != []:
                    issues[ref] = 'Review the duties on this Shopify line before posting.'
        used.add(card_id)
        try:
            item['amount_cents'] = _line_amount(row)
        except IntegrationError as exc:
            issues.setdefault(ref,str(exc))
    return custody.book(conn,'shopify',config['id'],summary,managed,issues,unmanaged,reviewer,claimable=claimable)


def _claim(conn, channel):
    now = time.time()
    conn.execute('BEGIN IMMEDIATE')
    try:
        row = conn.execute("""SELECT * FROM shopify_order_queue WHERE channel=? AND pending>applied
            AND next_at<=? AND lease_until<=? ORDER BY next_at,order_id LIMIT 1""",(channel,now,now)).fetchone()
        if row is None:
            conn.commit()
            return None
        token = uuid.uuid4().hex
        conn.execute('UPDATE shopify_order_queue SET token=?,lease_until=? WHERE channel=? AND order_id=?',
                     (token,now+180,channel,row['order_id']))
        conn.commit()
        return dict(row),token
    except BaseException:
        conn.rollback()
        raise


def process_one(conn, config):
    channel = config['id']
    claim = _claim(conn,channel)
    if not claim:
        return None
    job, token = claim
    ids = (channel,job['order_id'],token)
    try:
        from shopify_channel import _scope
        _scope(conn,config)
        order = Client(config).order(job['order_id'])
        conn.execute('BEGIN IMMEDIATE')
        current = conn.execute('SELECT pending FROM shopify_order_queue WHERE channel=? AND order_id=? AND token=?',ids).fetchone()
        if not current or current['pending'] != job['pending']:
            conn.execute('UPDATE shopify_order_queue SET token=NULL, lease_until=0 WHERE channel=? AND order_id=? AND token=?',ids)
            conn.commit()
            return {'status':'superseded'}
        result = _book(conn,config,order,terminal_hint=bool(job['terminal_hint']),paid_hint=bool(job['paid_hint']))
        conn.execute("""UPDATE shopify_order_queue SET applied=?,paid_hint=0,token=NULL,lease_until=0,failures=0,
            error=NULL,last_success=? WHERE channel=? AND order_id=? AND token=?""",
            (job['pending'],ledger._now(),*ids))
        conn.commit()
        return result
    except (IntegrationError,ledger.LedgerError) as exc:
        conn.rollback()
        delay = min(3600, 15 * 2**min(job['failures'],8))
        conn.execute("""UPDATE shopify_order_queue SET token=NULL,lease_until=0,failures=failures+1,
            error=?,next_at=? WHERE channel=? AND order_id=? AND token=?""",
            (str(exc),time.time()+delay,*ids))
        return {'status':'retry','error':str(exc)}
    except BaseException:
        conn.rollback()
        raise


def recover(conn, config, order_id, actor, key, digest, *, expected_card_id=None):
    from shopify_channel import _complete, _pending, _request_row, _scope
    ids = (config['id'],order_id)
    before = conn.execute('SELECT pending FROM shopify_order_queue WHERE channel=? AND order_id=?', ids).fetchone()
    order = Client(config).order(order_id)
    conn.execute('BEGIN IMMEDIATE')
    try:
        prior = _request_row(conn,actor,key,digest)
        if prior and prior['result']:
            conn.commit()
            return json.loads(prior['result'])
        _scope(conn,config,persist=True)
        from channel_stock import require_candidate_copy
        require_candidate_copy(conn,config,config['id'],order,expected_card_id)
        job = conn.execute('SELECT * FROM shopify_order_queue WHERE channel=? AND order_id=?',ids).fetchone()
        if (job['pending'] if job else 0) != (before['pending'] if before else 0):
            raise IntegrationError('A new Shopify notification arrived. Read the current order again.',409)
        _pending(conn,actor,key,digest,{'channel':config['id'],'order_id':order_id})
        result = _book(conn,config,order,actor,terminal_hint=bool(job and job['terminal_hint']),
                       paid_hint=bool(job and job['paid_hint']))
        if job:
            conn.execute("""UPDATE shopify_order_queue SET applied=pending,paid_hint=0,token=NULL,lease_until=0,
                failures=0,error=NULL,last_success=? WHERE channel=? AND order_id=?""",
                (ledger._now(),*ids))
        _complete(conn,actor,key,result)
        conn.commit()
        return result
    except BaseException:
        conn.rollback()
        raise
