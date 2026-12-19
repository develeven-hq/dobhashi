"""Export lexicon entries and affix rules from SQLite or Neon Postgres back to JSON.

Usage:
    # Export only seed-diffed additions/modifications from Postgres:
    .venv/bin/python scripts/export_lexicon.py --database-url "$DATABASE_URL" --only-custom --output custom_overrides.json --affixes-output custom_affixes.json

    # Export full lexicon and affixes from local SQLite:
    .venv/bin/python scripts/export_lexicon.py --db dobhashi_demo.db --output data/perso_arabic_lexicon.json --affixes-output data/affix_rules.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from db import DEFAULT_LEXICON_JSON, DobhashiDB


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export Dobhashi lexicon entries and affix rules to JSON.")
    parser.add_argument("--database-url", default=None, help="PostgreSQL connection string.")
    parser.add_argument("--db", default=None, help="SQLite DB path.")
    parser.add_argument(
        "--output",
        default=str(DEFAULT_LEXICON_JSON),
        help="Destination JSON file path for lexicon entries.",
    )
    parser.add_argument(
        "--affixes-output",
        default=None,
        help="Optional destination JSON file path for prefix/suffix rules.",
    )
    parser.add_argument(
        "--only-custom",
        action="store_true",
        help="Export only seed-diffed additions and modifications.",
    )
    args = parser.parse_args(argv)

    affix_payload: dict[str, list[dict[str, str]]] | None = None
    with DobhashiDB(db_path=args.db, database_url=args.database_url) as db:
        if args.only_custom:
            diff = db.get_seed_diff()
            records = sorted(
                diff["lexicon"]["added"] + diff["lexicon"]["modified"],
                key=lambda x: (-x["priority"], x["bn_word"]),
            )
            if args.affixes_output:
                prefixes = sorted(
                    diff["prefixes"]["added"] + diff["prefixes"]["modified"],
                    key=lambda x: (-len(x["bn_prefix"]), x["bn_prefix"]),
                )
                suffixes = sorted(
                    diff["suffixes"]["added"] + diff["suffixes"]["modified"],
                    key=lambda x: (-len(x["bn_suffix"]), x["bn_suffix"]),
                )
                affix_payload = {"prefixes": prefixes, "suffixes": suffixes}
        else:
            entries = db.list_lexicon_entries()
            records = [
                {
                    "bn_word": e.bn_word,
                    "pa_clean": e.pa_clean,
                    "pa_vocalized": e.pa_vocalized,
                    "ipa": e.ipa,
                    "origin": e.origin,
                    "category": e.category,
                    "allow_suffix_split": e.allow_suffix_split,
                    "priority": e.priority,
                }
                for e in sorted(entries, key=lambda x: (-x.priority, x.bn_word))
            ]
            if args.affixes_output:
                prefixes = [
                    {
                        "bn_prefix": r.bn_prefix,
                        "pa_prefix": r.pa_prefix,
                        "pa_vocalized_prefix": r.pa_vocalized_prefix,
                    }
                    for r in db.get_prefix_rules()
                ]
                suffixes = [
                    {
                        "bn_suffix": r.bn_suffix,
                        "pa_suffix": r.pa_suffix,
                        "pa_vocalized_suffix": r.pa_vocalized_suffix,
                    }
                    for r in db.get_suffix_rules()
                ]
                affix_payload = {"prefixes": prefixes, "suffixes": suffixes}
        backend = db.storage_backend

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Exported {len(records)} entries from {backend} -> {out_path}")

    if args.affixes_output and affix_payload is not None:
        affix_path = Path(args.affixes_output)
        affix_path.parent.mkdir(parents=True, exist_ok=True)
        affix_path.write_text(
            json.dumps(affix_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(
            f"Exported {len(affix_payload['prefixes'])} prefixes and "
            f"{len(affix_payload['suffixes'])} suffixes from {backend} -> {affix_path}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
