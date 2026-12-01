"""Map quantity listings to the store SKU and physical units used for a web order."""
import json
import re

import ledger
import products
import shop_locations


def init_db(db):
    db.executescript("""
        CREATE INDEX IF NOT EXISTS web_product_mapping_target ON events(
            json_extract(data,'$.channel'),json_extract(data,'$.product_id'),
            json_extract(data,'$.variation_id'),id) WHERE kind='web_product.mapping';
        CREATE VIEW IF NOT EXISTS web_product_bindings AS
          SELECT e.id event_id,json_extract(e.data,'$.channel') channel,json_extract(e.data,'$.sku') sku,
            json_extract(e.data,'$.provider') provider,json_extract(e.data,'$.remote_sku') remote_sku,
            json_extract(e.data,'$.product_id') product_id,json_extract(e.data,'$.variation_id') variation_id,
            json_extract(e.data,'$.location') location,json_extract(e.data,'$.active') active
          FROM events e WHERE e.kind='web_product.mapping' AND e.id=(
            SELECT MAX(v.id) FROM events v WHERE v.kind='web_product.mapping'
              AND json_extract(v.data,'$.channel')=json_extract(e.data,'$.channel')
              AND json_extract(v.data,'$.product_id')=json_extract(e.data,'$.product_id')
              AND json_extract(v.data,'$.variation_id')=json_extract(e.data,'$.variation_id'));
    """)


def _number(raw, zero=False):
    if type(raw) is int:
        raw = str(raw)
    if isinstance(raw,str) and re.fullmatch(r'(?:0|[1-9][0-9]{0,18})',raw):
        number = int(raw)
        if (zero or number) and number <= 2**63-1:
            return number
    raise ledger.LedgerError('Enter a valid numeric listing or variant ID.')


def _channels(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='demo_seeded'").fetchone():
        return {
            'practice-woo':{'id':'practice-woo','name':'Practice WooCommerce','type':'woocommerce',
                            'url':'https://practice.invalid'},
            'practice-shopify':{'id':'practice-shopify','name':'Practice Shopify','type':'shopify',
                                'shop':'keep-practice.myshopify.com'},
        }
    import integrations
    return integrations._channel_config()


def settings(db, sku):
    sku=products.get(db,sku)['sku']
    channels = [
        {'id':cid,'name':config.get('name') or cid,'provider':config['type']}
        for cid,config in _channels(db).items() if config['type'] in ('woocommerce','shopify')]
    bindings = [dict(r) for r in db.execute(
        "SELECT * FROM web_product_bindings WHERE sku=? ORDER BY channel,product_id,variation_id",(sku,))]
    # These IDs also round-trip safely through browsers for 64-bit channel identifiers.
    for row in bindings:
        row.update(availability(db,row))
        row.update(product_id=str(row['product_id']),variation_id=str(row['variation_id']))
    return {'channels':channels,'bindings':bindings,'locations':shop_locations.names(db)}


def availability(db,row):
    sites=shop_locations.matching(db,row['location'])
    mixed=_requires_labels(db,row['sku'],row['location'],sites)
    units=db.execute('SELECT COUNT(*) FROM cards c WHERE '+ELIGIBLE,(row['sku'],sites,int(mixed))).fetchone()[0]
    return {'available':units,'mixed_unlabelled':mixed}


def save(db,actor,p,at):
    import channel_stock
    from shopify_api import gid
    channel = ledger._text(p,'channel',required=True,limit=40)
    cfg = _channels(db).get(channel,{})
    provider = cfg.get('type')
    if provider not in ('woocommerce','shopify'):
        raise ledger.LedgerError('Choose a configured WooCommerce or Shopify channel.')
    if provider == 'shopify':
        import shopify_channel
        shopify_channel._scope(db,dict(cfg,id=channel),persist=True)
    else:
        channel_stock.check_scope(db,channel,cfg,remember=True)
    sku = products.get(db,p.get('sku'))['sku']
    remote = ledger._text(p,'remote_sku',sku,required=True,limit=160).upper()
    if remote.startswith(('TK-','CC-')):
        raise ledger.LedgerError('Individual Keep labels belong to physical-copy listings.')
    product_id = _number(p.get('product_id',0),zero=provider=='shopify')
    variation_id = _number(p.get('variation_id',0),zero=provider=='woocommerce')
    if provider=='shopify' and product_id:
        raise ledger.LedgerError('Use the Shopify variant ID for the listing.')
    if provider=='shopify' and db.execute('SELECT 1 FROM shopify_bindings WHERE shop=? AND variant_id=?',
                                           (cfg['shop'],gid(variation_id,'ProductVariant'))).fetchone():
        raise ledger.LedgerError('This variant is linked to an individual Keep label.',409)
    if provider=='woocommerce' and not variation_id and db.execute(
            "SELECT 1 FROM channel_stock_checks WHERE channel=? AND native_id=?", (channel,product_id)).fetchone():
        raise ledger.LedgerError('This product is linked to an individual Keep label.',409)
    active = p.get('active',True)
    if type(active) is not bool:
        raise ledger.LedgerError('Choose whether this listing accepts orders.')
    location = ledger._text(p,'location',required=True)
    reason = ledger._text(p,'reason',required=True,limit=600)
    current = db.execute('SELECT * FROM web_product_bindings WHERE channel=? AND product_id=? AND variation_id=?',
                         (channel,product_id,variation_id)).fetchone()
    expected = p.get('expected_event')
    if type(expected) is not int or expected != (current['event_id'] if current else 0):
        raise ledger.LedgerError('The online listing changed. Review its latest mapping.',409)
    if current and current['sku'] != sku:
        raise ledger.LedgerError('This listing belongs to a different store product. Use its original SKU.',409)
    if active and db.execute("""SELECT 1 FROM web_product_bindings WHERE channel=? AND remote_sku=? AND active
                 AND NOT (product_id=? AND variation_id=?)""",(channel,remote,product_id,variation_id)).fetchone():
        raise ledger.LedgerError('Another active listing uses this online SKU on the same channel.',409)
    if active and sku!=remote and db.execute('SELECT 1 FROM shop_products WHERE sku=?',(remote,)).fetchone():
        raise ledger.LedgerError('The online SKU names a different product in this store.',409)
    evidence=dict(channel=channel,provider=provider,sku=sku,remote_sku=remote,product_id=product_id,
                  variation_id=variation_id,location=location,active=active,reason=reason)
    event = ledger.append_admin_event(db,actor,'web_product.mapping',evidence,at=at)
    return {'event_id':event}


ELIGIBLE = """c.product_sku=? AND c.status='in_stock' AND c.location IN (SELECT value FROM json_each(?))
              AND COALESCE(c.stock_class,'')<>'consigned' AND c.service_listing_review IS NULL
              AND (?=0 OR EXISTS(SELECT 1 FROM label_print_units l WHERE l.card_id=c.id))"""
MAPPING_CHANGED = 'The listing is disabled or its online SKU changed. Review its product mapping.'


def _requires_labels(db,sku,location,sites):
    import fulfillment
    pool=""" FROM cards c WHERE c.product_sku=? AND c.location IN (SELECT value FROM json_each(?))
             AND NOT EXISTS(SELECT 1 FROM label_print_units l WHERE l.card_id=c.id) """
    signatures=db.execute("SELECT DISTINCT c.cost_cents,c.stock_class,c.language"+pool+
        """AND (c.status='in_stock' OR (c.status='held' AND COALESCE(c.hold_key,'') NOT GLOB 'transfer:*'
        AND COALESCE(c.hold_key,'') NOT GLOB 'service:*')) LIMIT 2""",(sku,sites)).fetchall()
    if len(signatures)!=1:
        return len(signatures)>1
    # Sold units awaiting packing are physically present until handover.
    if not fulfillment._activation(db):
        return False
    other=db.execute("SELECT c.id"+pool+""" AND c.status='sold' AND
        (c.cost_cents IS NOT ? OR c.stock_class IS NOT ? OR c.language IS NOT ?)""",
        (sku,sites,*tuple(signatures[0])))
    different={row[0] for row in other}
    return bool(different and different.intersection(fulfillment.paid_in_custody(db,location)))


def lookup(db, channel, product_id, variation_id, sku):
    """An identified listing or known store SKU is always managed, even if it needs review."""
    sku = sku.strip().upper() if isinstance(sku,str) else ''
    binding = None
    if type(product_id) is int and type(variation_id) is int and 0 <= product_id < 2**63 and 0 <= variation_id < 2**63:
        binding = db.execute('SELECT * FROM web_product_bindings WHERE channel=? AND product_id=? AND variation_id=?',
                             (channel,product_id,variation_id)).fetchone()
    if binding:
        if not binding['active'] or binding['remote_sku'] != sku:
            return binding,MAPPING_CHANGED
        return binding,''
    if sku and (db.execute('SELECT 1 FROM shop_products WHERE sku=?',(sku,)).fetchone() or db.execute(
            'SELECT 1 FROM web_product_bindings WHERE channel=? AND remote_sku=?',(channel,sku)).fetchone()):
        return None,'Map this online product and its fulfillment location before recovering the order.'
    return None,''


def valid_sale(db, actor_id, data, card, *, before=None):
    e=data.get('web_product')
    if not isinstance(e,dict) or actor_id!='channel:'+data['channel'] or e.get('sku')!=card.get('product_sku'):
        return False
    rev=e.get('mapping_event')
    if type(rev) is not int or rev<=0 or (before is not None and rev>=before):
        return False
    row=db.execute("SELECT data FROM events WHERE id=? AND kind='web_product.mapping'",(rev,)).fetchone()
    if not row:
        return False
    mapping=json.loads(row[0])
    qty,n,total=(e.get(k) for k in ('ordered_quantity','unit','line_total_cents'))
    if any(type(v) is not int for v in (qty,n,total)) or not 1<=n<=qty<=total:
        return False
    ref=e.get('line_reference')
    return (mapping['channel']==data['channel'] and mapping['active']
            and all(mapping[k]==e.get(k) for k in ('sku','product_id','variation_id','remote_sku'))
            and isinstance(ref,str) and re.fullmatch(r'[1-9][0-9]*/[1-9][0-9]*',ref) is not None
            and data['reference']==f'{ref}#{n}'
            and data['amount_cents']==total//qty+int(n<=total%qty)
            and shop_locations.key(card['location'])==shop_locations.key(mapping['location']))


class Allocation:
    """Resolve a complete basket under its write lock, reusing posted or reserved unit identities."""
    def __init__(self,db,channel,order_id,provider,exact_ids):
        self.db=db
        self.used=set(exact_ids)
        self.prior={}
        key=f'order:{provider}:{channel}:{order_id}'
        self.posted={}
        from web_order_custody import _posted
        for ref,item in _posted(db,channel,order_id,'channel:'+channel).items():
            if 'web_product' in item:
                data=item['web_product']
                self.posted.setdefault(data['line_reference'],[]).append(item)
                self.prior.setdefault(data['line_reference'],{})[data['unit']]=(item['card_id'],data['sku'],None)
        for ref,uid,sku,location in db.execute("""SELECT json_extract(e.data,'$.reference'),c.id,c.product_sku,c.location
                FROM cards c JOIN events e ON e.id=(SELECT MAX(v.id) FROM events v
                  WHERE v.card_id=c.id AND v.kind IN ('order.woo_hold','order.shopify_hold','order.shopify_pending'))
                WHERE c.status='held' AND c.hold_key=?""",(key,)):
            if ref and '#' in ref:
                source, ordinal = ref.rsplit('#',1)
                if ordinal.isdecimal():
                    self.prior.setdefault(source,{})[int(ordinal)]=(uid,sku,location)

    def expand(self, ref, remote_sku, binding, error, quantity, total, managed, issues, claimable):
        sku = binding['sku'] if binding else remote_sku
        def review(reason):
            managed[ref]={'reference':ref,'card_id':sku}
            issues[ref]=reason
        booked=self.posted.get(ref,[])
        if (binding and booked and isinstance(remote_sku,str) and type(quantity) is int and
                (not error or error==MAPPING_CHANGED) and len(booked)==quantity):
            # A later mapping edit or retirement does not invalidate a fully settled order.
            if all(item['web_product']['remote_sku']==remote_sku.strip().upper()
                   and item['web_product']['product_id']==binding['product_id']
                   and item['web_product']['variation_id']==binding['variation_id']
                   and item['web_product']['line_total_cents']==total for item in booked):
                managed.update((item['reference'],item) for item in booked)
                self.used.update(item['card_id'] for item in booked)
                return
        if error:
            review(error)
            return
        if type(quantity) is not int or not 0 < quantity < 2**63:
            review('Review the ordered quantity for this product.')
            return
        if total is None or total < quantity:
            review('Each physical sale needs at least one euro cent. Review the discounted order line.')
            return
        chosen={}
        prefix=ref+'#'
        for ordinal,(uid,actual_sku,held_location) in self.prior.get(ref,{}).items():
            if not 1<=ordinal<=quantity:
                continue
            if (actual_sku!=sku or uid in self.used or (held_location and
                    shop_locations.key(held_location)!=shop_locations.key(binding['location']))):
                review('The mapped SKU or an exact copy conflicts with a prior allocation on this order.')
                return
            chosen[ordinal]=uid
        need=quantity-len(chosen)
        if need:
            skip=json.dumps(sorted(self.used))
            sites=shop_locations.matching(self.db,binding['location'])
            mixed=_requires_labels(self.db,sku,binding['location'],sites)
            rows=self.db.execute("SELECT c.id FROM cards c WHERE "+ELIGIBLE+"""
                AND c.id NOT IN (SELECT value FROM json_each(?))
                ORDER BY c.received_at,c.id LIMIT ?""",(sku,sites,int(mixed),skip,need))
            ordinal=1
            for uid, in rows:
                while ordinal in chosen:
                    ordinal+=1
                chosen[ordinal]=uid
                ordinal+=1
        unit,extra=divmod(total,quantity)
        for ordinal,uid in sorted(chosen.items()):
            child=f'{prefix}{ordinal}'
            managed[child]={'reference':child,'card_id':uid,'amount_cents':unit+int(ordinal<=extra),
                            'web_product':{'sku':sku,'remote_sku':binding['remote_sku'],'mapping_event':binding['event_id'],'product_id':binding['product_id'],'variation_id':binding['variation_id'],
                                           'line_reference':ref,'ordered_quantity':quantity,'line_total_cents':total,'unit':ordinal}}
            self.used.add(uid)
            claimable.add(uid)
        if len(chosen)!=quantity:
            message=f"Ordered {quantity} × {sku}. Only {len(chosen)} eligible at {binding['location']}."
            if mixed:
                message+=" Issue individual Keep labels for the mixed stock."
            review(message+" Review stock and recover the order.")
