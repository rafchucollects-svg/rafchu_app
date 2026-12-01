"""Deliver the saved, itemized customer offer after its research transaction commits."""
import http.client
import json
import secrets
import time

import accounts
from brand_settings import env
from customer_offer_pricing import condition_label
import ledger


def init_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS customer_offer_emails(
            offer_id TEXT PRIMARY KEY, message TEXT NOT NULL, sender TEXT, status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, next_attempt INTEGER NOT NULL DEFAULT 0,
            uncertain_since INTEGER, claim TEXT, provider_id TEXT, sent_at TEXT,
            last_error TEXT NOT NULL DEFAULT '');
        CREATE INDEX IF NOT EXISTS customer_offer_email_due ON customer_offer_emails(status,next_attempt);
    """)


def _money(cents):
    return f'€{cents // 100:,}.{cents % 100:02d}'


def enqueue(db, offer):
    """Called in the transaction that saves the offer's prices and makes it ready for pickup."""
    reference = offer['offer_id']
    method = 'store credit' if offer['method'] == 'store_credit' else 'cash'
    text = [f"Hi {offer['name']},", '', f"Your conditional {method} offer from Rafchu Register is ready.",
            f"Offer reference: {reference}", '']
    for line in offer['lines']:
        card = line['printing']
        details = ' · '.join(str(card[k]) for k in ('set_name','number','language','finish','variant') if card.get(k))
        quantity, unit = line['quantity'], line['unit_offer_cents']
        text.extend([f"{card['name']} · {details}", f"Reported condition: {condition_label(card['condition'])}",
                     f"{quantity} × {_money(unit)} = {_money(quantity * unit)}", ''])
    text.extend([f"Conditional total: {_money(offer['total_cents'])} in {method}.", '',
                 'Bring the listed cards and your offer reference to the shop. Each price is subject to '
                 'in-person approval of the printing, quantity and reported condition. If any details differ, '
                 'we will agree any revised offer with you before proceeding.', '', 'Rafchu Register'])
    message = {'to':[offer['email']], 'subject':f"Your conditional {method} offer from Rafchu Register · {reference}",
               'text':'\n'.join(text)}
    db.execute("""INSERT INTO customer_offer_emails(offer_id,message,status) VALUES(?,?,'pending')
                  ON CONFLICT(offer_id) DO NOTHING""",(reference,ledger._json(message)))


def configured():
    return bool(env('RESEND_API_KEY','').strip() and env('OFFER_EMAIL_FROM','').strip())


def status(db, offer_id):
    row = db.execute('SELECT status,last_error,sent_at FROM customer_offer_emails WHERE offer_id=?',(offer_id,)).fetchone()
    if row is None:
        return None
    result = dict(row)
    if row['status'] == 'pending' and not configured():
        result['last_error'] = 'Configure the shop email sender to deliver this offer.'
    return result


def cancel(db, offer_id):
    # An overlapping provider handoff may still acknowledge its existing claim.
    db.execute("""UPDATE customer_offer_emails SET status='cancelled'
                  WHERE offer_id=? AND status IN ('pending','sending','review')""",(offer_id,))


def claim(db):
    if not configured():
        return None
    now = int(time.time())
    with accounts.transaction(db):
        # An unconfirmed handoff can be replayed safely only inside the provider's 24-hour window.
        db.execute("""UPDATE customer_offer_emails SET status='review',claim=NULL,
                    last_error='Check the email provider for this offer before contacting the customer.'
                    WHERE status IN ('pending','sending') AND next_attempt<=? AND uncertain_since<=?""",
                   (now,now-23*3600))
        row = db.execute("""SELECT * FROM customer_offer_emails WHERE status IN ('pending','sending')
                            AND next_attempt<=? ORDER BY next_attempt,rowid LIMIT 1""",(now,)).fetchone()
        if not row:
            return None
        token = secrets.token_hex(16)
        sender = row['sender'] or env('OFFER_EMAIL_FROM').strip()
        db.execute("""UPDATE customer_offer_emails SET status='sending',claim=?,attempts=attempts+1,
                      sender=?,uncertain_since=coalesce(uncertain_since,?),next_attempt=? WHERE offer_id=?""",
                   (token,sender,now,now+120,row['offer_id']))
        return dict(offer_id=row['offer_id'], token=token, attempts=row['attempts']+1,
                    previous_uncertainty=row['uncertain_since'],
                    message={**json.loads(row['message']),'from':sender})


def send(job):
    """Return a sanitized outcome. A provider response ID means it accepted the notification."""
    conn = http.client.HTTPSConnection('api.resend.com',timeout=10)
    try:
        conn.request('POST','/emails',body=json.dumps(job['message']).encode(),headers={
            'Authorization':'Bearer '+env('RESEND_API_KEY','').strip(), 'Content-Type':'application/json',
            'Idempotency-Key':'customer-offer/'+job['offer_id'], 'User-Agent':'Rafchu-Register/Customer-Offers'})
        response = conn.getresponse()
        if 200 <= response.status < 300:
            receipt = json.loads(response.read(8192))
            if isinstance(receipt,dict) and isinstance(receipt.get('id'),str) and receipt['id']:
                return {'provider_id':receipt['id'][:256]}
        else:
            return {'error':f'The email provider returned HTTP {response.status}.',
                    'rejected':400 <= response.status < 500 and response.status not in (408,409)}
    except (OSError,ValueError,http.client.HTTPException):
        pass
    finally:
        conn.close()
    return {'error':'The email provider did not confirm delivery.', 'rejected':False}


def finish(db, job, outcome):
    with accounts.transaction(db):
        if outcome.get('provider_id'):
            db.execute("""UPDATE customer_offer_emails SET status='sent',provider_id=?,sent_at=?,
                          claim=NULL,last_error='' WHERE offer_id=? AND claim=?""",
                       (outcome['provider_id'],ledger._now(),job['offer_id'],job['token']))
        else:
            delay = min(3600,30 * 2**min(7,job['attempts']-1))
            confirmed_rejection = outcome.get('rejected',False) and job['previous_uncertainty'] is None
            db.execute("""UPDATE customer_offer_emails SET status='pending',next_attempt=?,claim=NULL,
                       last_error=?,uncertain_since=CASE WHEN ? THEN NULL ELSE uncertain_since END,
                       sender=CASE WHEN ? THEN NULL ELSE sender END
                       WHERE offer_id=? AND claim=? AND status='sending'""",
                       (int(time.time())+delay,outcome['error'],confirmed_rejection,confirmed_rejection,
                        job['offer_id'],job['token']))
