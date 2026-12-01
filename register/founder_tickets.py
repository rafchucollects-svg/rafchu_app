"""Founder commitments shared by Rafchu and Shop team in the private register."""
import json
import re
import unicodedata
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

import accounts
import ledger


FOUNDERS = ('rafchu', 'team')
STATUSES = ('todo', 'in_progress', 'done')
PAGE_SIZE = 40
ID_PATTERN = r'[1-9][0-9]{0,17}'
FIELDS = 'id,title,description,assignees,status,revision,created_at,updated_at'
STALE_DAYS = 7
EDITABLE = ('title', 'description', 'assignees', 'status')
KEY_PATTERN = r'[A-Za-z0-9_.:-]{1,160}'
# Multiword signals distinguish a hiring contract, a distributor agreement and
# a company incorporation without treating every reference to a "shop" alike.
CATEGORY_TERMS = {
    'Events': 'event, events, show, shows, expo, booth, booths, venue, venues, convention, tournament, meetup, fair',
    'Shop setup': ('premises, landlord, landlords, lease, leasing, rent, rental, shelving, shelves, furniture, '
                   'fixtures, fittings, renovation, renovations, equipment, storefront, floorplan, '
                   'retail space, shop space, store space, shop location, store location, commercial space, '
                   'retail unit, retail premises, retail location, shop setup, store setup, '
                   'fit out, floor plan, display case, display cases, display cabinet, display cabinets'),
    'People & staffing': ('staff, staffing, employee, employees, employer, employment, hiring, recruitment, '
                          'candidate, candidates, personnel, shifts, roles, responsibilities, '
                          'responsibility split, split responsibilities, division of duties, divide duties, '
                          'part time, part timer, part timers, full time, employment contract'),
    'Legal & admin': ('legal, insurance, insurer, coverage, incorporation, incorporate, registration, registrations, '
                      'permit, permits, licence, licences, license, licenses, lawyer, solicitor, liability, shareholder, '
                      'company formation, business formation, form company, set up company, articles of association, '
                      'founders agreement, shareholder agreement'),
    'Finance': ('budget, budgets, financial, financials, financing, forecasts, forecast, revenue, margin, margins, '
                'pricing, costs, expenses, profit, loss, accounting, accountant, accountants, invoice, invoices, payout, '
                'payouts, tax, taxes, vat, expense, cashflow, bookkeeping, financial model, financial plan, '
                'profit and loss, p and l, cash flow, break even, debt collection'),
    'Inventory': ('inventory, stock, stocktake, stocktakes, restock, restocking, sku, skus, grading, consignment, '
                  'consignments, binder, binders, sourcing, card collection, personal collection, '
                  'personal collections, collect cards, collecting cards, buy cards, buying cards, source cards, '
                  'sourcing cards, acquire cards, trade ins, singles inventory, sealed product'),
    'Marketing': ('marketing, campaign, campaigns, social, instagram, youtube, tiktok, video, videos, newsletter, '
                  'branding, logo, ads, advertising'),
    'Partnerships': ('partnership, partnerships, partner, partners, sponsor, sponsors, sponsorship, supplier, suppliers, '
                     'vendor, vendors, distribution, distributor, distributors, wholesale, wholesaler, wholesalers, '
                     'outreach, vendor relationship, vendor relationships, distribution agreement'),
    'Product & tech': ('app, website, software, api, feature, dashboard, bug, bugs, integration, integrations, '
                       'release, deploy, deployment'),
    'Operations': ('shipping, shipment, shipments, fulfillment, fulfilment, courier, postage, packaging, '
                   'schedule, logistics, onboarding'),
}
CATEGORY_TERMS = {category: frozenset(terms.split(', ')) for category, terms in CATEGORY_TERMS.items()}


def _category_matches(text):
    words = re.findall(r'[^\W_]+', text.casefold().replace('&', ' and '))
    phrases = {' '.join(words[i:i + size]) for size in (2, 3) for i in range(len(words) - size + 1)}
    matches = {}
    tokens = set(words)
    for category, terms in CATEGORY_TERMS.items():
        matches[category] = len(tokens & terms) + 2 * len(phrases & terms)
    return matches


def category_for(title, description):
    title_matches = _category_matches(title)
    best = max(title_matches.values())
    candidates = [name for name, score in title_matches.items() if score == best]
    if len(candidates) == 1:
        return candidates[0]
    # Use the description when the subject is vague or two subjects tie.
    details = _category_matches(description)
    winner = max(candidates, key=details.get)
    if best or details[winner]:
        return winner
    # The parties or subject usually determine a contract's category.
    if re.search(r'\b(?:contracts?|agreements?)\b', title + ' ' + description, flags=re.IGNORECASE):
        return 'Legal & admin'
    return 'General'


def _stale_cutoff():
    return (datetime.now(timezone.utc) - timedelta(days=STALE_DAYS)).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def init_db(db):
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        db.execute("""CREATE TABLE IF NOT EXISTS founder_tickets(
            id INTEGER PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL, assignees TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('todo','in_progress','done')),
            revision INTEGER NOT NULL CHECK(revision>0), created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            creator_id TEXT NOT NULL, request_key TEXT NOT NULL, original_details TEXT, UNIQUE(creator_id,request_key))""")
        if 'original_details' not in {r['name'] for r in db.execute('PRAGMA table_info(founder_tickets)')}:
            db.execute('ALTER TABLE founder_tickets ADD COLUMN original_details TEXT')
        db.execute('CREATE INDEX IF NOT EXISTS founder_tickets_by_update ON founder_tickets(updated_at,id)')


def can_manage(db, user, founders=False, demo=False):
    return bool(user and user.get('role') in ('owner', 'manager') and not user.get('must_change_password') and not demo)


def require_founder(db, user, founders, demo):
    if not can_manage(db, user, founders, demo):
        raise accounts.AppError(403, 'Sign in as an owner or manager to manage shop tickets.')


def _ticket(row):
    ticket = {key: row[key] for key in FIELDS.split(',')}
    ticket['assignees'] = json.loads(ticket['assignees'])
    ticket['category'] = category_for(ticket['title'], ticket['description'])
    return ticket


def get(db, ticket_id):
    row = db.execute(f'SELECT {FIELDS} FROM founder_tickets WHERE id=?', (ticket_id,)).fetchone()
    if row is None:
        raise accounts.AppError(404, 'Shop ticket not found.')
    return {'ticket': _ticket(row)}


def listing(db, params):
    if set(params) - {'before', 'sort', 'status', 'assignee', 'category', 'stale', 'q'}:
        raise accounts.AppError(400, 'Unknown ticket filter.')
    sort = params.get('sort', 'newest')
    if sort not in ('newest', 'assignee'):
        raise accounts.AppError(400, 'Choose newest or assignee as the ticket sort order.')
    conditions, bindings = [], []
    query = f'SELECT {FIELDS} FROM founder_tickets'
    order = 'id DESC'
    cursor_pattern = ID_PATTERN
    if sort == 'assignee':
        query = f"""SELECT * FROM (SELECT {FIELDS}, CASE
            WHEN json_array_length(assignees) > 1 THEN 'shared'
            ELSE coalesce(json_extract(assignees, '$[0]'), 'unassigned')
            END AS owner_group FROM founder_tickets)"""
        order = 'owner_group, id DESC'
        cursor_pattern = rf'(team|rafchu|shared|unassigned):({ID_PATTERN})'
    if 'before' in params:
        before = params['before']
        cursor = re.fullmatch(cursor_pattern, before) if isinstance(before, str) else None
        if not cursor:
            raise accounts.AppError(400, 'Use the before cursor from the previous ticket page.')
        if sort == 'assignee':
            conditions.append('(owner_group > ? OR (owner_group = ? AND id < ?))')
            bindings.extend((cursor[1], cursor[1], int(cursor[2])))
        else:
            conditions.append('id < ?')
            bindings.append(int(before))
    if 'status' in params:
        if params['status'] == 'open':
            conditions.append("status <> 'done'")
        elif params['status'] in STATUSES:
            conditions.append('status=?')
            bindings.append(params['status'])
        else:
            raise accounts.AppError(400, 'Choose open, todo, in_progress or done.')
    if 'assignee' in params:
        if params['assignee'] not in FOUNDERS:
            raise accounts.AppError(400, 'Choose rafchu or team as assignee.')
        conditions.append('EXISTS (SELECT 1 FROM json_each(assignees) WHERE value=?)')
        bindings.append(params['assignee'])
    if 'stale' in params:
        if params['stale'] not in ('true', 'false'):
            raise accounts.AppError(400, 'Use true or false for the stale ticket filter.')
        stale = "(status <> 'done' AND updated_at<=?)"
        conditions.append(stale if params['stale'] == 'true' else 'NOT ' + stale)
        bindings.append(_stale_cutoff())
    if 'category' in params:
        if params['category'] not in (*CATEGORY_TERMS, 'General'):
            raise accounts.AppError(400, 'Choose a ticket category from the dashboard.')
        db.create_function('keep_ticket_category', 2, category_for, deterministic=True)
        conditions.append('keep_ticket_category(title,description)=?')
        bindings.append(params['category'])
    if 'q' in params:
        term = _text(params['q'], 'search term', 160).casefold()
        db.create_function('keep_ticket_fold', 1, str.casefold, deterministic=True)
        conditions.append("(instr(keep_ticket_fold(title),?)>0 OR instr(keep_ticket_fold(description),?)>0)")
        bindings.extend((term, term))
    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)
    rows = db.execute(query + f' ORDER BY {order} LIMIT ?', (*bindings, PAGE_SIZE + 1)).fetchall()
    next_before = None
    if len(rows) > PAGE_SIZE:
        last = rows[PAGE_SIZE - 1]
        next_before = f"{last['owner_group']}:{last['id']}" if sort == 'assignee' else last['id']
    return {'tickets': [_ticket(row) for row in rows[:PAGE_SIZE]], 'next_before': next_before}


def dashboard(db):
    counts = dict(total=0, open=0, todo=0, in_progress=0, done=0, stale=0)
    stale_tickets, categories = [], {}
    cutoff = _stale_cutoff()
    for row in db.execute(f'SELECT {FIELDS} FROM founder_tickets ORDER BY updated_at, id'):
        counts['total'] += 1
        counts[row['status']] += 1
        category = category_for(row['title'], row['description'])
        categories[category] = categories.get(category, 0) + 1
        if row['status'] != 'done':
            counts['open'] += 1
            if row['updated_at'] <= cutoff:
                counts['stale'] += 1
                if len(stale_tickets) < 5:
                    stale_tickets.append(_ticket(row))
    return {'counts': counts, 'stale_days': STALE_DAYS, 'stale_tickets': stale_tickets,
            'categories': [{'category': name, 'count': categories[name]}
                           for name in sorted(categories, key=lambda name: (-categories[name], name))]}


def _text(value, field, maximum, multiline=False):
    allowed = '\r\n\t' if multiline else ''
    if (not isinstance(value, str) or len(value) > maximum or
            any(unicodedata.category(c) in ('Cc', 'Cs') and c not in allowed for c in value)):
        raise accounts.AppError(400, f'Enter a valid {field} of up to {maximum} characters.')
    return value.strip()


def _validated(fields):
    details = dict(fields)
    if 'title' in details:
        details['title'] = _text(details['title'], 'title', 160)
        if not details['title']:
            raise accounts.AppError(400, 'Enter a ticket title.')
    if 'description' in details:
        details['description'] = _text(details['description'], 'description', 2000, multiline=True)
    if 'assignees' in details:
        selected = details['assignees']
        if (not isinstance(selected, list) or not 1 <= len(selected) <= 2 or
                any(name not in FOUNDERS for name in selected) or len(set(selected)) != len(selected)):
            raise accounts.AppError(400, 'Assign the ticket to rafchu, team, or both.')
        details['assignees'] = [founder for founder in FOUNDERS if founder in selected]
    if 'status' in details and details['status'] not in STATUSES:
        raise accounts.AppError(400, 'Choose todo, in_progress or done.')
    return details


def _check_key(key):
    if not isinstance(key, str) or not re.fullmatch(KEY_PATTERN, key):
        raise accounts.AppError(400, 'Supply a stable Idempotency-Key for this chat action.')


def create(db, actor, payload, key):
    _check_key(key)
    if (not isinstance(payload, dict) or not {'title', 'assignees'} <= payload.keys()
            or set(payload) - {'title', 'description', 'assignees'}):
        raise accounts.AppError(400, 'Supply a ticket title, assignees and optional description.')
    details = _validated({'description': '', **payload})
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        row = db.execute(f'SELECT {FIELDS},original_details FROM founder_tickets WHERE creator_id=? AND request_key=?',
                         (actor['id'], key)).fetchone()
        if row:
            ticket = _ticket(row)
            stored = row['original_details']
            original = json.loads(stored) if stored else {field: ticket[field] for field in details}
            if original != details:
                raise accounts.AppError(409, 'This key already identifies a different shop ticket.')
            return {'ticket': dict(ticket, **original, status='todo', revision=1, updated_at=ticket['created_at'],
                                   category=category_for(original['title'], original['description']))}
        stamp = ledger._now()
        ticket_id = db.execute("""INSERT INTO founder_tickets(title,description,assignees,status,revision,
            created_at,updated_at,creator_id,request_key) VALUES(?,?,?,'todo',1,?,?,?,?)""",
            (details['title'], details['description'], json.dumps(details['assignees']), stamp, stamp,
             actor['id'], key)).lastrowid
        return get(db, ticket_id)


def update(db, actor, ticket_id, payload, key=None):
    if (not isinstance(payload, dict) or type(payload.get('revision')) is not int or
            not 1 <= payload['revision'] <= 2**53-1 or len(payload) < 2 or set(payload) - {*EDITABLE, 'revision'}):
        raise accounts.AppError(400, 'Supply the current revision and at least one editable ticket field.')
    revision = payload['revision']
    changes = _validated({field: payload[field] for field in EDITABLE if field in payload})
    if key is not None:
        _check_key(key)
        digest = ledger._digest(['founder-ticket-update', ticket_id, revision, changes])
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        if key is not None:
            prior = db.execute('SELECT digest,response FROM commands WHERE actor_id=? AND key=?',
                               (actor['id'], key)).fetchone()
            if prior:
                if prior['digest'] != digest:
                    raise accounts.AppError(409, 'This key already identifies a different request.')
                return json.loads(prior['response'])
        result = get(db, ticket_id)
        ticket = result['ticket']
        if ticket['revision'] != revision:
            raise accounts.AppError(409, 'This ticket changed. Read the latest revision before updating it.')
        if any(ticket[field] != value for field, value in changes.items()):
            # Legacy creates have only mutable columns. Freeze their original input
            # on first edit so replaying a chat event always yields its first receipt.
            original = {field: ticket[field] for field in ('title', 'description', 'assignees')}
            edited = {**ticket, **changes}
            db.execute("""UPDATE founder_tickets SET title=?,description=?,assignees=?,status=?,
                original_details=coalesce(original_details,?),updated_at=?,revision=revision+1 WHERE id=?""",
                (edited['title'], edited['description'], json.dumps(edited['assignees']), edited['status'],
                 ledger._json(original), ledger._now(), ticket_id))
            result = get(db, ticket_id)
        if key is not None:
            db.execute('INSERT INTO commands(actor_id,key,digest,response) VALUES(?,?,?,?)',
                       (actor['id'], key, digest, ledger._json(result)))
        return result


def update_status(db, ticket_id, payload):
    if (not isinstance(payload, dict) or set(payload) != {'status', 'revision'} or
            payload['status'] not in STATUSES or type(payload['revision']) is not int or
            not 1 <= payload['revision'] <= 2**53-1):
        raise accounts.AppError(400, 'Choose a ticket status and supply its current revision.')
    with (nullcontext() if db.in_transaction else accounts.transaction(db)):
        ticket = get(db, ticket_id)['ticket']
        revision, status = payload['revision'], payload['status']
        if ticket['status'] == status and ticket['revision'] in (revision, revision + 1):
            return {'ticket': ticket}
        if ticket['revision'] != revision:
            raise accounts.AppError(409, 'This ticket changed. Refresh its status and try again.')
        db.execute('UPDATE founder_tickets SET status=?,revision=revision+1,updated_at=? WHERE id=?',
                   (status, ledger._now(), ticket_id))
        return get(db, ticket_id)
