# Dobhashi (دوبھاشی) — Bengali-to-Perso-Arabic Transliteration Studio

Dobhashi converts modern Bengali (`bn`) text and Bengali Wikipedia articles into readable, pronunciation-preserving Perso-Arabic script (`bn-Arab`, following Urdu/Shahmukhi Unicode conventions).

Every word is rendered in **two synchronized modes**:

- **Clean mode:** Natural everyday readability without cluttering short-vowel marks (for example, `ضروری`, `خبرگلور`, `بنگلہ دیش`).
- **Vocalized mode:** Explicit diacritics (`zabar` َ, `zer` ِ, `pesh` ُ, `tashdid` ّ) showing exact intended pronunciation (for example, `ضَرُورِی`, `خَبَرگُلور`, `بَنگلَہ دیش`).

This README is written so **linguists, reviewers, and contributors can understand every rule that shapes a transliterated sentence without reading Python code**. All reference tables marked with auto-sync comments are verified against the live code and seed JSON files on every CI check (`scripts/sync_readme.py --check`).

---

## Table of Contents

1. [What the Workbench Does](#what-the-workbench-does)
2. [Current Lexicon & Rule Inventory](#current-lexicon--rule-inventory)
3. [How a Sentence Is Transliterated (7-Layer Pipeline)](#how-a-sentence-is-transliterated-7-layer-pipeline)
4. [Worked Sentence Trace](#worked-sentence-trace)
5. [Normalization & Variant Folding Rules](#normalization--variant-folding-rules)
6. [Affix Rules (Prefixes & Suffixes)](#affix-rules-prefixes--suffixes)
7. [Complete Bengali G2P & Pronunciation Rules](#complete-bengali-g2p--pronunciation-rules)
8. [Perso-Arabic Renderer Reference](#perso-arabic-renderer-reference)
9. [Exception Handling, Precedence & Team Workflow](#exception-handling-precedence--team-workflow)
10. [Transliteration Changelog](#transliteration-changelog)
11. [Local Setup & Verification](#local-setup--verification)
12. [Teammate Onboarding & Shared Memory](#teammate-onboarding--shared-memory)

---

## What the Workbench Does

Dobhashi Studio is a collaborative web workbench (React/Vite SPA served behind FastAPI) with **7 tabs**:

| Tab | Purpose |
| --- | --- |
| **Translator** | Paste any Bengali text to view live Clean & Vocalized RTL output alongside a token-by-token layer breakdown (`phrase`, `lexicon`, `stem+suffix`, `affix+root`, `g2p_fallback`, `numeral`, `protected`). Supports **Flag Mode** to click any word and file a Correction Note directly. |
| **Notes** | Collaborative triage queue for flagged words. Tracks status (`open`, `ai_ready`, `needs_discussion`, `resolved`, `dismissed`), supports discussion comments, **Bengali Gloss** context, **Root vs. Word** preview before saving, and optional **NVIDIA NIM (Nemotron) AI** suggestions (single or batched from the client). |
| **Lexicon & Rules** | Browse, search, add, edit, and delete curated lexicon entries, prefix rules, and suffix rules. Includes a **Seed Diff** view comparing live DB entries against the repository JSON seeds and one-click JSON exports (`lexicon`, `custom`, `affixes`, `golden`). |
| **Scanner** | Paste up to 100,000 characters of Bengali text to surface frequent unknown (`g2p_fallback`) words, inspect context sentences, and flag or queue them for review in bulk. |
| **Golden Tests** | Manage regression test sentences (`bn_input` → expected Clean & Vocalized outputs) and run the full suite against the live engine after editing rules or lexicon entries. |
| **Wikipedia** | Launch live RTL-converted Bengali Wikipedia articles via the Wikimedia REST proxy. Interactive pages inject **Flag Mode** and **Bengali Gloss** tooltips directly on words (oversized pages cleanly unwrap interactive `<w>` spans to stay under Vercel's 4.5 MB body cap). |
| **Settings** | Configure AI trigger mode (`auto` / `manual`), OpenAI-compatible base URL, Nemotron model, few-shot example settings, encrypted API key storage (`DOBHASHI_SETTINGS_SECRET`), and the editable Orthography Style Guide. |

---

## Current Lexicon & Rule Inventory

<!-- AUTO_LEXICON_STATS:START -->
| Metric | Count |
| --- | ---: |
| Seed lexicon entries (`data/perso_arabic_lexicon.json`) | 724 |
| Single-word entries | 716 |
| Multi-word phrase entries (contains space) | 8 |
| Prefix rules (`data/affix_rules.json`) | 7 |
| Suffix rules (`data/affix_rules.json`) | 36 |

**Seed Lexicon Breakdown by Origin**

| Origin | Entries |
| --- | ---: |
| `arabic` | 465 |
| `persian` | 225 |
| `bengali` | 15 |
| `turkic` | 10 |
| `proper_noun` | 8 |
| `english` | 1 |

**Seed Lexicon Breakdown by Category**

| Category | Entries |
| --- | ---: |
| `loanword` | 662 |
| `proper_noun` | 33 |
| `phrase` | 15 |
| `irregular` | 8 |
| `core` | 6 |
<!-- AUTO_LEXICON_STATS:END -->

---

## How a Sentence Is Transliterated (7-Layer Pipeline)

When a Bengali sentence enters `DobhashiEngine.transliterate()`, it passes through seven deterministic layers in strict order. The first layer that matches a token wins and records its `source_layer` for transparency in the Workbench.

```text
Raw Bengali Input
  │
  ▼
Layer 1: Normalize (NFC + precomposed য়/ড়/ঢ় + split-kar merging)
  │
  ▼
Layer 2: Tokenize, Protect LTR Spans & Convert Numerals / Danda
  ├── URLs, emails, English/Latin words, ASCII numbers & citations ──► protected (untouched)
  ├── Bengali numerals (০-৯) & citations ([১২]) ─────────────────────► numeral (۰-۹)
  └── Punctuation: Bengali danda (।) ────────────────────────────────► punctuation (۔)
  │
  ▼ (for remaining Bengali words)
Layer 3: Longest-Match Multi-Word Phrase Lookup
  └── Scans consecutive Bengali words on the same line (no newline) ──► phrase
  │
  ▼ (if no phrase matched)
Layer 4: Exact & Variant-Folded Lexicon Lookup
  ├── First checks exact normalized bn_word
  └── Then checks variant-folded bn_canonical (ী→ি, ূ→ু, ঈ→ই, ঊ→উ) ─► lexicon
  │
  ▼ (if not in lexicon)
Layer 5: Morphological Decomposition (Root Must Have allow_suffix_split = true)
  ├── 5a. Iterative Stem + Suffix(es) (up to 4 stacked suffixes) ────► stem+suffix
  └── 5b. Prefix + Root (+ optional stacked suffixes) ───────────────► affix+root
  │
  ▼ (if still unmatched)
Layer 6: Rule-Based Bengali G2P (g2p.py)
  └── Syllables, vowel harmony, final schwa deletion, phalas, sibilants
  │
  ▼
Layer 7: Perso-Arabic Renderer (renderer.py) + Review Queue Logging
  └── Outputs Clean & Vocalized Urdu/Shahmukhi Unicode ──────────────► g2p_fallback
```

### Important Layer Details

- **Layer 2 tokenization:** Uses explicit `[0-9]` (never `\d`) so Bengali digits `[০-৯]` are always classified as `BN_NUM` or `BN_CITATION` rather than `ASCII_NUM`.
- **Layer 3 phrase matching:** Never crosses a newline (`\n`). Checks longest candidate phrase first down to 2 words, using both exact and variant-folded keys.
- **Layer 5a minimum stem length:** A suffix is only stripped if at least **2 characters remain** in the stem. Up to **4 nested suffixes** can be stripped recursively (longest suffix rule checked first).
- **Layer 5b minimum rest length:** A prefix is only stripped if at least **2 characters remain** after the prefix. That remainder is checked first as a direct root (`allow_suffix_split = true`), then via iterative suffix stripping.
- **Layer 7 logging:** When `log_unknown=True` (and `DOBHASHI_READ_ONLY` is not `1`), words that reach `g2p_fallback` are recorded in `review_queue` with their auto-output, IPA guess, hit count, and sample sentence.

---

## Worked Sentence Trace

Take this single natural Bengali sentence that exercises **every layer** in the pipeline:

> **Input:** `আসসালামু আলাইকুম, আমি ২০২৫ সালে জরুরী বেআইনি খবরগুলোর জন্য বই পড়ি (https://example.com)।`
>
> **Clean PA:** `السلام علیکم, آمی ۲۰۲۵ سالے ضروری بےآئینی خبرگلور جونو بوئی پوڑی (https://example.com)۔`
>
> **Vocalized PA:** `اَلسَّلامُ عَلَیکُم, آمِی ۲۰۲۵ سالے ضَرُورِی بےآئِینِی خَبَرگُلور جونّو بوئِی پوڑِی (https://example.com)۔`

*(Verified directly against `DobhashiEngine.transliterate()`.)*

| # | Bengali Token | Layer | Clean PA | Vocalized PA | IPA / Breakdown | Why This Output Was Chosen |
| ---: | --- | --- | --- | --- | --- | --- |
| 1 | `আসসালামু আলাইকুম` | `phrase` | السلام علیکم | اَلسَّلامُ عَلَیکُم | `assalamu alaikum` | Matched as a 2-word Arabic phrase in Layer 3 before single-word lookup. |
| 2 | `,` | `punctuation` | `,` | `,` | — | Preserved as punctuation. |
| 3 | `আমি` | `g2p_fallback` | آمی | آمِی | `ami` | Not in loanword lexicon; G2P renders initial `আ` → `آ`, medial `ম` → `م`, final `ি` → `ی` (`ِی`). |
| 4 | `২০২৫` | `numeral` | ۲۰۲۵ | ۲۰۲۵ | — | Bengali digits `০-৯` mapped directly to Perso-Arabic digits `۰-۹` in Layer 2. |
| 5 | `সালে` | `stem+suffix` | سالے | سالے | `ʃal+e` | Not exact; stripped `-ে` (`ے`), matched Persian root `সাল` (`سال`), and attached directly (`ے` is in `DIRECT_JOIN_SUFFIXES` and `ل` is not `ہ`, so no ZWNJ is inserted). |
| 6 | `জরুরী` | `lexicon` | ضروری | ضَرُورِی | `dʒoruri` | Exact `জরুরী` missed, so variant folding (`ী` → `ি`) found curated Arabic root `জরুরি` (`ضروری`) in Layer 4. |
| 7 | `বেআইনি` | `affix+root` | بےآئینی | بےآئِینِی | `be+ain+i` | Layer 5b matched prefix `বে-` (`بے`), Persian root `আইন` (`آئین`), and suffix `-ি` (`ی`). `ے` is non-left-joining so no ZWNJ is needed before `آ`; `ی` direct-joins after `ن`. |
| 8 | `খবরগুলোর` | `stem+suffix` | خبرگلور | خَبَرگُلور | `kʰɔbor+gulor` | Stripped suffix `-গুলোর` (`گلور`) and matched Arabic root `খবর` (`خبر`). `ر` is non-left-joining so `گلور` sits flush without ZWNJ. |
| 9 | `জন্য` | `g2p_fallback` | جونو | جونّو | `dʒonno` | Medial `য`-ফলা (`ন্য`) geminates `ন` (`ن` + tashdid `ّ` in vocalized mode), triggers `অ → o` vowel harmony on `জ`, and preserves final inherent `অ` as `/o/` (`و`). |
| 10 | `বই` | `g2p_fallback` | بوئی | بوئِی | `boi` | `ই` raises preceding `অ` to `/o/` (`و`). Adjacent vowel hiatus (`o` + `i`) inserts a hamza carrier (`ئی`). |
| 11 | `পড়ি` | `g2p_fallback` | پوڑی | پوڑِی | `poɽi` | Normalization turns decomposed `ড়` into `U+09DC`; `ি` raises `অ` to `/o/` (`و`); `ড়` maps to retroflex flap `ڑ`. |
| 12 | `https://example.com` | `protected` | `https://example.com` | `https://example.com` | — | Matched as URL in Layer 2 and kept untouched in LTR order. |
| 13 | `।` | `punctuation` | `۔` | `۔` | — | Bengali danda (`।`) converted to Urdu full stop (`۔`, `U+06D4`). |

---

## Normalization & Variant Folding Rules

Before any lookup or G2P rule runs, `g2p.normalize_bengali()` standardizes Bengali text. For lexicon/phrase lookup only, `g2p.canonicalize_bn_variants()` also folds safe long/short vowel spelling variations so alternate Bangla Academy spellings share a single curated root.

<!-- AUTO_VARIANT_RULES:START -->
| Input Sequence | Canonical Output | Codepoint | Reason |
| --- | --- | --- | --- |
| `NFC` (all text) | Unicode NFC | — | Canonicalizes combining marks before parsing |
| `য` + `়` (`U+09AF U+09BC`) | `য়` | `U+09DF` | Precomposed Bengali YYA (NFC composition exclusion) |
| `ড` + `়` (`U+09A1 U+09BC`) | `ড়` | `U+09DC` | Precomposed Bengali RRA (NFC composition exclusion) |
| `ঢ` + `়` (`U+09A2 U+09BC`) | `ঢ়` | `U+09DD` | Precomposed Bengali RHA (NFC composition exclusion) |
| `ে` + `া` (`U+09C7 U+09BE`) | `ো` | `U+09CB` | Merges split O-kar into single codepoint |
| `ে` + `ৗ` (`U+09C7 U+09D7`) | `ৌ` | `U+09CC` | Merges split AU-kar into single codepoint |

**Orthographic Variant Folding for Lookup (`g2p.VARIANT_FOLD_TABLE`)**

Used strictly when building/querying `bn_canonical` so long/short vowel spelling variants match the same curated root without altering displayed Bengali text.

| Source Variant | Folded Form | Codepoints |
| --- | --- | --- |
| `ঈ` | `ই` | `U+0988` -> `U+0987` |
| `ঊ` | `উ` | `U+098A` -> `U+0989` |
| `ী` | `ি` | `U+09C0` -> `U+09BF` |
| `ূ` | `ু` | `U+09C2` -> `U+09C1` |

**Perso-Arabic Affix Joining Sets (`engine.py`)**

- **Non-left-joining letters (`NON_LEFT_JOINING`):** `آ` `أ` `ؤ` `إ` `ا` `ة` `د` `ذ` `ر` `ز` `و` `ٱ` `ڈ` `ڑ` `ژ` `ں` `ے` (plus ASCII space)
- **Direct-join suffixes (`DIRECT_JOIN_SUFFIXES`):** `ِی` (`U+0650 U+06CC`) `ی` (`U+06CC`) `ے` (`U+06D2`) (attached without ZWNJ unless stem ends in `ہ`)
<!-- AUTO_VARIANT_RULES:END -->

---

## Affix Rules (Prefixes & Suffixes)

Productive Perso-Arabic prefixes and Bengali/Perso-Arabic suffixes live in `data/affix_rules.json` (synced into the database on startup and editable in the **Lexicon & Rules** tab).

### Prefixes

<!-- AUTO_PREFIX_RULES:START -->
| Bengali Prefix | Clean PA | Vocalized PA | IPA Hint |
| --- | --- | --- | --- |
| `খোশ-` | خوش | خُوش | `/kʰoʃ/` |
| `হাম-` | ہم | ہَم | `/ham/` |
| `বে-` | بے | بے | `/be/` |
| `বদ-` | بد | بَد | `/bɔd/` |
| `গর-` | غیر | غَیر | `/gɔr/` |
| `না-` | نا | نا | `/na/` |
| `লা-` | لا | لا | `/la/` |
<!-- AUTO_PREFIX_RULES:END -->

### Suffixes

<!-- AUTO_SUFFIX_RULES:START -->
| Bengali Suffix | Clean PA | Vocalized PA | IPA Hint | Join Behavior |
| --- | --- | --- | --- | --- |
| `-গুলোতে` | گلوتے | گُلوتے | `/gulote/` | ZWNJ after dual-joining stem |
| `-গুলোর` | گلور | گُلور | `/gulor/` | ZWNJ after dual-joining stem |
| `-গুলোকে` | گلوکے | گُلوکے | `/guloke/` | ZWNJ after dual-joining stem |
| `-গুলো` | گلو | گُلو | `/gulo/` | ZWNJ after dual-joining stem |
| `-দেরকে` | دیرکے | دیرکے | `/derke/` | ZWNJ after dual-joining stem |
| `-ভাবে` | بھابے | بھابے | `/bʰabe/` | ZWNJ after dual-joining stem |
| `-সমূহ` | شموہو | شَمُوہو | `/ʃɔmuho/` | ZWNJ after dual-joining stem |
| `-খানা` | خانہ | خانَہ | `/kʰana/` | ZWNJ after dual-joining stem |
| `-নামা` | نامہ | نامَہ | `/nama/` | ZWNJ after dual-joining stem |
| `-দারি` | داری | دارِی | `/dari/` | ZWNJ after dual-joining stem |
| `-দারী` | داری | دارِی | `/dari/` | ZWNJ after dual-joining stem |
| `-বাজি` | بازی | بازِی | `/badʒi/` | ZWNJ after dual-joining stem |
| `-বাজী` | بازی | بازِی | `/badʒi/` | ZWNJ after dual-joining stem |
| `-টাতে` | ٹاتے | ٹاتے | `/ʈate/` | ZWNJ after dual-joining stem |
| `-টাকে` | ٹاکے | ٹاکے | `/ʈake/` | ZWNJ after dual-joining stem |
| `-টিতে` | ٹیتے | ٹِیتے | `/ʈite/` | ZWNJ after dual-joining stem |
| `-টিকে` | ٹیکے | ٹِیکے | `/ʈike/` | ZWNJ after dual-joining stem |
| `-টার` | ٹار | ٹار | `/ʈar/` | ZWNJ after dual-joining stem |
| `-টির` | ٹیر | ٹِیر | `/ʈir/` | ZWNJ after dual-joining stem |
| `-দের` | دیر | دیر | `/der/` | ZWNJ after dual-joining stem |
| `-দার` | دار | دار | `/dar/` | ZWNJ after dual-joining stem |
| `-বাজ` | باز | باز | `/badʒ/` | ZWNJ after dual-joining stem |
| `-হীন` | ہین | ہِین | `/hin/` | ZWNJ after dual-joining stem |
| `-গত` | گوتو | گوتو | `/gɔto/` | ZWNJ after dual-joining stem |
| `-িক` | یک | ِیک | `/ik/` | ZWNJ after dual-joining stem |
| `-টা` | ٹا | ٹا | `/ʈa/` | ZWNJ after dual-joining stem |
| `-টি` | ٹی | ٹِی | `/ʈi/` | ZWNJ after dual-joining stem |
| `-কে` | کے | کے | `/ke/` | ZWNJ after dual-joining stem |
| `-তে` | تے | تے | `/te/` | ZWNJ after dual-joining stem |
| `-এর` | یر | یر | `/er/` | ZWNJ after dual-joining stem |
| `-ের` | یر | یر | `/er/` | ZWNJ after dual-joining stem |
| `-র` | ر | ر | `/r/` | ZWNJ after dual-joining stem |
| `-য়` | ے | ے | `/j/` | Direct join (except after `ہ`) |
| `-ে` | ے | ے | `/e/` | Direct join (except after `ہ`) |
| `-ি` | ی | ِی | `/i/` | Direct join (except after `ہ`) |
| `-ী` | ی | ِی | `/i/` | Direct join (except after `ہ`) |
<!-- AUTO_SUFFIX_RULES:END -->

---

## Complete Bengali G2P & Pronunciation Rules

When a word is not covered by a phrase, lexicon entry, or affix+root split, `g2p.py` converts it into an explicit phoneme sequence using these rules:

### 1. Inherent Vowel (`অ` / `/ɔ/`), Final Deletion & Vowel Harmony

Every Bengali consonant without an explicit vowel sign (`কার`), explicit `হসন্ত` (`্`), or `ৎ` carries an inherent vowel `/ɔ/`.

1. **Word-final inherent `অ` deletion:** Deleted at the end of multi-syllable words (e.g., `কলম` → `/kɔlom/`), **except** when:
   - the word is a single syllable (monosyllabic words keep their vowel),
   - the final syllable has a conjunct cluster (`len(consonants) > 1`),
   - the final consonant is `হ` (e.g., `দেহ` → `/deho/` → `دیہو`),
   - the previous syllable ended with visarga `ঃ` (e.g., `দুঃখ` → `/dukkʰo/` → `دوکھو`),
   - the final syllable carries `ং` (anusvara) or `ঃ` (visarga).
2. **`অ` → `/o/` vowel harmony (raises open `/ɔ/` to rounded `/o/`):**
   - Before a syllable containing `ই`/`ঈ`/`ি`/`ী` (`/i/`), `উ`/`ঊ`/`ু`/`ূ` (`/u/`), `ঋ`/`ৃ` (`/ri/`), `ক্ষ`, or `য`-ফলা (e.g., `বই` → `/boi/`, `পড়ি` → `/poɽi/`, `জন্য` → `/dʒonno/`).
   - When word-final inherent `অ` is **retained** in a multi-syllable word (after conjuncts, `হ`, or visarga), it rounds to `/o/` (e.g., `সত্য` → `/ʃotto/`, `ধর্ম` → `/dʰɔrmo/`, `পদ্ম` → `/pɔddõ/`).
   - In a non-initial closed penultimate syllable of a 3+ syllable word whose final inherent `অ` was deleted (e.g., `কলম` → `/kɔlom/`, `গরম` → `/gɔrom/`).
   - Word-initial `C + র-ফলা + inherent অ` rounds to `/o/` (e.g., `প্রথম` → `/protʰom/`).

### 2. Special Vowels & Modifiers

- **`অ্যা` / `এ্যা` (and `অ্য` / `এ্য`):** Rendered as front open vowel `/æ/` (initial `اے` / vocalized `اَے`, medial `ی` / vocalized `َی`).
- **`ঋ` / `ৃ`:** Expanded to `/r/ + /i/`.
- **`ৎ` (khanda-ta):** Coda `/t/` with no inherent vowel.
- **`ং` (anusvara):** Emits velar nasal `/ŋ/` (`نگ`).
- **`ঃ` (visarga):**
  - Word-final: emits `/h/` (`ہ`).
  - Medial: geminates the first consonant of the following syllable (e.g., `দুঃখ` → `/dukkʰo/` → vocalized `دُوکّھو`).
- **`ঁ` (chandrabindu):** Nasalizes the syllable's vowel (appends Noon Ghunna `ں`).

### 3. Special Conjuncts & Phalas

| Pattern | Initial Position | Medial / Final Position | Verified Example |
| --- | --- | --- | --- |
| **`ক্ষ`** (`ক + ষ`) | `/kʰ/` (`کھ`) | Geminate `/kkʰ/` (`کّھ` vocalized) | `ক্ষমা` → `/kʰɔma/` (`کھما`), `শিক্ষা` → `/ʃikkʰa/` (`شیکھا` / `شِیکّھَا`) |
| **`ক্ষ্ম`** (`ক + ষ + ম`) | `/kʰ/` + nasalized vowel | Geminate `/kkʰ/` + nasalized vowel | (3-consonant cluster special case) |
| **`জ্ঞ`** (`জ + ঞ`) | `/g/` + nasalized vowel (`æ̃` for inherent/`া`) | Geminate `/gg/` + nasalized vowel (`æ̃` for `া`, `ɔ̃` for inherent) | `জ্ঞান` → `/gæ̃n/` (`گیںن`), `বিজ্ঞান` → `/biggæ̃n/` (`بیگیںن` / `بِیگَّیںن`) |
| **`রেফ`** (`র + C`) | `/r/` + C | `/r/` + C (`র + য` → `/r/ + /dʒ/`) | `ধর্ম` → `/dʰɔrmo/` (`دھرمو`) |
| **`য`-ফলা** (`C + য`) | Consonant + vowel (`æ` if inherent/`া`) | Geminates C (`æ` if `C=হ` and vowel is `া`) | `সত্য` → `/ʃotto/` (`شوتو` / `شوتّو`), `জন্য` → `/dʒonno/` (`جونو` / `جونّو`) |
| **`ব`-ফলা** (`C + ব`) | Silent (only C pronounced) | Geminates C | `স্বাধীন` → `/ʃadʰin/` (`شادھین`), `বিশ্ব` → `/biʃʃo/` (`بیشو` / `بِیشّو`) |
| **`ম`-ফলা** (`C + ম`) | Silent + nasalizes following vowel | Pronounced `/m/` after `গ, ঙ, ট, ণ, ন, ম, ল`; otherwise geminates C + nasalizes vowel | `জন্ম` → `/dʒɔnmo/` (`جنمو`), `পদ্ম` → `/pɔddõ/` (`پدوں` / `پَدّوں`) |
| **`র`-ফলা** (`C + র`) | C + `/r/` (rounds inherent `অ` → `/o/`) | C + `/r/` (sibilant assimilates to `/s/`) | `প্রথম` → `/protʰom/` (`پروتھوم`) |
| **Identical pair** (`CC`) | Single geminate C | Single geminate C | Adjacent duplicate consonants collapse to one geminate |
| **3+ cluster ending in `য`/`ব`/`ম`** | Trailing phala dropped (`ম` nasalizes vowel) | Trailing phala dropped (`ম` nasalizes vowel) | `স্বাস্থ্য` (`স+থ+য`) → `/ʃastʰo/` (`شاستھو`), `সন্ধ্যা` (`ন+ধ+য`) → `/ʃondʰa/` (`شوندھا`), `সান্ত্বনা` (`ন+ত+ব`) → `/ʃantɔna/` (`شانتنا`) |

### 4. Sibilant Assimilation

All three Bengali sibilants (`শ`, `ষ`, `স`) default to `/ʃ/` (`ش`), **except** immediately before dental/alveolar consonants **`ত`, `থ`, `ন`, `র`, `ল`**, where they assimilate to **`/s/` (`س`)** (for example, `রাস্তা` → `/rasta/` → `راستا`, `প্রশ্ন` → `/prosno/` → `پروسنو`).

### 5. Adjacent Vowels (Hiatus) & Final Glide

- **Adjacent vowels** insert Urdu hamza carriers: `i` → `ئی` (`ئِی`), `u` → `ؤ` (`ؤُ`), `e` → `ئے`, `o` → `ؤ` (for example, `বই` → `بوئی`).
- **Word-final glide `/j/`** (`য়`) immediately following a vowel renders naturally as Bari Ye `ے` (for example, `সময়` → `/ʃɔmoj/` → `شموے`).
- **Heavy initial vowels:** In vocalized mode, initial `/i/` before a geminate or consonant cluster shortens to `اِ` (instead of `اِی`); initial `/u/` shortens to `اُ` (instead of `اُو`) in both clean and vocalized modes.

---

## Perso-Arabic Renderer Reference

Every mapping below is extracted live from `renderer.py`, `g2p.py`, and `engine.py`.

<!-- AUTO_RENDERER_MAP:START -->
#### Consonants (`renderer.CONSONANT_MAP`)

| Phoneme (IPA) | Bengali Source(s) | Clean PA | Aspirated (`ھ`) | Codepoint(s) |
| --- | --- | --- | --- | --- |
| `/k/` | `ক` | ک | No | `U+06A9` |
| `/kʰ/` | `খ` | کھ | Yes | `U+06A9 U+06BE` |
| `/g/` | `গ` | گ | No | `U+06AF` |
| `/gʰ/` | `ঘ` | گھ | Yes | `U+06AF U+06BE` |
| `/ŋ/` | `ঙ` | نگ | No | `U+0646 U+06AF` |
| `/tʃ/` | `চ` | چ | No | `U+0686` |
| `/tʃʰ/` | `ছ` | چھ | Yes | `U+0686 U+06BE` |
| `/dʒ/` | `জ` `য` | ج | No | `U+062C` |
| `/dʒʰ/` | `ঝ` | جھ | Yes | `U+062C U+06BE` |
| `/ʈ/` | `ট` | ٹ | No | `U+0679` |
| `/ʈʰ/` | `ঠ` | ٹھ | Yes | `U+0679 U+06BE` |
| `/ɖ/` | `ড` | ڈ | No | `U+0688` |
| `/ɖʰ/` | `ঢ` | ڈھ | Yes | `U+0688 U+06BE` |
| `/ɽ/` | `ড়` | ڑ | No | `U+0691` |
| `/ɽʰ/` | `ঢ়` | ڑھ | Yes | `U+0691 U+06BE` |
| `/t/` | `ত` `ৎ` | ت | No | `U+062A` |
| `/tʰ/` | `থ` | تھ | Yes | `U+062A U+06BE` |
| `/d/` | `দ` | د | No | `U+062F` |
| `/dʰ/` | `ধ` | دھ | Yes | `U+062F U+06BE` |
| `/n/` | `ঞ` `ণ` `ন` | ن | No | `U+0646` |
| `/p/` | `প` | پ | No | `U+067E` |
| `/pʰ/` | `ফ` | پھ | Yes | `U+067E U+06BE` |
| `/b/` | `ব` | ب | No | `U+0628` |
| `/bʰ/` | `ভ` | بھ | Yes | `U+0628 U+06BE` |
| `/m/` | `ম` | م | No | `U+0645` |
| `/r/` | `র` | ر | No | `U+0631` |
| `/l/` | `ল` | ل | No | `U+0644` |
| `/ʃ/` | `শ` `ষ` `স` | ش | No | `U+0634` |
| `/s/` | `শ` `ষ` `স` (before `ত`/`থ`/`ন`/`র`/`ল`) | س | No | `U+0633` |
| `/h/` | `হ` | ہ | No | `U+06C1` |
| `/j/` | `য়` | ی | No | `U+06CC` |

#### Vowels (`renderer._render_vowel`)

| Phoneme (IPA) | Bengali Source | Initial (Clean / Voc) | Medial (Clean / Voc) | Final (Clean / Voc) |
| --- | --- | --- | --- | --- |
| `/a/` | `আ` / `া` | آ / آ | ا / َا | ا / َا |
| `/ɔ/` | `অ` / inherent | ا / اَ | *(omitted)* / َ | ہ / َہ |
| `/i/` | `ই`, `ঈ` / `ি`, `ী` | ای / اِی | ی / ِی | ی / ِی |
| `/u/` | `উ`, `ঊ` / `ু`, `ূ` | او / اُو | و / ُو | و / ُو |
| `/e/` | `এ` / `ে` | اے / اے | ی / ی | ے / ے |
| `/æ/` | `অ্যা`, `এ্যা` / phala | اے / اَے | ی / َی | ے / َے |
| `/o/` | `ও` / `ো` / harmonized `অ` | او / او | و / و | و / و |
| `/oi/` | `ঐ` / `ৈ` | اوئی / اوئِی | وئی / وئِی | وئی / وئِی |
| `/ou/` | `ঔ` / `ৌ` | اوؤ / اوؤُ | وؤ / وؤُ | وؤ / وؤُ |

#### Diacritics & Special Letters (`renderer.py`)

| Name | Glyph | Codepoint | Role |
| --- | --- | --- | --- |
| Zabar (fatha) | َ | `U+064E` | Short `/a/` / `/ɔ/` / `/æ/` marker in vocalized mode |
| Pesh (damma) | ُ | `U+064F` | Short `/u/` marker in vocalized mode |
| Zer (kasra) | ِ | `U+0650` | Short `/i/` marker in vocalized mode |
| Tashdid (shadda) | ّ | `U+0651` | Gemination (doubled consonant) in vocalized mode |
| Do-Chashmi He | ھ | `U+06BE` | Aspiration marker appended after base stop/flap |
| Noon Ghunna | ں | `U+06BA` | Nasalization marker (`ঁ`, `জ্ঞ`, medial `ম`-ফলা) |
| Heh Goal | ہ | `U+06C1` | Consonant `/h/` and word-final `/ɔ/` carrier |
| Choti Ye | ی | `U+06CC` | Glide `/j/`, `/i/`, medial `/e/`, medial `/æ/` |
| Bari Ye | ے | `U+06D2` | Word-final `/e/`, `/æ/`, and vowel-final glide `/j/` |
| ZWNJ | *(invisible)* | `U+200C` | Breaks cursive joining at affix boundaries while keeping no space |

#### Numerals (`engine.BN_TO_PA_DIGITS`) & Punctuation

| Bengali Digit | Perso-Arabic Digit | Codepoint |
| --- | --- | --- |
| `০` | ۰ | `U+06F0` |
| `১` | ۱ | `U+06F1` |
| `২` | ۲ | `U+06F2` |
| `৩` | ۳ | `U+06F3` |
| `৪` | ۴ | `U+06F4` |
| `৫` | ۵ | `U+06F5` |
| `৬` | ۶ | `U+06F6` |
| `৭` | ۷ | `U+06F7` |
| `৮` | ۸ | `U+06F8` |
| `৯` | ۹ | `U+06F9` |

| Bengali Punctuation | Perso-Arabic Output | Codepoint |
| --- | --- | --- |
| `।` (danda) | ۔ (Urdu full stop) | `U+06D4` |
<!-- AUTO_RENDERER_MAP:END -->

---

## Exception Handling, Precedence & Team Workflow

### Lookup & Override Precedence

1. **Multi-word phrases** (`phrase`) always beat single-word entries and G2P.
2. **Exact lexicon match** (`bn_word`) always beats variant-folded canonical match (`bn_canonical`).
3. **Etymological loanwords:** Arabic/Persian/Turkic roots preserve authentic Perso-Arabic letters (`ق`, `خ`, `غ`, `ف`, `ز`/`ذ`/`ض`/`ظ`, `ع`, `ح`, `ص`/`ث`, `ط`) in `data/perso_arabic_lexicon.json` and the live database.
4. **Root vs. Word (`allow_suffix_split`):**
   - Set `allow_suffix_split = true` for canonical roots (e.g., `খবর`, `আইন`) so derived/inflected forms like `খবরগুলোর` or `বেআইনি` compose automatically from one entry.
   - Set `allow_suffix_split = false` for irregular forms, proper phrases, or words that must only match verbatim and never be split as stems for other words.
5. **Seed Tombstones (`deleted_seeds`):** Deleting a seeded lexicon entry or affix rule records a tombstone in `deleted_seeds`. Future server startups or `seed_defaults(force=True)` will **never resurrect** deleted seeds. Re-adding the same word/affix clears its tombstone.
6. **Cache Coherence (`lexicon_revision`):** Every lexicon, affix, or tombstone mutation bumps `app_meta.lexicon_revision`. All `DobhashiEngine` instances check `lexicon_revision` and automatically refresh their in-memory snapshot without requiring a restart. (PostgreSQL snapshots also have a 30-second TTL fallback.)

### Collaborative Correction Workflow

1. Spot an awkward word in the **Translator**, **Scanner**, or **Wikipedia** tab and click it in **Flag Mode**.
2. File a **Correction Note** with the error type, optional note, and context sentence.
3. On the **Notes** tab, optionally run **Nemotron AI** triage (single note or client-chained batch), review the AI suggestion + **Bengali Gloss** + **Root vs. Word** preview, and discuss in comments if needed.
4. Click **Resolve** to save the entry to the live lexicon/root table and refresh the engine immediately.
5. Add tricky sentences to **Golden Tests** so future rule changes cannot silently regress them.
6. Use **Lexicon & Rules → Seed Diff / Export** to promote verified DB changes back into `data/perso_arabic_lexicon.json` and `data/affix_rules.json` via Git.

---

## Transliteration Changelog

> **Standing rule:** Whenever transliteration rules, G2P logic, renderer mappings, affix rules, or seed lexicon files change, run `.venv/bin/python scripts/sync_readme.py --write`, update the prose sections above if behavior changed, and append a dated entry below.

### 2026-12-20 — Workbench & Living Docs Baseline
- Established auto-synced living reference tables (`AUTO_LEXICON_STATS`, `AUTO_PREFIX_RULES`, `AUTO_SUFFIX_RULES`, `AUTO_RENDERER_MAP`, `AUTO_VARIANT_RULES`) enforced by `scripts/sync_readme.py --check` in `./scripts/verify.sh verify-fast` and GitHub Actions CI.
- Verified 7-layer transliteration pipeline across SQLite and PostgreSQL backends with `deleted_seeds` tombstones and `lexicon_revision` cache coherence.
- Documented current seed baseline (724 lexicon entries including 8 multi-word phrases, 7 prefixes, 36 suffixes) and verified full worked sentence trace through `DobhashiEngine`.
- Enabled collaborative Flag Mode, Bengali Gloss, Correction Notes with NVIDIA NIM (Nemotron) AI triage, Golden Tests, Scanner, and live Wikipedia RTL proxy with safe size-cap fallback.

---

## Local Setup & Verification

### Prerequisites
- Python 3.12+ (recommended: `uv`)
- Node.js 22+ and `npm`

### First-Time Setup

```bash
git clone https://github.com/develeven-hq/dobhashi.git
cd dobhashi

# 1. Python environment
uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt

# 2. Frontend dependencies & production bundle (writes to web_dist/)
(cd frontend && npm ci && npm run build)

# 3. Local environment configuration (copy template; never commit .env.local)
cp .env.example .env.local
```

### Run Locally

```bash
# Start FastAPI Workbench + API (http://127.0.0.1:8000)
.venv/bin/uvicorn web_app:app --reload

# Interactive CLI
.venv/bin/python demo.py

# Static Wikipedia RTL preview
.venv/bin/python wiki_demo.py --title ঢাকা --output output_wiki.html
```

### Verification Commands

```bash
# Fast gate: Python byte-compile, README sync check, tsc --noEmit, vite build, unit/HTTP tests
./scripts/verify.sh verify-fast

# Full gate: verify-fast + CLI built-in test suite (demo.py --test)
./scripts/verify.sh verify-full

# Update auto-synced README tables after editing data/*.json, g2p.py, renderer.py, or engine.py
.venv/bin/python scripts/sync_readme.py --write
```

### Key Environment Variables

| Variable | Purpose |
| --- | --- |
| `DOBHASHI_DB_PATH` | Local SQLite DB path override (defaults to `dobhashi_demo.db`, or `/tmp/dobhashi_demo.db` on Vercel when no Postgres URL is set). |
| `DATABASE_URL` / `DATABASE_URL_POOLED` / `POSTGRES_URL` | PostgreSQL DSN (e.g. Neon Postgres in production). |
| `CF_ACCESS_AUD`, `CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_ALLOWED_EMAILS` | Enable Cloudflare Access Zero Trust JWT verification in production (all routes except minimized `GET /api/health`). |
| `DOBHASHI_PUBLIC_ORIGIN` | Canonical public origin for redirecting unauthenticated alternate-host requests. |
| `DOBHASHI_SETTINGS_SECRET` | Secret used to Fernet-encrypt stored AI API keys in `workbench_settings`. |
| `NVIDIA_NIM_API_KEY` | Optional fallback NVIDIA NIM API key for Nemotron AI triage. |
| `DOBHASHI_DEV_USER` | Local identity email label when Cloudflare Access is disabled (default: `dev@local`). |
| `DOBHASHI_ADMIN_TOKEN` | Optional token protecting mutating endpoints via `X-Admin-Token` when Cloudflare Access is off. |
| `DOBHASHI_READ_ONLY` | Set to `1` to disable all writes and `review_queue` logging. |
| `DOBHASHI_WIKI_USER_AGENT` | Descriptive `User-Agent` header sent to Wikimedia REST APIs. |

---

## Teammate Onboarding & Shared Memory

- **New teammate with an AI coding assistant?** Copy and paste [`teammate_prompt.md`](teammate_prompt.md) right after cloning. It safely sets up a pointer to this repo's shared memory without overwriting your personal Obsidian vault, bootstraps local dev, and verifies everything passes.
- **Shared team memory (Git-synced, secret-free):** [`docs/memory/`](docs/memory/) — start at [`Hub.md`](docs/memory/Hub.md), [`state.md`](docs/memory/state.md), [`decisions.md`](docs/memory/decisions.md), and [`gotchas.md`](docs/memory/gotchas.md).
- **Project coding instructions:** [`GEMINI.md`](GEMINI.md).
