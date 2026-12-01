"""Deliver shelf prices from the live register to nearby Picksmart tags."""
import logging
import threading
from contextlib import closing

from brand_settings import env
import ledger
import picksmart
import shelf_tags


def configured_mode():
    mode = env("SHELF_TAG_MODE", "preview").strip().lower()
    if mode not in ("preview", "picksmart"):
        raise ValueError("Set RAFCHU_REGISTER_SHELF_TAG_MODE to preview or picksmart.")
    return mode


def run_once(db_path, stop=None):
    """Drain a bounded batch. The database lease keeps a tag's writes in order."""
    if configured_mode() != "picksmart":
        return 0
    attempted = 0
    with closing(ledger.connect(db_path)) as db:
        while attempted < 20 and (stop is None or not stop.is_set()):
            job = shelf_tags.next_delivery(db)
            if job is None:
                break
            try:
                picksmart.write_tag(job["tag_id"], job["card"])
            except Exception as exc:
                shelf_tags.finish_delivery(db, job, error=str(exc) or type(exc).__name__)
            else:
                shelf_tags.finish_delivery(db, job)
            attempted += 1
    return attempted


def start_worker(db_path, stop):
    if configured_mode() == "preview":
        return None

    def work():
        while not stop.is_set():
            try:
                run_once(db_path, stop)
            except Exception:
                logging.exception("Shelf tag delivery cycle failed")
            stop.wait(1)

    thread = threading.Thread(target=work, name="picksmart-delivery", daemon=True)
    thread.start()
    return thread
