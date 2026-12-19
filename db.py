"""Dual-backend exception database for the Dobhashi transliteration engine.

Supports:
- **SQLite** (local dev, CLI, tests, and Vercel ``/tmp`` fallback)
- **PostgreSQL** (Neon Postgres via ``DATABASE_URL`` / ``DATABASE_URL_POOLED`` on Vercel)

Manages five tables:
1. ``lexicon_entries`` — Curated Arabic/Persian roots, phrases, and irregulars
   (indexed by exact ``bn_word`` and variant-folded ``bn_canonical``).
2. ``prefix_rules`` — Productive Perso-Arabic prefixes (বে-, বদ-, না-, গর-, লা-...).
3. ``suffix_rules`` — Bengali inflectional & derivational suffixes ordered by length.
4. ``review_queue`` — Auto-logged unseen words that fell through to G2P fallback.
5. ``app_meta`` — Key/value metadata storing ``seed_hash`` to skip redundant cold-start seeding.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from dataclasses import dataclass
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


def _compute_seed_hash(json_path: Path = DEFAULT_LEXICON_JSON) -> str:
    """Deterministic SHA-256 fingerprint of lexicon JSON + prefix/suffix seeds."""
    hasher = hashlib.sha256()
    if json_path.exists():
        hasher.update(json_path.read_bytes())
    else:
        hasher.update(json.dumps(FALLBACK_SEED_LEXICON, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    hasher.update(json.dumps(SEED_PREFIXES, ensure_ascii=False).encode("utf-8"))
    hasher.update(json.dumps(SEED_SUFFIXES, ensure_ascii=False).encode("utf-8"))
    return hasher.hexdigest()


def _row_to_entry(row: Any) -> LexiconEntry:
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
    )


class DobhashiDB:
    """Thread-safe dual-backend (SQLite / PostgreSQL) wrapper for lexicon, affixes, and queue."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        check_same_thread: bool = False,
        lexicon_json_path: Path = DEFAULT_LEXICON_JSON,
        database_url: str | None = None,
    ) -> None:
        backend, target = resolve_storage_config(db_path=db_path, database_url=database_url)
        self.storage_backend: str = backend
        self.db_path: str = target
        self.lexicon_json_path = lexicon_json_path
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
                    origin TEXT NOT NULL DEFAULT 'unknown'
                );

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
                    origin TEXT NOT NULL DEFAULT 'unknown'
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

    def seed_defaults(self, force: bool = False) -> bool:
        """Populate default lexicon entries, prefixes, and suffixes idempotently.

        Uses ``app_meta['seed_hash']`` to skip redundant cold-start writes when the
        seed files have not changed. Returns ``True`` if seeding ran, ``False`` if skipped.
        """
        current_hash = _compute_seed_hash(self.lexicon_json_path)
        if not force and self._get_meta("seed_hash") == current_hash and self.count_lexicon() > 0:
            return False

        seed_records = _load_seed_lexicon(self.lexicon_json_path)
        lex_rows = [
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
        origin_rows = [
            (r.get("origin", "unknown"), normalize_bengali(r["bn_word"]))
            for r in seed_records
            if r.get("origin")
        ]
        queue_cleanup_rows = [(normalize_bengali(r["bn_word"]),) for r in seed_records]
        prefix_rows = [(normalize_bengali(p), pa, voc) for p, pa, voc in SEED_PREFIXES]
        suffix_rows = [(normalize_bengali(s), pa, voc) for s, pa, voc in SEED_SUFFIXES]

        if self.storage_backend == "postgres":
            def _pg_seed(conn: Any) -> None:
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_advisory_xact_lock(7240982)")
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
                    cur.executemany(
                        """
                        UPDATE lexicon_entries
                        SET origin = %s
                        WHERE bn_word = %s AND origin = 'unknown'
                        """,
                        origin_rows,
                    )
                    cur.executemany(
                        "DELETE FROM review_queue WHERE bn_word = %s",
                        queue_cleanup_rows,
                    )
                    cur.executemany(
                        """
                        INSERT INTO prefix_rules
                            (bn_prefix, pa_prefix, pa_vocalized_prefix)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (bn_prefix) DO NOTHING
                        """,
                        prefix_rows,
                    )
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

            self._run_write(_pg_seed)
        else:
            def _sqlite_seed(conn: sqlite3.Connection) -> None:
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO lexicon_entries
                        (bn_word, pa_clean, pa_vocalized, ipa, category,
                         allow_suffix_split, priority, bn_canonical, origin)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    lex_rows,
                )
                conn.executemany(
                    """
                    UPDATE lexicon_entries
                    SET origin = ?
                    WHERE bn_word = ? AND origin = 'unknown'
                    """,
                    origin_rows,
                )
                conn.executemany(
                    "DELETE FROM review_queue WHERE bn_word = ?",
                    queue_cleanup_rows,
                )
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO prefix_rules
                        (bn_prefix, pa_prefix, pa_vocalized_prefix)
                    VALUES (?, ?, ?)
                    """,
                    prefix_rows,
                )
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

            self._run_write(_sqlite_seed)

        self.revision += 1
        return True

    def get_lexicon_entry(self, bn_word: str) -> LexiconEntry | None:
        """Look up a word by exact ``bn_word`` first, then by variant-folded ``bn_canonical``."""
        norm = normalize_bengali(bn_word)
        row = self._execute_fetchone(
            """
            SELECT id, bn_word, pa_clean, pa_vocalized, ipa, category,
                   allow_suffix_split, priority, bn_canonical, origin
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
                   allow_suffix_split, priority, bn_canonical, origin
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
                   allow_suffix_split, priority, bn_canonical, origin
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
                   allow_suffix_split, priority, bn_canonical, origin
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
    ) -> LexiconEntry:
        """Insert or update a lexicon override and remove matching words from ``review_queue``."""
        norm = normalize_bengali(bn_word.strip())
        canonical = canonicalize_bn_variants(norm)
        voc = pa_vocalized.strip() if pa_vocalized and pa_vocalized.strip() else pa_clean.strip()
        clean_origin = (origin or "custom").strip().lower()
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
        )
        upsert_sql = self._sql(
            """
            INSERT INTO lexicon_entries
                (bn_word, pa_clean, pa_vocalized, ipa, category,
                 allow_suffix_split, priority, bn_canonical, origin)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(bn_word) DO UPDATE SET
                pa_clean = excluded.pa_clean,
                pa_vocalized = excluded.pa_vocalized,
                ipa = CASE WHEN excluded.ipa != '' THEN excluded.ipa ELSE lexicon_entries.ipa END,
                category = excluded.category,
                allow_suffix_split = excluded.allow_suffix_split,
                priority = excluded.priority,
                bn_canonical = excluded.bn_canonical,
                origin = excluded.origin
            """
        )
        del_sql = self._sql("DELETE FROM review_queue WHERE bn_word = ?")

        def _do_upsert(conn: Any) -> None:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(upsert_sql, params)
                    cur.execute(del_sql, (norm,))
            else:
                conn.execute(upsert_sql, params)
                conn.execute(del_sql, (norm,))

        self._run_write(_do_upsert)
        self.revision += 1
        entry = self.get_lexicon_entry(norm)
        assert entry is not None
        return entry

    def bulk_upsert_lexicon_entries(self, entries: list[dict[str, Any]]) -> int:
        """Bulk upsert a list of lexicon dicts in a single transaction."""
        upsert_sql = self._sql(
            """
            INSERT INTO lexicon_entries
                (bn_word, pa_clean, pa_vocalized, ipa, category,
                 allow_suffix_split, priority, bn_canonical, origin)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(bn_word) DO UPDATE SET
                pa_clean = excluded.pa_clean,
                pa_vocalized = excluded.pa_vocalized,
                ipa = CASE WHEN excluded.ipa != '' THEN excluded.ipa ELSE lexicon_entries.ipa END,
                category = excluded.category,
                allow_suffix_split = excluded.allow_suffix_split,
                priority = excluded.priority,
                bn_canonical = excluded.bn_canonical,
                origin = excluded.origin
            """
        )
        del_sql = self._sql("DELETE FROM review_queue WHERE bn_word = ?")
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
                (norm, pa_clean, pa_voc, ipa, category, allow_split, priority, canonical, origin)
            )

        if not prepared:
            return 0

        def _do_bulk(conn: Any) -> None:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.executemany(upsert_sql, prepared)
                    cur.executemany(del_sql, [(row[0],) for row in prepared])
            else:
                conn.executemany(upsert_sql, prepared)
                conn.executemany(del_sql, [(row[0],) for row in prepared])

        self._run_write(_do_bulk)
        self.revision += 1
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
                   allow_suffix_split, priority, bn_canonical, origin
            FROM lexicon_entries
            {where_sql}
            ORDER BY priority DESC, bn_word ASC
            """,
            tuple(params),
        )
        return [_row_to_entry(r) for r in rows]

    def delete_lexicon_entry(self, bn_word: str) -> bool:
        """Delete an entry from ``lexicon_entries`` by Bengali word. Returns True if deleted."""
        norm = normalize_bengali(bn_word.strip())
        sql = self._sql("DELETE FROM lexicon_entries WHERE bn_word = ?")

        def _do_delete(conn: Any) -> bool:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, (norm,))
                    return cur.rowcount > 0
            cursor = conn.execute(sql, (norm,))
            return cursor.rowcount > 0

        deleted = bool(self._run_write(_do_delete))
        if deleted:
            self.revision += 1
        return deleted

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
