"""Atomic stock movements and review holds for authenticated multi-line web orders."""
import json
import re

import ledger
import stock_holds
from integrations import IntegrationError, _channel_actor, _digest, _json, _write_order_conflict


def init_db(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS web_order_state (
            channel TEXT NOT NULL, order_id INTEGER NOT NULL, phase TEXT NOT NULL,
            modified TEXT, review_digest TEXT, review_event INTEGER REFERENCES events(id),
            provider TEXT NOT NULL, PRIMARY KEY(channel,order_id)
        );
        CREATE TABLE IF NOT EXISTS web_conflict_context (
            fingerprint TEXT PRIMARY KEY REFERENCES order_conflicts(fingerprint),
            event_id INTEGER NOT NULL REFERENCES events(id)
        );
    """)
    import web_product_orders
    web_product_orders.init_db(conn)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        # Early local Woo registers used source-specific table names.
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='woo_order_state' AND type='table'").fetchone():
            conn.execute("""INSERT OR IGNORE INTO web_order_state
                SELECT channel,order_id,phase,modified,review_digest,review_event,'woo' FROM woo_order_state""")
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='woo_conflict_context' AND type='table'").fetchone():
            conn.execute("""INSERT OR IGNORE INTO web_conflict_context(fingerprint,event_id)
                SELECT fingerprint,event_id FROM woo_conflict_context""")
        columns = {r[1] for r in conn.execute('PRAGMA table_info(web_conflict_context)')}
        if 'base_fingerprint' not in columns:
            conn.execute('ALTER TABLE web_conflict_context ADD COLUMN base_fingerprint TEXT')
        if 'first_event' not in columns:
            conn.execute('ALTER TABLE web_conflict_context ADD COLUMN first_event INTEGER REFERENCES events(id)')
        conn.execute("""UPDATE web_conflict_context SET base_fingerprint=fingerprint,first_event=event_id
            WHERE base_fingerprint IS NULL OR first_event IS NULL""")
        conn.execute("""CREATE INDEX IF NOT EXISTS web_review_line_history
            ON web_conflict_context(base_fingerprint,event_id DESC)""")


def valid_id(value):
    return type(value) is int and 0 < value <= 2**63 - 1


def _posted(conn, channel, order_id, actor_id):
    # sale_refs indexes (channel,reference). This also finds sales recorded by the
    # old per-line webhook before any Woo order state existed.
    prefix = str(order_id) + '/'
    rows = conn.execute("""SELECT r.reference,r.card_id,e.data FROM sale_refs r
        JOIN events e ON e.card_id=r.card_id AND e.kind='sell'
        WHERE r.channel=? AND r.reference>=? AND r.reference<? AND e.actor_id=? AND e.actor_role='system'""",
        (channel,prefix,str(order_id)+'0',actor_id))
    posted = {}
    for ref, sku, raw in rows:
        data = json.loads(raw)
        if (data['channel'].casefold() == channel and data['reference'] == ref and
                re.fullmatch(r'[1-9][0-9]*(?:#[1-9][0-9]*)?',ref[len(prefix):])):
            posted[ref] = {'reference':ref,'card_id':sku,'amount_cents':data['amount_cents']}
            if 'web_product' in data:
                posted[ref]['web_product'] = data['web_product']
    return posted


def _review(conn, provider, channel, order, lines, posted, issues, previous):
    # Replayed notifications share one order snapshot and one exception per reason.
    context = dict(posted)
    context.update(lines)
    affected = [context[k] for k in sorted(context)]
    for ref, item in sorted(posted.items()):
        if ref in lines and lines[ref] != item:
            affected.append(dict(item, previously_posted=True))
    details = {'provider':provider,'channel':channel,'order_id':order['id'],'status':order['status'],
               'managed_lines':affected,'issues':issues}
    digest = _digest(_json(details))
    if previous and previous['review_digest'] == digest:
        return digest, previous['review_event']
    event = ledger.append_admin_event(conn,_channel_actor(channel),provider + '_order_review',details)
    for ref, message in issues.items():
        _write_order_conflict(conn,channel,context[ref],message,review_event=event)
    return digest,event


def _hold_key(provider, channel, order_id):
    return f'order:{provider}:{channel}:{order_id}'


def list_holds(conn, provider):
    rows = conn.execute("""SELECT hold_key,id,name FROM cards
        WHERE hold_key GLOB ? AND status='held' ORDER BY hold_key,id""",(f'order:{provider}:*',))
    groups = {}
    for key, card_id, name in rows:
        _, _, channel, order_id = key.split(':')
        group = groups.setdefault(key,{'channel':channel,'order_id':int(order_id),'cards':[]})
        group['cards'].append({'card_id':card_id,'name':name})
    return list(groups.values())


def release_holds(conn, actor, payload, at, provider):
    """A manager explicitly restores all remaining copies held by this exact order."""
    if actor.get('role') not in ('owner','manager'):
        raise ledger.LedgerError('Manager access is required.',403)
    channel = ledger._text(payload,'channel',required=True,limit=40)
    order_id = payload.get('order_id')
    reason = ledger._text(payload,'reason',required=True,limit=600)
    expected = payload.get('card_ids')
    if (not valid_id(order_id) or not isinstance(expected,list) or not expected
            or not all(isinstance(k,str) and re.fullmatch(ledger.SKU_PATTERN,k) for k in expected)):
        raise ledger.LedgerError('Select the web order and its held copies.')
    key = _hold_key(provider,channel,order_id)
    actual = [r[0] for r in conn.execute("SELECT id FROM cards WHERE status='held' AND hold_key=? ORDER BY id",(key,))]
    if actual != sorted(expected):
        raise ledger.LedgerError('The order holds changed. Refresh and review the copies again.',409)
    details = {'provider':provider,'channel':channel,'order_id':order_id,'reason':reason}
    events = [stock_holds.release_copy(conn,actor,card_id,key,at,'order.'+provider+'_release',details)['event_id']
              for card_id in actual]
    conn.execute("""UPDATE web_order_state SET phase='released'
        WHERE channel=? AND order_id=? AND provider=? AND phase IN ('review','pending')""",(channel,order_id,provider))
    return {'released':actual,'event_ids':events}


def _hold_available(conn, provider, channel, actor, order_id, lines, posted, claimable):
    key = _hold_key(provider,channel,order_id)
    posted_ids = {line['card_id'] for line in posted.values()}
    at = ledger._now()
    for line in lines.values():
        sku = line['card_id']
        if sku in posted_ids or (claimable is not None and sku not in claimable):
            continue
        available = conn.execute("SELECT 1 FROM cards WHERE id=? AND status='in_stock' AND service_listing_review IS NULL",
                                 (sku,)).fetchone()
        if available:
            stock_holds.hold_copy(conn,actor,sku,key,at,'order.'+provider+'_hold',
                                  dict(line,channel=channel,order_id=order_id))


def _post(conn, provider, channel, actor, order_id, lines, posted, issues):
    key = _hold_key(provider,channel,order_id)
    conn.execute('SAVEPOINT order_lines')
    for ref, item in lines.items():
        if ref in posted or ref in issues:
            continue
        try:
            ownership = conn.execute("SELECT hold_key FROM cards WHERE id=?",(item['card_id'],)).fetchone()
            held = {'held_for':key} if ownership and ownership[0] == key else {}
            request_key = 'cm-order:'+ref if provider == 'cardmarket' else 'order:'+_digest(channel+'\0'+ref)
            ledger.run_in_transaction(conn,actor,'sell',dict(item,channel=channel),request_key,**held)
        except ledger.LedgerError as exc:
            issues[ref] = str(exc)
    if issues:
        conn.execute('ROLLBACK TO order_lines')
    conn.execute('RELEASE order_lines')


def book(conn, provider, channel, order, lines, issues, unmanaged, reviewer=None, *, claimable=None, source_actor=None):
    """Apply a normalized snapshot inside the caller's transaction; persist copy state and exceptions together."""
    if not conn.in_transaction or provider not in ('woo','shopify','cardmarket'):
        raise ValueError('An order transaction and supported provider are required.')
    order_id = order['id']
    actor = source_actor or _channel_actor(channel)
    previous = conn.execute('SELECT * FROM web_order_state WHERE channel=? AND order_id=?',
                            (channel,order_id)).fetchone()
    if previous and previous['provider'] != provider:
        raise IntegrationError('This channel ID belongs to another order source.',409)
    modified = order['modified']
    if previous and modified and previous['modified'] and modified < previous['modified']:
        return {'status':'older_delivery'}
    import fulfillment
    fulfillment.observe_web_order(conn, provider, channel, order, lines, unmanaged,actor=actor)
    prior_phase = previous['phase'] if previous else None
    previous_modified = previous['modified'] if previous else None
    modified = modified or previous_modified
    posted = _posted(conn,channel,order_id,actor['id'])
    # A changed order can drop an earlier reserved line. Keep the removed
    # copy visible to reconciliation and prevent posting the remaining basket.
    held = conn.execute("SELECT id FROM cards WHERE hold_key=? AND status='held'",
                        (_hold_key(provider,channel,order_id),))
    expected = {item['card_id'] for item in lines.values()}
    for row in held:
        if row['id'] not in expected:
            ref = f"{order_id}/held/{row['id']}"
            lines[ref] = {'reference':ref,'card_id':row['id']}
            issues[ref] = 'The current order omits a previously held copy. Reconcile and release its order holds.'
    closed = order['closed']
    if closed or prior_phase == 'closed':
        phase = 'closed'
        if closed:
            message = order.get('closure_reason') or 'Refund or cancellation requires settlement and physical stock review.'
        else:
            message = 'This order previously required settlement and physical stock review. Check its source history.'
        issues = {ref:message for ref in set(lines) | set(posted)}
    elif not order['paid']:
        # Retain terminal state and the last seen modification time across stale deliveries.
        phase = prior_phase or 'pending'
        if order.get('reserve_unpaid') and phase in ('pending','review'):
            key = _hold_key(provider,channel,order_id)
            for ref, line in lines.items():
                if ref in posted or ref in issues:
                    continue
                copy = conn.execute('SELECT status,hold_key,service_listing_review FROM cards WHERE id=?',(line['card_id'],)).fetchone()
                if not copy or copy['service_listing_review'] or (copy['status'] != 'in_stock' and copy['hold_key'] != key):
                    issues[ref] = 'This copy is unavailable for the order awaiting payment. Check its physical custody.'
            _hold_available(conn,provider,channel,actor,order_id,lines,posted,claimable)
            if issues:
                digest,event = _review(conn,provider,channel,order,lines,posted,issues,previous)
                conn.execute("""INSERT INTO web_order_state VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(channel,order_id) DO UPDATE SET phase='review',modified=excluded.modified,
                    review_digest=excluded.review_digest,review_event=excluded.review_event""",
                    (channel,order_id,'review',modified,digest,event,provider))
                return {'status':'needs_review','recorded':len(posted),'conflicts':len(issues),'unmanaged':unmanaged}
        conn.execute("""INSERT INTO web_order_state(channel,order_id,phase,modified,provider) VALUES(?,?,?,?,?)
            ON CONFLICT(channel,order_id) DO UPDATE SET modified=excluded.modified""",
            (channel,order_id,phase,modified,provider))
        return {'status':'awaiting_payment'}
    else:
        for ref, old in posted.items():
            if ref not in lines or lines[ref] != old:
                issues[ref] = 'A posted order line was removed or its copy or amount changed. Review the original sale.'
        extra = lines.keys() - posted.keys()
        if prior_phase == 'posted' and extra and not reviewer:
            issues.update({ref:'The shop added lines to a posted order. Recover the current order after checking the change.' for ref in extra})
        if prior_phase in ('released','review') and not reviewer and (not issues or prior_phase == 'released'):
            if prior_phase == 'review':
                _hold_available(conn,provider,channel,actor,order_id,lines,posted,claimable)
            prior_review = conn.execute('SELECT data FROM events WHERE id=?',(previous['review_event'],)).fetchone()
            reasons = {ref:message for ref,message in (json.loads(prior_review[0])['issues'] if prior_review else {}).items()
                       if ref in lines or ref in posted}
            reasons.update(issues)
            if not reasons and lines:
                reasons = {ref:'Recover the current order before booking its copies.' for ref in lines}
            digest,event = previous['review_digest'],previous['review_event']
            if reasons:
                digest,event = _review(conn,provider,channel,order,lines,posted,reasons,previous)
            conn.execute('UPDATE web_order_state SET modified=?,review_digest=?,review_event=? WHERE channel=? AND order_id=?',
                         (modified,digest,event,channel,order_id))
            return {'status':'needs_review','recorded':len(posted),
                    'conflicts':len(reasons),'unmanaged':unmanaged}
        _post(conn,provider,channel,actor,order_id,lines,posted,issues)
        phase = 'review' if issues else 'posted'

    digest = event = None
    if issues:
        digest,event = _review(conn,provider,channel,order,lines,posted,issues,previous)
        if phase == 'review' or (closed and order.get('hold_on_closure') and prior_phase not in ('closed','released')):
            _hold_available(conn,provider,channel,actor,order_id,lines,posted,claimable)
    conn.execute("""INSERT INTO web_order_state VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(channel,order_id) DO UPDATE SET phase=excluded.phase,modified=excluded.modified,
        review_digest=excluded.review_digest,review_event=excluded.review_event""",
        (channel,order_id,phase,modified,digest,event,provider))
    if reviewer and phase == 'posted' and (prior_phase != 'posted' or lines.keys() - posted.keys()):
        ledger.append_admin_event(conn,reviewer,provider+'_order_recovered',
                                  {'channel':channel,'order_id':order_id,'managed_lines':list(lines.values())})
    return {'recorded':len(posted) if issues or closed else len(lines),'conflicts':len(issues),'unmanaged':unmanaged}


