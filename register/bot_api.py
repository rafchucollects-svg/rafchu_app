"""Scoped credentials and HTTP entry points for store automation clients."""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
from contextlib import closing, nullcontext
from pathlib import Path
from urllib.parse import parse_qs

from accounts import AppError, transaction
from brand_settings import env as setting
import ledger

ROOT = Path(__file__).resolve().parent
PREFIX = '/api/v1'
CLIENT_ID = re.compile(r'[a-z][a-z0-9_-]{0,47}')
TOKEN = re.compile(r'[A-Za-z0-9_-]{32,160}')
BUSINESS_SCOPE = 'business:write'
SCOPES = (BUSINESS_SCOPE, 'pricing:read', 'pricing:submit', 'inventory:read', 'events:read', 'inventory:receive',
          'buyins:read', 'buyins:submit', 'buyins:create', 'feedback:work',
          'tickets:create', 'tickets:read', 'tickets:update')
ROUTES = (
    ('GET', '/capabilities', None),
    ('GET', '/business/actions', BUSINESS_SCOPE),
    ('POST', '/business/actions', BUSINESS_SCOPE),
    ('GET', '/pricing/targets', 'pricing:read'),
    ('POST', '/pricing/observations', 'pricing:submit'),
    ('GET', '/buy-ins/pending', 'buyins:read'),
    ('GET', '/buy-ins/printings', 'buyins:create'),
    ('POST', '/buy-ins/quotes', 'buyins:create'),
    ('POST', '/buy-ins/quote-totals', 'buyins:create'),
    ('GET', '/buy-ins/quotes/{quote_id}', 'buyins:create'),
    ('GET', '/buy-ins/requests/{request_id}', 'buyins:read'),
    ('POST', '/buy-ins/observations', 'buyins:submit'),
    ('POST', '/founder-tickets', 'tickets:create'),
    ('GET', '/founder-tickets', 'tickets:read'),
    ('GET', '/founder-tickets/{id}', 'tickets:read'),
    ('PATCH', '/founder-tickets/{id}', 'tickets:update'),
    ('GET', '/feedback/ready', 'feedback:work'),
    ('POST', '/feedback/claim', 'feedback:work'),
    ('POST', '/feedback/update', 'feedback:work'),
    ('GET', '/inventory', 'inventory:read'),
    ('GET', '/inventory/{card_id}', 'inventory:read'),
    ('GET', '/changes', 'events:read'),
    ('POST', '/receipts', 'inventory:receive'),
)
MAX_CLIENTS = 256
MAX_CONFIG_BYTES = 256 * 1024


def config_path(db_path):
    configured = setting('AGENT_CLIENTS_FILE')
    return Path(configured) if configured else Path(db_path).with_suffix('.agent-clients.json')


def private_path(path):
    resolved = path.resolve()
    if resolved == ROOT / 'static' or ROOT / 'static' in resolved.parents:
        raise ValueError('Choose a private path outside the served static directory.')


def load_clients(path):
    private_path(path)
    try:
        with path.open('rb') as stream:
            raw = stream.read(MAX_CONFIG_BYTES + 1)
    except FileNotFoundError:
        return []
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError('The agent client configuration is too large.')
    data = json.loads(raw)
    entries = data.get('clients') if isinstance(data,dict) else None
    if not isinstance(entries,list) or len(entries) > MAX_CLIENTS:
        raise ValueError('Invalid agent client configuration.')
    ids = set()
    hashes = set()
    for client in entries:
        if not isinstance(client,dict) or set(client) != {'id','token_sha256','scopes'}:
            raise ValueError('Each agent client needs an ID, token hash and scopes.')
        cid, digest, scopes = client['id'], client['token_sha256'], client['scopes']
        if (not isinstance(cid,str) or not CLIENT_ID.fullmatch(cid) or cid in ids
                or not isinstance(digest,str) or not re.fullmatch(r'[0-9a-f]{64}',digest) or digest in hashes
                or not isinstance(scopes,list) or not scopes or any(s not in SCOPES for s in scopes)
                or len(set(scopes)) != len(scopes) or (BUSINESS_SCOPE in scopes and cid != 'instinct')):
            raise ValueError('Invalid or duplicate agent identity, token hash or scope.')
        ids.add(cid)
        hashes.add(digest)
    return entries


def authenticate(path, authorization):
    scheme, _, token = authorization.partition(' ')
    if scheme.lower() != 'bearer' or not TOKEN.fullmatch(token):
        raise AppError(401, 'A valid agent bearer token is required.')
    digest = hashlib.sha256(token.encode('ascii')).hexdigest()
    feedback_digest = setting('FEEDBACK_TOKEN_SHA256','')
    if re.fullmatch(r'[a-f0-9]{64}',feedback_digest) and hmac.compare_digest(digest,feedback_digest):
        # A separate namespace prevents a file-configured identity from taking this worker's leases.
        return {'id':'feedback:monitor','scopes':['feedback:work']}
    try:
        entries = load_clients(path)
    except (ValueError,OSError):
        raise AppError(503, 'Agent credentials are unavailable on the register.') from None
    for client in entries:
        if hmac.compare_digest(client['token_sha256'],digest):
            return client
    raise AppError(401, 'A valid agent bearer token is required.')


def query_params(env):
    query = env.get('QUERY_STRING','')
    if not query:
        return {}
    if len(query) > 4096:
        raise AppError(400, 'The agent query is too long.')
    try:
        pairs = parse_qs(query,keep_blank_values=True,strict_parsing=True,max_num_fields=20,
                         errors='strict')
    except (ValueError,UnicodeError):
        raise AppError(400, 'Invalid agent query parameters.') from None
    if any(len(values) != 1 for values in pairs.values()):
        raise AppError(400, 'Send each query parameter once.')
    return {k:values[0] for k,values in pairs.items()}


def pricing_targets(db, params):
    if set(params) - {'limit','after'}:
        raise AppError(400, 'Use after and limit to page through the pricing targets.')
    raw_limit = params.get('limit','50')
    if not re.fullmatch(r'[1-9][0-9]{0,2}',raw_limit) or int(raw_limit) > 100:
        raise AppError(400, 'Choose a limit from 1 through 100.')
    after = params.get('after','')
    if after and not re.fullmatch(ledger.SKU_PATTERN,after):
        raise AppError(400, 'Use the next_after cursor from the previous page.')
    limit = int(raw_limit)
    rows = db.execute("""SELECT c.id card_id,c.name,c.set_name,c.number,c.language,c.condition,c.finish,
        c.catalog_variant variant,c.cardmarket_id,rule.id pricing_rule_revision,
        COALESCE((SELECT MAX(e.id) FROM events e WHERE e.card_id=c.id
            AND e.kind IN ('map_price_source','link_catalog','accept_catalog_mapping','service.returned','grading.corrected')),0) mapping_revision
        FROM cards c JOIN events rule ON rule.id=(SELECT MAX(r.id) FROM events r
            WHERE r.kind='pricing.rule' AND json_extract(r.data,'$.unit_id')=c.id)
        WHERE c.id>? AND c.kind='raw' AND c.status='in_stock'
        AND c.cardmarket_id<>'' AND c.cardmarket_id NOT GLOB '*[^0-9]*'
        AND substr(c.cardmarket_id,1,1) BETWEEN '1' AND '9' AND length(c.cardmarket_id)<=12
        AND trim(c.condition)<>'' AND trim(c.language)<>'' AND trim(c.finish)<>''
        AND json_extract(rule.data,'$.mode')='follow'
        AND json_extract(rule.data,'$.market_source')='cardmarket_listings'
        ORDER BY c.id LIMIT ?""",(after,limit+1)).fetchall()
    return dict(items=[dict(row, product_url='https://www.cardmarket.com/en/Pokemon/Products?idProduct='+row['cardmarket_id'])
                       for row in rows[:limit]],
                next_after=rows[limit-1]['card_id'] if len(rows)>limit else None)


def dispatch(store, env, path, method):
    """Serve these routes from the configured register with machine auth independent of browser cookies."""
    import buy_in_agents
    import founder_tickets
    import instinct_research
    authorization = env.get('HTTP_AUTHORIZATION','')
    managed = buy_in_agents.is_managed(authorization)
    relative = path[len(PREFIX):]
    if managed:
        with closing(ledger.connect(str(store.db_path))) as db:
            handshake = relative == '/capabilities' and method == 'GET' and not env.get('QUERY_STRING')
            client = buy_in_agents.authenticate(db,authorization,verify_connection=handshake)
    else:
        client = authenticate(config_path(store.db_path),authorization)
    template = '/inventory/{card_id}' if re.fullmatch('/inventory/'+ledger.SKU_PATTERN,relative) else relative
    research = re.fullmatch(r'/buy-ins/requests/(' + instinct_research.REQUEST_PATTERN + ')',relative)
    if research:
        template = '/buy-ins/requests/{request_id}'
    quote = re.fullmatch(r'/buy-ins/quotes/(' + instinct_research.QUOTE_ID.pattern + ')',relative)
    if quote:
        template = '/buy-ins/quotes/{quote_id}'
    ticket = re.fullmatch(r'/founder-tickets/(' + founder_tickets.ID_PATTERN + ')',relative)
    if ticket:
        template = '/founder-tickets/{id}'
    matches = {m:scope for m,p,scope in ROUTES if p == template}
    if not matches or '{' in relative:
        raise AppError(404, 'Agent route not found.')
    if method not in matches:
        raise AppError(405, 'Use ' + ' or '.join(matches) + ' for this agent route.')
    scope = matches[method]
    if scope and scope not in client['scopes']:
        raise AppError(403, 'This agent requires the '+scope+' scope.')
    params = query_params(env)
    if relative == '/capabilities':
        if params:
            raise AppError(400, 'Capabilities accepts no query parameters.')
        return dict(api_version='1',openapi_url=PREFIX+'/openapi.json',client_id=client['id'],scopes=client['scopes'],
                    capabilities=[dict(method=m,path=PREFIX+p,scope=s) for m,p,s in ROUTES
                                  if s is None or s in client['scopes']])
    actor = dict(id='bot:'+client['id'],name=client['id'],role='system')
    key, payload = None, None
    preview_totals = relative == '/buy-ins/quote-totals'
    writing = method in ('POST', 'PATCH')
    if writing:
        if params:
            raise AppError(400, 'Send the fields in the JSON body without query parameters.')
        if env.get('CONTENT_TYPE','').split(';')[0].strip().lower() != 'application/json':
            raise AppError(415, 'Send a JSON object with Content-Type application/json.')
        if not preview_totals:
            key = env.get('HTTP_IDEMPOTENCY_KEY','')
            if method == 'PATCH' and 'HTTP_IDEMPOTENCY_KEY' not in env:
                key = None
            elif not re.fullmatch(r'[A-Za-z0-9_.:-]{1,160}',key):
                raise AppError(400, 'Send an Idempotency-Key using 1 to 160 letters, digits, hyphens, underscores, periods or colons.')
        payload = store.json(store.body(env,256*1024))
    opening_quote = relative == '/buy-ins/quotes'
    # Opening a quote takes its own write lock after the provider lookup.
    managed_write = managed and writing and not (opening_quote or preview_totals)
    with closing(ledger.connect(str(store.db_path))) as db, (transaction(db) if managed_write else nullcontext()):
        def reauthorize():
            current = (buy_in_agents.authenticate(db,authorization) if managed
                       else authenticate(config_path(store.db_path),authorization))
            if current['id'] != client['id']:
                raise AppError(401,'The agent credential has changed.')
            if scope not in current['scopes']:
                raise AppError(403,'This agent requires the '+scope+' scope.')

        if managed_write:
            reauthorize()
        if relative == '/business/actions':
            if client['id'] not in ('assistant:instinct', 'instinct'):
                raise AppError(403, 'The business writer is reserved for the named Instinct credential.')
            from server import ACTIONS
            if method == 'GET':
                if params:
                    raise AppError(400, 'List the supported business actions without query parameters.')
                return dict(actions=sorted(ACTIONS), actor='Instinct', register='Rafchu Register')
            if set(payload) != {'action','payload'} or not isinstance(payload['action'],str) or payload['action'] not in ACTIONS or not isinstance(payload['payload'],dict):
                raise AppError(400, 'Select a supported business action and supply its regular register payload.')
            # The counter's existing handlers govern stock custody, posting, cash and audit events.
            # The principal is distinguishable from the owning human in every ledger event.
            business_actor = dict(id='bot:'+client['id'], name='Instinct', role='manager')
            with (nullcontext() if db.in_transaction else transaction(db)):
                reauthorize()
                return ledger.run_in_transaction(db,business_actor,payload['action'],payload['payload'],key)
        if relative == '/founder-tickets' or ticket:
            if method == 'GET' and not ticket:
                return founder_tickets.listing(db,params)
            if method == 'GET':
                if params:
                    raise AppError(400, 'Read the ticket without query parameters.')
                result = founder_tickets.get(db,int(ticket[1]))
            elif method == 'PATCH':
                if not managed:
                    reauthorize()
                result = founder_tickets.update(db,actor,int(ticket[1]),payload,key)
            else:
                result = founder_tickets.create(db,actor,payload,key)
            return dict(result, url=f"{store.origin}/?ticket={result['ticket']['id']}#founder-tickets")
        if relative.startswith('/feedback/'):
            import feedback
            if relative == '/feedback/ready':
                return feedback.ready(db, params)
            if relative == '/feedback/claim':
                return feedback.claim(db,actor['id'],payload,key)

            return feedback.update(db,actor['id'],payload,key)
        if relative.startswith('/buy-ins/'):
            import buy_in_quotes
            if preview_totals:
                with db:
                    db.execute('BEGIN')
                    reauthorize()
                    return buy_in_quotes.totals_for_agent(db,actor,payload)
            if relative == '/buy-ins/printings':
                import catalog
                if set(params)-{'q','language','number','set'}:
                    raise AppError(400,'Use q, language, number or set to search printings.')
                return catalog.search(params.get('q',''),params.get('language','English'),
                                      params.get('number',''),params.get('set',''))
            if opening_quote:
                capture = env.get('the_keep.defer_quote')
                return buy_in_quotes.open_for_agent(db,actor,payload,key,reauthorize=reauthorize,
                        defer=(lambda printing:capture((printing,payload))) if capture else None,
                        fetched=env.get('the_keep.quote_result'))
            if quote:
                if params:
                    raise AppError(400,'Read the purchase quote without query parameters.')
                return buy_in_quotes.get_for_agent(db,actor,quote[1])
            if relative == '/buy-ins/pending':
                return instinct_research.pending(db,client['id'],params,store.origin)
            if research:
                if params:
                    raise AppError(400,'Read the research request without query parameters.')
                return instinct_research.get_for_agent(db,client['id'],research[1],store.origin)
            return buy_in_quotes.observe(db,actor,payload,key)
        if relative == '/pricing/targets':
            return pricing_targets(db,params)
        if relative == '/pricing/observations':
            import bot_pricing
            return bot_pricing.submit(db,actor,payload,key)
        import agent_inventory
        return agent_inventory.dispatch(db,actor,path,method,params,payload,key)


def change_credentials(path, client_id, scopes=None, token_file=None, replace=False):
    """Issue/rotate/revoke one client atomically. Raw credentials only go into a new private file."""
    import fcntl
    if not CLIENT_ID.fullmatch(client_id):
        raise ValueError('Use a lowercase client ID of up to 48 characters, starting with a letter.')
    private_path(path)
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    lock = path.with_name(path.name+'.lock')
    if token_file:
        private_path(token_file)
        if token_file.resolve() in {path.resolve(),lock.resolve()}:
            raise ValueError('Use a distinct output file for the raw token.')
    with os.fdopen(os.open(lock,os.O_CREAT|os.O_RDWR,0o600),'a+') as guard:
        fcntl.flock(guard,fcntl.LOCK_EX)
        clients = load_clients(path)
        existing = any(c['id']==client_id for c in clients)
        updated = [c for c in clients if c['id']!=client_id]
        if scopes is None:
            if not existing:
                raise ValueError('That client ID is not configured.')
        else:
            if existing and not replace:
                raise ValueError('That client ID already exists. Use --replace to rotate it.')
            if len(updated)>=MAX_CLIENTS or not scopes or any(s not in SCOPES for s in scopes):
                raise ValueError('Select valid scopes for this client and check the configured client limit.')
            token = 'keep_'+secrets.token_urlsafe(32)
            updated.append(dict(id=client_id,token_sha256=hashlib.sha256(token.encode()).hexdigest(),
                                scopes=sorted(set(scopes))))
        tmp_name = None
        created = False
        try:
            with tempfile.NamedTemporaryFile('w',dir=path.parent,delete=False) as tmp:
                tmp_name = tmp.name
                json.dump({'clients':updated},tmp,indent=2)
                tmp.write('\n')
                tmp.flush()
                os.fsync(tmp.fileno())
            if scopes is not None:
                with os.fdopen(os.open(token_file,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as out:
                    created = True
                    out.write(token+'\n')
                    out.flush()
                    os.fsync(out.fileno())
            os.replace(tmp_name,path)
            tmp_name = None
        except BaseException:
            if created:
                token_file.unlink()
            raise
        finally:
            if tmp_name:
                Path(tmp_name).unlink()


def main():
    parser=argparse.ArgumentParser(description='Manage agent credentials on the store host.')
    sub=parser.add_subparsers(dest='command',required=True)
    for name in ('issue','revoke'):
        cmd=sub.add_parser(name)
        cmd.add_argument('client_id')
        cmd.add_argument('--config',type=Path,default=config_path(setting('DB',str(ROOT/'data/store.sqlite3'))))
        if name=='issue':
            cmd.add_argument('--scope',dest='scopes',action='append',choices=SCOPES,required=True)
            cmd.add_argument('--token-file',type=Path,required=True,help='New private file for the raw bearer token')
            cmd.add_argument('--replace',action='store_true',help='Rotate this client and revoke its previous token')
    args=parser.parse_args()
    try:
        if args.command=='issue':
            change_credentials(args.config,args.client_id,args.scopes,args.token_file,args.replace)
            print('Credential issued for',args.client_id,'in',args.token_file)
        else:
            change_credentials(args.config,args.client_id)
            print('Credential revoked for',args.client_id)
    except (ValueError,OSError) as exc:
        parser.exit(1,str(exc)+'\n')


if __name__=='__main__':
    main()
