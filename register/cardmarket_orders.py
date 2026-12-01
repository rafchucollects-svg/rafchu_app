"""Normalize one authenticated seller order into validated physical-copy movements."""
import re

import cardmarket_seller as cm
import ledger
import web_order_custody as custody


def _state(order, order_id):
    info = order['state']
    state = info.get('state')
    valid = ('bought','unpaid','paid','sent','received','evaluated','lost','cancelled','canceled')
    if not isinstance(state,str) or state not in valid:
        raise cm.SellerError('Cardmarket returned an unrecognized seller order state.',409)
    closed = state in ('lost','cancelled','canceled') or bool(info.get('dateCancelled') or info.get('wasMergedInto'))
    requests = order.get('cancellationRequests') or {}
    if not isinstance(requests,dict):
        raise cm.SellerError('Cardmarket returned an invalid cancellation request.',409)
    if 'isPresale' in order and type(order['isPresale']) is not bool:
        raise cm.SellerError('Cardmarket returned an invalid presale state. Verify the seller order.',409)
    cancellation = []
    for item in requests.values():
        if item is None:
            continue
        if not isinstance(item,dict) or item.get('status') not in ('PENDING','ACCEPTED','REJECTED','RETRACTED'):
            raise cm.SellerError('Review an unverified Cardmarket cancellation request.',409)
        cancellation.append(item['status'])
    closed = closed or 'ACCEPTED' in cancellation
    open_issue = None
    if 'PENDING' in cancellation:
        open_issue = 'Cardmarket has a pending cancellation request. Review its disposition before booking.'
    elif order.get('isPresale') is True:
        open_issue = 'Confirm release of this Cardmarket presale before booking the physical copy.'
    reason = ('Cardmarket reports a lost shipment. Reconcile the sale and carrier settlement.'
              if state == 'lost' else 'Cardmarket cancelled or merged this order. Reconcile settlement and physical stock.')
    return {'id':int(order_id),'status':state,'shipping_state':'review' if open_issue else state,
            'paid':state in ('paid','sent','received','evaluated','lost'),'closed':closed,
            'reserve_unpaid':state=='bought' and not closed,
            'closure_reason':reason,'hold_on_closure':state=='lost','modified':None}, open_issue


def _receipt_card(db, ref, card_id):
    """Use the original card mapping for a line already posted, including historical bindings."""
    row=db.execute("""SELECT json_extract(e.data,'$.card.cardmarket_id') AS product_id FROM sale_refs r
        JOIN events e ON e.card_id=r.card_id AND e.kind='sell' WHERE r.channel='cardmarket' AND r.reference=?
        AND r.card_id=? AND e.actor_id=? AND e.actor_role='system' AND json_extract(e.data,'$.channel')='cardmarket'
        AND json_extract(e.data,'$.reference')=?""",(ref,card_id,cm.WORKER['id'],ref)).fetchone()
    return {'id':card_id,'cardmarket_id':row['product_id']} if row else None


def _lines(db, order, order_id, articles):
    managed, issues, claimable, seen, used = {}, {}, set(), set(), set()
    count = other = 0
    for index, raw in enumerate(articles,1):
        line = raw if isinstance(raw,dict) else {}
        qty = line.get('count')
        if re.fullmatch(r'[1-9][0-9]{0,8}',str(qty)):
            count += int(qty)
        markers = cm.MARKER.findall(str(line.get('comments','')))
        try:
            article_id = cm._identifier(line.get('idArticle'))
        except cm.SellerError:
            ref = f'{order_id}/invalid/{index}'
            managed[ref] = {'reference':ref,'card_id':markers[0] if markers else ''}
            issues[ref] = 'Cardmarket returned a line without a valid article ID. Recover the complete seller order.'
            continue
        ref = f'{order_id}/{article_id}'
        binding = db.execute('SELECT card_id,active FROM cm_bindings WHERE article_id=?',(article_id,)).fetchone()
        if article_id in seen:
            ref = f'{order_id}/duplicate/{index}'
            managed[ref] = {'reference':ref,'card_id':binding['card_id'] if binding else (markers[0] if markers else '')}
            issues[ref] = 'Cardmarket repeated an article ID within the same order.'
            continue
        seen.add(article_id)
        if not binding and not markers:
            other += 1
            continue
        sku = binding['card_id'] if binding else markers[0]
        item = managed[ref] = {'reference':ref,'card_id':sku}
        try:
            if not binding:
                raise cm.SellerError('Managed SKU was sold through an unbound article.')
            original = _receipt_card(db,ref,sku)
            if not binding['active'] and not original:
                raise cm.SellerError('This Cardmarket sale refers to a retired copy binding.')
            if order.get('currencyCode','EUR') != 'EUR':
                raise cm.SellerError('Check the EUR settlement currency on the complete Cardmarket order.')
            card = original or ledger.get_card(db,sku)
            cm._matches(dict(line,currencyCode=line.get('currencyCode',order.get('currencyCode'))),card)
            claimable.add(sku)
            if sku in used:
                raise cm.SellerError('The same physical copy appears on multiple Cardmarket articles.')
            item['amount_cents'] = cm._cents(line.get('price'))
        except (cm.SellerError,ledger.LedgerError) as error:
            issues[ref] = str(error)
        used.add(sku)
    if 'articleCount' in order and (type(order['articleCount']) is not int or order['articleCount'] != count):
        for ref in managed:
            issues.setdefault(ref,'Cardmarket article quantities do not match the complete order count.')
    return managed,issues,claimable,other


def ingest(db, order, reviewer=None, *, source_filter=None, watched=False):
    if not isinstance(order,dict) or order.get('isBuyer') is not False or not isinstance(order.get('state'),dict):
        raise cm.SellerError('Could not verify Cardmarket seller order.',409)
    order_id = cm._identifier(order.get('idOrder'))
    summary, open_issue = _state(order,order_id)
    if source_filter is not None and summary['status'] != source_filter:
        raise cm.SellerError('The filtered Cardmarket response contained an unexpected order state. Recheck its source.',409)
    articles = order.get('article')
    if isinstance(articles,dict):
        articles = [articles]
    if not isinstance(articles,list) or not articles:
        # Some incomplete responses still carry a verified unpaid/cancelled state
        # for a previously known order. Retain its known manifest and closure.
        if summary['paid'] and not summary['closed']:
            raise cm.SellerError('Cardmarket seller order contains no article lines.',502)
        articles = []
    db.execute('BEGIN IMMEDIATE')
    try:
        before = db.execute("SELECT phase FROM web_order_state WHERE channel='cardmarket' AND order_id=?",
                            (order_id,)).fetchone()
        if watched and not db.execute("SELECT 1 FROM cm_order_watch WHERE order_id=?",(order_id,)).fetchone():
            # A completed payment or staff release superseded the network request.
            db.commit()
            return {'status':'older_delivery'}
        if (source_filter=='bought' and not (open_issue or summary['closed']) and before
                and before['phase'] in ('posted','closed','released')):
            # The paginated bought listing may lag an authenticated paid/cancelled order or a staff release.
            db.commit()
            return {'status':'older_delivery'}
        lines,issues,claimable,other = _lines(db,order,order_id,articles)
        if not articles:
            prior=db.execute("""SELECT other_count FROM fulfillment_orders
                WHERE channel='cardmarket' AND order_id=?""",(order_id,)).fetchone()
            if summary['reserve_unpaid'] and not prior:
                raise cm.SellerError('Cardmarket purchase contains no article lines. Recover the complete seller order.',502)
            if prior:
                other=prior['other_count']
                for ref,sku in db.execute("""SELECT reference,card_id FROM fulfillment_manifest
                        WHERE channel='cardmarket' AND order_id=?""",(order_id,)):
                    lines[ref]={'reference':ref,'card_id':sku}
        if open_issue:
            for ref in lines:
                issues.setdefault(ref,open_issue)
        result=custody.book(db,'cardmarket','cardmarket',summary,lines,issues,other,
                            reviewer,claimable=claimable,source_actor=cm.WORKER)
        if summary['reserve_unpaid'] and claimable and (not before or before['phase'] in ('pending','review')):
            db.execute("INSERT OR IGNORE INTO cm_order_watch(order_id,next_at) VALUES(?,?)",(order_id,cm.time.time()+600))
        elif summary['closed'] or summary['paid']:
            db.execute('DELETE FROM cm_order_watch WHERE order_id=?',(order_id,))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    if not summary['paid'] and not summary['reserve_unpaid']:
        raise cm.SellerError('Order does not have a paid seller state. Review the current settlement.',409)
    return result
