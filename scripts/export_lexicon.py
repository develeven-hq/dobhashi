"""Export lexicon entries from SQLite or Neon Postgres back to JSON.

Usage:
    # Export only custom overrides from Postgres:
    .venv/bin/python scripts/export_lexicon.py --database-url "$DATABASE_URL" --only-custom --output custom_overrides.json

    # Export full lexicon from local SQLite:
    .venv/bin/python scripts/export_lexicon.py --db dobhashi_demo.db --output data/perso_arabic_lexicon.json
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
    parser = argparse.ArgumentParser(description="Export Dobhashi lexicon entries to JSON.")
    parser.add_argument("--database-url", default=None, help="PostgreSQL connection string.")
    parser.add_argument("--db", default=None, help="SQLite DB path.")
    parser.add_argument(
        "--output",
        default=str(DEFAULT_LEXICON_JSON),
        help="Destination JSON file path.",
    )
    parser.add_argument(
        "--only-custom",
        action="store_true",
        help="Export only entries where category='custom' or origin='custom'.",
    )
    args = parser.parse_args(argv)

    with DobhashiDB(db_path=args.db, database_url=args.database_url) as db:
        entries = db.list_lexicon_entries()
        if args.only_custom:
            entries = [
                e for e in entries if e.category == "custom" or e.origin == "custom"
            ]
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
        backend = db.storage_backend

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"Exported {len(records)} entries from {backend} -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
