"""Share integration worker time among channels while giving inbound orders first turn."""
import time

import cardmarket_seller


def _rounds(channels, operation, maximum, stop, seconds=8):
    remaining = list(channels)
    spent = {channel: 0.0 for channel in remaining}
    for _ in range(maximum):
        if not remaining:
            return
        next_round = []
        for channel in remaining:
            if stop and stop.is_set():
                return
            start = time.monotonic()
            more = operation(channel)
            spent[channel] += time.monotonic() - start
            if more and spent[channel] < seconds:
                next_round.append(channel)
        remaining = next_round


def run_channels(conn, configs, outcome, stop):
    import channel_stock
    import integrations
    import shopify_orders

    active = {}
    for channel, config in configs.items():
        try:
            channel_stock.check_scope(conn,channel,config)
        except integrations.IntegrationError as exc:
            outcome['channels'][channel] = {'error':str(exc)}
            continue
        active[channel] = config
        outcome['channels'][channel] = {'sent':0,'failed':0}

    shopify = [channel for channel,config in active.items() if config.get('type') == 'shopify']
    if shopify:
        outcome['orders'] = {channel:[] for channel in shopify}
    seller_client=cardmarket_seller.worker_client()

    def receive(channel):
        if channel == 'cardmarket':
            cardmarket_seller.tick(conn,seller_client,phase='orders')
            return False
        if channel == 'cardmarket:reservations':
            cardmarket_seller.tick(conn,seller_client,phase='reservations')
            return False
        result = shopify_orders.process_one(conn,active[channel])
        if result is None:
            return False
        outcome['orders'][channel].append(result)
        return True

    _rounds(['cardmarket', *shopify, 'cardmarket:reservations'],receive,5,stop)

    cardmarket_attempts = 0
    def publish(channel):
        nonlocal cardmarket_attempts
        if channel == 'cardmarket':
            attempted = cardmarket_seller.tick(conn,seller_client,phase='inventory',maximum=1)
            cardmarket_attempts += 1
            return bool(attempted) and cardmarket_attempts < 6
        totals = outcome['channels'][channel]
        try:
            result = integrations._dispatch(conn,channel,active[channel],maximum=1,stop=stop)
        except integrations.IntegrationError as exc:
            # The storefront configuration may have been claimed by a different register during this pass.
            totals['error'] = str(exc)
            return False
        totals['sent'] += result['sent']
        totals['failed'] += result['failed']
        return bool(result['sent'] or result['failed']) and totals['failed'] < 3

    _rounds([*active,'cardmarket'],publish,50,stop)
