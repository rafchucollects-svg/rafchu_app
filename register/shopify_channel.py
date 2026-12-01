"""Stock-only Shopify integration for individually approved copy, variant, item and location bindings."""
import hashlib
import json
import sqlite3
import time
import uuid

import ledger
import channel_service_review
import shopify_orders
from integrations import DepletedListing, IntegrationError, _channel_config, _json
from shopify_api import Client, gid, gid_number
import web_order_custody as custody


def init_db(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS shopify_shops(channel TEXT PRIMARY KEY,shop TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS shopify_account_history ON shopify_shops(shop);
        CREATE TABLE IF NOT EXISTS shopify_bindings(
            channel TEXT NOT NULL REFERENCES shopify_shops(channel),shop TEXT NOT NULL,
            card_id TEXT NOT NULL REFERENCES cards(id),variant_id TEXT NOT NULL,
            inventory_item_id TEXT NOT NULL,location_id TEXT NOT NULL,
            active INTEGER NOT NULL CHECK(active IN (0,1)),PRIMARY KEY(shop,variant_id),
            UNIQUE(shop,inventory_item_id));
        CREATE UNIQUE INDEX IF NOT EXISTS shopify_copy_listing
            ON shopify_bindings(channel,card_id) WHERE active=1;
        CREATE TABLE IF NOT EXISTS shopify_requests(
            actor_id TEXT NOT NULL,request_key TEXT NOT NULL,digest TEXT NOT NULL,
            context TEXT NOT NULL,result TEXT,PRIMARY KEY(actor_id,request_key));
    """)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        fields={row[1] for row in conn.execute('PRAGMA table_info(shopify_bindings)')}
        for field in ('binding_event','withdrawal_revision','restore_event'):
            if field not in fields:
                conn.execute(f'ALTER TABLE shopify_bindings ADD COLUMN {field} INTEGER NOT NULL DEFAULT 0')
        conn.execute("""CREATE INDEX IF NOT EXISTS shopify_pending_restorations
            ON shopify_requests(json_extract(context,'$.channel'),json_extract(context,'$.card_id'),
                               json_extract(context,'$.requested_at')) WHERE result IS NULL""")
        conn.execute('CREATE INDEX IF NOT EXISTS shopify_copy_history ON shopify_bindings(channel,shop,card_id)')
    shopify_orders.init_db(conn)


def _config(channel):
    if not isinstance(channel,str):
        raise IntegrationError('Choose a configured Shopify channel.')
    config = _channel_config().get(channel)
    if not config or config.get('type') != 'shopify':
        raise IntegrationError('Unknown Shopify channel.',404)
    return config


def _scope(conn, config, persist=False):
    import channel_stock
    channel_stock.check_scope(conn,config['id'],config)
    if persist:
        conn.execute('INSERT OR IGNORE INTO shopify_shops VALUES(?,?)',(config['id'],config['shop']))
    prior = conn.execute('SELECT shop FROM shopify_shops WHERE channel=?',(config['id'],)).fetchone()
    if prior and prior['shop'] != config['shop']:
        raise IntegrationError('This channel ID belongs to a different Shopify shop. Restore its original configuration.',409)


def webhook(conn, channel, headers, raw):
    config = _config(channel)
    _scope(conn,config)
    return shopify_orders.accept(conn,config,headers,raw)


def _active(conn, config, card_id):
    return conn.execute("""SELECT * FROM shopify_bindings
        WHERE channel=? AND shop=? AND card_id=? AND active=1""",(config['id'],config['shop'],card_id)).fetchone()


def _mapping(row):
    return {k:row[k] for k in ('channel','shop','card_id','variant_id','inventory_item_id','location_id')}


def _inspect(client, mapping):
    remote = client.variant(mapping['variant_id'],mapping['location_id'])
    if remote['sku'] != mapping['card_id'] or remote['inventory_item_id'] != mapping['inventory_item_id']:
        raise IntegrationError('The Shopify SKU or inventory item changed. Review the physical-copy binding.',409)
    return remote


def _version(conn, config, card):
    revision = conn.execute("""SELECT MAX(MAX(binding_event,restore_event)) FROM shopify_bindings
        WHERE channel=? AND shop=? AND card_id=?""",(config['id'],config['shop'],card['id'])).fetchone()[0]
    return f"{card['updated_at']}@{revision}" if revision else card['updated_at']


def _unfinished_restore(conn, config, card, binding):
    if not binding:
        return None
    attempts = conn.execute("""SELECT actor_id,request_key,context FROM shopify_requests WHERE result IS NULL
        AND json_extract(context,'$.channel')=? AND json_extract(context,'$.card_id')=?
        AND json_extract(context,'$.requested_at')>? ORDER BY json_extract(context,'$.requested_at') DESC""",
        (config['id'],card['id'],time.time()-23*3600))
    for attempt in attempts:
        context=json.loads(attempt['context'])
        if (context.get('stock_timestamp',context['expected_version'])==card['updated_at'] and
                context.get('intent_event',binding['restore_event'])==binding['restore_event'] and
                _mapping(context)==_mapping(binding)):
            return attempt
    return None


def preview(conn, config, payload, client, *, actor=None):
    card = ledger.get_card(conn,payload.get('card_id'))
    existing = _active(conn,config,card['id'])
    local = {'card_id':card['id'],'name':card['name'],'status':card['status'],'version':_version(conn,config,card),
             'location':card['location'],'product_sku':card.get('product_sku'),'quantity':int(channel_service_review.available(card))}
    if existing:
        mapping = _mapping(existing)
        if (payload.get('variant_id') and gid(payload['variant_id'],'ProductVariant') != mapping['variant_id']
                or payload.get('location_id') and gid(payload['location_id'],'Location') != mapping['location_id']):
            raise IntegrationError('Review the existing Shopify binding before changing its target.',409)
        remote = _inspect(client,mapping)
    elif not payload.get('variant_id') and not payload.get('location_id'):
        return dict(local=local,binding=None,remote=None)
    else:
        remote = client.variant(payload.get('variant_id'),payload.get('location_id'))
        if remote['sku'] != card['id']:
            raise IntegrationError('The Shopify variant SKU must exactly match this physical copy’s inventory ID.',409)
        mapping = {'channel':config['id'],'shop':config['shop'],'card_id':card['id'],
                   **{k:remote[k] for k in ('variant_id','location_id','inventory_item_id')}}
    clear = all(remote[k] == 0 for k in ('available','on_hand','committed'))
    unfinished = _unfinished_restore(conn,config,card,existing)
    retry = unfinished['request_key'] if unfinished and actor and unfinished['actor_id']==actor['id'] else None
    return {'local':local,'binding':_mapping(existing) if existing else None,'target':mapping,'remote':remote,
            'can_bind':not existing and (not local['quantity'] or remote['available']==1 or clear),
            'can_restore':bool(existing and local['quantity']==1 and clear and not unfinished),
            'can_unbind':bool(existing and clear and not unfinished),
            'pending_restore':bool(unfinished),'restore_retry_key':retry}


def _request_row(conn, actor, key, digest):
    row = conn.execute('SELECT * FROM shopify_requests WHERE actor_id=? AND request_key=?',(actor['id'],key)).fetchone()
    if row and row['digest'] != digest:
        raise IntegrationError('This request key already identifies a different Shopify action.',409)
    return row


def _pending(conn,actor,key,digest,context):
    conn.execute('INSERT INTO shopify_requests VALUES(?,?,?,?,NULL)',
                 (actor['id'],key,digest,_json(context)))


def _complete(conn,actor,key,result):
    conn.execute('UPDATE shopify_requests SET result=? WHERE actor_id=? AND request_key=?',
                 (_json(result),actor['id'],key))


def _guard(conn, config, card_id, expected):
    card=ledger.get_card(conn,card_id)
    if _version(conn,config,card) != expected:
        raise IntegrationError('The copy changed. Inspect its current Shopify binding again.',409)
    lease=conn.execute('SELECT lease_until FROM channel_delivery WHERE channel=? AND card_id=?',
                       (config['id'],card_id)).fetchone()
    if lease and lease['lease_until'] > time.time():
        raise IntegrationError('An inventory delivery is in progress for this copy. Retry after it completes.',409)
    return card


def _verify_target(payload,target):
    for field,kind in (('variant_id','ProductVariant'),('inventory_item_id','InventoryItem'),('location_id','Location')):
        if gid(payload.get(field),kind) != target[field]:
            raise IntegrationError('The Shopify target changed. Inspect the copy again.',409)


def _change_binding(conn, config, actor, key, digest, action, payload, client):
    view=preview(conn,config,payload,client)
    target=view.get('target')
    if target is None:
        raise IntegrationError('Inspect the Shopify variant and location first.')
    _verify_target(payload,target)
    reason=ledger._text(payload,'reason',required=True,limit=600)
    conn.execute('BEGIN IMMEDIATE')
    try:
        request = _request_row(conn,actor,key,digest)
        if request and request['result']:
            result = json.loads(request['result'])
        else:
            _scope(conn,config,persist=True)
            card=_guard(conn,config,target['card_id'],payload.get('expected_version'))
            existing=_active(conn,config,card['id'])
            if action=='bind':
                if conn.execute("SELECT 1 FROM web_product_bindings WHERE channel=? AND product_id=0 AND variation_id=?",
                                (config['id'],gid_number(target['variant_id'],'ProductVariant'))).fetchone():
                    raise IntegrationError('This variant belongs to a quantity listing.',409)
                if existing or not view['can_bind']:
                    raise IntegrationError('This copy or Shopify quantity is no longer eligible for binding.',409)
                old=conn.execute('SELECT * FROM shopify_bindings WHERE shop=? AND variant_id=?',
                                 (config['shop'],target['variant_id'])).fetchone()
                if old and (old['card_id']!=card['id'] or old['channel']!=config['id'] or
                            old['inventory_item_id']!=target['inventory_item_id']):
                    raise IntegrationError('This Shopify variant belongs to a different binding.',409)
                conn.execute("""INSERT INTO shopify_bindings(channel,shop,card_id,variant_id,inventory_item_id,location_id,active)
                    VALUES(:channel,:shop,:card_id,:variant_id,:inventory_item_id,:location_id,1)
                    ON CONFLICT(shop,variant_id) DO UPDATE SET location_id=excluded.location_id,active=1""",target)
            else:
                if (not existing or _mapping(existing)!=target or not view['can_unbind']
                        or (card.get('hold_key') or '').startswith('order:shopify:'+config['id']+':')):
                    raise IntegrationError('Finish open orders and confirm zero units at Shopify before unlinking.',409)
                conn.execute('UPDATE shopify_bindings SET active=0 WHERE channel=? AND card_id=? AND active=1',
                             (config['id'],card['id']))
            # A fresh binding needs its own first delivery even after an older binding was retired.
            conn.execute('DELETE FROM channel_delivery WHERE channel=? AND card_id=?',(config['id'],card['id']))
            conn.execute('DELETE FROM channel_stock_checks WHERE channel=? AND card_id=?',(config['id'],card['id']))
            _pending(conn,actor,key,digest,target)
            event=ledger.append_admin_event(conn,actor,'shopify.'+action,
                             dict(target,reason=reason,remote_available=view['remote']['available']))
            conn.execute('UPDATE shopify_bindings SET binding_event=?,restore_event=0,withdrawal_revision=0 WHERE shop=? AND variant_id=?',
                         (event,target['shop'],target['variant_id']))
            result={'event_id':event,'binding':target,'active':action=='bind'}
            _complete(conn,actor,key,result)
        conn.commit()
        return result
    except sqlite3.IntegrityError:
        conn.rollback()
        raise IntegrationError('This Shopify inventory item or physical copy already has a binding.',409) from None
    except BaseException:
        conn.rollback()
        raise


def _idempotency(shop, channel, card, operation):
    return str(uuid.uuid5(uuid.NAMESPACE_URL,'https://'+shop+'/rafchu-register/'+channel+'/'+card+'/'+operation))


def _restore(conn, config, actor, key, digest, payload, client):
    prior=_request_row(conn,actor,key,digest)
    if prior:
        context=json.loads(prior['context'])
    else:
        view=preview(conn,config,payload,client)
        if not view.get('can_restore'):
            raise IntegrationError('Restore requires an in-stock copy and zero available, committed and on-hand units at Shopify.',409)
        target=view['binding']
        _verify_target(payload,target)
        reason=ledger._text(payload,'reason',required=True,limit=600)
        context=dict(target,expected_version=payload.get('expected_version'),reason=reason,requested_at=time.time())
        conn.execute('BEGIN IMMEDIATE')
        try:
            prior=_request_row(conn,actor,key,digest)
            if prior:
                context=json.loads(prior['context'])
            else:
                card=_guard(conn,config,target['card_id'],context['expected_version'])
                active=_active(conn,config,card['id'])
                if not active or _mapping(active)!=target or _unfinished_restore(conn,config,card,active):
                    raise IntegrationError('This copy has another binding or an unfinished restoration. Inspect it again.',409)
                context['stock_timestamp']=card['updated_at']
                event=ledger.append_admin_event(conn,actor,'shopify.restore_requested',context)
                context['intent_event']=event
                conn.execute('UPDATE shopify_bindings SET restore_event=? WHERE shop=? AND variant_id=?',
                             (event,target['shop'],target['variant_id']))
                context['expected_version']=_version(conn,config,card)
                _pending(conn,actor,key,digest,context)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    # Publish an increase only after the manager's durable intent. Keep the local
    # register version fixed during this one bounded, CAS-protected remote write.
    # Shopify protects the key for 24 hours. Stop conservatively before expiry.
    if time.time() - context.get('requested_at',0) >= 23 * 3600:
        raise IntegrationError('This restoration request expired. Reconcile Shopify orders and inspect the copy again.',409)
    remote=_inspect(client,context)
    if remote['committed']!=0 or (remote['available']==0 and remote['on_hand']!=0):
        raise IntegrationError('Shopify now has committed or unavailable stock. Reconcile the open orders before restoring.',409)
    conn.execute('BEGIN IMMEDIATE')
    try:
        prior=_request_row(conn,actor,key,digest)
        if prior['result']:
            result=json.loads(prior['result'])
        else:
            card=_guard(conn,config,context['card_id'],context['expected_version'])
            active=_active(conn,config,card['id'])
            if not active or _mapping(active) != _mapping(context) or not channel_service_review.available(card):
                raise IntegrationError('The copy or Shopify binding changed. Inspect it again.',409)
            op=_idempotency(config['shop'],config['id'],card['id'],'restore/'+actor['id']+'/'+key)
            client.set_available(context,0,1,op,'urn:rafchu-register:restore:'+op)
            event=ledger.append_admin_event(conn,actor,'shopify.restored',dict(context,operation=op))
            conn.execute('UPDATE shopify_bindings SET restore_event=? WHERE shop=? AND variant_id=?',
                         (event,context['shop'],context['variant_id']))
            # A still-pending outbox version will verify the remote quantity on the next pass.
            conn.execute('UPDATE channel_delivery SET next_at=0,error=NULL WHERE channel=? AND card_id=?',
                         (config['id'],card['id']))
            result={'event_id':event,'restored':card['id']}
            _complete(conn,actor,key,result)
        conn.commit()
        return result
    except BaseException:
        conn.rollback()
        raise


def manage(conn, actor, action, payload, key):
    if actor.get('role') not in ('owner','manager'):
        raise IntegrationError('Manager access is required.',403)
    config=_config(payload.get('channel'))
    _scope(conn,config)
    client=Client(config)
    if action=='preview':
        return preview(conn,config,payload,client,actor=actor)
    if action not in ('bind','unbind','restore','recover'):
        raise IntegrationError('Unknown Shopify action.',404)
    if not isinstance(key,str) or not 0<len(key)<=160:
        raise IntegrationError('A request key is required.')
    if action=='restore' and payload.get('resume') is True:
        row=conn.execute('SELECT digest,context FROM shopify_requests WHERE actor_id=? AND request_key=?',
                         (actor['id'],key)).fetchone()
        context=json.loads(row['context']) if row else {}
        if (not context.get('requested_at') or context.get('shop')!=config['shop']
                or context.get('channel')!=config['id'] or context.get('card_id')!=payload.get('card_id')):
            raise IntegrationError('This manager has no matching Shopify restoration request.',404)
        digest=row['digest']
    else:
        digest=hashlib.sha256(_json([action,payload]).encode()).hexdigest()
    prior=_request_row(conn,actor,key,digest)
    if prior and prior['result']:
        return json.loads(prior['result'])
    if action=='recover':
        return shopify_orders.recover(conn,config,gid_number(payload.get('order_id'),'Order'),actor,key,digest,
                                      expected_card_id=payload.get('expected_card_id'))
    if action=='restore':
        return _restore(conn,config,actor,key,digest,payload,client)
    return _change_binding(conn,config,actor,key,digest,action,payload,client)


def release_holds(conn, actor, payload, at):
    return custody.release_holds(conn,actor,payload,at,'shopify')


def deliver(conn, config, payload, *, inspection_key=None, before_withdraw=None):
    _scope(conn,config)
    row=_active(conn,config,payload['sku'])
    if not row:
        raise IntegrationError('The Shopify binding changed before delivery.',409)
    mapping=_mapping(row)
    client=Client(config)
    remote=_inspect(client,mapping)
    expected=payload['quantity']
    if remote['available']==expected:
        return False
    if expected==1:
        raise DepletedListing('Shopify has depleted this copy. Check its orders before a manager restores a unit.',target=mapping)
    # Withdraw a single available unit; a stale worker must never add it back.
    operation = '/'.join(str(value) for value in ('withdraw',row['variant_id'],row['location_id'],
                         row['binding_event'],payload['version'],row['withdrawal_revision']))
    if inspection_key:
        operation+='/inspection/'+inspection_key
    if before_withdraw:
        before_withdraw(mapping)
    op=_idempotency(config['shop'],config['id'],payload['sku'],operation)
    client.set_available(mapping,1,0,op,'urn:rafchu-register:outbox:'+op)
    if _inspect(client,mapping)['available'] != 0:
        # An acknowledged operation can be replayed by Shopify after the retailer
        # independently restores inventory. The next confirmed attempt is a new withdrawal.
        conn.execute("""UPDATE shopify_bindings SET withdrawal_revision=withdrawal_revision+1
            WHERE shop=? AND variant_id=? AND binding_event=? AND withdrawal_revision=? AND active=1""",
            (row['shop'],row['variant_id'],row['binding_event'],row['withdrawal_revision']))
        raise IntegrationError('Shopify still offers this unavailable copy. Its withdrawal will be checked again.',409)
    return True


def status(conn, config):
    channel=config['id']
    pending=conn.execute('SELECT COUNT(*) FROM shopify_order_queue WHERE channel=? AND pending>applied',(channel,)).fetchone()[0]
    error=conn.execute("""SELECT order_id,error FROM shopify_order_queue
        WHERE channel=? AND pending>applied AND error IS NOT NULL ORDER BY next_at,order_id LIMIT 1""",(channel,)).fetchone()
    count=conn.execute('SELECT COUNT(*) FROM shopify_bindings WHERE channel=? AND shop=? AND active=1',
                       (channel,config['shop'])).fetchone()[0]
    return {'bound_copies':count,'pending_orders':pending,
            'order_error':f"Order {error['order_id']} · {error['error']}" if error else None}
