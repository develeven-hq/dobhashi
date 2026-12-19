"""Phoneme-to-Perso-Arabic (Dobhashi / Urdu-Shahmukhi Unicode) renderer.

Renders an intermediate phonemic representation (from ``g2p.py``) into two
orthographic modes:
- ``clean``: Natural Dobhashi / Urdu-style readability without cluttering diacritics.
- ``vocalized``: Explicit diacritics (zabar, zer, pesh, tashdid) for exact pronunciation.

Orthographic standard enforced:
- Aspirated stops: base consonant + Do-Chashmi He (ھ, U+06BE)
- Retroflexes: ٹ, ڈ, ڑ
- Nasalization: Noon Ghunna (ں, U+06BA)
- Sibilants: /ʃ/ -> ش, /s/ -> س
- Word-initial vowels: Alif (ا) carrier (آ, اِ/اِی, اُ/اُو, اے, او)
"""

from __future__ import annotations

from dataclasses import dataclass

from g2p import Phoneme

# Urdu / Perso-Arabic Unicode diacritics and special letters
ZABAR = "\u064e"          # َ  (fatha)
PESH = "\u064f"           # ُ  (damma)
ZER = "\u0650"            # ِ  (kasra)
TASHDID = "\u0651"        # ّ  (shadda)
DO_CHASHMI_HE = "\u06be"  # ھ  (aspiration marker)
NOON_GHUNNA = "\u06ba"    # ں  (nasalization)
HEH_GOAL = "\u06c1"       # ہ  (/h/)
CHOTI_YE = "\u06cc"       # ی
BARI_YE = "\u06d2"        # ے

# Base consonant IPA -> Perso-Arabic glyph (unaspirated base, aspirated flag)
CONSONANT_MAP: dict[str, tuple[str, bool]] = {
    "k": ("ک", False),
    "kʰ": ("ک", True),
    "g": ("گ", False),
    "gʰ": ("گ", True),
    "ŋ": ("نگ", False),
    "tʃ": ("چ", False),
    "tʃʰ": ("چ", True),
    "dʒ": ("ج", False),
    "dʒʰ": ("ج", True),
    "ʈ": ("ٹ", False),
    "ʈʰ": ("ٹ", True),
    "ɖ": ("ڈ", False),
    "ɖʰ": ("ڈ", True),
    "ɽ": ("ڑ", False),
    "ɽʰ": ("ڑ", True),
    "t": ("ت", False),
    "tʰ": ("ت", True),
    "d": ("د", False),
    "dʰ": ("د", True),
    "n": ("ن", False),
    "p": ("پ", False),
    "pʰ": ("پ", True),
    "b": ("ب", False),
    "bʰ": ("ب", True),
    "m": ("م", False),
    "r": ("ر", False),
    "l": ("ل", False),
    "ʃ": ("ش", False),
    "s": ("س", False),
    "h": (HEH_GOAL, False),
    "j": (CHOTI_YE, False),
}


@dataclass(frozen=True)
class RenderedWord:
    """Both Perso-Arabic rendering modes produced from a phoneme sequence."""

    clean: str
    vocalized: str


def _render_consonant(phoneme: Phoneme, vocalized: bool) -> str:
    """Render a consonant phoneme into Perso-Arabic Unicode."""
    base, aspirated = CONSONANT_MAP.get(phoneme.symbol, ("", False))
    if not base:
        return ""

    if aspirated:
        # Standard Urdu order: base + (tashdid if geminate & vocalized) + Do-Chashmi He
        if phoneme.geminate and vocalized:
            return base + TASHDID + DO_CHASHMI_HE
        return base + DO_CHASHMI_HE

    if phoneme.geminate and vocalized:
        return base + TASHDID
    return base


def _render_vowel(
    phoneme: Phoneme,
    position: str,
    vocalized: bool,
    next_is_geminate_or_cluster: bool = False,
) -> str:
    """Render a vowel phoneme based on word position (initial / medial / final)."""
    sym = phoneme.symbol
    nasal_mark = NOON_GHUNNA if phoneme.nasal else ""

    if position == "initial":
        if sym == "a":
            core = "آ"
        elif sym == "ɔ":
            core = "ا" + ZABAR if vocalized else "ا"
        elif sym == "i":
            if vocalized:
                core = "ا" + ZER if next_is_geminate_or_cluster else "ا" + ZER + CHOTI_YE
            else:
                core = "ای"
        elif sym == "u":
            if vocalized:
                core = "ا" + PESH if next_is_geminate_or_cluster else "ا" + PESH + "و"
            else:
                core = "ا" + PESH if next_is_geminate_or_cluster else "او"
        elif sym == "e":
            core = "ا" + BARI_YE
        elif sym == "æ":
            core = ("ا" + ZABAR + BARI_YE) if vocalized else ("ا" + BARI_YE)
        elif sym == "o":
            core = "او"
        elif sym == "oi":
            core = ("اوئ" + ZER + CHOTI_YE) if vocalized else "اوئی"
        elif sym == "ou":
            core = ("اوؤ" + PESH) if vocalized else "اوؤ"
        else:
            core = "ا"
        return core + nasal_mark

    if position == "final":
        if sym == "a":
            core = (ZABAR + "ا") if vocalized else "ا"
        elif sym == "ɔ":
            core = (ZABAR + HEH_GOAL) if vocalized else HEH_GOAL
        elif sym == "i":
            core = (ZER + CHOTI_YE) if vocalized else CHOTI_YE
        elif sym == "u":
            core = (PESH + "و") if vocalized else "و"
        elif sym == "e":
            core = BARI_YE
        elif sym == "æ":
            core = (ZABAR + BARI_YE) if vocalized else BARI_YE
        elif sym == "o":
            core = "و"
        elif sym == "oi":
            core = ("وئ" + ZER + CHOTI_YE) if vocalized else "وئی"
        elif sym == "ou":
            core = ("وؤ" + PESH) if vocalized else "وؤ"
        else:
            core = ""
        return core + nasal_mark

    # Medial position
    if sym == "a":
        core = (ZABAR + "ا") if vocalized else "ا"
    elif sym == "ɔ":
        # Natural abjad omits medial /ɔ/ in clean mode; explicit zabar in vocalized mode
        core = ZABAR if vocalized else ""
    elif sym == "i":
        core = (ZER + CHOTI_YE) if vocalized else CHOTI_YE
    elif sym == "u":
        core = (PESH + "و") if vocalized else "و"
    elif sym == "e":
        core = CHOTI_YE
    elif sym == "æ":
        core = (ZABAR + CHOTI_YE) if vocalized else CHOTI_YE
    elif sym == "o":
        core = "و"
    elif sym == "oi":
        core = ("وئ" + ZER + CHOTI_YE) if vocalized else "وئی"
    elif sym == "ou":
        core = ("وؤ" + PESH) if vocalized else "وؤ"
    else:
        core = ""
    return core + nasal_mark


def render_phonemes(phonemes: list[Phoneme]) -> RenderedWord:
    """Render a phoneme list into both ``clean`` and ``vocalized`` Perso-Arabic."""
    if not phonemes:
        return RenderedWord(clean="", vocalized="")

    clean_parts: list[str] = []
    voc_parts: list[str] = []
    n = len(phonemes)

    for idx, p in enumerate(phonemes):
        if p.kind == "C":
            # Word-final glide /j/ after vowel (e.g., সময় -> ʃɔmoj) renders naturally as ے
            if idx == n - 1 and p.symbol == "j" and idx > 0 and phonemes[idx - 1].kind == "V":
                clean_parts.append(BARI_YE)
                voc_parts.append(BARI_YE)
                continue
            clean_parts.append(_render_consonant(p, vocalized=False))
            voc_parts.append(_render_consonant(p, vocalized=True))
        else:
            if idx == 0:
                position = "initial"
            elif idx == n - 1:
                position = "final"
            else:
                position = "medial"

            # Check if initial vowel is followed by a geminate or consonant cluster
            next_heavy = False
            if idx + 1 < n and phonemes[idx + 1].kind == "C":
                if phonemes[idx + 1].geminate:
                    next_heavy = True
                elif idx + 2 < n and phonemes[idx + 2].kind == "C":
                    next_heavy = True

            # Insert hamza carrier if two vowels are adjacent (hiatus, e.g., বই -> boi)
            if idx > 0 and phonemes[idx - 1].kind == "V":
                if p.symbol == "i":
                    clean_parts.append("ئی" + (NOON_GHUNNA if p.nasal else ""))
                    voc_parts.append("ئ" + ZER + CHOTI_YE + (NOON_GHUNNA if p.nasal else ""))
                    continue
                if p.symbol == "u":
                    clean_parts.append("ؤ" + (NOON_GHUNNA if p.nasal else ""))
                    voc_parts.append("ؤ" + PESH + (NOON_GHUNNA if p.nasal else ""))
                    continue
                if p.symbol == "e":
                    clean_parts.append("ئے" + (NOON_GHUNNA if p.nasal else ""))
                    voc_parts.append("ئے" + (NOON_GHUNNA if p.nasal else ""))
                    continue
                if p.symbol == "o":
                    clean_parts.append("ؤ" + (NOON_GHUNNA if p.nasal else ""))
                    voc_parts.append("ؤ" + (NOON_GHUNNA if p.nasal else ""))
                    continue

            clean_parts.append(
                _render_vowel(
                    p,
                    position=position,
                    vocalized=False,
                    next_is_geminate_or_cluster=next_heavy,
                )
            )
            voc_parts.append(
                _render_vowel(
                    p,
                    position=position,
                    vocalized=True,
                    next_is_geminate_or_cluster=next_heavy,
                )
            )

    return RenderedWord(clean="".join(clean_parts), vocalized="".join(voc_parts))
