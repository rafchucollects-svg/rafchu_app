"""Rotate bounded checks over acknowledged native listings and verify urgent withdrawals."""
import json
import re
import time
import uuid
from datetime import timedelta
from urllib.parse import urlsplit, urlunsplit

import ledger
from integrations import DepletedListing, IntegrationError, _channel_actor, _date, _endpoint, _inventory_payload, _iso

CHECK_AFTER = 3600
REVIEW_AFTER = 600
NATIVE = ('woocommerce','shopify')
_SEED_BATCH = 32


def init_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS woo_store_scope(channel TEXT PRIMARY KEY,account TEXT NOT NULL);
        CREATE UNIQUE INDEX IF NOT EXISTS woo_one_channel_per_store ON woo_store_scope(account);
        CREATE TABLE IF NOT EXISTS channel_stock_checks (
            channel TEXT NOT NULL,card_id TEXT NOT NULL REFERENCES cards(id),native_id INTEGER,
            tracked INTEGER NOT NULL DEFAULT 1,checked_at TEXT,next_at REAL NOT NULL DEFAULT 0,
            error TEXT,operation TEXT,operation_version INTEGER,
            PRIMARY KEY(channel,card_id)
        );
        CREATE INDEX IF NOT EXISTS native_stock_rotation ON channel_stock_checks(channel,tracked,next_at);
        CREATE TABLE IF NOT EXISTS channel_stock_withdrawals (
            operation TEXT PRIMARY KEY,channel TEXT NOT NULL,card_id TEXT NOT NULL REFERENCES cards(id),
            version INTEGER NOT NULL REFERENCES outbox(id)
        );
    """)
    with db:
        db.execute('BEGIN IMMEDIATE')
        fields={r[1] for r in db.execute('PRAGMA table_info(channel_stock_checks)')}
        for column in ('last_available_at','order_candidates'):
            if column not in fields:
                db.execute('ALTER TABLE channel_stock_checks ADD COLUMN '+column+' TEXT')
        if 'stock_check_seeded' not in {r[1] for r in db.execute('PRAGMA table_info(channel_delivery)')}:
            db.execute('ALTER TABLE channel_delivery ADD COLUMN stock_check_seeded INTEGER NOT NULL DEFAULT 0')
        db.execute("""CREATE INDEX IF NOT EXISTS native_unseeded_deliveries
            ON channel_delivery(channel,card_id) WHERE delivered>0 AND stock_check_seeded=0""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS native_check_created AFTER INSERT ON channel_stock_checks
            BEGIN UPDATE channel_delivery SET stock_check_seeded=1
            WHERE channel=NEW.channel AND card_id=NEW.card_id AND stock_check_seeded=0; END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS native_check_removed AFTER DELETE ON channel_stock_checks
            BEGIN UPDATE channel_delivery SET stock_check_seeded=0
            WHERE channel=OLD.channel AND card_id=OLD.card_id AND stock_check_seeded=1; END""")


def check_scope(db, channel, config, *, remember=False):
    if remember and not db.in_transaction:
        with db:
            db.execute('BEGIN IMMEDIATE')
            _check_scope(db,channel,config,remember)
    else:
        _check_scope(db,channel,config,remember)


def _check_scope(db, channel, config, remember):
    row=db.execute('SELECT account FROM woo_store_scope WHERE channel=?',(channel,)).fetchone()
    history=db.execute('SELECT provider FROM web_order_state WHERE channel=? LIMIT 1',(channel,)).fetchone()
    provider={'woocommerce':'woo','shopify':'shopify'}.get(config.get('type'),'bridge')
    if history and history['provider']!=provider:
        raise IntegrationError('This channel ID already has orders from a different sales provider.',409)
    shopify=db.execute('SELECT shop FROM shopify_shops WHERE channel=?',(channel,)).fetchone()
    if shopify and (config.get('type')!='shopify' or config.get('shop')!=shopify['shop']):
        raise IntegrationError('This channel ID belongs to another Shopify store configuration.',409)
    if config.get('type')=='shopify':
        original=db.execute('SELECT channel FROM shopify_shops WHERE shop=? ORDER BY rowid LIMIT 1',
                            (config['shop'],)).fetchone()
        if original and original['channel']!=channel:
            raise IntegrationError('This Shopify store already belongs to another channel ID.',409)
    if config.get('type') != 'woocommerce':
        if row:
            raise IntegrationError('This channel ID identifies an existing WooCommerce store. Restore its configuration.',409)
        return
    parts=urlsplit(_endpoint(config.get('url')))
    if parts.query:
        raise IntegrationError('Configure the WooCommerce storefront URL without a query string.',409)
    netloc=parts.netloc.lower()
    if netloc.endswith(':443') and parts.scheme=='https':
        netloc=netloc[:-4]
    account=urlunsplit((parts.scheme,netloc,parts.path.rstrip('/'),'',''))
    if db.execute('SELECT 1 FROM woo_store_scope WHERE account=? AND channel<>?',(account,channel)).fetchone():
        raise IntegrationError('This WooCommerce storefront already belongs to another channel ID.',409)
    if remember and not row:
        db.execute('INSERT OR IGNORE INTO woo_store_scope VALUES(?,?)',(channel,account))
        row=db.execute('SELECT account FROM woo_store_scope WHERE channel=?',(channel,)).fetchone()
        if not row:
            raise IntegrationError('This WooCommerce storefront was claimed by another channel ID.',409)
    if row and row['account'] != account:
        raise IntegrationError('This channel ID belongs to a different WooCommerce store. Restore its original URL.',409)


def known_product(db, channel, card_id):
    row=db.execute('SELECT native_id FROM channel_stock_checks WHERE channel=? AND card_id=?',(channel,card_id)).fetchone()
    return row['native_id'] if row else None


def require_candidate_copy(db, config, channel, order, sku):
    """Recheck the product identity which prompted a manager's recovery request."""
    if sku is None:
        return
    if not isinstance(sku,str) or not re.fullmatch(ledger.SKU_PATTERN,sku):
        raise IntegrationError('Choose the physical copy associated with this order search.')
    rows=order.get('line_items' if config.get('type')=='woocommerce' else 'lines')
    if not isinstance(rows,list):
        raise IntegrationError('The provider returned an incomplete order. Review the current order lines.',502)
    if config.get('type')=='woocommerce':
        product_id=known_product(db,channel,sku)
        matches=[r for r in rows if isinstance(r,dict) and r.get('sku')==sku
                 and type(r.get('product_id')) is int and r['product_id']==product_id]
    else:
        bound=db.execute("""SELECT variant_id,inventory_item_id FROM shopify_bindings
            WHERE channel=? AND shop=? AND card_id=? AND active=1""",(channel,config['shop'],sku)).fetchone()
        matches=[]
        for line in rows:
            if not bound or not isinstance(line,dict) or line.get('sku')!=sku:
                continue
            variant=line.get('variant') or {}
            item=variant.get('inventoryItem') if isinstance(variant,dict) else None
            if isinstance(item,dict) and variant.get('id')==bound['variant_id'] and item.get('id')==bound['inventory_item_id']:
                matches.append(line)
    if len(matches)!=1:
        raise IntegrationError('The current order no longer identifies this exact linked copy once. Review its source order.',409)


def _event(db, channel, card_id, kind, details):
    return ledger.append_admin_event(db,_channel_actor(channel),'channel.stock_'+kind,
                                    dict(channel=channel,card_id=card_id,**details))


def confirmed(db, channel, config, payload, native_id):
    """The owning delivery or inspection transaction has verified this local version."""
    sku=payload['sku']
    check_scope(db,channel,config,remember=True)
    previous=db.execute('SELECT error FROM channel_stock_checks WHERE channel=? AND card_id=?',(channel,sku)).fetchone()
    tracked=int(config['type']=='shopify' or native_id is not None)
    at=_iso()
    db.execute("""INSERT INTO channel_stock_checks(channel,card_id,native_id,tracked,checked_at,next_at,last_available_at)
        VALUES(?,?,?,?,?,?,?) ON CONFLICT(channel,card_id) DO UPDATE SET native_id=excluded.native_id,
        tracked=excluded.tracked,checked_at=excluded.checked_at,next_at=excluded.next_at,error=NULL,
        operation=NULL,operation_version=NULL,last_available_at=excluded.last_available_at,order_candidates=NULL""",
        (channel,sku,native_id,tracked,at,time.time()+CHECK_AFTER,at if payload['quantity']==1 else None))
    if previous and previous['error']:
        _event(db,channel,sku,'verified',{'version':payload['version'],'product_id':native_id})


def _seed_acknowledged(db, channel, binding, extra):
    # Older workers acknowledged outbox versions before the listing checks existed.
    # Advance a bounded local batch, including ineligible rows, so retired Shopify
    # bindings and incomplete receipts cannot starve later deliveries.
    rows = db.execute("""SELECT d.card_id, EXISTS(SELECT 1 FROM outbox o
        WHERE o.id=d.delivered AND o.card_id=d.card_id) """+binding+""" AS eligible
        FROM channel_delivery d WHERE d.channel=? AND d.stock_check_seeded=0 AND d.delivered>0
        ORDER BY d.card_id LIMIT ?""",(*extra,channel,_SEED_BATCH)).fetchall()
    if rows:
        db.executemany("""INSERT OR IGNORE INTO channel_stock_checks(channel,card_id) VALUES(?,?)""",
                       ((channel,row['card_id']) for row in rows if row['eligible']))
        db.executemany("""UPDATE channel_delivery SET stock_check_seeded=1
            WHERE channel=? AND card_id=? AND stock_check_seeded=0""",((channel,row['card_id']) for row in rows))


def _claim(db, channel, config):
    if config.get('type') not in NATIVE:
        return None
    binding = """AND EXISTS (SELECT 1 FROM shopify_bindings b WHERE b.channel=d.channel AND b.card_id=d.card_id
        AND b.active=1 AND b.shop=?)""" if config['type']=='shopify' else ''
    extra=(config['shop'],) if binding else ()
    now=time.time()
    with db:
        db.execute('BEGIN IMMEDIATE')
        _seed_acknowledged(db,channel,binding,extra)
        # Keep the due-time range as the outer scan even when few copies are due.
        row=db.execute("""SELECT o.*,c.native_id,c.operation,c.operation_version FROM channel_stock_checks c
            CROSS JOIN channel_delivery d ON d.channel=c.channel AND d.card_id=c.card_id
            CROSS JOIN outbox o ON o.id=d.delivered AND o.card_id=d.card_id
            WHERE c.channel=? AND c.tracked=1 AND c.next_at<=? AND d.lease_until<=?
            AND NOT EXISTS(SELECT 1 FROM outbox n WHERE n.card_id=o.card_id AND n.id>o.id) """+binding+
            " ORDER BY c.next_at LIMIT 1",(channel,now,now,*extra)).fetchone()
        if not row:
            return None
        sku=row['card_id']
        token=uuid.uuid4().hex
        operation=row['operation'] if row['operation_version']==row['id'] and row['operation'] else uuid.uuid4().hex
        db.execute('UPDATE channel_delivery SET lease=?,lease_until=? WHERE channel=? AND card_id=?',
                   (token,now+180,channel,sku))
        db.execute('UPDATE channel_stock_checks SET operation=?,operation_version=? WHERE channel=? AND card_id=?',
                   (operation,row['id'],channel,sku))
        return row,token,operation


def _owns(db, channel, sku, version, token):
    return db.execute("""SELECT 1 FROM channel_delivery d WHERE d.channel=? AND d.card_id=? AND d.lease=?
        AND d.lease_until>? AND d.delivered=? AND NOT EXISTS(
        SELECT 1 FROM outbox n WHERE n.card_id=d.card_id AND n.id>d.delivered)""",
        (channel,sku,token,time.time(),version)).fetchone() is not None


def verify_one(db, channel, config):
    if config.get('type') not in NATIVE:
        return None
    check_scope(db,channel,config)
    claim=_claim(db,channel,config)
    if not claim:
        return None
    row,token,operation=claim
    payload=_inventory_payload(channel,row)
    sku,version=payload['sku'],payload['version']
    native_id=row['native_id']
    corrected=False

    def approve_withdrawal(target):
        # The same claim protects operator binding changes and newer stock versions.
        with db:
            db.execute('BEGIN IMMEDIATE')
            if not _owns(db,channel,sku,version,token):
                raise IntegrationError('Newer local stock or another worker superseded this inspection.',409)
            check_scope(db,channel,config,remember=True)
            inserted=db.execute("""INSERT OR IGNORE INTO channel_stock_withdrawals
                (operation,channel,card_id,version) VALUES(?,?,?,?)""",(operation,channel,sku,version))
            if inserted.rowcount:
                _event(db,channel,sku,'withdrawal_requested',dict(version=version,operation=operation,target=target))

    error=candidates=recovered=None
    try:
        if config['type']=='shopify':
            import shopify_channel
            corrected=shopify_channel.deliver(db,config,payload,inspection_key=operation,before_withdraw=approve_withdrawal)
        else:
            import woo_inventory
            try:
                native_id=woo_inventory.inspect(config,payload,native_id)
            except woo_inventory.ExcessAvailability as excess:
                if native_id is None:
                    raise IntegrationError('An unavailable WooCommerce copy is listed without a saved product ID. Verify its original listing.',409)
                if excess.product_id != native_id:
                    raise IntegrationError('The WooCommerce product identity changed during inspection.',409)
                approve_withdrawal({'product_id':native_id})
                woo_inventory.deliver(config,payload,expected_product_id=native_id)
                woo_inventory.inspect(config,payload,native_id)
                corrected=True
    except DepletedListing as exc:
        error=str(exc)
        last=db.execute('SELECT last_available_at FROM channel_stock_checks WHERE channel=? AND card_id=?',
                        (channel,sku)).fetchone()
        if last and last[0] and (config['type']=='shopify' or native_id is not None) and _owns(db,channel,sku,version,token):
            import linked_order_lookup
            try:
                # WooCommerce order dates are second-resolution and host clocks may differ.
                found=linked_order_lookup.find(config,sku,_date(last[0])-timedelta(minutes=5),product_id=native_id)
                candidates=json.dumps(found,sort_keys=True,separators=(',',':'))
            except IntegrationError as lookup_error:
                error+=' Order search needs attention. '+str(lookup_error)
            else:
                if config.get('auto_recover_orders') is True:
                    import linked_order_recovery
                    try:
                        recovered=linked_order_recovery.recover_unique(db,config,channel,sku,last[0],found,native_id,exc.target)
                    except (IntegrationError,ledger.LedgerError) as recovery_error:
                        error+=' Order recovery needs review. '+str(recovery_error)
    except IntegrationError as exc:
        error=str(exc)
    with db:
        db.execute('BEGIN IMMEDIATE')
        current=_owns(db,channel,sku,version,token)
        db.execute("""UPDATE channel_delivery SET lease=NULL,lease_until=0
            WHERE channel=? AND card_id=? AND lease=?""",(channel,sku,token))
        if recovered:
            return recovered
        if not current:
            return 'superseded'
        if error:
            previous=db.execute('SELECT error,order_candidates FROM channel_stock_checks WHERE channel=? AND card_id=?',
                                (channel,sku)).fetchone()
            if previous['error']!=error or previous['order_candidates']!=candidates:
                _event(db,channel,sku,'review',dict(version=version,operation=operation,detail=error,
                       order_candidates=json.loads(candidates) if candidates else None))
            db.execute('UPDATE channel_stock_checks SET checked_at=?,next_at=?,error=?,order_candidates=? WHERE channel=? AND card_id=?',
                       (_iso(),time.time()+REVIEW_AFTER,error,candidates,channel,sku))
            return 'review'
        confirmed(db,channel,config,payload,native_id)
        # Receipt loss is recoverable: the next read can verify a completed withdrawal.
        intent=db.execute('SELECT 1 FROM channel_stock_withdrawals WHERE operation=?',(operation,)).fetchone()
        if corrected or intent:
            _event(db,channel,sku,'withdrawal_verified',dict(version=version,operation=operation))
            return 'withdrawn'
        return 'matched'


def status(db, channel):
    issues=[dict(r) for r in db.execute("""SELECT card_id,error,checked_at,order_candidates FROM channel_stock_checks
        WHERE channel=? AND error IS NOT NULL ORDER BY checked_at,card_id LIMIT 20""",(channel,))]
    for issue in issues:
        issue['order_candidates']=json.loads(issue['order_candidates']) if issue['order_candidates'] else None
    counts=db.execute("""SELECT COUNT(*) AS tracked,SUM(error IS NOT NULL) AS issues,MAX(checked_at) AS checked_at
        FROM channel_stock_checks WHERE channel=? AND tracked=1""",(channel,)).fetchone()
    return {'stock_issues':issues,'stock_issue_count':counts['issues'] or 0,'tracked_listings':counts['tracked'],
            'last_stock_check':counts['checked_at']}


def request_recheck(db, actor, payload, at):
    """Advance this listing's next check after a manager investigates the source."""
    from integrations import _channel_config
    if actor.get('role') not in ('manager','owner'):
        raise ledger.LedgerError('Manager access is required.',403)
    channel=ledger._text(payload,'channel',required=True,limit=40)
    sku=ledger._text(payload,'card_id',required=True,limit=80)
    config=_channel_config().get(channel)
    if not config or config.get('type') not in NATIVE:
        raise ledger.LedgerError('Choose a configured WooCommerce or Shopify channel.',404)
    check_scope(db,channel,config)
    row=db.execute("""SELECT c.checked_at,c.error,c.next_at,d.lease_until FROM channel_stock_checks c
        JOIN channel_delivery d ON d.channel=c.channel AND d.card_id=c.card_id
        WHERE c.channel=? AND c.card_id=? AND c.tracked=1""",(channel,sku)).fetchone()
    if not row or not row['error'] or row['checked_at']!=payload.get('checked_at'):
        raise ledger.LedgerError('This listing check changed. Refresh and review its current status.',409)
    state='in_progress' if row['lease_until']>time.time() else 'queued'
    if row['next_at']==-1:
        return {'status':state,'already_requested':True}
    db.execute('UPDATE channel_stock_checks SET next_at=-1 WHERE channel=? AND card_id=?',(channel,sku))
    db.execute('UPDATE channel_delivery SET next_at=0 WHERE channel=? AND card_id=?',(channel,sku))
    event=ledger.append_admin_event(db,actor,'channel.stock_check_requested',
                                   {'channel':channel,'card_id':sku,'last_checked_at':row['checked_at']},at=at)
    return {'event_id':event,'status':state}
