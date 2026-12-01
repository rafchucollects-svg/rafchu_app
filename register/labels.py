"""Self-contained physical labels. Each code opens the exact copy in the store."""
import hashlib
import json
import re
from functools import lru_cache
from html import escape
from urllib.parse import quote
from brand_settings import managed_workspace
from vendor.qrencoder import QRCode, QR8bitByte, QRErrorCorrectLevel

LAYOUT = 'inventory-50x25-v3'
SUPPORTED_LAYOUTS = ('inventory-50x25-v1','inventory-50x25-v2',LAYOUT)
STOCK_LABELS = {'used':'Used','new':'New','consigned':'Consigned'}


@lru_cache(maxsize=512)
def qr_svg(link):
    encoder = QRCode(None, QRErrorCorrectLevel.M)
    encoder.addData(QR8bitByte(link))
    encoder.make()
    side = encoder.getModuleCount() + 8
    path = ''.join(f'M{x+4} {y+4}h1v1h-1z' for y, row in enumerate(encoder.modules)
                   for x, dark in enumerate(row) if dark)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Card QR code" '
            f'viewBox="0 0 {side} {side}" shape-rendering="crispEdges">'
            f'<rect width="{side}" height="{side}" fill="white"/><path d="{path}"/></svg>')


def _identity(card, layout=LAYOUT):
    sku = str(card.get('product_sku') or '')
    if sku:
        line = 'Accessory' if card['kind']=='accessory' else 'Sealed product'
        set_name = sku
    else:
        line = ' · '.join(str(card[k]) for k in ('grading_company','grade') if card.get(k))
        if layout=='inventory-50x25-v1':
            line = line or str(card.get('condition') or '')
        elif line:
            if card.get('cert_number'):
                line += ' · Cert '+str(card['cert_number'])
        else:
            line = ' · '.join(str(card[k]) for k in ('condition','finish','language') if card.get(k))
        set_name = str(card.get('set_name') or '')
    identity=[str(card['id']),str(card.get('name') or ''),set_name,str(card.get('number') or ''),line]
    if layout==LAYOUT:
        identity.append(STOCK_LABELS.get(card.get('stock_class'),''))
    return identity


def identity_hash(card, layout=LAYOUT):
    return hashlib.sha256(json.dumps(_identity(card,layout),ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def description(card, layout=LAYOUT):
    return ' · '.join(value for value in _identity(card,layout)[1:] if value)


def selection(db, query):
    """Select an explicit sheet or an immutable page of one supplier receipt."""
    import label_issues
    import ledger
    import receiving
    if 'lot' in query or 'sheet' in query:
        if 'ids' in query or len(query.get('lot',[]))!=1 or len(query.get('sheet',['1']))!=1:
            raise ledger.LedgerError('Choose one supplier lot and sticker sheet.')
        lot=receiving.details(db,query['lot'][0])['lot']
        page=query.get('sheet',['1'])[0]
        if not re.fullmatch(r'[1-9][0-9]{0,2}',page):
            raise ledger.LedgerError('Choose a valid sticker sheet number.')
        ids=[unit['card_id'] for line in lot['lines'] for unit in line['copies']]
        limit=label_issues.LIMIT
        total=(len(ids)+limit-1)//limit
        number=int(page)
        if number>total:
            raise ledger.LedgerError('This supplier lot has no such sticker sheet.',404)
        start=(number-1)*limit
        return ids[start:start+limit],dict(lot_id=lot['lot_id'],supplier=lot['supplier'],reference=lot['reference'],number=number,total=total,
                                           first=start+1,last=min(start+limit,len(ids)))
    ids=list(dict.fromkeys(i.strip().upper() for i in query.get('ids',[''])[0].split(',')))
    if not 1<=len(ids)<=label_issues.LIMIT or not all(ids):
        raise ledger.LedgerError(f'Select between 1 and {label_issues.LIMIT} copies for a label sheet.')
    return ids,None


def _sheet_navigation(page):
    if not page:
        return ''
    n=page['number']
    url='/labels?lot='+quote(page['lot_id'],safe='')+'&amp;sheet='
    previous=f'<a href="{url}{n-1}" rel="prev">Previous sheet</a>' if n>1 else ''
    following=f'<a href="{url}{n+1}" rel="next">Next sheet</a>' if n<page['total'] else ''
    return ('<nav class="sheet-navigation" aria-label="Supplier lot sticker sheets">'
            f'<div><strong>{escape(page["supplier"])} · {escape(page["reference"])}</strong><br>Sheet {n} of {page["total"]} · '
            f'Copies {page["first"]}–{page["last"]}</div>{previous}{following}</nav>')


def sheet(cards, origin, demo, *, actor=None, prior=None, page=None):
    html = []
    prior = prior or {}
    for card in cards:
        path = '/demo?card=' if demo else '/store?card='
        qr = qr_svg(origin + path + quote(card['id'], safe=''))
        serial,name,set_name,number,grade,stock_class = map(escape,_identity(card))
        brand_line = ('IIDA' if managed_workspace() == 'iida' else 'RAFCHU') + (' · '+stock_class if stock_class else '')
        last = prior.get(card['id'],{})
        audit = (f' data-copy="{serial}" data-label-hash="{identity_hash(card)}" '
                 f'data-last-request="{last.get("event_id",0)}" data-request-no="{last.get("request_no",0)}"') if actor else ''
        html.append(f'<article{audit}>{qr}<section><small>{brand_line}</small><strong>{name}</strong>'
                    f'<span>{set_name} {number}</span><span>{grade}</span><code>{serial}</code>'
                    '</section></article>')
    attrs = ''
    controls = ''
    if actor:
        attrs = (f' class="tracked-labels" data-operator="{escape(actor["id"])}" '
                 f'data-register="{"demo" if demo else "store"}" data-layout="{LAYOUT}"')
        history = ''.join(f'<li><code>{escape(sku)}</code> · {p["request_no"]} prior '
                          f'{"request" if p["request_no"]==1 else "requests"} · last by {escape(p["actor_name"])} '
                          f'at {escape(p["created_at"])} · event #{p["event_id"]}</li>' for sku,p in prior.items())
        controls = ('<div class="label-issue"><label for="print-note">Print note (optional)</label>'
                    '<input id="print-note" maxlength="300" placeholder="For example, replacement sleeve">'
                    '<p id="print-state" role="status" aria-live="polite"></p></div>')
        controls += ('<details class="print-history" id="previous-prints"'+('' if history else ' hidden')+
                     f'><summary>Earlier label requests for {len(prior)} of {len(cards)} copies</summary><ul>{history}</ul></details>')
    return ('''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Inventory labels · Rafchu Register</title>
<link rel="icon" href="/static/rafchu-logo.png"><link rel="stylesheet" href="/static/labels.css"><link rel="stylesheet" href="/static/feedback.css"><script defer src="/static/feedback.js"></script>
''' + f'<main{attrs}>' + '''<header><div><a class="brand" href="/"><img src="/static/rafchu-logo.png" alt="">Rafchu Register</a><h1>Inventory labels</h1>
<p>50 × 25 mm per label. Print at 100% scale with browser headers and footers off.</p>
</div><div class="print-actions"><button id="print">Print labels</button><button type="button" data-feedback-page="Inventory labels">Feedback</button></div></header>''' + _sheet_navigation(page) + controls +
            '<p class="print-instruction">Choose Print labels in Rafchu Register to record this request and print the selected stickers.</p><div class="labels">' +
            ''.join(html) + '</div></main><script src="/static/labels.js"></script></html>')
