"""Private register feedback, founder review decisions and leased maintenance work."""
import hashlib
import hmac
import json
import re
import secrets
import time
import unicodedata

import accounts
import ledger

STATUSES = ('new', 'review', 'approved', 'working', 'deployed', 'dismissed')
PUBLIC_FIELDS = ('id', 'page', 'message', 'category', 'source', 'reporter', 'status', 'revision',
                 'note', 'approval_note', 'release', 'created_at', 'updated_at')
LEASE_SECONDS = 45 * 60
PAGE_SIZE = 40

def init_db(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS feedback_reports(
            id INTEGER PRIMARY KEY, page TEXT NOT NULL, message TEXT NOT NULL, category TEXT NOT NULL,
            source TEXT NOT NULL, reporter TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT '', approval_note TEXT NOT NULL DEFAULT '', release TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            worker TEXT, lease TEXT, expires INTEGER);
        CREATE INDEX IF NOT EXISTS feedback_by_status ON feedback_reports(status,id);
        CREATE TABLE IF NOT EXISTS feedback_history(
            report_id INTEGER NOT NULL REFERENCES feedback_reports(id), revision INTEGER NOT NULL,
            actor_id TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, status TEXT NOT NULL,
            note TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(report_id,revision));
        CREATE TABLE IF NOT EXISTS feedback_commands(
            actor TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL, result TEXT NOT NULL,
            PRIMARY KEY(actor,key));
        CREATE TABLE IF NOT EXISTS feedback_limits(bucket TEXT PRIMARY KEY, since INTEGER NOT NULL, count INTEGER NOT NULL);
    """)


def can_review(db, user, founders=False, demo=False):
    return bool(user and user.get('role') == 'owner' and not user.get('must_change_password') and not demo)


def require_reviewer(db, user, founders, demo):
    if not can_review(db, user, founders, demo):
        raise accounts.AppError(403, 'Only feedback admins can review this queue.')


def _text(value, label, limit, *, multiline=False):
    if not isinstance(value, str) or len(value) > limit:
        raise accounts.AppError(400, f'Enter {label} using up to {limit} characters.')
    value = value.strip()
    allowed_controls = '\n\r\t' if multiline else ''
    if not value or any(unicodedata.category(c) in ('Cc','Cs') and c not in allowed_controls for c in value):
        raise accounts.AppError(400, f'Enter {label} using up to {limit} characters.')
    return value


def _request(db, actor, key, operation, payload):
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,160}', key):
        raise accounts.AppError(400, 'Send a unique Idempotency-Key for this feedback action.')
    fingerprint = hashlib.sha256(json.dumps([operation, payload], sort_keys=True,
                                             separators=(',', ':')).encode()).hexdigest()
    row = db.execute('SELECT fingerprint,result FROM feedback_commands WHERE actor=? AND key=?', (actor,key)).fetchone()
    if row and row['fingerprint'] != fingerprint:
        raise accounts.AppError(409, 'This request key already identifies a different feedback action.')
    return fingerprint, json.loads(row['result']) if row else None


def _remember(db, actor, key, fingerprint, result):
    db.execute('INSERT INTO feedback_commands VALUES(?,?,?,?)', (actor,key,fingerprint,json.dumps(result)))
    return result


def _public(row):
    return {field: row[field] for field in PUBLIC_FIELDS}


def _row(db, number):
    row = db.execute('SELECT * FROM feedback_reports WHERE id=?', (number,)).fetchone()
    if row is None:
        raise accounts.AppError(404, 'Feedback report not found.')
    return row


def _record(db, row, actor_id, name, action, note):
    db.execute('INSERT INTO feedback_history VALUES(?,?,?,?,?,?,?,?)',
               (row['id'],row['revision'],actor_id,name,action,row['status'],note,row['updated_at']))


def _throttle(db, buckets, now):
    db.execute('DELETE FROM feedback_limits WHERE since<=?', (now - 3600,))
    for bucket, maximum in buckets:
        db.execute("""INSERT INTO feedback_limits VALUES(?,?,1) ON CONFLICT(bucket)
                      DO UPDATE SET count=count+1""", (bucket,now))
        if db.execute('SELECT count FROM feedback_limits WHERE bucket=?', (bucket,)).fetchone()[0] > maximum:
            raise accounts.AppError(429, 'Too many feedback reports this hour. Please try again later.')


def submit(db, user, source, peer, payload, key):
    if set(payload) != {'category', 'page', 'message'} or payload.get('category') not in ('bug', 'idea', 'other'):
        raise accounts.AppError(400, 'Supply the feedback category, page and message.')
    page = _text(payload['page'], 'a page name', 160)
    message = _text(payload['message'], 'feedback', 3000, multiline=True)
    category = payload['category']
    if source == 'store':
        actor, reporter = user['id'], user['name']
        buckets = [('user:' + actor, 60)]
    else:
        actor = source + ':' + hashlib.sha256(peer.encode()).hexdigest()
        reporter = 'Demo user' if source == 'demo' else 'Signed-out visitor'
        buckets = [(actor, 8), ('public-submissions', 50)]
    fingerprint, replay = _request(db, actor, key, 'submit', payload)
    if replay is not None:
        return replay
    _throttle(db, buckets, int(time.time()))
    stamp = ledger._now()
    status = 'new' if category == 'bug' else 'review'
    note = '' if category == 'bug' else 'Review the proposed change before development.'
    number = db.execute("""INSERT INTO feedback_reports(page,message,category,source,reporter,status,revision,
        note,created_at,updated_at) VALUES(?,?,?,?,?,?,1,?,?,?)""",
        (page,message,category,source,reporter,status,note,stamp,stamp)).lastrowid
    _record(db, _row(db, number), actor if source == 'store' else source, reporter, 'submitted', note)
    return _remember(db, actor, key, fingerprint, dict(id=number, status=status))


def listing(db, params):
    status = params.get('status', 'all')
    before = params.get('before')
    if (set(params) - {'status','before'} or status not in (*STATUSES, 'all')
            or (before is not None and not re.fullmatch(r'[1-9][0-9]{0,17}', before))):
        raise accounts.AppError(400, 'Choose a feedback status and a valid page cursor.')
    rows = db.execute("""SELECT * FROM feedback_reports WHERE id<? AND (?='all' OR status=?)
                         ORDER BY id DESC LIMIT ?""",
                      (int(before) if before else 2**63-1, status, status, PAGE_SIZE+1)).fetchall()
    return dict(items=[_public(row) for row in rows[:PAGE_SIZE]],
                next_before=rows[PAGE_SIZE-1]['id'] if len(rows)>PAGE_SIZE else None)


def review(db, user, number, payload):
    if (set(payload) != {'action','note','revision'} or payload.get('action') not in ('approve','dismiss','comment')
            or type(payload.get('revision')) is not int or not 0 < payload['revision'] < 2**53):
        raise accounts.AppError(400, 'Choose a decision, include the current revision and explain the decision.')
    note = _text(payload['note'], 'a review note', 1600, multiline=True)
    status = {'approve':'approved', 'dismiss':'dismissed', 'comment':'review'}[payload['action']]
    row = _row(db, number)
    if row['status'] != 'review' or row['revision'] != payload['revision']:
        # A response lost after commit may be retried even if a worker has since claimed the approval.
        decision = db.execute("""SELECT 1 FROM feedback_history WHERE report_id=? AND revision=?
            AND actor_id=? AND action=? AND note=?""", (number,payload['revision']+1,user['id'],payload['action'],note)).fetchone()
        if decision:
            return _public(row)
        raise accounts.AppError(409, 'This report changed. Refresh the queue before deciding.')
    db.execute("""UPDATE feedback_reports SET status=?,revision=revision+1,note=?,approval_note=?,updated_at=?
                  WHERE id=?""", (status,note,note if status=='approved' else row['approval_note'],ledger._now(),number))
    row = _row(db, number)
    _record(db, row, user['id'], user['name'], payload['action'], note)
    return _public(row)


def ready(db, params):
    """Replay existing eligible events when enabling push or restoring a queue."""
    after = params.get('after','0')
    if set(params) - {'after'} or not re.fullmatch(r'0|[1-9][0-9]{0,17}', after):
        raise accounts.AppError(400, 'Supply a valid after cursor.')
    rows = db.execute("""SELECT r.id,max(h.revision) AS revision FROM feedback_reports r
        JOIN feedback_history h ON h.report_id=r.id AND h.status IN ('new','approved')
        WHERE r.id>? AND r.status IN ('new','approved','working')
        GROUP BY r.id ORDER BY r.id LIMIT ?""", (int(after),PAGE_SIZE+1)).fetchall()
    return dict(items=[dict(row) for row in rows[:PAGE_SIZE]],
                next_after=rows[PAGE_SIZE-1]['id'] if len(rows)>PAGE_SIZE else None)


def _target(db, actor, payload, replay, now):
    """A delivery belongs to one submitted or approved revision across claims and renewals."""
    row = db.execute('SELECT * FROM feedback_reports WHERE id=?', (payload['id'],)).fetchone()
    if not row or row['revision'] < payload['revision']:
        # Task creation precedes storage publication. Never acknowledge an early delivery.
        raise accounts.AppError(503, 'The feedback event is not visible yet.')
    eligible = db.execute("""SELECT max(revision) FROM feedback_history WHERE report_id=?
        AND status IN ('new','approved')""", (row['id'],)).fetchone()[0]
    if eligible != payload['revision'] or row['status'] not in ('new','approved','working'):
        return None, {'item':None, 'disposition':'obsolete'}
    if row['status'] == 'working' and row['expires'] > now:
        if replay and row['worker'] == actor and row['lease'] == replay['lease']:
            return None, dict(item=_public(row),lease=row['lease'],expires_at=row['expires'])
        raise accounts.AppError(503, 'A worker holds this feedback lease. Retry later.')
    return row, None


def claim(db, actor, payload, key):
    if payload and (set(payload) != {'id','revision'} or
                    any(type(n) is not int or not 0 < n < 2**53 for n in payload.values())):
        raise accounts.AppError(400, 'Supply the report ID and eligible revision, or an empty object.')
    with accounts.transaction(db):
        fingerprint, replay = _request(db, actor, key, 'claim', payload)
        now = int(time.time())
        if payload:
            row, result = _target(db, actor, payload, replay, now)
            if result is not None:
                return result
            if replay:
                # This event's previous lease expired. Replace the receipt atomically.
                db.execute('DELETE FROM feedback_commands WHERE actor=? AND key=?', (actor,key))
        else:
            if replay is not None:
                return replay
            row = db.execute("""SELECT * FROM feedback_reports WHERE status IN ('new','approved')
                                OR (status='working' AND expires<=?) ORDER BY id LIMIT 1""", (now,)).fetchone()
            if not row:
                # An idle monitor never creates a write or a new founders register object generation.
                return {'item': None}
        lease = secrets.token_urlsafe(32)
        expires = now + LEASE_SECONDS
        db.execute("""UPDATE feedback_reports SET status='working',revision=revision+1,updated_at=?,
                      worker=?,lease=?,expires=? WHERE id=?""", (ledger._now(),actor,lease,expires,row['id']))
        claimed = _row(db, row['id'])
        action = 'reclaimed' if row['status'] == 'working' else 'claimed'
        _record(db, claimed, actor, actor, action, '')
        return _remember(db, actor, key, fingerprint, dict(item=_public(claimed),lease=lease,expires_at=expires))


def update(db, actor, payload, key):
    action = payload.get('action')
    if (action not in ('renew', 'review', 'deployed') or type(payload.get('id')) is not int or
            not 0 < payload['id'] < 2**63 or not isinstance(payload.get('lease'), str) or
            not re.fullmatch(r'[A-Za-z0-9_-]{43}', payload['lease'])):
        raise accounts.AppError(400, 'Supply a report ID, current lease and supported worker action.')
    fields = {'id','lease','action','note'}
    if action == 'deployed':
        fields.add('release')
    if set(payload) != fields and not (action == 'renew' and set(payload) == fields - {'note'}):
        raise accounts.AppError(400, 'Supply the fields for this worker action.')
    note = _text(payload['note'], 'a processing note', 1600, multiline=True) if payload.get('note') or action != 'renew' else ''
    release = _text(payload['release'], 'a verified release identifier', 240) if action == 'deployed' else ''
    with accounts.transaction(db):
        fingerprint, replay = _request(db, actor, key, 'update', payload)
        if replay is not None:
            return replay
        row = _row(db, payload['id'])
        now = int(time.time())
        if (row['status'] != 'working' or row['worker'] != actor or row['expires'] <= now or
                not hmac.compare_digest(row['lease'], payload['lease'])):
            raise accounts.AppError(409, 'This lease has ended or belongs to another worker.')
        stamp = ledger._now()
        if action == 'renew':
            db.execute("""UPDATE feedback_reports SET expires=?,revision=revision+1,note=?,updated_at=?
                          WHERE id=?""", (now+LEASE_SECONDS,note or row['note'],stamp,row['id']))
        else:
            db.execute("""UPDATE feedback_reports SET status=?,note=?,release=?,revision=revision+1,updated_at=?,
                          worker=NULL,lease=NULL,expires=NULL WHERE id=?""", (action,note,release,stamp,row['id']))
        row = _row(db, row['id'])
        _record(db, row, actor, actor, action, note)
        result = dict(item=_public(row))
        if action == 'renew':
            result['expires_at'] = row['expires']
        return _remember(db, actor, key, fingerprint, result)
