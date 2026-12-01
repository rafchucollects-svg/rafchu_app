"""Index the latest stock snapshot and coalesce pending versions per outbound channel."""
import time
import uuid


_BATCH = 256
_UPSERT = """INSERT INTO publication_jobs(channel,card_id,version,priority) VALUES(?,?,?,?)
    ON CONFLICT(channel,card_id) DO UPDATE SET version=excluded.version,priority=excluded.priority
    WHERE excluded.version>publication_jobs.version"""
_BOUND = """ AND EXISTS(SELECT 1 FROM shopify_bindings b WHERE b.channel=:channel AND b.shop=:scope
    AND b.card_id=h.card_id AND b.active=1)"""
_STATE = """SELECT COALESCE((SELECT version FROM publication_cursors WHERE channel=:channel AND scope=:scope),0) AS seen,
    COALESCE((SELECT MAX(version) FROM publication_heads),0) AS newest"""


def init_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS publication_heads(
            card_id TEXT PRIMARY KEY,version INTEGER NOT NULL UNIQUE REFERENCES outbox(id),priority INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS publication_cursors(
            channel TEXT PRIMARY KEY,scope TEXT NOT NULL,version INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS publication_jobs(
            channel TEXT NOT NULL,card_id TEXT NOT NULL,version INTEGER NOT NULL REFERENCES outbox(id),
            priority INTEGER NOT NULL,PRIMARY KEY(channel,card_id));
        CREATE INDEX IF NOT EXISTS publication_first_job ON publication_jobs(channel,priority,version);
        CREATE INDEX IF NOT EXISTS publication_last_success ON channel_delivery(channel,last_success);
        CREATE INDEX IF NOT EXISTS publication_latest_error ON channel_delivery(channel,attempted DESC) WHERE error IS NOT NULL;
        CREATE INDEX IF NOT EXISTS publication_active_bindings ON shopify_bindings(channel,shop,card_id) WHERE active=1;
    """)
    with db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='publication_new_snapshot'").fetchone():
            # Install and backfill under one lock so writes from an older worker cannot fall between them.
            db.execute("""INSERT OR REPLACE INTO publication_heads(card_id,version,priority)
                SELECT o.card_id,o.id,CASE WHEN json_extract(o.payload,'$.status')='in_stock' THEN 1 ELSE 0 END
                FROM (SELECT MAX(id) AS id FROM outbox GROUP BY card_id) latest JOIN outbox o ON o.id=latest.id""")
            db.execute("""CREATE TRIGGER publication_new_snapshot AFTER INSERT ON outbox BEGIN
                INSERT INTO publication_heads(card_id,version,priority)
                    VALUES(NEW.card_id,NEW.id,CASE WHEN json_extract(NEW.payload,'$.status')='in_stock' THEN 1 ELSE 0 END)
                    ON CONFLICT(card_id) DO UPDATE SET version=excluded.version,priority=excluded.priority
                    WHERE excluded.version>publication_heads.version; END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS publication_acknowledged AFTER UPDATE OF delivered ON channel_delivery
            WHEN NEW.delivered>OLD.delivered BEGIN
                DELETE FROM publication_jobs WHERE channel=NEW.channel AND card_id=NEW.card_id AND version<=NEW.delivered; END""")
        # A restored or invalidated acknowledgement must requeue the matching head even if its cursor has passed.
        db.execute("""CREATE TRIGGER IF NOT EXISTS publication_receipt_rewound AFTER UPDATE OF delivered ON channel_delivery
            WHEN NEW.delivered<OLD.delivered BEGIN
                INSERT INTO publication_jobs(channel,card_id,version,priority)
                    SELECT s.channel,h.card_id,h.version,h.priority FROM publication_cursors s JOIN publication_heads h
                    ON h.card_id=NEW.card_id WHERE s.channel=NEW.channel AND NEW.delivered<h.version
                    AND (s.scope='' OR EXISTS(SELECT 1 FROM shopify_bindings b WHERE b.channel=s.channel AND b.shop=s.scope
                        AND b.card_id=h.card_id AND b.active=1))
                    ON CONFLICT(channel,card_id) DO UPDATE SET version=excluded.version,priority=excluded.priority; END""")
        # Older processes can bind a copy after the new queue has passed its stock
        # version. Tie this invalidation to the binding write in either binary.
        enqueue_binding = """INSERT INTO publication_jobs(channel,card_id,version,priority)
            SELECT NEW.channel,h.card_id,h.version,h.priority FROM publication_heads h
            WHERE h.card_id=NEW.card_id AND NEW.active=1 AND EXISTS(SELECT 1 FROM publication_cursors
                WHERE channel=NEW.channel AND scope=NEW.shop)
            ON CONFLICT(channel,card_id) DO UPDATE SET version=excluded.version,priority=excluded.priority;"""
        remove_binding = """DELETE FROM publication_jobs WHERE OLD.active=1 AND channel=OLD.channel
            AND card_id=OLD.card_id AND EXISTS(SELECT 1 FROM publication_cursors
                WHERE channel=OLD.channel AND scope=OLD.shop);"""
        db.execute("""CREATE TRIGGER IF NOT EXISTS publication_binding_created AFTER INSERT ON shopify_bindings
            BEGIN """+enqueue_binding+" END")
        db.execute("""CREATE TRIGGER IF NOT EXISTS publication_binding_changed
            AFTER UPDATE OF active,shop,channel,card_id,inventory_item_id,location_id ON shopify_bindings
            BEGIN """+remove_binding+enqueue_binding+" END")
        db.execute("""CREATE TRIGGER IF NOT EXISTS publication_binding_removed AFTER DELETE ON shopify_bindings
            BEGIN """+remove_binding+" END")


def _params(channel, config):
    scope = config['shop'] if config and config.get('type')=='shopify' else ''
    return {'channel':channel,'scope':scope}


def pending_count(db, channel, config):
    """Count materialized and newly changed copies in one read-only snapshot."""
    params = _params(channel,config)
    binding = _BOUND if params['scope'] else ''
    return db.execute("""WITH cursor AS (SELECT COALESCE((SELECT version FROM publication_cursors
            WHERE channel=:channel AND scope=:scope),0) AS seen)
        SELECT (SELECT COUNT(*) FROM publication_jobs j CROSS JOIN publication_heads h
            ON h.card_id=j.card_id AND h.version=j.version
            LEFT JOIN channel_delivery d ON d.channel=j.channel AND d.card_id=j.card_id
            WHERE j.channel=:channel AND j.version<=(SELECT seen FROM cursor) AND j.version>COALESCE(d.delivered,0)"""+
            binding+""") + (SELECT COUNT(*) FROM publication_heads h
            LEFT JOIN channel_delivery d ON d.channel=:channel AND d.card_id=h.card_id
            WHERE h.version>(SELECT seen FROM cursor) AND h.version>COALESCE(d.delivered,0)"""+binding+")",params).fetchone()[0]


def _sync_batch(db, params, seen, newest, binding):
    # Put scope in the projection so LIMIT bounds heads examined, even when 99% are unbound.
    has_bindings = not binding or db.execute("""SELECT 1 FROM shopify_bindings
        WHERE channel=:channel AND shop=:scope AND active=1 LIMIT 1""",params).fetchone()
    rows = []
    if has_bindings:
        rows = db.execute("""SELECT h.card_id,h.version,h.priority,COALESCE(d.delivered,0) AS delivered,
            (1"""+binding+""") AS eligible FROM publication_heads h
            LEFT JOIN channel_delivery d ON d.channel=:channel AND d.card_id=h.card_id
            WHERE h.version>:seen ORDER BY h.version LIMIT :batch""",dict(params,seen=seen,batch=_BATCH)).fetchall()
    channel,scope = params['channel'],params['scope']
    if not seen:
        old = db.execute('SELECT scope FROM publication_cursors WHERE channel=?',(channel,)).fetchone()
        if old and old['scope']!=scope:
            db.execute('DELETE FROM publication_jobs WHERE channel=?',(channel,))
    db.executemany(_UPSERT,((channel,r['card_id'],r['version'],r['priority'])
                            for r in rows if r['eligible'] and r['version']>r['delivered']))
    through = rows[-1]['version'] if len(rows)==_BATCH else newest
    db.execute("""INSERT INTO publication_cursors VALUES(?,?,?) ON CONFLICT(channel)
        DO UPDATE SET scope=excluded.scope,version=excluded.version""",(channel,scope,through))
    return through


def _ready(db, params, binding):
    return db.execute("""SELECT o.*,COALESCE(d.failures,0) AS failures FROM publication_jobs j
        CROSS JOIN publication_heads h ON h.card_id=j.card_id AND h.version=j.version
        CROSS JOIN outbox o ON o.id=j.version AND o.card_id=j.card_id
        LEFT JOIN channel_delivery d ON d.channel=j.channel AND d.card_id=j.card_id
        WHERE j.channel=:channel AND j.version>COALESCE(d.delivered,0) AND COALESCE(d.lease_until,0)<=:now
        AND (COALESCE(d.next_at,0)<=:now OR d.attempted<j.version)"""+binding+
        " ORDER BY j.priority,j.version LIMIT 1",params).fetchone()


def claim(db, channel, config):
    params = _params(channel,config)
    binding = _BOUND if params['scope'] else ''
    seen,newest = db.execute(_STATE,params).fetchone()
    if seen==newest and not _ready(db,dict(params,now=time.time()),binding):
        return None
    while True:
        with db:
            db.execute('BEGIN IMMEDIATE')
            seen,newest = db.execute(_STATE,params).fetchone()
            if seen<newest and _sync_batch(db,params,seen,newest,binding)<newest:
                continue  # Release this write lock before materializing the next bounded batch.
            now = time.time()
            row = _ready(db,dict(params,now=now),binding)
            if row is None:
                return None
            token = uuid.uuid4().hex
            db.execute("""INSERT INTO channel_delivery(channel,card_id,attempted,lease,lease_until) VALUES(?,?,?,?,?)
                ON CONFLICT(channel,card_id) DO UPDATE SET attempted=excluded.attempted,
                lease=excluded.lease,lease_until=excluded.lease_until""",(channel,row['card_id'],row['id'],token,now+180))
            return row,token
