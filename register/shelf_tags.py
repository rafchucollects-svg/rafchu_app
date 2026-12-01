"""Pair reusable shelf displays with individual stock copies and queue their current prices."""
import time
import uuid

import ledger
import picksmart


# The child process has a hard write deadline. Allow time for it to exit before
# another server can take over a claim abandoned by a crashed worker.
_LEASE_SECONDS = picksmart.WRITE_TIMEOUT + 60


def init_db(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS shelf_tags (
            tag_id TEXT PRIMARY KEY NOT NULL,
            card_id TEXT UNIQUE REFERENCES cards(id),
            version INTEGER NOT NULL DEFAULT 1,
            sent_version INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt REAL NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            claim TEXT, lease_until REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS shelf_bind_requests (
            actor_id TEXT NOT NULL, request_key TEXT NOT NULL,
            tag_id TEXT NOT NULL, card_id TEXT NOT NULL,
            PRIMARY KEY(actor_id,request_key)
        );
        CREATE TRIGGER IF NOT EXISTS shelf_card_changed
        AFTER UPDATE OF status, price_cents, name, kind, condition, grading_company, grade ON cards
        WHEN OLD.status IS NOT NEW.status OR OLD.price_cents IS NOT NEW.price_cents
            OR OLD.name IS NOT NEW.name OR OLD.kind IS NOT NEW.kind
            OR OLD.condition IS NOT NEW.condition OR OLD.grading_company IS NOT NEW.grading_company
            OR OLD.grade IS NOT NEW.grade
        BEGIN
            UPDATE shelf_tags SET card_id=CASE WHEN NEW.status='in_stock' THEN NEW.id END,
                version=version+1, attempts=0, next_attempt=0, last_error=''
            WHERE card_id=NEW.id;
        END;
    """)


_DISPLAY_ROWS = """SELECT t.tag_id,t.card_id,t.version,t.sent_version,t.last_error,
    c.name,c.price_cents,c.kind,c.condition,c.grading_company,c.grade,
    CASE WHEN t.version=t.sent_version THEN 'sent' WHEN t.last_error<>'' THEN 'retrying'
        ELSE 'pending' END AS status
    FROM shelf_tags t LEFT JOIN cards c ON c.id=t.card_id"""


def overview(conn):
    """Show the desired display contents and the result of the last hardware delivery."""
    return {"tags": [dict(row) for row in conn.execute(_DISPLAY_ROWS + " ORDER BY t.tag_id")]}


def bind(conn, card_id, tag_id, *, actor_id=None, key=None):
    if not isinstance(card_id, str) or not card_id.strip():
        raise ledger.LedgerError("Scan an inventory copy first.")
    card_id = card_id.strip().upper()
    try:
        tag_id = picksmart.normalize_tag_id(tag_id)
    except ValueError as exc:
        raise ledger.LedgerError(str(exc)) from exc
    if key is not None and (not isinstance(key, str) or not key.strip() or len(key) > 160
                            or not isinstance(actor_id, str) or not actor_id.strip()):
        raise ledger.LedgerError("A staff account and a valid request key are required.")

    conn.execute("BEGIN IMMEDIATE")
    try:
        prior = None
        if key is not None:
            prior = conn.execute("SELECT tag_id,card_id FROM shelf_bind_requests WHERE actor_id=? AND request_key=?",
                                 (actor_id, key)).fetchone()
        if prior:
            if prior['tag_id'] != tag_id or prior['card_id'] != card_id:
                raise ledger.LedgerError("This request key was already used for another shelf pairing.", 409)
        else:
            card = ledger.get_card(conn, card_id)
            if card['status'] != 'in_stock':
                raise ledger.LedgerError("Only an in-stock copy can be paired with a shelf tag.", 409)
            conn.execute("""UPDATE shelf_tags SET card_id=NULL,version=version+1,
                attempts=0,next_attempt=0,last_error='' WHERE card_id=? AND tag_id<>?""", (card_id, tag_id))
            conn.execute("""INSERT INTO shelf_tags(tag_id,card_id) VALUES(?,?)
                ON CONFLICT(tag_id) DO UPDATE SET card_id=excluded.card_id,version=version+1,
                attempts=0,next_attempt=0,last_error='' WHERE shelf_tags.card_id IS NOT excluded.card_id""",
                         (tag_id, card_id))
            if key is not None:
                conn.execute("INSERT INTO shelf_bind_requests(actor_id,request_key,tag_id,card_id) VALUES(?,?,?,?)",
                             (actor_id, key, tag_id, card_id))
        result = overview(conn)
        conn.commit()
        return result
    except BaseException:
        conn.rollback()
        raise


def next_delivery(conn):
    """Lease one hardware write, including its immutable price snapshot, across processes."""
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(_DISPLAY_ROWS + """ WHERE t.version>t.sent_version
            AND t.next_attempt<=? AND t.lease_until<=?
            ORDER BY (t.card_id IS NOT NULL),t.next_attempt,t.tag_id LIMIT 1""", (now, now)).fetchone()
        job = None
        if row:
            claim = uuid.uuid4().hex
            conn.execute("UPDATE shelf_tags SET claim=?,lease_until=? WHERE tag_id=?",
                         (claim, now + _LEASE_SECONDS, row['tag_id']))
            card = None
            if row['card_id']:
                cents = row['price_cents']
                detail = row['condition'] if row['kind'] == 'raw' else ' '.join(
                    value for value in (row['grading_company'], row['grade']) if value)
                card = {'price': f'€{cents // 100}.{cents % 100:02d}', 'name': row['name'], 'detail': detail}
            job = dict(tag_id=row['tag_id'], version=row['version'], claim=claim, card=card)
        conn.commit()
        return job
    except BaseException:
        conn.rollback()
        raise


def finish_delivery(conn, job, error=None):
    """Release the claim. Only credit a result for the current version and claim."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT version,attempts FROM shelf_tags WHERE tag_id=? AND claim=?",
                           (job['tag_id'], job['claim'])).fetchone()
        if row:
            if row['version'] == job['version']:
                if error is None:
                    conn.execute("UPDATE shelf_tags SET sent_version=version,attempts=0,next_attempt=0,last_error='' WHERE tag_id=?",
                                 (job['tag_id'],))
                else:
                    delay = min(300, 5 * 2 ** min(row['attempts'], 6))
                    conn.execute("UPDATE shelf_tags SET attempts=attempts+1,next_attempt=?,last_error=? WHERE tag_id=?",
                                 (time.time() + delay, str(error)[:500] or 'Shelf tag write failed.', job['tag_id']))
            conn.execute("UPDATE shelf_tags SET claim=NULL,lease_until=0 WHERE tag_id=?", (job['tag_id'],))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
