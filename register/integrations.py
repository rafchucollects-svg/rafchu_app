"""Market observations, retriable inventory publication, and signed order ingress."""
import base64
import csv
import hashlib
import hmac
import io
import json
import logging
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

import cardmarket_seller
import channel_service_review
import sealed_market
from brand_settings import env
import ledger

GUIDE_URL = "https://downloads.s3.cardmarket.com/productCatalog/priceGuide/price_guide_6.json"
FEED_LIMIT = 32 * 1024 * 1024
INTERVAL = 15
UTC = timezone.utc
FEEDS = {"cardmarket": "Cardmarket", "cardladder": "Card Ladder"}


class IntegrationError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class DepletedListing(IntegrationError):
    """A verified, individually tracked listing shows zero while the register has one."""
    def __init__(self, message, *, target=None):
        super().__init__(message,409)
        self.target=target


def init_db(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS feed_status (
            source TEXT PRIMARY KEY, last_attempt TEXT, last_success TEXT,
            error TEXT, summary TEXT, next_at REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS feed_requests (
            actor_id TEXT NOT NULL, request_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
            result TEXT, lease TEXT, lease_until REAL NOT NULL DEFAULT 0,
            PRIMARY KEY(actor_id, request_key)
        );
        CREATE TABLE IF NOT EXISTS price_evidence (
            reference TEXT PRIMARY KEY, source TEXT NOT NULL, details TEXT NOT NULL
        );
        CREATE TRIGGER IF NOT EXISTS price_evidence_no_update BEFORE UPDATE ON price_evidence
            BEGIN SELECT RAISE(ABORT, 'price evidence is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS price_evidence_no_delete BEFORE DELETE ON price_evidence
            BEGIN SELECT RAISE(ABORT, 'price evidence is append-only'); END;
        CREATE TABLE IF NOT EXISTS channel_delivery (
            channel TEXT NOT NULL, card_id TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0,
            attempted INTEGER NOT NULL DEFAULT 0, error TEXT, failures INTEGER NOT NULL DEFAULT 0,
            next_at REAL NOT NULL DEFAULT 0, lease TEXT, lease_until REAL NOT NULL DEFAULT 0,
            last_success TEXT, PRIMARY KEY (channel,card_id)
        );
        CREATE TABLE IF NOT EXISTS order_conflicts (
            fingerprint TEXT PRIMARY KEY, channel TEXT NOT NULL, reference TEXT NOT NULL,
            card_id TEXT NOT NULL, detail TEXT NOT NULL, observed_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS fulfillment_conflict_lines ON order_conflicts(lower(channel),reference);
        CREATE TABLE IF NOT EXISTS conflict_resolutions (
            fingerprint TEXT PRIMARY KEY REFERENCES order_conflicts(fingerprint),
            actor_id TEXT NOT NULL, request_key TEXT NOT NULL, resolution TEXT NOT NULL,
            event_id INTEGER NOT NULL REFERENCES events(id), UNIQUE(actor_id,request_key)
        );
        CREATE TRIGGER IF NOT EXISTS conflict_no_update BEFORE UPDATE ON order_conflicts
            BEGIN SELECT RAISE(ABORT, 'order conflict evidence is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS conflict_no_delete BEFORE DELETE ON order_conflicts
            BEGIN SELECT RAISE(ABORT, 'order conflict evidence is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS resolution_no_update BEFORE UPDATE ON conflict_resolutions
            BEGIN SELECT RAISE(ABORT, 'order conflict resolutions are append-only'); END;
        CREATE TRIGGER IF NOT EXISTS resolution_no_delete BEFORE DELETE ON conflict_resolutions
            BEGIN SELECT RAISE(ABORT, 'order conflict resolutions are append-only'); END;
    """)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if "amount_cents" not in {r[1] for r in conn.execute("PRAGMA table_info(order_conflicts)")}:
            conn.execute("ALTER TABLE order_conflicts ADD COLUMN amount_cents INTEGER")
    cardmarket_seller.init_db(conn)
    import web_order_custody
    web_order_custody.init_db(conn)
    import shopify_channel
    shopify_channel.init_db(conn)
    import channel_stock
    channel_stock.init_db(conn)
    import channel_publication
    channel_publication.init_db(conn)


def _iso(dt=None):
    return (dt or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="auto").replace("+00:00", "Z")


def _date(value):
    if not isinstance(value, str):
        raise IntegrationError("A source timestamp with a timezone is required.")
    # Python 3.9 does not accept compact ISO timezone offsets or the Z suffix.
    value = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", value.replace("Z", "+00:00"))
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is None:
            raise ValueError()
        return timestamp.astimezone(UTC)
    except (ValueError,OverflowError):
        raise IntegrationError("Use an ISO source timestamp including its timezone.") from None


def _number(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or not 0 < result <= Decimal("100000000"):
            raise ValueError()
        return result
    except (InvalidOperation, ValueError):
        raise IntegrationError("A price or conversion rate is invalid.") from None


def _cents(amount):
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _object(text):
    try:
        return json.loads(text)
    except (UnicodeError, ValueError, RecursionError):
        raise IntegrationError("The data is not valid JSON.") from None


RAW_FINISH_FIELDS = {"standard": "trend", "normal": "trend", "regular": "trend", "holo": "trend",
                 "holofoil": "trend", "non-holo": "trend", "reverse holo": "trend-holo",
                 "reverse": "trend-holo", "reverse holofoil": "trend-holo"}


def _raw_quotes(data, cards, now):
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("priceGuides"), list):
        raise IntegrationError("Upload the version 1 Cardmarket Pokémon price guide JSON.")
    observed = _date(data.get("createdAt"))
    if observed > now or observed < now - timedelta(days=3):
        raise IntegrationError("The Cardmarket guide must be dated within the past three days.")
    by_product = {}
    for card in cards:
        finish = str(card["finish"]).strip().lower()
        field = RAW_FINISH_FIELDS.get(finish)
        standard_copy = (str(card["condition"]).strip().lower() in {"nm", "near mint"}
                         and str(card["language"]).strip().lower() in {"en", "english"})
        factor = card.get("raw_factor_bps")
        if field and card["cardmarket_id"] and (standard_copy or factor is not None):
            by_product.setdefault(str(card["cardmarket_id"]), []).append((card, field, factor))
    quotes = {}
    seen = set()
    for row in data["priceGuides"]:
        if not isinstance(row, dict):
            raise IntegrationError("Invalid Cardmarket price row.")
        pid = str(row.get("idProduct"))
        if pid not in by_product:
            continue
        if pid in seen:
            raise IntegrationError("The price guide contains a duplicate mapped product.")
        seen.add(pid)
        for card, field, factor in by_product[pid]:
            amount = row.get(field)
            if amount is None or amount == 0:
                continue
            basis_points = 10000 if factor is None else factor
            cents = _cents(_number(amount) * basis_points / 10000)
            if cents:
                detail = dict(product_id=pid, field=field, amount_eur=str(amount), as_of=_iso(observed),
                              raw_factor_bps=factor, applied_factor_bps=basis_points, adjusted_cents=cents,
                              language=card["language"], condition=card["condition"], finish=card["finish"])
                quotes[card["id"]] = (cents, observed, detail)
    return quotes, _iso(observed)


def _grade(value):
    return str(value).strip().upper().removesuffix(".0")


def _slab_quotes(content, cards, now):
    # The authorized supplier maps each printing/language/variant to a stable reference.
    required = {"cardladder_id", "grading_company", "grade", "sale_id", "sold_at", "amount", "currency"}
    reader = csv.DictReader(io.StringIO(content))
    if not reader.fieldnames or not required.issubset(reader.fieldnames):
        raise IntegrationError("The sales CSV is missing required columns. See the Card Ladder feed format.")
    by_grade = {}
    seen = {}
    for seq, row in enumerate(reader, 2):
        if None in row or any(not (row[k] or "").strip() for k in required):
            raise IntegrationError("Missing or extra fields on sales CSV row %d." % seq)
        observed = _date(row["sold_at"])
        if observed > now:
            raise IntegrationError("The sales CSV contains a future sale.")
        if observed < now - timedelta(days=90):
            continue
        currency = row["currency"].strip().upper()
        if not re.fullmatch("[A-Z]{3}", currency):
            raise IntegrationError("Use a three-letter currency code on row %d." % seq)
        fx = Decimal("1")
        fx_source = ""
        if currency != "EUR":
            fx_source = (row.get("fx_source") or "").strip()
            if not fx_source:
                raise IntegrationError("Non-EUR sales require eur_per_unit and fx_source.")
            fx = _number(row.get("eur_per_unit"))
        amount = _number(row["amount"])
        cents = _cents(amount * fx)
        if not 0 < cents <= 10000000000:
            raise IntegrationError("The converted sale amount is outside the supported range.")
        key = (row["cardladder_id"].strip(), row["grading_company"].strip().upper(), _grade(row["grade"]))
        sale_id = row["sale_id"].strip()
        detail = dict(sale_id=sale_id, sold_at=_iso(observed), amount=str(amount), currency=currency,
                      eur_per_unit=str(fx), fx_source=fx_source, eur_cents=cents)
        if sale_id in seen:
            if seen[sale_id] != (key, detail):
                raise IntegrationError("The CSV has conflicting records for the same sale ID.")
            continue
        seen[sale_id] = (key, detail)
        by_grade.setdefault(key, []).append((observed, sale_id, detail))
    quotes = {}
    latest = None
    for card in cards:
        key = (str(card["cardladder_id"]), str(card["grading_company"]).upper(), _grade(card["grade"]))
        comps = sorted(by_grade.get(key, []), reverse=True)[:5]
        if not comps:
            continue
        prices = sorted(comp[2]["eur_cents"] for comp in comps)
        mid = len(prices) // 2
        cents = (prices[mid] + prices[(len(prices)-1)//2] + 1)//2
        observed = comps[0][0]
        latest = max(latest, observed) if latest else observed
        detail = dict(cardladder_id=key[0], grader=key[1], grade=key[2],
                      method="median_recent_five", sales=[comp[2] for comp in comps])
        quotes[card["id"]] = (cents, observed, detail)
    return quotes, _iso(latest) if latest else None


def _feed_result(conn, source, *, summary=None, error=None):
    at = _iso()
    if error:
        conn.execute("""INSERT INTO feed_status(source,last_attempt,error,next_at) VALUES(?,?,?,?)
            ON CONFLICT(source) DO UPDATE SET last_attempt=excluded.last_attempt,
            error=excluded.error,next_at=excluded.next_at""", (source, at, error, time.time()+300))
    else:
        period = 21600 if source == "cardmarket" else 3600
        conn.execute("""INSERT INTO feed_status(source,last_attempt,last_success,error,summary,next_at)
            VALUES(?,?,?,NULL,?,?) ON CONFLICT(source) DO UPDATE SET last_attempt=excluded.last_attempt,
            last_success=excluded.last_success,error=NULL,summary=excluded.summary,next_at=excluded.next_at""",
                     (source, at, at, _json(summary), time.time()+period))
    conn.commit()


def import_prices(conn, actor, source, content, *, request_id=None):
    if actor.get("role") not in {"owner", "manager", "system"}:
        raise IntegrationError("Manager access is required.", 403)
    if not isinstance(source, str) or source not in FEEDS:
        raise IntegrationError("Unknown price source.")
    receipt = None
    try:
        if not isinstance(content, (bytes, str)) or len(content) > FEED_LIMIT:
            raise IntegrationError("Upload a feed of up to 32 MiB.")
        if isinstance(content, bytes):
            try:
                content = content.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise IntegrationError("The feed must use UTF-8 text.") from None
        if request_id is not None:
            if not isinstance(request_id, str) or not (0 < len(request_id) <= 255):
                raise IntegrationError("A valid import request key is required.")
            fingerprint = _digest(source+"|"+content)
            receipt, cached = _claim_import(conn, actor["id"], request_id, fingerprint)
            if cached is not None:
                return cached
        kind = "raw" if source == "cardmarket" else "graded"
        cards = [dict(r) for r in conn.execute("""SELECT c.*, COALESCE((
            SELECT MAX(e.id) FROM events e WHERE e.kind IN ('map_price_source','link_catalog','accept_catalog_mapping','service.returned','grading.corrected') AND e.card_id=c.id
            ),0) AS mapping_event FROM cards c WHERE kind=? AND status='in_stock'""", (kind,))]
        content = content.lstrip("\ufeff")
        now = datetime.now(UTC)
        try:
            if source == 'cardmarket':
                guide = _object(content)
                quotes, as_of = _raw_quotes(guide,cards,now)
            else:
                quotes, as_of = _slab_quotes(content,cards,now)
        except csv.Error:
            raise IntegrationError("Invalid sales CSV formatting or field size.") from None
        summary = dict(source=source, matched=len(quotes), updated=0, skipped=len(cards)-len(quotes), as_of=as_of)
        if source == 'cardmarket' and sealed_market.linked_for_guide(conn):
            summary['sealed_observations'] = sealed_market.import_guide(conn,actor,guide['priceGuides'],as_of)
        for c in cards:
            if c["id"] not in quotes:
                continue
            cents, observed, detail = quotes[c["id"]]
            cutoff = ledger.comparable_price_time(c,source)
            if cutoff and observed <= _date(cutoff):
                summary["skipped"] += 1
                continue
            evidence = _json(detail)
            ref = ("cm:" if source == "cardmarket" else "cl:") + _digest(evidence)
            conn.execute("INSERT OR IGNORE INTO price_evidence VALUES (?,?,?)", (ref, source, evidence))
            conn.commit()
            try:
                product = c["cardmarket_id"] if source == "cardmarket" else c["cardladder_id"]
                payload = dict(card_id=c["id"], source=source, as_of=_iso(observed), reference=ref,
                               price_cents=cents, expected_provider_id=product, mapping_event=c["mapping_event"])
                import pricing_control
                revision = pricing_control.rule(conn,c["id"])["revision"]
                if revision:
                    payload["pricing_rule_revision"] = revision
                result = ledger.run(conn, actor, "price", payload, "quote:"+_digest(_json(payload)))
                if result.get("queued_for_review"):
                    summary["needs_review"] = summary.get("needs_review",0)+1
                    summary["skipped"] += 1
                    continue
            except ledger.LedgerError as exc:
                if exc.status != 409:
                    raise
                summary["skipped"] += 1
                continue
            summary["updated"] += 1
        if receipt:
            conn.execute("UPDATE feed_requests SET result=?,lease=NULL,lease_until=0 WHERE lease=?",
                         (_json(summary), receipt))
            conn.commit()
        _feed_result(conn, source, summary=summary)
        return summary
    except (IntegrationError, ledger.LedgerError) as exc:
        if not (isinstance(exc, IntegrationError) and exc.status == 409):
            _feed_result(conn, source, error=str(exc))
        raise
    finally:
        if receipt:
            conn.execute("UPDATE feed_requests SET lease=NULL,lease_until=0 WHERE lease=?", (receipt,))
            conn.commit()


def _claim_import(conn, actor_id, key, fingerprint):
    token, now = uuid.uuid4().hex, time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM feed_requests WHERE actor_id=? AND request_key=?", (actor_id,key)).fetchone()
        if row and row["fingerprint"] != fingerprint:
            raise IntegrationError("This import key already identifies a different file.", 409)
        if row and row["result"]:
            conn.commit()
            return None, json.loads(row["result"])
        if row and row["lease_until"] > now:
            raise IntegrationError("This import is already running.", 409)
        conn.execute("""INSERT INTO feed_requests(actor_id,request_key,fingerprint,lease,lease_until)
            VALUES(?,?,?,?,?) ON CONFLICT(actor_id,request_key) DO UPDATE SET
            lease=excluded.lease,lease_until=excluded.lease_until""", (actor_id,key,fingerprint,token,now+300))
        conn.commit()
        return token, None
    except BaseException:
        conn.rollback()
        raise


def get_evidence(conn, reference):
    row = conn.execute("SELECT source,details FROM price_evidence WHERE reference=?", (reference,)).fetchone()
    if row is None:
        raise IntegrationError("Unknown price observation.", 404)
    return {"source": row[0], "reference": reference, "details": json.loads(row[1])}


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _endpoint(url):
    if not isinstance(url, str):
        raise IntegrationError("A connector endpoint is required.")
    parsed = urllib.parse.urlsplit(url)
    loopback = parsed.hostname in {"127.0.0.1", "::1", "localhost"}
    if not parsed.hostname or parsed.username or parsed.password or parsed.fragment or not (
            parsed.scheme == "https" or (parsed.scheme == "http" and loopback)):
        raise IntegrationError("Configure an HTTPS endpoint or a loopback development endpoint.")
    return url


def _request(url, *, method="GET", headers=None, data=None, limit=FEED_LIMIT):
    request = urllib.request.Request(_endpoint(url), method=method, headers=headers or {}, data=data)
    try:
        opener = urllib.request.build_opener(_RefuseRedirect())
        with opener.open(request, timeout=12) as response:
            result = response.read(limit+1)
    except urllib.error.HTTPError as exc:
        raise IntegrationError("Provider returned HTTP %d." % exc.code, 502) from None
    except (OSError, ValueError) as exc:
        raise IntegrationError("Could not reach provider (%s)." % type(exc).__name__, 502) from None
    if len(result) > limit:
        raise IntegrationError("Provider response exceeded the size limit.", 502)
    return result


def _channel_config():
    path = env("CHANNELS_FILE")
    if not path:
        return {}
    try:
        channels = _object(Path(path).read_text(encoding="utf-8"))
        if not isinstance(channels, list):
            raise ValueError()
        result = {}
        for c in channels:
            if not isinstance(c, dict):
                raise ValueError()
            cid = c.get("id")
            if not isinstance(cid, str) or not re.fullmatch("[a-z0-9][a-z0-9_-]{0,39}", cid) or cid in result:
                raise ValueError()
            if cid in {"store", "in_store", "physical", "pos", "cardmarket"}:
                raise ValueError()
            provider = c.get("type", "bridge")
            if provider not in {"bridge", "woocommerce", "shopify"}:
                raise ValueError()
            if 'auto_recover_orders' in c and (provider=='bridge' or type(c['auto_recover_orders']) is not bool):
                raise ValueError()
            keys = ["inbound_secret"] + {"woocommerce":["consumer_key","consumer_secret"],
                                         "bridge":["outbound_token"],"shopify":[]}[provider]
            if any(not isinstance(c.get(k), str) or not c[k] for k in keys) or len(c["inbound_secret"]) < 32:
                raise ValueError()
            if any(other["inbound_secret"] == c["inbound_secret"] for other in result.values()):
                raise ValueError()
            if provider == "shopify":
                from shopify_api import validate_config
                validate_config(c)
                if any(other.get('shop') == c['shop'] for other in result.values()):
                    raise ValueError()
            else:
                _endpoint(c.get("url"))
            result[cid] = c
        return result
    except (OSError, ValueError, TypeError):
        raise IntegrationError("Invalid channel configuration. Check the server's channel settings.", 503) from None


def _channel_actor(cid):
    return {"id": "channel:"+cid, "name": cid, "role": "system"}


def verify_order(channel, headers, raw_body, *, conn=None):
    c = _channel_config().get(channel)
    if not c or c.get("type", "bridge") != "bridge":
        raise IntegrationError("Unknown sales channel.", 404)
    current = "X-Keep-Timestamp" in headers or "X-Keep-Signature" in headers
    prefix = "X-Keep-" if current else "X-Cartel-"
    ts = headers.get(prefix+"Timestamp", "")
    signature = headers.get(prefix+"Signature", "")
    if not re.fullmatch("[0-9]{1,12}", ts) or abs(time.time()-int(ts)) > 300:
        raise IntegrationError("Invalid order signature or timestamp.", 401)
    signed = ts.encode()+b"."+channel.encode()+b"."+raw_body
    expected = hmac.new(c["inbound_secret"].encode(), signed, hashlib.sha256).hexdigest()
    if not re.fullmatch("[a-f0-9]{64}", signature) or not hmac.compare_digest(expected, signature):
        raise IntegrationError("Invalid order signature or timestamp.", 401)
    if conn is not None:
        import channel_stock
        channel_stock.check_scope(conn,channel,c)
    return _channel_actor(channel)


def _write_order_conflict(conn, channel, payload, error, *, review_event=None):
    ref = str(payload.get("reference") or "")[:200]
    sku = str(payload.get("card_id") or "")[:200]
    detail = str(error)[:300]
    fingerprint = _digest(_json([channel, ref, sku, detail, str(payload.get("amount_cents",""))[:24]]))
    base = fingerprint
    if review_event is not None:
        # Keep the current full basket on an open exception. A new incident after
        # an operator's settlement needs its own resolution and audit evidence.
        last = conn.execute("""SELECT g.fingerprint,r.event_id AS resolved
            FROM web_conflict_context g LEFT JOIN conflict_resolutions r ON r.fingerprint=g.fingerprint
            WHERE g.base_fingerprint=? ORDER BY g.event_id DESC LIMIT 1""",(base,)).fetchone()
        if last:
            fingerprint = _digest(_json([base,review_event])) if last['resolved'] else last['fingerprint']
        elif conn.execute('SELECT 1 FROM conflict_resolutions WHERE fingerprint=?',(base,)).fetchone():
            fingerprint = _digest(_json([base,review_event]))
    amount = payload.get("amount_cents")
    if type(amount) is not int or not 0 <= amount <= 999999999999:
        amount = None
    inserted = conn.execute("""INSERT OR IGNORE INTO order_conflicts
        (fingerprint,channel,reference,card_id,detail,observed_at,amount_cents) VALUES(?,?,?,?,?,?,?)""",
        (fingerprint, channel, ref, sku, detail, _iso(), amount))
    if inserted.rowcount:
        ledger.append_admin_event(conn, _channel_actor(channel), "channel_conflict", dict(
            fingerprint=fingerprint, channel=channel, reference=ref, card_id=sku, detail=detail, amount_cents=amount))
    if review_event is not None:
        conn.execute("""INSERT INTO web_conflict_context(fingerprint,event_id,base_fingerprint,first_event)
            VALUES(?,?,?,?) ON CONFLICT(fingerprint) DO UPDATE SET event_id=excluded.event_id""",
            (fingerprint,review_event,base,review_event))
    return fingerprint


def record_order_conflict(conn, channel, payload, error):
    conn.execute("BEGIN IMMEDIATE")
    try:
        _write_order_conflict(conn, channel, payload, error)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def resolve_conflict(conn, actor, payload, request_id):
    if actor.get("role") not in {"owner","manager"}:
        raise IntegrationError("Manager access is required.", 403)
    fingerprint, note = payload.get("fingerprint"), payload.get("resolution")
    if not isinstance(fingerprint, str) or not re.fullmatch("[a-f0-9]{64}",fingerprint):
        raise IntegrationError("Choose an order conflict.")
    if not isinstance(note, str) or not note.strip() or len(note.strip()) > 600:
        raise IntegrationError("Enter a resolution or settlement reference of up to 600 characters.")
    if not isinstance(request_id,str) or not (0 < len(request_id) <= 255):
        raise IntegrationError("A valid request key is required.")
    note = note.strip()
    conn.execute("BEGIN IMMEDIATE")
    try:
        prior = conn.execute("SELECT * FROM conflict_resolutions WHERE actor_id=? AND request_key=?",
                             (actor["id"],request_id)).fetchone()
        if prior:
            if (prior["fingerprint"],prior["resolution"]) != (fingerprint,note):
                raise IntegrationError("This key already identifies a different resolution.",409)
            event_id = prior["event_id"]
            if 'review_event' in payload:
                saved = conn.execute('SELECT data FROM events WHERE id=?',(event_id,)).fetchone()
                if json.loads(saved[0]).get('review_event') != payload['review_event']:
                    raise IntegrationError("This key already identifies a different order revision.",409)
        else:
            conflict = conn.execute("SELECT * FROM order_conflicts WHERE fingerprint=?",(fingerprint,)).fetchone()
            if not conflict:
                raise IntegrationError("Unknown order conflict.",404)
            if conn.execute("SELECT 1 FROM conflict_resolutions WHERE fingerprint=?",(fingerprint,)).fetchone():
                raise IntegrationError("This conflict has already been resolved.",409)
            context = conn.execute('SELECT event_id,first_event FROM web_conflict_context WHERE fingerprint=?',
                                   (fingerprint,)).fetchone()
            revision = {}
            if context:
                expected = payload.get('review_event',context['first_event'])
                if type(expected) is not int or expected != context['event_id']:
                    raise IntegrationError("The managed order lines changed. Refresh and review the current order.",409)
                revision['review_event'] = expected
            event_id = ledger.append_admin_event(conn,actor,"resolve_channel_conflict",
                dict(fingerprint=fingerprint,channel=conflict["channel"],reference=conflict["reference"],
                     card_id=conflict["card_id"],resolution=note,**revision))
            conn.execute("INSERT INTO conflict_resolutions VALUES(?,?,?,?,?)",
                         (fingerprint,actor["id"],request_id,note,event_id))
        conn.commit()
        return {"fingerprint":fingerprint,"event_id":event_id,"resolved":True}
    except BaseException:
        conn.rollback()
        raise


def woocommerce_order(conn, channel, headers, raw_body):
    c = _channel_config().get(channel)
    if not c or c.get("type") != "woocommerce":
        raise IntegrationError("Unknown WooCommerce channel.", 404)
    # Woo sends a form ping during webhook setup, even before it sends signed orders.
    if re.fullmatch(rb"webhook_id=[0-9]{1,20}", raw_body):
        return {"status": "ping"}
    expected = base64.b64encode(hmac.new(c["inbound_secret"].encode(), raw_body, hashlib.sha256).digest()).decode()
    signature = headers.get("X-WC-Webhook-Signature", "")
    if not re.fullmatch("[A-Za-z0-9+/=]{44}", signature) or not hmac.compare_digest(expected, signature):
        raise IntegrationError("Invalid WooCommerce signature.", 401)
    import channel_stock
    channel_stock.check_scope(conn,channel,c,remember=True)
    import woocommerce_orders
    return woocommerce_orders.apply(conn,channel,_object(raw_body))


def recover_woocommerce_order(conn, actor, payload):
    import woocommerce_orders
    if actor.get("role") not in {"owner","manager"}:
        raise IntegrationError("Manager access is required.",403)
    channel, order_id = payload.get("channel"), payload.get("order_id")
    if not isinstance(channel,str):
        raise IntegrationError("Choose a WooCommerce channel.")
    config = _channel_config().get(channel)
    if not config or config.get("type") != "woocommerce":
        raise IntegrationError("Unknown WooCommerce channel.",404)
    if isinstance(order_id,str) and re.fullmatch(r"[1-9][0-9]{0,18}",order_id):
        order_id = int(order_id)
    if not woocommerce_orders.custody.valid_id(order_id):
        raise IntegrationError("Enter a positive WooCommerce order ID.")
    import channel_stock
    channel_stock.check_scope(conn,channel,config)
    order = _wc_request(config,"orders/"+str(order_id))
    if not isinstance(order,dict) or order.get("id") != order_id:
        raise IntegrationError("WooCommerce returned a different order.",502)
    channel_stock.check_scope(conn,channel,config,remember=True)
    channel_stock.require_candidate_copy(conn,config,channel,order,payload.get('expected_card_id'))
    return woocommerce_orders.apply(conn,channel,order,reviewer=actor)


def _inventory_payload(cid, row):
    c = json.loads(row["payload"])
    fields = ("name", "set_name", "number", "condition", "language", "finish", "kind", "grading_company",
              "grade", "cert_number", "cardmarket_id", "cardladder_id", "price_cents", "catalog_id", "catalog_variant",
              "product_sku")
    return dict(channel=cid, sku=c["id"], version=row["id"], currency="EUR",
                quantity=int(channel_service_review.available(c)), **{k: c.get(k) for k in fields})


def _wc_request(config, path, *, method="GET", data=None):
    credentials = (config["consumer_key"]+":"+config["consumer_secret"]).encode()
    headers = {"Authorization": "Basic "+base64.b64encode(credentials).decode(), "Content-Type": "application/json"}
    return _object(_request(config["url"].rstrip("/")+"/wp-json/wc/v3/"+path, method=method, headers=headers,
                            data=_json(data).encode() if data is not None else None, limit=1024*1024))


def _deliver_woo(config, payload, *, expected_product_id=None, confirm_scope=None):
    import woo_inventory
    return woo_inventory.deliver(config, payload, expected_product_id=expected_product_id,confirm_scope=confirm_scope)


def _deliver(config, payload, *, expected_product_id=None):
    if config.get("type") == "woocommerce":
        return _deliver_woo(config, payload, expected_product_id=expected_product_id)
    headers = {"Content-Type": "application/json", "Authorization": "Bearer "+config["outbound_token"],
               "Idempotency-Key": "%s:%s:%s" % (config["id"], payload["sku"], payload["version"])}
    answer = _object(_request(config["url"], method="POST", headers=headers, data=_json(payload).encode(), limit=8192))
    if (not isinstance(answer, dict) or answer.get("sku") != payload["sku"]
            or type(answer.get("version")) is not int or answer["version"] != payload["version"]):
        raise IntegrationError("Adapter must acknowledge the SKU and applied version.", 502)


def _claim(conn, cid, config=None):
    import channel_publication
    return channel_publication.claim(conn,cid,config)


def _dispatch(conn, cid, config, maximum=50, stop=None):
    import channel_stock
    stats = {"sent": 0, "failed": 0}
    channel_stock.check_scope(conn,cid,config)
    for _ in range(maximum):
        if stop and stop.is_set():
            break
        claimed = _claim(conn, cid, config)
        if claimed is None:
            break
        row, token = claimed
        args = (cid, row["card_id"], token)
        try:
            payload = _inventory_payload(cid, row)
            native_id = None
            if config.get("type") == "shopify":
                import shopify_channel
                shopify_channel.deliver(conn, config, payload)
            elif config.get('type')=='woocommerce':
                native_id=_deliver_woo(config,payload,expected_product_id=channel_stock.known_product(conn,cid,payload['sku']),
                                       confirm_scope=lambda:channel_stock.check_scope(conn,cid,config,remember=True))
            else:
                _deliver(config, payload)
        except IntegrationError as exc:
            retry = time.time()+min(1800, 15*2**min(row["failures"], 7))
            conn.execute("""UPDATE channel_delivery SET error=?, failures=failures+1, next_at=?, lease=NULL,
                lease_until=0 WHERE channel=? AND card_id=? AND lease=?""", (str(exc), retry)+args)
            stats["failed"] += 1
        else:
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                acknowledged=conn.execute("""UPDATE channel_delivery SET delivered=?, error=NULL,failures=0,next_at=0,lease=NULL,
                    lease_until=0,last_success=? WHERE channel=? AND card_id=? AND lease=?""", (row["id"],_iso())+args)
                if acknowledged.rowcount:
                    if config.get('type') in channel_stock.NATIVE:
                        channel_stock.confirmed(conn,cid,config,payload,native_id)
                    stats["sent"] += 1
        conn.commit()
        # Let other channels make progress even if this entire endpoint is unavailable.
        if stats["failed"] >= 3:
            break
    return stats


def _feed_modes():
    cm = env("CARDMARKET_ENABLED", "1").lower() not in {"0", "false", "no"}
    licensed = bool(env("CARDLADDER_FEED"))
    return {"cardmarket": (cm, "Official daily guide" if cm else "Manual import"),
            "cardladder": (licensed, "Authorized sales feed" if licensed else "Licensed import")}


def status(conn, *, demo=False, compact=False):
    import channel_publication
    import channel_stock
    import web_order_custody
    feeds = []
    modes = {source:(False, "Manual demo import") for source in FEEDS} if demo else _feed_modes()
    for source, (enabled, mode) in modes.items():
        row = conn.execute("SELECT * FROM feed_status WHERE source=?", (source,)).fetchone()
        result = dict(source=source, name=FEEDS[source], configured=enabled, mode=mode, last_attempt=None,
                      last_success=None, error=None, summary=None)
        if row:
            result.update({k:row[k] for k in ("last_success", "last_attempt", "error")})
            result["summary"] = json.loads(row["summary"]) if row["summary"] else None
        feeds.append(result)
    channels = []
    config_error = None
    try:
        configs = {} if demo else _channel_config()
    except IntegrationError as exc:
        configs, config_error = {}, str(exc)
    for cid, config in configs.items():
        pending = channel_publication.pending_count(conn,cid,config)
        success = conn.execute("SELECT MAX(last_success) FROM channel_delivery WHERE channel=?", (cid,)).fetchone()[0]
        failed = conn.execute("""SELECT card_id,error FROM channel_delivery WHERE channel=? AND error IS NOT NULL
            ORDER BY attempted DESC LIMIT 1""", (cid,)).fetchone()
        channels.append(dict(id=cid, name=config.get("name") or cid, configured=True, pending=pending,
                             last_success=success, error=("%s · %s" % tuple(failed)) if failed else None,
                             type=config.get("type","bridge")))
        if config.get("type") == "shopify":
            import shopify_channel
            channels[-1].update(shopify_channel.status(conn,config))
        if config.get('type') in channel_stock.NATIVE:
            channels[-1].update(channel_stock.status(conn,cid))
            channels[-1]['auto_recover_orders']=config.get('auto_recover_orders') is True
        try:
            channel_stock.check_scope(conn,cid,config)
        except IntegrationError as exc:
            channels[-1]['error']=str(exc)
    if not demo:
        channels.append(cardmarket_seller.status(conn,compact=compact))
    conflicts = [dict(r) for r in conn.execute("""SELECT c.*, g.event_id AS woo_review_event
        FROM order_conflicts c LEFT JOIN web_conflict_context g ON g.fingerprint=c.fingerprint
        LEFT JOIN conflict_resolutions r ON r.fingerprint=c.fingerprint WHERE r.event_id IS NULL
        ORDER BY c.observed_at,c.rowid LIMIT 100""")]
    groups = {}
    for issue in conflicts:
        review_id = issue.get("woo_review_event")
        if review_id:
            if review_id not in groups:
                data = conn.execute("SELECT data FROM events WHERE id=?",(review_id,)).fetchone()
                groups[review_id] = json.loads(data[0])
            group = groups[review_id]
            issue.update(order_id=group["order_id"], managed_count=len(group["managed_lines"]))
    return dict(feeds=feeds, channels=channels, configuration_error=config_error,
                order_conflicts=conflicts, woo_order_holds=web_order_custody.list_holds(conn,"woo"),
                shopify_order_holds=web_order_custody.list_holds(conn,"shopify"),
                cardmarket_order_holds=web_order_custody.list_holds(conn,"cardmarket"),
                woo_order_reviews={k:v["managed_lines"] for k,v in groups.items()},
                worker_interval_seconds=INTERVAL)


def _read_feed(source):
    if source == "cardmarket":
        return _request(GUIDE_URL)
    location = env("CARDLADDER_FEED")
    if "://" in location:
        token = env("CARDLADDER_TOKEN")
        headers = {"Authorization":"Bearer "+token} if token else {}
        return _request(location, headers=headers)
    try:
        with open(location,"rb") as handle:
            return handle.read(FEED_LIMIT+1)
    except OSError:
        raise IntegrationError("The authorized sales file could not be opened.") from None


def run_once(db_path, stop=None):
    import channel_scheduler
    import channel_stock
    import price_snapshot
    import reservations
    conn = ledger.connect(db_path)
    try:
        outcome = {"channels": {}, "feeds": {}}
        outcome["expired_pickups"] = reservations.expire_due(conn)
        try:
            configs = _channel_config()
        except IntegrationError as exc:
            configs = {}
            outcome["configuration_error"] = str(exc)
        channel_scheduler.run_channels(conn,configs,outcome,stop)
        if stop and stop.is_set():
            return outcome
        for source, (enabled, _) in _feed_modes().items():
            if stop and stop.is_set():
                break
            if not enabled:
                continue
            if source == 'cardmarket':
                # The counter also needs references for products the shop has never received.
                snapshot_path = price_snapshot.path_for(db_path)
                try:
                    snapshot = price_snapshot.refresh(snapshot_path)
                except (ValueError, OSError, sqlite3.Error) as exc:
                    _feed_result(conn, source, error=str(exc))
                    outcome['feeds'][source] = {'error':str(exc)}
                    continue
                if snapshot['status'] in ('waiting','busy') and 'as_of' not in snapshot:
                    continue
                if snapshot['status'] == 'updated':
                    outcome['price_snapshot'] = snapshot
            row = conn.execute("SELECT next_at FROM feed_status WHERE source=?", (source,)).fetchone()
            if row and row[0] > time.time():
                continue
            kind = "raw" if source == "cardmarket" else "graded"
            field = "cardmarket_id" if source == "cardmarket" else "cardladder_id"
            has_copies = conn.execute("SELECT 1 FROM cards WHERE status='in_stock' AND kind=? AND "
                                      +field+" IS NOT NULL AND "+field+"<>'' LIMIT 1",(kind,)).fetchone()
            sealed = sealed_market.linked_for_guide(conn) if source=='cardmarket' else []
            if not has_copies and not sealed:
                continue
            actor = {"id":"feed:"+source, "name":FEEDS[source]+" feed", "role":"system"}
            try:
                if source == 'cardmarket':
                    products = [r[0] for r in conn.execute("""SELECT DISTINCT cardmarket_id FROM cards
                        WHERE kind='raw' AND status='in_stock' AND cardmarket_id IS NOT NULL AND cardmarket_id<>''""")]
                    products.extend(link['cardmarket_id'] for link in sealed)
                    content = price_snapshot.for_products(snapshot_path, products)
                else:
                    content = _read_feed(source)
                outcome["feeds"][source] = import_prices(conn, actor, source, content)
            except (IntegrationError, ledger.LedgerError, sqlite3.Error) as exc:
                _feed_result(conn, source, error=str(exc))
                outcome["feeds"][source] = {"error":str(exc)}
        for cid,config in configs.items():
            if config.get('type') not in channel_stock.NATIVE or 'error' in outcome['channels'].get(cid,{}):
                continue
            checks=[]
            deadline=time.monotonic()+8
            for _ in range(4):
                if (stop and stop.is_set()) or time.monotonic()>=deadline:
                    break
                result=channel_stock.verify_one(conn,cid,config)
                if result is None:
                    break
                checks.append(result)
                if result=='review':
                    break
            if checks:
                outcome.setdefault('stock_checks',{})[cid]=checks
        return outcome
    finally:
        conn.close()


def start_worker(db_path):
    stop = threading.Event()

    def work():
        while not stop.is_set():
            try:
                run_once(db_path, stop=stop)
            except Exception:
                logging.exception("Inventory integration worker cycle failed")
            stop.wait(INTERVAL)

    thread = threading.Thread(target=work, name="inventory-integrations", daemon=True)
    thread.start()
    return stop, thread
