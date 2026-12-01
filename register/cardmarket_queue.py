"""Maintain an indexed publication target for each individually linked seller article."""
import time


def init_db(db):
    with db:
        db.execute('BEGIN IMMEDIATE')
        columns={row[1] for row in db.execute('PRAGMA table_info(cm_bindings)')}
        if 'target_version' not in columns:
            db.execute('ALTER TABLE cm_bindings ADD COLUMN target_version INTEGER NOT NULL DEFAULT 0')
            db.execute('ALTER TABLE cm_bindings ADD COLUMN available INTEGER NOT NULL DEFAULT 1 CHECK(available IN (0,1))')
            db.execute("""UPDATE cm_bindings SET target_version=COALESCE(
                (SELECT MAX(id) FROM outbox WHERE card_id=cm_bindings.card_id),0),
                available=COALESCE((SELECT status='in_stock' FROM cards WHERE id=cm_bindings.card_id),0)""")
            db.execute('UPDATE cm_bindings SET retry_at=0 WHERE attempted_version<target_version')
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='cm_stock_target_v2'").fetchone():
            for trigger in ('cm_bound_target','cm_resumed_target','cm_stock_target'):
                db.execute('DROP TRIGGER IF EXISTS ' + trigger)
            # The outbox has the case-specific availability for old and new card schemas.
            eligible = "(json_extract(payload,'$.status')='in_stock' AND json_extract(payload,'$.service_listing_review') IS NULL)"
            db.execute(f"""UPDATE cm_bindings SET available=COALESCE((SELECT {eligible} FROM outbox
                WHERE id=cm_bindings.target_version AND card_id=cm_bindings.card_id),0)""")
            refresh = f"""UPDATE cm_bindings SET target_version=COALESCE((SELECT MAX(id) FROM outbox
                    WHERE card_id=NEW.card_id),0),available=COALESCE((SELECT {eligible} FROM outbox
                    WHERE card_id=NEW.card_id ORDER BY id DESC LIMIT 1),0),retry_at=0 WHERE article_id=NEW.article_id;"""
            db.execute('CREATE TRIGGER cm_bound_target_v2 AFTER INSERT ON cm_bindings BEGIN '+refresh+' END')
            db.execute('CREATE TRIGGER cm_resumed_target_v2 AFTER UPDATE OF active ON cm_bindings '
                       'WHEN NEW.active=1 AND OLD.active=0 BEGIN '+refresh+' END')
            db.execute("""CREATE TRIGGER cm_stock_target_v2 AFTER INSERT ON outbox
                WHEN EXISTS(SELECT 1 FROM cm_bindings WHERE card_id=NEW.card_id AND active=1)
                BEGIN UPDATE cm_bindings SET target_version=NEW.id,
                    available=(json_extract(NEW.payload,'$.status')='in_stock' AND
                               json_extract(NEW.payload,'$.service_listing_review') IS NULL),
                    retry_at=0 WHERE card_id=NEW.card_id AND active=1 AND target_version<NEW.id; END""")
        # A previous worker can finish its older price request after a sale has superseded it.
        db.execute("""CREATE TRIGGER IF NOT EXISTS cm_newer_target_ready AFTER UPDATE OF retry_at,attempted_version ON cm_bindings
            WHEN NEW.active=1 AND NEW.retry_at>0 AND NEW.attempted_version<NEW.target_version
            BEGIN UPDATE cm_bindings SET retry_at=0 WHERE article_id=NEW.article_id; END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS cm_keep_newer_receipt BEFORE UPDATE OF version,attempted_version ON cm_bindings
            WHEN NEW.version<OLD.version OR NEW.attempted_version<OLD.attempted_version
            BEGIN SELECT RAISE(IGNORE); END""")
        db.execute('CREATE INDEX IF NOT EXISTS cm_changed_articles ON cm_bindings(available,retry_at,target_version,article_id) '
                   'WHERE active=1 AND version<target_version')
        db.execute('CREATE INDEX IF NOT EXISTS cm_scheduled_articles ON cm_bindings(available,max(retry_at,inspect_at),article_id) '
                   'WHERE active=1 AND version>=target_version')
        db.execute('CREATE INDEX IF NOT EXISTS cm_unconfirmed_articles ON cm_bindings(article_id) '
                   'WHERE active=1 AND (version<target_version OR error IS NOT NULL)')
        db.execute('CREATE INDEX IF NOT EXISTS cm_article_errors ON cm_bindings(card_id) WHERE active=1 AND error IS NOT NULL')


def due(db, maximum=6):
    now=time.time()
    rows=[]
    # Unsent withdrawals receive first turn. Each indexed scan stops at the remaining batch size.
    for changed,available in ((True,0),(True,1),(False,0),(False,1)):
        predicate = 'version<target_version AND retry_at<=?' if changed else 'version>=target_version AND max(retry_at,inspect_at)<=?'
        ordering = 'retry_at,target_version,article_id' if changed else 'max(retry_at,inspect_at),article_id'
        rows.extend(db.execute('SELECT *,target_version AS target FROM cm_bindings WHERE active=1 AND available=? AND '
                               +predicate+' ORDER BY '+ordering+' LIMIT ?',(available,now,maximum-len(rows))))
        if len(rows)>=maximum:
            break
    return rows
