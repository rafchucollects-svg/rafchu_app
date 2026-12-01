"""Sync explicitly bound individual listings in an approved Cardmarket seller account."""
import base64
import hashlib
import hmac
import json
import re
import sqlite3
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal, DecimalException

from brand_settings import env
import ledger
import channel_service_review


BASE = "https://apiv2.cardmarket.com/ws/v2.0/output.json"
AUTH_FIELDS = ("CM_APP_TOKEN", "CM_APP_SECRET", "CM_ACCESS_TOKEN", "CM_ACCESS_SECRET")
AUTH_KEYS = tuple("RAFCHU_REGISTER_" + field for field in AUTH_FIELDS)
WORKER = dict(id="system:cardmarket-seller", name="Cardmarket seller", role="system")
MARKER = re.compile(r"\[(" + ledger.SKU_PATTERN + r")\]")


class SellerError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def init_db(conn):
    import cardmarket_account
    import cardmarket_queue
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS cm_bindings (
            article_id TEXT PRIMARY KEY, card_id TEXT NOT NULL REFERENCES cards(id),
            active INTEGER NOT NULL, version INTEGER NOT NULL DEFAULT 0, last_success TEXT,
            error TEXT, retry_at REAL NOT NULL DEFAULT 0, inspect_at REAL NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS cm_one_listing ON cm_bindings(card_id) WHERE active=1;
        CREATE INDEX IF NOT EXISTS cm_binding_evidence ON events(json_extract(data,'$.article_id'),id)
            WHERE kind='cardmarket.bind';
        CREATE TABLE IF NOT EXISTS cm_worker (
            id INTEGER PRIMARY KEY CHECK(id=1), lease_until REAL NOT NULL DEFAULT 0, lease TEXT,
            poll_at REAL NOT NULL DEFAULT 0, page INTEGER NOT NULL DEFAULT 1,
            last_success TEXT, error TEXT
        );
        INSERT OR IGNORE INTO cm_worker(id) VALUES(1);
        CREATE TABLE IF NOT EXISTS cm_bought_poll(
            id INTEGER PRIMARY KEY CHECK(id=1),poll_at REAL NOT NULL DEFAULT 0,page INTEGER NOT NULL DEFAULT 1,
            last_success TEXT,error TEXT
        );
        INSERT OR IGNORE INTO cm_bought_poll(id) VALUES(1);
        CREATE TABLE IF NOT EXISTS cm_order_watch(
            order_id TEXT PRIMARY KEY,next_at REAL NOT NULL,failures INTEGER NOT NULL DEFAULT 0,error TEXT
        );
        CREATE INDEX IF NOT EXISTS cm_watch_due ON cm_order_watch(next_at,order_id);
    """)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if 'attempted_version' not in {r[1] for r in conn.execute('PRAGMA table_info(cm_bindings)')}:
            conn.execute('ALTER TABLE cm_bindings ADD COLUMN attempted_version INTEGER NOT NULL DEFAULT 0')
        worker_columns={r[1] for r in conn.execute('PRAGMA table_info(cm_worker)')}
        if 'scope_error' not in worker_columns:
            conn.execute('ALTER TABLE cm_worker ADD COLUMN scope_error TEXT')
        if 'scope_retry_at' not in worker_columns:
            conn.execute('ALTER TABLE cm_worker ADD COLUMN scope_retry_at REAL NOT NULL DEFAULT 0')
    cardmarket_account.init_db(conn)
    cardmarket_queue.init_db(conn)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _credentials():
    return tuple(env(field, "") for field in AUTH_FIELDS)


def _encode(value):
    return urllib.parse.quote(str(value), safe="~-._")


def _oauth(method, url, credentials, nonce, timestamp):
    key, secret, access, token_secret = credentials
    params = dict(oauth_consumer_key=key, oauth_token=access, oauth_nonce=nonce,
                  oauth_timestamp=str(timestamp), oauth_signature_method="HMAC-SHA1", oauth_version="1.0")
    normalized = "&".join(f"{_encode(k)}={_encode(v)}" for k, v in sorted(params.items()))
    base = "&".join(_encode(x) for x in (method, url, normalized)).encode("ascii")
    signing_key = (_encode(secret) + "&" + _encode(token_secret)).encode("ascii")
    params["oauth_signature"] = base64.b64encode(hmac.new(signing_key, base, hashlib.sha1).digest()).decode()
    return 'OAuth realm="' + url + '", ' + ", ".join(f'{k}="{_encode(v)}"' for k, v in sorted(params.items()))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self):
        self.credentials = _credentials()
        if not all(self.credentials):
            raise SellerError("Configure the four Cardmarket seller credentials on the store server", 409)
        self.opener = urllib.request.build_opener(_NoRedirect())

    def request(self, method, path, data=None, missing=False):
        url = BASE + path
        headers = {"Authorization": _oauth(method, url, self.credentials, uuid.uuid4().hex, int(time.time())),
                   "Accept": "application/json", "User-Agent": "Rafchu-Register-Inventory/1"}
        body = None
        if data is not None:
            root = ET.Element("request")
            elem = ET.SubElement(root, "article")
            for key, value in data.items():
                ET.SubElement(elem, key).text = str(value)
            body = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            headers["Content-Type"] = "application/xml; charset=utf-8"
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=12) as response:
                if response.status == 204:
                    return None
                raw = response.read(8_000_001)
        except urllib.error.HTTPError as exc:
            if missing and exc.code == 404:
                return None
            raise SellerError(f"Cardmarket returned HTTP {exc.code}", 502) from None
        except (OSError, TimeoutError) as exc:
            raise SellerError(f"Cardmarket connection failed ({type(exc).__name__})", 502) from None
        if len(raw) > 8_000_000:
            raise SellerError("Cardmarket response exceeds the supported size", 502)
        if not raw and method in ("PUT", "DELETE"):
            return None
        try:
            result = json.loads(raw, parse_float=Decimal)
            if not isinstance(result, dict) or result.get("error"):
                raise ValueError()
            return result
        except (ValueError, UnicodeError, RecursionError):
            raise SellerError("Cardmarket returned an unexpected response", 502) from None


def _entity_list(data, field, *, inspect_each=False):
    if data is None:
        return []
    if not isinstance(data,dict):
        raise SellerError(f"Cardmarket response has an invalid {field} collection",502)
    value = data.get(field)
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list) and (inspect_each or all(isinstance(x, dict) for x in value)):
        return value
    raise SellerError(f"Cardmarket response has an invalid {field} field", 502)


def _article(client, article_id):
    data = client.request("GET", "/stock/article/" + article_id, missing=True)
    articles = _entity_list(data, "article")
    if not articles:
        return None
    if len(articles) != 1 or str(articles[0].get("idArticle")) != article_id:
        raise SellerError("Cardmarket returned a different seller article", 409)
    return articles[0]


def _identifier(value):
    value = str(value)
    if not re.fullmatch(r"[1-9][0-9]{0,17}", value):
        raise SellerError("Enter a positive numeric Cardmarket ID")
    return value


def _cents(value):
    try:
        money = Decimal(str(value)) * 100
        if not money.is_finite() or not 0 < money <= 999999999999 or money != money.to_integral_value():
            raise ValueError()
        return int(money)
    except (DecimalException, ValueError, OverflowError):
        raise SellerError("Cardmarket article has an invalid EUR price", 409) from None


def _matches(article, card):
    marks = MARKER.findall(str(article.get("comments", "")))
    if marks != [card["id"]]:
        raise SellerError(f"Listing comments must contain the single inventory marker [{card['id']}]", 409)
    if not card["cardmarket_id"] or str(article.get("idProduct")) != card["cardmarket_id"]:
        raise SellerError("Listing product ID differs from the card's catalog mapping", 409)
    if str(article.get("count")) != "1" or article.get("currencyCode") != "EUR":
        raise SellerError("Link one single-copy EUR listing per inventory label", 409)


def bind(conn, actor, payload, client=None):
    import cardmarket_account as account
    if actor["role"] not in ("owner", "manager"):
        raise SellerError("Manager access is required", 403)
    article_id = _identifier(payload.get("article_id"))
    card = ledger.get_card(conn, payload.get("card_id"))
    if card["kind"] not in ("raw", "graded"):
        raise SellerError("This listing connector requires a card with a matching Cardmarket product ID.", 409)
    if not channel_service_review.available(card):
        raise SellerError("Link an available physical copy", 409)
    client = client or Client()
    seller = account.probe(conn,client)
    account.check(conn,seller)
    listing = _article(client, article_id)
    if not listing:
        raise SellerError("Seller article is absent from Cardmarket stock", 409)
    _matches(listing, card)
    old = conn.execute("SELECT article_id FROM cm_bindings WHERE card_id=? AND active=1", (card["id"],)).fetchone()
    old_id = old[0] if old else None
    if old_id and old_id != article_id and _article(client, old_id):
        raise SellerError("Remove the previous listing before linking another article", 409)
    conn.execute("BEGIN IMMEDIATE")
    try:
        card = ledger.get_card(conn, card["id"])
        _matches(listing, card)
        if not channel_service_review.available(card):
            raise SellerError("Card changed during linking. Review its current status", 409)
        current = conn.execute("SELECT article_id FROM cm_bindings WHERE card_id=? AND active=1", (card["id"],)).fetchone()
        if (current[0] if current else None) != old_id:
            raise SellerError("Another operator changed this link. Refresh and retry", 409)
        account.permit(conn,seller,actor=actor,matched_bind=True)
        conn.execute("UPDATE cm_worker SET scope_error=NULL,scope_retry_at=0 WHERE id=1")
        if old_id == article_id:
            conn.commit()
            return dict(card_id=card["id"], article_id=article_id)
        conn.execute("UPDATE cm_bindings SET active=0 WHERE card_id=? AND active=1", (card["id"],))
        conn.execute("INSERT INTO cm_bindings(article_id,card_id,active) VALUES (?,?,1)", (article_id, card["id"]))
        mapping = dict(card_id=card["id"], article_id=article_id)
        ledger.append_admin_event(conn, actor, "cardmarket.bind", dict(mapping, cardmarket_id=card["cardmarket_id"],
                                                                       previous_article_id=old_id))
        conn.commit()
        return mapping
    except sqlite3.IntegrityError:
        conn.rollback()
        raise SellerError("This Cardmarket article already has a binding history", 409) from None
    except BaseException:
        conn.rollback()
        raise


def _price_fields(article, price):
    language = article.get("language")
    if not isinstance(language, dict) or not language.get("idLanguage") or not article.get("condition"):
        raise SellerError("Cardmarket omitted listing language or condition. Check the listing", 409)
    fields = dict(idArticle=article["idArticle"], count=1, idLanguage=_identifier(language["idLanguage"]),
                  condition=article["condition"], comments=article["comments"], price=format(Decimal(price)/100, ".2f"))
    for key in ("isReverseHolo", "isFirstEd", "isSigned", "isAltered", "isFoil"):
        if key in article:
            value = article[key]
            if value not in (True, False, 1, 0, "true", "false", "1", "0"):
                raise SellerError("Unrecognized Cardmarket listing attribute", 409)
            fields[key] = "true" if value in (True, 1, "true", "1") else "false"
    return fields


def _bound_product(conn, article_id, card_id):
    """Recover the verified product from this binding, including bindings made before it was stored."""
    row = conn.execute("""SELECT COALESCE(json_extract(b.data,'$.cardmarket_id'),(
                SELECT json_extract(snapshot.data,'$.card.cardmarket_id') FROM events snapshot
                WHERE snapshot.card_id=? AND snapshot.id<b.id ORDER BY snapshot.id DESC LIMIT 1))
            FROM events b WHERE b.kind='cardmarket.bind' AND json_extract(b.data,'$.article_id')=?
            AND json_extract(b.data,'$.card_id')=? ORDER BY b.id DESC LIMIT 1""",
            (card_id, article_id, card_id)).fetchone()
    if not row or not row[0]:
        raise SellerError("The original Cardmarket product could not be verified from this listing's binding.", 409)
    return row[0]


def _publish(conn, client, article_id, card):
    listing = _article(client, article_id)
    available = channel_service_review.available(card)
    if listing is None:
        if available:
            raise SellerError("Listing is absent. Check orders, then link a new single-copy listing if needed", 409)
        return
    # A grading return can replace or clear the local product mapping between publisher cycles.
    # Withdraw only the exact article and product originally verified for this physical copy.
    original_product = _bound_product(conn, article_id, card['id'])
    _matches(listing, dict(card, cardmarket_id=original_product))
    available = available and card['cardmarket_id'] == original_product
    if available and _cents(listing.get("price")) == card["price_cents"]:
        if listing.get("onSale") is False:
            raise SellerError("Cardmarket has marked the linked listing off sale", 409)
        return
    if listing.get("inShoppingCart") not in (False, 0, "false", "0"):
        raise SellerError("Listing might be in a shopping cart. Recheck its reservation", 409)
    if available:
        if card["price_cents"] <= 0:
            raise SellerError("Set a positive asking price before publishing", 409)
        client.request("PUT", "/stock", _price_fields(listing, card["price_cents"]))
        actual = _article(client, article_id)
        if actual:
            _matches(actual, card)
        if not actual or _cents(actual.get("price")) != card["price_cents"] or actual.get("onSale") is False:
            raise SellerError("Cardmarket price change awaits confirmation", 502)
    else:
        client.request("DELETE", "/stock", {"idArticle": article_id, "count": 1})
        if _article(client, article_id) is not None:
            raise SellerError("Cardmarket delisting awaits confirmation", 502)


def _ingest(conn, order, reviewer=None, *, source_filter=None, watched=False):
    import cardmarket_orders
    return cardmarket_orders.ingest(conn,order,reviewer,source_filter=source_filter,watched=watched)


def release_holds(conn, actor, payload, at):
    import web_order_custody
    result=web_order_custody.release_holds(conn,actor,payload,at,'cardmarket')
    conn.execute('DELETE FROM cm_order_watch WHERE order_id=?',(str(payload['order_id']),))
    return result


def recover_order(conn, actor, payload, client=None):
    import cardmarket_account as account
    if actor["role"] not in ("owner", "manager"):
        raise SellerError("Manager access is required", 403)
    oid = _identifier(payload.get("order_id"))
    client = client or Client()
    seller=account.permit(conn,account.probe(conn,client),actor=actor)
    order=_read_order(client,oid)
    account.check_order(order,seller)
    return _ingest(conn,order,reviewer=actor)


def _read_order(client, oid):
    rows = _entity_list(client.request("GET", "/order/" + oid), "order")
    if len(rows) != 1 or str(rows[0].get("idOrder")) != oid:
        raise SellerError("Cardmarket did not return the requested order", 409)
    return rows[0]


def _poll(conn, client, seller, state='paid'):
    import cardmarket_account as account
    table = {'paid':'cm_worker','bought':'cm_bought_poll'}[state]
    page = conn.execute(f"SELECT page FROM {table} WHERE id=1").fetchone()[0]
    orders = _entity_list(client.request("GET", f"/orders/seller/{state}/{page}"), "order", inspect_each=True)
    errors=[]
    for order in orders:
        try:
            account.check_order(order,seller)
            _ingest(conn, order, source_filter=state)
        except SellerError as exc:
            oid = str(order.get('idOrder','')) if isinstance(order,dict) else ''
            safe = oid if re.fullmatch(r'[1-9][0-9]{0,17}',oid) else 'unidentified'
            errors.append(f'Order {safe} · {exc}')
    if len(orders) >= 100:
        next_page, delay = page + len(orders), 0
    else:
        next_page, delay = 1, 60
    conn.execute(f"""UPDATE {table} SET page=?,poll_at=?,last_success=COALESCE(?,last_success),error=? WHERE id=1""",
                 (next_page,time.time()+delay,None if errors else _now(),errors[0] if errors else None))


def _watch_reservations(conn,client,seller,bought_due):
    import cardmarket_account as account
    if bought_due:
        try:
            _poll(conn,client,seller,'bought')
        except SellerError as exc:
            conn.execute("UPDATE cm_bought_poll SET error=?,poll_at=? WHERE id=1",(str(exc),time.time()+90))
    # Follow one specific previously held order even if payment/shipping/cancellation moved it off the open pages.
    due = conn.execute("SELECT order_id,failures FROM cm_order_watch WHERE next_at<=? ORDER BY next_at,order_id LIMIT 1",
                       (time.time(),)).fetchone()
    if not due:
        return
    oid = due['order_id']
    try:
        order=_read_order(client,oid)
        account.check_order(order,seller)
        _ingest(conn,order,watched=True)
    except SellerError as exc:
        delay = min(3600,30*2**min(due['failures'],7))
        conn.execute("UPDATE cm_order_watch SET next_at=?,failures=failures+1,error=? WHERE order_id=?",
                     (time.time()+delay,str(exc),oid))
    else:
        conn.execute("UPDATE cm_order_watch SET next_at=?,failures=0,error=NULL WHERE order_id=?",
                     (time.time()+600,oid))


def _due(conn):
    import cardmarket_queue
    return cardmarket_queue.due(conn)


def worker_client():
    return Client() if all(_credentials()) else None


def tick(conn, client=None, *, phase='all', maximum=6):
    """Verify the seller with due work, then poll orders or synchronize its bound articles."""
    import cardmarket_account as account
    if phase not in ('all','orders','reservations','inventory'):
        raise ValueError('Unknown Cardmarket worker phase')
    client = client or worker_client()
    if client is None:
        return 0
    now=time.time()
    worker=conn.execute('SELECT poll_at,scope_retry_at,lease_until FROM cm_worker WHERE id=1').fetchone()
    if worker['scope_retry_at']>now or worker['lease_until']>now:
        return 0
    paid_due = phase in ('all','orders') and worker['poll_at']<=now
    reservations = phase in ('all','reservations')
    bought_due = reservations and conn.execute("""SELECT 1 FROM cm_bought_poll WHERE id=1 AND poll_at<=?
        AND EXISTS(SELECT 1 FROM cm_bindings WHERE active=1)""",(now,)).fetchone()
    watch_due = reservations and conn.execute("SELECT 1 FROM cm_order_watch WHERE next_at<=? LIMIT 1",(now,)).fetchone()
    if not (paid_due or bought_due or watch_due or (phase in ('all','inventory') and _due(conn))):
        return 0
    lease = uuid.uuid4().hex
    if not conn.execute("UPDATE cm_worker SET lease=?,lease_until=? WHERE id=1 AND lease_until<=?",
                        (lease, time.time()+180, time.time())).rowcount:
        return 0
    attempted = 0
    try:
        try:
            if not account.ready(conn):
                return 0
            seller=account.permit(conn,account.probe(conn,client))
        except SellerError as exc:
            conn.execute("UPDATE cm_worker SET scope_error=?,scope_retry_at=? WHERE id=1 AND lease=?",
                         (str(exc),time.time()+90,lease))
            return 0
        conn.execute("UPDATE cm_worker SET scope_error=NULL,scope_retry_at=0 WHERE id=1 AND lease=?",(lease,))
        if paid_due:
            try:
                _poll(conn,client,seller)
            except SellerError as exc:
                conn.execute("UPDATE cm_worker SET error=?,poll_at=? WHERE id=1", (str(exc), time.time()+90))
        if bought_due or watch_due:
            _watch_reservations(conn,client,seller,bought_due)
        if phase in ('orders','reservations'):
            return 0
        for row in _due(conn)[:maximum]:
            if not conn.execute("UPDATE cm_worker SET lease_until=? WHERE id=1 AND lease=?",
                                (time.time()+180, lease)).rowcount:
                break
            attempted += 1
            try:
                _publish(conn, client, row["article_id"], ledger.get_card(conn, row["card_id"]))
                conn.execute("UPDATE cm_bindings SET version=?,attempted_version=?,error=NULL,attempts=0,last_success=?,"
                             "retry_at=0,inspect_at=? WHERE article_id=? AND active=1 AND version<=? "
                             "AND EXISTS(SELECT 1 FROM cm_worker WHERE id=1 AND lease=?)",
                             (row["target"],row["target"],_now(),time.time()+3600,row["article_id"],row["target"],lease))
            except SellerError as exc:
                delay = min(3600, 15 * 2**min(8,row["attempts"]))
                conn.execute("UPDATE cm_bindings SET attempted_version=?,error=?,attempts=attempts+1,retry_at=? WHERE article_id=? "
                             "AND active=1 AND attempted_version<=? AND EXISTS(SELECT 1 FROM cm_worker WHERE id=1 AND lease=?)",
                             (row["target"],str(exc),time.time()+delay,row["article_id"],row["target"],lease))
    finally:
        conn.execute("UPDATE cm_worker SET lease_until=0,lease=NULL WHERE id=1 AND lease=?", (lease,))
    return attempted


def binding(conn,card_id):
    row=conn.execute("SELECT article_id,card_id,error,last_success FROM cm_bindings WHERE card_id=? AND active=1",
                     (card_id,)).fetchone()
    return dict(row) if row else None


def status(conn,*,compact=False):
    import cardmarket_account
    credentials = _credentials()
    pending=conn.execute("SELECT COUNT(*) FROM cm_bindings WHERE active=1 AND (version<target_version OR error IS NOT NULL)").fetchone()[0]
    error=conn.execute("SELECT card_id,error FROM cm_bindings WHERE active=1 AND error IS NOT NULL ORDER BY card_id LIMIT 1").fetchone()
    rows=[] if compact else [dict(row) for row in conn.execute(
        'SELECT article_id,card_id,error,last_success FROM cm_bindings WHERE active=1 ORDER BY card_id')]
    worker = conn.execute("SELECT * FROM cm_worker WHERE id=1").fetchone()
    bought = conn.execute("SELECT last_success,error FROM cm_bought_poll WHERE id=1").fetchone()
    watch_error = conn.execute("SELECT order_id,error FROM cm_order_watch WHERE error IS NOT NULL ORDER BY next_at LIMIT 1").fetchone()
    config_error = "Configure all four Cardmarket seller credentials" if any(credentials) and not all(credentials) else None
    account=cardmarket_account.status(conn)
    return dict(id="cardmarket", name="Cardmarket", configured=all(credentials), type="cardmarket",
                pending=pending, bindings_compact=compact,
                last_success=worker["last_success"], last_reservation_poll=bought['last_success'],
                seller_id=account.get('seller_id'),error=config_error or worker["scope_error"] or
                (account.get('error') if all(credentials) else None) or worker["error"] or bought['error'] or
                (f"Order {watch_error['order_id']} · {watch_error['error']}" if watch_error else None) or
                (f"{error['card_id']}: {error['error']}" if error else None),bindings=rows)
