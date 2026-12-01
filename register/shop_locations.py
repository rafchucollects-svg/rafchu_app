"""Compare physical shop locations without changing their recorded names in the ledger."""
import json
import unicodedata


def key(name):
    # Finnish ä and a identify different names. Compose equivalent Unicode input
    # and ignore capitalization and incidental spacing without stripping accents.
    return " ".join(unicodedata.normalize("NFC",name.casefold()).split())


def display(name):
    return unicodedata.normalize("NFC",name)


def _groups(db):
    groups = {}
    for (name,) in db.execute('SELECT DISTINCT location FROM cards ORDER BY location'):
        groups.setdefault(key(name),[]).append(name)
    return groups


def matching(db, name):
    """Bind spellings to json_each so the register can still use its existing location index."""
    return json.dumps(_groups(db).get(key(name),[name]),ensure_ascii=False)


def names(db):
    return [min(display(name) for name in variants) for _,variants in sorted(_groups(db).items())]
