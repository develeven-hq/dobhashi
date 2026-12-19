"""Interactive CLI and built-in test suite for the Dobhashi transliteration demo.

Modes:
1. Run Test Suite — Diverse linguistic & pipeline test sentences with trace tables.
2. Interactive Sentence Mode — Type any Bengali sentence for live clean/vocalized trace.
3. Live Exception Override — Inspect review_queue, add SQLite override, re-run live.
4. Wikipedia Page Demo — Fetch bn.wikipedia.org article and export RTL output_wiki.html.
"""

from __future__ import annotations

import argparse
import sys
import unicodedata

from db import DEFAULT_DB_PATH, DobhashiDB
from engine import DobhashiEngine, TransliterationResult
from wiki_demo import DEFAULT_USER_AGENT, WikiFetchError, generate_wiki_preview

TEST_SENTENCES: list[tuple[str, str]] = [
    (
        "Phrases & Authentic Arabic/Persian Roots",
        "আসসালামু আলাইকুম! জরুরী ও জরুরি কলম, গরীব, ফকীর, জুলুম, সবর, ইজ্জত ও আদালত।",
    ),
    (
        "Inflections & Prefix + Root Decomposition",
        "জরুরীভাবে বেআইনি খবরদারি, কিতাবগুলোতে খবরটা এবং বাংলাদেশি মানুষদেরকে দেখাতে হবে।",
    ),
    (
        "Inherent অ Deletion & Vowel Harmony (Native G2P)",
        "কমল ও সকল নয়ন, মধু ও অতি সুন্দর আকাশ দেখলাম।",
    ),
    (
        "Conjuncts, Phalas & Sibilant Assimilation",
        "সত্য বিজ্ঞান স্বাধীন ক্ষমা রক্ষা জ্ঞান পদ্ম ও বিস্তার।",
    ),
    (
        "Nasalization, Bengali Numerals & Mixed English / URLs",
        "১৯৭১ থেকে ২০২৬ সালে চাঁদ উঠেছে Python 3.12 এবং https://bn.wikipedia.org/wiki/ঢাকা দেখুন [১২] [1]।",
    ),
]


def _display_width(text: str) -> int:
    """Estimate terminal display width, skipping zero-width & combining marks."""
    width = 0
    for ch in text:
        cat = unicodedata.category(ch)
        if cat in ("Mn", "Cf"):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _pad(text: str, width: int) -> str:
    pad_len = max(0, width - _display_width(text))
    return text + (" " * pad_len)


def print_trace_table(result: TransliterationResult) -> None:
    """Print clean sentence, vocalized sentence, and a structured token trace table."""
    print(f"  Original  : {result.original}")
    print(f"  Clean PA  : {result.clean}")
    print(f"  Vocalized : {result.vocalized}")

    headers = ("Original", "Source Layer", "IPA", "Clean PA", "Vocalized PA")
    rows = [
        (
            tok["original"],
            tok["source_layer"],
            tok["ipa"] or "-",
            tok["clean"],
            tok["vocalized"],
        )
        for tok in result.tokens
    ]
    if not rows:
        print("  (No transliteratable tokens)")
        return

    widths = [
        max(_display_width(h), *(max(_display_width(r[idx]), 1) for r in rows))
        for idx, h in enumerate(headers)
    ]

    sep = "  +-" + "-+-".join("-" * w for w in widths) + "-+"
    header_line = "  | " + " | ".join(_pad(h, widths[i]) for i, h in enumerate(headers)) + " |"

    print(sep)
    print(header_line)
    print(sep)
    for row in rows:
        line = "  | " + " | ".join(_pad(row[i], widths[i]) for i in range(len(headers))) + " |"
        print(line)
    print(sep)


def run_test_suite(engine: DobhashiEngine) -> None:
    """Mode 1: Run the built-in multi-category transliteration verification suite."""
    print("\n=== Dobhashi Built-in Test Suite ===")
    print(f"SQLite DB: {engine.db.db_path} ({engine.db.count_lexicon()} lexicon entries seeded)\n")

    for idx, (label, sentence) in enumerate(TEST_SENTENCES, start=1):
        print(f"[{idx}] {label}")
        result = engine.transliterate(sentence, log_unknown=True)
        print_trace_table(result)
        print()

    queue = engine.db.get_review_queue(limit=15)
    print(f"Review Queue Snapshot ({len(queue)} unseen G2P fallback words logged):")
    for item in queue:
        print(
            f"  - {item.bn_word} -> {item.auto_output} "
            f"(IPA: /{item.ipa_guess}/, seen: {item.seen_count})"
        )


def interactive_sentence_mode(engine: DobhashiEngine) -> None:
    """Mode 2: Prompt for arbitrary Bengali sentences and display live traces."""
    print("\n=== Interactive Sentence Mode ===")
    print("Type any Bengali sentence (or press Enter / 'q' to return to menu).\n")
    while True:
        try:
            text = input("Bengali > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not text or text.lower() in ("q", "quit", "exit"):
            return
        result = engine.transliterate(text, log_unknown=True)
        print()
        print_trace_table(result)
        print()


def live_exception_override_mode(engine: DobhashiEngine) -> None:
    """Mode 3: Inspect review_queue, add a custom SQLite override, and re-run live."""
    print("\n=== Live Exception Override ===")
    queue = engine.db.get_review_queue(limit=25)
    if not queue:
        print("Review queue is empty. Running a sample sentence first to populate it...")
        engine.transliterate("কলম দিয়ে মধু ও সত্য লিখলাম।", log_unknown=True)
        queue = engine.db.get_review_queue(limit=25)

    print("\nTop words in review_queue:")
    for idx, item in enumerate(queue, start=1):
        sample_preview = (
            item.sample_sentence[:60] + "..."
            if len(item.sample_sentence) > 60
            else item.sample_sentence
        )
        print(
            f"  {idx:2d}. {item.bn_word}  |  auto: {item.auto_output}  |  "
            f"IPA: /{item.ipa_guess}/  |  seen: {item.seen_count}  |  sample: {sample_preview}"
        )

    try:
        choice = input("\nEnter Bengali word (or # from list, empty to cancel): ").strip()
        if not choice:
            return
        sample_sentence = ""
        if choice.isdigit() and 1 <= int(choice) <= len(queue):
            selected = queue[int(choice) - 1]
            bn_word = selected.bn_word
            sample_sentence = selected.sample_sentence
            default_ipa = selected.ipa_guess
        else:
            bn_word = choice
            default_ipa = ""

        before_sentence = sample_sentence or bn_word
        print(f"\nBefore override ({before_sentence}):")
        print_trace_table(engine.transliterate(before_sentence, log_unknown=False))

        pa_clean = input(f"\nCustom Clean Perso-Arabic for '{bn_word}': ").strip()
        if not pa_clean:
            print("Cancelled (no Perso-Arabic value provided).")
            return
        pa_voc = input(
            f"Custom Vocalized Perso-Arabic (Enter to reuse '{pa_clean}'): "
        ).strip() or pa_clean
        ipa = input(
            f"IPA transcription (Enter to keep '{default_ipa}'): "
        ).strip() or default_ipa
        test_sentence = input(
            f"Sentence to re-run (Enter to use '{before_sentence}'): "
        ).strip() or before_sentence
    except (EOFError, KeyboardInterrupt):
        print()
        return

    entry = engine.db.upsert_lexicon_entry(
        bn_word=bn_word,
        pa_clean=pa_clean,
        pa_vocalized=pa_voc,
        ipa=ipa,
        category="custom_override",
        allow_suffix_split=True,
        priority=95,
    )
    print(f"\nSaved override to SQLite: {entry.bn_word} -> {entry.pa_clean} ({entry.pa_vocalized})")
    print("\nAfter override (live re-run):")
    print_trace_table(engine.transliterate(test_sentence, log_unknown=True))


def wikipedia_demo_mode(engine: DobhashiEngine) -> None:
    """Mode 4: Fetch a Bengali Wikipedia article and save an RTL HTML preview."""
    print("\n=== Bengali Wikipedia RTL Preview Demo ===")
    try:
        title = input("Bengali Wikipedia title [ঢাকা]: ").strip() or "ঢাকা"
        mode = input("Rendering mode ('clean' or 'vocalized') [clean]: ").strip().lower() or "clean"
        if mode not in ("clean", "vocalized"):
            print("Invalid mode; defaulting to 'clean'.")
            mode = "clean"
        output_file = input("Output HTML filename [output_wiki.html]: ").strip() or "output_wiki.html"
    except (EOFError, KeyboardInterrupt):
        print()
        return

    print(f"\nFetching '{title}' from bn.wikipedia.org...")
    try:
        stats = generate_wiki_preview(
            title=title,
            output_path=output_file,
            mode=mode,
            user_agent=DEFAULT_USER_AGENT,
            engine=engine,
        )
    except WikiFetchError as exc:
        print(f"Error: {exc}")
        return

    print(f"\nDone! Saved standalone RTL HTML: {stats.output_path}")
    print(f"Title : {stats.title_bn} -> {stats.title_pa}")
    print(f"Nodes : {stats.nodes_converted} Bengali DOM text nodes converted")
    print(f"Layers: {stats.layer_counts}")


def interactive_menu(engine: DobhashiEngine) -> None:
    """Run the main 4-option interactive CLI menu."""
    while True:
        print("\n========================================================")
        print("  Dobhashi Bengali -> Perso-Arabic Transliteration Demo ")
        print("========================================================")
        print("  1. Run Test Suite (loanwords, suffixes, G2P, conjuncts)")
        print("  2. Interactive Sentence Mode")
        print("  3. Live Exception Override (inspect review_queue & add)")
        print("  4. Wikipedia Page Demo (export output_wiki.html)")
        print("  0. Exit")
        try:
            choice = input("\nSelect mode [1-4, 0 to exit]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye!")
            return

        if choice == "1":
            run_test_suite(engine)
        elif choice == "2":
            interactive_sentence_mode(engine)
        elif choice == "3":
            live_exception_override_mode(engine)
        elif choice == "4":
            wikipedia_demo_mode(engine)
        elif choice in ("0", "q", "quit", "exit"):
            print("Goodbye!")
            return
        else:
            print("Invalid selection. Please choose 1, 2, 3, 4, or 0.")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Dobhashi Bengali-to-Perso-Arabic transliteration CLI demo."
    )
    parser.add_argument(
        "--db",
        default=DEFAULT_DB_PATH,
        help=f"Path to SQLite database (default: {DEFAULT_DB_PATH}).",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Run the built-in test suite non-interactively and exit.",
    )
    parser.add_argument(
        "--text",
        help="Transliterate a single Bengali text string and print trace table.",
    )
    parser.add_argument(
        "--wiki",
        metavar="TITLE",
        help="Fetch and export a Bengali Wikipedia article to output_wiki.html.",
    )
    parser.add_argument(
        "--output",
        default="output_wiki.html",
        help="Output HTML path when using --wiki (default: output_wiki.html).",
    )
    parser.add_argument(
        "--mode",
        choices=("clean", "vocalized"),
        default="clean",
        help="Rendering mode for --wiki (default: clean).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    with DobhashiDB(db_path=args.db) as db, DobhashiEngine(db=db) as engine:
        if args.test:
            run_test_suite(engine)
            return 0
        if args.text:
            result = engine.transliterate(args.text, log_unknown=True)
            print_trace_table(result)
            return 0
        if args.wiki:
            try:
                stats = generate_wiki_preview(
                    title=args.wiki,
                    output_path=args.output,
                    mode=args.mode,
                    engine=engine,
                )
            except WikiFetchError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            print(f"Saved {stats.output_path} ({stats.title_bn} -> {stats.title_pa})")
            return 0

        interactive_menu(engine)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
