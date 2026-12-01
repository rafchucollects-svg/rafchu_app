"""Tie this register's seller stock and orders to one authenticated Cardmarket account."""
import hashlib
import json
import os
import re
import threading
import time

import ledger
from cardmarket_seller import SellerError, WORKER


SETTING = 'RAFCHU_REGISTER_CM_SELLER_ID'
_ID = re.compile(r'[1-9][0-9]{0,17}')
_CACHE_SECONDS = 300
_cache = {}
_cache_lock = threading.Lock()


def init_db(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS cm_seller_account (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            seller_id TEXT NOT NULL CHECK(length(seller_id) BETWEEN 1 AND 18
                AND seller_id NOT GLOB '*[^0-9]*' AND substr(seller_id,1,1)!='0'),
            event_id INTEGER NOT NULL UNIQUE REFERENCES events(id)
        );
        CREATE TRIGGER IF NOT EXISTS cm_account_insert_once BEFORE INSERT ON cm_seller_account
        WHEN EXISTS (SELECT 1 FROM cm_seller_account)
        BEGIN SELECT RAISE(ABORT, 'Cardmarket seller account is already pinned'); END;
        CREATE TRIGGER IF NOT EXISTS cm_account_no_update BEFORE UPDATE ON cm_seller_account
        BEGIN SELECT RAISE(ABORT, 'Cardmarket seller account is permanent'); END;
        CREATE TRIGGER IF NOT EXISTS cm_account_no_delete BEFORE DELETE ON cm_seller_account
        BEGIN SELECT RAISE(ABORT, 'Cardmarket seller account is permanent'); END;
    """)


def _numeric_id(value):
    if type(value) is int and 0 < value <= 999999999999999999:
        return str(value)
    if isinstance(value, str) and _ID.fullmatch(value):
        return value
    return None


def _expected():
    value = os.environ.get(SETTING)
    if value in (None, ''):
        return None
    expected = _numeric_id(value)
    if expected is None:
        raise SellerError(f'{SETTING} must be the positive numeric Cardmarket seller ID', 409)
    return expected


def _credential_key(client):
    parts = getattr(client, 'credentials', None)
    if type(parts) is tuple and len(parts) == 4 and all(isinstance(p, str) and p for p in parts):
        return hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode('ascii')).digest()
    return None


def probe(conn, client):
    """Read the authenticated ID, retaining only that ID and an expiring in-memory key."""
    key = _credential_key(client)
    if key is not None:
        with _cache_lock:
            cached = _cache.get(key)
            if cached and cached[0] > time.monotonic():
                return cached[1]
    data = client.request('GET', '/account')
    account = data.get('account') if isinstance(data, dict) else None
    seller = _numeric_id(account.get('idUser')) if isinstance(account, dict) else None
    if seller is None:
        raise SellerError('Cardmarket did not return the authenticated numeric seller ID', 502)
    if key is not None:
        with _cache_lock:
            if key not in _cache and len(_cache) >= 16:
                del _cache[min(_cache, key=lambda k: _cache[k][0])]
            _cache[key] = (time.monotonic() + _CACHE_SECONDS, seller)
    return seller


def _saved(conn):
    row = conn.execute('SELECT seller_id FROM cm_seller_account WHERE singleton=1').fetchone()
    return row[0] if row else None


def _history(conn):
    # Older releases introduced these tables in stages. Each query can stop at its first row.
    queries = {
        'cm_bindings': 'SELECT 1 FROM cm_bindings LIMIT 1',
        'cm_order_watch': 'SELECT 1 FROM cm_order_watch LIMIT 1',
        'cm_worker': 'SELECT 1 FROM cm_worker WHERE last_success IS NOT NULL LIMIT 1',
        'cm_bought_poll': 'SELECT 1 FROM cm_bought_poll WHERE last_success IS NOT NULL LIMIT 1',
        'sale_refs': "SELECT 1 FROM sale_refs WHERE channel='cardmarket' LIMIT 1",
        'order_conflicts': "SELECT 1 FROM order_conflicts WHERE lower(channel)='cardmarket' LIMIT 1",
        'web_order_state': "SELECT 1 FROM web_order_state WHERE channel='cardmarket' LIMIT 1",
        'fulfillment_orders': "SELECT 1 FROM fulfillment_orders WHERE channel='cardmarket' LIMIT 1",
    }
    present = {r[0] for r in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    return any(conn.execute(sql).fetchone() is not None for table, sql in queries.items() if table in present)


def _verify(conn, account_id):
    seller = _numeric_id(account_id)
    if seller is None:
        raise SellerError('A verified numeric Cardmarket seller ID is required', 409)
    expected = _expected()
    saved = _saved(conn)
    if (saved and saved != seller) or (expected and expected != seller):
        raise SellerError('Cardmarket seller ID differs from the register or its configured seller ID', 409)
    if saved is None and expected is None and _history(conn):
        raise SellerError(f'Set {SETTING} to the original seller ID before using existing Cardmarket records', 409)
    return seller, saved, expected


def check(conn, account_id):
    """Verify an authenticated identity before reading an article for a potential first bind."""
    return _verify(conn, account_id)[0]


def _allow_first_link(expected, actor, matched_bind, binding_transaction):
    if expected:
        return
    if not matched_bind:
        raise SellerError(f'Link the first verified Cardmarket article or set {SETTING} to enable seller orders', 409)
    if not isinstance(actor, dict) or actor.get('role') not in ('owner', 'manager'):
        raise SellerError('Manager access is required to link the Cardmarket seller', 403)
    if not binding_transaction:
        raise SellerError('The first seller link must be saved with the verified article', 409)


def permit(conn, account_id, *, actor=None, matched_bind=False):
    seller, saved, expected = _verify(conn, account_id)
    if saved:
        return seller
    own_transaction = not conn.in_transaction
    _allow_first_link(expected, actor, matched_bind, not own_transaction)
    if own_transaction:
        conn.execute('BEGIN IMMEDIATE')
    try:
        seller, saved, expected = _verify(conn, seller)
        if saved is None:
            _allow_first_link(expected, actor, matched_bind, not own_transaction)
            event = ledger.append_admin_event(conn, actor or WORKER, 'cardmarket.account_pinned',
                {'seller_id': seller, 'evidence': 'configured_id' if expected else 'verified_article'})
            conn.execute('INSERT INTO cm_seller_account(singleton,seller_id,event_id) VALUES(1,?,?)', (seller,event))
        if own_transaction:
            conn.commit()
    except BaseException:
        if own_transaction:
            conn.rollback()
        raise
    return seller


def check_order(order, account_id):
    seller = _numeric_id(account_id)
    if seller is None or not isinstance(order, dict):
        raise SellerError('Cardmarket returned invalid seller order evidence', 409)
    source = order.get('seller')
    if source is None:
        return
    if not isinstance(source, dict) or ('idUser' in source and _numeric_id(source['idUser']) != seller):
        raise SellerError('Order seller differs from the authenticated Cardmarket account', 409)


def ready(conn):
    """A background poll alone can never enroll a seller without a configured identity."""
    saved = _saved(conn)
    try:
        expected = _expected()
    except SellerError:
        return False
    return bool((saved or expected) and not (saved and expected and saved != expected))


def status(conn):
    saved = _saved(conn)
    try:
        expected = _expected()
    except SellerError as exc:
        return dict(seller_id=saved, state='blocked', error=str(exc))
    if saved and expected and saved != expected:
        return dict(seller_id=saved, state='blocked', error=f'{SETTING} differs from the seller already linked to this register')
    if saved or expected:
        return dict(seller_id=saved, state='pinned' if saved else 'awaiting_verification', error=None)
    if _history(conn):
        return dict(seller_id=None, state='blocked', error=f'Set {SETTING} to the original seller ID before using existing Cardmarket records')
    return dict(seller_id=None, state='awaiting_link', error=f'Link a verified Cardmarket article or set {SETTING} to enable seller sync')
