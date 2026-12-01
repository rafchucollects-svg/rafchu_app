"""Publish the daily Cardmarket guide as an indexed, read-only register sidecar."""
import fcntl
import json
import os
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path

from brand_settings import env

_bound_path = ContextVar('price_snapshot_path', default=None)
_COLUMNS = 'trend,low,reverse_trend,reverse_low,avg30'
_DAY = timedelta(days=1)


def path_for(db_path=None):
    configured = _bound_path.get() or env('PRICE_SNAPSHOT')
    if configured:
        return Path(configured)
    register = Path(db_path or env('DB') or Path(__file__).resolve().parent/'data'/'store.sqlite3')
    return register.with_name(register.stem + '.prices.sqlite3')


@contextmanager
def use_path(path):
    token = _bound_path.set(Path(path))
    try:
        yield
    finally:
        _bound_path.reset(token)


def _open(path):
    # The publisher replaces complete files. A reader keeps its opened generation until close.
    return sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro&immutable=1', uri=True)


def metadata(path, *, validate=False):
    """Read the publication date and size; optionally check a copied snapshot before publishing it."""
    import integrations
    if not Path(path).exists():
        return None
    with closing(_open(path)) as db:
        row = db.execute('SELECT as_of,products FROM guide_info').fetchone()
        if not row or type(row[1]) is not int or row[1] < 1:
            raise ValueError('Missing Cardmarket snapshot metadata.')
        integrations._date(row[0])
        if validate:
            db.execute('SELECT product_id,'+_COLUMNS+' FROM prices LIMIT 0')
            if (db.execute('PRAGMA quick_check').fetchall() != [('ok',)]
                    or db.execute('SELECT count(*) FROM prices').fetchone()[0] != row[1]):
                raise ValueError('Cardmarket snapshot integrity check failed.')
        return {'as_of': row[0], 'products': row[1]}


def lookup(product_id, *, path=None):
    """Return (source date, price fields or None), or None when the snapshot is unavailable."""
    import integrations
    try:
        with closing(_open(path or path_for())) as db:
            row = db.execute('SELECT as_of,product_id,'+_COLUMNS+
                             ' FROM guide_info LEFT JOIN prices ON product_id=?', (product_id,)).fetchone()
            if row:
                return integrations._date(row[0]), row[2:] if row[1] is not None else None
    except (sqlite3.Error, OSError, ValueError):
        return None


def for_products(path, products):
    """Supply the regular inventory importer with just its mapped rows from one publication."""
    from buy_in_quotes import GUIDE_FIELDS
    with closing(_open(path)) as db:
        as_of, = db.execute('SELECT as_of FROM guide_info').fetchone()
        rows = []
        for product in {str(value) for value in products}:
            row = db.execute('SELECT product_id,'+_COLUMNS+' FROM prices WHERE product_id=?',(product,)).fetchone()
            if row:
                rows.append(dict(idProduct=row[0], **dict(zip(GUIDE_FIELDS, row[1:]))))
    return json.dumps({'version': 1, 'createdAt': as_of, 'priceGuides': rows}, separators=(',', ':'))


def _build(path, data, previous, now):
    import buy_in_quotes
    import integrations
    if not isinstance(data,(bytes,str)) or len(data)>integrations.FEED_LIMIT:
        raise ValueError('Cardmarket guide exceeds the download limit or has invalid content.')
    if isinstance(data,bytes):
        data = data.decode('utf-8-sig')
    try:
        as_of, rows = buy_in_quotes._index_guide(data)
    except RecursionError:
        raise ValueError('Cardmarket guide nesting exceeds the supported depth.') from None
    if not now-timedelta(days=3) <= as_of <= now:
        raise ValueError('Cardmarket guide has a future date or is over three days old.')
    if previous:
        prior_date = integrations._date(previous['as_of'])
        if as_of < prior_date:
            raise ValueError('Cardmarket guide predates the locally stored publication.')
        if len(rows) < previous['products'] * 0.8:
            raise ValueError('Cardmarket guide lost over 20% of its products; retaining the previous guide.')
    quoted = False
    for product, prices in rows.items():
        if not 0 < product <= 999999999999:
            raise ValueError('Invalid Cardmarket product ID.')
        for amount in prices:
            if amount is not None:
                if type(amount) not in (int,float) or not 0 <= amount <= 100000000:
                    raise ValueError('Invalid amount in Cardmarket guide.')
                quoted = quoted or amount > 0
    if not quoted:
        raise ValueError('Cardmarket guide contains no prices.')
    if previous and as_of == prior_date:
        return dict(previous, status='unchanged')

    info = {'as_of': integrations._iso(as_of), 'products': len(rows)}
    with tempfile.TemporaryDirectory(dir=path.parent, prefix='.guide-') as scratch:
        candidate = Path(scratch)/'prices.sqlite3'
        with closing(sqlite3.connect(candidate)) as db, db:
            db.execute('CREATE TABLE guide_info (as_of TEXT NOT NULL, products INTEGER NOT NULL)')
            db.execute('INSERT INTO guide_info VALUES (?,?)', (info['as_of'],info['products']))
            db.execute('CREATE TABLE prices (product_id INTEGER PRIMARY KEY, trend NUMERIC, low NUMERIC, '
                       'reverse_trend NUMERIC, reverse_low NUMERIC, avg30 NUMERIC)')
            db.executemany('INSERT INTO prices VALUES (?,?,?,?,?,?)',
                           ((product, *prices) for product,prices in rows.items()))
        metadata(candidate, validate=True)
        candidate.chmod(0o600)
        os.replace(candidate, path)
    return dict(info, status='updated')


def refresh(path, *, read=None, force=False):
    """Refresh after the next daily release. Serialize publishers; failed reads retain the last guide."""
    import integrations
    path = Path(path)
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with path.with_name(path.name+'.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'status': 'busy'}
        previous = metadata(path)
        now = datetime.now(timezone.utc)
        if not force:
            if previous and now < integrations._date(previous['as_of']) + _DAY + timedelta(minutes=10):
                return dict(previous, status='current')
            lock.seek(0)
            retry = lock.read().split()
            if len(retry)==2 and retry[0].isdigit() and now.timestamp()<int(retry[0]):
                if retry[1]=='error' or previous:
                    return dict(previous or {}, status='waiting')
        # A terminated process will also back off before another download.
        def next_attempt(after_seconds, reason):
            lock.seek(0)
            lock.truncate()
            lock.write(f'{int(time.time())+after_seconds} {reason}')
            lock.flush()
        next_attempt(300,'error')
        result = _build(path, read() if read else integrations._read_feed('cardmarket'), previous, now)
        next_attempt(3600,'ok')
        return result
