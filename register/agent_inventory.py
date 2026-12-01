"""Version-one inventory views and serialized receiving for scoped integration clients."""
import json
import re

import channel_service_review
import ledger
import stock_register


ITEM_FIELDS = ('id','name','kind','set_name','number','language','condition','finish',
               'grading_company','grade','product_sku','catalog_id','catalog_variant',
               'cardmarket_id','cardladder_id','location','status','price_cents','price_source',
               'market_as_of','received_at','updated_at','stock_class','service_id','online_available')
RECEIVE_FIELDS = {'name','kind','set_name','number','language','condition','finish',
                  'grading_company','grade','cert_number','product_sku','catalog_id',
                  'location','cost_cents','price_cents','reference','stock_class','consignor_ref','agreement_ref','owner_bps','appraised_market_cents'}


def item(card):
    hold = card.get('hold_key') or ''
    values = {field:card.get(field) for field in ITEM_FIELDS}
    return dict(values, currency='EUR', service_id=hold[8:] if hold.startswith('service:') else None,
                online_available=channel_service_review.available(card))


def integer(raw, name, minimum, maximum):
    if (not re.fullmatch(r'[0-9]{1,19}',raw) or not minimum <= int(raw) <= maximum):
        raise ledger.LedgerError(f'Invalid {name}. Use an integer from {minimum} to {maximum}.')
    return int(raw)


def dispatch(db,actor,path,method,params,payload,key):
    if method=='POST' and path=='/api/v1/receipts':
        if params or not isinstance(payload,dict) or set(payload)-RECEIVE_FIELDS:
            raise ledger.LedgerError('Use the documented fields for one physical receipt.')
        for field in ('location','reference'):
            ledger._text(payload,field,required=True)
        run = ledger.run_in_transaction if db.in_transaction else ledger.run
        posted=run(db,actor,'agent_receive_copy',payload,key)
        return {'event_id':posted['event_id'],'item':item(posted['card'])}

    allowed = {'q','kind','status','stock_class','location','after','limit'} if path=='/api/v1/inventory' else (
        {'after','limit'} if path=='/api/v1/changes' else set())
    if params.keys()-allowed:
        raise ledger.LedgerError('Unknown query parameter for this operation.')
    limit=integer(params.get('limit','50'),'limit',1,100)
    # The high-water mark and the returned rows describe one committed SQLite snapshot.
    with db:
        db.execute('BEGIN')
        head=db.execute('SELECT COALESCE(MAX(id),0) FROM events').fetchone()[0]
        if path=='/api/v1/changes':
            after=integer(params.get('after','0'),'after',0,2**63-1)
            if after>head:
                raise ledger.LedgerError('The cursor is newer than this register. Restart the inventory sync.',409)
            rows=db.execute("""SELECT id,kind,card_id,created_at,json_extract(data,'$.card') AS snapshot
                               FROM events WHERE id>? AND card_id IS NOT NULL ORDER BY id LIMIT ?""",
                            (after,limit+1)).fetchall()
            changes=[dict(event_id=r['id'],kind=r['kind'],card_id=r['card_id'],created_at=r['created_at'],
                          item=item(json.loads(r['snapshot']))) for r in rows[:limit]]
            more=len(rows)>limit
            return dict(items=changes,next_after=rows[limit-1]['id'] if more else head,has_more=more,as_of_event=head)
        if path=='/api/v1/inventory':
            where,values=stock_register._filters(db,{k:[v] for k,v in params.items()})
            after=params.get('after')
            if after is not None:
                if not re.fullmatch(ledger.SKU_PATTERN,after):
                    raise ledger.LedgerError('Use a copy ID for the inventory cursor.')
                where+=(' AND ' if where else ' WHERE ')+'id>?'
                values.append(after)
            rows=db.execute('SELECT * FROM cards'+where+' ORDER BY id LIMIT ?',
                            [*values,limit+1]).fetchall()
            return dict(items=[item(dict(r)) for r in rows[:limit]],
                        next_after=rows[limit-1]['id'] if len(rows)>limit else None,as_of_event=head)
        return dict(item=item(ledger.get_card(db,path.rsplit('/',1)[1])),as_of_event=head)
