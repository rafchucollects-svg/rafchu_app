"""Receive a supplier invoice as individually identifiable inventory copies."""
import csv
import io
import json
import re
import unicodedata
from functools import lru_cache

import catalog
import ledger
import products


MAX_COPIES = 5000
MAX_LINES = 1000
MAX_CSV_ROWS = 500
PAGE_SIZE = 30
LOT_ID = re.compile(r"LOT-[0-9A-F]{16}")
MAX_CSV_BYTES = 200 * 1024
CSV_COLUMNS = ("catalog_id", "product_sku", "name", "set_name", "number", "language", "kind", "finish",
               "condition", "grading_company", "grade", "cert_number", "quantity", "ask_eur", "unit_cost_eur",
               "stock_class","consignor_ref","agreement_ref","owner_bps","appraised_market_eur")
LINE_FIELDS = {
    "quantity", "unit_cost_cents", "price_cents", "catalog_id", "product_sku", "name", "set_name", "number",
    "kind", "condition", "language", "finish", "grading_company", "grade", "cert_number",
    "stock_class", "consignor_ref", "agreement_ref", "owner_bps", "appraised_market_cents",
    "buy_in_quote_id", "buy_in_variant",
}
_SUMMARY_FIELDS = ("name", "catalog_id", "product_sku", "set_name", "number", "kind", "language", "condition", "finish",
                   "grading_company", "grade", "cert_number", "price_cents", "stock_class")
_CERT_SPACES=" \t\r\n\u00a0\u2009\u202f"
_CERT_STRIP=str.maketrans('','',_CERT_SPACES)
_CERT_CASE=str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')


def _cert_sql(column):
    # Built-ins keep this index readable by SQLite backup tools without a custom collation.
    for gap in _CERT_SPACES:
        column=f"replace({column},char({ord(gap)}),'')"
    return column+" COLLATE NOCASE"


@lru_cache(maxsize=512)
def grader_key(issuer):
    company=_key(issuer)
    company=company.rstrip('.').rstrip() or company
    initials=re.split(r'[.\s]+',company.strip('. '))
    if len(initials)>1 and all(re.fullmatch(r'[a-z]',part) for part in initials):
        return ''.join(initials)
    return company


def _cert_identity(issuer, printed):
    compact=printed.translate(_CERT_STRIP)
    # Leading zeros are part of a certificate; only remove grouping spaces in numeric serials.
    # An alphanumeric serial can have meaningful punctuation or internal spaces.
    serial=compact if re.fullmatch(r'[0-9]+',compact) else printed.strip().translate(_CERT_CASE)
    return grader_key(issuer),serial


def init_db(conn):
    conn.execute("""CREATE INDEX IF NOT EXISTS graded_certificate_history ON cards(
        grading_company COLLATE NOCASE,cert_number COLLATE NOCASE) WHERE cert_number<>''""")
    conn.execute(f"""CREATE INDEX IF NOT EXISTS graded_certificate_format ON cards(
        {_cert_sql('cert_number')}) WHERE cert_number<>''""")
    conn.execute("""CREATE INDEX IF NOT EXISTS reacquired_certificate_copy ON events(
        json_extract(data,'$.previous_cert_record.card_id'),id) WHERE kind='receive'""")
    conn.execute("""CREATE INDEX IF NOT EXISTS serviced_certificate_copy ON events(
        json_extract(data,'$.previous_cert_record.card_id'),id) WHERE kind='service.returned'""")
    conn.execute("""CREATE INDEX IF NOT EXISTS corrected_certificate_copy ON events(
        json_extract(data,'$.previous_cert_record.card_id'),id) WHERE kind='grading.corrected'""")
    # The lot exists in the immutable audit history. There is no mutable receiving projection.
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS lot_supplier_invoice
        ON events(json_extract(data,'$.supplier_key'),json_extract(data,'$.reference_key'))
        WHERE kind='receive_lot'""")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS lot_identifier
        ON events(json_extract(data,'$.lot_id')) WHERE kind='receive_lot'""")


def _key(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _csv_cents(value, column):
    if not re.fullmatch(r"[0-9]{1,12}(?:[.,][0-9]{1,2})?", value):
        raise ledger.LedgerError(f"Enter {column} as an amount with up to two decimal places.")
    whole, _, fraction = value.replace(",", ".").partition(".")
    cents = int(whole) * 100 + int(fraction.ljust(2, "0") or 0)
    return ledger._money({column:cents}, column)


def _csv_printing(line):
    """An explicit catalogue ID and the supplied printing fields must describe the same card."""
    record = catalog.get(line["catalog_id"])
    for key in ("name", "set_name", "number", "language"):
        value = line.get(key)
        valid = {_key(record[key])}
        if key == "number" and record.get("official_count"):
            valid.add(_key(f"{record['number']}/{record['official_count']}"))
        if key == "language":
            valid.add(_key(record["language_code"]))
        if value and _key(value) not in valid:
            raise ledger.LedgerError(f"The {key.replace('_', ' ')} differs from the supplied catalog ID.")
        line[key] = record[key]
    return record


def _csv_row(row, allocation, conn, fallback_class=""):
    line = {}
    for key in CSV_COLUMNS:
        if key not in ("ask_eur","unit_cost_eur","appraised_market_eur","quantity"):
            value = ledger._text(row, key)
            if value:
                line[key] = value
    if line.get("stock_class"):
        line["stock_class"]=line["stock_class"].lower()
    elif fallback_class:
        line["stock_class"]=fallback_class
    if "owner_bps" in line:
        if not re.fullmatch(r"[0-9]{1,5}",line["owner_bps"]):
            raise ledger.LedgerError("Enter an owner share in basis points, for example 8250 for 82.5%.")
        line["owner_bps"] = int(line["owner_bps"])
    if row.get("appraised_market_eur"):
        line["appraised_market_cents"] = _csv_cents(row["appraised_market_eur"],"appraised_market_eur")
    if line.get("product_sku"):
        product = products.get(conn,line["product_sku"])
        if any(line.get(k) for k in ("catalog_id","grading_company","grade","cert_number","condition","finish","number","set_name")):
            raise ledger.LedgerError("Use the store SKU and omit card edition fields on product lines.")
        if line.get("name",product["name"]) != product["name"] or line.get("kind",product["kind"]).lower() != product["kind"]:
            raise ledger.LedgerError("The supplied name or stock type differs from the product SKU.")
        line.update(kind=product["kind"],name=product["name"],product_sku=product["sku"])
    else:
        line["kind"] = line.get("kind", "graded" if line.get("grading_company") else "raw").lower()
        if line["kind"] not in ("raw","graded"):
            raise ledger.LedgerError("Provide a store SKU for sealed products and accessories.")
    if line["kind"] == "graded":
        if not line.get("grading_company") or not line.get("grade"):
            raise ledger.LedgerError("Graded copies require a grading company and grade.")
    elif any(line.get(k) for k in ("grading_company","grade","cert_number")):
        raise ledger.LedgerError("Remove slab details from this raw copy or select graded.")
    printing = _csv_printing(line) if line.get("catalog_id") else None
    if not line.get("name"):
        raise ledger.LedgerError("Provide a card name or a catalog ID.")
    if not re.fullmatch(r"[0-9]{1,4}", row["quantity"]):
        raise ledger.LedgerError("Enter a whole copy quantity.")
    line["quantity"] = int(row["quantity"])
    line["price_cents"] = _csv_cents(row["ask_eur"], "ask_eur")
    if allocation == "per_unit":
        line["unit_cost_cents"] = _csv_cents(row["unit_cost_eur"], "unit_cost_eur")
    elif row.get("unit_cost_eur"):
        raise ledger.LedgerError("Clear unit_cost_eur when splitting the invoice total equally.")
    cost = line["quantity"] * line.get("unit_cost_cents",0)
    _validated_lines({"lines":[line]}, allocation, cost)
    return dict(line, printing=printing)


def preview_csv(conn, payload):
    """Parse and cross-check supplier rows without receiving stock or calling providers."""
    content = payload.get("content")
    allocation = payload.get("allocation")
    fallback_class=payload.get("fallback_class","")
    if fallback_class not in ("","used","new"):
        raise ledger.LedgerError("Choose Used or New for unclassified CSV rows, or supply the class on each row.")
    if allocation not in ("per_unit","equal"):
        raise ledger.LedgerError("Choose a cost allocation before importing.")
    if not isinstance(content,str) or not content.strip() or len(content.encode("utf-8")) > MAX_CSV_BYTES:
        raise ledger.LedgerError("Choose a non-empty supplier CSV of up to 200 KiB of UTF-8 text.")
    content = content.lstrip("\ufeff")
    first = content.partition("\n")[0].strip()
    # Detect the delimiter from column names alone so a comma in a price or name cannot switch formats.
    delimiter = next((d for d in (",",";","\t") if d in first), ",")
    reader = csv.reader(io.StringIO(content,newline=""), delimiter=delimiter, strict=True)
    try:
        headers = [cell.strip().casefold() for cell in next(reader, [])]
        unknown = set(headers) - set(CSV_COLUMNS)
        if not headers or not all(headers) or len(headers) != len(set(headers)) or unknown:
            raise ledger.LedgerError("Use the unique column names from the receiving template.")
        required = {"quantity","ask_eur"}
        if allocation == "per_unit":
            required.add("unit_cost_eur")
        if not required.issubset(headers) or not {"name","catalog_id","product_sku"}.intersection(headers):
            raise ledger.LedgerError("Include a name, catalog_id or product_sku and the required totals and quantity columns.")
        lines, issues, seen_certs = [], [], set()
        record_count, quantity, cost = 0, 0, 0
        for cells in reader:
            if not cells or not any(cell.strip() for cell in cells):
                continue
            record_count += 1
            if record_count > MAX_CSV_ROWS:
                raise ledger.LedgerError(f"A supplier CSV can contain up to {MAX_CSV_ROWS} card lines.")
            try:
                if len(cells) != len(headers):
                    raise ledger.LedgerError("The column count differs from the header. Quote names or amounts containing the delimiter.")
                row = _csv_row({k:v.strip() for k,v in zip(headers,cells)},allocation,conn,fallback_class)
                if row.get("cert_number"):
                    normalized = _cert_identity(row["grading_company"],row["cert_number"])
                    if normalized in seen_certs:
                        raise ledger.LedgerError("This grading certificate is already in the file.")
                    prior_certificate(conn,row)
                    seen_certs.add(normalized)
                quantity += row["quantity"]
                cost += row["quantity"] * row.get("unit_cost_cents",0)
                lines.append(row)
            except (ledger.LedgerError, catalog.CatalogError) as exc:
                issues.append({"row":reader.line_num,"message":str(exc)})
            if len(issues) >= 20:
                break
    except csv.Error:
        raise ledger.LedgerError(f"Invalid quoted CSV near row {reader.line_num}.") from None
    if not record_count:
        raise ledger.LedgerError("The supplier file contains column names but no cards.")
    if quantity > MAX_COPIES:
        raise ledger.LedgerError(f"A receiving lot can contain up to {MAX_COPIES} copies.")
    if issues:
        return {"lines":[], "issues":issues, "copy_count":0, "line_cost_cents":0}
    _check_consignment_lot(lines,allocation,cost)
    return {"lines":lines, "issues":[], "copy_count":quantity, "line_cost_cents":cost}


def _check_consignment_lot(lines, allocation, total):
    consigned=[line for line in lines if line.get("stock_class")=="consigned"]
    if not consigned:
        return
    if len(consigned)!=len(lines) or allocation!="per_unit" or total:
        raise ledger.LedgerError("Receive consigned units in their own lot with zero acquisition costs per copy.")
    agreements={(ledger._text(line,"consignor_ref",required=True).upper(),
                 ledger._text(line,"agreement_ref",required=True),line.get("owner_bps")) for line in consigned}
    if len(agreements)!=1:
        raise ledger.LedgerError("Use a separate consignment lot for each owner and agreement.")


def _validated_lines(payload, allocation, total):
    import consignment
    lines = payload.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= MAX_LINES:
        raise ledger.LedgerError(f"Enter between 1 and {MAX_LINES:,} receipt lines.")
    count, entered_cost = 0, 0
    for i, line in enumerate(lines, 1):
        if not isinstance(line, dict) or set(line) - LINE_FIELDS:
            raise ledger.LedgerError(f"Check the fields supplied for lot line {i}.")
        quantity = line.get("quantity")
        if type(quantity) is not int or not 1 <= quantity <= MAX_COPIES:
            raise ledger.LedgerError(f"Line {i} needs a whole quantity between 1 and {MAX_COPIES}.")
        count += quantity
        if count > MAX_COPIES:
            raise ledger.LedgerError(f"One receiving lot can contain up to {MAX_COPIES} copies.")
        if quantity > 1 and ledger._text(line, "cert_number"):
            raise ledger.LedgerError(f"Enter each certified slab on its own line. Check line {i}.")
        kind = ledger._text(line, "kind", "raw").lower()
        if not line.get("product_sku") and kind == "raw" and not (ledger._text(line, "finish") and ledger._text(line, "condition")):
            raise ledger.LedgerError(f"Confirm the physical finish and condition on line {i}.")
        ledger._money(line, "price_cents")
        if allocation == "per_unit":
            entered_cost += quantity * ledger._money(line, "unit_cost_cents")
        elif "unit_cost_cents" in line:
            raise ledger.LedgerError(f"Remove the unit cost on line {i} when splitting the lot total.")
        consignment.intake_terms(line,line.get("unit_cost_cents",0),kind=kind if not line.get("product_sku") else "product")
    if allocation == "per_unit" and entered_cost != total:
        raise ledger.LedgerError("The sum of all unit costs must equal the supplier invoice total.")
    _check_consignment_lot(lines,allocation,total)
    return lines, count


def proportional_amounts(total, weights):
    """Allocate whole cents by largest remainder, using copy order to break exact ties."""
    denominator = sum(weights)
    if not denominator or any(weight <= 0 for weight in weights):
        raise ledger.LedgerError("Each physical copy needs a positive agreed value.")
    parts = [divmod(total * weight, denominator) for weight in weights]
    amounts = [part[0] for part in parts]
    remaining = total - sum(amounts)
    for index in sorted(range(len(parts)), key=lambda i: -parts[i][1])[:remaining]:
        amounts[index] += 1
    return amounts


def weighted_costs(total, lines):
    return proportional_amounts(total, [line["price_cents"] for line in lines for _ in range(line["quantity"])])


def receive_lot(conn, actor, payload, at, *, approved_quotes=None, proportional=False):
    """ledger.run owns the write transaction, role check, replay key and rollback."""
    if not conn.in_transaction:
        raise RuntimeError("Receive a lot through the stock ledger")
    if any(payload.get(k) not in (None,'') for k in ('stock_class','consignor_ref','agreement_ref','owner_bps','appraised_market_cents')):
        raise ledger.LedgerError('Set the stock class and consignment terms on each lot line.')
    supplier = ledger._text(payload, "supplier", required=True)
    reference = ledger._text(payload, "reference", required=True)
    location = ledger._text(payload, "location", required=True)
    allocation = payload.get("allocation")
    if allocation not in ("per_unit", "equal") and not (proportional and allocation == "proportional"):
        raise ledger.LedgerError("Choose per-copy costs or split the lot total equally.")
    total = ledger._money(payload, "total_cost_cents")
    lines, count = _validated_lines(payload, allocation, total)
    supplier_key, reference_key = _key(supplier), _key(reference)
    prior = conn.execute("""SELECT json_extract(data,'$.lot_id') FROM events WHERE kind='receive_lot'
        AND json_extract(data,'$.supplier_key')=? AND json_extract(data,'$.reference_key')=?""",
                         (supplier_key, reference_key)).fetchone()
    if prior:
        raise ledger.LedgerError(f"This supplier invoice was already received in {prior[0]}.", 409)

    lot_id = ledger._id("LOT")
    allocated = iter(weighted_costs(total, lines)) if allocation == "proportional" else None
    base, spare = divmod(total, count)
    items = []
    for line_no, line in enumerate(lines, 1):
        copies = []
        quote_id = line.get("buy_in_quote_id")
        quote_cache = ({quote_id: (actor["id"],approved_quotes[quote_id])} if approved_quotes else {})
        for _ in range(line["quantity"]):
            if allocated is not None:
                cost = next(allocated)
            elif allocation == "equal":
                cost = base + int(spare > 0)
                spare = max(spare - 1, 0)
            else:
                cost = line["unit_cost_cents"]
            try:
                receipt = ledger._receive(conn, actor, dict(line, reference=reference, location=location,
                                          cost_cents=cost), at,
                                          intake={"lot_id":lot_id, "supplier":supplier, "lot_line":line_no},
                                          quote_cache=quote_cache)
            except ledger.LedgerError as exc:
                raise ledger.LedgerError(f"Line {line_no}: {exc}", exc.status) from None
            card = receipt["card"]
            copies.append({"card_id":card["id"], "event_id":receipt["event_id"], "cost_cents":cost})
        item = {field:card.get(field, "") for field in _SUMMARY_FIELDS if field!="stock_class" or card.get(field)}
        items.append(dict(item, line=line_no, copies=copies, quantity=len(copies),
                          line_cost_cents=sum(copy["cost_cents"] for copy in copies)))
    lot = dict(lot_id=lot_id, supplier=supplier, reference=reference, location=location,
               allocation=allocation, total_cost_cents=total, copy_count=count, lines=items)
    event = ledger._record(conn, actor, "receive_lot",
                           dict(lot, supplier_key=supplier_key, reference_key=reference_key), at)
    return {"lot":dict(lot, event_id=event, created_at=at, actor_name=actor["name"])}


def verify_event(record, pending):
    """Reconcile each closed lot to the ordered per-copy receipts in the same write."""
    kind, data = record["kind"], record["data"]
    if kind == "receive" and "lot_id" in data:
        if len(pending) >= MAX_COPIES:
            return f"Receiving lot exceeds its copy limit at event {record['id']}"
        pending.append(record)
        return None
    if kind != "receive_lot":
        return f"Receiving lot has no closing receipt before event {record['id']}" if pending else None

    error = f"Receiving lot differs from its copy receipts at event {record['id']}"
    try:
        if (not pending or data["copy_count"] != len(pending) or not LOT_ID.fullmatch(data["lot_id"])
                or data["supplier_key"] != _key(data["supplier"]) or data["reference_key"] != _key(data["reference"])
                or data["allocation"] not in ("equal", "per_unit", "proportional")):
            return error
        base, extra = divmod(data["total_cost_cents"], len(pending))
        allocated = weighted_costs(data["total_cost_cents"], data["lines"]) if data["allocation"] == "proportional" else None
        index, total = 0, 0
        for number, line in enumerate(data["lines"], 1):
            if not line["copies"] or line["line"] != number or line["quantity"] != len(line["copies"]):
                return error
            subtotal = 0
            for copy in line["copies"]:
                if index >= len(pending):
                    return error
                event = pending[index]
                intake = event["data"]
                card = intake["card"]
                cost = copy["cost_cents"]
                if (copy["card_id"] != event["card_id"] or copy["event_id"] != event["id"]
                        or any(event[k] != record[k] for k in ("actor_id","actor_name","actor_role","created_at"))
                        or any(intake[k] != data[k] for k in ("supplier","reference","lot_id"))
                        or intake["lot_line"] != number or intake["cost_cents"] != cost or card["cost_cents"] != cost
                        or card["location"] != data["location"] or card["status"] != "in_stock"
                        or any(line.get(key,"") != card.get(key,"") for key in _SUMMARY_FIELDS)):
                    return error
                expected = base + int(index < extra) if data["allocation"] == "equal" else line["copies"][0]["cost_cents"]
                if allocated is not None:
                    expected = allocated[index]
                if cost != expected:
                    return error
                subtotal += cost
                index += 1
            if subtotal != line["line_cost_cents"]:
                return error
            total += subtotal
        if index != len(pending) or total != data["total_cost_cents"]:
            return error
    except (KeyError, TypeError, ValueError, AttributeError):
        return error
    pending.clear()
    return None


def recent(conn, q="", before=None):
    q = _key(ledger._text({"q":q}, "q"))
    where = ["kind='receive_lot'"]
    params = []
    if before is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,17}", str(before)):
            raise ledger.LedgerError("Invalid receiving history cursor.")
        where.append("id < ?")
        params.append(int(before))
    if q:
        where.append("""(instr(json_extract(data,'$.supplier_key'),?) OR
            instr(json_extract(data,'$.reference_key'),?) OR instr(lower(json_extract(data,'$.lot_id')),?))""")
        params.extend([q,q,q])
    columns = ("lot_id","supplier","reference","location","copy_count","total_cost_cents")
    selected = ", ".join(f"json_extract(data,'$.{column}') AS {column}" for column in columns)
    rows = conn.execute(f"SELECT id AS event_id, created_at, actor_name, {selected} FROM events WHERE "
                        + " AND ".join(where) + " ORDER BY id DESC LIMIT ?", [*params,PAGE_SIZE + 1]).fetchall()
    return {"lots":[dict(row) for row in rows[:PAGE_SIZE]],
            "next_before":rows[PAGE_SIZE-1]["event_id"] if len(rows) > PAGE_SIZE else None}


def details(conn, lot_id):
    if not isinstance(lot_id, str) or not LOT_ID.fullmatch(lot_id):
        raise ledger.LedgerError("Invalid receiving lot ID.")
    row = conn.execute("""SELECT id, created_at, actor_name, data FROM events
        WHERE kind='receive_lot' AND json_extract(data,'$.lot_id')=?""", (lot_id,)).fetchone()
    if not row:
        raise ledger.LedgerError("Receiving lot not found.", 404)
    lot = json.loads(row["data"])
    lot.pop("supplier_key")
    lot.pop("reference_key")
    return {"lot":dict(lot, event_id=row["id"], created_at=row["created_at"], actor_name=row["actor_name"])}


def prior_certificate(conn, card):
    """A financial sale can still be in the shop's physical custody pending handover."""
    if not card.get('cert_number'):
        return {}
    import fulfillment
    identity=_cert_identity(card['grading_company'],card['cert_number'])
    compact=card['cert_number'].translate(_CERT_STRIP)
    matches = conn.execute(f"""SELECT c.id,c.grading_company,c.cert_number,c.status,c.location,e.id disposal_id,e.kind FROM cards c
        LEFT JOIN events e ON e.id=(SELECT max(id) FROM events WHERE card_id=c.id AND kind IN ('sell','writeoff','return_consignment'))
        WHERE c.cert_number<>'' AND c.id<>?
        AND {_cert_sql('c.cert_number')}=? ORDER BY e.id DESC""",
        (card.get('id',''),compact))
    previous = {}
    for row in matches:
        if _cert_identity(row['grading_company'],row['cert_number'])!=identity:
            continue
        if row['status'] in ('in_stock','held'):
            raise ledger.LedgerError(f"A copy with this grading certificate is already in stock as {row['id']}.",409)
        if row['status']=='sold' and fulfillment.sold_copy_on_site(conn,row['id'],row['disposal_id'],row['location']):
            raise ledger.LedgerError(f"This grading certificate is still in store custody on {row['id']}. Review its handover before intake.",409)
        if not previous and row['disposal_id']:
            previous=dict(previous_cert_record=dict(card_id=row['id'],disposal_event=row['disposal_id'],disposal_kind=row['kind']))
    return previous


def valid_prior_certificate(conn, event):
    """Verify a claimed previous disposition against the same grader and printed certificate."""
    data=event['data']
    previous=data['previous_cert_record']
    if (not isinstance(previous,dict) or type(previous.get('disposal_event')) is not int
            or not 0<previous['disposal_event']<event['id'] or not isinstance(previous.get('card_id'),str)
            or previous.get('disposal_kind') not in ('sell','writeoff','return_consignment')):
        return False
    row=conn.execute("""SELECT e.id,e.card_id,e.kind,json_extract(e.data,'$.card.grading_company') company,
        json_extract(e.data,'$.card.cert_number') certificate FROM events e WHERE e.id=? AND e.id<?
        AND e.card_id=? AND e.card_id<>? AND e.kind IN ('sell','writeoff','return_consignment')
        AND e.id=(SELECT max(id) FROM events WHERE card_id=e.card_id AND id<? AND kind IN ('sell','writeoff','return_sale','return_consignment'))""",
        (previous['disposal_event'],event['id'],previous.get('card_id'),event['card_id'],event['id'])).fetchone()
    return bool(row and data['card']['cert_number'] and row['kind']==previous.get('disposal_kind') and
                _cert_identity(row['company'],row['certificate'])==_cert_identity(data['card']['grading_company'],data['card']['cert_number']))


