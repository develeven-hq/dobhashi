---
type: project-gotchas
project: dobhashi
last_verified: 2026-12-20
---

# Dobhashi — Technical Gotchas

Non-obvious edge cases and pitfalls discovered in this codebase.

## 1. Vercel `public/` Edge CDN Precedence

Do **not** re-introduce built SPA files into `public/`. Vercel serves `public/*` directly from the Edge CDN before invoking FastAPI, bypassing Cloudflare Access checks. Always build `frontend/` into `web_dist/`.

## 2. Nemotron `<think>` Block Stripping

NVIDIA NIM Nemotron reasoning models may emit `<think>...</think>` reasoning blocks (or unclosed `<think>` tags if truncated) before or around JSON payloads. Always route model responses through `ai_nim.parse_nim_json_response()` instead of calling `json.loads()` directly.

## 3. Oversized Wikipedia Pages Unwrap `<w>` Spans In-Place

Vercel enforces a 4.5 MB response body limit (`MAX_WIKI_RESPONSE_BYTES = 4_200_000` margin in `web_app.py`). Interactive Wikipedia pages wrap every transliterated word in `<w>` spans for Flag Mode and Bengali Gloss, which can push long articles over the limit. When that happens, `wiki_demo.py` unwraps the `<w>` spans in-place and shows `FALLBACK_SIZE_NOTICE` rather than crashing or failing the request.

## 4. SQLite Foreign Key Enforcement

SQLite disables foreign-key cascades by default per connection unless `PRAGMA foreign_keys = ON` is executed. Keep connection initialization inside `db.py` so `note_comments` cascades and constraints behave identically to PostgreSQL.

## 5. Regex Digit Classes (`[0-9]`, Never `\d`)

In Python 3 Unicode regexes, `\d` matches Bengali digits `০-৯`! `engine.TOKEN_RE` deliberately uses explicit `[0-9]` so Bengali digits and Bengali citations (`[১২]`) always match `BN_NUM` / `BN_CITATION` instead of `ASCII_NUM`.

## 6. Unicode NFC Excludes `য়`, `ড়`, `ঢ়`

Unicode NFC keeps `য়`, `ড়`, and `ঢ়` decomposed as base + nukta (`U+09BC`) because they are composition exclusions. `g2p.normalize_bengali()` explicitly canonicalizes them to precomposed `U+09DF`, `U+09DC`, and `U+09DD` so G2P parsing and DB lookups stay deterministic.

## 7. `sync_readme.py --check` Fails Fast in CI

Editing `data/perso_arabic_lexicon.json`, `data/affix_rules.json`, `g2p.py`, `renderer.py`, or `engine.py` constants (`PREFIX_IPA_HINTS`, `SUFFIX_IPA_HINTS`, `BN_TO_PA_DIGITS`, `NON_LEFT_JOINING`, `DIRECT_JOIN_SUFFIXES`) will cause `./scripts/verify.sh verify-fast` and CI to fail until you run `.venv/bin/python scripts/sync_readme.py --write`.

## 8. Secret-Free Public Repository Discipline

Because this repository is public, never commit `.env`, `.env.local`, `dobhashi_demo.db`, API keys (`nvapi-...`), database URLs, Cloudflare Access AUD tags, personal email addresses, or private local filesystem paths into `docs/memory/`, `README.md`, `GEMINI.md`, or code comments.
