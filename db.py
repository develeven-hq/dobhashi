"""Dual-backend exception database for the Dobhashi transliteration engine.

Supports:
- **SQLite** (local dev, CLI, tests, and Vercel ``/tmp`` fallback)
- **PostgreSQL** (Neon Postgres via ``DATABASE_URL`` / ``DATABASE_URL_POOLED`` on Vercel)

Manages six tables:
1. ``lexicon_entries`` — Curated Arabic/Persian roots, phrases, and irregulars
   (indexed by exact ``bn_word`` and variant-folded ``bn_canonical``).
2. ``prefix_rules`` — Productive Perso-Arabic prefixes (বে-, বদ-, না-, গর-, লা-...).
3. ``suffix_rules`` — Bengali inflectional & derivational suffixes ordered by length.
4. ``review_queue`` — Auto-logged unseen words that fell through to G2P fallback.
5. ``app_meta`` — Key/value metadata storing ``seed_hash`` and ``lexicon_revision``.
6. ``deleted_seeds`` — Tombstones preventing deleted seed rows from resurrecting.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from g2p import canonicalize_bn_variants, normalize_bengali


def _default_sqlite_path() -> str:
    env_path = os.environ.get("DOBHASHI_DB_PATH", "").strip()
    if env_path:
        return env_path
    if os.environ.get("VERCEL"):
        return "/tmp/dobhashi_demo.db"
    return "dobhashi_demo.db"


DEFAULT_DB_PATH = _default_sqlite_path()
DEFAULT_LEXICON_JSON = Path(__file__).resolve().parent / "data" / "perso_arabic_lexicon.json"
DEFAULT_AFFIX_JSON = Path(__file__).resolve().parent / "data" / "affix_rules.json"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def resolve_storage_config(
    db_path: str | Path | None = None,
    database_url: str | None = None,
) -> tuple[str, str]:
    """Resolve ``(backend, dsn_or_path)`` from explicit args or environment variables.

    Precedence:
    1. Explicit ``database_url`` -> ``("postgres", database_url)``
    2. Explicit ``db_path`` -> Postgres if it starts with ``postgres(ql)://``, else SQLite
    3. Env ``DOBHASHI_DB_PATH`` -> SQLite (explicit local override)
    4. Env ``DATABASE_URL_POOLED`` / ``DATABASE_URL`` / ``POSTGRES_URL`` -> Postgres
    5. Env ``VERCEL`` -> ``("sqlite", "/tmp/dobhashi_demo.db")``
    6. Fallback -> ``("sqlite", "dobhashi_demo.db")``
    """
    if database_url is not None and str(database_url).strip():
        return ("postgres", str(database_url).strip())

    if db_path is not None and str(db_path).strip():
        raw = str(db_path).strip()
        if raw.startswith(("postgres://", "postgresql://")):
            return ("postgres", raw)
        return ("sqlite", raw)

    env_db_path = os.environ.get("DOBHASHI_DB_PATH", "").strip()
    if env_db_path:
        if env_db_path.startswith(("postgres://", "postgresql://")):
            return ("postgres", env_db_path)
        return ("sqlite", env_db_path)

    for key in ("DATABASE_URL_POOLED", "DATABASE_URL", "POSTGRES_URL"):
        val = os.environ.get(key, "").strip()
        if val:
            return ("postgres", val)

    if os.environ.get("VERCEL"):
        return ("sqlite", "/tmp/dobhashi_demo.db")

    return ("sqlite", "dobhashi_demo.db")


@dataclass(frozen=True)
class LexiconEntry:
    id: int
    bn_word: str
    pa_clean: str
    pa_vocalized: str
    ipa: str
    category: str
    allow_suffix_split: bool
    priority: int
    bn_canonical: str = ""
    origin: str = "unknown"
    updated_by: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class PrefixRule:
    id: int
    bn_prefix: str
    pa_prefix: str
    pa_vocalized_prefix: str


@dataclass(frozen=True)
class SuffixRule:
    id: int
    bn_suffix: str
    pa_suffix: str
    pa_vocalized_suffix: str


@dataclass(frozen=True)
class ReviewItem:
    bn_word: str
    auto_output: str
    ipa_guess: str
    seen_count: int
    sample_sentence: str


# Fallback minimal seed used only if data/perso_arabic_lexicon.json is absent.
FALLBACK_SEED_LEXICON: list[dict[str, Any]] = [
    {"bn_word": "জরুরি", "pa_clean": "ضروری", "pa_vocalized": "ضَرُورِی", "ipa": "dʒoruri", "origin": "arabic", "category": "loanword", "allow_suffix_split": True, "priority": 35},
    {"bn_word": "খবর", "pa_clean": "خبر", "pa_vocalized": "خَبَر", "ipa": "kʰɔbor", "origin": "arabic", "category": "loanword", "allow_suffix_split": True, "priority": 30},
    {"bn_word": "কিতাব", "pa_clean": "کتاب", "pa_vocalized": "کِتاب", "ipa": "kitab", "origin": "arabic", "category": "loanword", "allow_suffix_split": True, "priority": 30},
    {"bn_word": "সালাম", "pa_clean": "سلام", "pa_vocalized": "سَلام", "ipa": "salam", "origin": "arabic", "category": "loanword", "allow_suffix_split": True, "priority": 30},
    {"bn_word": "হক", "pa_clean": "حق", "pa_vocalized": "حَقّ", "ipa": "hɔk", "origin": "arabic", "category": "loanword", "allow_suffix_split": True, "priority": 30},
    {"bn_word": "কলম", "pa_clean": "قلم", "pa_vocalized": "قَلَم", "ipa": "kɔlom", "origin": "arabic", "category": "loanword", "allow_suffix_split": True, "priority": 35},
    {"bn_word": "আইন", "pa_clean": "آئین", "pa_vocalized": "آئِین", "ipa": "ain", "origin": "persian", "category": "loanword", "allow_suffix_split": True, "priority": 35},
    {"bn_word": "আদালত", "pa_clean": "عدالت", "pa_vocalized": "عَدالَت", "ipa": "adalot", "origin": "arabic", "category": "loanword", "allow_suffix_split": True, "priority": 30},
    {"bn_word": "ঢাকা", "pa_clean": "ڈھاکہ", "pa_vocalized": "ڈھاکَہ", "ipa": "ɖʰaka", "origin": "proper_noun", "category": "proper_noun", "allow_suffix_split": True, "priority": 35},
    {"bn_word": "বাংলাদেশ", "pa_clean": "بنگلہ دیش", "pa_vocalized": "بَنگلَہ دیش", "ipa": "baŋladeʃ", "origin": "proper_noun", "category": "proper_noun", "allow_suffix_split": True, "priority": 35},
    {"bn_word": "আসসালামু আলাইকুম", "pa_clean": "السلام علیکم", "pa_vocalized": "اَلسَّلامُ عَلَیکُم", "ipa": "assalamu alaikum", "origin": "arabic", "category": "phrase", "allow_suffix_split": False, "priority": 100},
]

# Productive Perso-Arabic prefixes (only applied when remaining stem matches a lexicon root)
SEED_PREFIXES: list[tuple[str, str, str]] = [
    ("খোশ", "خوش", "خُوش"),
    ("হাম", "ہم", "ہَم"),
    ("বে", "بے", "بے"),
    ("বদ", "بد", "بَد"),
    ("গর", "غیر", "غَیر"),
    ("না", "نا", "نا"),
    ("লা", "لا", "لا"),
]

# Bengali inflectional & safe derivational suffixes ordered by descending length.
# Suffix splits are strictly gated on the stem existing in lexicon_entries (allow_suffix_split=1).
SEED_SUFFIXES: list[tuple[str, str, str]] = [
    ("গুলোতে", "گلوتے", "گُلوتے"),
    ("গুলোর", "گلور", "گُلور"),
    ("গুলোকে", "گلوکے", "گُلوکے"),
    ("গুলো", "گلو", "گُلو"),
    ("দেরকে", "دیرکے", "دیرکے"),
    ("ভাবে", "بھابے", "بھابے"),
    ("সমূহ", "شموہو", "شَمُوہو"),
    ("খানা", "خانہ", "خانَہ"),
    ("নামা", "نامہ", "نامَہ"),
    ("দারি", "داری", "دارِی"),
    ("দারী", "داری", "دارِی"),
    ("বাজি", "بازی", "بازِی"),
    ("বাজী", "بازی", "بازِی"),
    ("টাতে", "ٹاتے", "ٹاتے"),
    ("টাকে", "ٹاکے", "ٹاکے"),
    ("টিতে", "ٹیتے", "ٹِیتے"),
    ("টিকে", "ٹیکے", "ٹِیکے"),
    ("টার", "ٹار", "ٹار"),
    ("টির", "ٹیر", "ٹِیر"),
    ("দের", "دیر", "دیر"),
    ("দার", "دار", "دار"),
    ("বাজ", "باز", "باز"),
    ("হীন", "ہین", "ہِین"),
    ("গত", "گوتو", "گوتو"),
    ("িক", "یک", "ِیک"),
    ("টা", "ٹا", "ٹا"),
    ("টি", "ٹی", "ٹِی"),
    ("কে", "کے", "کے"),
    ("তে", "تے", "تے"),
    ("এর", "یر", "یر"),
    ("ের", "یر", "یر"),
    ("র", "ر", "ر"),
    ("য়", "ے", "ے"),
    ("ে", "ے", "ے"),
    ("ি", "ی", "ِی"),
    ("ী", "ی", "ِی"),
]


def _load_seed_lexicon(json_path: Path = DEFAULT_LEXICON_JSON) -> list[dict[str, Any]]:
    """Load curated etymological roots from JSON, falling back to minimal seed if missing."""
    if json_path.exists():
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        if isinstance(raw, list) and raw:
            return raw
    return FALLBACK_SEED_LEXICON


def _load_seed_affixes(
    affix_json_path: Path = DEFAULT_AFFIX_JSON,
) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """Load prefix and suffix seed rules from JSON, falling back to built-in constants."""
    if affix_json_path.exists():
        raw = json.loads(affix_json_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            prefixes_raw = raw.get("prefixes")
            suffixes_raw = raw.get("suffixes")
            if isinstance(prefixes_raw, list) and isinstance(suffixes_raw, list):
                prefixes = [
                    (
                        str(item["bn_prefix"]),
                        str(item["pa_prefix"]),
                        str(item.get("pa_vocalized_prefix") or item["pa_prefix"]),
                    )
                    for item in prefixes_raw
                ]
                suffixes = [
                    (
                        str(item["bn_suffix"]),
                        str(item["pa_suffix"]),
                        str(item.get("pa_vocalized_suffix") or item["pa_suffix"]),
                    )
                    for item in suffixes_raw
                ]
                return prefixes, suffixes
    return list(SEED_PREFIXES), list(SEED_SUFFIXES)


def _compute_seed_hash(
    json_path: Path = DEFAULT_LEXICON_JSON,
    affix_json_path: Path = DEFAULT_AFFIX_JSON,
) -> str:
    """Deterministic SHA-256 fingerprint of lexicon JSON + prefix/suffix seeds."""
    hasher = hashlib.sha256()
    if json_path.exists():
        hasher.update(json_path.read_bytes())
    else:
        hasher.update(
            json.dumps(FALLBACK_SEED_LEXICON, ensure_ascii=False, sort_keys=True).encode("utf-8")
        )
    if affix_json_path.exists():
        hasher.update(affix_json_path.read_bytes())
    else:
        hasher.update(json.dumps(SEED_PREFIXES, ensure_ascii=False).encode("utf-8"))
        hasher.update(json.dumps(SEED_SUFFIXES, ensure_ascii=False).encode("utf-8"))
    return hasher.hexdigest()


def _row_to_entry(row: Any) -> LexiconEntry:
    keys = row.keys()
    return LexiconEntry(
        id=row["id"],
        bn_word=row["bn_word"],
        pa_clean=row["pa_clean"],
        pa_vocalized=row["pa_vocalized"],
        ipa=row["ipa"],
        category=row["category"],
        allow_suffix_split=bool(row["allow_suffix_split"]),
        priority=row["priority"],
        bn_canonical=row["bn_canonical"],
        origin=row["origin"],
        updated_by=row["updated_by"] if "updated_by" in keys else "",
        updated_at=row["updated_at"] if "updated_at" in keys else "",
    )


class DobhashiDB:
    """Thread-safe dual-backend (SQLite / PostgreSQL) wrapper for lexicon, affixes, and queue."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        check_same_thread: bool = False,
        lexicon_json_path: Path = DEFAULT_LEXICON_JSON,
        affix_json_path: Path = DEFAULT_AFFIX_JSON,
        database_url: str | None = None,
    ) -> None:
        backend, target = resolve_storage_config(db_path=db_path, database_url=database_url)
        self.storage_backend: str = backend
        self.db_path: str = target
        self.lexicon_json_path = lexicon_json_path
        self.affix_json_path = affix_json_path
        self._lock = threading.RLock()
        self._in_batch = False
        self.revision: int = 0
        self._pg_mod: Any = None
        self._dict_row: Any = None
        self._check_same_thread = check_same_thread

        if self.storage_backend == "postgres":
            self._init_pg_connection()
        else:
            if target != ":memory:":
                parent = Path(target).expanduser().resolve().parent
                parent.mkdir(parents=True, exist_ok=True)
            self.conn: Any = sqlite3.connect(self.db_path, check_same_thread=check_same_thread)
            self.conn.row_factory = sqlite3.Row

        self.init_schema()
        self.seed_defaults()

    def _init_pg_connection(self) -> None:
        import psycopg
        from psycopg.rows import dict_row

        self._pg_mod = psycopg
        self._dict_row = dict_row
        self.conn = psycopg.connect(self.db_path, autocommit=False, row_factory=dict_row)

    def _pg_reconnect(self) -> None:
        try:
            if self.conn is not None:
                self.conn.close()
        except Exception:
            pass
        self.conn = self._pg_mod.connect(
            self.db_path, autocommit=False, row_factory=self._dict_row
        )

    def _sql(self, query: str) -> str:
        """Convert SQLite ``?`` parameter placeholders to psycopg ``%s`` when on Postgres."""
        if self.storage_backend == "postgres":
            return query.replace("?", "%s")
        return query

    def _execute_fetchone(self, query: str, params: tuple[Any, ...] = ()) -> Any:
        sql = self._sql(query)
        with self._lock:
            if self.storage_backend == "postgres":
                try:
                    with self.conn.cursor() as cur:
                        cur.execute(sql, params)
                        return cur.fetchone()
                except (self._pg_mod.OperationalError, self._pg_mod.InterfaceError):
                    self._pg_reconnect()
                    with self.conn.cursor() as cur:
                        cur.execute(sql, params)
                        return cur.fetchone()
            return self.conn.execute(sql, params).fetchone()

    def _execute_fetchall(self, query: str, params: tuple[Any, ...] = ()) -> list[Any]:
        sql = self._sql(query)
        with self._lock:
            if self.storage_backend == "postgres":
                try:
                    with self.conn.cursor() as cur:
                        cur.execute(sql, params)
                        return list(cur.fetchall())
                except (self._pg_mod.OperationalError, self._pg_mod.InterfaceError):
                    self._pg_reconnect()
                    with self.conn.cursor() as cur:
                        cur.execute(sql, params)
                        return list(cur.fetchall())
            return list(self.conn.execute(sql, params).fetchall())

    def _run_write(self, fn: Any) -> Any:
        """Execute a transactional write callable, retrying once on dropped Postgres connections."""
        with self._lock:
            if self.storage_backend == "postgres":
                try:
                    result = fn(self.conn)
                    if not self._in_batch:
                        self.conn.commit()
                    return result
                except (self._pg_mod.OperationalError, self._pg_mod.InterfaceError):
                    self._pg_reconnect()
                    result = fn(self.conn)
                    if not self._in_batch:
                        self.conn.commit()
                    return result
                except Exception:
                    try:
                        self.conn.rollback()
                    except Exception:
                        pass
                    raise
            result = fn(self.conn)
            if not self._in_batch:
                self.conn.commit()
            return result

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except Exception:
                pass

    def __enter__(self) -> DobhashiDB:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def begin_batch(self) -> None:
        self._lock.acquire()
        self._in_batch = True

    def end_batch(self) -> None:
        try:
            self._in_batch = False
            self.conn.commit()
        finally:
            self._lock.release()

    def init_schema(self) -> None:
        """Create tables and apply non-destructive migrations for existing databases."""
        if self.storage_backend == "postgres":
            ddl = """
                SELECT pg_advisory_xact_lock(7240981);

                CREATE TABLE IF NOT EXISTS lexicon_entries (
                    id SERIAL PRIMARY KEY,
                    bn_word TEXT NOT NULL UNIQUE,
                    pa_clean TEXT NOT NULL,
                    pa_vocalized TEXT NOT NULL,
                    ipa TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'general',
                    allow_suffix_split INTEGER NOT NULL DEFAULT 1,
                    priority INTEGER NOT NULL DEFAULT 10,
                    bn_canonical TEXT NOT NULL DEFAULT '',
                    origin TEXT NOT NULL DEFAULT 'unknown',
                    updated_by TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                ALTER TABLE lexicon_entries ADD COLUMN IF NOT EXISTS updated_by TEXT NOT NULL DEFAULT '';
                ALTER TABLE lexicon_entries ADD COLUMN IF NOT EXISTS updated_at TEXT NOT NULL DEFAULT '';

                CREATE TABLE IF NOT EXISTS prefix_rules (
                    id SERIAL PRIMARY KEY,
                    bn_prefix TEXT NOT NULL UNIQUE,
                    pa_prefix TEXT NOT NULL,
                    pa_vocalized_prefix TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS suffix_rules (
                    id SERIAL PRIMARY KEY,
                    bn_suffix TEXT NOT NULL UNIQUE,
                    pa_suffix TEXT NOT NULL,
                    pa_vocalized_suffix TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS review_queue (
                    bn_word TEXT PRIMARY KEY,
                    auto_output TEXT NOT NULL,
                    ipa_guess TEXT NOT NULL,
                    seen_count INTEGER NOT NULL DEFAULT 1,
                    sample_sentence TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS app_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS deleted_seeds (
                    entity_type TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    deleted_by TEXT NOT NULL DEFAULT '',
                    deleted_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (entity_type, item_key)
                );

                CREATE INDEX IF NOT EXISTS idx_lexicon_canonical ON lexicon_entries(bn_canonical);
            """

            def _pg_init(conn: Any) -> None:
                with conn.cursor() as cur:
                    cur.execute(ddl)

            self._run_write(_pg_init)
            return

        def _sqlite_init(conn: sqlite3.Connection) -> None:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS lexicon_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bn_word TEXT NOT NULL UNIQUE,
                    pa_clean TEXT NOT NULL,
                    pa_vocalized TEXT NOT NULL,
                    ipa TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'general',
                    allow_suffix_split INTEGER NOT NULL DEFAULT 1,
                    priority INTEGER NOT NULL DEFAULT 10,
                    bn_canonical TEXT NOT NULL DEFAULT '',
                    origin TEXT NOT NULL DEFAULT 'unknown',
                    updated_by TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS prefix_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bn_prefix TEXT NOT NULL UNIQUE,
                    pa_prefix TEXT NOT NULL,
                    pa_vocalized_prefix TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS suffix_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bn_suffix TEXT NOT NULL UNIQUE,
                    pa_suffix TEXT NOT NULL,
                    pa_vocalized_suffix TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS review_queue (
                    bn_word TEXT PRIMARY KEY,
                    auto_output TEXT NOT NULL,
                    ipa_guess TEXT NOT NULL,
                    seen_count INTEGER NOT NULL DEFAULT 1,
                    sample_sentence TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS app_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS deleted_seeds (
                    entity_type TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    deleted_by TEXT NOT NULL DEFAULT '',
                    deleted_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (entity_type, item_key)
                );
                """
            )

            # Non-destructive column migration for legacy dobhashi_demo.db files
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(lexicon_entries)").fetchall()
            }
            if "bn_canonical" not in existing_cols:
                conn.execute(
                    "ALTER TABLE lexicon_entries ADD COLUMN bn_canonical TEXT NOT NULL DEFAULT ''"
                )
            if "origin" not in existing_cols:
                conn.execute(
                    "ALTER TABLE lexicon_entries ADD COLUMN origin TEXT NOT NULL DEFAULT 'unknown'"
                )
            if "updated_by" not in existing_cols:
                conn.execute(
                    "ALTER TABLE lexicon_entries ADD COLUMN updated_by TEXT NOT NULL DEFAULT ''"
                )
            if "updated_at" not in existing_cols:
                conn.execute(
                    "ALTER TABLE lexicon_entries ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''"
                )

            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_lexicon_canonical ON lexicon_entries(bn_canonical)"
            )

            # Backfill bn_canonical for any pre-existing rows missing it
            missing_rows = conn.execute(
                "SELECT id, bn_word FROM lexicon_entries WHERE bn_canonical = ''"
            ).fetchall()
            if missing_rows:
                conn.executemany(
                    "UPDATE lexicon_entries SET bn_canonical = ? WHERE id = ?",
                    [(canonicalize_bn_variants(r["bn_word"]), r["id"]) for r in missing_rows],
                )

        self._run_write(_sqlite_init)

    def _get_meta(self, key: str) -> str | None:
        row = self._execute_fetchone("SELECT value FROM app_meta WHERE key = ?", (key,))
        return str(row["value"]) if row is not None else None

    def get_lexicon_revision(self) -> int:
        """Return the shared monotonic lexicon/affix revision integer from ``app_meta``."""
        raw = self._get_meta("lexicon_revision")
        if raw is None:
            return 0
        try:
            return int(raw)
        except ValueError:
            return 0

    def _bump_lexicon_revision(self, conn: Any) -> int:
        """Atomically increment ``app_meta['lexicon_revision']`` within an open write tx."""
        upsert_sql = """
            INSERT INTO app_meta (key, value) VALUES ('lexicon_revision', '1')
            ON CONFLICT(key) DO UPDATE
            SET value = CAST(CAST(app_meta.value AS INTEGER) + 1 AS TEXT)
        """
        select_sql = "SELECT value FROM app_meta WHERE key = 'lexicon_revision'"
        if self.storage_backend == "postgres":
            with conn.cursor() as cur:
                cur.execute(upsert_sql)
                cur.execute(select_sql)
                row = cur.fetchone()
        else:
            conn.execute(upsert_sql)
            row = conn.execute(select_sql).fetchone()
        return int(row["value"]) if row is not None else 1

    def _record_tombstone(self, conn: Any, entity_type: str, item_key: str, deleted_by: str = "") -> None:
        sql = self._sql(
            """
            INSERT INTO deleted_seeds (entity_type, item_key, deleted_by, deleted_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(entity_type, item_key) DO UPDATE SET
                deleted_by = excluded.deleted_by,
                deleted_at = excluded.deleted_at
            """
        )
        params = (entity_type, item_key, deleted_by.strip(), _utc_now_iso())
        if self.storage_backend == "postgres":
            with conn.cursor() as cur:
                cur.execute(sql, params)
        else:
            conn.execute(sql, params)

    def _clear_tombstone(self, conn: Any, entity_type: str, item_key: str) -> None:
        sql = self._sql("DELETE FROM deleted_seeds WHERE entity_type = ? AND item_key = ?")
        if self.storage_backend == "postgres":
            with conn.cursor() as cur:
                cur.execute(sql, (entity_type, item_key))
        else:
            conn.execute(sql, (entity_type, item_key))

    def _clear_tombstones_bulk(self, conn: Any, entity_type: str, item_keys: list[str]) -> None:
        if not item_keys:
            return
        sql = self._sql("DELETE FROM deleted_seeds WHERE entity_type = ? AND item_key = ?")
        params = [(entity_type, key) for key in item_keys]
        if self.storage_backend == "postgres":
            with conn.cursor() as cur:
                cur.executemany(sql, params)
        else:
            conn.executemany(sql, params)

    def _load_tombstone_sets(self, conn: Any) -> tuple[set[str], set[str], set[str]]:
        sql = "SELECT entity_type, item_key FROM deleted_seeds"
        if self.storage_backend == "postgres":
            with conn.cursor() as cur:
                cur.execute(sql)
                rows = list(cur.fetchall())
        else:
            rows = list(conn.execute(sql).fetchall())
        del_lex: set[str] = set()
        del_pref: set[str] = set()
        del_suff: set[str] = set()
        for r in rows:
            etype = r["entity_type"]
            key = r["item_key"]
            if etype == "lexicon":
                del_lex.add(key)
            elif etype == "prefix":
                del_pref.add(key)
            elif etype == "suffix":
                del_suff.add(key)
        return del_lex, del_pref, del_suff

    def seed_defaults(self, force: bool = False) -> bool:
        """Populate default lexicon entries, prefixes, and suffixes idempotently.

        Uses ``app_meta['seed_hash']`` to skip redundant cold-start writes when the
        seed files have not changed, and honors ``deleted_seeds`` tombstones so
        deleted seed rows do not resurrect on re-seed. Returns ``True`` if seeding
        ran, ``False`` if skipped.
        """
        current_hash = _compute_seed_hash(self.lexicon_json_path, self.affix_json_path)
        if not force and self._get_meta("seed_hash") == current_hash and self.count_lexicon() > 0:
            self.revision = self.get_lexicon_revision()
            return False

        seed_records = _load_seed_lexicon(self.lexicon_json_path)
        seed_prefixes, seed_suffixes = _load_seed_affixes(self.affix_json_path)

        all_lex_rows = [
            (
                normalize_bengali(r["bn_word"]),
                r["pa_clean"],
                r.get("pa_vocalized") or r["pa_clean"],
                r.get("ipa", ""),
                r.get("category", "loanword"),
                int(r.get("allow_suffix_split", True)),
                int(r.get("priority", 20)),
                canonicalize_bn_variants(r["bn_word"]),
                r.get("origin", "unknown"),
            )
            for r in seed_records
        ]
        all_origin_rows = [
            (r.get("origin", "unknown"), normalize_bengali(r["bn_word"]))
            for r in seed_records
            if r.get("origin")
        ]
        all_prefix_rows = [(normalize_bengali(p), pa, voc) for p, pa, voc in seed_prefixes]
        all_suffix_rows = [(normalize_bengali(s), pa, voc) for s, pa, voc in seed_suffixes]

        if self.storage_backend == "postgres":
            def _pg_seed(conn: Any) -> int:
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_advisory_xact_lock(7240982)")
                del_lex, del_pref, del_suff = self._load_tombstone_sets(conn)
                lex_rows = [row for row in all_lex_rows if row[0] not in del_lex]
                origin_rows = [row for row in all_origin_rows if row[1] not in del_lex]
                queue_cleanup_rows = [(row[0],) for row in lex_rows]
                prefix_rows = [row for row in all_prefix_rows if row[0] not in del_pref]
                suffix_rows = [row for row in all_suffix_rows if row[0] not in del_suff]
                with conn.cursor() as cur:
                    if lex_rows:
                        cur.executemany(
                            """
                            INSERT INTO lexicon_entries
                                (bn_word, pa_clean, pa_vocalized, ipa, category,
                                 allow_suffix_split, priority, bn_canonical, origin)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (bn_word) DO NOTHING
                            """,
                            lex_rows,
                        )
                    if origin_rows:
                        cur.executemany(
                            """
                            UPDATE lexicon_entries
                            SET origin = %s
                            WHERE bn_word = %s AND origin = 'unknown'
                            """,
                            origin_rows,
                        )
                    if queue_cleanup_rows:
                        cur.executemany(
                            "DELETE FROM review_queue WHERE bn_word = %s",
                            queue_cleanup_rows,
                        )
                    if prefix_rows:
                        cur.executemany(
                            """
                            INSERT INTO prefix_rules
                                (bn_prefix, pa_prefix, pa_vocalized_prefix)
                            VALUES (%s, %s, %s)
                            ON CONFLICT (bn_prefix) DO NOTHING
                            """,
                            prefix_rows,
                        )
                    if suffix_rows:
                        cur.executemany(
                            """
                            INSERT INTO suffix_rules
                                (bn_suffix, pa_suffix, pa_vocalized_suffix)
                            VALUES (%s, %s, %s)
                            ON CONFLICT (bn_suffix) DO NOTHING
                            """,
                            suffix_rows,
                        )
                    cur.execute(
                        """
                        INSERT INTO app_meta (key, value) VALUES (%s, %s)
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                        """,
                        ("seed_hash", current_hash),
                    )
                return self._bump_lexicon_revision(conn)

            self.revision = int(self._run_write(_pg_seed))
        else:
            def _sqlite_seed(conn: sqlite3.Connection) -> int:
                del_lex, del_pref, del_suff = self._load_tombstone_sets(conn)
                lex_rows = [row for row in all_lex_rows if row[0] not in del_lex]
                origin_rows = [row for row in all_origin_rows if row[1] not in del_lex]
                queue_cleanup_rows = [(row[0],) for row in lex_rows]
                prefix_rows = [row for row in all_prefix_rows if row[0] not in del_pref]
                suffix_rows = [row for row in all_suffix_rows if row[0] not in del_suff]
                if lex_rows:
                    conn.executemany(
                        """
                        INSERT OR IGNORE INTO lexicon_entries
                            (bn_word, pa_clean, pa_vocalized, ipa, category,
                             allow_suffix_split, priority, bn_canonical, origin)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        lex_rows,
                    )
                if origin_rows:
                    conn.executemany(
                        """
                        UPDATE lexicon_entries
                        SET origin = ?
                        WHERE bn_word = ? AND origin = 'unknown'
                        """,
                        origin_rows,
                    )
                if queue_cleanup_rows:
                    conn.executemany(
                        "DELETE FROM review_queue WHERE bn_word = ?",
                        queue_cleanup_rows,
                    )
                if prefix_rows:
                    conn.executemany(
                        """
                        INSERT OR IGNORE INTO prefix_rules
                            (bn_prefix, pa_prefix, pa_vocalized_prefix)
                        VALUES (?, ?, ?)
                        """,
                        prefix_rows,
                    )
                if suffix_rows:
                    conn.executemany(
                        """
                        INSERT OR IGNORE INTO suffix_rules
                            (bn_suffix, pa_suffix, pa_vocalized_suffix)
                        VALUES (?, ?, ?)
                        """,
                        suffix_rows,
                    )
                conn.execute(
                    """
                    INSERT INTO app_meta (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    ("seed_hash", current_hash),
                )
                return self._bump_lexicon_revision(conn)

            self.revision = int(self._run_write(_sqlite_seed))

        return True

    def get_lexicon_entry(self, bn_word: str) -> LexiconEntry | None:
        """Look up a word by exact ``bn_word`` first, then by variant-folded ``bn_canonical``."""
        norm = normalize_bengali(bn_word)
        row = self._execute_fetchone(
            """
            SELECT id, bn_word, pa_clean, pa_vocalized, ipa, category,
                   allow_suffix_split, priority, bn_canonical, origin,
                   updated_by, updated_at
            FROM lexicon_entries
            WHERE bn_word = ?
            """,
            (norm,),
        )
        if row is not None:
            return _row_to_entry(row)

        canonical = canonicalize_bn_variants(norm)
        row = self._execute_fetchone(
            """
            SELECT id, bn_word, pa_clean, pa_vocalized, ipa, category,
                   allow_suffix_split, priority, bn_canonical, origin,
                   updated_by, updated_at
            FROM lexicon_entries
            WHERE bn_canonical = ?
            ORDER BY priority DESC, id ASC
            LIMIT 1
            """,
            (canonical,),
        )
        return _row_to_entry(row) if row is not None else None

    def get_all_lexicon_maps(
        self,
    ) -> tuple[dict[str, LexiconEntry], dict[str, LexiconEntry]]:
        """Load exact and variant-folded lexicon dictionaries for fast batch lookups."""
        rows = self._execute_fetchall(
            """
            SELECT id, bn_word, pa_clean, pa_vocalized, ipa, category,
                   allow_suffix_split, priority, bn_canonical, origin,
                   updated_by, updated_at
            FROM lexicon_entries
            ORDER BY priority DESC, id ASC
            """
        )
        exact_map: dict[str, LexiconEntry] = {}
        canonical_map: dict[str, LexiconEntry] = {}
        for r in rows:
            entry = _row_to_entry(r)
            exact_map[entry.bn_word] = entry
            if entry.bn_canonical and entry.bn_canonical not in canonical_map:
                canonical_map[entry.bn_canonical] = entry
        return exact_map, canonical_map

    def get_all_lexicon_map(self) -> dict[str, LexiconEntry]:
        """Backwards-compatible exact lexicon dictionary helper."""
        exact_map, _ = self.get_all_lexicon_maps()
        return exact_map

    def get_phrases(self) -> list[LexiconEntry]:
        """Return all multi-word lexicon entries sorted by descending length & priority."""
        rows = self._execute_fetchall(
            """
            SELECT id, bn_word, pa_clean, pa_vocalized, ipa, category,
                   allow_suffix_split, priority, bn_canonical, origin,
                   updated_by, updated_at
            FROM lexicon_entries
            WHERE bn_word LIKE '% %'
            ORDER BY LENGTH(bn_word) DESC, priority DESC
            """
        )
        return [_row_to_entry(r) for r in rows]

    def get_prefix_rules(self) -> list[PrefixRule]:
        """Return prefix rules ordered by descending Bengali prefix length."""
        rows = self._execute_fetchall(
            """
            SELECT id, bn_prefix, pa_prefix, pa_vocalized_prefix
            FROM prefix_rules
            ORDER BY LENGTH(bn_prefix) DESC, id ASC
            """
        )
        return [
            PrefixRule(
                id=r["id"],
                bn_prefix=r["bn_prefix"],
                pa_prefix=r["pa_prefix"],
                pa_vocalized_prefix=r["pa_vocalized_prefix"],
            )
            for r in rows
        ]

    def get_suffix_rules(self) -> list[SuffixRule]:
        """Return suffix rules ordered by descending Bengali suffix length."""
        rows = self._execute_fetchall(
            """
            SELECT id, bn_suffix, pa_suffix, pa_vocalized_suffix
            FROM suffix_rules
            ORDER BY LENGTH(bn_suffix) DESC, id ASC
            """
        )
        return [
            SuffixRule(
                id=r["id"],
                bn_suffix=r["bn_suffix"],
                pa_suffix=r["pa_suffix"],
                pa_vocalized_suffix=r["pa_vocalized_suffix"],
            )
            for r in rows
        ]

    def upsert_lexicon_entry(
        self,
        bn_word: str,
        pa_clean: str,
        pa_vocalized: str | None = None,
        ipa: str = "",
        category: str = "custom",
        allow_suffix_split: bool = True,
        priority: int = 80,
        origin: str = "custom",
        updated_by: str = "",
    ) -> LexiconEntry:
        """Insert or update a lexicon override, clear its tombstone, and bump revision."""
        norm = normalize_bengali(bn_word.strip())
        canonical = canonicalize_bn_variants(norm)
        voc = pa_vocalized.strip() if pa_vocalized and pa_vocalized.strip() else pa_clean.strip()
        clean_origin = (origin or "custom").strip().lower()
        now_iso = _utc_now_iso()
        actor = (updated_by or "").strip()
        params = (
            norm,
            pa_clean.strip(),
            voc,
            ipa.strip(),
            category,
            int(allow_suffix_split),
            priority,
            canonical,
            clean_origin,
            actor,
            now_iso,
        )
        upsert_sql = self._sql(
            """
            INSERT INTO lexicon_entries
                (bn_word, pa_clean, pa_vocalized, ipa, category,
                 allow_suffix_split, priority, bn_canonical, origin,
                 updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(bn_word) DO UPDATE SET
                pa_clean = excluded.pa_clean,
                pa_vocalized = excluded.pa_vocalized,
                ipa = CASE WHEN excluded.ipa != '' THEN excluded.ipa ELSE lexicon_entries.ipa END,
                category = excluded.category,
                allow_suffix_split = excluded.allow_suffix_split,
                priority = excluded.priority,
                bn_canonical = excluded.bn_canonical,
                origin = excluded.origin,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """
        )
        del_sql = self._sql("DELETE FROM review_queue WHERE bn_word = ?")

        def _do_upsert(conn: Any) -> int:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(upsert_sql, params)
                    cur.execute(del_sql, (norm,))
            else:
                conn.execute(upsert_sql, params)
                conn.execute(del_sql, (norm,))
            self._clear_tombstone(conn, "lexicon", norm)
            return self._bump_lexicon_revision(conn)

        self.revision = int(self._run_write(_do_upsert))
        entry = self.get_lexicon_entry(norm)
        assert entry is not None
        return entry

    def update_lexicon_entry_by_id(
        self,
        entry_id: int,
        *,
        bn_word: str,
        pa_clean: str,
        pa_vocalized: str | None,
        ipa: str,
        category: str,
        origin: str,
        allow_suffix_split: bool,
        updated_by: str = "",
    ) -> LexiconEntry | None:
        """Update a lexicon entry by primary key ``id``, supporting word renames cleanly."""
        norm = normalize_bengali(bn_word.strip())
        canonical = canonicalize_bn_variants(norm)
        voc = pa_vocalized.strip() if pa_vocalized and pa_vocalized.strip() else pa_clean.strip()
        clean_origin = (origin or "custom").strip().lower()
        clean_cat = (category or "custom").strip() or "custom"
        clean_ipa = (ipa or "").strip()
        clean_pa = pa_clean.strip()
        actor = (updated_by or "").strip()
        now_iso = _utc_now_iso()

        select_sql = self._sql(
            "SELECT bn_word FROM lexicon_entries WHERE id = ?"
        )
        update_sql = self._sql(
            """
            UPDATE lexicon_entries
            SET bn_word = ?,
                pa_clean = ?,
                pa_vocalized = ?,
                ipa = ?,
                category = ?,
                origin = ?,
                allow_suffix_split = ?,
                bn_canonical = ?,
                updated_by = ?,
                updated_at = ?
            WHERE id = ?
            """
        )
        del_queue_sql = self._sql("DELETE FROM review_queue WHERE bn_word = ?")

        def _do_update(conn: Any) -> int | None:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(select_sql, (entry_id,))
                    existing = cur.fetchone()
                    if existing is None:
                        return None
                    old_norm = existing["bn_word"]
                    cur.execute(
                        update_sql,
                        (
                            norm,
                            clean_pa,
                            voc,
                            clean_ipa,
                            clean_cat,
                            clean_origin,
                            int(allow_suffix_split),
                            canonical,
                            actor,
                            now_iso,
                            entry_id,
                        ),
                    )
                    cur.execute(del_queue_sql, (norm,))
            else:
                existing = conn.execute(select_sql, (entry_id,)).fetchone()
                if existing is None:
                    return None
                old_norm = existing["bn_word"]
                conn.execute(
                    update_sql,
                    (
                        norm,
                        clean_pa,
                        voc,
                        clean_ipa,
                        clean_cat,
                        clean_origin,
                        int(allow_suffix_split),
                        canonical,
                        actor,
                        now_iso,
                        entry_id,
                    ),
                )
                conn.execute(del_queue_sql, (norm,))

            self._clear_tombstone(conn, "lexicon", norm)
            if old_norm != norm:
                self._record_tombstone(conn, "lexicon", old_norm, deleted_by=actor)
            return self._bump_lexicon_revision(conn)

        new_rev = self._run_write(_do_update)
        if new_rev is None:
            return None
        self.revision = int(new_rev)
        row = self._execute_fetchone(
            """
            SELECT id, bn_word, pa_clean, pa_vocalized, ipa, category,
                   allow_suffix_split, priority, bn_canonical, origin,
                   updated_by, updated_at
            FROM lexicon_entries
            WHERE id = ?
            """,
            (entry_id,),
        )
        return _row_to_entry(row) if row is not None else None

    def bulk_upsert_lexicon_entries(
        self,
        entries: list[dict[str, Any]],
        updated_by: str = "",
    ) -> int:
        """Bulk upsert a list of lexicon dicts in a single transaction."""
        upsert_sql = self._sql(
            """
            INSERT INTO lexicon_entries
                (bn_word, pa_clean, pa_vocalized, ipa, category,
                 allow_suffix_split, priority, bn_canonical, origin,
                 updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(bn_word) DO UPDATE SET
                pa_clean = excluded.pa_clean,
                pa_vocalized = excluded.pa_vocalized,
                ipa = CASE WHEN excluded.ipa != '' THEN excluded.ipa ELSE lexicon_entries.ipa END,
                category = excluded.category,
                allow_suffix_split = excluded.allow_suffix_split,
                priority = excluded.priority,
                bn_canonical = excluded.bn_canonical,
                origin = excluded.origin,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """
        )
        del_sql = self._sql("DELETE FROM review_queue WHERE bn_word = ?")
        now_iso = _utc_now_iso()
        actor = (updated_by or "").strip()
        prepared: list[tuple[Any, ...]] = []
        for item in entries:
            bn = str(item.get("bn_word", "")).strip()
            pa_clean = str(item.get("pa_clean", "")).strip()
            if not bn or not pa_clean:
                continue
            norm = normalize_bengali(bn)
            canonical = canonicalize_bn_variants(norm)
            pa_voc = str(item.get("pa_vocalized") or pa_clean).strip()
            ipa = str(item.get("ipa", "")).strip()
            category = str(item.get("category", "loanword")).strip() or "loanword"
            origin = str(item.get("origin", "custom")).strip().lower() or "custom"
            allow_split = int(bool(item.get("allow_suffix_split", True)))
            priority = int(item.get("priority", 40))
            prepared.append(
                (
                    norm,
                    pa_clean,
                    pa_voc,
                    ipa,
                    category,
                    allow_split,
                    priority,
                    canonical,
                    origin,
                    actor,
                    now_iso,
                )
            )

        if not prepared:
            return 0

        keys = [row[0] for row in prepared]

        def _do_bulk(conn: Any) -> int:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.executemany(upsert_sql, prepared)
                    cur.executemany(del_sql, [(k,) for k in keys])
            else:
                conn.executemany(upsert_sql, prepared)
                conn.executemany(del_sql, [(k,) for k in keys])
            self._clear_tombstones_bulk(conn, "lexicon", keys)
            return self._bump_lexicon_revision(conn)

        self.revision = int(self._run_write(_do_bulk))
        return len(prepared)

    def list_lexicon_entries(
        self,
        query: str | None = None,
        origin: str | None = None,
    ) -> list[LexiconEntry]:
        """List lexicon entries with optional search query and origin filter."""
        clauses: list[str] = []
        params: list[Any] = []

        if origin and origin.strip() and origin.strip().lower() != "all":
            clauses.append("LOWER(origin) = LOWER(?)")
            params.append(origin.strip())

        if query and query.strip():
            q_raw = query.strip()
            q_norm = normalize_bengali(q_raw)
            q_canon = canonicalize_bn_variants(q_raw)
            clauses.append(
                "(bn_word LIKE ? OR bn_canonical LIKE ? OR pa_clean LIKE ? "
                "OR pa_vocalized LIKE ? OR LOWER(ipa) LIKE LOWER(?) "
                "OR LOWER(category) LIKE LOWER(?) OR LOWER(origin) LIKE LOWER(?))"
            )
            params.extend(
                [
                    f"%{q_norm}%",
                    f"%{q_canon}%",
                    f"%{q_raw}%",
                    f"%{q_raw}%",
                    f"%{q_raw}%",
                    f"%{q_raw}%",
                    f"%{q_raw}%",
                ]
            )

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._execute_fetchall(
            f"""
            SELECT id, bn_word, pa_clean, pa_vocalized, ipa, category,
                   allow_suffix_split, priority, bn_canonical, origin,
                   updated_by, updated_at
            FROM lexicon_entries
            {where_sql}
            ORDER BY priority DESC, bn_word ASC
            """,
            tuple(params),
        )
        return [_row_to_entry(r) for r in rows]

    def delete_lexicon_entry(self, bn_word: str, deleted_by: str = "") -> bool:
        """Delete an entry from ``lexicon_entries``, record a tombstone, and bump revision."""
        norm = normalize_bengali(bn_word.strip())
        sql = self._sql("DELETE FROM lexicon_entries WHERE bn_word = ?")

        def _do_delete(conn: Any) -> int | None:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, (norm,))
                    deleted = cur.rowcount > 0
            else:
                cursor = conn.execute(sql, (norm,))
                deleted = cursor.rowcount > 0
            if not deleted:
                return None
            self._record_tombstone(conn, "lexicon", norm, deleted_by=deleted_by)
            return self._bump_lexicon_revision(conn)

        new_rev = self._run_write(_do_delete)
        if new_rev is None:
            return False
        self.revision = int(new_rev)
        return True

    def upsert_prefix_rule(
        self,
        bn_prefix: str,
        pa_prefix: str,
        pa_vocalized_prefix: str,
        updated_by: str = "",
    ) -> PrefixRule:
        """Insert or update a prefix rule, clear its tombstone, and bump revision."""
        del updated_by  # Reserved for audit callers in higher layers.
        norm = normalize_bengali(bn_prefix.strip())
        clean_pa = pa_prefix.strip()
        voc_pa = pa_vocalized_prefix.strip() if pa_vocalized_prefix and pa_vocalized_prefix.strip() else clean_pa
        if not norm or not clean_pa:
            raise ValueError("bn_prefix and pa_prefix must be non-empty")
        upsert_sql = self._sql(
            """
            INSERT INTO prefix_rules (bn_prefix, pa_prefix, pa_vocalized_prefix)
            VALUES (?, ?, ?)
            ON CONFLICT(bn_prefix) DO UPDATE SET
                pa_prefix = excluded.pa_prefix,
                pa_vocalized_prefix = excluded.pa_vocalized_prefix
            """
        )

        def _do_upsert(conn: Any) -> int:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(upsert_sql, (norm, clean_pa, voc_pa))
            else:
                conn.execute(upsert_sql, (norm, clean_pa, voc_pa))
            self._clear_tombstone(conn, "prefix", norm)
            return self._bump_lexicon_revision(conn)

        self.revision = int(self._run_write(_do_upsert))
        row = self._execute_fetchone(
            "SELECT id, bn_prefix, pa_prefix, pa_vocalized_prefix FROM prefix_rules WHERE bn_prefix = ?",
            (norm,),
        )
        assert row is not None
        return PrefixRule(
            id=row["id"],
            bn_prefix=row["bn_prefix"],
            pa_prefix=row["pa_prefix"],
            pa_vocalized_prefix=row["pa_vocalized_prefix"],
        )

    def delete_prefix_rule(self, bn_prefix: str, deleted_by: str = "") -> bool:
        """Delete a prefix rule, record a tombstone, and bump revision."""
        norm = normalize_bengali(bn_prefix.strip())
        sql = self._sql("DELETE FROM prefix_rules WHERE bn_prefix = ?")

        def _do_delete(conn: Any) -> int | None:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, (norm,))
                    deleted = cur.rowcount > 0
            else:
                cursor = conn.execute(sql, (norm,))
                deleted = cursor.rowcount > 0
            if not deleted:
                return None
            self._record_tombstone(conn, "prefix", norm, deleted_by=deleted_by)
            return self._bump_lexicon_revision(conn)

        new_rev = self._run_write(_do_delete)
        if new_rev is None:
            return False
        self.revision = int(new_rev)
        return True

    def upsert_suffix_rule(
        self,
        bn_suffix: str,
        pa_suffix: str,
        pa_vocalized_suffix: str,
        updated_by: str = "",
    ) -> SuffixRule:
        """Insert or update a suffix rule, clear its tombstone, and bump revision."""
        del updated_by  # Reserved for audit callers in higher layers.
        norm = normalize_bengali(bn_suffix.strip())
        clean_pa = pa_suffix.strip()
        voc_pa = pa_vocalized_suffix.strip() if pa_vocalized_suffix and pa_vocalized_suffix.strip() else clean_pa
        if not norm or not clean_pa:
            raise ValueError("bn_suffix and pa_suffix must be non-empty")
        upsert_sql = self._sql(
            """
            INSERT INTO suffix_rules (bn_suffix, pa_suffix, pa_vocalized_suffix)
            VALUES (?, ?, ?)
            ON CONFLICT(bn_suffix) DO UPDATE SET
                pa_suffix = excluded.pa_suffix,
                pa_vocalized_suffix = excluded.pa_vocalized_suffix
            """
        )

        def _do_upsert(conn: Any) -> int:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(upsert_sql, (norm, clean_pa, voc_pa))
            else:
                conn.execute(upsert_sql, (norm, clean_pa, voc_pa))
            self._clear_tombstone(conn, "suffix", norm)
            return self._bump_lexicon_revision(conn)

        self.revision = int(self._run_write(_do_upsert))
        row = self._execute_fetchone(
            "SELECT id, bn_suffix, pa_suffix, pa_vocalized_suffix FROM suffix_rules WHERE bn_suffix = ?",
            (norm,),
        )
        assert row is not None
        return SuffixRule(
            id=row["id"],
            bn_suffix=row["bn_suffix"],
            pa_suffix=row["pa_suffix"],
            pa_vocalized_suffix=row["pa_vocalized_suffix"],
        )

    def delete_suffix_rule(self, bn_suffix: str, deleted_by: str = "") -> bool:
        """Delete a suffix rule, record a tombstone, and bump revision."""
        norm = normalize_bengali(bn_suffix.strip())
        sql = self._sql("DELETE FROM suffix_rules WHERE bn_suffix = ?")

        def _do_delete(conn: Any) -> int | None:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, (norm,))
                    deleted = cur.rowcount > 0
            else:
                cursor = conn.execute(sql, (norm,))
                deleted = cursor.rowcount > 0
            if not deleted:
                return None
            self._record_tombstone(conn, "suffix", norm, deleted_by=deleted_by)
            return self._bump_lexicon_revision(conn)

        new_rev = self._run_write(_do_delete)
        if new_rev is None:
            return False
        self.revision = int(new_rev)
        return True

    def delete_review_word(self, bn_word: str) -> bool:
        """Remove a single word from ``review_queue``. Returns True if deleted."""
        norm = normalize_bengali(bn_word.strip())
        sql = self._sql("DELETE FROM review_queue WHERE bn_word = ?")

        def _do_delete(conn: Any) -> bool:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, (norm,))
                    return cur.rowcount > 0
            cursor = conn.execute(sql, (norm,))
            return cursor.rowcount > 0

        return bool(self._run_write(_do_delete))

    def clear_review_queue(self) -> int:
        """Delete all rows from ``review_queue`` and return the number removed."""

        def _do_clear(conn: Any) -> int:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM review_queue")
                    return max(0, int(cur.rowcount or 0))
            cursor = conn.execute("DELETE FROM review_queue")
            return max(0, int(cursor.rowcount or 0))

        return int(self._run_write(_do_clear))

    def get_seed_diff(self) -> dict[str, Any]:
        """Compute added, modified, and deleted lexicon and affix rows versus seed JSON."""
        seed_lex_raw = _load_seed_lexicon(self.lexicon_json_path)
        seed_lex: dict[str, dict[str, Any]] = {}
        for r in seed_lex_raw:
            norm = normalize_bengali(r["bn_word"])
            seed_lex[norm] = {
                "bn_word": norm,
                "pa_clean": r["pa_clean"],
                "pa_vocalized": r.get("pa_vocalized") or r["pa_clean"],
                "ipa": r.get("ipa", ""),
                "origin": (r.get("origin") or "unknown").strip().lower(),
                "category": r.get("category", "loanword"),
                "allow_suffix_split": bool(r.get("allow_suffix_split", True)),
                "priority": int(r.get("priority", 20)),
            }

        db_lex_entries = self.list_lexicon_entries()
        db_lex: dict[str, dict[str, Any]] = {
            e.bn_word: {
                "bn_word": e.bn_word,
                "pa_clean": e.pa_clean,
                "pa_vocalized": e.pa_vocalized,
                "ipa": e.ipa,
                "origin": (e.origin or "unknown").strip().lower(),
                "category": e.category,
                "allow_suffix_split": bool(e.allow_suffix_split),
                "priority": int(e.priority),
            }
            for e in db_lex_entries
        }

        lex_added = sorted(
            [rec for key, rec in db_lex.items() if key not in seed_lex],
            key=lambda x: (-x["priority"], x["bn_word"]),
        )
        lex_modified = sorted(
            [
                rec
                for key, rec in db_lex.items()
                if key in seed_lex and rec != seed_lex[key]
            ],
            key=lambda x: (-x["priority"], x["bn_word"]),
        )
        lex_deleted = sorted(
            [rec for key, rec in seed_lex.items() if key not in db_lex],
            key=lambda x: (-x["priority"], x["bn_word"]),
        )

        seed_pref_raw, seed_suff_raw = _load_seed_affixes(self.affix_json_path)
        seed_pref = {
            normalize_bengali(p): {
                "bn_prefix": normalize_bengali(p),
                "pa_prefix": pa,
                "pa_vocalized_prefix": voc,
            }
            for p, pa, voc in seed_pref_raw
        }
        db_pref = {
            r.bn_prefix: {
                "bn_prefix": r.bn_prefix,
                "pa_prefix": r.pa_prefix,
                "pa_vocalized_prefix": r.pa_vocalized_prefix,
            }
            for r in self.get_prefix_rules()
        }
        pref_added = sorted(
            [rec for key, rec in db_pref.items() if key not in seed_pref],
            key=lambda x: (-len(x["bn_prefix"]), x["bn_prefix"]),
        )
        pref_modified = sorted(
            [rec for key, rec in db_pref.items() if key in seed_pref and rec != seed_pref[key]],
            key=lambda x: (-len(x["bn_prefix"]), x["bn_prefix"]),
        )
        pref_deleted = sorted(
            [rec for key, rec in seed_pref.items() if key not in db_pref],
            key=lambda x: (-len(x["bn_prefix"]), x["bn_prefix"]),
        )

        seed_suff = {
            normalize_bengali(s): {
                "bn_suffix": normalize_bengali(s),
                "pa_suffix": pa,
                "pa_vocalized_suffix": voc,
            }
            for s, pa, voc in seed_suff_raw
        }
        db_suff = {
            r.bn_suffix: {
                "bn_suffix": r.bn_suffix,
                "pa_suffix": r.pa_suffix,
                "pa_vocalized_suffix": r.pa_vocalized_suffix,
            }
            for r in self.get_suffix_rules()
        }
        suff_added = sorted(
            [rec for key, rec in db_suff.items() if key not in seed_suff],
            key=lambda x: (-len(x["bn_suffix"]), x["bn_suffix"]),
        )
        suff_modified = sorted(
            [rec for key, rec in db_suff.items() if key in seed_suff and rec != seed_suff[key]],
            key=lambda x: (-len(x["bn_suffix"]), x["bn_suffix"]),
        )
        suff_deleted = sorted(
            [rec for key, rec in seed_suff.items() if key not in db_suff],
            key=lambda x: (-len(x["bn_suffix"]), x["bn_suffix"]),
        )

        return {
            "lexicon": {
                "added": lex_added,
                "modified": lex_modified,
                "deleted": lex_deleted,
            },
            "prefixes": {
                "added": pref_added,
                "modified": pref_modified,
                "deleted": pref_deleted,
            },
            "suffixes": {
                "added": suff_added,
                "modified": suff_modified,
                "deleted": suff_deleted,
            },
        }

    def log_review_word(
        self,
        bn_word: str,
        auto_output: str,
        ipa_guess: str,
        sample_sentence: str = "",
    ) -> None:
        """Record or increment a G2P fallback word in ``review_queue``."""
        norm = normalize_bengali(bn_word)
        snippet = sample_sentence.strip()[:280]
        sql = self._sql(
            """
            INSERT INTO review_queue (bn_word, auto_output, ipa_guess, seen_count, sample_sentence)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(bn_word) DO UPDATE SET
                auto_output = excluded.auto_output,
                ipa_guess = excluded.ipa_guess,
                seen_count = review_queue.seen_count + 1,
                sample_sentence = CASE
                    WHEN review_queue.sample_sentence = '' THEN excluded.sample_sentence
                    ELSE review_queue.sample_sentence
                END
            """
        )

        def _do_log(conn: Any) -> None:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, (norm, auto_output, ipa_guess, snippet))
            else:
                conn.execute(sql, (norm, auto_output, ipa_guess, snippet))

        self._run_write(_do_log)

    def get_review_queue(self, limit: int = 50) -> list[ReviewItem]:
        """Return review_queue rows ordered by highest ``seen_count``."""
        rows = self._execute_fetchall(
            """
            SELECT bn_word, auto_output, ipa_guess, seen_count, sample_sentence
            FROM review_queue
            ORDER BY seen_count DESC, bn_word ASC
            LIMIT ?
            """,
            (limit,),
        )
        return [
            ReviewItem(
                bn_word=r["bn_word"],
                auto_output=r["auto_output"],
                ipa_guess=r["ipa_guess"],
                seen_count=r["seen_count"],
                sample_sentence=r["sample_sentence"],
            )
            for r in rows
        ]

    def count_lexicon(self) -> int:
        row = self._execute_fetchone("SELECT COUNT(*) AS cnt FROM lexicon_entries")
        return int(row["cnt"]) if row is not None else 0

    def count_review_queue(self) -> int:
        row = self._execute_fetchone("SELECT COUNT(*) AS cnt FROM review_queue")
        return int(row["cnt"]) if row is not None else 0
