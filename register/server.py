#!/usr/bin/env python3
"""Run Rafchu Register's private inventory service with the Python standard library."""
import argparse
import csv
import hashlib
import hmac
import io
import json
import mimetypes
import os
import re
import sqlite3
import sys
import zipfile
from contextlib import closing, nullcontext
from email.message import Message
from html import escape
from http import HTTPStatus
from http.cookies import SimpleCookie, CookieError
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, quote, urlsplit
from wsgiref.simple_server import WSGIServer, WSGIRequestHandler, make_server

from brand_settings import env as setting, managed_workspace
import accounting
import accounts
import artwork_review
import buy_in_agents
import buy_in_deals
import buy_in_quotes
import bot_api
import bot_pricing
import catalog
import catalog_mapping
import card_service
import checkout
import consignment
import count_scans
import count_cases
import customer_offer_mail
import customer_offers
import customer_offer_worker
import feedback
import founder_tickets
import integrations
import instinct_delivery
import instinct_research
import inventory_artwork
import price_checker_drafts
import price_checker_scan
import fulfillment
import labels
import label_issues
import ledger
import products
import sealed_packaging
import sealed_market
import pricing_control
import purchase_orders
import transfers
import receiving
import reservations
import shelf_tags
import stock_register
import store_credit
import shifts
import shelf_tag_worker
import tcggo
from accounts import AppError

ROOT = Path(__file__).resolve().parent
LOOPBACK = {'localhost', '127.0.0.1', '::1'}
MANAGE = ('owner', 'manager')
ACTIONS = {'receive','sell','price','request_writeoff','resolve_writeoff','stocktake',
           'start_stocktake','finish_stocktake','move','map_price_source',
           'link_catalog','accept_catalog_mapping','checkout','receive_lot','save_product','open_package','request_label_print','record_late_stocktake',
           'reserve_pickup','cancel_pickup','expire_pickup','release_woo_holds','map_web_product','scan_stocktake','count_sku_quantity','reconcile_processor','review_stocktake_case','open_shift','cash_movement','close_shift','release_shopify_holds','enable_fulfillment','set_parcel_rates','work_fulfillment','receive_trade_in','replace_credit','send_transfer','receive_transfer','flag_transfer','investigate_transfer',
           'link_sealed_market','approve_sealed_price','set_pricing_rule','review_market_price','return_transfer','open_purchase_order','receive_purchase_order',
           'cancel_purchase_lines','release_cardmarket_holds','recheck_listing','classify_stock',
           'return_consignment','record_consignment_payout','record_consignment_repayment',
           'send_card_service','receive_card_service','approve_service_listings','correct_grading','set_buy_in_rates','settle_buy_in'}


def visible_event(user,event):
    if event['kind']=='processor.reconciled' and user['role'] not in MANAGE:
        return dict(event,data={})
    if event['kind']=='stocktake.quantity':
        return dict(event,data={k:v for k,v in event['data'].items() if k!='unit_ids'})
    return consignment.visible_event(user,purchase_orders.visible_event(user,event))


def initialize(path, workspace='rafchu'):
    Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(ledger.connect(str(path))) as db:
        with accounts.transaction(db):
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'companion_workspace' in tables:
                if [r[0] for r in db.execute('SELECT name FROM companion_workspace')] != [workspace]:
                    raise ValueError('This register belongs to another workspace.')
            else:
                if tables and (workspace == 'iida' or 'personal_workspace' in tables):
                    raise ValueError('Start Iida with an empty ledger and keep the original register in its own location.')
                db.execute('CREATE TABLE companion_workspace (name TEXT PRIMARY KEY NOT NULL)')
                db.execute('INSERT INTO companion_workspace VALUES (?)', (workspace,))
        ledger.init_db(db)
        accounts.init_db(db)
        integrations.init_db(db)
        bot_pricing.init_db(db)
        accounting.init_db(db)
        catalog_mapping.init_db(db)
        shelf_tags.init_db(db)
        stock_register.init_db(db)
        buy_in_quotes.init_db(db)
        buy_in_agents.init_db(db)
        instinct_research.init_db(db)
        instinct_delivery.init_db(db)
        customer_offer_mail.init_db(db)
        customer_offers.init_db(db)
        feedback.init_db(db)
        founder_tickets.init_db(db)
    os.chmod(path, 0o600)


class Response:
    def __init__(self, value, status=200, content_type='application/json; charset=utf-8', headers=()):
        if content_type.startswith('application/json'):
            value = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        self.body = value.encode() if isinstance(value,str) else value
        self.status = status
        self.headers = [('Content-Type',content_type), *headers]


def _research_settings(db, client_file, *, demo=False):
    eligible = [] if demo else instinct_research.eligible_clients(db,client_file)
    receivers = {r[0] for r in db.execute("SELECT client_id FROM instinct_webhooks WHERE url<>''")} if eligible else set()
    clients = [dict(id=ident,name=buy_in_agents.display_name(ident),push_enabled=ident in receivers)
               for ident in eligible]
    default = next((client for client in clients if client['push_enabled']),clients[0] if clients else None)
    return dict(configured=bool(clients),target_id=default['id'] if default else None,
                push_enabled=bool(default and default['push_enabled']),clients=clients)


def _research_page(request):
    def safe(value):
        return escape(str(value or ''))
    rows = []
    for card in request['cards']:
        printing = card['printing']
        slab = printing.get('kind') == 'graded'
        description = [printing.get('set_name'), printing.get('number'), printing.get('language'),
                       printing.get('finish'), printing.get('variant')]
        description.extend([printing.get('grading_company'),printing.get('grade')] if slab else [printing.get('condition')])
        details = ' · '.join(safe(part) for part in description if part)
        source = 'Card Ladder completed sales' if slab else 'Cardmarket listings'
        rows.append(f'<li><strong>{safe(printing["name"])}</strong><p>{details}</p>'
                    f'<small>{source} · {safe(card["status"].capitalize())}</small></li>')
    assistant = safe(buy_in_agents.display_name(request['target_id']))
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1"><title>{assistant} research · Rafchu Register</title>
      <link rel="stylesheet" href="/static/style.css"><link rel="stylesheet" href="/static/research-request.css"></head>
      <body><main class="research-page"><a href="/#price-checker">← Price checker</a>
      <header><h1>{assistant} research</h1><p>{request['completed_count']} of {request['card_count']} card checks complete
      · {safe(request['status'].capitalize())}</p></header><section class="panel">
      <h2>Cards in this request</h2><ul>{''.join(rows)}</ul></section>
      <p class="research-meta">Requested {safe(request['created_at'])} · Expires {safe(request['expires_at'])}</p>
      </main></body></html>'''


class Store:
    def __init__(self, db_path, origin, *, shared=False):
        self.db_path = Path(db_path).resolve()
        self.workspace = managed_workspace()
        self.managed = self.workspace == 'iida'
        self.auth_path = Path(os.environ['RAFCHU_MANAGING_DB']).resolve() if self.managed else self.db_path
        if self.managed and (self.auth_path == self.db_path or (self.auth_path.exists() and self.db_path.exists() and self.db_path.samefile(self.auth_path))):
            raise ValueError('The two inventories require separate ledger files.')
        self.origin = origin.rstrip('/')
        parsed = urlsplit(self.origin)
        self.local = parsed.hostname in LOOPBACK
        # Browsers share cookies across localhost ports. Separate parallel test registers.
        self.cookie_suffix = f'_p{parsed.port}' if self.local and parsed.port not in (None,80,443,8775,8776 if self.managed else 8775) else ''
        if (parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or
                parsed.password or parsed.netloc.encode('idna').decode() != parsed.netloc or
                parsed.path or parsed.query or parsed.fragment or
                (not self.local and parsed.scheme != 'https') or len(self.origin) > 220):
            raise ValueError("Choose a local HTTP origin or an HTTPS store origin.")
        self.secure = parsed.scheme == 'https'
        self.host = parsed.netloc.lower()
        if not self.local and not shared:
            raise ValueError('Start shared_store on the configured HTTPS host to share this register.')
        self.demo_enabled = False
        self.practice_week = None
        self.founders_test = False
        self.shelf_tag_mode = shelf_tag_worker.configured_mode()
        if self.managed:
            if shared and not self.auth_path.is_file():
                raise ValueError('Provide the existing Rafchu owner database for this shared installation.')
            initialize(self.auth_path)
        initialize(self.db_path, self.workspace)

    def operator_session(self, auth_db, token):
        operator, csrf = accounts.session(auth_db, token)
        if self.managed and operator:
            if operator['role'] != 'owner':
                return None, None
            csrf = hmac.new(csrf.encode(), b'rafchu-register/iida', hashlib.sha256).hexdigest()
        return operator, csrf

    def __call__(self, env, start_response):
        import price_snapshot
        try:
            with price_snapshot.use_path(price_snapshot.path_for(self.db_path)):
                res = self.dispatch(env)
        except (AppError, ledger.LedgerError, integrations.IntegrationError, catalog.CatalogError, catalog_mapping.MappingError) as exc:
            challenge = [('WWW-Authenticate','Bearer realm="Rafchu Register"')] if (
                exc.status == 401 and env.get('PATH_INFO','').startswith(('/api/v1/','/price-checker/research/'))) else []
            res = Response({'error': str(exc)}, exc.status,headers=challenge)
        except (csv.Error, UnicodeError, json.JSONDecodeError):
            res = Response({'error':'The supplied file or JSON could not be read.'},400)
        except sqlite3.OperationalError as exc:
            if 'locked' in str(exc).lower():
                res = Response({'error':'The ledger is busy. Retry the same request.'},503)
            elif getattr(exc,'sqlite_errorname','')=='SQLITE_FULL' or str(exc).lower()=='database or disk is full':
                res = Response({'error':'The register is out of storage. Free space on the store server, then retry the same request.'},507)
            else:
                print('Storage operation failed:', str(exc), file=sys.stderr)
                res = Response({'error':'Unable to complete the storage operation.'},500)
        except Exception:
            import traceback
            traceback.print_exc()
            res = Response({'error':'The request could not be completed.'},500)
        cache = 'private, no-cache' if any(name == 'ETag' for name,_ in res.headers) else 'no-store'
        headers = [*res.headers, ('Content-Length',str(len(res.body))), ('Cache-Control',cache),
                   ('X-Content-Type-Options','nosniff'),('Referrer-Policy','no-referrer'),
                   ('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                    "img-src 'self' data: blob: https://assets.tcgdex.net https://images.tcggo.com https://www.pokemon-card.com/assets/images/card_images/ "
                    "https://images.scrydex.com/pokemon/ https://tcgplayer-cdn.tcgplayer.com/product/ https://pokumon.com/wp-content/uploads/ "
                    "https://www.pokewiki.de/images/; media-src 'self' blob:; "
                    "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")]
        if self.secure:
            headers.append(('Strict-Transport-Security','max-age=31536000'))
        start_response(f'{res.status} {HTTPStatus(res.status).phrase}',headers)
        return [res.body]

    def cookie(self,name,value,age):
        secure = '; Secure' if self.secure else ''
        return ('Set-Cookie', f'{name}{self.cookie_suffix}={value}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict{secure}')

    def dispatch(self, env):
        path, method = env.get('PATH_INFO',''), env['REQUEST_METHOD']
        if env.get('HTTP_HOST','').lower() != self.host:
            raise AppError(400, 'Use the configured store address.')
        if method not in ('GET','POST') and not (method == 'PATCH' and path.startswith('/api/v1/')):
            raise AppError(405,'Use GET or POST.')
        if method == 'GET' and (path in ('/','/index.html','/favicon.ico','/sell-trade','/sell-trade/') or path.startswith('/static/')):
            item = 'index.html' if path in ('/','/index.html') else path.removeprefix('/static/')
            if path.rstrip('/') == '/sell-trade':
                item = 'sell-trade.html'
            base = ROOT / 'static'
            target = (base / item).resolve()
            if base not in target.parents or not target.is_file():
                raise AppError(404,'File not found.')
            info = target.stat()
            tag = f'"{info.st_mtime_ns:x}-{info.st_size:x}"'
            content_type = mimetypes.guess_type(target)[0] or 'application/octet-stream'
            if env.get('HTTP_IF_NONE_MATCH') == tag:
                return Response(b'',304,content_type,headers=[('ETag',tag)])
            return Response(target.read_bytes(),content_type=content_type,headers=[('ETag',tag)])
        if path == '/api/v1/openapi.json' and method == 'GET':
            contract=json.loads((ROOT/'static'/'openapi.json').read_text(encoding='utf-8'))
            contract['servers']=[{'url':self.origin}]
            return Response(contract)
        if path == '/agent-guide' and method == 'GET':
            return Response((ROOT/'BOT_CLIENTS.md').read_bytes(),content_type='text/plain; charset=utf-8')
        research_page = re.fullmatch(r'/price-checker/research/(IR-[0-9A-F]{16})',path)
        if research_page and env.get('HTTP_AUTHORIZATION'):
            return Response(bot_api.dispatch(self,env,'/api/v1/buy-ins/requests/'+research_page[1],method))
        if path.startswith('/api/v1/'):
            return Response(bot_api.dispatch(self,env,path,method))
        channel_route = re.fullmatch(r'/api/(orders|woocommerce|shopify-orders)/([A-Za-z0-9_-]{1,64})',path)
        if channel_route and method == 'POST':
            with closing(ledger.connect(str(self.db_path))) as db:
                raw = self.body(env, 2_000_000)
                headers = Message()
                for name, value in env.items():
                    if name.startswith('HTTP_'):
                        headers[name[5:].replace('_','-')] = value
                kind, channel = channel_route.groups()
                if kind == 'shopify-orders':
                    import shopify_channel
                    return Response(shopify_channel.webhook(db,channel,headers,raw))
                if kind == 'woocommerce':
                    return Response(integrations.woocommerce_order(db, channel, headers, raw))
                actor = integrations.verify_order(channel, headers, raw, conn=db)
                obj = self.json(raw)
                ref = obj.get('reference')
                if not isinstance(ref,str) or not ref.strip() or len(ref)>200:
                    raise AppError(400,'A unique order line reference is required.')
                payload = {k:obj.get(k) for k in ('card_id','amount_cents','reference')}
                payload['channel'] = channel
                key = 'order:' + hashlib.sha256((channel+'\0'+ref).encode()).hexdigest()
                try:
                    result = ledger.run(db, actor, 'sell', payload, key)
                    return Response(dict(accepted=True, event_id=result['event_id'],
                                         card_id=result['card']['id'], reference=ref))
                except ledger.LedgerError as exc:
                    if exc.status in (404,409):
                        integrations.record_order_conflict(db, channel, payload, str(exc))
                    raise
        cookies = SimpleCookie()
        try:
            cookies.load(env.get('HTTP_COOKIE',''))
        except CookieError:
            pass
        def ck(name):
            scoped = name + self.cookie_suffix
            return cookies[scoped].value if scoped in cookies else ''
        demo_mode = False
        if method == 'GET' and path == '/api/customer-offers/options':
            return Response(dict(languages=catalog.languages(),conditions=['NM','MT','EX','GD','LP','PL','PO'],
                                 finishes=['Normal','Holo','Reverse holo'],demo=demo_mode))
        if method == 'GET' and path == '/api/customer-offers/catalog':
            query = bot_api.query_params(env)
            if set(query) - {'q','language','set','number'}:
                raise AppError(400,'Search by card name, set, collector number or language.')
            return Response(catalog.search(query.get('q',''),query.get('language','English'),
                                           query.get('number',''),query.get('set','')))
        if method == 'GET' and path == '/store':
            card = parse_qs(env.get('QUERY_STRING','')).get('card',[''])[0]
            target = '/?card=' + quote(card,safe='') if card else '/'
            return Response(b'',303,'text/plain',[
                self.cookie('rafchu_register_view','',0),('Location',target)])
        if method == 'POST' and (env.get('HTTP_ORIGIN') not in (None,'',self.origin)
                                 or env.get('HTTP_SEC_FETCH_SITE') == 'cross-site'):
            raise AppError(403,'Open the form in your store workspace.')
        path_db = self.db_path
        session_cookie = 'rafchu_register_session'
        token = ck(session_cookie)
        with closing(ledger.connect(str(path_db))) as db, (
            closing(ledger.connect(str(self.auth_path))) if self.managed else nullcontext(db)
        ) as auth_db:
            # Hosted delivery results are trusted WSGI values, never browser input. Record the
            # outcome even if the operator signed out while the receiver acknowledged the request.
            completed_delivery = env.get('the_keep.instinct_result')
            if path == '/api/price-checker/ask-instinct' and completed_delivery and not demo_mode:
                instinct_research.finish_delivery(db,*completed_delivery)
            user, csrf = self.operator_session(auth_db,token)
            if research_page and method == 'GET' and not user and 'application/json' in env.get('HTTP_ACCEPT',''):
                raise AppError(401,'Sign in or supply the Instinct research bearer token.')
            if research_page and method == 'GET' and (not user or user['must_change_password']):
                return Response((ROOT/'static'/'index.html').read_bytes(),content_type='text/html; charset=utf-8')
            def envelope():
                return dict(app='rafchu-register',workspace=self.workspace,user=user,csrf=csrf,needs_setup=not bool(auth_db.execute('SELECT 1 FROM operators LIMIT 1').fetchone()),
                            demo=demo_mode,demo_available=self.demo_enabled,founders_test=self.founders_test,
                            can_manage_founder_tickets=founder_tickets.can_manage(db,user,self.founders_test,demo_mode),
                            can_review_feedback=feedback.can_review(db,user,self.founders_test,demo_mode))
            def shelf_response(result):
                return Response(dict(result, mode='preview' if demo_mode else self.shelf_tag_mode))
            if path == '/api/session' and method == 'GET':
                return Response(envelope())
            if method == 'POST':
                if env.get('CONTENT_TYPE','').split(';')[0].strip() != 'application/json':
                    raise AppError(415,'Send a JSON object.')
                limits = {'/api/rafchu/receive-handoff':16*1024*1024,'/api/rafchu/cancel-handoff':16*1024*1024,'/api/actions/reconcile_processor':5*1024*1024,'/api/prices/import':48*1024*1024, '/api/reconcile':5*1024*1024,
                          '/api/artwork/suggest':1150*1024, '/api/feedback':48*1024,
                          '/api/price-checker/draft':price_checker_drafts.BODY_LIMIT,
                          '/api/customer-offers':64*1024,'/api/price-checker/scan':price_checker_scan.BODY_LIMIT}
                payload = self.json(self.body(env, limits.get(path, 512*1024)))
                if path == '/api/customer-offers':
                    if demo_mode:
                        raise AppError(403,'Open the live store to submit a customer offer.')
                    return Response(customer_offers.submit(db,payload,env.get('HTTP_IDEMPOTENCY_KEY',''),
                                    peer=env.get('REMOTE_ADDR','')),202)
                if path == '/api/feedback':
                    destination = closing(ledger.connect(str(self.db_path))) if demo_mode else nullcontext(db)
                    with destination as queue, accounts.transaction(queue):
                        user, csrf = self.operator_session(auth_db,token)
                        if user:
                            if not hmac.compare_digest(csrf, env.get('HTTP_X_CSRF_TOKEN','')):
                                raise AppError(403,'Refresh your session and retry.')
                        elif env.get('HTTP_ORIGIN') != self.origin or env.get('HTTP_X_CSRF_TOKEN'):
                            raise AppError(403,'Open the feedback form in your store workspace.')
                        source = 'demo' if demo_mode else ('store' if user else 'guest')
                        result = feedback.submit(queue,user,source,env.get('REMOTE_ADDR') or 'unknown',payload,
                                                 env.get('HTTP_IDEMPOTENCY_KEY',''))
                    return Response(result,201)
                if path in ('/api/setup','/api/login'):
                    if path == '/api/setup':
                        if not self.local:
                            raise AppError(403,'Initialize the first owner locally on the store server.')
                        _, token = accounts.create(auth_db, payload)
                    else:
                        token = accounts.login(auth_db, payload, env.get('REMOTE_ADDR','local'))
                    user, csrf = self.operator_session(auth_db,token)
                    return Response(envelope(),headers=[self.cookie(session_cookie,token,43200)])
            accounts.check_role(user, ('owner','manager','staff'))
            if self.managed:
                if path == '/api/team' or path.startswith('/api/team/'):
                    raise AppError(403, 'Manage the shared owner login in Rafchu Register.')
                if method == 'POST' and path not in ('/api/password', '/api/logout'):
                    auth_db.execute('BEGIN IMMEDIATE')
                    user, csrf = self.operator_session(auth_db,token)
                    accounts.check_role(user, ('owner',))
                if not db.execute('SELECT 1 FROM operators WHERE id=?',(user['id'],)).fetchone():
                    with accounts.transaction(db):
                        db.execute('INSERT OR IGNORE INTO operators(id,name,login,role,password) VALUES(?,?,?,?,?)',
                                   (user['id'],user['name'],'managed:'+user['id'],'owner',''))
            if user['must_change_password'] and path not in ('/api/password','/api/logout'):
                raise AppError(403,'Set a personal password before entering the store workspace.')
            if method == 'GET' and path in ('/api/rafchu/register-id','/api/rafchu/sales-export','/api/rafchu/returns','/api/rafchu/return-proof'):
                import rafchu_handoff
                with accounts.transaction(db):
                    operator, _ = self.operator_session(auth_db,token)
                    accounts.check_role(operator, MANAGE)
                    if operator['must_change_password']:
                        raise AppError(403,'Refresh your session and retry.')
                    if path in ('/api/rafchu/returns','/api/rafchu/return-proof'):
                        import rafchu_return
                        if path == '/api/rafchu/returns':
                            return Response(rafchu_return.overview(db))
                        params=bot_api.query_params(env)
                        if set(params) != {'id'}:
                            raise AppError(400,'Choose an existing return ID.')
                        return Response(rafchu_return.proof(db,params['id']),headers=[
                            ('Content-Disposition','attachment; filename="rafchu-stock-return.json"')])
                    if path == '/api/rafchu/register-id':
                        return Response({'registerId':rafchu_handoff.register_id(db)})
                    return Response(rafchu_handoff.sales_export(db),headers=[
                        ('Content-Disposition','attachment; filename="rafchu-register-sales.json"')])
            if method == 'POST':
                if not hmac.compare_digest(csrf, env.get('HTTP_X_CSRF_TOKEN','')):
                    raise AppError(403,'Refresh your session and retry.')
                if path in ('/api/rafchu/receive-handoff','/api/rafchu/cancel-handoff','/api/rafchu/return-stock','/api/founder-tickets'):
                    with accounts.transaction(db):
                        operator, current_csrf = self.operator_session(auth_db,token)
                        accounts.check_role(operator, MANAGE)
                        if operator['must_change_password'] or not hmac.compare_digest(current_csrf,csrf):
                            raise AppError(403,'Refresh your session and retry.')
                        if path == '/api/rafchu/return-stock':
                            import rafchu_return
                            return Response(rafchu_return.release(db,operator,payload))
                        if path.startswith('/api/rafchu/'):
                            import rafchu_handoff
                            if path == '/api/rafchu/cancel-handoff':
                                return Response(rafchu_handoff.cancel(db,operator,payload))
                            return Response(rafchu_handoff.receive(db,operator,payload))
                        return Response(founder_tickets.create(db,operator,payload,
                            env.get('HTTP_IDEMPOTENCY_KEY','')),201)
                offer_action = re.fullmatch(r'/api/customer-offers/(CO-[0-9A-F]{16})/(approve|decline|retry)',path)
                if offer_action:
                    offer_id, operation = offer_action.groups()
                    key = env.get('HTTP_IDEMPOTENCY_KEY','')
                    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,160}',key):
                        raise AppError(400,'Supply an idempotency key for this offer action.')
                    with accounts.transaction(db):
                        operator, current_csrf = self.operator_session(auth_db,token)
                        accounts.check_role(operator, buy_in_quotes.TEAM)
                        if operator['must_change_password'] or not hmac.compare_digest(current_csrf,csrf):
                            raise AppError(403,'Refresh your session before updating this offer.')
                        if operation == 'approve':
                            if 'customer_offer' in payload:
                                raise AppError(400,'Use the offer reference in the page address.')
                            return Response(ledger.run_in_transaction(db,operator,'settle_buy_in',
                                            dict(payload,customer_offer=offer_id),key))
                        if set(payload) != ({'reason'} if operation == 'decline' else set()):
                            raise AppError(400,'Unexpected fields for this offer action.')
                        key,digest,prior = buy_in_quotes._request(db,operator,key,'customer-offer-'+operation,
                                                                   [offer_id,payload])
                        if prior:
                            return Response(prior)
                        result = (customer_offers.decline(db,operator,offer_id,payload['reason'])
                                  if operation == 'decline' else customer_offers.retry(db,operator,offer_id))
                        return Response(buy_in_quotes._remember(db,operator,key,digest,result))
                decision = re.fullmatch(r'/api/feedback/([1-9][0-9]{0,17})/review',path)
                ticket_status = re.fullmatch(r'/api/founder-tickets/(' + founder_tickets.ID_PATTERN + ')/status',path)
                if ticket_status:
                    with accounts.transaction(db):
                        current, current_csrf = self.operator_session(auth_db,token)
                        founder_tickets.require_founder(db,current,self.founders_test,demo_mode)
                        if not hmac.compare_digest(current_csrf,csrf):
                            raise AppError(403,'Refresh your session and retry.')
                        return Response(founder_tickets.update_status(db,int(ticket_status[1]),payload))
                if decision:
                    with accounts.transaction(db):
                        current, current_csrf = self.operator_session(auth_db,token)
                        feedback.require_reviewer(db,current,self.founders_test,demo_mode)
                        if not hmac.compare_digest(current_csrf,csrf):
                            raise AppError(403,'Refresh your session and retry.')
                        return Response(feedback.review(db,current,int(decision[1]),payload))
                if path in ('/api/buy-in-agents','/api/buy-in-agents/instinct-delivery'):
                    if demo_mode:
                        raise AppError(403,'Configure assistant connections in the signed-in store.')
                    with accounts.transaction(db):
                        current, current_csrf = self.operator_session(auth_db,token)
                        accounts.check_role(current, ('owner',))
                        if current['must_change_password'] or not hmac.compare_digest(current_csrf,csrf):
                            raise AppError(403,'Refresh your owner session before changing a credential.')
                        if path.endswith('/instinct-delivery'):
                            return Response(instinct_delivery.configure(db,current,payload,bot_api.config_path(path_db)))
                        result = buy_in_agents.change(db,current,payload,can_manage_tickets=
                            founder_tickets.can_manage(db,current,self.founders_test,demo_mode))
                        return Response(dict(result,instinct_delivery=instinct_delivery.owner_settings(
                            db,current,bot_api.config_path(path_db))))
                if path == '/api/price-checker/draft':
                    if demo_mode:
                        raise AppError(403,'Open the signed-in store to save a draft.')
                    with accounts.transaction(db):
                        current, current_csrf = self.operator_session(auth_db,token)
                        accounts.check_role(current, buy_in_quotes.TEAM)
                        if current['must_change_password'] or not hmac.compare_digest(current_csrf,csrf):
                            raise AppError(403,'Refresh your session before saving the draft.')
                        return Response(price_checker_drafts.write(db,current,payload))
                if path == '/api/price-checker/preview':
                    return Response(buy_in_deals.preview(db,user,payload))
                if path == '/api/price-checker/scan':
                    if demo_mode:
                        raise AppError(403,'Open the signed-in store to scan cards.')
                    if 'the_keep.scan_result' in env:
                        return Response(env['the_keep.scan_result'])
                    work = price_checker_scan.prepare(payload)
                    artwork_review.reserve_checker_scan(db,founders=self.founders_test)
                    if 'the_keep.defer_scan' in env:
                        env['the_keep.defer_scan'](work)
                        return Response({'status':'scanning'})
                    return Response(price_checker_scan.recognize(work))
                if path == '/api/price-checker/ask-instinct':
                    if demo_mode:
                        raise AppError(403,'Open the store register to send research to Instinct.')
                    if completed_delivery:
                        return Response(instinct_research.get_for_staff(db,user,completed_delivery[0],self.origin))
                    return Response(self.ask_instinct(db,env,token,csrf,payload,auth_db))
                if path.startswith('/api/buy-in/'):
                    if path == '/api/buy-in/quote-fx':
                        if demo_mode:
                            return Response(buy_in_quotes.get(db,user,payload.get('quote_id')))
                        return Response(buy_in_quotes.enrich_fx(db,user,payload,defer=env.get('the_keep.defer_fx'),
                                                                converted=env.get('the_keep.fx_result')))
                    if path == '/api/buy-in/products':
                        if set(payload) not in ({'catalog_id'},{'catalog_id','finish'}):
                            raise AppError(400,'Choose a catalog printing and optionally a physical finish.')
                        finish = ledger._text(payload,'finish',required=True) if 'finish' in payload else None
                        record = catalog.get(ledger._text(payload,'catalog_id',required=True))
                        if demo_mode:
                            return Response({'candidates':[], 'finishes':[]})
                        cached = catalog_mapping.cached_purchase_editions(db,record,finish)
                        if cached is not None:
                            return Response(cached)
                        # The shared register can release its lock during a provider lookup.
                        if 'the_keep.editions_result' in env:
                            options = env['the_keep.editions_result']
                        elif 'the_keep.defer_editions' in env:
                            env['the_keep.defer_editions']((record,finish,payload))
                            return Response({'status':'looking_up'})
                        else:
                            options = catalog_mapping.purchase_editions(record,finish)
                        catalog_mapping.remember_purchase_editions(db,record,options)
                        return Response(options)
                    key = env.get('HTTP_IDEMPOTENCY_KEY','')
                    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,160}',key):
                        raise AppError(400,'Supply an idempotency key for the purchase quote.')
                    if path == '/api/buy-in/quotes':
                        capture = env.get('the_keep.defer_quote')
                        return Response(buy_in_quotes.open_quote(db,user,payload,key,
                                        offline=demo_mode,
                                        defer=(lambda printing:capture((printing,payload))) if capture else None,
                                        fetched=env.get('the_keep.quote_result')))
                    if path == '/api/buy-in/observe':
                        if demo_mode:
                            raise AppError(403,'Open the store register to record live purchase prices.')
                        return Response(buy_in_quotes.observe(db,user,payload,key))
                if path == '/api/artwork/suggest':
                    if demo_mode:
                        raise AppError(403, 'Open a signed-in store register to request an AI review.')
                    if set(payload) - {'card_id','photo','retry'} or type(payload.get('retry',False)) != bool:
                        raise AppError(400, 'Supply the copy ID, an optional JPEG and an optional retry flag.')
                    if 'the_keep.artwork_result' in env:
                        return Response(artwork_review.finish(db,payload['card_id'],env['the_keep.artwork_result'],founders=self.founders_test))
                    return Response(artwork_review.suggest(db,user,payload.get('card_id'),
                                    photo=payload.get('photo'),retry=payload.get('retry',False),
                                    request_key=env.get('HTTP_IDEMPOTENCY_KEY',''),defer=env.get('the_keep.defer_artwork'),
                                    founders=self.founders_test))
                if path == '/api/artwork/decide':
                    if set(payload) != {'card_id','review_id','candidate_id'} or not isinstance(payload['candidate_id'],str):
                        raise AppError(400, 'Supply the copy ID, review ID and selected candidate ID, or an empty selection.')
                    with accounts.transaction(db):
                        current, current_csrf = self.operator_session(auth_db,token)
                        accounts.check_role(current, ('owner','manager','staff'))
                        if current['must_change_password'] or not hmac.compare_digest(current_csrf,csrf):
                            raise AppError(403, 'Refresh your session before recording the image decision.')
                        decision = 'confirm' if payload['candidate_id'] else 'reject'
                        return Response(artwork_review.decide(db,current,payload['card_id'],payload['review_id'],
                                                              decision,payload['candidate_id'],founders=self.founders_test))
                if path == '/api/password':
                    token = accounts.change_password(auth_db,user,payload)
                    user, csrf = self.operator_session(auth_db,token)
                    return Response(envelope(),headers=[self.cookie(session_cookie,token,43200)])
                if path == '/api/actions/return_sale':
                    raise AppError(410, ledger.FINAL_SALE_MESSAGE)
                key = env.get('HTTP_IDEMPOTENCY_KEY','').strip()
                if path.startswith('/api/actions/') or path in ('/api/prices/import','/api/reconcile','/api/channel-conflicts/resolve','/api/shelf-tags/bind'):
                    if not key or len(key)>160:
                        raise AppError(400,'An idempotency key of up to 160 characters is required.')
                if path in ('/api/sealed-market/lookup','/api/sealed-market/search'):
                    accounts.check_role(user,MANAGE)
                    if demo_mode:
                        raise AppError(403,'Open the connected store to look up live sealed prices.')
                    if path.endswith('/search'):
                        return Response(sealed_market.search_catalog(payload,defer=env.get('the_keep.defer_sealed_search'),
                                       fetched=env.get('the_keep.sealed_search_result')))
                    def reauthorize_lookup():
                        operator, current_csrf = self.operator_session(auth_db,token)
                        accounts.check_role(operator,MANAGE)
                        if operator['must_change_password'] or not hmac.compare_digest(current_csrf,csrf):
                            raise AppError(403,'Refresh your session before saving the quote.')
                    return Response(sealed_market.lookup(db,user,payload,key,reauthorize=reauthorize_lookup,
                        defer=env.get('the_keep.defer_sealed'),fetched=env.get('the_keep.sealed_result')))
                if path == '/api/shelf-tags/bind':
                    result = shelf_tags.bind(db, payload.get('card_id'), payload.get('tag_id'), actor_id=user['id'], key=key)
                    return shelf_response(result)
                action = path.removeprefix('/api/actions/')
                if path.startswith('/api/actions/') and action in ACTIONS:
                    if action=='recheck_listing' and demo_mode:
                        raise AppError(400,'Listing checks require the connected store workspace.')
                    if action == 'price':
                        payload['source'] = 'manual'
                        payload.pop('as_of', None)
                    # A sign-out or account change may commit while this till waits for a writer.
                    with accounts.transaction(db):
                        current, current_csrf = self.operator_session(auth_db,token)
                        accounts.check_role(current, ('owner','manager','staff'))
                        if current['must_change_password'] or not hmac.compare_digest(current_csrf,csrf):
                            raise AppError(403,'Refresh your session before posting a stock action.')
                        return Response(ledger.run_in_transaction(db,current,action,payload,key))
                if path == '/api/credits/print-code':
                    accounts.check_role(user,MANAGE)
                    return Response(store_credit.print_code(db,user,payload))
                if path == '/api/credits/balance':
                    return Response(store_credit.balance(db,user,payload))
                if path == '/api/credits/checkout-status':
                    return Response(store_credit.checkout_status(db,user,payload))
                if path == '/api/channel-orders/product-quantity':
                    accounts.check_role(user,MANAGE)
                    if demo_mode or self.founders_test:
                        raise AppError(403,'Storefront reads are available in the connected store workspace.')
                    import web_product_stock
                    return Response(web_product_stock.inspect(db,payload))
                shopify = re.fullmatch(r'/api/shopify/(preview|bind|recover|restore|unbind)',path)
                if shopify:
                    accounts.check_role(user,MANAGE)
                    if demo_mode:
                        raise AppError(400,'Use the connected store workspace to manage Shopify.')
                    if shopify[1] != 'preview' and (not key or len(key)>160):
                        raise AppError(400,'An idempotency key of up to 160 characters is required.')
                    import shopify_channel
                    return Response(shopify_channel.manage(db,user,shopify[1],payload,key))
                if path == '/api/receiving/preview':
                    return Response(receiving.preview_csv(db,payload))
                if path == '/api/products/scan':
                    with db:
                        db.execute('BEGIN')
                        result=products.resolve(db,payload.get('code'),payload.get('location',''),
                                                payload.get('excluded',[]),payload.get('price_cents'),
                                                unlabelled=payload.get('unlabelled_confirmed',False))
                        if result['card']:
                            result['card']=stock_register.scan_record(db,result['card'])
                        return Response(result)
                if path == '/api/logout':
                    auth_db.execute('DELETE FROM sessions WHERE token=?',(accounts.digest(token),))
                    user, csrf = None, None
                    return Response(envelope(),headers=[self.cookie(session_cookie,'',0)])
                if path == '/api/team':
                    accounts.check_role(user, ('owner',))
                    member, _ = accounts.create(db,payload,user)
                    return Response(member,201)
                match = re.fullmatch(r'/api/team/([a-f0-9]{32})/disable',path)
                if match:
                    accounts.disable(db,match[1],user)
                    return Response({'disabled':True})
                accounts.check_role(user,MANAGE)
                if path == '/api/catalog/tcggo-identity':
                    return Response(catalog_mapping.identity(payload.get('catalog_id'),demo_mode))
                if path == '/api/catalog/cardmarket-candidate':
                    card = ledger.get_card(db,payload.get('card_id'))
                    return Response(catalog_mapping.review(db,user,card,payload,demo_mode))
                if path in ('/api/cardmarket/bind','/api/cardmarket/order'):
                    if demo_mode:
                        raise AppError(400,'Live marketplace actions are available in the store workspace.')
                    import cardmarket_seller
                    try:
                        action = cardmarket_seller.bind if path.endswith('/bind') else cardmarket_seller.recover_order
                        return Response(action(db,user,payload))
                    except cardmarket_seller.SellerError as exc:
                        raise AppError(exc.status,str(exc)) from None
                if path == '/api/prices/import':
                    return Response(integrations.import_prices(db,user,payload.get('source'),payload.get('content'),request_id=key))
                if path == '/api/reconcile':
                    return Response(accounting.compare(db,user,payload,key))
                if path == '/api/channel-orders/woocommerce-recover':
                    if demo_mode:
                        raise AppError(400,'Order recovery requires the connected store workspace.')
                    return Response(integrations.recover_woocommerce_order(db,user,payload))
                if path == '/api/channel-conflicts/resolve':
                    return Response(integrations.resolve_conflict(db,user,payload,key))
            if method == 'GET':
                if path == '/api/customer-offers/queue':
                    query = bot_api.query_params(env)
                    if set(query) - {'q'}:
                        raise AppError(400,'Use q to search the customer offer queue.')
                    return Response(customer_offers.listing(db,user,query.get('q','')))
                customer_offer = re.fullmatch(r'/api/customer-offers/(CO-[0-9A-F]{16})',path)
                if customer_offer:
                    return Response(customer_offers.get(db,user,customer_offer[1]))
                if research_page or path == '/api/price-checker/research':
                    if demo_mode:
                        raise AppError(403,'Open the store register to view this research request.')
                    if research_page:
                        info = instinct_research.get_for_staff(db,user,research_page[1],self.origin)
                        return Response(_research_page(info),content_type='text/html; charset=utf-8')
                    params = bot_api.query_params(env)
                    if set(params) != {'id'}:
                        raise AppError(400,'Supply a research request ID.')
                    return Response(instinct_research.get_for_staff(db,user,params['id'],self.origin))
                if path == '/api/price-checker/draft':
                    if demo_mode:
                        raise AppError(403,'Open the signed-in store to load a draft.')
                    return Response(price_checker_drafts.read(db,user))
                if path == '/api/price-checker/settings':
                    client_file = bot_api.config_path(path_db)
                    research = _research_settings(db,client_file,demo=demo_mode)
                    names = sorted({client['name'] for client in research['clients']})
                    return Response(dict(buy_in_deals.settings(db),research_assistants=names,instinct=research,
                                         photo_scans=artwork_review.photo_allowance(db,founders=self.founders_test)))
                if path == '/api/feedback':
                    feedback.require_reviewer(db,user,self.founders_test,demo_mode)
                    return Response(feedback.listing(db,bot_api.query_params(env)))
                ticket = re.fullmatch(r'/api/founder-tickets/(' + founder_tickets.ID_PATTERN + ')',path)
                if path in ('/api/founder-tickets', '/api/founder-tickets/dashboard') or ticket:
                    founder_tickets.require_founder(db,user,self.founders_test,demo_mode)
                    params = bot_api.query_params(env)
                    if path == '/api/founder-tickets/dashboard':
                        if params:
                            raise AppError(400,'Read the dashboard without query parameters.')
                        return Response(founder_tickets.dashboard(db))
                    if ticket:
                        if params:
                            raise AppError(400,'Read the ticket without query parameters.')
                        return Response(founder_tickets.get(db,int(ticket[1])))
                    return Response(founder_tickets.listing(db,params))
                if path in ('/api/buy-in-agents', '/api/assistant-adapter.zip'):
                    accounts.check_role(user, ('owner',))
                    if demo_mode:
                        raise AppError(403,'Open the signed-in store to view assistant connections.')
                    if path == '/api/assistant-adapter.zip':
                        archive = io.BytesIO()
                        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as bundle:
                            for name in ('keep_mcp.py', 'requirements-agents.txt', 'static/openapi.json', 'BOT_CLIENTS.md'):
                                bundle.writestr(name, (ROOT / name).read_bytes())
                        return Response(archive.getvalue(), content_type='application/zip', headers=[
                            ('Content-Disposition', 'attachment; filename="rafchu-register-mcp.zip"')])
                    return Response(dict(buy_in_agents.listing(db,user),
                        instinct_delivery=instinct_delivery.owner_settings(db,user,bot_api.config_path(path_db))))
                if path == '/api/buy-in/guide':
                    accounts.check_role(user,buy_in_quotes.TEAM)
                    params = bot_api.query_params(env)
                    if set(params) != {'product','finish'}:
                        raise AppError(400,'Choose a Cardmarket product and its physical finish.')
                    printing = dict(cardmarket_id=bot_pricing._id(params['product'],'product'),
                                    finish=ledger._text(params,'finish',required=True))
                    if demo_mode:
                        guide,_ = buy_in_quotes.offline_snapshot(printing)
                    else:
                        guide = buy_in_quotes.guide_for(printing,local_only=True)
                    return Response(guide)
                if path == '/api/buy-in/quote':
                    query = parse_qs(env.get('QUERY_STRING',''),keep_blank_values=True)
                    if set(query) != {'id'} or len(query['id']) != 1:
                        raise AppError(400,'Supply a single quote ID.')
                    return Response(buy_in_quotes.get(db,user,query['id'][0]))
                if path == '/api/artwork/review':
                    query = parse_qs(env.get('QUERY_STRING',''),keep_blank_values=True)
                    if set(query) != {'card_id'} or len(query['card_id']) != 1:
                        raise AppError(400,'Supply a single inventory copy ID.')
                    review = artwork_review.get(db,query['card_id'][0],founders=self.founders_test)
                    if demo_mode:
                        review['enabled'] = False
                    return Response(review)
                if path in ('/api/consignments','/api/consignments.csv','/api/consignments/terms'):
                    accounts.check_role(user,MANAGE)
                    query=parse_qs(env.get('QUERY_STRING',''),keep_blank_values=True)
                    allowed={'card_id'} if path.endswith('/terms') else {'consignor_ref','before'}
                    if set(query)-allowed or any(len(values)!=1 for values in query.values()):
                        raise AppError(400,'Invalid consignment query.')
                    with db:
                        db.execute('BEGIN')
                        if path.endswith('.csv'):
                            return Response(consignment.export(db,query.get('consignor_ref',[None])[0]),
                                content_type='text/csv; charset=utf-8',headers=[('Content-Disposition',
                                'attachment; filename="rafchu-register-consignments.csv"')])
                        if path.endswith('/terms'):
                            card=ledger.get_card(db,query.get('card_id',[''])[0])
                            return Response({'terms':consignment.terms(db,card['id'])})
                        return Response(consignment.statement(db,query.get('consignor_ref',[None])[0],
                                                              query.get('before',[None])[0]))
                if path in ('/api/accounting/vat','/api/accounting/vat.csv'):
                    import vat_report
                    accounts.check_role(user,MANAGE)
                    query=parse_qs(env.get('QUERY_STRING',''))
                    if path.endswith('.csv'):
                        return Response(vat_report.export(db,query),content_type='text/csv; charset=utf-8',
                            headers=[('Content-Disposition','attachment; filename="rafchu-register-vat.csv"')])
                    return Response(vat_report.report(db,query))
                if path in ('/api/purchase-orders','/api/purchase-orders/detail','/api/replenishment'):
                    params = parse_qs(env.get('QUERY_STRING',''))
                    reader = {'/api/purchase-orders':purchase_orders.list_orders,
                              '/api/purchase-orders/detail':purchase_orders.detail,'/api/replenishment':purchase_orders.replenishment}[path]
                    return Response(reader(db,user,params))
                if path == '/api/card-services':
                    params = parse_qs(env.get('QUERY_STRING',''), keep_blank_values=True)
                    if params.keys() - {'status','before'} or any(len(values) != 1 for values in params.values()):
                        raise AppError(400, 'Use one status and one optional page cursor.')
                    return Response(card_service.listing(db,status=params.get('status',['open'])[0],
                                                         before=params.get('before',[None])[0]))
                if path == '/api/transfers':
                    params = parse_qs(env.get('QUERY_STRING',''))
                    return Response(transfers.listing(db,status=params.get('status',['open'])[0],before=params.get('before',[None])[0]))
                manifest = re.fullmatch(r'/api/transfers/(TR-[0-9A-F]{16})',path)
                if manifest:
                    return Response(transfers.details(db,manifest[1]))
                if path == '/api/tenders.csv':
                    accounts.check_role(user,MANAGE)
                    day = parse_qs(env.get('QUERY_STRING','')).get('day',[''])[0]
                    return Response(accounting.tender_export(db,day),content_type='text/csv; charset=utf-8',
                        headers=[('Content-Disposition','attachment; filename="rafchu-register-tenders.csv"')])
                if path == '/api/pulse':
                    revision = db.execute('SELECT COALESCE(MAX(id),0) FROM events').fetchone()[0]
                    return Response({'event_id':revision,'user_id':user['id']})
                if path == '/api/pricing/coverage':
                    with db:
                        db.execute('BEGIN')
                        return Response(pricing_control.coverage(db,parse_qs(env.get('QUERY_STRING',''))))
                if path == '/api/pricing/reviews':
                    accounts.check_role(user,MANAGE)
                    query = parse_qs(env.get('QUERY_STRING',''))
                    return Response(pricing_control.reviews(db,query.get('before',[None])[0]))
                rule = re.fullmatch(r'/api/pricing/rules/(' + ledger.SKU_PATTERN + r')',path)
                if rule:
                    card = ledger.get_card(db,rule[1])
                    return Response({'card':card,'rule':pricing_control.rule(db,card['id'])})
                if path in ('/api/valuation','/api/valuation.csv'):
                    accounts.check_role(user,MANAGE)
                    import valuation
                    params = parse_qs(env.get('QUERY_STRING',''))
                    if path.endswith('.csv'):
                        return Response(valuation.export(db,params),content_type='text/csv; charset=utf-8',
                            headers=[('Content-Disposition','attachment; filename="rafchu-register-valuation.csv"')])
                    return Response(valuation.report(db,params))
                if path == '/api/credits':
                    accounts.check_role(user,MANAGE)
                    query = parse_qs(env.get('QUERY_STRING',''))
                    return Response(store_credit.list_credits(db,user,query=query.get('q',[''])[0],before=query.get('before',[None])[0]))
                if path == '/api/credits.csv':
                    accounts.check_role(user,MANAGE)
                    return Response(store_credit.export(db,user),content_type='text/csv; charset=utf-8',
                        headers=[('Content-Disposition','attachment; filename="rafchu-register-store-credit.csv"')])
                credit = re.fullmatch(r'/api/credits/(VC-[0-9A-F]{16})',path)
                if credit:
                    accounts.check_role(user,MANAGE)
                    return Response(store_credit.get_credit(db,user,credit[1]))
                if re.fullmatch(r'/api/credits/return/[1-9][0-9]{0,17}',path):
                    raise AppError(410, ledger.FINAL_SALE_MESSAGE)
                if path == '/api/inventory/display-rates':
                    if env.get('the_keep.defer_inventory_rates'):
                        env['the_keep.defer_inventory_rates'](True)
                        return Response({})
                    import tcgplayer_benchmark
                    return Response(tcgplayer_benchmark.inventory_display_rates())
                if path in ('/api/inventory/gallery', '/api/inventory/gallery/copies'):
                    with db:
                        db.execute('BEGIN')
                        return Response(stock_register.gallery(db, parse_qs(env.get('QUERY_STRING','')),
                                                              copies=path.endswith('/copies')))
                if path in ('/api/inventory','/api/inventory.csv','/api/inventory/selection'):
                    params = parse_qs(env.get('QUERY_STRING',''))
                    with db:
                        db.execute('BEGIN')
                        if path.endswith('.csv'):
                            accounts.check_role(user,MANAGE)
                            return Response(stock_register.export(db,params),content_type='text/csv; charset=utf-8',
                                headers=[('Content-Disposition','attachment; filename="rafchu-register-stock.csv"')])
                        if path.endswith('/selection'):
                            return Response({'cards':stock_register.pinned(db,params)})
                        return Response(stock_register.page(db,params))
                stock_item = re.fullmatch(r'/api/inventory/(' + ledger.SKU_PATTERN + r')',path)
                if stock_item:
                    with db:
                        db.execute('BEGIN')
                        card=stock_register.scan_record(db,ledger.get_card(db,stock_item[1]))
                        if card['kind']=='sealed' and card['product_sku']:
                            product=products.get(db,card['product_sku'])
                            card['packaging']={field:product[field] for field in ('package_level','contents_sku','contents_quantity')}
                            card['packaging']['lineage']=sealed_packaging.lineage(db,card['id'])
                        if not demo_mode:
                            card['cardmarket_binding']=integrations.cardmarket_seller.binding(db,card['id'])
                        return Response({'card':card})
                if path == '/api/fulfillment/rates':
                    import parcel_rates
                    return Response(parcel_rates.settings(db))
                if path == '/api/fulfillment/postage':
                    import parcel_rates
                    query = bot_api.query_params(env)
                    if (not {'country','weight_g'} <= set(query) or set(query) - {'country','weight_g','domestic_source','domestic_cents'}
                            or not re.fullmatch(r'[1-9][0-9]{0,6}',query['weight_g'])):
                        raise AppError(400,'Supply the destination and the packed weight in grams.')
                    fee = query.get('domestic_cents')
                    if fee is not None and not re.fullmatch(r'[0-9]{1,12}',fee):
                        raise AppError(400,'Enter the actual domestic parcel price in EUR cents.')
                    return Response(parcel_rates.quote(db,query['country'],int(query['weight_g']),
                        domestic_source=query.get('domestic_source'),domestic_cents=int(fee) if fee is not None else None))
                if path in ('/api/fulfillment','/api/fulfillment/detail'):
                    params = parse_qs(env.get('QUERY_STRING',''))
                    method = fulfillment.detail if path.endswith('/detail') else fulfillment.worklist
                    return Response(method(db,params))
                if path == '/api/shifts':
                    query = parse_qs(env.get('QUERY_STRING',''))
                    return Response(shifts.list_shifts(db,user,status=query.get('status',['open'])[0],
                        before=query.get('before',[None])[0], query=query.get('q',[''])[0]))
                shift = re.fullmatch(r'/api/shifts/(SH-[0-9A-F]{16})(\.csv)?',path)
                if shift:
                    if shift[2]:
                        return Response(shifts.export(db,user,shift[1]),content_type='text/csv; charset=utf-8')
                    return Response(shifts.get_shift(db,user,shift[1]))
                if path in ('/api/count-cases','/api/count-cases/detail'):
                    params = parse_qs(env.get('QUERY_STRING',''))
                    read_cases = count_cases.details if path.endswith('/detail') else count_cases.list_cases
                    return Response(read_cases(db,user,params))
                result = re.fullmatch(r'/api/stocktakes/(CT-[0-9A-F]{16})/results',path)
                if result:
                    return Response(stock_register.count_results(db,result[1],parse_qs(env.get('QUERY_STRING',''))))
                label_receipt = re.fullmatch(r'/api/label-print-requests/([1-9][0-9]{0,17})/ready',path)
                if label_receipt:
                    return Response(label_issues.print_ready(db,user,int(label_receipt[1])))
                event = re.fullmatch(r'/api/events/([1-9][0-9]{0,17})',path)
                if event:
                    row = db.execute('SELECT * FROM events WHERE id=?',(int(event[1]),)).fetchone()
                    if not row:
                        raise AppError(404,'Audit event not found.')
                    record = visible_event(user,ledger._event_dict(row))
                    purchase_quote = record['data'].get('buy_in_quote')
                    if record['kind']=='receive' and purchase_quote and 'sample_ref' in purchase_quote:
                        record['purchase_comparison'] = buy_in_quotes.expand_receipt(db,purchase_quote)
                    if record['kind']=='receive' and purchase_quote:
                        offer = buy_in_deals.receipt_offer(db,record['data'])
                        if offer:
                            record['purchase_offer'] = offer
                    return Response(record)
                late = re.fullmatch(r'/api/stocktakes/(CT-[0-9A-F]{16})/late-scans',path)
                if late:
                    query=parse_qs(env.get('QUERY_STRING',''))
                    return Response(count_scans.late_history(db,late[1],query.get('before',[None])[0]))
                count = re.fullmatch(r'/api/stocktakes/(CT-[0-9A-F]{16})/scans',path)
                if count:
                    query = parse_qs(env.get('QUERY_STRING',''))
                    return Response(count_scans.progress(db,count[1],query.get('before',[None])[0],
                                                         query.get('after',[None])[0]))
                if path == '/api/products/online-listings':
                    accounts.check_role(user,MANAGE)
                    import web_product_orders
                    return Response(web_product_orders.settings(db,parse_qs(env.get('QUERY_STRING','')).get('sku',[''])[0]))
                if path == '/api/products':
                    params = parse_qs(env.get('QUERY_STRING',''))
                    return Response(products.inventory(db,params.get('q',[''])[0],params.get('low',[''])[0]=='1'))
                market = re.fullmatch(r'/api/products/([A-Z][A-Z0-9._-]{0,47})/market',path)
                if market:
                    accounts.check_role(user,MANAGE)
                    with db:
                        db.execute('BEGIN')
                        return Response(sealed_market.view(db,market[1]))
                product = re.fullmatch(r'/api/products/([A-Z][A-Z0-9._-]{0,47})',path)
                if product:
                    return Response({'product':products.get(db,product[1])})
                if path == '/api/pickups':
                    query = parse_qs(env.get('QUERY_STRING',''))
                    return Response(reservations.list_pickups(db,query=query.get('q',[''])[0],
                        status=query.get('status',['open'])[0],before=query.get('before',[None])[0]))
                pickup = re.fullmatch(r'/api/pickups/(PU-[0-9A-F]{16})',path)
                if pickup:
                    return Response(reservations.get_pickup(db,pickup[1]))
                if path == '/api/receipts':
                    query = parse_qs(env.get('QUERY_STRING',''))
                    return Response(checkout.list_receipts(db,before=query.get('before',[None])[0],
                                                           query=query.get('q',[''])[0]))
                receipt = re.fullmatch(r'/(api/)?receipts/([1-9][0-9]{0,17})',path)
                if receipt:
                    item = checkout.get_receipt(db,int(receipt[2]))
                    if receipt[1]:
                        return Response(item)
                    return Response(checkout.print_html(item,demo_mode), content_type='text/html; charset=utf-8')
                if path == '/api/receiving/lots':
                    query = parse_qs(env.get('QUERY_STRING',''))
                    return Response(receiving.recent(db,q=query.get('q',[''])[0],before=query.get('before',[None])[0]))
                lot = re.fullmatch(r'/api/receiving/lots/(LOT-[0-9A-F]{16})',path)
                if lot:
                    return Response(receiving.details(db,lot[1]))
                if path == '/api/shelf-tags':
                    return shelf_response(shelf_tags.overview(db))
                if path == '/api/state':
                    with db:
                        db.execute('BEGIN')
                        tcggo_connected = not demo_mode and catalog_mapping.paid_configured()
                        params = parse_qs(env.get('QUERY_STRING',''))
                        compact = params.get('compact') == ['1']
                        page = ledger.list_events_page(db,limit=120,compact=compact)
                        stock = {}
                        if params.get('compact') == ['1']:
                            register = stock_register.page(db,params)
                            items = register.pop('cards')
                            register['ids'] = [item['id'] for item in items]
                            cached = {item['id']:item for item in [*items,*stock_register.pinned(db,params)]}
                            stock = dict(stock_summary=stock_register.summary(db),register=register)
                            cards = list(cached.values())
                        else:
                            cards = inventory_artwork.attach(db, ledger.list_cards(db))
                        return Response(dict(user=user,can_review_feedback=feedback.can_review(db,user,self.founders_test,demo_mode),
                            can_manage_founder_tickets=founder_tickets.can_manage(db,user,self.founders_test,demo_mode),
                            cards=cards,**stock,events=[visible_event(user,e) for e in page['events']],events_before=page['next_before'],
                            tills=shifts.workspace(db,user),requests=ledger.list_requests(db),stocktakes=stock_register.counts(db) if compact else ledger.list_stocktakes(db),
                            team=accounts.team(db) if user['role']=='owner' else [], integrations=integrations.status(db,demo=demo_mode,compact=compact),
                            demo=demo_mode,catalog_languages=catalog.languages(),business_timezone=accounting.shop_zone().key,
                            practice_week=self.practice_week if demo_mode else None,
                            catalog_tcggo_configured=tcggo_connected,
                            catalog_tcggo_variants=tcggo_connected and tcggo.variant_access_enabled()))
                if path == '/api/catalog/search':
                    params = parse_qs(env.get('QUERY_STRING',''))
                    return Response(catalog.search(q=params.get('q',[''])[0],language=params.get('language',['English'])[0],
                                                   number=params.get('number',[''])[0],set_name=params.get('set',[''])[0]))
                if path == '/api/events':
                    query = parse_qs(env.get('QUERY_STRING',''))
                    before = query.get('before',[None])[0]
                    if before is not None:
                        if not re.fullmatch(r'[1-9][0-9]{0,17}',before):
                            raise AppError(400,'Use a valid activity cursor.')
                        before = int(before)
                    page = ledger.list_events_page(db,before=before,card_id=query.get('card_id',[None])[0],compact=query.get('compact')==['1'])
                    return Response(dict(events=[visible_event(user,e) for e in page['events']],before=page['next_before']))
                if path == '/labels':
                    query=parse_qs(env.get('QUERY_STRING',''),keep_blank_values=True)
                    with db:
                        db.execute('BEGIN')
                        ids,sheet_page=labels.selection(db,query)
                        cards=[ledger.get_card(db,i) for i in ids]
                        previous_issues=label_issues.prior(db,ids)
                    return Response(labels.sheet(cards,self.origin,demo_mode,actor=user,prior=previous_issues,page=sheet_page),
                                    content_type='text/html; charset=utf-8')
                accounts.check_role(user,MANAGE)
                if path == '/api/accounting/week':
                    import weekly_close
                    day=parse_qs(env.get('QUERY_STRING',''),keep_blank_values=True).get('day',[''])[0]
                    return Response(weekly_close.report(db,day))
                if path == '/api/accounting/finance':
                    query = parse_qs(env.get('QUERY_STRING', ''), keep_blank_values=True)
                    return Response(accounting.finance_report(db, query.get('period', ['day'])[0], query.get('day', [''])[0]))
                if path == '/api/accounting/day':
                    day = parse_qs(env.get('QUERY_STRING',''),keep_blank_values=True).get('day',[''])[0]
                    return Response(accounting.day_report(db,day))
                if path == '/api/accounting.csv':
                    day = parse_qs(env.get('QUERY_STRING',''),keep_blank_values=True).get('day',[None])[0]
                    body = accounting.export(db,day)
                    name = 'rafchu-register-journal' + ('-' + day if day else '') + '.csv'
                    return Response(body,content_type='text/csv; charset=utf-8',headers=[
                        ('Content-Disposition',f'attachment; filename="{name}"')])
                if path == '/api/audit/verify':
                    return Response(ledger.verify_chain(db))
                evidence = re.fullmatch(r'/api/pricing/evidence/((?:cm|cl|cm-list):[a-f0-9]{64})',path)
                if evidence:
                    return Response(integrations.get_evidence(db,evidence[1]))
            raise AppError(404,'Route not found.')

    def ask_instinct(self,db,env,session_token,csrf,payload,auth_db=None):
        key = env.get('HTTP_IDEMPOTENCY_KEY','')
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,160}',key):
            raise AppError(400,'Supply an idempotency key for the research request.')
        client_file = bot_api.config_path(self.db_path)
        with accounts.transaction(db):
            operator,current_csrf = self.operator_session(auth_db if auth_db is not None else db,session_token)
            accounts.check_role(operator,('owner','manager','staff'))
            if operator['must_change_password'] or not hmac.compare_digest(csrf,current_csrf):
                raise AppError(403,'Refresh your session before asking Instinct.')
            research = _research_settings(db,client_file)
            target = payload.get('target_id',research['target_id'])
            if not any(client['id']==target for client in research['clients']):
                raise AppError(409,'Choose an active assistant with the Research purchase quotes permission.')
            request = instinct_research.create(db,operator,payload,key,target,self.origin)
            rid = request['id']
            hook = instinct_delivery.destination(db,request['target_id'],client_file)
            if hook is None or request['status'] in ('completed','expired'):
                return request
            claim = instinct_research.claim_delivery(db,rid)
            if not claim:
                return request
        task = (hook,rid,request['page_url'],request['api_url'])
        if 'the_keep.defer_instinct' in env:
            env['the_keep.defer_instinct']((task,claim,payload))
            return dict(request,delivery='sending')
        result = instinct_delivery.send(*task)
        instinct_research.finish_delivery(db,rid,claim,'delivered' if result['delivered'] else 'failed')
        return instinct_research.get_for_staff(db,operator,rid,self.origin)

    @staticmethod
    def json(raw):
        obj = json.loads(raw)
        if not isinstance(obj,dict):
            raise AppError(400,'Expected a JSON object.')
        return obj

    @staticmethod
    def body(env, limit):
        try:
            size = int(env.get('CONTENT_LENGTH',''))
        except (ValueError,TypeError):
            raise AppError(411,'A content length is required.')
        if not 0 <= size <= limit:
            raise AppError(413,'Request exceeds the size limit.')
        return env['wsgi.input'].read(size)


class ThreadedServer(ThreadingMixIn,WSGIServer):
    daemon_threads = True


class RequestLog(WSGIRequestHandler):
    def log_request(self, code='-', size='-'):
        if isinstance(code, int) and code>=500:
            super().log_request(code,size)


def main():
    parser = argparse.ArgumentParser(description='Run Rafchu Register on loopback.')
    parser.add_argument('--port',type=int,default=8776 if managed_workspace() == 'iida' else 8775)
    parser.add_argument('--db',default=setting('DB',str(ROOT/'data'/'store.sqlite3')))
    parser.add_argument('--no-worker',action='store_true',help='Disable background feed and channel processing')
    parser.add_argument('--open',action='store_true',help='Open the store in your browser after startup')
    args = parser.parse_args()
    if not 1<=args.port<=65535:
        parser.error('Choose a port from 1 to 65535.')
    os.umask(0o077)
    origin = setting('ORIGIN',f'http://127.0.0.1:{args.port}')
    app = Store(args.db,origin)
    with make_server('127.0.0.1',args.port,app,server_class=ThreadedServer,handler_class=RequestLog) as srv:
        worker = None if args.no_worker else integrations.start_worker(str(app.db_path))
        tag_thread = shelf_tag_worker.start_worker(app.db_path, worker[0]) if worker else None
        offer_thread = customer_offer_worker.start(app.db_path,app.origin,worker[0]) if worker else None
        print(f'Rafchu Register is listening on 127.0.0.1:{args.port}. Store address {app.origin}',flush=True)
        if args.open:
            import threading
            import webbrowser
            threading.Thread(target=webbrowser.open,args=(app.origin,),daemon=True).start()
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if worker:
                worker[0].set()
                worker[1].join(timeout=5)
                if tag_thread:
                    tag_thread.join(timeout=65)
                if offer_thread:
                    offer_thread.join(timeout=30)


if __name__ == '__main__':
    main()
