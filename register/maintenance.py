#!/usr/bin/env python3
"""Consistent backups and verification against a separately retained audit checkpoint."""
import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from brand_settings import env as setting
import ledger


def open_existing(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


def checksum(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):
            h.update(chunk)
    return h.hexdigest()


def validate(db, anchor=None):
    db.execute('BEGIN')
    try:
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('The SQLite integrity check failed.')
        check = ledger.verify_chain(db)
        if not check['ok']:
            raise ValueError(check['error'])
        if anchor:
            count = anchor['event_count']
            if type(count) != int or count < 0:
                raise ValueError('Invalid checkpoint.')
            found = db.execute('SELECT hash FROM events WHERE id=?',(count,)).fetchone()
            actual = found[0] if found else ('0'*64 if count==0 else '')
            if actual != anchor['event_hash']:
                raise ValueError('The ledger history differs from the retained checkpoint.')
        head = db.execute('SELECT id,hash FROM events ORDER BY id DESC LIMIT 1').fetchone()
        return {'event_count': head[0] if head else 0, 'event_hash': head[1] if head else '0'*64}
    finally:
        db.rollback()


def backup(source, directory):
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    name = 'rafchu-register-' + stamp + '-' + uuid.uuid4().hex[:8]
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        snapshot = Path(scratch) / (name + '.sqlite3')
        with closing(open_existing(source)) as db, closing(sqlite3.connect(snapshot)) as dest:
            db.backup(dest)
            dest.execute('PRAGMA journal_mode=DELETE')
            # Backups need operators and evidence. A restored store starts with fresh sessions.
            if dest.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                dest.execute('DELETE FROM sessions')
            dest.commit()
        snapshot.chmod(0o600)
        with closing(open_existing(snapshot)) as clone:
            head = validate(clone)
        info = dict(version=1, created_utc=stamp, database=snapshot.name, sha256=checksum(snapshot), **head)
        manifest = Path(scratch) / (name + '.json')
        manifest.write_text(json.dumps(info,indent=2)+'\n',encoding='utf-8')
        manifest.chmod(0o600)
        target = directory/snapshot.name
        os.link(snapshot,target)
        os.link(manifest,directory/manifest.name)
    return directory/manifest.name


def restore(manifest, destination):
    info = json.loads(manifest.read_text())
    filename = info['database']
    if not isinstance(filename,str) or filename != Path(filename).name or not filename.endswith('.sqlite3'):
        raise ValueError('Invalid database filename in manifest.')
    source = manifest.parent/filename
    if checksum(source) != info['sha256']:
        raise ValueError('Backup checksum differs from the manifest.')
    with closing(open_existing(source)) as db:
        validate(db, info)
        with tempfile.TemporaryDirectory(dir=destination.parent) as scratch:
            candidate = Path(scratch)/'restored.sqlite3'
            with closing(sqlite3.connect(candidate)) as dest:
                db.backup(dest)
            candidate.chmod(0o600)
            with closing(open_existing(candidate)) as clone:
                validate(clone,info)
            os.link(candidate,destination)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',type=Path,default=Path(setting('DB',str(Path(__file__).resolve().parent/'data/store.sqlite3'))))
    commands = parser.add_subparsers(dest='cmd',required=True)
    make = commands.add_parser('backup')
    make.add_argument('directory',type=Path)
    verify = commands.add_parser('verify')
    verify.add_argument('--checkpoint',type=Path)
    recover = commands.add_parser('restore')
    recover.add_argument('manifest',type=Path)
    recover.add_argument('destination',type=Path)
    args = parser.parse_args()
    try:
        if args.cmd == 'backup':
            print(backup(args.db,args.directory))
        elif args.cmd == 'restore':
            restore(args.manifest,args.destination)
            print('Verified and restored to',args.destination)
        else:
            anchor = json.loads(args.checkpoint.read_text()) if args.checkpoint else None
            with closing(open_existing(args.db)) as db:
                print(json.dumps(validate(db,anchor),indent=2))
    except (sqlite3.Error,OSError,ValueError,KeyError) as exc:
        parser.exit(1,'Maintenance stopped. '+str(exc)+'\n')


if __name__ == '__main__':
    main()
