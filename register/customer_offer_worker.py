"""Advance durable customer offers, wake Instinct, and deliver ready notices."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import logging
import threading
import time

import accounts
import bot_api
import customer_offer_mail
import customer_offers
import instinct_delivery
import instinct_research
import ledger


def _take(db, client_file, origin):
    mail = customer_offer_mail.claim(db)
    if mail:
        return 'email', mail
    for request in customer_offers.pending_deliveries(db):
        target = instinct_delivery.destination(db,request['target_id'],client_file)
        if target:
            token = instinct_research.claim_delivery(db,request['id'])
            if token:
                return 'webhook', (target,request['id'],token)
    work = customer_offers.prepare_work(db,client_file,origin)
    return ('research',work) if work else None


def _finish_hook(db, request_id, token, delivered):
    with accounts.transaction(db):
        changed = instinct_research.finish_delivery(db,request_id,token,'delivered' if delivered else 'failed')
        if changed and not delivered:
            retry_at = datetime.now(timezone.utc) + timedelta(minutes=2)
            db.execute('UPDATE instinct_research_requests SET lease_until=? WHERE id=?',
                       (ledger._iso(retry_at.isoformat()),request_id))


def run_cycle(access, origin, stop=None, *, maximum=12, seconds=25):
    """access(operation) persists the operation before returning to an external caller."""
    deadline = time.monotonic() + seconds
    count = 0
    while count < maximum and time.monotonic() < deadline and (stop is None or not stop.is_set()):
        task = access(lambda db,clients: _take(db,clients,origin))
        if not task:
            break
        kind, job = task
        if kind == 'email':
            outcome = customer_offer_mail.send(job)
            access(lambda db,_: customer_offer_mail.finish(db,job,outcome))
        elif kind == 'webhook':
            target,request_id,token = job
            urls = instinct_research._paths(origin,request_id)
            response = instinct_delivery.send(target,request_id,urls['page_url'],urls['api_url'])
            access(lambda db,_: _finish_hook(db,request_id,token,response['delivered']))
        elif job['action'] == 'price':
            snapshot = customer_offers.fetch_work(job)
            access(lambda db,_: customer_offers.apply_work(db,job,snapshot,origin))
        count += 1
    return count


def run_once(db_path, origin, stop=None):
    import price_snapshot
    client_file = bot_api.config_path(db_path)
    with closing(ledger.connect(db_path)) as db, price_snapshot.use_path(price_snapshot.path_for(db_path)):
        return run_cycle(lambda operation: operation(db,client_file),origin,stop)


def start(db_path, origin, stop):
    def work():
        while not stop.is_set():
            try:
                run_once(db_path,origin,stop)
            except Exception:
                logging.exception('Customer offer worker cycle failed')
            stop.wait(5)

    thread = threading.Thread(target=work,name='customer-offers',daemon=True)
    thread.start()
    return thread
