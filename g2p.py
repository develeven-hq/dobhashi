"""Rule-based Bengali Grapheme-to-Phoneme (G2P) converter.

Converts normalized Bengali words into an explicit intermediate phonemic
representation handling:
- NFC + Bengali nukta normalization (য়, ড়, ঢ়)
- Word-final inherent অ (/ɔ/) deletion (with conjunct/geminate retention)
- Bengali vowel harmony (অ -> /o/ before ই, উ, ক্ষ, য-ফলা, and medial closed syllables)
- Conjunct & phala rules: ক্ষ, জ্ঞ, য-ফলা, ব-ফলা, ম-ফলা, র-ফলা, রেফ, visarga
- Sibilant assimilation (শ/ষ/স -> /s/ before dental/alveolar consonants ত, থ, ন, র, ল)
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Literal

HASANTA = "\u09cd"
NUKTA = "\u09bc"
CHANDRABINDU = "\u0981"
ANUSVARA = "\u0982"
VISARGA = "\u0983"
KHANDA_TA = "\u09ce"
ZWJ = "\u200d"
ZWNJ = "\u200c"

# Independent Bengali vowels -> phoneme symbol (ऋ handled specially as r + i)
INDEPENDENT_VOWELS: dict[str, str] = {
    "অ": "ɔ",
    "আ": "a",
    "ই": "i",
    "ঈ": "i",
    "উ": "u",
    "ঊ": "u",
    "এ": "e",
    "ঐ": "oi",
    "ও": "o",
    "ঔ": "ou",
}

# Dependent vowel signs (kars) -> phoneme symbol (ৃ handled specially as r + i)
VOWEL_SIGNS: dict[str, str] = {
    "া": "a",
    "ি": "i",
    "ী": "i",
    "ু": "u",
    "ূ": "u",
    "ে": "e",
    "ৈ": "oi",
    "ো": "o",
    "ৌ": "ou",
}

# Core Bengali consonant -> base IPA symbol
CONSONANTS: dict[str, str] = {
    "ক": "k",
    "খ": "kʰ",
    "গ": "g",
    "ঘ": "gʰ",
    "ঙ": "ŋ",
    "চ": "tʃ",
    "ছ": "tʃʰ",
    "জ": "dʒ",
    "ঝ": "dʒʰ",
    "ঞ": "n",
    "ট": "ʈ",
    "ঠ": "ʈʰ",
    "ড": "ɖ",
    "ঢ": "ɖʰ",
    "ণ": "n",
    "ত": "t",
    "থ": "tʰ",
    "দ": "d",
    "ধ": "dʰ",
    "ন": "n",
    "প": "p",
    "ফ": "pʰ",
    "ব": "b",
    "ভ": "bʰ",
    "ম": "m",
    "য": "dʒ",
    "র": "r",
    "ল": "l",
    "শ": "ʃ",
    "ষ": "ʃ",
    "স": "ʃ",
    "হ": "h",
    "\u09dc": "ɽ",   # ড় (precomposed Bengali RRA)
    "\u09dd": "ɽʰ",  # ঢ় (precomposed Bengali RHA)
    "\u09df": "j",   # য় (precomposed Bengali YYA)
    KHANDA_TA: "t",
}

SIBILANTS = {"শ", "ষ", "স"}
# Dental/alveolar consonants that trigger sibilant assimilation to /s/
SIBILANT_ASSIMILATION_TARGETS = {"ত", "থ", "ন", "র", "ল"}
# Consonants after which medial ম-ফলা keeps its /m/ sound instead of nasal gemination
MA_PHALA_PRONOUNCED_AFTER = {"গ", "ঙ", "ট", "ণ", "ন", "ম", "ল"}


@dataclass
class Phoneme:
    """A single phonemic unit emitted by the Bengali G2P converter."""

    kind: Literal["C", "V"]
    symbol: str
    geminate: bool = False
    nasal: bool = False
    inherent: bool = False


@dataclass
class _SyllableChunk:
    """Internal orthographic syllable parsed from a Bengali word."""

    consonants: list[str] = field(default_factory=list)
    vowel: str | None = None
    inherent_vowel: bool = False
    vowel_nasal: bool = False
    explicit_halant: bool = False
    has_khanda_ta: bool = False
    is_ri_vowel: bool = False
    is_ri_kar: bool = False
    trailing_anusvara: bool = False
    trailing_visarga: bool = False
    has_japhala: bool = False
    has_kkho: bool = False
    has_ggo: bool = False
    has_raphala: bool = False


VARIANT_FOLD_TABLE = str.maketrans(
    {
        "ী": "ি",  # Bangla Academy spelling reform: long ii-kar -> short i-kar (জরুরী -> জরুরি)
        "ূ": "ু",  # long uu-kar -> short u-kar (শহীদ/কানূন -> কানুন)
        "ঈ": "ই",
        "ঊ": "উ",
    }
)


def normalize_bengali(text: str) -> str:
    """Apply NFC normalization and standardize Bengali nukta & split-kar forms.

    Note: Unicode NFC decomposes য়/ড়/ঢ় (composition exclusions) into base+nukta.
    We explicitly canonicalize them to their single-codepoint forms (U+09DF, U+09DC,
    U+09DD) so G2P parsing and SQLite lookups are 100% deterministic.
    """
    normalized = unicodedata.normalize("NFC", text)
    # Standardize decomposed nukta forms -> explicit precomposed codepoints
    normalized = normalized.replace("\u09af" + NUKTA, "\u09df")  # য + ় -> য়
    normalized = normalized.replace("\u09a1" + NUKTA, "\u09dc")  # ড + ় -> ড়
    normalized = normalized.replace("\u09a2" + NUKTA, "\u09dd")  # ঢ + ় -> ঢ়
    # Standardize split two-part vowel signs
    normalized = normalized.replace("\u09c7\u09be", "\u09cb")    # ে + া -> ো
    normalized = normalized.replace("\u09c7\u09d7", "\u09cc")    # ে + ৗ -> ৌ
    return normalized


def canonicalize_bn_variants(text: str) -> str:
    """Fold safe Bengali long/short vowel spelling variants for etymological root lookup."""
    return normalize_bengali(text).translate(VARIANT_FOLD_TABLE)


def _parse_chunks(word: str) -> list[_SyllableChunk]:
    """Parse a normalized Bengali word into orthographic syllable chunks."""
    chunks: list[_SyllableChunk] = []
    n = len(word)
    i = 0

    while i < n:
        ch = word[i]

        # Skip stray joiners
        if ch in (ZWJ, ZWNJ):
            i += 1
            continue

        # Independent vowels (including অ্যা -> /æ/ and ঋ -> /ri/)
        if ch in INDEPENDENT_VOWELS or ch == "ঋ":
            chunk = _SyllableChunk()
            if ch == "অ" and i + 2 < n and word[i + 1] == HASANTA and word[i + 2] == "য":
                # অ্যা (or অ্য) -> /æ/
                chunk.vowel = "æ"
                chunk.has_japhala = True
                i += 3
                if i < n and word[i] == "া":
                    i += 1
            elif ch == "এ" and i + 2 < n and word[i + 1] == HASANTA and word[i + 2] == "য":
                chunk.vowel = "æ"
                chunk.has_japhala = True
                i += 3
                if i < n and word[i] == "া":
                    i += 1
            elif ch == "ঋ":
                chunk.is_ri_vowel = True
                chunk.vowel = "i"
                i += 1
            else:
                chunk.vowel = INDEPENDENT_VOWELS[ch]
                # Word-initial অ behaves like inherent /ɔ/ for vowel harmony
                chunk.inherent_vowel = ch == "অ"
                i += 1

            # Consume trailing modifiers attached to this vowel
            while i < n and word[i] in (CHANDRABINDU, ANUSVARA, VISARGA):
                if word[i] == CHANDRABINDU:
                    chunk.vowel_nasal = True
                elif word[i] == ANUSVARA:
                    chunk.trailing_anusvara = True
                elif word[i] == VISARGA:
                    chunk.trailing_visarga = True
                i += 1

            chunks.append(chunk)
            continue

        # Khanda-ta (ৎ): coda /t/ without inherent vowel
        if ch == KHANDA_TA:
            chunk = _SyllableChunk(consonants=[KHANDA_TA], has_khanda_ta=True)
            i += 1
            chunks.append(chunk)
            continue

        # Consonant cluster + optional vowel sign + modifiers
        if ch in CONSONANTS:
            chunk = _SyllableChunk()
            chunk.consonants.append(ch)
            i += 1

            # Consume conjunct chain: (ZWJ? + HASANTA + ZWJ? + consonant)*
            while i < n:
                j = i
                if j < n and word[j] == ZWJ:
                    j += 1
                if j < n and word[j] == HASANTA:
                    j += 1
                    if j < n and word[j] == ZWJ:
                        j += 1
                    if j < n and word[j] in CONSONANTS and word[j] != KHANDA_TA:
                        chunk.consonants.append(word[j])
                        i = j + 1
                        continue
                    # Trailing explicit hasanta (suppresses inherent vowel)
                    chunk.explicit_halant = True
                    i = j
                    break
                break

            # Annotate special conjunct flags for lookahead vowel harmony
            if chunk.consonants == ["ক", "ষ"] or (
                len(chunk.consonants) >= 2
                and chunk.consonants[-2:] == ["ক", "ষ"]
            ):
                chunk.has_kkho = True
            if chunk.consonants == ["জ", "ঞ"]:
                chunk.has_ggo = True
            if len(chunk.consonants) >= 2 and chunk.consonants[-1] == "য":
                chunk.has_japhala = True
            if len(chunk.consonants) >= 2 and chunk.consonants[-1] == "র":
                chunk.has_raphala = True

            # Consume dependent vowel sign (kar) or ৃ
            if i < n and word[i] in VOWEL_SIGNS:
                chunk.vowel = VOWEL_SIGNS[word[i]]
                i += 1
            elif i < n and word[i] == "ৃ":
                chunk.is_ri_kar = True
                chunk.vowel = "i"
                i += 1
            elif not chunk.explicit_halant:
                chunk.vowel = "ɔ"
                chunk.inherent_vowel = True

            # Consume trailing modifiers (ঁ, ং, ঃ)
            while i < n and word[i] in (CHANDRABINDU, ANUSVARA, VISARGA):
                if word[i] == CHANDRABINDU:
                    chunk.vowel_nasal = True
                elif word[i] == ANUSVARA:
                    chunk.trailing_anusvara = True
                elif word[i] == VISARGA:
                    chunk.trailing_visarga = True
                i += 1

            chunks.append(chunk)
            continue

        # Standalone modifiers if malformed
        if ch == ANUSVARA:
            chunks.append(_SyllableChunk(trailing_anusvara=True))
            i += 1
            continue
        if ch == VISARGA:
            chunks.append(_SyllableChunk(trailing_visarga=True))
            i += 1
            continue

        # Skip any unexpected non-Bengali character inside word
        i += 1

    return chunks


def _next_triggers_harmony(chunks: list[_SyllableChunk], idx: int) -> bool:
    """Return True if chunk[idx + 1] triggers Bengali অ -> /o/ vowel harmony."""
    if idx + 1 >= len(chunks):
        return False
    nxt = chunks[idx + 1]
    if nxt.vowel in ("i", "u") or nxt.is_ri_kar or nxt.is_ri_vowel:
        return True
    if nxt.has_kkho or nxt.has_japhala:
        return True
    return False


def _should_delete_final_inherent(chunks: list[_SyllableChunk], idx: int) -> bool:
    """Decide whether a word-final inherent অ should be deleted."""
    chunk = chunks[idx]
    if idx != len(chunks) - 1 or not chunk.inherent_vowel:
        return False
    if chunk.trailing_anusvara or chunk.trailing_visarga:
        return False
    # Never delete the only vowel of a monosyllabic word
    if len(chunks) == 1:
        return False
    # Retain final inherent vowel (as /o/) after conjunct clusters or geminates
    if len(chunk.consonants) > 1:
        return False
    # Retain final inherent vowel after হ following a vowel (e.g., দেহ -> deho)
    if chunk.consonants == ["হ"]:
        return False
    # Retain if previous syllable ended with visarga (geminates this consonant, e.g., দুঃখ -> dukkʰo)
    if idx > 0 and chunks[idx - 1].trailing_visarga:
        return False
    return True


def _convert_consonants(
    chunk: _SyllableChunk,
    is_initial: bool,
    geminate_first: bool,
) -> tuple[list[Phoneme], str | None, bool]:
    """Convert a chunk's consonant cluster into Phoneme objects.

    Returns:
        (consonant_phonemes, vowel_override, force_nasal_vowel)
    """
    cs = chunk.consonants
    if not cs:
        return [], None, False

    vowel_override: str | None = None
    force_nasal = False

    # 1. Special conjunct: ক্ষ (ক + ষ) -> initial /kʰ/, medial /kkʰ/
    if cs == ["ক", "ষ"]:
        return [Phoneme("C", "kʰ", geminate=not is_initial)], None, False

    # 2. Special conjunct: জ্ঞ (জ + ঞ) -> initial /gæ̃/, medial /ggɔ̃/ (or /ggæ̃/ with া)
    if cs == ["জ", "ঞ"]:
        force_nasal = True
        if is_initial:
            if chunk.inherent_vowel or chunk.vowel == "a":
                vowel_override = "æ"
            return [Phoneme("C", "g", geminate=False)], vowel_override, force_nasal
        if chunk.vowel == "a":
            vowel_override = "æ"
        elif chunk.inherent_vowel:
            vowel_override = "ɔ"
        return [Phoneme("C", "g", geminate=True)], vowel_override, force_nasal

    # 3. Handle 3-consonant cluster ending in phala, e.g., লক্ষ্মী (ক+ষ+ম), ন্ত্য, স্ত্র
    if len(cs) == 3 and cs[:2] == ["ক", "ষ"] and cs[2] == "ম":
        return [Phoneme("C", "kʰ", geminate=not is_initial)], None, True

    # 4. Handle 2-consonant phalas
    if len(cs) == 2:
        c1, c2 = cs

        # রেফ (র + C): keep /r/ + C (e.g. ধর্ম -> dʰɔrmo, সূর্য -> ʃurdʒo)
        if c1 == "র":
            if c2 == "য":
                return [Phoneme("C", "r"), Phoneme("C", "dʒ")], None, False
            return [Phoneme("C", "r"), Phoneme("C", CONSONANTS[c2])], None, False

        # য-ফলা (C + য)
        if c2 == "য":
            sym = CONSONANTS[c1]
            if is_initial:
                if chunk.inherent_vowel or chunk.vowel == "a":
                    vowel_override = "æ"
                return [Phoneme("C", sym, geminate=geminate_first)], vowel_override, False
            # Medial/final য-ফলা geminates preceding consonant
            if chunk.vowel == "a" and c1 == "হ":
                vowel_override = "æ"
            return [Phoneme("C", sym, geminate=True)], vowel_override, False

        # ব-ফলা (C + ব)
        if c2 == "ব":
            sym = CONSONANTS[c1]
            if is_initial:
                # Word-initial ব-ফলা is silent (e.g. স্বাধীন -> ʃadʰin, দ্বার -> dar)
                return [Phoneme("C", sym, geminate=geminate_first)], None, False
            # Medial/final ব-ফলা geminates the preceding consonant (e.g. বিশ্ব -> biʃʃo)
            return [Phoneme("C", sym, geminate=True)], None, False

        # ম-ফলা (C + ম)
        if c2 == "ম":
            sym = CONSONANTS[c1]
            if is_initial:
                # Initial ম-ফলা is silent and nasalizes following vowel (e.g. স্মরণ)
                return [Phoneme("C", sym, geminate=geminate_first)], None, True
            if c1 in MA_PHALA_PRONOUNCED_AFTER:
                # Pronounced /m/ after গ, ঙ, ট, ণ, ন, ম, ল (e.g. জন্ম -> dʒɔnmo)
                return [Phoneme("C", sym), Phoneme("C", "m")], None, False
            # Medial/final ম-ফলা: nasalized gemination (e.g. পদ্ম -> pɔddõ, আত্মা -> attã)
            return [Phoneme("C", sym, geminate=True)], None, True

        # র-ফলা (C + র)
        if c2 == "র":
            sym = "s" if c1 in SIBILANTS else CONSONANTS[c1]
            # Word-initial C+র+inherent অ rounds to /o/ (e.g. প্রথম -> protʰom)
            if is_initial and chunk.inherent_vowel:
                vowel_override = "o"
            return [Phoneme("C", sym), Phoneme("C", "r")], vowel_override, False

        # Identical consonant pair (e.g., ত্ত, ক্ক, ন্ন, ম্ম, ল্ল) -> single geminate
        if c1 == c2:
            return [Phoneme("C", CONSONANTS[c1], geminate=True)], None, False

        # Sibilant assimilation before dental/alveolar consonants (ত, থ, ন, র, ল)
        if c1 in SIBILANTS and c2 in SIBILANT_ASSIMILATION_TARGETS:
            return [Phoneme("C", "s"), Phoneme("C", CONSONANTS[c2])], None, False

    # 5. General consonant cluster (1, 2, or 3+ consonants)
    phonemes: list[Phoneme] = []
    idx = 0
    while idx < len(cs):
        c = cs[idx]
        nxt = cs[idx + 1] if idx + 1 < len(cs) else None

        # Handle trailing য/ব/ম phala in 3-consonant clusters (e.g., স্ত্য, ন্ত্ব)
        if idx == len(cs) - 1 and len(cs) >= 3 and c in ("য", "ব", "ম"):
            if c == "ম":
                force_nasal = True
            idx += 1
            continue

        # Sibilant assimilation inside longer clusters (e.g., স্ত্র)
        if c in SIBILANTS and nxt in SIBILANT_ASSIMILATION_TARGETS:
            sym = "s"
        else:
            sym = CONSONANTS[c]

        # Collapse adjacent identical consonants in cluster
        if nxt == c:
            phonemes.append(Phoneme("C", sym, geminate=True))
            idx += 2
            continue

        phonemes.append(Phoneme("C", sym, geminate=(idx == 0 and geminate_first)))
        idx += 1

    return phonemes, vowel_override, force_nasal


def g2p_phonemes(word: str) -> list[Phoneme]:
    """Convert a single Bengali word into a structured list of Phoneme objects."""
    norm = normalize_bengali(word)
    chunks = _parse_chunks(norm)
    if not chunks:
        return []

    # Pre-compute which final chunk deletes its inherent vowel
    final_deleted = _should_delete_final_inherent(chunks, len(chunks) - 1)

    output: list[Phoneme] = []
    pending_visarga_geminate = False

    for idx, chunk in enumerate(chunks):
        is_initial = idx == 0
        is_final = idx == len(chunks) - 1

        # Independent ঋ -> /r/ + /i/
        if chunk.is_ri_vowel:
            output.append(Phoneme("C", "r"))
            output.append(Phoneme("V", "i", nasal=chunk.vowel_nasal))
            if chunk.trailing_anusvara:
                output.append(Phoneme("C", "ŋ"))
            if chunk.trailing_visarga:
                if is_final:
                    output.append(Phoneme("C", "h"))
                else:
                    pending_visarga_geminate = True
            continue

        # Convert consonant cluster
        cons_phonemes, vowel_override, force_nasal = _convert_consonants(
            chunk,
            is_initial=is_initial,
            geminate_first=pending_visarga_geminate,
        )
        pending_visarga_geminate = False
        output.extend(cons_phonemes)

        # Dependent ৃ-কার adds /r/ before /i/
        if chunk.is_ri_kar:
            output.append(Phoneme("C", "r"))

        # Determine vowel
        vowel_sym = vowel_override if vowel_override is not None else chunk.vowel
        nasal = chunk.vowel_nasal or force_nasal

        if vowel_sym is not None:
            if is_final and final_deleted and vowel_override is None:
                # Word-final inherent অ deleted (e.g., কলম -> kɔlom, আকাশ -> akaʃ)
                pass
            else:
                if chunk.inherent_vowel and vowel_override is None:
                    # Rule 1: Vowel harmony (অ -> o before ই, উ, ক্ষ, য-ফলা)
                    if _next_triggers_harmony(chunks, idx):
                        vowel_sym = "o"
                    # Rule 2: Preserved word-final inherent অ after conjuncts rounds to /o/
                    # (e.g., সত্য -> ʃotto, পদ্ম -> pɔddõ, ধর্ম -> dʰɔrmo)
                    elif is_final and len(chunks) > 1:
                        vowel_sym = "o"
                    # Rule 3: Medial inherent অ in non-initial closed syllable rounds to /o/
                    # (e.g., কলম -> kɔlom, গরম -> gɔrom)
                    elif (
                        not is_initial
                        and idx == len(chunks) - 2
                        and final_deleted
                        and len(chunks) >= 3
                    ):
                        vowel_sym = "o"

                output.append(
                    Phoneme(
                        kind="V",
                        symbol=vowel_sym,
                        nasal=nasal,
                        inherent=chunk.inherent_vowel and vowel_override is None,
                    )
                )

        if chunk.trailing_anusvara:
            output.append(Phoneme("C", "ŋ"))

        if chunk.trailing_visarga:
            if is_final:
                output.append(Phoneme("C", "h"))
            else:
                pending_visarga_geminate = True

    return output


def format_ipa(phonemes: list[Phoneme]) -> str:
    """Format a list of Phoneme objects into a clean IPA string."""
    parts: list[str] = []
    for p in phonemes:
        if p.kind == "C":
            if p.geminate:
                if p.symbol.endswith("ʰ"):
                    base = p.symbol[:-1]
                    if base in ("tʃ", "dʒ"):
                        parts.append(base[0] + p.symbol)
                    else:
                        parts.append(base + p.symbol)
                elif p.symbol in ("tʃ", "dʒ"):
                    parts.append(p.symbol[0] + p.symbol)
                else:
                    parts.append(p.symbol + p.symbol)
            else:
                parts.append(p.symbol)
        else:
            sym = p.symbol + ("\u0303" if p.nasal else "")
            parts.append(unicodedata.normalize("NFC", sym))
    return "".join(parts)


def bengali_to_ipa(word: str) -> str:
    """Convert a single Bengali word to an IPA string via rule-based G2P."""
    return format_ipa(g2p_phonemes(word))
