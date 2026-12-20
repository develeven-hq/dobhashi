"""Main layered Bengali-to-Perso-Arabic (Dobhashi) transliteration pipeline.

Pipeline execution order (per token / phrase):
1. Normalize (NFC + Bengali nukta standardization)
2. Protect tokens (URLs, emails, Latin/English words, ASCII numbers, ASCII citations)
   and convert Bengali numerals (০-৯ -> ۰-۹)
3. Phrase match (longest-match lookup in ``lexicon_entries``)
4. Exact & variant-folded root lookup in ``lexicon_entries`` (``ী↔ি``, ``ূ↔ু``)
5. Morphological decomposition:
   - 5a: Iterative stem + suffix split via ``suffix_rules``
   - 5b: Prefix + root (+ optional suffixes) split via ``prefix_rules`` & ``suffix_rules``
6. Rule-based Bengali G2P fallback (``g2p.py``)
7. Phoneme-to-Perso-Arabic rendering (``renderer.py``) + ``review_queue`` logging
"""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Literal

from db import DEFAULT_DB_PATH, DobhashiDB, LexiconEntry, PrefixRule, SuffixRule
from g2p import (
    bengali_to_ipa,
    canonicalize_bn_variants,
    format_ipa,
    g2p_phonemes,
    normalize_bengali,
)
from renderer import render_phonemes

SourceLayer = Literal[
    "whitespace",
    "punctuation",
    "protected",
    "numeral",
    "phrase",
    "lexicon",
    "stem+suffix",
    "affix+root",
    "g2p_fallback",
]

ZWNJ = "\u200c"

# Perso-Arabic letters that never join to a following letter
NON_LEFT_JOINING = set("اآأإٱدڈذرڑزژوؤةےں ")

# Bengali digits -> Extended Arabic-Indic / Urdu-Persian digits (U+06F0..U+06F9)
BN_TO_PA_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "۰۱۲۳۴۵۶۷۸۹")

# Ordered tokenizer regex preserving exact whitespace, punctuation, and protected spans.
# IMPORTANT: Uses explicit [0-9] (never \d) so Bengali digits [০-৯] always match BN_NUM / BN_CITATION.
TOKEN_RE = re.compile(
    r"(?P<URL>https?://[^\s<>\"'()]+|www\.[^\s<>\"'()]+)"
    r"|(?P<EMAIL>[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})"
    r"|(?P<ASCII_CITATION>\[(?:[0-9]+|[a-zA-Z]{1,4}\s*[0-9]*)\])"
    r"|(?P<BN_CITATION>\[[০-৯]+\])"
    r"|(?P<LATIN>[A-Za-z][A-Za-z0-9_.-]*)"
    r"|(?P<ASCII_NUM>[0-9]+(?:[.,:/-][0-9]+)*)"
    r"|(?P<BN_NUM>[০-৯]+(?:[.,:/-][০-৯]+)*)"
    r"|(?P<BN_WORD>[\u0981-\u09e3\u09f0-\u09ff\u200c\u200d]+)"
    r"|(?P<WHITESPACE>\s+)"
    r"|(?P<PUNCT>.)",
    re.UNICODE,
)

PREFIX_IPA_HINTS: dict[str, str] = {
    "খোশ": "kʰoʃ",
    "হাম": "ham",
    "বে": "be",
    "বদ": "bɔd",
    "গর": "gɔr",
    "না": "na",
    "লা": "la",
}

SUFFIX_IPA_HINTS: dict[str, str] = {
    "গুলোতে": "gulote",
    "গুলোর": "gulor",
    "গুলোকে": "guloke",
    "গুলো": "gulo",
    "দেরকে": "derke",
    "ভাবে": "bʰabe",
    "সমূহ": "ʃɔmuho",
    "খানা": "kʰana",
    "নামা": "nama",
    "দারি": "dari",
    "দারী": "dari",
    "বাজি": "badʒi",
    "বাজী": "badʒi",
    "টাতে": "ʈate",
    "টাকে": "ʈake",
    "টিতে": "ʈite",
    "টিকে": "ʈike",
    "টার": "ʈar",
    "টির": "ʈir",
    "দের": "der",
    "দার": "dar",
    "বাজ": "badʒ",
    "হীন": "hin",
    "গত": "gɔto",
    "িক": "ik",
    "টা": "ʈa",
    "টি": "ʈi",
    "কে": "ke",
    "তে": "te",
    "এর": "er",
    "ের": "er",
    "র": "r",
    "\u09df": "j",
    "ে": "e",
    "ি": "i",
    "ী": "i",
}

# Suffixes that naturally attach directly in Urdu/Perso-Arabic script (no ZWNJ needed)
DIRECT_JOIN_SUFFIXES = {"ے", "ی", "\u0650ی"}


@dataclass
class TransliterationResult:
    """Complete result of transliterating a string with per-token trace metadata."""

    original: str
    clean: str
    vocalized: str
    tokens: list[dict[str, str]]
    segments: list[dict[str, str]]


def _last_base_char(text: str) -> str:
    """Return the last non-combining character in a Perso-Arabic string."""
    for ch in reversed(text):
        if unicodedata.category(ch) != "Mn":
            return ch
    return ""


def _join_pa_prefix(prefix_pa: str, stem_pa: str) -> str:
    """Attach a Perso-Arabic prefix to a root without spaces, using ZWNJ when dual-joining."""
    if not prefix_pa or not stem_pa:
        return prefix_pa + stem_pa
    last_base = _last_base_char(prefix_pa)
    if last_base in NON_LEFT_JOINING:
        return prefix_pa + stem_pa
    return prefix_pa + ZWNJ + stem_pa


def _join_pa_suffix(stem_pa: str, suffix_pa: str) -> str:
    """Attach a Perso-Arabic or Bengali suffix to a root without spaces."""
    if not stem_pa or not suffix_pa:
        return stem_pa + suffix_pa
    last_base = _last_base_char(stem_pa)
    if last_base in NON_LEFT_JOINING:
        return stem_pa + suffix_pa
    # Vocalic final suffixes (ے / ی) join naturally to consonants except heh-goal (ہ)
    if suffix_pa in DIRECT_JOIN_SUFFIXES and last_base != "ہ":
        return stem_pa + suffix_pa
    # Use ZWNJ to keep canonical root letter-shapes intact without inserting a space
    return stem_pa + ZWNJ + suffix_pa


def _prefix_ipa(rule: PrefixRule) -> str:
    return PREFIX_IPA_HINTS.get(rule.bn_prefix) or bengali_to_ipa(rule.bn_prefix)


def _suffix_ipa(rule: SuffixRule) -> str:
    return SUFFIX_IPA_HINTS.get(rule.bn_suffix) or bengali_to_ipa(rule.bn_suffix)


class DobhashiEngine:
    """Layered Bengali-to-Perso-Arabic transliteration engine."""

    def __init__(
        self,
        db: DobhashiDB | None = None,
        db_path: str | Path | None = None,
        convert_bn_digits: bool = True,
        cache_ttl: float = 30.0,
    ) -> None:
        self._owns_db = db is None
        self.db = db if db is not None else DobhashiDB(db_path=db_path)
        self.convert_bn_digits = convert_bn_digits
        self._batch_lexicon: dict[str, LexiconEntry] | None = None
        self._batch_canonical: dict[str, LexiconEntry] | None = None
        self._batch_phrases: tuple[dict[str, LexiconEntry], int] | None = None
        self._batch_prefixes: list[PrefixRule] | None = None
        self._batch_suffixes: list[SuffixRule] | None = None
        self._cache_lexicon: dict[str, LexiconEntry] | None = None
        self._cache_canonical: dict[str, LexiconEntry] | None = None
        self._cache_phrases: tuple[dict[str, LexiconEntry], int] | None = None
        self._cache_prefixes: list[PrefixRule] | None = None
        self._cache_suffixes: list[SuffixRule] | None = None
        self._cache_revision: int = -1
        self._cache_db_revision: int = -1
        self._cache_loaded_at: float = 0.0
        self._cache_ttl: float = cache_ttl
        self._lock = threading.RLock()

    def close(self) -> None:
        if self._owns_db:
            self.db.close()

    def __enter__(self) -> DobhashiEngine:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _load_snapshot(
        self,
    ) -> tuple[
        dict[str, LexiconEntry],
        dict[str, LexiconEntry],
        tuple[dict[str, LexiconEntry], int],
        list[PrefixRule],
        list[SuffixRule],
    ]:
        exact_map, canonical_map = self.db.get_all_lexicon_maps()
        phrase_map: dict[str, LexiconEntry] = {}
        max_words = 1
        for entry in exact_map.values():
            if " " in entry.bn_word:
                key = normalize_bengali(entry.bn_word)
                phrase_map[key] = entry
                canon_key = canonicalize_bn_variants(key)
                if canon_key not in phrase_map:
                    phrase_map[canon_key] = entry
                wc = len(key.split(" "))
                if wc > max_words:
                    max_words = wc
        prefixes = self.db.get_prefix_rules()
        suffixes = self.db.get_suffix_rules()
        return exact_map, canonical_map, (phrase_map, max_words), prefixes, suffixes

    def _ensure_cache(self) -> None:
        """Ensure in-memory lexicon/affix snapshot is fresh without N+1 DB round trips."""
        with self._lock:
            if self._batch_lexicon is not None:
                return
            now = time.monotonic()
            ttl_expired = (
                self.db.storage_backend == "postgres"
                and (now - self._cache_loaded_at) > self._cache_ttl
            )
            db_rev = self.db.get_lexicon_revision()
            if (
                self._cache_lexicon is None
                or self._cache_revision != self.db.revision
                or self._cache_db_revision != db_rev
                or ttl_expired
            ):
                (
                    self._cache_lexicon,
                    self._cache_canonical,
                    self._cache_phrases,
                    self._cache_prefixes,
                    self._cache_suffixes,
                ) = self._load_snapshot()
                self._cache_revision = self.db.revision
                self._cache_db_revision = db_rev
                self._cache_loaded_at = now

    def invalidate_cache(self) -> None:
        """Mark the in-memory lexicon/affix cache dirty with zero DB round trips.

        The next transliteration or preview call will lazily reload the snapshot once.
        """
        with self._lock:
            self._cache_revision = -1
            self._cache_db_revision = -1
            self._cache_loaded_at = 0.0

    def refresh_cache(self) -> None:
        """Force-refresh in-memory lexicon/phrase/affix caches."""
        with self._lock:
            self._cache_revision = -1
            self._cache_db_revision = -1
            db_rev = self.db.get_lexicon_revision()
            snap = self._load_snapshot()
            (
                self._cache_lexicon,
                self._cache_canonical,
                self._cache_phrases,
                self._cache_prefixes,
                self._cache_suffixes,
            ) = snap
            self._cache_revision = self.db.revision
            self._cache_db_revision = db_rev
            self._cache_loaded_at = time.monotonic()
            if self._batch_lexicon is not None:
                (
                    self._batch_lexicon,
                    self._batch_canonical,
                    self._batch_phrases,
                    self._batch_prefixes,
                    self._batch_suffixes,
                ) = snap

    @contextmanager
    def batch_mode(self) -> Iterator[None]:
        """Cache lexicon/affix rules and coalesce DB review_queue commits."""
        with self._lock:
            self._ensure_cache()
            self._batch_lexicon = self._cache_lexicon
            self._batch_canonical = self._cache_canonical
            self._batch_phrases = self._cache_phrases
            self._batch_prefixes = self._cache_prefixes
            self._batch_suffixes = self._cache_suffixes
            self.db.begin_batch()
            try:
                yield
            finally:
                self.db.end_batch()
                self._batch_lexicon = None
                self._batch_canonical = None
                self._batch_phrases = None
                self._batch_prefixes = None
                self._batch_suffixes = None

    def _lookup_lexicon(self, word: str) -> LexiconEntry | None:
        """Look up by exact Bengali word first, then by variant-folded canonical key."""
        if self._batch_lexicon is not None:
            hit = self._batch_lexicon.get(word)
            if hit is not None:
                return hit
            if self._batch_canonical is not None:
                return self._batch_canonical.get(canonicalize_bn_variants(word))
            return None
        self._ensure_cache()
        if self._cache_lexicon is not None:
            hit = self._cache_lexicon.get(word)
            if hit is not None:
                return hit
            if self._cache_canonical is not None:
                return self._cache_canonical.get(canonicalize_bn_variants(word))
        return None

    def _build_phrase_index(self) -> tuple[dict[str, LexiconEntry], int]:
        """Load multi-word phrases from SQLite for longest-match scanning."""
        phrases = self.db.get_phrases()
        phrase_map: dict[str, LexiconEntry] = {}
        max_words = 1
        for entry in phrases:
            key = normalize_bengali(entry.bn_word)
            phrase_map[key] = entry
            canon_key = canonicalize_bn_variants(key)
            if canon_key not in phrase_map:
                phrase_map[canon_key] = entry
            wc = len(key.split(" "))
            if wc > max_words:
                max_words = wc
        return phrase_map, max_words

    def _lookup_in_maps(
        self,
        word: str,
        exact_map: dict[str, LexiconEntry],
        canonical_map: dict[str, LexiconEntry],
    ) -> LexiconEntry | None:
        hit = exact_map.get(word)
        if hit is not None:
            return hit
        return canonical_map.get(canonicalize_bn_variants(word))

    def _split_stem_and_suffixes(
        self,
        word: str,
        suffix_rules: list[SuffixRule],
        depth: int = 0,
        exact_map: dict[str, LexiconEntry] | None = None,
        canonical_map: dict[str, LexiconEntry] | None = None,
    ) -> tuple[LexiconEntry, list[SuffixRule]] | None:
        """Iteratively strip longest matching suffixes until a lexicon root matches."""
        if depth >= 4:
            return None
        for rule in suffix_rules:
            if len(word) - len(rule.bn_suffix) >= 2 and word.endswith(rule.bn_suffix):
                stem = word[: -len(rule.bn_suffix)]
                if exact_map is not None and canonical_map is not None:
                    entry = self._lookup_in_maps(stem, exact_map, canonical_map)
                else:
                    entry = self._lookup_lexicon(stem)
                if entry is not None and entry.allow_suffix_split:
                    return entry, [rule]
                nested = self._split_stem_and_suffixes(
                    stem,
                    suffix_rules,
                    depth + 1,
                    exact_map=exact_map,
                    canonical_map=canonical_map,
                )
                if nested is not None:
                    base_entry, inner_rules = nested
                    return base_entry, inner_rules + [rule]
        return None

    def _split_prefix_root_suffixes(
        self,
        word: str,
        prefix_rules: list[PrefixRule],
        suffix_rules: list[SuffixRule],
        exact_map: dict[str, LexiconEntry] | None = None,
        canonical_map: dict[str, LexiconEntry] | None = None,
    ) -> tuple[PrefixRule, LexiconEntry, list[SuffixRule]] | None:
        """Match Perso-Arabic prefix + lexicon root (+ optional Bengali/PA suffixes)."""
        for pref in prefix_rules:
            if len(word) - len(pref.bn_prefix) < 2 or not word.startswith(pref.bn_prefix):
                continue
            rest = word[len(pref.bn_prefix) :]
            # Direct prefix + root match (e.g., গরহাজির, লাজবাব, নামঞ্জুর, বদহজম)
            if exact_map is not None and canonical_map is not None:
                entry = self._lookup_in_maps(rest, exact_map, canonical_map)
            else:
                entry = self._lookup_lexicon(rest)
            if entry is not None and entry.allow_suffix_split:
                return pref, entry, []
            # Prefix + root + suffixes (e.g., বেআইনি, বেআইনিভাবে, বদনামের)
            nested = self._split_stem_and_suffixes(
                rest,
                suffix_rules,
                exact_map=exact_map,
                canonical_map=canonical_map,
            )
            if nested is not None:
                base_entry, matched_suffixes = nested
                return pref, base_entry, matched_suffixes
        return None

    def _transliterate_bn_word(
        self,
        word: str,
        prefix_rules: list[PrefixRule],
        suffix_rules: list[SuffixRule],
        sample_sentence: str,
        log_unknown: bool,
        exact_map: dict[str, LexiconEntry] | None = None,
        canonical_map: dict[str, LexiconEntry] | None = None,
        pending_review: list[tuple[str, str, str, str]] | None = None,
    ) -> dict[str, str]:
        """Run layers 4-7 on a single normalized Bengali word."""
        # Layer 4: Exact & variant-folded root lookup in SQLite lexicon
        if exact_map is not None and canonical_map is not None:
            entry = self._lookup_in_maps(word, exact_map, canonical_map)
        else:
            entry = self._lookup_lexicon(word)
        if entry is not None:
            return {
                "original": word,
                "clean": entry.pa_clean,
                "vocalized": entry.pa_vocalized,
                "ipa": entry.ipa,
                "source_layer": "lexicon",
                "origin": entry.origin,
            }

        # Layer 5a: Iterative morphological stem + suffix split
        split_match = self._split_stem_and_suffixes(
            word,
            suffix_rules,
            exact_map=exact_map,
            canonical_map=canonical_map,
        )
        if split_match is not None:
            base_entry, matched_rules = split_match
            clean_out = base_entry.pa_clean
            voc_out = base_entry.pa_vocalized
            ipa_parts = [base_entry.ipa]
            for rule in matched_rules:
                clean_out = _join_pa_suffix(clean_out, rule.pa_suffix)
                voc_out = _join_pa_suffix(voc_out, rule.pa_vocalized_suffix)
                ipa_parts.append(_suffix_ipa(rule))
            return {
                "original": word,
                "clean": clean_out,
                "vocalized": voc_out,
                "ipa": "+".join(ipa_parts),
                "source_layer": "stem+suffix",
                "origin": base_entry.origin,
            }

        # Layer 5b: Perso-Arabic prefix + root (+ optional suffixes) split
        affix_match = self._split_prefix_root_suffixes(
            word,
            prefix_rules,
            suffix_rules,
            exact_map=exact_map,
            canonical_map=canonical_map,
        )
        if affix_match is not None:
            pref_rule, base_entry, matched_rules = affix_match
            clean_out = _join_pa_prefix(pref_rule.pa_prefix, base_entry.pa_clean)
            voc_out = _join_pa_prefix(pref_rule.pa_vocalized_prefix, base_entry.pa_vocalized)
            ipa_parts = [_prefix_ipa(pref_rule), base_entry.ipa]
            for rule in matched_rules:
                clean_out = _join_pa_suffix(clean_out, rule.pa_suffix)
                voc_out = _join_pa_suffix(voc_out, rule.pa_vocalized_suffix)
                ipa_parts.append(_suffix_ipa(rule))
            return {
                "original": word,
                "clean": clean_out,
                "vocalized": voc_out,
                "ipa": "+".join(ipa_parts),
                "source_layer": "affix+root",
                "origin": base_entry.origin,
            }

        # Layer 6 & 7: Rule-based Bengali G2P -> Perso-Arabic renderer + review queue
        phonemes = g2p_phonemes(word)
        ipa = format_ipa(phonemes)
        rendered = render_phonemes(phonemes)

        if log_unknown and word:
            if pending_review is not None:
                pending_review.append((word, rendered.clean, ipa, sample_sentence))
            else:
                self.db.log_review_word(
                    bn_word=word,
                    auto_output=rendered.clean,
                    ipa_guess=ipa,
                    sample_sentence=sample_sentence,
                )

        return {
            "original": word,
            "clean": rendered.clean,
            "vocalized": rendered.vocalized,
            "ipa": ipa,
            "source_layer": "g2p_fallback",
            "origin": "",
        }

    def _transliterate_with_snapshot(
        self,
        text: str,
        exact_map: dict[str, LexiconEntry],
        canonical_map: dict[str, LexiconEntry],
        phrase_index: tuple[dict[str, LexiconEntry], int],
        prefix_rules: list[PrefixRule],
        suffix_rules: list[SuffixRule],
        log_unknown: bool = True,
        sample_sentence: str | None = None,
    ) -> TransliterationResult:
        # Layer 1: NFC + Bengali nukta normalization
        normalized = normalize_bengali(text)
        context_sentence = normalized if sample_sentence is None else sample_sentence

        raw_tokens: list[tuple[str, str]] = [
            (m.lastgroup or "PUNCT", m.group(0)) for m in TOKEN_RE.finditer(normalized)
        ]

        phrase_map, max_phrase_words = phrase_index
        segments: list[dict[str, str]] = []
        trace_tokens: list[dict[str, str]] = []
        pending_review: list[tuple[str, str, str, str]] = []

        i = 0
        total = len(raw_tokens)
        while i < total:
            kind, value = raw_tokens[i]

            if kind == "WHITESPACE":
                segments.append(
                    {
                        "original": value,
                        "clean": value,
                        "vocalized": value,
                        "ipa": "",
                        "source_layer": "whitespace",
                        "origin": "",
                    }
                )
                i += 1
                continue

            # Layer 2: Protected tokens (URLs, emails, Latin/English, ASCII numbers & citations)
            if kind in ("URL", "EMAIL", "ASCII_CITATION", "LATIN", "ASCII_NUM"):
                tok = {
                    "original": value,
                    "clean": value,
                    "vocalized": value,
                    "ipa": "",
                    "source_layer": "protected",
                    "origin": "",
                }
                segments.append(tok)
                trace_tokens.append(tok)
                i += 1
                continue

            # Bengali digits and Bengali numeric citations ([১২] -> [۱۲])
            if kind in ("BN_NUM", "BN_CITATION"):
                converted = value.translate(BN_TO_PA_DIGITS) if self.convert_bn_digits else value
                tok = {
                    "original": value,
                    "clean": converted,
                    "vocalized": converted,
                    "ipa": "",
                    "source_layer": "numeral" if self.convert_bn_digits else "protected",
                    "origin": "",
                }
                segments.append(tok)
                trace_tokens.append(tok)
                i += 1
                continue

            # Punctuation (convert Bengali danda । -> Urdu full stop ۔)
            if kind == "PUNCT":
                mapped = "۔" if value == "।" else value
                seg = {
                    "original": value,
                    "clean": mapped,
                    "vocalized": mapped,
                    "ipa": "",
                    "source_layer": "punctuation",
                    "origin": "",
                }
                segments.append(seg)
                i += 1
                continue

            # Bengali word: Layer 3 (Longest-match multi-word phrase lookup)
            matched_phrase = False
            if max_phrase_words >= 2:
                word_indices = [i]
                scan = i
                while len(word_indices) < max_phrase_words and scan + 2 < total:
                    ws_kind, ws_val = raw_tokens[scan + 1]
                    nxt_kind, _ = raw_tokens[scan + 2]
                    if ws_kind == "WHITESPACE" and "\n" not in ws_val and nxt_kind == "BN_WORD":
                        word_indices.append(scan + 2)
                        scan += 2
                    else:
                        break

                for count in range(len(word_indices), 1, -1):
                    end_idx = word_indices[count - 1]
                    candidate_words = [raw_tokens[idx][1] for idx in word_indices[:count]]
                    candidate_key = " ".join(candidate_words)
                    phrase_entry = phrase_map.get(candidate_key) or phrase_map.get(
                        canonicalize_bn_variants(candidate_key)
                    )
                    if phrase_entry is not None:
                        original_span = "".join(
                            raw_tokens[k][1] for k in range(i, end_idx + 1)
                        )
                        tok = {
                            "original": original_span,
                            "clean": phrase_entry.pa_clean,
                            "vocalized": phrase_entry.pa_vocalized,
                            "ipa": phrase_entry.ipa,
                            "source_layer": "phrase",
                            "origin": phrase_entry.origin,
                        }
                        segments.append(tok)
                        trace_tokens.append(tok)
                        i = end_idx + 1
                        matched_phrase = True
                        break

            if matched_phrase:
                continue

            # Layers 4-7: Exact/variant root -> stem+suffix -> affix+root -> G2P fallback
            tok = self._transliterate_bn_word(
                word=value,
                prefix_rules=prefix_rules,
                suffix_rules=suffix_rules,
                sample_sentence=context_sentence,
                log_unknown=log_unknown,
                exact_map=exact_map,
                canonical_map=canonical_map,
                pending_review=pending_review,
            )
            segments.append(tok)
            trace_tokens.append(tok)
            i += 1

        if pending_review:
            self.db.log_review_words_bulk(pending_review)

        clean_text = "".join(s["clean"] for s in segments)
        vocalized_text = "".join(s["vocalized"] for s in segments)
        return TransliterationResult(
            original=text,
            clean=clean_text,
            vocalized=vocalized_text,
            tokens=trace_tokens,
            segments=segments,
        )

    def transliterate(
        self,
        text: str,
        log_unknown: bool = True,
        sample_sentence: str | None = None,
    ) -> TransliterationResult:
        """Transliterate arbitrary text while preserving whitespace and layout."""
        with self._lock:
            if self._batch_lexicon is not None:
                exact_map = self._batch_lexicon
                canonical_map = self._batch_canonical or {}
                phrase_index = self._batch_phrases or ({}, 1)
                prefix_rules = self._batch_prefixes or []
                suffix_rules = self._batch_suffixes or []
            else:
                self._ensure_cache()
                exact_map = self._cache_lexicon or {}
                canonical_map = self._cache_canonical or {}
                phrase_index = self._cache_phrases or ({}, 1)
                prefix_rules = self._cache_prefixes or []
                suffix_rules = self._cache_suffixes or []

        return self._transliterate_with_snapshot(
            text=text,
            exact_map=exact_map,
            canonical_map=canonical_map,
            phrase_index=phrase_index,
            prefix_rules=prefix_rules,
            suffix_rules=suffix_rules,
            log_unknown=log_unknown,
            sample_sentence=sample_sentence,
        )

    def preview_with_candidate(
        self,
        text: str,
        candidate: dict[str, Any],
    ) -> TransliterationResult:
        """Simulate transliterating ``text`` with a hypothetical lexicon entry without persisting."""
        raw_bn = str(candidate.get("bn_word", "")).strip()
        raw_pa = str(candidate.get("pa_clean", "")).strip()
        if not raw_bn or not raw_pa:
            raise ValueError("candidate must include non-empty 'bn_word' and 'pa_clean'")

        norm = normalize_bengali(raw_bn)
        canonical = canonicalize_bn_variants(norm)
        raw_voc = candidate.get("pa_vocalized")
        pa_voc = str(raw_voc).strip() if raw_voc and str(raw_voc).strip() else raw_pa
        sim_entry = LexiconEntry(
            id=-1,
            bn_word=norm,
            pa_clean=raw_pa,
            pa_vocalized=pa_voc,
            ipa=str(candidate.get("ipa", "")).strip(),
            category=str(candidate.get("category", "custom")).strip() or "custom",
            allow_suffix_split=bool(candidate.get("allow_suffix_split", True)),
            priority=int(candidate.get("priority", 100)),
            bn_canonical=canonical,
            origin=(str(candidate.get("origin", "custom")).strip().lower() or "custom"),
        )

        with self._lock:
            self._ensure_cache()
            exact_map = dict(self._cache_lexicon or {})
            canonical_map = dict(self._cache_canonical or {})
            base_phrase_map, max_words = self._cache_phrases or ({}, 1)
            phrase_map = dict(base_phrase_map)
            prefix_rules = list(self._cache_prefixes or [])
            suffix_rules = list(self._cache_suffixes or [])

        exact_map[norm] = sim_entry
        if canonical:
            canonical_map[canonical] = sim_entry
        if " " in norm:
            phrase_map[norm] = sim_entry
            if canonical:
                phrase_map[canonical] = sim_entry
            max_words = max(max_words, len(norm.split(" ")))

        return self._transliterate_with_snapshot(
            text=text,
            exact_map=exact_map,
            canonical_map=canonical_map,
            phrase_index=(phrase_map, max_words),
            prefix_rules=prefix_rules,
            suffix_rules=suffix_rules,
            log_unknown=False,
        )
