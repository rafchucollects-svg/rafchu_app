"""Named store operators, revocable sessions, and sign-in throttling."""
import base64
import hashlib
import hmac
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager

import ledger


class AppError(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def init_db(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS operators(
      id TEXT PRIMARY KEY, name TEXT NOT NULL, login TEXT UNIQUE NOT NULL,
      role TEXT NOT NULL CHECK(role IN ('owner','manager','staff')),
      password TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, must_change INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS sessions(
      token TEXT PRIMARY KEY, operator_id TEXT NOT NULL REFERENCES operators(id),
      csrf TEXT NOT NULL, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS login_limits(
      bucket TEXT PRIMARY KEY, since INTEGER NOT NULL, count INTEGER NOT NULL);
    """)
    if 'must_change' not in {r[1] for r in db.execute("PRAGMA table_info(operators)")}:
        db.execute("ALTER TABLE operators ADD COLUMN must_change INTEGER NOT NULL DEFAULT 0")


def check_role(user, roles):
    if not user:
        raise AppError(401, "Sign in to your store workspace.")
    if user['role'] not in roles:
        raise AppError(403, "Your account does not have permission for this action.")


def valid_name(value):
    if not isinstance(value, str) or not (1 <= len(value.strip()) <= 80) or not value.isprintable():
        raise AppError(400, "Enter a name between 1 and 80 characters.")
    return value.strip()


def password_hash(password):
    if not isinstance(password, str) or not (12 <= len(password) <= 256):
        raise AppError(400, "Use a password between 12 and 256 characters.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600000)
    return '600000.' + base64.b64encode(salt + digest).decode()


def matches(password, encoded):
    rounds, encoded_data = encoded.split('.')
    data = base64.b64decode(encoded_data)
    computed = hashlib.pbkdf2_hmac("sha256", password.encode(), data[:16], int(rounds))
    return hmac.compare_digest(computed, data[16:])


def add(db, name, role, encoded):
    if role not in ('owner', 'manager', 'staff'):
        raise AppError(400, "Choose owner, manager, or staff.")
    name = valid_name(name)
    user = dict(id=uuid.uuid4().hex, name=name, role=role)
    try:
        db.execute("INSERT INTO operators(id,name,login,role,password) VALUES(?,?,?,?,?)",
                   (user['id'], name, name.casefold(), role, encoded))
    except sqlite3.IntegrityError:
        raise AppError(409, "An operator already uses that name.")
    return user


def issue(db, user_id):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
    db.execute("INSERT INTO sessions VALUES(?,?,?,?)",
               (digest(token), user_id, secrets.token_urlsafe(32), now + 12 * 3600))
    return token


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session(db, token):
    row = db.execute("""SELECT o.id,o.name,o.role,o.must_change,s.csrf FROM sessions s
                        JOIN operators o ON o.id=s.operator_id WHERE token=?
                        AND s.expires>? AND o.active=1""", (digest(token), int(time.time()))).fetchone()
    if row:
        user = {k:row[k] for k in ('id','name','role')}
        return dict(user, must_change_password=bool(row['must_change'])), row['csrf']
    return None, None


def create(db, payload, actor=None):
    name = valid_name(payload.get('name'))
    encoded = password_hash(payload.get('password'))
    with transaction(db):
        setup = actor is None
        if setup and db.execute("SELECT 1 FROM operators LIMIT 1").fetchone():
            raise AppError(409, "The workspace already has an owner. Sign in.")
        if not setup:
            check_role(actor, ('owner',))
        user = add(db, name, 'owner' if setup else payload.get('role'), encoded)
        if not setup:
            db.execute('UPDATE operators SET must_change=1 WHERE id=?',(user['id'],))
        ledger.append_admin_event(db, actor or user, 'team.create', user)
        return user, issue(db, user['id']) if setup else None


DUMMY = '600000.' + base64.b64encode(bytes(48)).decode()


def login(db, payload, peer):
    name = valid_name(payload.get('name')).casefold()
    password = payload.get('password')
    if not isinstance(password, str) or len(password) > 256:
        raise AppError(400, "Enter your store password.")
    now = int(time.time())
    # Count before password verification so concurrent attempts share the same budget.
    keys = [('name:' + digest(name), 12), ('ip:' + digest(peer), 80)]
    with transaction(db):
        db.execute("DELETE FROM login_limits WHERE since<=?", (now - 600,))
        for key, limit in keys:
            db.execute("""INSERT INTO login_limits VALUES(?,?,1) ON CONFLICT(bucket)
                       DO UPDATE SET count=count+1""", (key, now))
            if db.execute("SELECT count FROM login_limits WHERE bucket=?", (key,)).fetchone()[0] > limit:
                raise AppError(429, "Too many sign-in attempts. Try again in ten minutes.")
    row = db.execute("SELECT * FROM operators WHERE login=?", (name,)).fetchone()
    good = matches(password, row['password'] if row else DUMMY)
    if not (good and row and row['active']):
        raise AppError(401, "Name or password is incorrect.")
    with transaction(db):
        db.execute("DELETE FROM login_limits WHERE bucket=?", (keys[0][0],))
        return issue(db, row['id'])


def disable(db, operator_id, actor):
    check_role(actor, ('owner',))
    if operator_id == actor['id']:
        raise AppError(400, "An owner must keep their own account active.")
    with transaction(db):
        if not db.execute("UPDATE operators SET active=0 WHERE active=1 AND id=?", (operator_id,)).rowcount:
            raise AppError(404, "Active account not found.")
        db.execute("DELETE FROM sessions WHERE operator_id=?", (operator_id,))
        ledger.append_admin_event(db, actor, 'team.disable', {'operator_id': operator_id})


def change_password(db, user, payload):
    old, new = payload.get('current_password'), payload.get('new_password')
    if not isinstance(old,str) or len(old)>256 or old == new:
        raise AppError(400, "Enter your current password and a different new password.")
    row = db.execute("SELECT password FROM operators WHERE id=? AND active=1",(user['id'],)).fetchone()
    if not row or not matches(old,row[0]):
        raise AppError(403,"The current password is incorrect.")
    encoded = password_hash(new)
    with transaction(db):
        updated = db.execute("UPDATE operators SET password=?,must_change=0 WHERE id=? AND password=? AND active=1",
                             (encoded,user['id'],row[0])).rowcount
        if not updated:
            raise AppError(409,"The account changed. Sign in again.")
        db.execute("DELETE FROM sessions WHERE operator_id=?",(user['id'],))
        ledger.append_admin_event(db,user,'team.password',{'operator_id':user['id']})
        return issue(db,user['id'])


def team(db):
    return [{**dict(r), 'active':bool(r['active'])} for r in db.execute(
        "SELECT id,name,role,active FROM operators ORDER BY active DESC,name")]
