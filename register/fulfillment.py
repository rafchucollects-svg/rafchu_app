"""Physical handover of sold inventory. Every workbench entry identifies an original sale."""
import json
import re

import ledger
import parcel_rates
import shop_locations


LOCAL_CHANNELS = ("store", "physical", "in_store", "in-store", "in store", "physical store", "pos", "till")
STAGES = ("include", "archive", "pick", "dispatch")
GROUP_RE = re.compile(r"(?:sale/[1-9][0-9]{0,18}|order/[a-z0-9][a-z0-9_-]{0,39}/[1-9][0-9]{0,18})")
HANDOVER = {"carrier": "Carrier dispatch", "collection": "Customer collection", "delivery": "Shop delivery"}


def init_db(db):
    # All sale and stage rows are projections of existing immutable ledger events.
    # Keep the narrow sale index separate from large per-copy sale snapshots.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS fulfillment_sales (
            sale_id INTEGER PRIMARY KEY REFERENCES events(id), card_id TEXT NOT NULL,
            channel TEXT NOT NULL COLLATE NOCASE, reference TEXT NOT NULL,
            actor_id TEXT NOT NULL, actor_role TEXT NOT NULL, sold_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS fulfillment_reference ON fulfillment_sales(channel,reference);
        CREATE INDEX IF NOT EXISTS fulfillment_copy ON fulfillment_sales(card_id,sale_id);
        CREATE TRIGGER IF NOT EXISTS fulfillment_sale AFTER INSERT ON events WHEN NEW.kind='sell'
        BEGIN
            INSERT INTO fulfillment_sales VALUES(NEW.id,NEW.card_id,json_extract(NEW.data,'$.channel'),
                json_extract(NEW.data,'$.reference'),NEW.actor_id,NEW.actor_role,NEW.created_at);
        END;
        INSERT OR IGNORE INTO fulfillment_sales SELECT id,card_id,json_extract(data,'$.channel'),
            json_extract(data,'$.reference'),actor_id,actor_role,created_at FROM events
            WHERE kind='sell' AND id>(SELECT COALESCE(MAX(sale_id),0) FROM fulfillment_sales);
        CREATE TABLE IF NOT EXISTS fulfillment_stages (
            sale_id INTEGER NOT NULL REFERENCES fulfillment_sales(sale_id), step TEXT NOT NULL,
            event_id INTEGER NOT NULL REFERENCES events(id), PRIMARY KEY(sale_id,step)
        );
        CREATE INDEX IF NOT EXISTS fulfillment_stage_event ON fulfillment_stages(event_id);
        CREATE TRIGGER IF NOT EXISTS fulfillment_stage AFTER INSERT ON events
        WHEN NEW.kind IN ('fulfillment.include','fulfillment.archive','fulfillment.pick','fulfillment.dispatch')
        BEGIN
            INSERT INTO fulfillment_stages SELECT value,substr(NEW.kind,13),NEW.id
                FROM json_each(NEW.data,'$.sale_ids');
        END;
        CREATE TABLE IF NOT EXISTS fulfillment_orders (
            channel TEXT NOT NULL, order_id TEXT NOT NULL, provider TEXT NOT NULL,
            event_id INTEGER NOT NULL REFERENCES events(id), fingerprint TEXT NOT NULL,
            status TEXT NOT NULL, managed_count INTEGER NOT NULL, other_count INTEGER NOT NULL,
            PRIMARY KEY(channel,order_id)
        );
        CREATE TABLE IF NOT EXISTS fulfillment_manifest (
            channel TEXT NOT NULL, order_id TEXT NOT NULL, reference TEXT NOT NULL, card_id TEXT NOT NULL,
            PRIMARY KEY(channel,order_id,reference)
        );
        CREATE TABLE IF NOT EXISTS fulfillment_confirmed (
            channel TEXT NOT NULL, order_id TEXT NOT NULL, reference TEXT NOT NULL, card_id TEXT NOT NULL,
            first_event INTEGER NOT NULL REFERENCES events(id), PRIMARY KEY(channel,order_id,reference,card_id)
        );
        CREATE TRIGGER IF NOT EXISTS fulfillment_confirmation AFTER INSERT ON events WHEN NEW.kind='fulfillment.source'
        BEGIN
            INSERT OR IGNORE INTO fulfillment_confirmed
              SELECT json_extract(NEW.data,'$.channel'),json_extract(NEW.data,'$.order_id'),
                     json_extract(j.value,'$[0]'),json_extract(j.value,'$[1]'),NEW.id FROM json_each(NEW.data,'$.managed') j;
        END;
        INSERT OR IGNORE INTO fulfillment_confirmed
            SELECT json_extract(e.data,'$.channel'),json_extract(e.data,'$.order_id'),
                   json_extract(j.value,'$[0]'),json_extract(j.value,'$[1]'),min(e.id)
            FROM events e,json_each(e.data,'$.managed') j WHERE e.kind='fulfillment.source'
            AND e.id>(SELECT COALESCE(max(first_event),0) FROM fulfillment_confirmed)
            GROUP BY 1,2,3,4;
        CREATE INDEX IF NOT EXISTS fulfillment_returns ON events(json_extract(data,'$.sale_event_id')) WHERE kind='return_sale';
        CREATE INDEX IF NOT EXISTS fulfillment_activation ON events(id) WHERE kind='fulfillment.enable';
        CREATE INDEX IF NOT EXISTS fulfillment_source_revisions ON events(
            json_extract(data,'$.channel'),json_extract(data,'$.order_id'),id) WHERE kind='fulfillment.source';
    """)
    db.execute("""CREATE INDEX IF NOT EXISTS postage_checks_by_group
        ON events(json_extract(data,'$.group_id'),id) WHERE kind='fulfillment.postage'""")
    for table in ('fulfillment_sales','fulfillment_stages','fulfillment_confirmed'):
        for operation in ('UPDATE','DELETE'):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS protect_{table}_{operation} BEFORE {operation} ON {table}
                BEGIN SELECT RAISE(ABORT,'immutable fulfillment evidence'); END""")


def _activation(db):
    row = db.execute("""SELECT id,created_at,actor_name FROM events WHERE kind='fulfillment.enable' ORDER BY id LIMIT 1""").fetchone()
    return dict(row) if row else None


def enable(db, actor, p, at):
    if actor['role'] not in ('manager','owner'):
        raise ledger.LedgerError('A manager must start fulfillment tracking.',403)
    if _activation(db):
        raise ledger.LedgerError('Fulfillment tracking already started.',409)
    event = ledger.append_admin_event(db,actor,'fulfillment.enable',{},at=at)
    return {'event_id':event}


def _remember(db, provider, channel, order_id, status, source_status, managed, others, actor, delivery=None):
    order_id = str(order_id)
    prev = db.execute('SELECT * FROM fulfillment_orders WHERE channel=? AND order_id=?',(channel,order_id)).fetchone()
    if not prev and not managed:
        return
    if prev and prev['provider'] != provider:
        raise ledger.LedgerError('This channel order already has a different source.',409)
    stale = prev and ((prev['status']=='external' and status=='open') or
                      (provider=='cardmarket' and prev['status']=='review' and status!='review'))
    if stale:
        # A paid-orders poll can arrive after recovery established that this order was already sent.
        old_lines = dict(db.execute('SELECT reference,card_id FROM fulfillment_manifest WHERE channel=? AND order_id=?',
                                    (channel,order_id)))
        if old_lines == managed and prev['other_count'] == others:
            return
        status, source_status = 'review', 'changed_after_handover'
    evidence = dict(provider=provider,channel=channel,order_id=order_id,status=status,
                    source_status=source_status,managed=sorted([ref,sku] for ref,sku in managed.items()),
                    other_count=others)
    if prev:
        original = db.execute('SELECT data FROM events WHERE id=?',(prev['event_id'],)).fetchone()
        previous_charge = json.loads(original['data']).get('delivery')
        if previous_charge:
            delivery = previous_charge
    if delivery is not None:
        evidence['delivery'] = delivery
    fingerprint = ledger._digest(evidence)
    if prev and prev['fingerprint'] == fingerprint:
        return
    event = ledger.append_admin_event(db,actor,'fulfillment.source',evidence)
    db.execute("""INSERT INTO fulfillment_orders VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(channel,order_id) DO UPDATE SET event_id=excluded.event_id,fingerprint=excluded.fingerprint,
        status=excluded.status,managed_count=excluded.managed_count,other_count=excluded.other_count""",
        (channel,order_id,provider,event,fingerprint,status,len(managed),others))
    db.execute('DELETE FROM fulfillment_manifest WHERE channel=? AND order_id=?',(channel,order_id))
    db.executemany('INSERT INTO fulfillment_manifest VALUES(?,?,?,?)',
                   ((channel,order_id,ref,sku) for ref,sku in managed.items()))


def observe_web_order(db, provider, channel, order, lines, unmanaged=0, *, actor=None):
    """Called from the verified upstream booking transaction, after rejecting older snapshots."""
    from integrations import _channel_actor
    shipping = order.get('shipping_state')
    if provider=='cardmarket' and order.get('reserve_unpaid') and shipping=='bought':
        prior = db.execute("SELECT status FROM fulfillment_orders WHERE channel=? AND order_id=?",
                           (channel,str(order['id']))).fetchone()
        # A first purchase awaiting payment can progress to paid. A verified regression after payment needs review.
        status = 'awaiting_payment' if not prior or prior['status']=='awaiting_payment' else 'review'
    elif order['closed'] or not order['paid']:
        status = 'review'
    elif provider == 'woo':
        status = {'completed':'external','processing':'open'}.get(shipping or order['status'],'review')
    elif provider == 'cardmarket':
        status = {'paid':'open','sent':'external','received':'external','evaluated':'external'}.get(shipping,'review')
    else:
        status = {'FULFILLED':'external','UNFULFILLED':'open'}.get(shipping,'review')
    # Provider-controlled enumerations only. Never retain free text or customer/recipient details.
    source = shipping if isinstance(shipping,str) and re.fullmatch(r'[A-Za-z_-]{1,40}',shipping) else 'unknown'
    managed = {ref:line['card_id'] if re.fullmatch(ledger.SKU_PATTERN,line.get('card_id','')) else ''
               for ref,line in lines.items()}
    _remember(db,provider,channel,order['id'],status,source,managed,unmanaged,actor or _channel_actor(channel),order.get('delivery') if order['paid'] and not order['closed'] else None)


def observe_cardmarket(db, oid, state, lines):
    """Store order membership before the adapter books individual articles in separate transactions."""
    import cardmarket_seller as cm
    status = {'paid':'open','sent':'external','received':'external','evaluated':'external','lost':'review'}[state]
    db.execute('BEGIN IMMEDIATE')
    try:
        managed, other = {}, 0
        for line in lines:
            aid = cm._identifier(line.get('idArticle'))
            row = db.execute('SELECT card_id FROM cm_bindings WHERE article_id=?',(aid,)).fetchone()
            markers = cm.MARKER.findall(str(line.get('comments','')))
            if row or markers:
                ref = str(oid)+'/'+aid
                if ref in managed:
                    status = 'review'
                managed[ref] = row[0] if row else markers[0]
            else:
                other += 1
        _remember(db,'cardmarket','cardmarket',oid,status,state,managed,other,cm.WORKER)
        db.commit()
    except BaseException:
        db.rollback()
        raise


def cardmarket_unpaid(db, oid, state):
    """A recovery can surface an unpaid/cancelled order already recorded as paid."""
    import cardmarket_seller as cm
    db.execute('BEGIN IMMEDIATE')
    try:
        previous = db.execute("SELECT other_count FROM fulfillment_orders WHERE channel='cardmarket' AND order_id=?",(oid,)).fetchone()
        if previous:
            managed = dict(db.execute("SELECT reference,card_id FROM fulfillment_manifest WHERE channel='cardmarket' AND order_id=?",(oid,)))
            source = state if state in ('bought','cancelled','canceled','unpaid') else 'unverified'
            _remember(db,'cardmarket','cardmarket',oid,'review',source,managed,previous[0],cm.WORKER)
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _has(db, table):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone())


def _param(params, key, default=''):
    value = params.get(key,default)
    if isinstance(value,list):
        value = value[0] if value else default
    if not isinstance(value,str):
        raise ledger.LedgerError('Invalid fulfillment request.')
    return value


def _group_id(p):
    group = _param(p,'group_id')
    if not GROUP_RE.fullmatch(group) or int(group.rsplit('/',1)[1]) > 2**63-1:
        raise ledger.LedgerError('Choose a fulfillment order.')
    return group


def _cte(db, group=None):
    # A matching number inside a free-text reference is never sufficient to join an order.
    # Exact reference+SKU membership from an authenticated source also identifies a
    # manually entered sale when the source confirms that precise unit later.
    # Cardmarket uses a dedicated actor reserved only for verified seller order/article sales.
    legacy = _has(db,'web_order_state')
    queued = _has(db,'shopify_order_queue')
    conflicts = _has(db,'order_conflicts') and _has(db,'conflict_resolutions')
    condition = ''
    args = []
    if group and group.startswith('sale/'):
        condition = ' AND s.sale_id=?'
        args.append(int(group.split('/')[1]))
    elif group:
        _,channel,order_id = group.split('/')
        condition = ' AND s.channel=? AND s.reference>=? AND s.reference<?'
        args.extend([channel,order_id+'/',order_id+'0'])
    available = 'COALESCE(o.provider,w.provider)' if legacy else 'o.provider'
    state = 'w.phase' if legacy else 'NULL'
    queue_test = 'COALESCE(j.pending>j.applied,0)' if queued else '0'
    legacy_join = 'LEFT JOIN web_order_state w ON w.channel=r.channel AND w.order_id=CAST(r.oid AS INTEGER)' if legacy else ''
    queue_join = 'LEFT JOIN shopify_order_queue j ON j.channel=r.channel AND j.order_id=CAST(r.oid AS INTEGER)' if queued else ''
    conflict_rows = """SELECT 1 FROM order_conflicts f LEFT JOIN conflict_resolutions z ON z.fingerprint=f.fingerprint
                       WHERE z.event_id IS NULL AND lower(f.channel)=t.channel AND """
    check_conflict = (f"""CASE WHEN t.is_order=1 THEN EXISTS({conflict_rows} f.reference>=t.oid||'/' AND f.reference<t.oid||'0')
                          ELSE EXISTS({conflict_rows} f.reference=t.reference) END""" if conflicts else '0')
    # In a grouped lookup with no filter, SQLite can cheaply scan the narrow sales table
    # without deserializing card snapshots. Only detail fetches unpack those snapshots.
    cte = f"""WITH raw AS (
        SELECT s.sale_id,s.card_id,lower(trim(s.channel)) channel,s.reference,s.actor_role,s.actor_id,s.sold_at,
               substr(s.reference,1,instr(s.reference,'/')-1) oid,substr(s.reference,instr(s.reference,'/')+1) line
        FROM fulfillment_sales s WHERE lower(trim(s.channel)) NOT IN ({','.join('?' for _ in LOCAL_CHANNELS)}){condition}
    ), typed AS (
        SELECT r.*,CASE WHEN r.oid<>'' AND r.line<>''
                   AND r.oid=CAST(CAST(r.oid AS INTEGER) AS TEXT) AND CAST(r.oid AS INTEGER)>0
                   AND (EXISTS(SELECT 1 FROM fulfillment_confirmed k WHERE k.channel=r.channel AND k.order_id=r.oid
                         AND k.reference=r.reference AND k.card_id=r.card_id)
                     OR (r.line=CAST(CAST(r.line AS INTEGER) AS TEXT) AND CAST(r.line AS INTEGER)>0
                         AND r.actor_role='system' AND ((r.actor_id='channel:'||r.channel AND {available} IN ('woo','shopify'))
                       OR (r.actor_id='system:cardmarket-seller' AND r.channel='cardmarket')))) THEN 1 ELSE 0 END is_order,
               {available} provider,o.status source_status,o.managed_count,o.other_count,o.event_id source_event,
               {state} web_phase,{queue_test} queued
        FROM raw r LEFT JOIN fulfillment_orders o ON o.channel=r.channel AND o.order_id=r.oid
        {legacy_join} {queue_join}
    ), units AS (
        SELECT t.*,CASE WHEN is_order=1 THEN 'order/'||channel||'/'||oid ELSE 'sale/'||t.sale_id END group_id,
          a.event_id archived,i.event_id included,p.event_id picked,d.event_id dispatched,
          EXISTS(SELECT 1 FROM events er WHERE er.kind='return_sale' AND json_extract(er.data,'$.sale_event_id')=t.sale_id) returned,
          {check_conflict} conflicted,
          CASE WHEN is_order=1 AND source_event IS NOT NULL THEN NOT EXISTS(SELECT 1 FROM fulfillment_manifest m
               WHERE m.channel=t.channel AND m.order_id=t.oid AND m.reference=t.reference AND m.card_id=t.card_id) ELSE 0 END mismatch
        FROM typed t LEFT JOIN fulfillment_stages a ON a.sale_id=t.sale_id AND a.step='archive'
        LEFT JOIN fulfillment_stages i ON i.sale_id=t.sale_id AND i.step='include'
        LEFT JOIN fulfillment_stages p ON p.sale_id=t.sale_id AND p.step='pick'
        LEFT JOIN fulfillment_stages d ON d.sale_id=t.sale_id AND d.step='dispatch'
    )"""
    return cte, list(LOCAL_CHANNELS)+args


def _summary_cte(db, active, group=None):
    cte, params = _cte(db,group)
    # A group is never silently declared ready if any previously unknown, handed-over,
    # returned, or archived unit coexists with newly arrived lines.
    cte += """, sums AS (
        SELECT group_id,channel,CASE WHEN is_order=1 THEN oid ELSE reference END reference,
            min(sale_id) first_sale,max(sale_id) last_sale,min(sold_at) sold_at,
            count(*) units,count(picked) picked,count(dispatched) dispatched,count(archived) archived,
            sum(CASE WHEN sale_id<=? AND included IS NULL AND archived IS NULL THEN 1 ELSE 0 END) legacy,
            sum(CASE WHEN archived IS NOT NULL AND (sale_id>=? OR picked IS NOT NULL OR included IS NOT NULL) THEN 1 ELSE 0 END) tracked_archive,
            sum(returned) returned,max(conflicted) conflicted,max(mismatch) mismatch,
            CASE WHEN is_order=1 THEN COALESCE(provider,'cardmarket') ELSE 'line' END provider,
            CASE WHEN is_order=1 THEN source_status END source_status,CASE WHEN is_order=1 THEN web_phase END web_phase,
            CASE WHEN is_order=1 THEN queued ELSE 0 END queued,
            CASE WHEN is_order=1 THEN managed_count END expected,CASE WHEN is_order=1 THEN other_count ELSE 0 END other_count
        FROM units GROUP BY group_id
    ), reasons AS (
        SELECT *,CASE
            WHEN returned>0 THEN 'A unit has a recorded physical return or refund.'
            WHEN conflicted=1 THEN 'An unresolved channel order conflict needs review.'
            WHEN queued=1 THEN 'A Shopify update is waiting for verification.'
            WHEN web_phase IS NOT NULL AND web_phase<>'posted' THEN 'The channel order is on hold, changed, cancelled or refunded.'
            WHEN source_status='review' THEN 'The channel reported a payment or fulfillment state requiring review.'
            WHEN mismatch=1 OR (expected IS NOT NULL AND expected<>units) THEN 'The paid units differ from the latest channel order lines.'
            WHEN dispatched>0 AND dispatched<units THEN 'The order changed after a recorded handover.'
            WHEN tracked_archive>0 THEN 'The historical archive includes a tracked paid unit. Review the original order and handover evidence.'
            WHEN archived>0 AND archived<units THEN 'The order changed after archival.'
            WHEN source_status IS NULL AND provider='cardmarket' AND legacy=0 AND archived+dispatched<units THEN 'Recover the Cardmarket seller order to verify its shipping state.'
            WHEN source_status IS NULL AND provider IN ('woo','shopify') AND legacy=0 AND archived+dispatched<units THEN 'Recover the channel order to verify its shipping state.'
            ELSE NULL END reason FROM sums
    ), decisions AS (
        SELECT *,CASE WHEN reason IS NOT NULL THEN 'review'
            WHEN dispatched=units THEN 'dispatched' WHEN source_status='external' THEN 'external'
            WHEN archived=units THEN 'archived' WHEN legacy>0 THEN 'older'
            WHEN picked=units THEN 'packed' WHEN picked>0 THEN 'picking' ELSE 'waiting' END status
        FROM reasons
    )"""
    cutoff = active['id'] if active else 2**63-1
    params.extend([cutoff,cutoff])
    return cte,params


def worklist(db, params):
    filter_by = _param(params,'filter','work')
    choices = {'work':('waiting','picking','packed'),'review':('review',),'older':('older',),
               'history':('dispatched','archived','external'),'all':()}
    if filter_by not in choices:
        raise ledger.LedgerError('Choose a fulfillment list.')
    q = _param(params,'q').strip()
    if len(q)>120:
        raise ledger.LedgerError('Search with up to 120 characters.')
    before = _param(params,'before')
    if before and (not re.fullmatch(r'[1-9][0-9]{0,18}',before) or int(before)>2**63-1):
        raise ledger.LedgerError('Invalid fulfillment page.')
    activation = _activation(db)
    cte,args = _summary_cte(db,activation)
    sql = ' SELECT * FROM decisions WHERE 1'
    if choices[filter_by]:
        sql += ' AND status IN ('+','.join('?' for _ in choices[filter_by])+')'
        args.extend(choices[filter_by])
    if q:
        sql += """ AND (instr(lower(channel),lower(?)) OR instr(lower(reference),lower(?))
            OR EXISTS(SELECT 1 FROM units u WHERE u.group_id=decisions.group_id AND u.card_id=upper(?)))"""
        args.extend([q,q,q])
    if before:
        sql += ' AND first_sale<?'
        args.append(int(before))
    rows = [dict(r) for r in db.execute(cte+sql+' ORDER BY first_sale DESC LIMIT 41',args)]
    return dict(activation=activation,items=rows[:40],before=rows[39]['first_sale'] if len(rows)>40 else None)


def paid_in_custody(db, location, *, group=None):
    """Paid copies still expected on site, including documented custody during financial review."""
    activation = _activation(db)
    if not activation:
        return []
    cte,params = _summary_cte(db,activation,group)
    # A refund notice, changed order, or pending verification can stop packing but cannot
    # establish that a copy left the store. Retain prior positive custody evidence until
    # actual handover, an upstream fulfillment report, or a posted physical return.
    rows = db.execute(cte+"""SELECT DISTINCT u.card_id FROM units u JOIN decisions d ON d.group_id=u.group_id
        JOIN cards c ON c.id=u.card_id WHERE c.status='sold' AND c.location IN (SELECT value FROM json_each(?)) AND (
          d.status IN ('waiting','picking','packed') OR (
            d.status IN ('review','older') AND u.dispatched IS NULL AND u.archived IS NULL AND NOT u.returned
            AND (u.sale_id>? OR u.included IS NOT NULL)
            AND (u.picked IS NOT NULL OR u.included IS NOT NULL OR u.is_order=0 OR u.actor_role<>'system'
              OR EXISTS(SELECT 1 FROM events e,json_each(e.data,'$.managed') m WHERE e.kind='fulfillment.source'
               AND json_extract(e.data,'$.channel')=u.channel AND json_extract(e.data,'$.order_id')=u.oid
               AND json_extract(e.data,'$.status')='open' AND json_extract(m.value,'$[0]')=u.reference
               AND json_extract(m.value,'$[1]')=u.card_id))
            AND (u.is_order=0 OR NOT EXISTS(SELECT 1 FROM events e,json_each(e.data,'$.managed') m WHERE e.kind='fulfillment.source'
               AND json_extract(e.data,'$.channel')=u.channel AND json_extract(e.data,'$.order_id')=u.oid
               AND json_extract(e.data,'$.status')='external' AND e.id>COALESCE(u.picked,u.included,0)
               AND json_extract(m.value,'$[0]')=u.reference AND json_extract(m.value,'$[1]')=u.card_id))
          )) ORDER BY u.card_id""",params+[shop_locations.matching(db,location),activation['id']])
    return [r[0] for r in rows]


def sold_copy_on_site(db, sku, sale_event, location):
    """Check the complete order for one sold slab without walking every paid order."""
    if not _activation(db):
        return False
    cte,params = _cte(db,'sale/'+str(sale_event))
    row = db.execute(cte+' SELECT group_id FROM units WHERE sale_id=? AND card_id=?',params+[sale_event,sku]).fetchone()
    return bool(row and sku in paid_in_custody(db,location,group=row['group_id']))


def _detail(db, group):
    active = _activation(db)
    cte, args = _summary_cte(db,active,group)
    summary = db.execute(cte+' SELECT * FROM decisions WHERE group_id=?',args+[group]).fetchone()
    if not summary:
        raise ledger.LedgerError('This paid fulfillment order is unavailable. Refresh the workbench.',404)
    base,args = _cte(db,group)
    units = [dict(r) for r in db.execute(base+"""
        SELECT u.sale_id,u.card_id,u.reference,u.sold_at,u.included,u.archived,u.picked,u.dispatched,u.returned,u.source_event,
               json_extract(e.data,'$.card.name') name,json_extract(e.data,'$.card.set_name') set_name,
               json_extract(e.data,'$.card.number') number,json_extract(e.data,'$.card.location') location,
               json_extract(e.data,'$.card.cert_number') cert_number
        FROM units u JOIN events e ON e.id=u.sale_id WHERE group_id=? ORDER BY u.sale_id""",args+[group])]
    history = []
    for row in db.execute(base+""" SELECT DISTINCT e.id,e.kind,e.data,e.created_at,e.actor_name
        FROM units u JOIN fulfillment_stages s ON s.sale_id=u.sale_id JOIN events e ON s.event_id=e.id
        WHERE u.group_id=? ORDER BY e.id""",args+[group]):
        d = json.loads(row['data'])
        history.append(dict(event_id=row['id'],action=row['kind'].split('.',1)[1],created_at=row['created_at'],
                            actor_name=row['actor_name'],card_id=d.get('card_id'),handover=d.get('handover'),
                            method=d.get('method'),tracking=d.get('tracking'),note=d.get('note')))
    summary = dict(summary)
    # The token protects the operator's reviewed membership and all shipping eligibility
    # signals, independently of unrelated register activity.
    delivery = None
    if group.startswith('order/') and units[0]['source_event']:
        source = db.execute('SELECT data FROM events WHERE id=?',(units[0]['source_event'],)).fetchone()
        delivery = json.loads(source['data']).get('delivery')
    last = db.execute("""SELECT id,data FROM events WHERE kind='fulfillment.postage'
        AND json_extract(data,'$.group_id')=? ORDER BY id DESC LIMIT 1""",(group,)).fetchone()
    measured = dict(json.loads(last['data']),event_id=last['id']) if last else None
    if measured:
        measured['membership_changed'] = measured.get('sale_ids') != [u['sale_id'] for u in units if not u['returned']]
    revision = ledger._digest([summary,[(u['sale_id'],u['source_event'],u['picked'],u['returned']) for u in units],
                               [v['event_id'] for v in history] + ([last['id']] if last else [])])
    return dict(group=summary,units=units,history=history,revision=revision,activation=active,delivery=delivery,postage_check=measured)


def detail(db, params):
    group = _group_id(params)
    # Multiple SELECTs must describe the same revision, including when other devices
    # are scanning or a provider callback arrives during the GET.
    if db.in_transaction:
        return _detail(db,group)
    db.execute('BEGIN')
    try:
        data = _detail(db,group)
        db.commit()
        return data
    except BaseException:
        db.rollback()
        raise


def work(db, actor, p, at):
    group = _group_id(p)
    data = _detail(db,group)
    info, units = data['group'], data['units']
    action = p.get('action')
    if action not in (*STAGES,'postage'):
        raise ledger.LedgerError('Choose a fulfillment action.')
    if not data['activation']:
        raise ledger.LedgerError('A manager must start fulfillment tracking.',409)
    if p.get('revision') != data['revision']:
        raise ledger.LedgerError('The order changed. Refresh and review the paid units again.',409)
    event = {'group_id':group,'sale_ids':[u['sale_id'] for u in units]}
    if action == 'postage':
        if info['status'] not in ('waiting','picking','packed') or p.get('handover') != 'carrier':
            raise ledger.LedgerError('Choose a paid order awaiting carrier dispatch.',409)
        delivery = data['delivery'] or {}
        if delivery.get('mode') == 'pickup':
            raise ledger.LedgerError('This order is for customer pickup.',409)
        country = parcel_rates.destination(p.get('country'))
        if delivery.get('country') and delivery['country'] != country:
            raise ledger.LedgerError('The destination differs from the paid order. Review the sales channel.',409)
        priced = parcel_rates.quote(db,country,p.get('weight_g'),domestic_source=p.get('domestic_source'),domestic_cents=p.get('domestic_cents'))
        if type(p.get('expected_cents')) is not int or p['expected_cents'] != priced['amount_cents'] or p.get('rate_revision') != priced['rate_revision']:
            raise ledger.LedgerError('The shipping quote changed. Review the current rate before recording.',409)
        charged = delivery.get('charged_cents')
        source = delivery.get('source')
        if charged is None and not delivery.get('charged_money') and p.get('charged_cents') is not None:
            charged = ledger._money(p,'charged_cents')
            source = 'Staff checked original receipt'
        measured = dict(group_id=group,sale_ids=[u['sale_id'] for u in units if not u['returned']],
                        **priced,charged_cents=charged,charge_source=source)
        if delivery.get('charged_money'):
            measured['charged_money'] = delivery['charged_money']
        event = ledger.append_admin_event(db,actor,'fulfillment.postage',measured,at=at)
        return dict(event_id=event,postage_check=measured)
    if action in ('include','archive'):
        if actor['role'] not in ('owner','manager'):
            raise ledger.LedgerError('A manager must review older sales.',403)
        if info['status'] != 'older':
            raise ledger.LedgerError('Choose an older sale with unknown handover.',409)
        earlier = [u['sale_id'] for u in units if u['sale_id']<data['activation']['id'] and not u['included'] and not u['archived']]
        if action=='archive' and len(earlier)!=len(units):
            raise ledger.LedgerError('This order also contains tracked paid units. Review its earlier copies before including them for picking.',409)
        event['sale_ids'] = earlier
        event['note'] = ledger._text(p,'note',required=True,limit=300)
    else:
        if info['status'] not in ('waiting','picking','packed'):
            raise ledger.LedgerError(info['reason'] or 'This order cannot be picked or handed over.',409)
        if action == 'pick':
            sku = ledger._text(p,'card_id',required=True).upper()
            unit = next((u for u in units if u['card_id']==sku),None)
            if unit is None:
                raise ledger.LedgerError('This copy does not belong to the selected paid order.',409)
            if unit['picked']:
                raise ledger.LedgerError('This copy has already been scanned for packing.',409)
            event.update(sale_ids=[unit['sale_id']],card_id=sku)
        else:
            if info['status'] != 'packed':
                raise ledger.LedgerError('Scan every paid copy for packing before handover.',409)
            handover = p.get('handover')
            if not isinstance(handover,str) or handover not in HANDOVER:
                raise ledger.LedgerError('Choose carrier dispatch, collection, or shop delivery.')
            method = ledger._text(p,'method',required=True,limit=80)
            tracking = ledger._text(p,'tracking',limit=120)
            if info['other_count'] and p.get('other_checked') is not True:
                raise ledger.LedgerError('Confirm the other channel lines have been checked before handover.')
            event.update(handover=handover,method=method,tracking=tracking,other_checked=bool(info['other_count']))
    eid = ledger.append_admin_event(db,actor,'fulfillment.'+action,event,at=at)
    return {'event_id':eid,'group_id':group,'action':action,'sale_ids':event['sale_ids']}


def verify(db):
    """Check the lookup indexes used by shipping against their immutable source events."""
    if not _has(db,'fulfillment_sales'):
        had_evidence = db.execute("SELECT 1 FROM events WHERE kind GLOB 'fulfillment.*' LIMIT 1").fetchone()
        return 'Fulfillment evidence is missing its index.' if had_evidence else None
    sales = """SELECT id,card_id,json_extract(data,'$.channel'),json_extract(data,'$.reference'),
               actor_id,actor_role,created_at FROM events WHERE kind='sell'"""
    stages = """SELECT j.value,substr(e.kind,13),e.id FROM events e,json_each(e.data,'$.sale_ids') j
        WHERE e.kind IN ('fulfillment.include','fulfillment.archive','fulfillment.pick','fulfillment.dispatch')"""
    confirmed = """SELECT json_extract(e.data,'$.channel'),json_extract(e.data,'$.order_id'),
                      json_extract(j.value,'$[0]'),json_extract(j.value,'$[1]'),min(e.id)
        FROM events e,json_each(e.data,'$.managed') j WHERE e.kind='fulfillment.source' GROUP BY 1,2,3,4"""
    for table,expected in (('fulfillment_sales',sales),('fulfillment_stages',stages),('fulfillment_confirmed',confirmed)):
        # Exact column comparison includes sale channel capitalization, identity, actor and time.
        stored = f'SELECT * FROM {table}'
        if db.execute(f'SELECT 1 FROM ({expected} EXCEPT {stored}) LIMIT 1').fetchone() or db.execute(
                f'SELECT 1 FROM ({stored} EXCEPT {expected}) LIMIT 1').fetchone():
            return 'Fulfillment sale or handover index differs from its ledger events.'
    activation = _activation(db)
    invalid = db.execute("""SELECT s.event_id FROM fulfillment_stages s JOIN events e ON e.id=s.event_id
        JOIN fulfillment_sales u ON u.sale_id=s.sale_id
        LEFT JOIN fulfillment_stages picked ON picked.sale_id=s.sale_id AND picked.step='pick'
        LEFT JOIN fulfillment_stages included ON included.sale_id=s.sale_id AND included.step='include'
        LEFT JOIN fulfillment_stages archived ON archived.sale_id=s.sale_id AND archived.step='archive'
        WHERE s.event_id<=? OR s.event_id<=u.sale_id OR e.actor_role NOT IN ('owner','manager','staff')
           OR (s.step IN ('include','archive') AND e.actor_role NOT IN ('owner','manager'))
           OR (s.step='pick' AND json_extract(e.data,'$.card_id') IS NOT u.card_id)
           OR (s.step='dispatch' AND (picked.event_id IS NULL OR picked.event_id>=s.event_id))
           OR (s.step IN ('pick','dispatch') AND (archived.event_id<s.event_id OR
                (u.sale_id<? AND (included.event_id IS NULL OR included.event_id>=s.event_id))))
        LIMIT 1""",(activation['id'] if activation else 2**63-1,activation['id'] if activation else 2**63-1)).fetchone()
    if invalid:
        return f'Fulfillment event {invalid[0]} lacks the required earlier custody evidence.'
    sql = """SELECT e.id,e.data,o.* FROM events e LEFT JOIN fulfillment_orders o
        ON o.channel=json_extract(e.data,'$.channel') AND o.order_id=json_extract(e.data,'$.order_id')
        WHERE e.kind='fulfillment.source' AND NOT EXISTS(SELECT 1 FROM events n
            WHERE n.kind='fulfillment.source' AND json_extract(n.data,'$.channel')=json_extract(e.data,'$.channel')
            AND json_extract(n.data,'$.order_id')=json_extract(e.data,'$.order_id') AND n.id>e.id)"""
    total = manifest_rows = 0
    for r in db.execute(sql):
        data = json.loads(r['data'])
        managed = data['managed']
        expected = (r['id'],data['provider'],data['status'],len(managed),data['other_count'],ledger._digest(data))
        stored = (r['event_id'],r['provider'],r['status'],r['managed_count'],r['other_count'],r['fingerprint'])
        if expected != stored:
            return 'Fulfillment channel order status differs from its ledger evidence.'
        rows = db.execute('SELECT reference,card_id FROM fulfillment_manifest WHERE channel=? AND order_id=? ORDER BY reference',
                          (r['channel'],r['order_id']))
        if [list(row) for row in rows] != managed:
            return 'Fulfillment channel lines differ from their ledger evidence.'
        total += 1
        manifest_rows += len(managed)
    if (db.execute('SELECT count(*) FROM fulfillment_orders').fetchone()[0] != total or
            db.execute('SELECT count(*) FROM fulfillment_manifest').fetchone()[0] != manifest_rows):
        return 'Fulfillment order index contains unrecorded evidence.'
    return None
