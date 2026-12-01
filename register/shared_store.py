"""Run Rafchu Register on a shared server, initialize its first owner, and process inventory updates."""
import argparse
import fcntl
import getpass
import logging
import os
import signal
import sys
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import accounts
import customer_offer_worker
from brand_settings import env
import integrations
import ledger
import shelf_tag_worker
from server import LOOPBACK, Store, initialize


def _db_path():
    path = Path(env("DB", ""))
    if not path.is_absolute():
        raise ValueError("Set RAFCHU_REGISTER_DB to an absolute path on the store server.")
    return path.resolve()


def _existing_owner(db_path):
    if not db_path.is_file():
        raise ValueError("Initialize the first owner on the server with shared_store.py setup-owner.")
    with closing(ledger.connect(db_path)) as conn:
        found = conn.execute("SELECT 1 FROM operators WHERE role='owner' AND active=1 LIMIT 1").fetchone()
        if not found:
            raise ValueError("Create the first owner locally before starting shared services.")


def _shared_origin():
    origin = env("ORIGIN", "")
    parsed = urlsplit(origin)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.hostname in LOOPBACK or
            parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("Set RAFCHU_REGISTER_ORIGIN to the HTTPS address used by staff and their QR labels.")
    return origin.rstrip("/")


def create_app():
    """Gunicorn application factory. Each request opens its own SQLite connection."""
    os.umask(0o077)
    db_path = _db_path()
    origin = _shared_origin()
    _existing_owner(db_path)
    return Store(db_path, origin, shared=True)


def setup_owner(db_path):
    if not sys.stdin.isatty():
        raise ValueError("Use an interactive terminal on the server to create the first owner.")
    initialize(db_path)
    with closing(ledger.connect(db_path)) as conn:
        if conn.execute("SELECT 1 FROM operators LIMIT 1").fetchone():
            raise ValueError("This register already has an owner.")
        name = input("First owner's individual login name: ").strip()
        password = getpass.getpass("Password (12 or more characters): ")
        if getpass.getpass("Confirm password: ") != password:
            raise ValueError("The passwords differ.")
        owner, token = accounts.create(conn, {"name": name, "password": password})
        conn.execute("DELETE FROM sessions WHERE token=?", (accounts.digest(token),))
        print("Created owner account for " + owner["name"] + ".")


@contextmanager
def worker_lock(db_path):
    # Keep this file in place. A process exit automatically releases its kernel lock.
    with open(str(db_path)+".worker.lock", "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("An integration worker is already running for this database.") from None
        yield


def worker(db_path, *, once=False):
    _existing_owner(db_path)
    stop = threading.Event()
    def request_stop(_signum, _frame):
        stop.set()

    with worker_lock(db_path):
        initialize(db_path)
        previous = {sig: signal.signal(sig,request_stop) for sig in (signal.SIGINT,signal.SIGTERM)}
        tag_thread = None
        offer_thread = None
        origin = _shared_origin()
        try:
            if not once:
                tag_thread = shelf_tag_worker.start_worker(db_path, stop)
                offer_thread = customer_offer_worker.start(db_path, origin, stop)
            while not stop.is_set():
                try:
                    integrations.run_once(db_path, stop=stop)
                except Exception:
                    if once:
                        raise
                    logging.exception("Integration worker cycle failed")
                if once:
                    shelf_tag_worker.run_once(db_path, stop)
                    customer_offer_worker.run_once(db_path, origin, stop)
                    break
                stop.wait(integrations.INTERVAL)
        finally:
            stop.set()
            if tag_thread:
                tag_thread.join(timeout=65)
            if offer_thread:
                offer_thread.join(timeout=30)
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup-owner",help="Create the first owner in a local terminal.")
    job = commands.add_parser("worker",help="Process pending inventory, price and order changes.")
    job.add_argument("--once",action="store_true",help="Run one cycle, then exit.")
    args = parser.parse_args()
    try:
        if args.command == "setup-owner":
            setup_owner(_db_path())
        else:
            worker(_db_path(), once=args.once)
    except (ValueError,OSError,accounts.AppError) as exc:
        parser.exit(1,str(exc)+"\n")


if __name__ == "__main__":
    main()
