"""Book a fresh, individually corroborated order when its configured native store lost the webhook."""
from datetime import datetime, timedelta, timezone

import channel_stock
import integrations
import ledger
import shopify_api
import shopify_orders
import woocommerce_orders


_WOO_FIELDS = 'id,status,currency,date_created_gmt,date_modified_gmt,date_paid_gmt,payment_method,line_items,refunds'


def _untouched(db, channel, order_id):
    state = db.execute('SELECT phase FROM web_order_state WHERE channel=? AND order_id=?',
                       (channel,order_id)).fetchone()
    if state and state['phase'] != 'pending':
        return False
    if db.execute("""SELECT 1 FROM shopify_order_queue WHERE channel=? AND order_id=? AND pending>applied""",
                  (channel,order_id)).fetchone():
        # A signed notification may already report a cancellation that the
        # canonical API has yet to show. Leave its verification lease intact.
        return False
    # A legacy partial order or an operator-entered settlement needs human review.
    prefix = str(order_id)
    if db.execute("""SELECT 1 FROM order_conflicts WHERE lower(channel)=? AND reference>=? AND reference<? LIMIT 1""",
                  (channel,prefix+'/',prefix+'0')).fetchone():
        return False
    return db.execute('SELECT 1 FROM sale_refs WHERE channel=? AND reference>=? AND reference<? LIMIT 1',
                      (channel,prefix+'/',prefix+'0')).fetchone() is None


def _fetch(config, candidate):
    order_id = candidate['order_id']
    if config['type'] == 'woocommerce':
        order = integrations._wc_request(config,f'orders/{order_id}?_fields={_WOO_FIELDS}')
        if not isinstance(order,dict) or order.get('id') != order_id:
            raise integrations.IntegrationError('WooCommerce returned a different candidate order.',502)
        normalized = woocommerce_orders.normalize(order)
        summary = normalized[0]
        created = woocommerce_orders._timestamp(order,'date_created_gmt')
        if summary['paid'] and not woocommerce_orders._timestamp(order,'date_paid_gmt'):
            return None
    else:
        order = shopify_api.Client(config).order(order_id)
        if order.get('test') is not False:
            return None
        normalized = None
        summary = shopify_orders._snapshot(order)
        created = order.get('createdAt')
    if summary['closed'] or not (summary['paid'] or summary.get('reserve_unpaid')):
        return None
    if not created or not summary['modified']:
        return None
    started, updated = integrations._date(created),integrations._date(summary['modified'])
    if (started != integrations._date(candidate['created_at']) or updated != integrations._date(candidate['updated_at'])
            or started > updated or updated > datetime.now(timezone.utc)+timedelta(minutes=5)):
        return None
    return order,normalized


def recover_unique(db, config, channel, sku, last_available, found, product_id, shopify_target):
    """A read-only search is insufficient. Verify the entire current order before any movement."""
    if config.get('auto_recover_orders') is not True or found['truncated'] or len(found['orders']) != 1:
        return None
    candidate = found['orders'][0]
    order_id = candidate['order_id']
    if integrations._date(candidate['created_at']) <= integrations._date(last_available):
        return None
    if not _untouched(db,channel,order_id):
        return None
    fetched = _fetch(config,candidate)
    if not fetched:
        return None
    order, normalized = fetched
    with db:
        db.execute('BEGIN IMMEDIATE')
        channel_stock.check_scope(db,channel,config)
        if not _untouched(db,channel,order_id):
            return None
        if config['type']=='woocommerce':
            if product_id is None or channel_stock.known_product(db,channel,sku) != product_id:
                return None
        else:
            import shopify_channel
            active = shopify_channel._active(db,config,sku)
            if not active or shopify_channel._mapping(active) != shopify_target:
                return None
        channel_stock.require_candidate_copy(db,config,channel,order,sku)
        # Source verification is still meaningful if a till sale happened while
        # the request was in flight. The normal reducer then records a stock conflict.
        if normalized is None:
            result = shopify_orders._book(db,config,order)
        else:
            result = woocommerce_orders.book(db,channel,order,normalized)
        disposition = None
        if result.get('conflicts'):
            disposition = 'order_review'
        elif result.get('recorded'):
            disposition = 'order_recorded'
        elif result.get('status')=='awaiting_payment':
            disposition = 'order_reserved'
        if disposition:
            ledger.append_admin_event(db,integrations._channel_actor(channel),'channel.order_discovered',{
                'channel':channel,'provider':config['type'],'card_id':sku,'order_id':order_id,
                'last_available_at':last_available,'current_order_updated_at':candidate['updated_at'],
                'disposition':disposition,'recorded':result.get('recorded',0),'conflicts':result.get('conflicts',0)})
        return disposition
