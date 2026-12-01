"""Settle price-checker offers against their quotes and the shop's current buy-in rates."""
import json

import buy_in_quotes
import checkout
import ledger
import price_checker_drafts
import receiving
import shifts
import store_credit


DEFAULT_RATES = {"cash_bps": 6500, "credit_bps": 8000, "revision": 0}
METHODS = ("cash", "bank", "store_credit", "trade")


def init_db(db):
    price_checker_drafts.init_db(db)
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS buy_in_deal_references
                  ON events(json_extract(data,'$.reference_key')) WHERE kind='buy_in.settled'""")
    db.execute("CREATE INDEX IF NOT EXISTS buy_in_rate_changes ON events(id) WHERE kind='buy_in.rates'")
    db.execute("""CREATE INDEX IF NOT EXISTS buy_in_settled_lots ON events(json_extract(data,'$.lot_id'))
                  WHERE kind='buy_in.settled'""")
    db.execute("""CREATE INDEX IF NOT EXISTS buy_in_received_quotes
                  ON events(json_extract(data,'$.buy_in_quote.quote_id'))
                  WHERE kind='receive' AND json_extract(data,'$.buy_in_quote.quote_id') IS NOT NULL""")


def settings(db):
    row = db.execute("SELECT id,data FROM events WHERE kind='buy_in.rates' ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return DEFAULT_RATES.copy()
    return dict(json.loads(row["data"]), revision=row["id"])


def _fields(data, allowed, label):
    if not isinstance(data, dict) or set(data) - allowed:
        raise ledger.LedgerError(f"Check the supplied fields for {label}.")


def _check_revision(payload, key, rates):
    if type(payload.get(key)) is not int or payload[key] != rates["revision"]:
        raise ledger.LedgerError("The shop's offer percentages changed. Review the updated offers.", 409)


def set_rates(db, actor, payload, at):
    _fields(payload, set(DEFAULT_RATES), "shop offer percentages")
    rates = settings(db)
    _check_revision(payload, "revision", rates)
    new = {k: payload.get(k) for k in ("cash_bps", "credit_bps")}
    if any(type(value) is not int or not 1 <= value <= 10000 for value in new.values()):
        raise ledger.LedgerError("Enter each offer percentage between 0.01% and 100%.")
    if all(new[k] == rates[k] for k in new):
        return {"settings": rates}
    event = ledger._record(db, actor, "buy_in.rates", new, at)
    return {"settings": dict(new, revision=event)}


def _offer(market_cents, rate):
    return (market_cents * rate + 5000) // 10000


def offer_for_quote(quote, rates):
    """Preview both per-copy counter offers using one revision of the shop's rates."""
    market = quote['market_cents']
    if quote['status'] in ('expired', 'offline') or not market:
        market = None
    return dict(currency='EUR', market_cents=market,
                cash_cents=_offer(market, rates['cash_bps']) if market is not None else None,
                credit_cents=_offer(market, rates['credit_bps']) if market is not None else None,
                cash_bps=rates['cash_bps'], credit_bps=rates['credit_bps'], rates_revision=rates['revision'])


def _line(db, actor, requested, rate):
    _fields(requested, {"quote_id", "quantity", "market_cents", "manual", "suggested_market_cents", "cert_number"},
            "a deal line")
    quote_id = ledger._text(requested, "quote_id", required=True, limit=40)
    if db.execute("""SELECT id FROM events WHERE kind='receive'
                     AND json_extract(data,'$.buy_in_quote.quote_id')=? LIMIT 1""", (quote_id,)).fetchone():
        raise ledger.LedgerError("This price check has already been received. Start a new check for another deal.", 409)
    row = buy_in_quotes._load(db,quote_id)
    if row["actor_id"] != actor["id"]:
        raise ledger.LedgerError("Attach a purchase quote opened by this operator.",403)
    quote = buy_in_quotes._view(db,row)
    if quote["status"] == "expired":
        raise ledger.LedgerError("The price check expired. Refresh this card before settling.", 409)
    printing = quote["printing"]
    quantity = requested.get("quantity", 1)
    if type(quantity) is not int or not 1 <= quantity <= receiving.MAX_COPIES:
        raise ledger.LedgerError("Enter a positive whole number of copies within the receiving limit.")
    market = ledger._money(requested, "market_cents", minimum=1)
    manual = requested.get("manual", False)
    if type(manual) is not bool:
        raise ledger.LedgerError("Choose a quoted or manual market value.")
    suggestion = quote["market_cents"]
    reviewed = requested.get("suggested_market_cents")
    if reviewed is not None:
        ledger._money(requested, "suggested_market_cents", minimum=1)
    if (manual or "suggested_market_cents" in requested) and reviewed != suggestion:
        raise ledger.LedgerError("The market comparison changed. Review the updated offer.", 409)
    if not manual and suggestion is None:
        raise ledger.LedgerError("Review a manual market value or wait for a priced comparison.", 409)
    if not manual and market != suggestion:
        raise ledger.LedgerError("The market comparison changed. Review the updated offer.", 409)
    line = {k: printing[k] for k in ("name", "set_name", "number", "language", "condition", "finish", "catalog_id")}
    kind = printing.get("kind", "raw")
    if kind == "graded":
        line.update(grading_company=printing["grading_company"], grade=printing["grade"])
    cert = ledger._text(requested, "cert_number")
    if cert:
        line["cert_number"] = cert
    unit_cost = _offer(market, rate)
    line.update(kind=kind, quantity=quantity, stock_class="used", buy_in_quote_id=quote_id,
                buy_in_variant=printing.get("variant") or "", price_cents=market, unit_cost_cents=unit_cost)
    offer = dict(quote_id=quote_id, quantity=quantity, market_cents=market,
                 market_source="manual" if manual else quote["market_source"], unit_offer_cents=unit_cost,
                 suggested_market_cents=suggestion, suggested_market_source=quote["market_source"])
    return line, offer


def _terms(db, actor, payload):
    _fields(payload, {"reference", "location", "method", "rates_revision", "lines", "transfer_reference",
                      "commitment", "shift_id", "negotiated_total_cents", "trade", "preview_id", "draft_revision"}, "the deal")
    reference = ledger._text(payload, "reference", required=True, limit=128)
    if reference.upper().startswith('CO-') and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='customer_offers'").fetchone() and db.execute(
            "SELECT 1 FROM customer_offers WHERE offer_id=?",(reference.upper(),)).fetchone():
        raise ledger.LedgerError("Open this customer offer from the shop queue to approve it.",409)
    reference_key = receiving._key(reference)
    if db.execute("""SELECT id FROM events WHERE kind='buy_in.settled'
                     AND json_extract(data,'$.reference_key')=?""", (reference_key,)).fetchone():
        raise ledger.LedgerError("This deal reference has already been settled.", 409)
    method = ledger._text(payload, "method", required=True)
    if method not in METHODS:
        raise ledger.LedgerError("Choose cash, bank transfer, store credit or an inventory trade.")
    if method != "trade" and "trade" in payload:
        raise ledger.LedgerError("Select an inventory trade for outgoing shop copies.")
    if method == "store_credit":
        store_credit._manager(actor)
    elif "commitment" in payload:
        raise ledger.LedgerError("A voucher can only be issued for a store-credit deal.")
    transfer = ledger._text(payload, "transfer_reference", limit=140)
    if transfer and method != "bank":
        raise ledger.LedgerError("A transfer reference belongs to a bank transfer.")
    rates = settings(db)
    _check_revision(payload, "rates_revision", rates)
    rate = rates["credit_bps"] if method == "store_credit" else rates["cash_bps"]
    requested = payload.get("lines")
    if not isinstance(requested, list) or not 1 <= len(requested) <= receiving.MAX_LINES:
        raise ledger.LedgerError(f"Choose between 1 and {receiving.MAX_LINES} deal lines.")
    lines, offers = [], []
    for index, item in enumerate(requested, 1):
        try:
            line, offer = _line(db, actor, item, rate)
        except ledger.LedgerError as error:
            raise ledger.LedgerError(f"Line {index}: {error}", error.status) from None
        lines.append(line)
        offers.append(offer)
    if sum(line["quantity"] for line in lines) > receiving.MAX_COPIES:
        raise ledger.LedgerError("The deal exceeds the receiving copy limit.")
    return reference,method,rates,lines,offers,transfer


def _trade_stock(db,trade):
    _fields(trade,{"outgoing","cash_direction","cash_cents"},"the inventory trade")
    direction = trade.get("cash_direction")
    cash = ledger._money(trade,"cash_cents")
    if direction not in ("paid","received","none") or (direction == "none") != (cash == 0):
        raise ledger.LedgerError("Choose whether the shop pays or receives the cash difference.")
    outgoing = trade.get("outgoing")
    if not isinstance(outgoing,list) or not 1 <= len(outgoing) <= checkout.MAX_LINES:
        raise ledger.LedgerError(f"Choose between 1 and {checkout.MAX_LINES} outgoing shop copies.")
    copies, seen = [], set()
    for row in outgoing:
        _fields(row,{"card_id","expected_price_cents","expected_stock_event","agreed_value_cents"},"an outgoing copy")
        card_id = ledger._text(row,"card_id",required=True).upper()
        if card_id in seen:
            raise ledger.LedgerError("The same outgoing copy was selected twice.",409)
        seen.add(card_id)
        card = ledger._available(db,{"card_id":card_id})
        if card.get("stock_class") == "consigned" or card["kind"] not in ("raw","graded"):
            raise ledger.LedgerError("Choose an available, shop-owned card for the trade.",409)
        checkout.require_stock_revision(db,card_id,row.get("expected_stock_event"))
        if ledger._money(row,"expected_price_cents") != card["price_cents"]:
            raise ledger.LedgerError("An outgoing asking price changed. Review the selected copy.",409)
        copies.append(dict(card_id=card_id,name=card["name"],agreed_value_cents=ledger._money(row,"agreed_value_cents",minimum=1)))
    return copies,direction,cash


def _preview(db,actor,payload,terms):
    _,method,_,lines,_,_ = terms
    suggested = sum(line["quantity"] * line["unit_cost_cents"] for line in lines)
    receiving._validated_lines({"lines":lines},"per_unit",suggested)
    ledger._text(payload,"location","Main store",required=True)
    acquisition = suggested
    outgoing, sale, direction, cash = [], 0, "none", 0
    if method == "trade":
        outgoing,direction,cash = _trade_stock(db,payload.get("trade"))
        incoming_value = sum(line["quantity"] * line["price_cents"] for line in lines)
        outgoing_value = sum(card["agreed_value_cents"] for card in outgoing)
        acquisition = incoming_value if direction == "received" else outgoing_value + cash
    negotiated = "negotiated_total_cents" in payload
    if negotiated:
        acquisition = ledger._money(payload,"negotiated_total_cents",minimum=1)
    if not acquisition:
        raise ledger.LedgerError("The selected deal offer rounds to zero.")
    ledger._money({"acquisition_cents":acquisition},"acquisition_cents",minimum=1)
    drawer = shifts.basket_context(db,actor,payload,cash=method=="cash" or cash>0) if method in ("cash","trade") else {}
    if method == "trade":
        sale = acquisition - cash if direction == "paid" else acquisition + cash
        ledger._money({"sale_cents":sale},"sale_cents",minimum=1)
        amounts = receiving.proportional_amounts(sale,[card["agreed_value_cents"] for card in outgoing])
        for card,amount,row in zip(outgoing,amounts,payload["trade"]["outgoing"]):
            if amount < 1:
                raise ledger.LedgerError("The agreed trade total must allocate at least one cent to each outgoing copy.")
            if actor["role"] == "staff" and amount != row["expected_price_cents"]:
                raise ledger.LedgerError("A manager must record a sale at a different price.",403)
            card["allocated_cents"] = amount
    elif method == "cash":
        direction, cash = "paid", acquisition
    incoming = []
    costs = iter(receiving.weighted_costs(acquisition,lines)) if negotiated or method == "trade" else None
    for line in lines:
        copy_costs = ([next(costs) for _ in range(line["quantity"])] if costs is not None
                      else [line["unit_cost_cents"]] * line["quantity"])
        incoming.append(dict(quote_id=line["buy_in_quote_id"],name=line["name"],quantity=line["quantity"],
                             agreed_value_cents=line["price_cents"],allocated_cents=sum(copy_costs),copy_costs_cents=copy_costs))
    result = dict(suggested_total_cents=suggested,acquisition_cents=acquisition,sale_cents=sale,cash_direction=direction,
                  cash_cents=cash,incoming=incoming,outgoing=outgoing)
    body = {k:v for k,v in payload.items() if k not in ("preview_id","commitment","draft_revision")}
    result["preview_id"] = ledger._digest(dict(actor=actor["id"],terms=body,drawer=drawer,allocation=result))
    return result


def preview(db,actor,payload):
    # All inputs in a preview must come from the same register snapshot.
    import accounts
    accounts.check_role(actor,buy_in_quotes.TEAM)
    if db.in_transaction:
        return _preview(db,actor,payload,_terms(db,actor,payload))
    with db:
        db.execute("BEGIN")
        return _preview(db,actor,payload,_terms(db,actor,payload))


def settle(db, actor, payload, at):
    if 'customer_offer' in payload:
        import customer_offers
        return customer_offers.approve(db,actor,payload,at)
    terms = _terms(db,actor,payload)
    reference,method,rates,lines,offers,transfer = terms
    if "draft_revision" in payload:
        price_checker_drafts.check_settlement(db,actor,payload["draft_revision"],reference)
    reviewed = None
    if method == "trade" or "negotiated_total_cents" in payload or "preview_id" in payload:
        reviewed = _preview(db,actor,payload,terms)
        if payload.get("preview_id") != reviewed["preview_id"]:
            raise ledger.LedgerError("Review and confirm the current deal allocation before settling.",409)
    result = book_deal(db,actor,payload,at,reference,method,rates,lines,offers,transfer=transfer,reviewed=reviewed)
    price_checker_drafts.clear_settled(db,actor,reference)
    return result


def _book_trade(db,actor,payload,at,reference,lot_id,reviewed):
    """Issue a physical checkout receipt. Only cash actually paid out needs a separate drawer movement."""
    outgoing = reviewed["outgoing"]
    sale, direction, cash = reviewed["sale_cents"],reviewed["cash_direction"],reviewed["cash_cents"]
    trade_value = sale - cash if direction == "received" else sale
    tenders = [dict(method="trade_in",amount_cents=trade_value)]
    if direction == "received":
        tenders.append(dict(method="cash",amount_cents=cash))
    sale_lines = [dict(card_id=card["card_id"],expected_price_cents=row["expected_price_cents"],
                       expected_stock_event=row["expected_stock_event"],amount_cents=card["allocated_cents"],
                       reason="Agreed inventory trade " + reference)
                  for card,row in zip(outgoing,payload["trade"]["outgoing"])]
    checkout_payload = dict(reference=reference,lines=sale_lines,tenders=tenders)
    if "shift_id" in payload:
        checkout_payload["shift_id"] = payload["shift_id"]
    receipt = checkout.record(db,actor,checkout_payload,at,trade_lot_id=lot_id)["receipt"]
    trade = dict(outgoing=outgoing,sale_cents=sale,cash_direction=direction,cash_cents=cash,receipt_id=receipt["id"])
    links = {"trade": trade}
    if "shift_id" in receipt:
        links["shift_id"] = receipt["shift_id"]
        if direction == "paid":
            _,event = shifts.purchase_outflow(db,actor,payload,cash,reference,at,trade=True)
            links["movement_event_id"] = event
    return links


def book_deal(db,actor,payload,at,reference,method,rates,lines,offers,*,transfer='',approved_quotes=None,ready_event=None,reviewed=None):
    """Record validated deal terms and stock, voucher or cash movements in the same transaction."""
    amount = sum(line["quantity"] * line["unit_cost_cents"] for line in lines)
    proportional = method == "trade" or "negotiated_total_cents" in payload
    if proportional:
        amount = reviewed["acquisition_cents"]
        lines = [{k:v for k,v in line.items() if k!="unit_cost_cents"} for line in lines]
    if not amount:
        raise ledger.LedgerError("The selected deal offer rounds to zero.")
    lot = dict(lines=lines, allocation="proportional" if proportional else "per_unit", total_cost_cents=amount, reference=reference,
               location=ledger._text(payload, "location", "Main store", required=True))
    deal = dict(reference=reference, reference_key=receiving._key(reference), method=method, amount_cents=amount,
                currency="EUR", rates=rates, lines=offers)
    if proportional:
        deal.update(suggested_total_cents=reviewed["suggested_total_cents"],allocation="proportional")
        if "negotiated_total_cents" in payload:
            deal["negotiated_total_cents"] = payload["negotiated_total_cents"]
    if ready_event is not None:
        deal.update(customer_offer=reference,ready_event=ready_event,condition_approved=True)
    if method == "store_credit":
        result = store_credit.receive_trade_in(db, actor, dict(lot=lot, commitment=payload.get("commitment"),
                                                              confirm=True), at,approved_quotes=approved_quotes,proportional=proportional)
        deal.update(credit_id=result["credit"]["id"], credit_event_id=result["event_id"])
    else:
        supplier = "Inventory trade" if method == "trade" else "Counter buyout"
        result = receiving.receive_lot(db, actor, dict(lot, supplier=supplier), at,approved_quotes=approved_quotes,proportional=proportional)
        if method == "trade":
            deal.update(_book_trade(db,actor,payload,at,reference,result["lot"]["lot_id"],reviewed))
        elif method == "bank":
            deal["transfer_reference"] = transfer
        else:
            drawer_id,movement_event=shifts.purchase_outflow(db,actor,payload,amount,reference,at)
            deal.update(shift_id=drawer_id,movement_event_id=movement_event)
    deal.update(lot_id=result["lot"]["lot_id"], lot_event_id=result["lot"]["event_id"])
    event = ledger._record(db, actor, "buy_in.settled", deal, at)
    return dict(result, event_id=event, deal=dict(deal, event_id=event, created_at=at))


def _linked(db, event, number, kind):
    row = db.execute("SELECT kind,data,actor_id,created_at FROM events WHERE id=? AND id<?",
                     (number, event["id"])).fetchone()
    if (not row or row["kind"] != kind or row["actor_id"] != event["actor_id"]
            or row["created_at"] != event["created_at"]):
        raise ValueError
    return json.loads(row["data"])


def receipt_offer(db, receipt):
    """Return the settled offer for this physical unit from its immutable deal line."""
    number=receipt.get("lot_line")
    if not receipt.get("buy_in_quote") or not receipt.get("lot_id") or type(number) is not int or number<1:
        return None
    row=db.execute("""SELECT json_extract(data,?) FROM events WHERE kind='buy_in.settled'
                      AND json_extract(data,'$.lot_id')=?""",(f"$.lines[{number-1}]",receipt["lot_id"])).fetchone()
    if row and row[0]:
        offer=json.loads(row[0])
        if offer["quote_id"]==receipt["buy_in_quote"]["quote_id"]:
            return offer
    return None


def _verify_lines(db, event, deal, lot, rate):
    if len(deal["lines"]) != len(lot["lines"]):
        return False
    proportional = deal.get("allocation") == "proportional"
    if lot["allocation"] != ("proportional" if proportional else "per_unit"):
        return False
    if proportional:
        if (deal["method"] != "trade" and "negotiated_total_cents" not in deal
                or deal.get("negotiated_total_cents",deal["amount_cents"]) != deal["amount_cents"]
                or deal["suggested_total_cents"] != sum(o["quantity"]*_offer(o["market_cents"],rate) for o in deal["lines"])):
            return False
        costs = iter(receiving.weighted_costs(deal["amount_cents"],lot["lines"]))
    for offer, line in zip(deal["lines"], lot["lines"]):
        market = offer["market_cents"]
        unit = _offer(market, rate)
        if (line["quantity"] != offer["quantity"] or market <= 0 or line["price_cents"] != market
                or offer["unit_offer_cents"] != unit or (not proportional and line["line_cost_cents"] != unit * line["quantity"])):
            return False
        for copy in line["copies"]:
            receipt = _linked(db, event, copy["event_id"], "receive")
            quote = receipt["buy_in_quote"]
            quoted = quote["market_cents"]
            if (receipt["cost_cents"] != (next(costs) if proportional else unit) or receipt["card"].get("stock_class") != "used"
                    or quote["quote_id"] != offer["quote_id"]):
                return False
            if "suggested_market_cents" in offer:
                if offer["suggested_market_cents"] != quoted or offer["suggested_market_source"] != quote["market_source"]:
                    return False
                if offer["market_source"] == "manual":
                    continue
            source = quote["market_source"] if quoted is not None else "manual"
            if offer["market_source"] != source or (quoted is not None and quoted != market):
                return False
    return True


def _verify_trade(db,event,deal,lot):
    trade = deal["trade"]
    if lot["supplier"] != "Inventory trade" or deal["allocation"] != "proportional":
        raise ValueError
    direction,cash,sale = trade["cash_direction"],trade["cash_cents"],trade["sale_cents"]
    if (direction not in ("paid","received","none") or type(cash) is not int or cash < 0
            or (direction == "none") != (cash == 0) or sale <= 0):
        raise ValueError
    acquisition = deal["amount_cents"]
    outgoing = trade["outgoing"]
    if "negotiated_total_cents" not in deal:
        base = (sum(o["market_cents"]*o["quantity"] for o in deal["lines"]) if direction == "received"
                else sum(o["agreed_value_cents"] for o in outgoing) + cash)
        if acquisition != base:
            raise ValueError
    if sale != (acquisition-cash if direction=="paid" else acquisition+cash):
        raise ValueError
    receipt = _linked(db,event,trade["receipt_id"],checkout.RECEIPT_KIND)
    tender = [dict(method="trade_in",amount_cents=sale-cash if direction=="received" else sale)]
    if direction == "received":
        tender.append(dict(method="cash",amount_cents=cash))
    if (receipt["trade_lot_id"] != lot["lot_id"] or receipt["reference"] != deal["reference"]
            or receipt["total_cents"] != sale or receipt["tenders"] != tender
            or receipt.get("shift_id") != deal.get("shift_id") or len(receipt["sale_events"]) != len(outgoing)):
        raise ValueError
    amounts = receiving.proportional_amounts(sale,[card["agreed_value_cents"] for card in outgoing])
    for card,amount,event_id in zip(outgoing,amounts,receipt["sale_events"]):
        sold = _linked(db,event,event_id,"sell")
        if (sold["amount_cents"] != amount or card["allocated_cents"] != amount or sold["card"]["id"] != card["card_id"]
                or sold["card"]["name"] != card["name"] or sold["card"].get("stock_class")=="consigned"
                or sold["card"]["kind"] not in ("raw","graded") or "scanned_stock_event" not in sold):
            raise ValueError
    if direction == "paid" and "shift_id" in receipt:
        move = _linked(db,event,deal["movement_event_id"],"till.cash_movement")
        if (move["shift_id"] != receipt["shift_id"] or move["direction"] != "out" or move["amount_cents"] != cash
                or move["reason"] != "Inventory trade "+deal["reference"]):
            raise ValueError
    elif "movement_event_id" in deal:
        raise ValueError


def verify(db):
    rates = DEFAULT_RATES.copy()
    for event in db.execute("SELECT * FROM events WHERE kind IN ('buy_in.rates','buy_in.settled') ORDER BY id"):
        try:
            data = json.loads(event["data"])
            if event["kind"] == "buy_in.rates":
                if (event["actor_role"] not in ("owner", "manager") or set(data) != {"cash_bps", "credit_bps"}
                        or any(type(v) is not int or not 1 <= v <= 10000 for v in data.values())):
                    raise ValueError
                rates = dict(data, revision=event["id"])
                continue
            method, amount = data["method"], data["amount_cents"]
            lot = _linked(db, event, data["lot_event_id"], "receive_lot")
            expected_rates = rates
            if 'customer_offer' in data:
                event_id = data['ready_event']
                ready = db.execute("SELECT data FROM events WHERE id=? AND id<? AND kind='customer_offer.ready'",
                                   (event_id,event['id'])).fetchone()
                if not ready:
                    raise ValueError
                offer = json.loads(ready[0])
                if (data['customer_offer'] != offer['offer_id'] or data['reference'] != offer['offer_id']
                        or offer['method'] != method or offer['total_cents'] != amount or data.get('condition_approved') is not True
                        or [(l['quote_id'],l['quantity']) for l in data['lines']] !=
                           [(l['quote_id'],l['quantity']) for l in offer['lines']]):
                    raise ValueError
                expected_rates = offer['rates']
            if (method not in METHODS or amount <= 0 or amount != lot["total_cost_cents"]
                    or data["rates"] != expected_rates or data["lot_id"] != lot["lot_id"]
                    or data["currency"] != "EUR" or data["reference"] != lot["reference"]
                    or data["reference_key"] != receiving._key(lot["reference"])):
                raise ValueError
            rate = expected_rates["credit_bps"] if method == "store_credit" else expected_rates["cash_bps"]
            if not _verify_lines(db, event, data, lot, rate):
                raise ValueError
            if method == "store_credit":
                credit = _linked(db, event, data["credit_event_id"], "credit.issue")
                if (data["credit_id"] != credit["credit_id"] or lot["lot_id"] != credit["lot_id"]
                        or amount != credit["delta_cents"]):
                    raise ValueError
            elif method == "trade":
                _verify_trade(db,event,data,lot)
            elif lot["supplier"] != "Counter buyout":
                raise ValueError
            if method != "trade" and ("shift_id" in data or "movement_event_id" in data):
                movement = _linked(db, event, data["movement_event_id"], "till.cash_movement")
                if (method != "cash" or movement["shift_id"] != data["shift_id"] or movement["direction"] != "out"
                        or movement["amount_cents"] != amount or movement["reason"] != "Card buyout " + data["reference"]):
                    raise ValueError
        except (ValueError, TypeError, KeyError):
            return f"Buy-in offer or settlement differs from the register at event {event['id']}."
    return None
