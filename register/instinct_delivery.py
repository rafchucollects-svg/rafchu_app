"""Owner-configured HTTPS notification for an assistant's price-check request."""
from contextlib import nullcontext
from dataclasses import dataclass, field
import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from urllib.parse import unquote, urlsplit

import accounts
import bot_api
import buy_in_agents
from brand_settings import env
import ledger


TIMEOUT = 8
_workers = threading.BoundedSemaphore(4)
_HOST_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', re.I)
_TRANSLATION_NETS = (ipaddress.ip_network('64:ff9b::/96'), ipaddress.ip_network('64:ff9b:1::/48'))


@dataclass(frozen=True, repr=False)
class Destination:
    url: str = field(repr=False)
    token: str = field(repr=False)


def init_db(db):
    db.execute("""CREATE TABLE IF NOT EXISTS instinct_webhooks(
        client_id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
        url TEXT NOT NULL, bearer TEXT NOT NULL)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS clear_revoked_instinct_hook
        AFTER UPDATE OF digest ON buy_in_agent_credentials WHEN NEW.digest IS NULL
        BEGIN UPDATE instinct_webhooks SET url='',bearer='',revision=revision+1
            WHERE client_id=NEW.id AND url<>''; END""")


def _public_ip(address):
    ip = ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        return not (ip.ipv4_mapped or ip.sixtofour or ip.teredo or any(ip in net for net in _TRANSLATION_NETS))
    return True


def _url_parts(url):
    error = 'Enter a public HTTPS webhook URL without a username, password or fragment.'
    if (not isinstance(url,str) or not 0 < len(url) <= 4096 or not url.isascii()
            or any(ord(c) <= 32 or ord(c) == 127 for c in url) or '\\' in url or '#' in url):
        raise accounts.AppError(400,error)
    try:
        parts = urlsplit(url)
        host = parts.hostname or ''
        port = parts.port
        if (parts.scheme != 'https' or not host or parts.username is not None or parts.password is not None
                or len(host) > 253 or '%' in host or port == 0):
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if '.' not in host or not all(_HOST_LABEL.fullmatch(part) for part in host.split('.')):
                raise ValueError
        else:
            if not _public_ip(address):
                raise ValueError
        return parts
    except ValueError:
        raise accounts.AppError(400,error) from None


def _check_credentials(url, token, client_file):
    if not isinstance(token,str) or len(token)>2048 or (token and not re.fullmatch(r'[!-~]+',token)):
        raise accounts.AppError(400,'Enter the bearer token issued by the assistant’s receiver.')
    decoded = unquote(url)
    if buy_in_agents.PREFIX in token or buy_in_agents.PREFIX in decoded:
        raise accounts.AppError(400,'Use a separate receiver credential. Save the store access token in the assistant’s settings.')
    try:
        digests = {row['token_sha256'] for row in bot_api.load_clients(client_file)}
    except (ValueError,OSError):
        raise accounts.AppError(503,'The register could not check its private client configuration.') from None
    digests.add(env('FEEDBACK_TOKEN_SHA256',''))
    candidates = re.findall(r'[A-Za-z0-9_-]{32,160}',decoded)
    if token:
        candidates.append(token)
    if any(hashlib.sha256(value.encode()).hexdigest() in digests for value in candidates):
        raise accounts.AppError(400,'Use a separate receiver credential. Save the store access token in the assistant’s settings.')


def owner_settings(db, owner, client_file):
    buy_in_agents._owner(owner)
    clients = []
    hooks = {r['client_id']:r for r in db.execute('SELECT client_id,revision,url FROM instinct_webhooks')}
    for ident in buy_in_agents.research_clients(db, client_file):
        row = hooks.get(ident)
        url = row['url'] if row else ''
        clients.append(dict(id=ident, revision=row['revision'] if row else 0,
                            configured=bool(url), host=urlsplit(url).hostname if url else ''))
    return {'clients':clients}


def configure(db, owner, payload, client_file):
    buy_in_agents._owner(owner)
    if not isinstance(payload,dict) or set(payload) not in ({'id','revision','url'},{'id','revision','url','token'}):
        raise accounts.AppError(400,'Supply the assistant connection, current revision, webhook URL and optional receiver token.')
    ident = payload['id']
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        if ident not in buy_in_agents.research_clients(db, client_file):
            raise accounts.AppError(409,'Enable purchase research for the selected assistant first.')
        row = db.execute('SELECT revision FROM instinct_webhooks WHERE client_id=?',(ident,)).fetchone()
        revision = row['revision'] if row else 0
        if type(payload['revision']) is not int or payload['revision'] != revision:
            raise accounts.AppError(409,'The assistant’s receiver changed. Refresh its settings before saving.')
        url, token = payload['url'], payload.get('token','')
        if url != '':
            _url_parts(url)
            _check_credentials(url,token,client_file)
        elif token != '':
            raise accounts.AppError(400,'Enter a webhook URL to save its receiver token.')
        db.execute("""INSERT INTO instinct_webhooks(client_id,revision,url,bearer) VALUES(?,?,?,?)
                      ON CONFLICT(client_id) DO UPDATE SET revision=excluded.revision,url=excluded.url,bearer=excluded.bearer""",
                   (ident,revision+1,url,token))
        ledger.append_admin_event(db,owner,'assistant.instinct_delivery',
                                  dict(client_id=ident,configured=bool(url),revision=revision+1))
        return owner_settings(db,owner,client_file)


def destination(db, client_id, client_file):
    row = db.execute("SELECT url,bearer FROM instinct_webhooks WHERE client_id=? AND url<>''",(client_id,)).fetchone()
    if row is None or client_id not in buy_in_agents.research_clients(db,client_file):
        return None
    try:
        _url_parts(row['url'])
        _check_credentials(row['url'],row['bearer'],client_file)
    except accounts.AppError:
        return None
    return Destination(row['url'],row['bearer'])


def _remaining(deadline):
    remaining = deadline-time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def _connect(parts, deadline):
    host, port = parts.hostname, parts.port or 443
    addresses = socket.getaddrinfo(host,port,type=socket.SOCK_STREAM,proto=socket.IPPROTO_TCP)
    if not addresses or any(not _public_ip(item[4][0]) for item in addresses):
        raise OSError('Destination is unavailable')
    context = ssl.create_default_context()
    for family, kind, proto, _, address in addresses:
        # Dial the validated numeric address directly while checking TLS against the configured name.
        raw = socket.socket(family,kind,proto)
        try:
            raw.settimeout(min(2,_remaining(deadline)))
            raw.connect(address)
            raw.settimeout(_remaining(deadline))
            return context.wrap_socket(raw,server_hostname=host)
        except OSError:
            raw.close()
            _remaining(deadline)
    raise OSError('Destination is unavailable')


def _post(target, request_id, body, deadline):
    parts = _url_parts(target.url)
    headers = {'Content-Type':'application/json','Accept':'application/json','Idempotency-Key':request_id,
               'User-Agent':'Rafchu-Register/Instinct-research'}
    if target.token:
        headers['Authorization'] = 'Bearer '+target.token
    path = (parts.path or '/') + ('?'+parts.query if parts.query else '')
    conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443)
    timer = None
    try:
        conn.sock = _connect(parts, deadline)
        sock = conn.sock
        def stop_response():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(_remaining(deadline),stop_response)
        timer.daemon = True
        timer.start()
        conn.sock.settimeout(_remaining(deadline))
        conn.request('POST', path, body=body, headers=headers)
        conn.sock.settimeout(_remaining(deadline))
        return conn.getresponse().status
    finally:
        if timer is not None:
            timer.cancel()
        conn.close()


def send(target, request_id, page_url, api_url):
    """One POST attempt. Replays carry the same request ID for receiver-side deduplication."""
    message = (f'Open the price-check request at {page_url}. Use your configured Rafchu Register credential to read '
               f'the exact cards at {api_url}. Check current matching Cardmarket listings for raw cards. '
               'If a customer card has a tcgplayer_lookup condition and no matching Cardmarket listing, '
               'check TCGplayer for that edition and condition and include tcgplayer_sample when available. '
               'Use authorized Card Ladder completed sales for graded cards. Submit the observed evidence for each '
               'quote through /api/v1/buy-ins/observations using a distinct Idempotency-Key for each quote, '
               'prefixed with this request ID.')
    payload = dict(event='price_checker.research_requested',request_id=request_id,page_url=page_url,
                   request_url=api_url,message=message)
    body = json.dumps(payload,ensure_ascii=True,separators=(',',':')).encode()
    deadline = time.monotonic()+TIMEOUT
    done = threading.Event()
    result = {'delivered':False,'detail':'Assistant delivery was not confirmed. Retry this request.'}
    if not _workers.acquire(blocking=False):
        return dict(delivered=False,detail='Assistant delivery is busy. Retry this request.')

    def deliver():
        try:
            status = _post(target,request_id,body,deadline)
            if 200 <= status < 300:
                result.update(delivered=True,detail='The assistant accepted the research notification.')
            else:
                result['detail'] = f'The assistant’s receiver returned HTTP {status}.'
        except (OSError,ValueError,http.client.HTTPException,accounts.AppError):
            pass  # A private endpoint, query secret or remote response must not reach the register UI.
        finally:
            _workers.release()
            done.set()

    # System DNS resolution has no portable deadline. Keep both caller wait and background work bounded.
    threading.Thread(target=deliver,daemon=True,name='instinct-delivery').start()
    if not done.wait(max(0,deadline-time.monotonic())):
        return dict(delivered=False,detail='Assistant delivery timed out. Retry the same request.')
    return result
