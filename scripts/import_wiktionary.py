#!/usr/bin/env python3
"""Optional offline/CLI lexicon importer for Dobhashi Arabic & Persian roots.

Supports two modes:
1. Local TSV/JSON import:
       .venv/bin/python scripts/import_wiktionary.py --from-tsv my_roots.tsv --write-db
   TSV format (tab-separated): bn_word<TAB>pa_clean<TAB>origin[<TAB>pa_vocalized<TAB>ipa]

2. English Wiktionary MediaWiki API harvester (CC BY-SA 4.0):
       .venv/bin/python scripts/import_wiktionary.py --from-wiktionary --origins arabic persian --limit 250 --write-json --write-db
   Queries Category:Bengali_terms_borrowed_from_Arabic / Persian, parses {{bor|bn|ar|...}}
   and {{der|bn|fa|...}} etymology templates, strips Arabic diacritics for ``pa_clean`` while
   preserving vocalization in ``pa_vocalized``, and merges non-destructively into
   ``data/perso_arabic_lexicon.json`` and/or SQLite.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from db import DEFAULT_DB_PATH, DEFAULT_LEXICON_JSON, DobhashiDB
from g2p import bengali_to_ipa, normalize_bengali
from wiki_demo import DEFAULT_USER_AGENT

WIKTIONARY_API = "https://en.wiktionary.org/w/api.php"

ORIGIN_CATEGORIES: dict[str, tuple[str, set[str]]] = {
    "arabic": ("Category:Bengali_terms_borrowed_from_Arabic", {"ar"}),
    "persian": ("Category:Bengali_terms_borrowed_from_Persian", {"fa", "fa-cls"}),
}

# Match both classic {{bor+|bn|ar|ضَرُورِيّ}} and modern {{ety|bn|:bor|ar:أَوْسَط|...}} templates
CLASSIC_ETYM_RE = re.compile(
    r"\{\{(?:bor|borrowed|der|derived|lbor|ubor)\+?\|bn\|(?P<lang>ar|fa|fa-cls)\|(?P<term>[^}|<]+)",
    re.UNICODE,
)
MODERN_ETYM_RE = re.compile(
    r"\{\{(?:ety|etymon)\|bn\|[^}]*?(?P<lang>ar|fa-cls|fa):(?P<term>[^}|<]+)",
    re.UNICODE,
)


def _extract_etymon(wikitext: str, lang_codes: set[str]) -> str | None:
    """Extract the first Arabic/Persian-script etymon term from Wiktionary wikitext."""
    for pattern in (MODERN_ETYM_RE, CLASSIC_ETYM_RE):
        for match in pattern.finditer(wikitext):
            if match.group("lang") not in lang_codes:
                continue
            raw_term = match.group("term").strip()
            # Strip optional Wiktionary inline gloss/tr suffix like term<t:...>
            raw_term = raw_term.split("<", 1)[0].strip()
            if ARABIC_CHAR_RE.search(raw_term):
                return raw_term
    return None

ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06ff]")
# Arabic short-vowel diacritics + tanwin + shadda + sukun (stripped for pa_clean)
HARAKAT_RE = re.compile(r"[\u064b-\u065f\u0670]")
BENGALI_WORD_RE = re.compile(r"^[\u0981-\u09e3\u09f0-\u09ff\u200c\u200d]+$")


def _strip_harakat(text: str) -> str:
    clean = HARAKAT_RE.sub("", text).strip()
    # Normalize Arabic Yeh (ي) and Kaf (ك) to Urdu/Persian standard (ی, ک)
    return clean.replace("\u064a", "\u06cc").replace("\u0643", "\u06a9")


def _normalize_vocalized(text: str) -> str:
    return text.strip().replace("\u064a", "\u06cc").replace("\u0643", "\u06a9")


def load_from_tsv(tsv_path: Path) -> list[dict[str, Any]]:
    """Read custom etymology entries from a TSV file."""
    entries: list[dict[str, Any]] = []
    with tsv_path.open("r", encoding="utf-8") as fh:
        reader = csv.reader(fh, delimiter="\t")
        for row in reader:
            if not row or row[0].strip().startswith("#"):
                continue
            if row[0].strip().lower() == "bn_word":
                continue
            bn_word = normalize_bengali(row[0].strip())
            if len(row) < 2 or not bn_word:
                continue
            pa_clean = _strip_harakat(row[1].strip())
            origin = row[2].strip().lower() if len(row) >= 3 and row[2].strip() else "arabic"
            pa_voc = _normalize_vocalized(row[3].strip()) if len(row) >= 4 and row[3].strip() else pa_clean
            ipa = row[4].strip() if len(row) >= 5 and row[4].strip() else bengali_to_ipa(bn_word)
            entries.append(
                {
                    "bn_word": bn_word,
                    "pa_clean": pa_clean,
                    "pa_vocalized": pa_voc,
                    "ipa": ipa,
                    "origin": origin,
                    "category": "loanword",
                    "allow_suffix_split": True,
                    "priority": 30,
                }
            )
    return entries


def load_from_json(json_path: Path) -> list[dict[str, Any]]:
    raw = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("Input JSON must be a list of lexicon entry objects.")
    return raw


def fetch_wiktionary_roots(
    origins: list[str],
    limit: int = 200,
    user_agent: str = DEFAULT_USER_AGENT,
    delay_seconds: float = 0.25,
) -> list[dict[str, Any]]:
    """Fetch verified Bengali <- Arabic/Persian etymology pairs from English Wiktionary."""
    session = requests.Session()
    session.headers.update({"User-Agent": user_agent, "Api-User-Agent": user_agent})

    collected: list[dict[str, Any]] = []
    seen: set[str] = set()

    for origin in origins:
        if origin not in ORIGIN_CATEGORIES:
            continue
        category_title, lang_codes = ORIGIN_CATEGORIES[origin]
        titles: list[str] = []
        cmcontinue: str | None = None

        while len(titles) < limit:
            params: dict[str, Any] = {
                "action": "query",
                "list": "categorymembers",
                "cmtitle": category_title,
                "cmnamespace": 0,
                "cmlimit": min(50, limit - len(titles)),
                "format": "json",
            }
            if cmcontinue:
                params["cmcontinue"] = cmcontinue
            resp = session.get(WIKTIONARY_API, params=params, timeout=20)
            resp.raise_for_status()
            data = resp.json()
            members = data.get("query", {}).get("categorymembers", [])
            for m in members:
                title = normalize_bengali(m.get("title", "").strip())
                if BENGALI_WORD_RE.match(title) and title not in seen:
                    titles.append(title)
            cmcontinue = data.get("continue", {}).get("cmcontinue")
            if not cmcontinue or not members:
                break
            time.sleep(delay_seconds)

        # Fetch wikitext in batches of 25 pages
        for start in range(0, len(titles), 25):
            batch = titles[start : start + 25]
            resp = session.get(
                WIKTIONARY_API,
                params={
                    "action": "query",
                    "prop": "revisions",
                    "rvprop": "content",
                    "rvslots": "main",
                    "titles": "|".join(batch),
                    "format": "json",
                },
                timeout=25,
            )
            resp.raise_for_status()
            pages = resp.json().get("query", {}).get("pages", {})
            for page in pages.values():
                bn_word = normalize_bengali(page.get("title", "").strip())
                revs = page.get("revisions") or []
                if not revs or bn_word in seen:
                    continue
                wikitext = revs[0].get("slots", {}).get("main", {}).get("*", "")
                raw_term = _extract_etymon(wikitext, lang_codes)
                if raw_term is None:
                    continue
                pa_voc = _normalize_vocalized(raw_term)
                pa_clean = _strip_harakat(raw_term)
                if not pa_clean:
                    continue
                seen.add(bn_word)
                collected.append(
                    {
                        "bn_word": bn_word,
                        "pa_clean": pa_clean,
                        "pa_vocalized": pa_voc,
                        "ipa": bengali_to_ipa(bn_word),
                        "origin": origin,
                        "category": "loanword",
                        "allow_suffix_split": True,
                        "priority": 28,
                    }
                )
            time.sleep(delay_seconds)

    return collected


def merge_into_json(entries: list[dict[str, Any]], json_path: Path = DEFAULT_LEXICON_JSON) -> int:
    """Merge new entries into ``data/perso_arabic_lexicon.json`` without overwriting curated rows."""
    existing: list[dict[str, Any]] = []
    if json_path.exists():
        existing = json.loads(json_path.read_text(encoding="utf-8"))
    existing_keys = {normalize_bengali(item["bn_word"]) for item in existing}

    added = 0
    for item in entries:
        key = normalize_bengali(item["bn_word"])
        if key in existing_keys:
            continue
        existing_keys.add(key)
        existing.append(item)
        added += 1

    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(existing, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return added


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import Bengali Arabic/Persian loanword roots from Wiktionary or TSV/JSON."
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--from-tsv", type=Path, help="Import roots from a local TSV file.")
    src.add_argument("--from-json", type=Path, help="Import roots from a local JSON file.")
    src.add_argument(
        "--from-wiktionary",
        action="store_true",
        help="Harvest verified bn <- ar/fa roots from English Wiktionary API.",
    )
    parser.add_argument(
        "--origins",
        nargs="+",
        choices=("arabic", "persian"),
        default=["arabic", "persian"],
        help="Wiktionary origin categories to fetch (default: arabic persian).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=200,
        help="Max pages per Wiktionary category (default: 200).",
    )
    parser.add_argument(
        "--write-json",
        action="store_true",
        help=f"Merge fetched entries into {DEFAULT_LEXICON_JSON}.",
    )
    parser.add_argument(
        "--write-db",
        action="store_true",
        help="Upsert imported entries directly into the SQLite database.",
    )
    parser.add_argument(
        "--db",
        default=DEFAULT_DB_PATH,
        help=f"SQLite DB path (default: {DEFAULT_DB_PATH}).",
    )
    parser.add_argument(
        "--user-agent",
        default=DEFAULT_USER_AGENT,
        help="Custom User-Agent header per Wikimedia API policy.",
    )
    args = parser.parse_args(argv)

    if args.from_tsv:
        entries = load_from_tsv(args.from_tsv)
    elif args.from_json:
        entries = load_from_json(args.from_json)
    else:
        entries = fetch_wiktionary_roots(
            origins=args.origins,
            limit=args.limit,
            user_agent=args.user_agent,
        )

    print(f"Collected {len(entries)} candidate root entries.")

    if not args.write_json and not args.write_db:
        for sample in entries[:15]:
            print(
                f"  {sample['bn_word']} -> {sample['pa_clean']} "
                f"({sample['pa_vocalized']}) [{sample['origin']}]"
            )
        print("Dry run complete. Pass --write-json and/or --write-db to persist.")
        return 0

    if args.write_json:
        added = merge_into_json(entries, DEFAULT_LEXICON_JSON)
        print(f"Merged {added} new entries into {DEFAULT_LEXICON_JSON}.")

    if args.write_db:
        with DobhashiDB(db_path=args.db) as db:
            upserted = db.bulk_upsert_lexicon_entries(entries)
            print(f"Upserted {upserted} entries into {args.db} (total: {db.count_lexicon()}).")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
