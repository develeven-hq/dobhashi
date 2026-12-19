"""Synchronize auto-generated reference tables inside README.md from live code & data.

Managed marker blocks in README.md:
- ``AUTO_LEXICON_STATS``  (from data/perso_arabic_lexicon.json & data/affix_rules.json)
- ``AUTO_PREFIX_RULES``   (from data/affix_rules.json & engine.PREFIX_IPA_HINTS)
- ``AUTO_SUFFIX_RULES``   (from data/affix_rules.json & engine.SUFFIX_IPA_HINTS)
- ``AUTO_RENDERER_MAP``   (from renderer.py, g2p.py, and engine.py)
- ``AUTO_VARIANT_RULES``  (from g2p.py & engine.py)

Usage:
    python scripts/sync_readme.py --write
    python scripts/sync_readme.py --check
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import engine  # noqa: E402
import g2p  # noqa: E402
import renderer  # noqa: E402

DEFAULT_README_PATH = REPO_ROOT / "README.md"
LEXICON_JSON_PATH = REPO_ROOT / "data" / "perso_arabic_lexicon.json"
AFFIX_JSON_PATH = REPO_ROOT / "data" / "affix_rules.json"

BLOCK_ORDER = (
    "AUTO_LEXICON_STATS",
    "AUTO_PREFIX_RULES",
    "AUTO_SUFFIX_RULES",
    "AUTO_RENDERER_MAP",
    "AUTO_VARIANT_RULES",
)


def _start_marker(name: str) -> str:
    return f"<!-- {name}:START -->"


def _end_marker(name: str) -> str:
    return f"<!-- {name}:END -->"


def _codepoint(ch: str) -> str:
    return " ".join(f"U+{ord(c):04X}" for c in ch)


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _render_lexicon_stats() -> str:
    lexicon = json.loads(LEXICON_JSON_PATH.read_text(encoding="utf-8"))
    affixes = json.loads(AFFIX_JSON_PATH.read_text(encoding="utf-8"))

    total = len(lexicon)
    phrase_count = sum(1 for item in lexicon if " " in item.get("bn_word", ""))
    single_count = total - phrase_count
    origin_counts = Counter(item.get("origin", "unknown") for item in lexicon)
    category_counts = Counter(item.get("category", "unknown") for item in lexicon)
    prefixes = affixes.get("prefixes", [])
    suffixes = affixes.get("suffixes", [])

    origin_rows = "\n".join(
        f"| `{origin}` | {count} |"
        for origin, count in sorted(origin_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    category_rows = "\n".join(
        f"| `{category}` | {count} |"
        for category, count in sorted(category_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    )

    return "\n".join(
        [
            "| Metric | Count |",
            "| --- | ---: |",
            f"| Seed lexicon entries (`data/perso_arabic_lexicon.json`) | {total} |",
            f"| Single-word entries | {single_count} |",
            f"| Multi-word phrase entries (contains space) | {phrase_count} |",
            f"| Prefix rules (`data/affix_rules.json`) | {len(prefixes)} |",
            f"| Suffix rules (`data/affix_rules.json`) | {len(suffixes)} |",
            "",
            "**Seed Lexicon Breakdown by Origin**",
            "",
            "| Origin | Entries |",
            "| --- | ---: |",
            origin_rows,
            "",
            "**Seed Lexicon Breakdown by Category**",
            "",
            "| Category | Entries |",
            "| --- | ---: |",
            category_rows,
        ]
    )


def _render_prefix_rules() -> str:
    affixes = json.loads(AFFIX_JSON_PATH.read_text(encoding="utf-8"))
    lines = [
        "| Bengali Prefix | Clean PA | Vocalized PA | IPA Hint |",
        "| --- | --- | --- | --- |",
    ]
    for rule in affixes.get("prefixes", []):
        bn = rule["bn_prefix"]
        pa = rule["pa_prefix"]
        pa_voc = rule["pa_vocalized_prefix"]
        ipa = engine.PREFIX_IPA_HINTS.get(g2p.normalize_bengali(bn)) or g2p.bengali_to_ipa(bn)
        lines.append(f"| `{_md_escape(bn)}-` | {_md_escape(pa)} | {_md_escape(pa_voc)} | `/{_md_escape(ipa)}/` |")
    return "\n".join(lines)


def _render_suffix_rules() -> str:
    affixes = json.loads(AFFIX_JSON_PATH.read_text(encoding="utf-8"))
    lines = [
        "| Bengali Suffix | Clean PA | Vocalized PA | IPA Hint | Join Behavior |",
        "| --- | --- | --- | --- | --- |",
    ]
    for rule in affixes.get("suffixes", []):
        bn = rule["bn_suffix"]
        pa = rule["pa_suffix"]
        pa_voc = rule["pa_vocalized_suffix"]
        ipa = engine.SUFFIX_IPA_HINTS.get(g2p.normalize_bengali(bn)) or g2p.bengali_to_ipa(bn)
        join_note = (
            "Direct join (except after `ہ`)"
            if pa in engine.DIRECT_JOIN_SUFFIXES
            else "ZWNJ after dual-joining stem"
        )
        lines.append(
            f"| `-{_md_escape(bn)}` | {_md_escape(pa)} | {_md_escape(pa_voc)} "
            f"| `/{_md_escape(ipa)}/` | {join_note} |"
        )
    return "\n".join(lines)


def _render_renderer_map() -> str:
    # 1. Consonants grouped with their Bengali source letters where direct
    ipa_to_bn: dict[str, list[str]] = {}
    for bn_ch, ipa_sym in g2p.CONSONANTS.items():
        ipa_to_bn.setdefault(ipa_sym, []).append(bn_ch)

    cons_lines = [
        "#### Consonants (`renderer.CONSONANT_MAP`)",
        "",
        "| Phoneme (IPA) | Bengali Source(s) | Clean PA | Aspirated (`ھ`) | Codepoint(s) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for ipa_sym, (base, aspirated) in renderer.CONSONANT_MAP.items():
        rendered_glyph = base + (renderer.DO_CHASHMI_HE if aspirated else "")
        bn_sources = " ".join(f"`{c}`" for c in ipa_to_bn.get(ipa_sym, []))
        if not bn_sources and ipa_sym == "s":
            bn_sources = "`শ` `ষ` `স` (before `ত`/`থ`/`ন`/`র`/`ল`)"
        elif not bn_sources:
            bn_sources = "—"
        asp_label = "Yes" if aspirated else "No"
        cons_lines.append(
            f"| `/{ipa_sym}/` | {bn_sources} | {rendered_glyph} | {asp_label} | `{_codepoint(rendered_glyph)}` |"
        )

    # 2. Vowels rendered directly via renderer._render_vowel
    vowel_syms = ("a", "ɔ", "i", "u", "e", "æ", "o", "oi", "ou")
    vowel_bn_labels = {
        "a": "`আ` / `া`",
        "ɔ": "`অ` / inherent",
        "i": "`ই`, `ঈ` / `ি`, `ী`",
        "u": "`উ`, `ঊ` / `ু`, `ূ`",
        "e": "`এ` / `ে`",
        "æ": "`অ্যা`, `এ্যা` / phala",
        "o": "`ও` / `ো` / harmonized `অ`",
        "oi": "`ঐ` / `ৈ`",
        "ou": "`ঔ` / `ৌ`",
    }
    vowel_lines = [
        "",
        "#### Vowels (`renderer._render_vowel`)",
        "",
        "| Phoneme (IPA) | Bengali Source | Initial (Clean / Voc) | Medial (Clean / Voc) | Final (Clean / Voc) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for sym in vowel_syms:
        ph = g2p.Phoneme(kind="V", symbol=sym)
        ic = renderer._render_vowel(ph, "initial", vocalized=False)
        iv = renderer._render_vowel(ph, "initial", vocalized=True)
        mc = renderer._render_vowel(ph, "medial", vocalized=False) or "*(omitted)*"
        mv = renderer._render_vowel(ph, "medial", vocalized=True)
        fc = renderer._render_vowel(ph, "final", vocalized=False)
        fv = renderer._render_vowel(ph, "final", vocalized=True)
        vowel_lines.append(
            f"| `/{sym}/` | {vowel_bn_labels[sym]} | {ic} / {iv} | {mc} / {mv} | {fc} / {fv} |"
        )

    # 3. Diacritics & Special Urdu/Shahmukhi Letters
    diacritics = [
        ("Zabar (fatha)", renderer.ZABAR, "Short `/a/` / `/ɔ/` / `/æ/` marker in vocalized mode"),
        ("Pesh (damma)", renderer.PESH, "Short `/u/` marker in vocalized mode"),
        ("Zer (kasra)", renderer.ZER, "Short `/i/` marker in vocalized mode"),
        ("Tashdid (shadda)", renderer.TASHDID, "Gemination (doubled consonant) in vocalized mode"),
        ("Do-Chashmi He", renderer.DO_CHASHMI_HE, "Aspiration marker appended after base stop/flap"),
        ("Noon Ghunna", renderer.NOON_GHUNNA, "Nasalization marker (`ঁ`, `জ্ঞ`, medial `ম`-ফলা)"),
        ("Heh Goal", renderer.HEH_GOAL, "Consonant `/h/` and word-final `/ɔ/` carrier"),
        ("Choti Ye", renderer.CHOTI_YE, "Glide `/j/`, `/i/`, medial `/e/`, medial `/æ/`"),
        ("Bari Ye", renderer.BARI_YE, "Word-final `/e/`, `/æ/`, and vowel-final glide `/j/`"),
        ("ZWNJ", engine.ZWNJ, "Breaks cursive joining at affix boundaries while keeping no space"),
    ]
    dia_lines = [
        "",
        "#### Diacritics & Special Letters (`renderer.py`)",
        "",
        "| Name | Glyph | Codepoint | Role |",
        "| --- | --- | --- | --- |",
    ]
    for name, ch, role in diacritics:
        display = "*(invisible)*" if ch == engine.ZWNJ else ch
        dia_lines.append(f"| {name} | {display} | `{_codepoint(ch)}` | {role} |")

    # 4. Numerals & Punctuation
    bn_digits = "০১২৩৪৫৬৭৮৯"
    pa_digits = bn_digits.translate(engine.BN_TO_PA_DIGITS)
    num_rows = [
        f"| `{bn_d}` | {pa_d} | `{_codepoint(pa_d)}` |"
        for bn_d, pa_d in zip(bn_digits, pa_digits, strict=True)
    ]
    num_lines = [
        "",
        "#### Numerals (`engine.BN_TO_PA_DIGITS`) & Punctuation",
        "",
        "| Bengali Digit | Perso-Arabic Digit | Codepoint |",
        "| --- | --- | --- |",
        *num_rows,
        "",
        "| Bengali Punctuation | Perso-Arabic Output | Codepoint |",
        "| --- | --- | --- |",
        "| `।` (danda) | ۔ (Urdu full stop) | `U+06D4` |",
    ]

    return "\n".join(cons_lines + vowel_lines + dia_lines + num_lines)


def _render_variant_rules() -> str:
    norm_rows = [
        "| Input Sequence | Canonical Output | Codepoint | Reason |",
        "| --- | --- | --- | --- |",
        "| `NFC` (all text) | Unicode NFC | — | Canonicalizes combining marks before parsing |",
        "| `য` + `়` (`U+09AF U+09BC`) | `য়` | `U+09DF` | Precomposed Bengali YYA (NFC composition exclusion) |",
        "| `ড` + `়` (`U+09A1 U+09BC`) | `ড়` | `U+09DC` | Precomposed Bengali RRA (NFC composition exclusion) |",
        "| `ঢ` + `়` (`U+09A2 U+09BC`) | `ঢ়` | `U+09DD` | Precomposed Bengali RHA (NFC composition exclusion) |",
        "| `ে` + `া` (`U+09C7 U+09BE`) | `ো` | `U+09CB` | Merges split O-kar into single codepoint |",
        "| `ে` + `ৗ` (`U+09C7 U+09D7`) | `ৌ` | `U+09CC` | Merges split AU-kar into single codepoint |",
    ]

    fold_rows = [
        "",
        "**Orthographic Variant Folding for Lookup (`g2p.VARIANT_FOLD_TABLE`)**",
        "",
        "Used strictly when building/querying `bn_canonical` so long/short vowel spelling variants match the same curated root without altering displayed Bengali text.",
        "",
        "| Source Variant | Folded Form | Codepoints |",
        "| --- | --- | --- |",
    ]
    for src_ord, dst_val in sorted(g2p.VARIANT_FOLD_TABLE.items()):
        src = chr(src_ord)
        if dst_val is None:
            fold_rows.append(f"| `{src}` | *(deleted)* | `{_codepoint(src)}` -> *(removed)* |")
        else:
            dst = chr(dst_val) if isinstance(dst_val, int) else dst_val
            fold_rows.append(f"| `{src}` | `{dst}` | `{_codepoint(src)}` -> `{_codepoint(dst)}` |")

    non_joining = " ".join(
        f"`{ch}`" for ch in sorted(engine.NON_LEFT_JOINING - {" "}, key=ord)
    )
    direct_join = " ".join(
        f"`{s}` (`{_codepoint(s)}`)" for s in sorted(engine.DIRECT_JOIN_SUFFIXES)
    )
    join_rows = [
        "",
        "**Perso-Arabic Affix Joining Sets (`engine.py`)**",
        "",
        f"- **Non-left-joining letters (`NON_LEFT_JOINING`):** {non_joining} (plus ASCII space)",
        f"- **Direct-join suffixes (`DIRECT_JOIN_SUFFIXES`):** {direct_join} (attached without ZWNJ unless stem ends in `ہ`)",
    ]

    return "\n".join(norm_rows + fold_rows + join_rows)


def generate_blocks() -> dict[str, str]:
    """Generate the canonical Markdown body for every auto-synced README block."""
    return {
        "AUTO_LEXICON_STATS": _render_lexicon_stats(),
        "AUTO_PREFIX_RULES": _render_prefix_rules(),
        "AUTO_SUFFIX_RULES": _render_suffix_rules(),
        "AUTO_RENDERER_MAP": _render_renderer_map(),
        "AUTO_VARIANT_RULES": _render_variant_rules(),
    }


def _extract_block_bounds(content: str, name: str) -> tuple[int, int] | None:
    start = _start_marker(name)
    end = _end_marker(name)
    s_idx = content.find(start)
    if s_idx == -1:
        return None
    body_start = s_idx + len(start)
    e_idx = content.find(end, body_start)
    if e_idx == -1:
        return None
    return body_start, e_idx


def _apply_blocks(content: str, blocks: dict[str, str]) -> str:
    updated = content
    for name in BLOCK_ORDER:
        bounds = _extract_block_bounds(updated, name)
        if bounds is None:
            raise ValueError(f"Missing marker pair for {name} in README.md")
        body_start, e_idx = bounds
        replacement = f"\n{blocks[name]}\n"
        updated = updated[:body_start] + replacement + updated[e_idx:]
    return updated


def find_drifted_blocks(readme_path: Path = DEFAULT_README_PATH) -> list[str]:
    """Return names of missing or out-of-sync auto-generated blocks."""
    content = readme_path.read_text(encoding="utf-8")
    blocks = generate_blocks()
    drifted: list[str] = []
    for name in BLOCK_ORDER:
        bounds = _extract_block_bounds(content, name)
        if bounds is None:
            drifted.append(f"{name} (missing markers)")
            continue
        body_start, e_idx = bounds
        actual = content[body_start:e_idx]
        expected = f"\n{blocks[name]}\n"
        if actual != expected:
            drifted.append(name)
    return drifted


def check_readme(readme_path: Path = DEFAULT_README_PATH) -> bool:
    """Return True if all auto-generated blocks in ``readme_path`` match live code & data."""
    if not readme_path.exists():
        return False
    return len(find_drifted_blocks(readme_path)) == 0


def sync_readme(readme_path: Path = DEFAULT_README_PATH) -> bool:
    """Rewrite all auto-generated blocks in ``readme_path``. Returns True if modified."""
    original = readme_path.read_text(encoding="utf-8")
    updated = _apply_blocks(original, generate_blocks())
    if updated == original:
        return False
    readme_path.write_text(updated, encoding="utf-8")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync or verify auto-generated reference tables in README.md."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="Update marked blocks in README.md.")
    mode.add_argument("--check", action="store_true", help="Fail with exit code 1 if stale.")
    parser.add_argument(
        "--readme",
        type=Path,
        default=DEFAULT_README_PATH,
        help="Path to README.md (default: repository root README.md).",
    )
    args = parser.parse_args(argv)

    if args.write:
        changed = sync_readme(args.readme)
        if changed:
            print(f"Updated auto-synced blocks in {args.readme}")
        else:
            print(f"No changes needed; {args.readme} is already up to date.")
        return 0

    drifted = find_drifted_blocks(args.readme)
    if not drifted:
        print(f"README sync check passed: {args.readme} matches live code and seed data.")
        return 0

    print(
        f"README sync check FAILED for {args.readme}. Out-of-date block(s): "
        + ", ".join(drifted),
        file=sys.stderr,
    )
    print("Run: python scripts/sync_readme.py --write", file=sys.stderr)
    original = args.readme.read_text(encoding="utf-8")
    try:
        expected = _apply_blocks(original, generate_blocks())
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    diff = difflib.unified_diff(
        original.splitlines(keepends=True),
        expected.splitlines(keepends=True),
        fromfile=f"{args.readme} (current)",
        tofile=f"{args.readme} (expected)",
        n=2,
    )
    sys.stderr.writelines(diff)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
