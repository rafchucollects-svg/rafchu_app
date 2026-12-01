"""Owner-managed assistant credentials and their first confirmed connection to this register."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import secrets

import accounts
import ledger

# A colon is outside the file registry's client ID alphabet. The two actor namespaces are disjoint.
CLIENT_ID = re.compile(r'(?:buyer|assistant):[a-z][a-z0-9-]{0,31}')
PREFIX = 'keep_bi1_'
TOKEN = re.compile(PREFIX + r'[A-Za-z0-9_-]{43}')
SCOPES = ('buyins:read', 'buyins:submit')
CREATE_SCOPE = 'buyins:create'
TICKET_SCOPE = 'tickets:create'
TICKET_PERMISSIONS = {'set_ticket_creation': TICKET_SCOPE, 'set_ticket_read': 'tickets:read',
                      'set_ticket_update': 'tickets:update'}
PERMISSION_ACTIONS = {'set_quote_creation': CREATE_SCOPE, 'set_business_writer': 'business:write', **TICKET_PERMISSIONS}
SCOPE_GROUPS = (('business:write',), ('inventory:read',), ('events:read',), SCOPES,
                (CREATE_SCOPE,), ('pricing:read', 'pricing:submit'), ('inventory:receive',),
                *((scope,) for scope in TICKET_PERMISSIONS.values()))
MAX_IDENTITIES = 64
ISSUES_PER_MINUTE = 12


def init_db(db):
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        db.execute("""CREATE TABLE IF NOT EXISTS buy_in_agent_credentials(
            id TEXT PRIMARY KEY, digest TEXT UNIQUE, revision INTEGER NOT NULL CHECK(revision>0),
            changed_at TEXT NOT NULL, scopes TEXT, verified_at TEXT,
            CHECK(digest IS NULL OR length(digest)=64))""")
        columns = {row[1] for row in db.execute('PRAGMA table_info(buy_in_agent_credentials)')}
        if 'scopes' not in columns:
            db.execute('ALTER TABLE buy_in_agent_credentials ADD COLUMN scopes TEXT')
        if 'verified_at' not in columns:
            db.execute('ALTER TABLE buy_in_agent_credentials ADD COLUMN verified_at TEXT')


def _owner(actor):
    accounts.check_role(actor, ('owner',))
    if actor.get('must_change_password'):
        raise accounts.AppError(403, 'Change your temporary password before managing agent credentials.')


def _personal_scopes(values):
    if not isinstance(values, list) or not values or not all(isinstance(s,str) for s in values):
        raise ValueError('Choose at least one assistant permission.')
    selected = set(values)
    ordered = [s for group in SCOPE_GROUPS if selected.issuperset(group) for s in group]
    if len(selected) != len(values) or set(ordered) != selected:
        raise ValueError('Choose the available permission groups. Pricing and buy-in research each require both scopes.')
    return ordered


def _stored_scopes(row):
    if row['id'].startswith('buyer:'):
        return list(SCOPES)
    try:
        return _personal_scopes(json.loads(row['scopes']))
    except (ValueError, TypeError):
        raise accounts.AppError(503, 'The assistant permission record is unavailable.') from None


def _public(row):
    return {'id': row['id'], 'revision': row['revision'], 'active': bool(row['active']),
            'changed_at': row['changed_at'], 'verified_at': row['verified_at'], 'scopes': _stored_scopes(row)}


_PUBLIC_COLUMNS = 'id,revision,changed_at,verified_at,scopes,digest IS NOT NULL AS active'


def display_name(ident):
    return ident.rsplit(':', 1)[-1].replace('-', ' ').replace('_', ' ').title()


def _research_priority(ident):
    namespace, _, name = ident.rpartition(':')
    if name == 'instinct':
        rank = 0
    elif 'instinct' in re.split('[-_]', name):
        rank = 1
    else:
        rank = 2
    return rank, {'assistant': 0, 'buyer': 1, '': 2}.get(namespace, 2), ident


def research_clients(db, client_file):
    """Return the exact active client IDs authorized to read and submit purchase research."""
    import bot_api
    rows = db.execute("SELECT id,scopes FROM buy_in_agent_credentials WHERE digest IS NOT NULL")
    required = set(SCOPES)
    clients = {row['id'] for row in rows if required.issubset(_stored_scopes(row))}
    try:
        clients.update(c['id'] for c in bot_api.load_clients(client_file) if required.issubset(c['scopes']))
    except (ValueError,OSError):
        pass  # Managed credentials still operate if the separate file registry is unavailable.
    return sorted(clients, key=_research_priority)


def research_names(db, client_file):
    return sorted({display_name(ident) for ident in research_clients(db, client_file)})


def listing(db, owner):
    _owner(owner)
    rows = db.execute(f'SELECT {_PUBLIC_COLUMNS} FROM buy_in_agent_credentials ORDER BY id')
    return {'agents': [_public(row) for row in rows]}


def _set_permission(db, owner, row, action, enabled):
    if not row['active']:
        raise accounts.AppError(409, 'Restore this connection before changing its permissions.')
    scopes = _stored_scopes(row)
    scope = PERMISSION_ACTIONS[action]
    if (scope in scopes) == enabled:
        return {'agent': _public(row)}
    if enabled:
        scopes.append(scope)
    else:
        scopes.remove(scope)
        if not scopes:
            raise accounts.AppError(409, 'Revoke this connection to remove its only permission.')
    stamp = ledger._now()
    db.execute("""UPDATE buy_in_agent_credentials SET scopes=?,revision=revision+1,changed_at=?
                  WHERE id=?""", (json.dumps(_personal_scopes(scopes)), stamp, row['id']))
    updated = db.execute(f'SELECT {_PUBLIC_COLUMNS} FROM buy_in_agent_credentials WHERE id=?',
                         (row['id'],)).fetchone()
    result = _public(updated)
    ledger.append_admin_event(db, owner, 'assistant.' + action, result, at=stamp)
    return {'agent': result}


def change(db, owner, payload, *, can_manage_tickets=False):
    _owner(owner)
    if not isinstance(payload, dict):
        raise accounts.AppError(400, 'Send an assistant credential action.')
    action = payload.get('action')
    if not isinstance(action, str) or action not in ('issue', 'rotate', 'revoke', *PERMISSION_ACTIONS):
        raise accounts.AppError(400, 'Choose a supported credential action.')
    issuing = action == 'issue'
    ident = payload.get('id')
    if not isinstance(ident, str) or not CLIENT_ID.fullmatch(ident):
        raise accounts.AppError(400, 'Use assistant: or buyer: followed by up to 32 lowercase letters, digits or hyphens, starting with a letter.')
    personal = ident.startswith('assistant:')
    wanted = {'id', 'action'}
    if issuing and personal:
        wanted.add('scopes')
    if not issuing:
        wanted.add('revision')
    if action in PERMISSION_ACTIONS:
        if not personal or type(payload.get('enabled')) is not bool:
            raise accounts.AppError(400, 'Choose whether to enable this permission for a personal assistant.')
        wanted.add('enabled')
    if set(payload) != wanted:
        raise accounts.AppError(400, 'Check the fields for this credential action.')
    scopes = None
    if issuing and personal:
        try:
            scopes = json.dumps(_personal_scopes(payload['scopes']))
        except ValueError as exc:
            raise accounts.AppError(400, str(exc)) from None
    if (action == 'set_business_writer' or (issuing and personal and 'business:write' in payload['scopes'])) and ident != 'assistant:instinct':
        raise accounts.AppError(403, 'Only the named Instinct credential can hold the full business writer permission.')
    if not issuing and (type(payload['revision']) is not int or not 0 < payload['revision'] <= 2**53-1):
        raise accounts.AppError(400, 'Supply the current agent revision.')
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        row = db.execute(f'SELECT {_PUBLIC_COLUMNS} FROM buy_in_agent_credentials WHERE id=?', (ident,)).fetchone()
        if issuing and row:
            raise accounts.AppError(409, 'This named agent already exists. Reopen it to issue a replacement.')
        if not issuing and (not row or row['revision'] != payload['revision']):
            raise accounts.AppError(409, 'This credential changed. Reopen the agent list and review its current status.')
        ticket_scopes = set(TICKET_PERMISSIONS.values())
        if not can_manage_tickets and (action in TICKET_PERMISSIONS
                or (issuing and ticket_scopes.intersection(payload.get('scopes', [])))
                or (row and ticket_scopes.intersection(_stored_scopes(row)))):
            raise accounts.AppError(403, 'A founder must manage connections with shop ticket access.')
        if action in PERMISSION_ACTIONS:
            return _set_permission(db, owner, row, action, payload['enabled'])
        if action == 'revoke' and not row['active']:
            raise accounts.AppError(409, 'This agent is already revoked.')
        token = digest = None
        now = datetime.now(timezone.utc)
        stamp = now.isoformat(timespec='microseconds').replace('+00:00','Z')
        if action != 'revoke':
            since = (now - timedelta(minutes=1)).isoformat(timespec='microseconds').replace('+00:00','Z')
            issued = db.execute("""SELECT count(*) FROM events WHERE created_at>=?
                                   AND kind IN ('buyin_agent.issue','buyin_agent.rotate',
                                   'assistant.issue','assistant.rotate')""", (since,)).fetchone()[0]
            if issued >= ISSUES_PER_MINUTE:
                raise accounts.AppError(429, 'The register has issued twelve agent tokens this minute. Try again shortly.')
            if issuing and db.execute('SELECT count(*) FROM buy_in_agent_credentials').fetchone()[0] >= MAX_IDENTITIES:
                raise accounts.AppError(409, 'The register has reached its named assistant limit.')
            token = PREFIX + secrets.token_urlsafe(32)
            digest = hashlib.sha256(token.encode('ascii')).hexdigest()
        revision = 1 if issuing else row['revision'] + 1
        db.execute("""INSERT INTO buy_in_agent_credentials(id,digest,revision,changed_at,scopes) VALUES(?,?,?,?,?)
                      ON CONFLICT(id) DO UPDATE SET digest=excluded.digest,revision=excluded.revision,
                      changed_at=excluded.changed_at,verified_at=NULL""", (ident, digest, revision, stamp, scopes))
        row = db.execute(f'SELECT {_PUBLIC_COLUMNS} FROM buy_in_agent_credentials WHERE id=?', (ident,)).fetchone()
        result = _public(row)
        ledger.append_admin_event(db, owner, ('assistant.' if personal else 'buyin_agent.')+action, result, at=stamp)
    return {'agent': result, **({'token': token} if token else {})}


def is_managed(authorization):
    if not isinstance(authorization, str) or len(authorization) > 180:
        return False
    scheme, _, token = authorization.partition(' ')
    # Normal tokens issued by the older CLI have exactly 48 characters and might randomly start
    # with the same characters. Leave those requests with the original file registry.
    return scheme.lower() == 'bearer' and token.startswith(PREFIX) and len(token) != 48


def authenticate(db, authorization, *, verify_connection=False):
    if not is_managed(authorization):
        return None
    _, _, token = authorization.partition(' ')
    if TOKEN.fullmatch(token):
        digest = hashlib.sha256(token.encode('ascii')).hexdigest()
        row = db.execute('SELECT id,scopes,revision,verified_at FROM buy_in_agent_credentials WHERE digest=?',
                         (digest,)).fetchone()
        if row:
            scopes = _stored_scopes(row)
            if verify_connection and row['verified_at'] is None:
                # Competing first requests can only set this timestamp once. A rotation or revocation
                # between the read and the write must never verify the next credential.
                with (nullcontext() if db.in_transaction else accounts.transaction(db)):
                    current = db.execute('SELECT id,scopes FROM buy_in_agent_credentials WHERE digest=?',
                                         (digest,)).fetchone()
                    if current is None:
                        raise accounts.AppError(401, 'A valid agent bearer token is required.')
                    scopes = _stored_scopes(current)
                    db.execute("""UPDATE buy_in_agent_credentials SET verified_at=?
                                  WHERE digest=? AND verified_at IS NULL""", (ledger._now(), digest))
            return {'id': row['id'], 'scopes': scopes}
    raise accounts.AppError(401, 'A valid agent bearer token is required.')
