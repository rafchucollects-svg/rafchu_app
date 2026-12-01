"""Read-only, localized Pokémon printing index. Card copies live in the store ledger."""
import hashlib
import json
import re
import unicodedata
import zipfile
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

ARCHIVE = Path(__file__).resolve().parent / "reference_catalog" / "tcgdex.zip"
LANGUAGES = {
    "en": "English", "ja": "Japanese", "fr": "French", "de": "German",
    "it": "Italian", "es": "Spanish", "pt": "Portuguese", "ko": "Korean",
    "zh-cn": "Chinese (Simplified)", "zh-tw": "Chinese (Traditional)",
}
# English series IDs and names from https://api.tcgdex.net/v2/en/series.
# Rafchu can store a set as a series-qualified title, e.g. "E-Card Skyridge".
ENGLISH_SERIES = {
    "misc": "Miscellaneous", "base": "Base", "gym": "Gym", "neo": "Neo",
    "lc": "Legendary Collection", "ecard": "E-Card", "ex": "EX", "pop": "POP",
    "tk": "Trainer kits", "dp": "Diamond & Pearl", "pl": "Platinum",
    "hgss": "HeartGold & SoulSilver", "col": "Call of Legends", "bw": "Black & White",
    "mc": "McDonald's Collection", "xy": "XY", "sm": "Sun & Moon", "swsh": "Sword & Shield",
    "sv": "Scarlet & Violet", "me": "Mega Evolution",
}
RESULT_LIMIT = 24


class CatalogError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def languages():
    return list(LANGUAGES.values())


def _lang(value):
    if isinstance(value, str):
        for code, name in LANGUAGES.items():
            if value.strip().casefold() in (name.casefold(), code):
                return code
    raise CatalogError("This language has no local printing index. Choose a listed language or enter this copy manually.", 422)


def _fold(value):
    # Fold Latin accents for Pokémon/Pokemon while preserving voiced Japanese kana.
    chars = []
    latin = False
    for char in unicodedata.normalize("NFKD", value.casefold()):
        if unicodedata.combining(char):
            if not latin:
                chars.append(char)
        else:
            latin = "LATIN" in unicodedata.name(char, "")
            if char in ("♀", "♂"):
                chars.extend((" ", char, " "))
            else:
                chars.append(char if char.isalnum() else " ")
    return " ".join(unicodedata.normalize("NFC", "".join(chars)).split())


def _number(value):
    value = unquote(value).strip().lstrip("#").upper()
    # Compare the digits as printed, with and without leading zeroes (TG01 = TG1).
    return re.sub(r"[0-9]+", lambda m: str(int(m[0])), value)


def _arg(value, what):
    if not isinstance(value, str) or len(value) > 160 or any(ord(c) < 32 for c in value):
        raise CatalogError(f"Invalid catalog {what}.")
    return value.strip()


def _index(code):
    try:
        stat = ARCHIVE.stat()
        return _load(str(ARCHIVE), stat.st_mtime_ns, stat.st_size, code)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        if isinstance(exc, CatalogError):
            raise
        raise CatalogError("The local printing catalog could not be read. Manual intake is available.", 503) from exc


@lru_cache(maxsize=3)
def _load(path, mtime, size, code):
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        if manifest["format"] != 1:
            raise ValueError("Unknown catalog version")
        raw = archive.read(code + ".json")
    source = manifest["languages"][code]
    if hashlib.sha256(raw).hexdigest() != source["sha256"]:
        raise ValueError("Catalog checksum mismatch")
    document = json.loads(raw)
    sets = document["sets"]
    folded_sets = {set_id: _fold(name + " " + set_id) for set_id, (name, _) in sets.items()}
    cards = {}
    by_number = {}
    for record_id, number, name, art in document["cards"]:
        set_id = record_id[:-(len(number) + 1)]
        normalized = _number(number)
        cards[record_id] = (number, name, art, set_id, _fold(name), normalized)
        by_number.setdefault(normalized, []).append(record_id)
    revision = manifest["retrieved_at"] + "/" + source["sha256"][:16]
    return sets, folded_sets, cards, revision, by_number


def _art_base(code, set_id, number, art):
    if not isinstance(art, str) or not art.startswith("https://assets.tcgdex.net/"):
        return ""
    url = urlsplit(art)
    if art != "https://assets.tcgdex.net" + url.path:
        return ""
    parts = url.path.split("/")
    if len(parts) != 5 or parts[:2] != ["", code] or parts[3:] != [set_id, number]:
        return ""
    for part in parts[2:]:
        if not re.fullmatch(r"[A-Za-z0-9_!?-]+(?:\.[A-Za-z0-9_!?-]+)*", unquote(part)):
            return ""
    return art


@lru_cache(maxsize=1)
def _ereader_sets():
    path = Path(__file__).resolve().parent / 'reference_catalog' / 'pokemon_tcg_ereader.json'
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _record(code, record_id, row, sets, revision):
    number, name, art, set_id, _, _ = row
    set_name, official = sets[set_id]
    art = _art_base(code, set_id, number, art)
    record = {
        "id": f"tcgdex:{code}:{record_id}", "name": name, "number": unquote(number),
        "set_name": set_name, "set_id": set_id, "official_count": official,
        "language": LANGUAGES[code], "language_code": code, "source": "TCGdex",
        "source_revision": revision, "cardmarket_id": "",
        "source_url": f"https://api.tcgdex.net/v2/{code}/cards/{quote(record_id, safe='')}",
        "image_url": art + "/high.webp" if art else "",
        "thumbnail_url": art + "/low.webp" if art else "",
    }
    if not art and code == 'en' and set_id in ('ecard2','ecard3'):
        key = _number(number)
        if _ereader_sets().get(set_id, {}).get(key) == name:
            card_key = f'{set_id}-{key}'
            base = f'https://images.scrydex.com/pokemon/{card_key}'
            record.update(image_url=base+'/large', thumbnail_url=base+'/small',
                          artwork_source='Scrydex', reference_url=
                          f'https://scrydex.com/pokemon/cards/{_fold(name).replace(" ","-")}/{card_key}')
    return record


def get(id):
    parts = _arg(id, "identifier").split(":")
    if len(parts) != 3 or parts[0] != "tcgdex" or parts[1] not in LANGUAGES:
        raise CatalogError("Unknown printing identifier.", 404)
    _, code, record_id = parts
    sets, _, cards, revision, _ = _index(code)
    row = cards.get(record_id)
    if row is None:
        raise CatalogError("This printing is absent from the current catalog. Review the search results again.", 404)
    return _record(code, record_id, row, sets, revision)


def _identity_text(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


@lru_cache(maxsize=1)
def _special_references():
    path = Path(__file__).resolve().parent / 'reference_catalog' / 'special_artwork.json'
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []


def _special_art(card):
    name = _identity_text(card.get('name') or '')
    title = _identity_text(card.get('set_name') or '')
    if not name or not title:
        return None
    number = (card.get('number') or '').strip().upper()
    words = set(_fold(' '.join((name,title,card.get('finish') or '',card.get('catalog_variant') or ''))).split())
    for ref in _special_references():
        if ((card.get('language') or '').casefold() == ref['language'].casefold() and
                name in map(_identity_text,ref['names']) and title in map(_identity_text,ref['sets']) and
                number in (n.upper() for n in ref['numbers']) and words.issuperset(ref.get('markers',()))):
            return {k:ref[k] for k in ('source','image_url','thumbnail_url','reference_url')}
    return None


def _matches_art_set(code, requested, title, row):
    number, _, art, set_id, _, _ = row
    title = _identity_text(title)
    if requested in (title, _identity_text(set_id)):
        return True
    if code != "en" or not requested.endswith(" " + title):
        return False
    qualifier = requested[:-(len(title) + 1)]
    base = _art_base(code, set_id, number, art)
    if not base:
        # Keep a possible second candidate in the ambiguity check even if its image is absent.
        return any(qualifier == name.casefold() for name in ENGLISH_SERIES.values())
    series_id = urlsplit(base).path.split("/")[2]
    return qualifier == ENGLISH_SERIES.get(series_id, "").casefold()


def artwork(card):
    """Return reference art for one identifiable printing, including graded copies."""
    if card.get("kind") not in ("raw", "graded") or card.get("product_sku"):
        return None
    special = _special_art(card)
    if special:
        return special
    try:
        if card.get("catalog_id"):
            record = get(card["catalog_id"])
            if card.get("language") and _lang(card["language"]) != record["language_code"]:
                return None
        else:
            if not all(isinstance(card.get(k), str) and 0 < len(card[k].strip()) <= 200
                       for k in ("language", "name", "set_name", "number")):
                return None
            code = _lang(card["language"])
            number, separator, total = card["number"].partition("/")
            number, total = _number(number), _number(total)
            if not number or (separator and not total):
                return None
            name, set_name = _identity_text(card["name"]), _identity_text(card["set_name"])
            sets, _, cards, revision, by_number = _index(code)
            candidates = []
            for key in by_number.get(number, ()):
                row = cards[key]
                set_id = row[3]
                title, official = sets[set_id]
                if (_identity_text(row[1]) == name
                        and _matches_art_set(code, set_name, title, row)
                        and _denominator(total, official, number)):
                    candidates.append(key)
            if len(candidates) != 1:
                return None
            key = candidates[0]
            record = _record(code, key, cards[key], sets, revision)
    except CatalogError:
        # Optional artwork must not interrupt work when a printing or index is unavailable.
        return None
    if not record["image_url"]:
        return None
    result = dict(source=record.get("artwork_source",record["source"]), catalog_id=record["id"],
                  image_url=record["image_url"], thumbnail_url=record["thumbnail_url"])
    if record.get('reference_url'):
        result['reference_url'] = record['reference_url']
    return result


def suggested_artwork(card):
    """Offer an English reference when only the copy's language is missing."""
    if (card.get('language') or card.get('catalog_id') or
            (card.get('finish') or '').strip().casefold() not in ('','normal','holo','holofoil','foil','regular')):
        return None
    match = artwork(dict(card, language='English'))
    if match:
        match['match_note'] = "English reference. The copy’s language hasn’t been recorded."
    return match


def _denominator(value, official, numerator):
    if not value:
        return True
    # Some gallery denominators include the same prefix as the numerator (e.g. TG30).
    match = re.fullmatch(r"([A-Z]*)([0-9]+)", value)
    if not match or not official:
        return False
    return (not match[1] or numerator.startswith(match[1])) and int(match[2]) == official


def search(q, language="English", number="", set_name=""):
    code = _lang(language)
    q = _arg(q, "query")
    number = _arg(number, "collector number")
    set_name = _arg(set_name, "set name")
    if not (q or number or set_name):
        raise CatalogError("Enter a card name, set, or collector number.")
    sets, set_terms, cards, revision, _ = _index(code)
    search_text = q
    exact_id = q.removeprefix(f"tcgdex:{code}:")
    if not number:
        # A written fraction explicitly identifies the collector number and set size.
        written_number = re.search(r"(?<!\S)(?:#([A-Za-z0-9!?]+)|#?([A-Za-z0-9]+/[A-Za-z0-9]+)|([!?]))(?!\S)", q)
        if written_number:
            number = next(part for part in written_number.groups() if part)
            search_text = q[:written_number.start()] + " " + q[written_number.end():]
        elif re.fullmatch(r"#?[0-9]+", q):
            number, search_text = q, ""
    if number.count("/") > 1:
        raise CatalogError("Enter one collector number, optionally followed by its set total.")
    numerator, _, printed_total = number.partition("/")
    numerator, printed_total = _number(numerator), _number(printed_total)
    if number and not numerator:
        raise CatalogError("Enter the numerator of the collector number.")
    words = _fold(search_text).split()
    word_numbers = [(word, _number(word).casefold()) for word in words]
    set_words = _fold(set_name).split()
    normalized_query = " ".join(words)
    if not words and not set_words and not numerator:
        raise CatalogError("Enter a card name, set, or collector number.")
    matching_sets = {key for key, value in set_terms.items() if all(word in value for word in set_words)}
    hits = []
    for key, row in cards.items():
        local_number, name, _, sid, folded, num = row
        if sid not in matching_sets or (numerator and num != numerator):
            continue
        if not _denominator(printed_total, sets[sid][1], num):
            continue
        exact = key.casefold() == exact_id.casefold()
        if not exact and not all(word in folded or word in set_terms[sid] or num_word == num.casefold()
                                 for word,num_word in word_numbers):
            continue
        score = 0 if exact else 1 if normalized_query == folded else 2 if normalized_query and folded.startswith(normalized_query) else 3
        hits.append((score, name.casefold(), sets[sid][0].casefold(), key))
    hits.sort()
    return {
        "items": [_record(code, key, cards[key], sets, revision) for *_, key in hits[:RESULT_LIMIT]],
        "more": len(hits) > RESULT_LIMIT, "source_revision": revision,
    }
