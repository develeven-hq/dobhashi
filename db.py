"""Dual-backend exception database for the Dobhashi transliteration engine.

Supports:
- **SQLite** (local dev, CLI, tests, and Vercel ``/tmp`` fallback)
- **PostgreSQL** (Neon Postgres via ``DATABASE_URL`` / ``DATABASE_URL_POOLED`` on Vercel)

Manages ten tables:
1. ``lexicon_entries`` — Curated Arabic/Persian roots, phrases, and irregulars
   (indexed by exact ``bn_word`` and variant-folded ``bn_canonical``).
2. ``prefix_rules`` — Productive Perso-Arabic prefixes (বে-, বদ-, না-, গর-, লা-...).
3. ``suffix_rules`` — Bengali inflectional & derivational suffixes ordered by length.
4. ``review_queue`` — Auto-logged unseen words that fell through to G2P fallback.
5. ``app_meta`` — Key/value metadata storing ``seed_hash`` and ``lexicon_revision``.
6. ``deleted_seeds`` — Tombstones preventing deleted seed rows from resurrecting.
7. ``correction_notes`` — Collaborative workbench notes for flagged words.
8. ``note_comments`` — Discussion threads attached to ``correction_notes``.
9. ``golden_tests`` — Regression test cases managed in the workbench.
10. ``workbench_settings`` — AI/orthography settings (Fernet-encrypted API key).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
SCHEMA_VERSION = "2"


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


@dataclass(frozen=True)
class CorrectionNote:
    id: int
    bn_word: str
    current_pa_clean: str
    current_pa_vocalized: str
    source_layer: str
    ipa_guess: str
    context_sentence: str
    source_page: str
    error_type: str
    note: str
    flagged_by: str
    flag_count: int
    status: str
    ai_pa_clean: str = ""
    ai_pa_vocalized: str = ""
    ai_ipa: str = ""
    ai_origin: str = ""
    ai_category: str = ""
    ai_save_mode: str = ""
    ai_root_bn: str = ""
    ai_root_pa_clean: str = ""
    ai_root_pa_vocalized: str = ""
    ai_confidence: float | None = None
    ai_reasoning: str = ""
    ai_model: str = ""
    ai_error: str = ""
    resolved_bn_word: str = ""
    resolved_pa_clean: str = ""
    resolved_by: str = ""
    resolved_at: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class NoteComment:
    id: int
    note_id: int
    author_email: str
    body: str
    created_at: str


@dataclass(frozen=True)
class GoldenTest:
    id: int
    bn_input: str
    expected_clean: str
    expected_vocalized: str
    category: str
    notes: str
    created_by: str
    created_at: str
    updated_at: str


DEFAULT_ORTHOGRAPHY_STYLE_GUIDE: str = """Dobhashi (Bengali-to-Perso-Arabic / Urdu-Shahmukhi Unicode) Orthography Style Guide:
1. Aspirated stops: base consonant + Do-Chashmi He (ھ, U+06BE): খ→کھ, ঘ→گھ, ছ→چھ, ঝ→جھ, ঠ→ٹھ, ঢ→ڈھ, থ→تھ, ধ→دھ, ফ→پھ, ভ→بھ, ঢ়→ڑھ.
2. Retroflexes & flaps: ট→ٹ, ড→ڈ, ড়→ڑ.
3. Nasalization (chandrabindu ঁ): Noon Ghunna (ں, U+06BA).
4. Sibilants: /ʃ/→ش; assimilated /s/ before dental/alveolar consonants (ত, থ, ন, র, ল)→س.
5. Etymological Perso-Arabic loans: preserve authentic Arabic/Persian consonants (ق, خ, غ, ف, ز/ذ/ض/ظ, ع, ح, ص/ث, ط) in curated lexicon entries instead of naive phonetic fallbacks.
6. Word-initial vowels (Alif carrier ا): আ→آ, অ→ا (اَ vocalized), ই/ঈ→ای (اِی, or اِ before geminate/cluster), উ/ঊ→او (اُو, or اُ before geminate/cluster), এ→اے, অ্যা→اے (اَے), ও→او, ঐ→اوئی, ঔ→اوؤ.
7. Medial & final vowels: clean mode omits short medial /ɔ/ (natural abjad); vocalized mode uses explicit zabar (َ), zer (ِ), pesh (ُ), and tashdid (ّ). Word-final /ɔ/→ہ (َہ), word-final /e/ and vowel-final glide /j/→ے. Vowel hiatus uses hamza carriers (ئی, ؤ, ئے).
8. Conjuncts & gemination: medial য-ফলা, ব-ফলা, and ম-ফলা (except after গ, ঙ, ট, ণ, ন, ম, ল) geminate the consonant (ّ in vocalized mode). Initial ক্ষ→کھ, medial ক্ষ→کّھ. Initial জ্ঞ→/gæ̃/, medial জ্ঞ→/ggɔ̃/ (or /ggæ̃/ before া).
9. Normalization & affixes: apply NFC + precomposed nukta forms (য় U+09DF, ড় U+09DC, ঢ় U+09DD) and fold Bangla Academy vowel variants (ী→ি, ূ→ু, ঈ→ই, ঊ→উ) for lookup. Keep productive Perso-Arabic prefixes (বে-, বদ-, না-, গর-, লা-, খোশ-, হাম-) and attach Bengali suffixes cleanly (using ZWNJ U+200C where needed)."""

DEFAULT_AI_BASE_URL = "https://integrate.api.nvidia.com/v1"

DEFAULT_WORKBENCH_SETTINGS: dict[str, Any] = {
    "ai_trigger_mode": "auto",
    "ai_base_url": DEFAULT_AI_BASE_URL,
    "ai_model": "nvidia/nemotron-3.5-lightning-30b-a3b",
    "ai_few_shot_enabled": True,
    "ai_few_shot_count": 12,
    "orthography_style_guide": DEFAULT_ORTHOGRAPHY_STYLE_GUIDE,
}


def is_default_ai_base_url(raw_url: str) -> bool:
    """Return True iff ``raw_url`` targets the canonical default NVIDIA NIM endpoint."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return False
    parsed = urlsplit(cleaned)
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False
    if parsed.query or parsed.fragment:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    default_parsed = urlsplit(DEFAULT_AI_BASE_URL)
    return (
        parsed.scheme.lower() == default_parsed.scheme.lower()
        and (parsed.hostname or "").lower() == (default_parsed.hostname or "").lower()
        and port in (None, 443)
        and parsed.path.rstrip("/") == default_parsed.path.rstrip("/")
    )

_ENC_PREFIX = "enc:"
_NOTE_COLUMNS = (
    "id, bn_word, current_pa_clean, current_pa_vocalized, source_layer, ipa_guess, "
    "context_sentence, source_page, error_type, note, flagged_by, flag_count, status, "
    "ai_pa_clean, ai_pa_vocalized, ai_ipa, ai_origin, ai_category, ai_save_mode, "
    "ai_root_bn, ai_root_pa_clean, ai_root_pa_vocalized, ai_confidence, ai_reasoning, "
    "ai_model, ai_error, resolved_bn_word, resolved_pa_clean, resolved_by, "
    "resolved_at, created_at, updated_at"
)


def _fernet_from_secret() -> Any | None:
    secret = os.environ.get("DOBHASHI_SETTINGS_SECRET", "").strip()
    if not secret:
        return None
    from cryptography.fernet import Fernet

    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _encrypt_api_key(raw_key: str) -> str:
    fernet = _fernet_from_secret()
    if fernet is None:
        return raw_key
    token = fernet.encrypt(raw_key.encode("utf-8")).decode("ascii")
    return f"{_ENC_PREFIX}{token}"


def _decrypt_api_key(stored_value: str) -> tuple[str, bool]:
    """Return ``(plaintext_or_empty, ok)`` for a stored API key."""
    if not stored_value.startswith(_ENC_PREFIX):
        return stored_value, True
    fernet = _fernet_from_secret()
    if fernet is None:
        return "", False
    from cryptography.fernet import InvalidToken

    try:
        raw = fernet.decrypt(stored_value[len(_ENC_PREFIX):].encode("ascii")).decode("utf-8")
        return raw, True
    except (InvalidToken, ValueError):
        return "", False


def _mask_api_key_hint(raw_key: str) -> str:
    if not raw_key:
        return ""
    if len(raw_key) >= 4:
        return f"••••{raw_key[-4:]}"
    return "••••"


def _parse_bool_setting(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in {"1", "true", "yes", "on"}


def _serialize_setting(key: str, val: Any) -> str:
    if key == "ai_few_shot_enabled":
        return "true" if _parse_bool_setting(val) else "false"
    if key == "ai_few_shot_count":
        return str(max(0, int(val)))
    if key == "ai_trigger_mode":
        return str(val).strip().lower() or "auto"
    if key == "orthography_style_guide":
        return str(val)
    return str(val).strip()


def _deserialize_setting(key: str, raw: str) -> Any:
    if key == "ai_few_shot_enabled":
        return _parse_bool_setting(raw)
    if key == "ai_few_shot_count":
        try:
            return max(0, int(raw))
        except ValueError:
            return DEFAULT_WORKBENCH_SETTINGS["ai_few_shot_count"]
    return raw


def _row_to_note(row: Any) -> CorrectionNote:
    conf_raw = row["ai_confidence"]
    conf = float(conf_raw) if conf_raw is not None else None
    return CorrectionNote(
        id=int(row["id"]),
        bn_word=row["bn_word"],
        current_pa_clean=row["current_pa_clean"],
        current_pa_vocalized=row["current_pa_vocalized"],
        source_layer=row["source_layer"],
        ipa_guess=row["ipa_guess"],
        context_sentence=row["context_sentence"],
        source_page=row["source_page"],
        error_type=row["error_type"],
        note=row["note"],
        flagged_by=row["flagged_by"],
        flag_count=int(row["flag_count"]),
        status=row["status"],
        ai_pa_clean=row["ai_pa_clean"],
        ai_pa_vocalized=row["ai_pa_vocalized"],
        ai_ipa=row["ai_ipa"],
        ai_origin=row["ai_origin"],
        ai_category=row["ai_category"],
        ai_save_mode=row["ai_save_mode"],
        ai_root_bn=row["ai_root_bn"],
        ai_root_pa_clean=row["ai_root_pa_clean"],
        ai_root_pa_vocalized=row["ai_root_pa_vocalized"],
        ai_confidence=conf,
        ai_reasoning=row["ai_reasoning"],
        ai_model=row["ai_model"],
        ai_error=row["ai_error"],
        resolved_bn_word=row["resolved_bn_word"],
        resolved_pa_clean=row["resolved_pa_clean"],
        resolved_by=row["resolved_by"],
        resolved_at=row["resolved_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_comment(row: Any) -> NoteComment:
    return NoteComment(
        id=int(row["id"]),
        note_id=int(row["note_id"]),
        author_email=row["author_email"],
        body=row["body"],
        created_at=row["created_at"],
    )


def _row_to_golden_test(row: Any) -> GoldenTest:
    return GoldenTest(
        id=int(row["id"]),
        bn_input=row["bn_input"],
        expected_clean=row["expected_clean"],
        expected_vocalized=row["expected_vocalized"],
        category=row["category"],
        notes=row["notes"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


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
            self.conn.execute("PRAGMA foreign_keys = ON")

        self.init_schema()
        self.seed_defaults()

    def _init_pg_connection(self) -> None:
        import psycopg
        from psycopg.rows import dict_row

        self._pg_mod = psycopg
        self._dict_row = dict_row
        # autocommit=True prevents read queries from leaving connections
        # IDLE IN TRANSACTION (which blocks DDL / PgBouncer transaction pooling).
        # Writes run inside explicit ``with self.conn.transaction():`` blocks.
        self.conn = psycopg.connect(
            self.db_path,
            autocommit=True,
            connect_timeout=10,
            row_factory=dict_row,
        )

    def _pg_reconnect(self) -> None:
        try:
            if self.conn is not None:
                self.conn.close()
        except Exception:
            pass
        self.conn = self._pg_mod.connect(
            self.db_path,
            autocommit=True,
            connect_timeout=10,
            row_factory=self._dict_row,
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
                for attempt in range(2):
                    try:
                        if self._in_batch:
                            return fn(self.conn)
                        with self.conn.transaction():
                            return fn(self.conn)
                    except (self._pg_mod.OperationalError, self._pg_mod.InterfaceError):
                        if attempt == 0 and not self._in_batch:
                            self._pg_reconnect()
                            continue
                        raise
            result = fn(self.conn)
            if not self._in_batch:
                self.conn.commit()
            return result

    def _run_atomic_stmt(self, fn: Any) -> Any:
        """Execute a single atomic SQL statement without extra BEGIN/COMMIT round trips.

        On Postgres with ``autocommit=True``, a single statement (including a
        data-modifying ``WITH`` CTE) is already atomic, cutting 2 network round trips.
        Respects ``_in_batch`` and retries once on dropped Postgres connections.
        """
        with self._lock:
            if self.storage_backend == "postgres":
                for attempt in range(2):
                    try:
                        return fn(self.conn)
                    except (self._pg_mod.OperationalError, self._pg_mod.InterfaceError):
                        if attempt == 0 and not self._in_batch:
                            self._pg_reconnect()
                            continue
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
        if self.storage_backend == "postgres":
            try:
                self.conn.execute("BEGIN")
            except Exception:
                self._in_batch = False
                self._lock.release()
                raise

    def end_batch(self) -> None:
        try:
            self._in_batch = False
            if self.storage_backend == "postgres":
                self.conn.execute("COMMIT")
            else:
                self.conn.commit()
        finally:
            self._lock.release()

    def init_schema(self) -> None:
        """Create tables and apply non-destructive migrations for existing databases."""
        if self.storage_backend == "postgres":
            # Fast-path read-only check: skip advisory locks & DDL on warm/existing
            # schemas so serverless cold starts never contend on ACCESS EXCLUSIVE locks.
            try:
                if self._get_meta("schema_version") == SCHEMA_VERSION:
                    return
            except Exception:
                pass

            ddl = """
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

                CREATE TABLE IF NOT EXISTS correction_notes (
                    id SERIAL PRIMARY KEY,
                    bn_word TEXT NOT NULL UNIQUE,
                    current_pa_clean TEXT NOT NULL DEFAULT '',
                    current_pa_vocalized TEXT NOT NULL DEFAULT '',
                    source_layer TEXT NOT NULL DEFAULT '',
                    ipa_guess TEXT NOT NULL DEFAULT '',
                    context_sentence TEXT NOT NULL DEFAULT '',
                    source_page TEXT NOT NULL DEFAULT '',
                    error_type TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    flagged_by TEXT NOT NULL DEFAULT '',
                    flag_count INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'open',
                    ai_pa_clean TEXT NOT NULL DEFAULT '',
                    ai_pa_vocalized TEXT NOT NULL DEFAULT '',
                    ai_ipa TEXT NOT NULL DEFAULT '',
                    ai_origin TEXT NOT NULL DEFAULT '',
                    ai_category TEXT NOT NULL DEFAULT '',
                    ai_save_mode TEXT NOT NULL DEFAULT '',
                    ai_root_bn TEXT NOT NULL DEFAULT '',
                    ai_root_pa_clean TEXT NOT NULL DEFAULT '',
                    ai_root_pa_vocalized TEXT NOT NULL DEFAULT '',
                    ai_confidence DOUBLE PRECISION,
                    ai_reasoning TEXT NOT NULL DEFAULT '',
                    ai_model TEXT NOT NULL DEFAULT '',
                    ai_error TEXT NOT NULL DEFAULT '',
                    resolved_bn_word TEXT NOT NULL DEFAULT '',
                    resolved_pa_clean TEXT NOT NULL DEFAULT '',
                    resolved_by TEXT NOT NULL DEFAULT '',
                    resolved_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS note_comments (
                    id SERIAL PRIMARY KEY,
                    note_id INTEGER NOT NULL REFERENCES correction_notes(id) ON DELETE CASCADE,
                    author_email TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS golden_tests (
                    id SERIAL PRIMARY KEY,
                    bn_input TEXT NOT NULL UNIQUE,
                    expected_clean TEXT NOT NULL,
                    expected_vocalized TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'general',
                    notes TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS workbench_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_by TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_lexicon_canonical ON lexicon_entries(bn_canonical);
                CREATE INDEX IF NOT EXISTS idx_correction_notes_status ON correction_notes(status);
                CREATE INDEX IF NOT EXISTS idx_correction_notes_source_page ON correction_notes(source_page);
                CREATE INDEX IF NOT EXISTS idx_note_comments_note_id ON note_comments(note_id);
                CREATE INDEX IF NOT EXISTS idx_golden_tests_category ON golden_tests(category);
            """

            default_settings_rows = [
                (k, _serialize_setting(k, v), "system", _utc_now_iso())
                for k, v in DEFAULT_WORKBENCH_SETTINGS.items()
            ]

            def _pg_init(conn: Any) -> None:
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_advisory_xact_lock(7240981)")
                    cur.execute("SELECT to_regclass('public.app_meta') AS tbl")
                    has_meta = cur.fetchone()
                    if has_meta and has_meta.get("tbl"):
                        cur.execute(
                            "SELECT value FROM app_meta WHERE key = %s",
                            ("schema_version",),
                        )
                        ver_row = cur.fetchone()
                        if ver_row and str(ver_row["value"]) == SCHEMA_VERSION:
                            return

                    cur.execute(ddl)
                    # Only run ALTER TABLE (ACCESS EXCLUSIVE lock) if columns are actually missing.
                    cur.execute(
                        """
                        SELECT column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = 'lexicon_entries'
                        """
                    )
                    existing_cols = {r["column_name"] for r in cur.fetchall()}
                    if "updated_by" not in existing_cols:
                        cur.execute(
                            "ALTER TABLE lexicon_entries ADD COLUMN updated_by TEXT NOT NULL DEFAULT ''"
                        )
                    if "updated_at" not in existing_cols:
                        cur.execute(
                            "ALTER TABLE lexicon_entries ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''"
                        )
                    cur.executemany(
                        """
                        INSERT INTO workbench_settings (key, value, updated_by, updated_at)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (key) DO NOTHING
                        """,
                        default_settings_rows,
                    )
                    cur.execute(
                        """
                        INSERT INTO app_meta (key, value) VALUES (%s, %s)
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                        """,
                        ("schema_version", SCHEMA_VERSION),
                    )

            self._run_write(_pg_init)
            return

        default_settings_rows = [
            (k, _serialize_setting(k, v), "system", _utc_now_iso())
            for k, v in DEFAULT_WORKBENCH_SETTINGS.items()
        ]

        def _sqlite_init(conn: sqlite3.Connection) -> None:
            conn.execute("PRAGMA foreign_keys = ON")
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

                CREATE TABLE IF NOT EXISTS correction_notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bn_word TEXT NOT NULL UNIQUE,
                    current_pa_clean TEXT NOT NULL DEFAULT '',
                    current_pa_vocalized TEXT NOT NULL DEFAULT '',
                    source_layer TEXT NOT NULL DEFAULT '',
                    ipa_guess TEXT NOT NULL DEFAULT '',
                    context_sentence TEXT NOT NULL DEFAULT '',
                    source_page TEXT NOT NULL DEFAULT '',
                    error_type TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    flagged_by TEXT NOT NULL DEFAULT '',
                    flag_count INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'open',
                    ai_pa_clean TEXT NOT NULL DEFAULT '',
                    ai_pa_vocalized TEXT NOT NULL DEFAULT '',
                    ai_ipa TEXT NOT NULL DEFAULT '',
                    ai_origin TEXT NOT NULL DEFAULT '',
                    ai_category TEXT NOT NULL DEFAULT '',
                    ai_save_mode TEXT NOT NULL DEFAULT '',
                    ai_root_bn TEXT NOT NULL DEFAULT '',
                    ai_root_pa_clean TEXT NOT NULL DEFAULT '',
                    ai_root_pa_vocalized TEXT NOT NULL DEFAULT '',
                    ai_confidence REAL,
                    ai_reasoning TEXT NOT NULL DEFAULT '',
                    ai_model TEXT NOT NULL DEFAULT '',
                    ai_error TEXT NOT NULL DEFAULT '',
                    resolved_bn_word TEXT NOT NULL DEFAULT '',
                    resolved_pa_clean TEXT NOT NULL DEFAULT '',
                    resolved_by TEXT NOT NULL DEFAULT '',
                    resolved_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS note_comments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    note_id INTEGER NOT NULL,
                    author_email TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY (note_id) REFERENCES correction_notes(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS golden_tests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bn_input TEXT NOT NULL UNIQUE,
                    expected_clean TEXT NOT NULL,
                    expected_vocalized TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'general',
                    notes TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS workbench_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_by TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );
                """
            )
            conn.executemany(
                """
                INSERT OR IGNORE INTO workbench_settings (key, value, updated_by, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                default_settings_rows,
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
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_correction_notes_status ON correction_notes(status)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_correction_notes_source_page ON correction_notes(source_page)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_note_comments_note_id ON note_comments(note_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_golden_tests_category ON golden_tests(category)"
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
            RETURNING value
        """
        if self.storage_backend == "postgres":
            with conn.cursor() as cur:
                cur.execute(upsert_sql)
                row = cur.fetchone()
        else:
            row = conn.execute(upsert_sql).fetchone()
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
                    if not force:
                        cur.execute("SELECT value FROM app_meta WHERE key = %s", ("seed_hash",))
                        hash_row = cur.fetchone()
                        cur.execute("SELECT COUNT(*) AS cnt FROM lexicon_entries")
                        cnt_row = cur.fetchone()
                        if (
                            hash_row
                            and str(hash_row["value"]) == current_hash
                            and cnt_row
                            and int(cnt_row["cnt"]) > 0
                        ):
                            cur.execute(
                                "SELECT value FROM app_meta WHERE key = %s",
                                ("lexicon_revision",),
                            )
                            rev_row = cur.fetchone()
                            return int(rev_row["value"]) if rev_row else 0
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
        if self.storage_backend == "postgres":
            cte_sql = """
                WITH up AS (
                    INSERT INTO lexicon_entries
                        (bn_word, pa_clean, pa_vocalized, ipa, category,
                         allow_suffix_split, priority, bn_canonical, origin,
                         updated_by, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                    RETURNING id, bn_word, pa_clean, pa_vocalized, ipa, category,
                              allow_suffix_split, priority, bn_canonical, origin,
                              updated_by, updated_at
                ),
                del_q AS (
                    DELETE FROM review_queue WHERE bn_word = %s
                ),
                del_t AS (
                    DELETE FROM deleted_seeds WHERE entity_type = 'lexicon' AND item_key = %s
                ),
                rev AS (
                    INSERT INTO app_meta (key, value) VALUES ('lexicon_revision', '1')
                    ON CONFLICT(key) DO UPDATE
                    SET value = CAST(CAST(app_meta.value AS INTEGER) + 1 AS TEXT)
                    RETURNING value
                )
                SELECT up.id, up.bn_word, up.pa_clean, up.pa_vocalized, up.ipa, up.category,
                       up.allow_suffix_split, up.priority, up.bn_canonical, up.origin,
                       up.updated_by, up.updated_at, rev.value AS new_rev
                FROM up CROSS JOIN rev
            """

            def _do_pg_upsert(conn: Any) -> Any:
                with conn.cursor() as cur:
                    cur.execute(cte_sql, (*params, norm, norm))
                    return cur.fetchone()

            row = self._run_atomic_stmt(_do_pg_upsert)
            assert row is not None
            self.revision = int(row["new_rev"])
            return _row_to_entry(row)

        upsert_sql = """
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
            RETURNING id, bn_word, pa_clean, pa_vocalized, ipa, category,
                      allow_suffix_split, priority, bn_canonical, origin,
                      updated_by, updated_at
        """
        del_sql = "DELETE FROM review_queue WHERE bn_word = ?"

        def _do_upsert(conn: Any) -> tuple[Any, int]:
            row = conn.execute(upsert_sql, params).fetchone()
            conn.execute(del_sql, (norm,))
            self._clear_tombstone(conn, "lexicon", norm)
            new_rev = self._bump_lexicon_revision(conn)
            return row, new_rev

        row, new_rev = self._run_write(_do_upsert)
        assert row is not None
        self.revision = int(new_rev)
        return _row_to_entry(row)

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
            RETURNING id, bn_word, pa_clean, pa_vocalized, ipa, category,
                      allow_suffix_split, priority, bn_canonical, origin,
                      updated_by, updated_at
            """
        )
        del_queue_sql = self._sql("DELETE FROM review_queue WHERE bn_word = ?")

        def _do_update(conn: Any) -> tuple[Any, int] | None:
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
                    updated_row = cur.fetchone()
                    cur.execute(del_queue_sql, (norm,))
            else:
                existing = conn.execute(select_sql, (entry_id,)).fetchone()
                if existing is None:
                    return None
                old_norm = existing["bn_word"]
                updated_row = conn.execute(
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
                ).fetchone()
                conn.execute(del_queue_sql, (norm,))

            self._clear_tombstone(conn, "lexicon", norm)
            if old_norm != norm:
                self._record_tombstone(conn, "lexicon", old_norm, deleted_by=actor)
            return updated_row, self._bump_lexicon_revision(conn)

        result = self._run_write(_do_update)
        if result is None:
            return None
        updated_row, new_rev = result
        self.revision = int(new_rev)
        return _row_to_entry(updated_row) if updated_row is not None else None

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
        if self.storage_backend == "postgres":
            now_iso = _utc_now_iso()
            actor = deleted_by.strip()
            cte_sql = """
                WITH del AS (
                    DELETE FROM lexicon_entries WHERE bn_word = %s RETURNING bn_word
                ),
                tomb AS (
                    INSERT INTO deleted_seeds (entity_type, item_key, deleted_by, deleted_at)
                    SELECT 'lexicon', del.bn_word, %s, %s FROM del
                    ON CONFLICT(entity_type, item_key) DO UPDATE SET
                        deleted_by = excluded.deleted_by,
                        deleted_at = excluded.deleted_at
                ),
                rev AS (
                    INSERT INTO app_meta (key, value)
                    SELECT 'lexicon_revision', '1' WHERE EXISTS (SELECT 1 FROM del)
                    ON CONFLICT(key) DO UPDATE
                    SET value = CAST(CAST(app_meta.value AS INTEGER) + 1 AS TEXT)
                    RETURNING value
                )
                SELECT (SELECT COUNT(*) FROM del) AS deleted_cnt,
                       (SELECT value FROM rev) AS new_rev
            """

            def _do_pg_delete(conn: Any) -> Any:
                with conn.cursor() as cur:
                    cur.execute(cte_sql, (norm, actor, now_iso))
                    return cur.fetchone()

            row = self._run_atomic_stmt(_do_pg_delete)
            if not row or int(row["deleted_cnt"]) == 0:
                return False
            if row["new_rev"] is not None:
                self.revision = int(row["new_rev"])
            return True

        sql = "DELETE FROM lexicon_entries WHERE bn_word = ?"

        def _do_delete(conn: Any) -> int | None:
            cursor = conn.execute(sql, (norm,))
            if cursor.rowcount <= 0:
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

        if self.storage_backend == "postgres":
            cte_sql = """
                WITH up AS (
                    INSERT INTO prefix_rules (bn_prefix, pa_prefix, pa_vocalized_prefix)
                    VALUES (%s, %s, %s)
                    ON CONFLICT(bn_prefix) DO UPDATE SET
                        pa_prefix = excluded.pa_prefix,
                        pa_vocalized_prefix = excluded.pa_vocalized_prefix
                    RETURNING id, bn_prefix, pa_prefix, pa_vocalized_prefix
                ),
                del_t AS (
                    DELETE FROM deleted_seeds WHERE entity_type = 'prefix' AND item_key = %s
                ),
                rev AS (
                    INSERT INTO app_meta (key, value) VALUES ('lexicon_revision', '1')
                    ON CONFLICT(key) DO UPDATE
                    SET value = CAST(CAST(app_meta.value AS INTEGER) + 1 AS TEXT)
                    RETURNING value
                )
                SELECT up.id, up.bn_prefix, up.pa_prefix, up.pa_vocalized_prefix,
                       rev.value AS new_rev
                FROM up CROSS JOIN rev
            """

            def _do_pg_upsert(conn: Any) -> Any:
                with conn.cursor() as cur:
                    cur.execute(cte_sql, (norm, clean_pa, voc_pa, norm))
                    return cur.fetchone()

            row = self._run_atomic_stmt(_do_pg_upsert)
            assert row is not None
            self.revision = int(row["new_rev"])
            return PrefixRule(
                id=row["id"],
                bn_prefix=row["bn_prefix"],
                pa_prefix=row["pa_prefix"],
                pa_vocalized_prefix=row["pa_vocalized_prefix"],
            )

        upsert_sql = """
            INSERT INTO prefix_rules (bn_prefix, pa_prefix, pa_vocalized_prefix)
            VALUES (?, ?, ?)
            ON CONFLICT(bn_prefix) DO UPDATE SET
                pa_prefix = excluded.pa_prefix,
                pa_vocalized_prefix = excluded.pa_vocalized_prefix
            RETURNING id, bn_prefix, pa_prefix, pa_vocalized_prefix
        """

        def _do_upsert(conn: Any) -> tuple[Any, int]:
            row = conn.execute(upsert_sql, (norm, clean_pa, voc_pa)).fetchone()
            self._clear_tombstone(conn, "prefix", norm)
            return row, self._bump_lexicon_revision(conn)

        row, new_rev = self._run_write(_do_upsert)
        assert row is not None
        self.revision = int(new_rev)
        return PrefixRule(
            id=row["id"],
            bn_prefix=row["bn_prefix"],
            pa_prefix=row["pa_prefix"],
            pa_vocalized_prefix=row["pa_vocalized_prefix"],
        )

    def delete_prefix_rule(self, bn_prefix: str, deleted_by: str = "") -> bool:
        """Delete a prefix rule, record a tombstone, and bump revision."""
        norm = normalize_bengali(bn_prefix.strip())
        if self.storage_backend == "postgres":
            now_iso = _utc_now_iso()
            actor = deleted_by.strip()
            cte_sql = """
                WITH del AS (
                    DELETE FROM prefix_rules WHERE bn_prefix = %s RETURNING bn_prefix
                ),
                tomb AS (
                    INSERT INTO deleted_seeds (entity_type, item_key, deleted_by, deleted_at)
                    SELECT 'prefix', del.bn_prefix, %s, %s FROM del
                    ON CONFLICT(entity_type, item_key) DO UPDATE SET
                        deleted_by = excluded.deleted_by,
                        deleted_at = excluded.deleted_at
                ),
                rev AS (
                    INSERT INTO app_meta (key, value)
                    SELECT 'lexicon_revision', '1' WHERE EXISTS (SELECT 1 FROM del)
                    ON CONFLICT(key) DO UPDATE
                    SET value = CAST(CAST(app_meta.value AS INTEGER) + 1 AS TEXT)
                    RETURNING value
                )
                SELECT (SELECT COUNT(*) FROM del) AS deleted_cnt,
                       (SELECT value FROM rev) AS new_rev
            """

            def _do_pg_delete(conn: Any) -> Any:
                with conn.cursor() as cur:
                    cur.execute(cte_sql, (norm, actor, now_iso))
                    return cur.fetchone()

            row = self._run_atomic_stmt(_do_pg_delete)
            if not row or int(row["deleted_cnt"]) == 0:
                return False
            if row["new_rev"] is not None:
                self.revision = int(row["new_rev"])
            return True

        sql = "DELETE FROM prefix_rules WHERE bn_prefix = ?"

        def _do_delete(conn: Any) -> int | None:
            cursor = conn.execute(sql, (norm,))
            if cursor.rowcount <= 0:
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

        if self.storage_backend == "postgres":
            cte_sql = """
                WITH up AS (
                    INSERT INTO suffix_rules (bn_suffix, pa_suffix, pa_vocalized_suffix)
                    VALUES (%s, %s, %s)
                    ON CONFLICT(bn_suffix) DO UPDATE SET
                        pa_suffix = excluded.pa_suffix,
                        pa_vocalized_suffix = excluded.pa_vocalized_suffix
                    RETURNING id, bn_suffix, pa_suffix, pa_vocalized_suffix
                ),
                del_t AS (
                    DELETE FROM deleted_seeds WHERE entity_type = 'suffix' AND item_key = %s
                ),
                rev AS (
                    INSERT INTO app_meta (key, value) VALUES ('lexicon_revision', '1')
                    ON CONFLICT(key) DO UPDATE
                    SET value = CAST(CAST(app_meta.value AS INTEGER) + 1 AS TEXT)
                    RETURNING value
                )
                SELECT up.id, up.bn_suffix, up.pa_suffix, up.pa_vocalized_suffix,
                       rev.value AS new_rev
                FROM up CROSS JOIN rev
            """

            def _do_pg_upsert(conn: Any) -> Any:
                with conn.cursor() as cur:
                    cur.execute(cte_sql, (norm, clean_pa, voc_pa, norm))
                    return cur.fetchone()

            row = self._run_atomic_stmt(_do_pg_upsert)
            assert row is not None
            self.revision = int(row["new_rev"])
            return SuffixRule(
                id=row["id"],
                bn_suffix=row["bn_suffix"],
                pa_suffix=row["pa_suffix"],
                pa_vocalized_suffix=row["pa_vocalized_suffix"],
            )

        upsert_sql = """
            INSERT INTO suffix_rules (bn_suffix, pa_suffix, pa_vocalized_suffix)
            VALUES (?, ?, ?)
            ON CONFLICT(bn_suffix) DO UPDATE SET
                pa_suffix = excluded.pa_suffix,
                pa_vocalized_suffix = excluded.pa_vocalized_suffix
            RETURNING id, bn_suffix, pa_suffix, pa_vocalized_suffix
        """

        def _do_upsert(conn: Any) -> tuple[Any, int]:
            row = conn.execute(upsert_sql, (norm, clean_pa, voc_pa)).fetchone()
            self._clear_tombstone(conn, "suffix", norm)
            return row, self._bump_lexicon_revision(conn)

        row, new_rev = self._run_write(_do_upsert)
        assert row is not None
        self.revision = int(new_rev)
        return SuffixRule(
            id=row["id"],
            bn_suffix=row["bn_suffix"],
            pa_suffix=row["pa_suffix"],
            pa_vocalized_suffix=row["pa_vocalized_suffix"],
        )

    def delete_suffix_rule(self, bn_suffix: str, deleted_by: str = "") -> bool:
        """Delete a suffix rule, record a tombstone, and bump revision."""
        norm = normalize_bengali(bn_suffix.strip())
        if self.storage_backend == "postgres":
            now_iso = _utc_now_iso()
            actor = deleted_by.strip()
            cte_sql = """
                WITH del AS (
                    DELETE FROM suffix_rules WHERE bn_suffix = %s RETURNING bn_suffix
                ),
                tomb AS (
                    INSERT INTO deleted_seeds (entity_type, item_key, deleted_by, deleted_at)
                    SELECT 'suffix', del.bn_suffix, %s, %s FROM del
                    ON CONFLICT(entity_type, item_key) DO UPDATE SET
                        deleted_by = excluded.deleted_by,
                        deleted_at = excluded.deleted_at
                ),
                rev AS (
                    INSERT INTO app_meta (key, value)
                    SELECT 'lexicon_revision', '1' WHERE EXISTS (SELECT 1 FROM del)
                    ON CONFLICT(key) DO UPDATE
                    SET value = CAST(CAST(app_meta.value AS INTEGER) + 1 AS TEXT)
                    RETURNING value
                )
                SELECT (SELECT COUNT(*) FROM del) AS deleted_cnt,
                       (SELECT value FROM rev) AS new_rev
            """

            def _do_pg_delete(conn: Any) -> Any:
                with conn.cursor() as cur:
                    cur.execute(cte_sql, (norm, actor, now_iso))
                    return cur.fetchone()

            row = self._run_atomic_stmt(_do_pg_delete)
            if not row or int(row["deleted_cnt"]) == 0:
                return False
            if row["new_rev"] is not None:
                self.revision = int(row["new_rev"])
            return True

        sql = "DELETE FROM suffix_rules WHERE bn_suffix = ?"

        def _do_delete(conn: Any) -> int | None:
            cursor = conn.execute(sql, (norm,))
            if cursor.rowcount <= 0:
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

        return bool(self._run_atomic_stmt(_do_delete))

    def clear_review_queue(self) -> int:
        """Delete all rows from ``review_queue`` and return the number removed."""

        def _do_clear(conn: Any) -> int:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM review_queue")
                    return max(0, int(cur.rowcount or 0))
            cursor = conn.execute("DELETE FROM review_queue")
            return max(0, int(cursor.rowcount or 0))

        return int(self._run_atomic_stmt(_do_clear))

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

        self._run_atomic_stmt(_do_log)

    def log_review_words_bulk(
        self,
        items: list[tuple[str, str, str, str]],
    ) -> int:
        """Batch-upsert unseen G2P fallback words into ``review_queue`` in one transaction.

        Each tuple is ``(bn_word, auto_output, ipa_guess, sample_sentence)``.
        Duplicate words in the same batch are aggregated so ``seen_count`` stays exact.
        """
        if not items:
            return 0
        aggregated: dict[str, tuple[str, str, str, int]] = {}
        for bn_word, auto_output, ipa_guess, sample_sentence in items:
            norm = normalize_bengali(bn_word)
            if not norm:
                continue
            snippet = sample_sentence.strip()[:280]
            prev = aggregated.get(norm)
            if prev is None:
                aggregated[norm] = (auto_output, ipa_guess, snippet, 1)
            else:
                existing_sample = prev[2] or snippet
                aggregated[norm] = (auto_output, ipa_guess, existing_sample, prev[3] + 1)
        if not aggregated:
            return 0
        sql = self._sql(
            """
            INSERT INTO review_queue (bn_word, auto_output, ipa_guess, seen_count, sample_sentence)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(bn_word) DO UPDATE SET
                auto_output = excluded.auto_output,
                ipa_guess = excluded.ipa_guess,
                seen_count = review_queue.seen_count + excluded.seen_count,
                sample_sentence = CASE
                    WHEN review_queue.sample_sentence = '' THEN excluded.sample_sentence
                    ELSE review_queue.sample_sentence
                END
            """
        )
        if len(aggregated) == 1:
            norm, (auto_output, ipa_guess, snippet, delta) = next(iter(aggregated.items()))

            def _do_one(conn: Any) -> None:
                if self.storage_backend == "postgres":
                    with conn.cursor() as cur:
                        cur.execute(sql, (norm, auto_output, ipa_guess, delta, snippet))
                else:
                    conn.execute(sql, (norm, auto_output, ipa_guess, delta, snippet))

            self._run_atomic_stmt(_do_one)
            return 1

        rows = [
            (norm, auto_out, ipa, delta, sample)
            for norm, (auto_out, ipa, sample, delta) in aggregated.items()
        ]

        def _do_bulk(conn: Any) -> None:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.executemany(sql, rows)
            else:
                conn.executemany(sql, rows)

        self._run_write(_do_bulk)
        return len(rows)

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

    # --- Collaborative correction notes & comments ---

    def create_or_bump_note(
        self,
        *,
        bn_word: str,
        current_pa_clean: str = "",
        current_pa_vocalized: str = "",
        source_layer: str = "",
        ipa_guess: str = "",
        context_sentence: str = "",
        source_page: str = "",
        error_type: str = "",
        note: str = "",
        flagged_by: str = "",
    ) -> tuple[CorrectionNote, bool]:
        """Insert a correction note or bump/reopen an existing one for ``bn_word``.

        Re-flagging an existing word (including ``resolved`` or ``dismissed``)
        increments ``flag_count``, reopens ``status`` to ``'open'``, refreshes
        provided snapshot/context metadata, clears stale AI suggestion fields,
        and preserves all attached ``note_comments``.
        """
        norm = normalize_bengali(bn_word.strip())
        if not norm:
            raise ValueError("bn_word must be non-empty")

        now_iso = _utc_now_iso()
        params = (
            norm,
            current_pa_clean.strip(),
            current_pa_vocalized.strip(),
            source_layer.strip(),
            ipa_guess.strip(),
            context_sentence.strip(),
            source_page.strip(),
            error_type.strip(),
            note.strip(),
            flagged_by.strip(),
            now_iso,
            now_iso,
        )
        upsert_sql = self._sql(
            f"""
            INSERT INTO correction_notes (
                bn_word, current_pa_clean, current_pa_vocalized, source_layer,
                ipa_guess, context_sentence, source_page, error_type, note,
                flagged_by, flag_count, status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'open', ?, ?)
            ON CONFLICT(bn_word) DO UPDATE SET
                current_pa_clean = CASE WHEN excluded.current_pa_clean != '' THEN excluded.current_pa_clean ELSE correction_notes.current_pa_clean END,
                current_pa_vocalized = CASE WHEN excluded.current_pa_vocalized != '' THEN excluded.current_pa_vocalized ELSE correction_notes.current_pa_vocalized END,
                source_layer = CASE WHEN excluded.source_layer != '' THEN excluded.source_layer ELSE correction_notes.source_layer END,
                ipa_guess = CASE WHEN excluded.ipa_guess != '' THEN excluded.ipa_guess ELSE correction_notes.ipa_guess END,
                context_sentence = CASE WHEN excluded.context_sentence != '' THEN excluded.context_sentence ELSE correction_notes.context_sentence END,
                source_page = CASE WHEN excluded.source_page != '' THEN excluded.source_page ELSE correction_notes.source_page END,
                error_type = CASE WHEN excluded.error_type != '' THEN excluded.error_type ELSE correction_notes.error_type END,
                note = CASE WHEN excluded.note != '' THEN excluded.note ELSE correction_notes.note END,
                flagged_by = CASE WHEN excluded.flagged_by != '' THEN excluded.flagged_by ELSE correction_notes.flagged_by END,
                flag_count = correction_notes.flag_count + 1,
                status = 'open',
                ai_pa_clean = '',
                ai_pa_vocalized = '',
                ai_ipa = '',
                ai_origin = '',
                ai_category = '',
                ai_save_mode = '',
                ai_root_bn = '',
                ai_root_pa_clean = '',
                ai_root_pa_vocalized = '',
                ai_confidence = NULL,
                ai_reasoning = '',
                ai_model = '',
                ai_error = '',
                updated_at = excluded.updated_at
            RETURNING {_NOTE_COLUMNS}
            """
        )

        def _do_upsert(conn: Any) -> Any:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(upsert_sql, params)
                    return cur.fetchone()
            return conn.execute(upsert_sql, params).fetchone()

        row = self._run_atomic_stmt(_do_upsert)
        assert row is not None
        note_obj = _row_to_note(row)
        return note_obj, note_obj.flag_count == 1

    def get_note(self, note_id: int) -> CorrectionNote | None:
        row = self._execute_fetchone(
            f"SELECT {_NOTE_COLUMNS} FROM correction_notes WHERE id = ?",
            (int(note_id),),
        )
        return _row_to_note(row) if row is not None else None

    def list_notes(
        self,
        *,
        status: str | None = None,
        error_type: str | None = None,
        flagged_by: str | None = None,
        source_page: str | None = None,
        query: str | None = None,
        limit: int = 200,
    ) -> list[CorrectionNote]:
        clauses: list[str] = []
        params: list[Any] = []

        if status and status.strip() and status.strip().lower() != "all":
            clean_status = status.strip().lower()
            if clean_status == "active":
                clauses.append("LOWER(status) IN ('open', 'ai_ready', 'needs_discussion')")
            else:
                clauses.append("LOWER(status) = LOWER(?)")
                params.append(status.strip())
        if error_type and error_type.strip() and error_type.strip().lower() != "all":
            clauses.append("LOWER(error_type) = LOWER(?)")
            params.append(error_type.strip())
        if flagged_by and flagged_by.strip() and flagged_by.strip().lower() != "all":
            clauses.append("LOWER(flagged_by) = LOWER(?)")
            params.append(flagged_by.strip())
        if source_page and source_page.strip() and source_page.strip().lower() != "all":
            clauses.append("source_page = ?")
            params.append(source_page.strip())
        if query and query.strip():
            q_raw = query.strip()
            q_norm = normalize_bengali(q_raw)
            clauses.append(
                "(bn_word LIKE ? OR current_pa_clean LIKE ? OR current_pa_vocalized LIKE ? "
                "OR context_sentence LIKE ? OR LOWER(note) LIKE LOWER(?) "
                "OR ai_pa_clean LIKE ? OR LOWER(flagged_by) LIKE LOWER(?))"
            )
            params.extend(
                [
                    f"%{q_norm}%",
                    f"%{q_raw}%",
                    f"%{q_raw}%",
                    f"%{q_raw}%",
                    f"%{q_raw}%",
                    f"%{q_raw}%",
                    f"%{q_raw}%",
                ]
            )

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(int(limit), 1000))
        params.append(safe_limit)
        rows = self._execute_fetchall(
            f"""
            SELECT {_NOTE_COLUMNS}
            FROM correction_notes
            {where_sql}
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            tuple(params),
        )
        return [_row_to_note(r) for r in rows]

    def update_note_status(
        self,
        note_id: int,
        status: str,
        *,
        note: str | None = None,
        error_type: str | None = None,
    ) -> CorrectionNote | None:
        clean_status = (status or "").strip().lower()
        if not clean_status:
            raise ValueError("status must be non-empty")

        sets = ["status = ?", "updated_at = ?"]
        params: list[Any] = [clean_status, _utc_now_iso()]
        if note is not None:
            sets.append("note = ?")
            params.append(note.strip())
        if error_type is not None:
            sets.append("error_type = ?")
            params.append(error_type.strip())
        params.append(int(note_id))

        sql = self._sql(
            f"UPDATE correction_notes SET {', '.join(sets)} WHERE id = ? RETURNING {_NOTE_COLUMNS}"
        )

        def _do_update(conn: Any) -> Any:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, tuple(params))
                    return cur.fetchone()
            return conn.execute(sql, tuple(params)).fetchone()

        row = self._run_atomic_stmt(_do_update)
        return _row_to_note(row) if row is not None else None

    def save_note_ai_suggestion(
        self,
        note_id: int,
        suggestion: dict[str, Any],
        *,
        model: str,
        error: str = "",
    ) -> CorrectionNote | None:
        clean_error = (error or "").strip()
        if clean_error:
            sql = self._sql(
                f"""
                UPDATE correction_notes
                SET ai_model = ?,
                    ai_error = ?,
                    updated_at = ?
                WHERE id = ?
                RETURNING {_NOTE_COLUMNS}
                """
            )
            params: tuple[Any, ...] = (
                (model or "").strip(),
                clean_error,
                _utc_now_iso(),
                int(note_id),
            )
        else:
            conf_raw = suggestion.get("confidence") if suggestion else None
            confidence: float | None
            if conf_raw is None or conf_raw == "":
                confidence = None
            else:
                confidence = float(conf_raw)

            s = suggestion or {}
            sql = self._sql(
                f"""
                UPDATE correction_notes
                SET ai_pa_clean = ?,
                    ai_pa_vocalized = ?,
                    ai_ipa = ?,
                    ai_origin = ?,
                    ai_category = ?,
                    ai_save_mode = ?,
                    ai_root_bn = ?,
                    ai_root_pa_clean = ?,
                    ai_root_pa_vocalized = ?,
                    ai_confidence = ?,
                    ai_reasoning = ?,
                    ai_model = ?,
                    ai_error = ?,
                    updated_at = ?
                WHERE id = ?
                RETURNING {_NOTE_COLUMNS}
                """
            )
            params = (
                str(s.get("pa_clean", "") or "").strip(),
                str(s.get("pa_vocalized", "") or "").strip(),
                str(s.get("ipa", "") or "").strip(),
                str(s.get("origin", "") or "").strip(),
                str(s.get("category", "") or "").strip(),
                str(s.get("save_mode", "") or "").strip(),
                normalize_bengali(str(s.get("root_bn", "") or "").strip()) if s.get("root_bn") else "",
                str(s.get("root_pa_clean", "") or "").strip(),
                str(s.get("root_pa_vocalized", "") or "").strip(),
                confidence,
                str(s.get("reasoning", "") or "").strip(),
                (model or "").strip(),
                "",
                _utc_now_iso(),
                int(note_id),
            )

        def _do_update(conn: Any) -> Any:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    return cur.fetchone()
            return conn.execute(sql, params).fetchone()

        row = self._run_atomic_stmt(_do_update)
        return _row_to_note(row) if row is not None else None

    def save_note_ai_suggestion_and_status(
        self,
        note_id: int,
        suggestion: dict[str, Any],
        *,
        model: str,
        status: str,
    ) -> CorrectionNote | None:
        """Persist an AI suggestion and update status in a single atomic statement."""
        clean_status = (status or "").strip().lower()
        if not clean_status:
            raise ValueError("status must be non-empty")
        conf_raw = suggestion.get("confidence") if suggestion else None
        confidence: float | None = (
            None if conf_raw is None or conf_raw == "" else float(conf_raw)
        )
        s = suggestion or {}
        sql = self._sql(
            f"""
            UPDATE correction_notes
            SET status = ?,
                ai_pa_clean = ?,
                ai_pa_vocalized = ?,
                ai_ipa = ?,
                ai_origin = ?,
                ai_category = ?,
                ai_save_mode = ?,
                ai_root_bn = ?,
                ai_root_pa_clean = ?,
                ai_root_pa_vocalized = ?,
                ai_confidence = ?,
                ai_reasoning = ?,
                ai_model = ?,
                ai_error = '',
                updated_at = ?
            WHERE id = ?
            RETURNING {_NOTE_COLUMNS}
            """
        )
        params = (
            clean_status,
            str(s.get("pa_clean", "") or "").strip(),
            str(s.get("pa_vocalized", "") or "").strip(),
            str(s.get("ipa", "") or "").strip(),
            str(s.get("origin", "") or "").strip(),
            str(s.get("category", "") or "").strip(),
            str(s.get("save_mode", "") or "").strip(),
            normalize_bengali(str(s.get("root_bn", "") or "").strip()) if s.get("root_bn") else "",
            str(s.get("root_pa_clean", "") or "").strip(),
            str(s.get("root_pa_vocalized", "") or "").strip(),
            confidence,
            str(s.get("reasoning", "") or "").strip(),
            (model or "").strip(),
            _utc_now_iso(),
            int(note_id),
        )

        def _do_update(conn: Any) -> Any:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    return cur.fetchone()
            return conn.execute(sql, params).fetchone()

        row = self._run_atomic_stmt(_do_update)
        return _row_to_note(row) if row is not None else None

    def mark_note_resolved(
        self,
        note_id: int,
        *,
        resolved_bn_word: str,
        resolved_pa_clean: str,
        resolved_by: str,
    ) -> CorrectionNote | None:
        now_iso = _utc_now_iso()
        sql = self._sql(
            f"""
            UPDATE correction_notes
            SET status = 'resolved',
                resolved_bn_word = ?,
                resolved_pa_clean = ?,
                resolved_by = ?,
                resolved_at = ?,
                updated_at = ?
            WHERE id = ?
            RETURNING {_NOTE_COLUMNS}
            """
        )
        params = (
            normalize_bengali(resolved_bn_word.strip()),
            resolved_pa_clean.strip(),
            resolved_by.strip(),
            now_iso,
            now_iso,
            int(note_id),
        )

        def _do_resolve(conn: Any) -> Any:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    return cur.fetchone()
            return conn.execute(sql, params).fetchone()

        row = self._run_atomic_stmt(_do_resolve)
        return _row_to_note(row) if row is not None else None

    def add_note_comment(
        self,
        note_id: int,
        *,
        author_email: str,
        body: str,
    ) -> NoteComment:
        clean_body = (body or "").strip()
        if not clean_body:
            raise ValueError("Comment body must be non-empty")
        clean_author = (author_email or "").strip()
        now_iso = _utc_now_iso()
        sql = self._sql(
            """
            INSERT INTO note_comments (note_id, author_email, body, created_at)
            VALUES (?, ?, ?, ?)
            RETURNING id
            """
        )

        def _do_insert(conn: Any) -> int:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, (int(note_id), clean_author, clean_body, now_iso))
                    row = cur.fetchone()
                    return int(row["id"])
            row = conn.execute(sql, (int(note_id), clean_author, clean_body, now_iso)).fetchone()
            return int(row["id"])

        comment_id = int(self._run_atomic_stmt(_do_insert))
        return NoteComment(
            id=comment_id,
            note_id=int(note_id),
            author_email=clean_author,
            body=clean_body,
            created_at=now_iso,
        )

    def add_note_comment_if_exists(
        self,
        note_id: int,
        *,
        author_email: str,
        body: str,
    ) -> NoteComment | None:
        """Atomically insert a comment only if ``note_id`` exists, in one round trip."""
        clean_body = (body or "").strip()
        if not clean_body:
            raise ValueError("Comment body must be non-empty")
        clean_author = (author_email or "").strip()
        now_iso = _utc_now_iso()
        sql = self._sql(
            """
            INSERT INTO note_comments (note_id, author_email, body, created_at)
            SELECT ?, ?, ?, ?
            WHERE EXISTS (SELECT 1 FROM correction_notes WHERE id = ?)
            RETURNING id
            """
        )
        nid = int(note_id)

        def _do_insert(conn: Any) -> Any:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, (nid, clean_author, clean_body, now_iso, nid))
                    return cur.fetchone()
            return conn.execute(sql, (nid, clean_author, clean_body, now_iso, nid)).fetchone()

        row = self._run_atomic_stmt(_do_insert)
        if row is None:
            return None
        return NoteComment(
            id=int(row["id"]),
            note_id=nid,
            author_email=clean_author,
            body=clean_body,
            created_at=now_iso,
        )

    def list_note_comments(self, note_id: int) -> list[NoteComment]:
        rows = self._execute_fetchall(
            """
            SELECT id, note_id, author_email, body, created_at
            FROM note_comments
            WHERE note_id = ?
            ORDER BY id ASC
            """,
            (int(note_id),),
        )
        return [_row_to_comment(r) for r in rows]

    def count_notes_by_status(self, source_page: str | None = None) -> dict[str, int]:
        counts: dict[str, int] = {"open": 0, "resolved": 0, "dismissed": 0}
        if source_page and source_page.strip():
            rows = self._execute_fetchall(
                """
                SELECT status, COUNT(*) AS cnt
                FROM correction_notes
                WHERE source_page = ?
                GROUP BY status
                """,
                (source_page.strip(),),
            )
        else:
            rows = self._execute_fetchall(
                "SELECT status, COUNT(*) AS cnt FROM correction_notes GROUP BY status"
            )
        for r in rows:
            counts[str(r["status"])] = int(r["cnt"])
        return counts

    def list_flagged_words(self) -> set[str]:
        rows = self._execute_fetchall(
            """
            SELECT bn_word
            FROM correction_notes
            WHERE status NOT IN ('resolved', 'dismissed')
            """
        )
        return {str(r["bn_word"]) for r in rows}

    # --- Golden regression tests ---

    def upsert_golden_test(
        self,
        *,
        bn_input: str,
        expected_clean: str,
        expected_vocalized: str = "",
        category: str = "general",
        notes: str = "",
        created_by: str = "",
    ) -> GoldenTest:
        norm = normalize_bengali(bn_input.strip())
        clean_expected = expected_clean.strip()
        if not norm or not clean_expected:
            raise ValueError("bn_input and expected_clean must be non-empty")
        now_iso = _utc_now_iso()
        sql = self._sql(
            """
            INSERT INTO golden_tests (
                bn_input, expected_clean, expected_vocalized, category,
                notes, created_by, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(bn_input) DO UPDATE SET
                expected_clean = excluded.expected_clean,
                expected_vocalized = excluded.expected_vocalized,
                category = excluded.category,
                notes = excluded.notes,
                created_by = CASE WHEN excluded.created_by != '' THEN excluded.created_by ELSE golden_tests.created_by END,
                updated_at = excluded.updated_at
            RETURNING id, bn_input, expected_clean, expected_vocalized, category,
                      notes, created_by, created_at, updated_at
            """
        )
        params = (
            norm,
            clean_expected,
            expected_vocalized.strip(),
            (category or "general").strip() or "general",
            notes.strip(),
            created_by.strip(),
            now_iso,
            now_iso,
        )

        def _do_upsert(conn: Any) -> Any:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    return cur.fetchone()
            return conn.execute(sql, params).fetchone()

        row = self._run_atomic_stmt(_do_upsert)
        assert row is not None
        return _row_to_golden_test(row)

    def bulk_upsert_golden_tests(
        self,
        items: list[dict[str, Any]],
        *,
        created_by: str = "",
    ) -> int:
        """Bulk upsert golden regression test cases in a single transaction."""
        now_iso = _utc_now_iso()
        actor = created_by.strip()
        prepared: list[tuple[Any, ...]] = []
        for item in items:
            norm = normalize_bengali(str(item.get("bn_input", "")).strip())
            clean_expected = str(item.get("expected_clean", "")).strip()
            if not norm or not clean_expected:
                raise ValueError("bn_input and expected_clean must be non-empty")
            prepared.append(
                (
                    norm,
                    clean_expected,
                    str(item.get("expected_vocalized", "") or "").strip(),
                    (str(item.get("category", "general") or "general").strip() or "general"),
                    str(item.get("notes", "") or "").strip(),
                    actor,
                    now_iso,
                    now_iso,
                )
            )
        if not prepared:
            return 0
        sql = self._sql(
            """
            INSERT INTO golden_tests (
                bn_input, expected_clean, expected_vocalized, category,
                notes, created_by, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(bn_input) DO UPDATE SET
                expected_clean = excluded.expected_clean,
                expected_vocalized = excluded.expected_vocalized,
                category = excluded.category,
                notes = excluded.notes,
                created_by = CASE WHEN excluded.created_by != '' THEN excluded.created_by ELSE golden_tests.created_by END,
                updated_at = excluded.updated_at
            """
        )

        def _do_bulk(conn: Any) -> None:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.executemany(sql, prepared)
            else:
                conn.executemany(sql, prepared)

        self._run_write(_do_bulk)
        return len(prepared)

    def count_golden_tests(self) -> int:
        row = self._execute_fetchone("SELECT COUNT(*) AS cnt FROM golden_tests")
        return int(row["cnt"]) if row is not None else 0

    def list_golden_tests(self, category: str | None = None) -> list[GoldenTest]:
        if category and category.strip() and category.strip().lower() != "all":
            rows = self._execute_fetchall(
                """
                SELECT id, bn_input, expected_clean, expected_vocalized, category,
                       notes, created_by, created_at, updated_at
                FROM golden_tests
                WHERE LOWER(category) = LOWER(?)
                ORDER BY category ASC, id ASC
                """,
                (category.strip(),),
            )
        else:
            rows = self._execute_fetchall(
                """
                SELECT id, bn_input, expected_clean, expected_vocalized, category,
                       notes, created_by, created_at, updated_at
                FROM golden_tests
                ORDER BY category ASC, id ASC
                """
            )
        return [_row_to_golden_test(r) for r in rows]

    def delete_golden_test(self, test_id: int) -> bool:
        sql = self._sql("DELETE FROM golden_tests WHERE id = ?")

        def _do_delete(conn: Any) -> bool:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, (int(test_id),))
                    return cur.rowcount > 0
            cursor = conn.execute(sql, (int(test_id),))
            return cursor.rowcount > 0

        return bool(self._run_atomic_stmt(_do_delete))

    # --- Workbench settings (with encrypted API key support) ---

    def get_workbench_settings(self, *, include_secret: bool = False) -> dict[str, Any]:
        rows = self._execute_fetchall(
            "SELECT key, value, updated_by, updated_at FROM workbench_settings"
        )
        raw_map: dict[str, str] = {}
        latest_updated_at = ""
        latest_updated_by = ""
        for r in rows:
            key = str(r["key"])
            raw_map[key] = str(r["value"])
            ts = str(r["updated_at"] or "")
            if ts and ts >= latest_updated_at:
                latest_updated_at = ts
                latest_updated_by = str(r["updated_by"] or "")

        result: dict[str, Any] = {}
        for key, default_val in DEFAULT_WORKBENCH_SETTINGS.items():
            if key in raw_map:
                result[key] = _deserialize_setting(key, raw_map[key])
            else:
                result[key] = default_val

        effective_base_url = str(result.get("ai_base_url") or "")
        stored_api_key = raw_map.get("ai_api_key", "")
        env_api_key = os.environ.get("NVIDIA_NIM_API_KEY", "").strip()
        allow_env_fallback = bool(env_api_key) and is_default_ai_base_url(effective_base_url)
        decrypt_error = False

        if stored_api_key:
            decrypted, ok = _decrypt_api_key(stored_api_key)
            api_key_source = "db"
            api_key_configured = True
            if ok and decrypted:
                resolved_secret = decrypted
                api_key_hint = _mask_api_key_hint(decrypted)
            else:
                resolved_secret = ""
                api_key_hint = "••••"
                decrypt_error = not ok
        elif allow_env_fallback:
            resolved_secret = env_api_key
            api_key_source = "env"
            api_key_configured = True
            api_key_hint = _mask_api_key_hint(env_api_key)
        else:
            resolved_secret = ""
            api_key_source = "none"
            api_key_configured = False
            api_key_hint = ""

        result["api_key_configured"] = api_key_configured
        result["api_key_source"] = api_key_source
        result["api_key_hint"] = api_key_hint
        if decrypt_error:
            result["api_key_decrypt_error"] = True
        result["updated_by"] = latest_updated_by
        result["updated_at"] = latest_updated_at

        if include_secret:
            result["ai_api_key"] = resolved_secret
        return result

    def update_workbench_settings(
        self,
        updates: dict[str, Any],
        *,
        updated_by: str = "",
    ) -> dict[str, Any]:
        if not isinstance(updates, dict):
            raise ValueError("updates must be a dict")

        now_iso = _utc_now_iso()
        actor = (updated_by or "").strip()
        upsert_rows: list[tuple[str, str, str, str]] = []
        delete_api_key = bool(updates.get("clear_api_key"))

        for key in DEFAULT_WORKBENCH_SETTINGS:
            if key in updates and updates[key] is not None:
                upsert_rows.append((key, _serialize_setting(key, updates[key]), actor, now_iso))

        if "ai_api_key" in updates:
            raw_key = "" if updates["ai_api_key"] is None else str(updates["ai_api_key"]).strip()
            if raw_key == "":
                delete_api_key = True
            else:
                delete_api_key = False
                upsert_rows.append(("ai_api_key", _encrypt_api_key(raw_key), actor, now_iso))

        upsert_sql = self._sql(
            """
            INSERT INTO workbench_settings (key, value, updated_by, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """
        )
        del_key_sql = self._sql("DELETE FROM workbench_settings WHERE key = 'ai_api_key'")

        def _do_update(conn: Any) -> None:
            if self.storage_backend == "postgres":
                with conn.cursor() as cur:
                    if delete_api_key:
                        cur.execute(del_key_sql)
                    if upsert_rows:
                        cur.executemany(upsert_sql, upsert_rows)
            else:
                if delete_api_key:
                    conn.execute(del_key_sql)
                if upsert_rows:
                    conn.executemany(upsert_sql, upsert_rows)

        if delete_api_key or upsert_rows:
            self._run_write(_do_update)

        return self.get_workbench_settings(include_secret=False)
