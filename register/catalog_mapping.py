"""Review an exact market-product cross-reference for an individual catalogued copy."""
import json
import re
import secrets
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

import tcggo


EDITION_CACHE_SECONDS = 24 * 60 * 60


class MappingError(ValueError):
    def __init__(self, message, status=400):
        self.status = status
        super().__init__(message)


def init_db(db):
    db.execute("""CREATE TABLE IF NOT EXISTS catalog_mapping_reviews(
        id TEXT PRIMARY KEY, actor_id TEXT NOT NULL, card_id TEXT NOT NULL, card_version TEXT NOT NULL,
        catalog_id TEXT NOT NULL, expires INTEGER NOT NULL, evidence TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS purchase_edition_cache(
        catalog_id TEXT PRIMARY KEY, source_revision TEXT NOT NULL,
        fetched_at INTEGER NOT NULL, options TEXT NOT NULL)""")


def paid_configured():
    return tcggo.configured()


def identity(catalog_id, demo):
    import catalog
    if demo or not paid_configured():
        raise MappingError("TCGGO identity checks require a connected store subscription.", 409)
    record = catalog.get(catalog_id)
    if record["language_code"] != "en":
        raise MappingError("TCGGO identity checks are available for English printings.", 400)
    try:
        return {"identity": tcggo.lookup_identity(record)}
    except tcggo.ProviderError as exc:
        raise MappingError(str(exc), exc.status) from None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _details(record):
    lang = record["language_code"]
    tcgid = record["id"].split(":", 2)[-1]
    url = "https://api.tcgdex.net/v2/" + quote(lang, safe="") + "/cards/" + quote(tcgid, safe="")
    req = Request(url, headers={"Accept":"application/json", "User-Agent":"RafchuRegister/1 card-catalog"})
    try:
        with build_opener(NoRedirect()).open(req, timeout=6) as response:
            payload = response.read(512*1024+1)
        if len(payload)>512*1024:
            raise ValueError
        detail = json.loads(payload)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, RecursionError):
        raise MappingError("TCGdex edition details are unavailable. The saved printing is still available offline.", 503) from None
    if (not isinstance(detail,dict) or detail.get("id") != tcgid or not isinstance(detail.get("set"), dict)
            or detail["set"].get("id") != record["set_id"] or str(detail.get("localId")) != record["number"]
            or detail.get("name") != record["name"]):
        raise MappingError("The current provider record differs from the saved catalogue. Refresh the catalogue and review the printing.",409)
    return detail, url


def _product(value):
    if type(value) in (str,int) and re.fullmatch(r"[1-9][0-9]{0,11}", str(value)):
        return str(value)
    return ""


def _slot(finish):
    return {"normal":"trend", "holo":"trend", "reverse":"trend-holo"}.get(finish)


def _finish(value):
    return {"normal":"normal","standard":"normal","regular":"normal","non-holo":"normal",
            "holo":"holo","holofoil":"holo","reverse holo":"reverse",
            "reverse":"reverse","reverse holofoil":"reverse"}.get(value.strip().casefold())


def _variant_candidate(row, include_unlinked=False):
    if not isinstance(row,dict):
        return None
    refs = row.get("thirdParty")
    product = _product(refs.get("cardmarket")) if isinstance(refs,dict) else ""
    if not product and not include_unlinked:
        return None
    typ = row.get("type")
    pricing = row.get("pricing")
    market = pricing.get("cardmarket") if isinstance(pricing, dict) else None
    conflicting = isinstance(market,dict) and "idProduct" in market and _product(market["idProduct"]) != product
    variant_id = row.get("variantId")
    if not isinstance(typ,str):
        return None
    supported_finish = typ in ("normal","holo","reverse")
    size = row.get("size")
    qualifiers = []
    edition = []
    # Preserve each provider discriminator that can change the physical edition.
    for field in ("subtype","foil","stamp","size","variation"):
        value = row.get(field)
        if value is None or value == []:
            continue
        values = value if isinstance(value,list) else [value]
        if not all(isinstance(v,str) and 0 < len(v) < 150 for v in values):
            conflicting = True
            continue
        qualifiers.extend(values)
        if field!='size':
            edition.extend(v for v in values if not (field=='foil' and _finish(v)==typ))
    known = {"type","variantId","thirdParty","pricing","subtype","foil","stamp","size","variation"}
    unidentified = any(k not in known and val not in (None,"",[],{}) for k,val in row.items())
    valid = (isinstance(variant_id,str) and 0<len(variant_id)<=120 and supported_finish and
             size == "standard" and not conflicting and not unidentified)
    label = " · ".join(str(v).replace("-"," ").strip().title() for v in [typ,*qualifiers])
    variant = " · ".join(" ".join(word.capitalize() for word in v.replace("-"," ").split())
                         for v in dict.fromkeys(edition)) or None
    return dict(source_id=variant_id,cardmarket_id=product,type=typ,label=label,eligible=valid,variant=variant)


def _edition_options(detail, url, requested_finish=None):
    labels = {"normal":"Normal", "holo":"Holo", "reverse":"Reverse holo"}
    rows = detail.get("variants_detailed", [])
    if not isinstance(rows,list) or len(rows)>200:
        rows = []
    flags = detail.get("variants")
    finishes = {k for k in labels if isinstance(flags,dict) and flags.get(k) is True}
    finishes.update(row["type"] for row in rows if isinstance(row,dict) and
                    isinstance(row.get("type"),str) and row["type"] in labels)
    candidates = [v for row in rows if (v := _variant_candidate(row, include_unlinked=not requested_finish))]
    # If two editions share a product and the same guide field, its benchmark cannot distinguish them.
    usage = {}
    for v in candidates:
        pair = v["cardmarket_id"], _slot(v["type"])
        usage[pair] = usage.get(pair,0)+1
    finish = _finish(requested_finish) if requested_finish else None
    result = []
    for v in candidates:
        slot = _slot(v["type"])
        if not v["eligible"] or (requested_finish and v["type"] != finish):
            continue
        # Some editions are identifiable from the catalog yet share the same guide price slot.
        # Show them in the checker so that the assistant can research the selected physical copy.
        product = v["cardmarket_id"] if usage[v["cardmarket_id"],slot] == 1 else ""
        if requested_finish and not product:
            continue
        result.append(dict(source="TCGdex", source_url=url,source_id=v["source_id"],cardmarket_id=product,
                           label=v["label"],finish=requested_finish or labels[v["type"]],guide_field=slot,variant=v["variant"]))
    return dict(candidates=result, finishes=[label for key,label in labels.items() if key in finishes])


def _tcgdex_candidates(card, record):
    detail, url = _details(record)
    return _edition_options(detail, url, card["finish"])["candidates"]


def purchase_editions(record, finish=None):
    if finish:
        return {"candidates": _tcgdex_candidates({"finish":finish},record)}
    # Share the detail response with the follow-up TCGplayer benchmark for this selection.
    import tcgplayer_benchmark
    detail = tcgplayer_benchmark._detail(record)
    if detail is None:
        return {"candidates":[], "finishes":[]}
    return _edition_options(detail, record["source_url"])


def cached_purchase_editions(db, record, finish):
    now = int(time.time())
    row = db.execute("""SELECT options FROM purchase_edition_cache WHERE catalog_id=?
        AND source_revision=? AND fetched_at BETWEEN ? AND ?""",
        (record["id"], record["source_revision"], now - EDITION_CACHE_SECONDS, now)).fetchone()
    if row is None:
        return None
    options = json.loads(row[0])
    if not finish:
        return options
    # Finish-specific requests admit only independently mapped physical editions.
    return {"candidates": [dict(choice, finish=finish) for choice in options["candidates"]
                           if choice["cardmarket_id"] and _finish(choice["finish"]) == _finish(finish)]}


def remember_purchase_editions(db, record, options):
    # Store only resolved options. A provider outage can also return an empty response.
    if options.get("candidates") and "finishes" in options:
        db.execute("""INSERT INTO purchase_edition_cache(catalog_id, source_revision, fetched_at, options)
            VALUES(?,?,?,?) ON CONFLICT(catalog_id) DO UPDATE SET source_revision=excluded.source_revision,
            fetched_at=excluded.fetched_at, options=excluded.options""",
            (record["id"], record["source_revision"], int(time.time()), json.dumps(options)))


def review(db, actor, card, payload, demo):
    import catalog
    if actor["role"] not in ("owner","manager"):
        raise MappingError("Manager access is required.",403)
    if card["kind"] != "raw" or card["status"] != "in_stock" or not card.get("catalog_id"):
        raise MappingError("Choose an available, catalogued raw copy.",409)
    if card["cardmarket_id"]:
        raise MappingError("This copy already has a market product. Review its current mapping first.",409)
    record = catalog.get(card["catalog_id"])
    if any(record[k] != card[k] for k in ("name","set_name","number","language")):
        raise MappingError("The catalogue changed. Review the copy's printing before linking its price.",409)
    source = payload.get("source","tcgdex")
    if source == "tcgdex":
        matches = _tcgdex_candidates(card,record)
    elif source == "tcggo":
        if demo or not paid_configured():
            raise MappingError("Configure this store’s TCGGO subscription to use this lookup.",409)
        if not tcggo.variant_access_enabled():
            raise MappingError("Matching a TCGGO market product requires variant access. Use the TCGGO identity check for base card details.",409)
        try:
            found = tcggo.lookup(card)
        except tcggo.ProviderError as exc:
            raise MappingError(str(exc),exc.status) from None
        matches = [found] if found else []
    else:
        raise MappingError("Choose a known catalogue provider.")
    now = int(time.time())
    options = []
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("DELETE FROM catalog_mapping_reviews WHERE expires<=?",(now,))
        for found in matches:
            token = secrets.token_urlsafe(24)
            data = dict(found,catalog_id=record["id"],name=record["name"],set_name=record["set_name"],
                        number=record["number"],language=record["language"],
                        observed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            db.execute("INSERT INTO catalog_mapping_reviews VALUES(?,?,?,?,?,?,?)",
                       (token,actor["id"],card["id"],card["updated_at"],record["id"],now+900,json.dumps(data)))
            options.append(dict(data,review_id=token))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return dict(candidates=options,message="" if options else
                "No distinct market product was verified for this finish and edition. The copy keeps its current asking price.")


def reviewed(db,actor,card,token):
    row = db.execute("SELECT * FROM catalog_mapping_reviews WHERE id=?", (token,)).fetchone()
    if (not row or row["actor_id"]!=actor["id"] or row["card_id"]!=card["id"] or
            row["catalog_id"]!=card.get("catalog_id") or row["card_version"]!=card["updated_at"]
            or row["expires"]<=time.time()):
        raise MappingError("This review is expired or the copy changed. Look up its editions again.",409)
    return json.loads(row["evidence"])
