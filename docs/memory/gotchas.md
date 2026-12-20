---
type: project-gotchas
project: dobhashi
last_verified: 2026-12-20
---

# Dobhashi — Technical Gotchas

Non-obvious edge cases and pitfalls discovered in this codebase.

## 1. Vercel `public/` Edge CDN Precedence

Do **not** re-introduce built SPA files into `public/`. Vercel serves `public/*` directly from the Edge CDN before invoking FastAPI, bypassing Cloudflare Access checks. Always build `frontend/` into `web_dist/`.

## 2. Nemotron Reasoning Models (`reasoning_content`, `content: null`, & Non-Chat `/models`)

- NVIDIA NIM Nemotron 3.5 / 3 reasoning models enable internal chain-of-thought (`message.reasoning_content`) by default with a large token budget. Without `chat_template_kwargs: {"enable_thinking": false}` (and a generous `max_tokens` / timeout), they burn the entire completion budget on reasoning (`finish_reason: "length"`), leaving `message.content: null` (or hitting a 20s read timeout). `ai_nim.py` passes `enable_thinking: false` on NVIDIA NIM (with automatic plain-OpenAI retry on HTTP 400/422), supports list-form multimodal content blocks, handles `<think>...</think>` blocks via `parse_nim_json_response()`, and surfaces clear diagnostics if a reasoning model still truncates.
- NVIDIA NIM's `/v1/models` catalog mixes non-chat models (embeddings like `nemotron-3.5-embed-*`, safety guards, CLIP, video detectors, PII taggers, decision classifiers) alongside chat models. `fetch_available_models(..., chat_only=True)` filters those out by default, and `POST /api/ai/test` supports `verify_chat: true` to probe `/chat/completions` directly.

## 3. `uv.lock` Governs Vercel Python Dependencies

Vercel's Python runtime resolves packages from `uv.lock` whenever `uv.lock` is present, ignoring un-locked edits in `requirements.txt` or `pyproject.toml`. Always run `uv lock` and commit the updated lockfile after adding or upgrading Python dependencies.

## 4. Postgres `autocommit=True` & Lazy DB Init Prevent Deploy Deadlocks

Never connect to Neon Postgres with `autocommit=False` without ending read transactions, and never run `ALTER TABLE` unconditionally on cold start: a lingering `IDLE IN TRANSACTION` read holds an `ACCESS SHARE` lock that deadlocks a new deployment's `ALTER TABLE` (`ACCESS EXCLUSIVE`), freezing every cold-starting instance for 60s. `db.py` uses `autocommit=True` with explicit `with conn.transaction():` write blocks and a read-only `app_meta['schema_version']` fast-path; `web_app.py` initializes `DobhashiDB` lazily under a lock so `/`, `/assets/*`, `/favicon.ico`, and `/api/me` never block on Postgres.

## 5. Oversized Wikipedia Pages Unwrap `<w>` Spans In-Place

Vercel enforces a 4.5 MB response body limit (`MAX_WIKI_RESPONSE_BYTES = 4_200_000` margin in `web_app.py`). Interactive Wikipedia pages wrap every transliterated word in `<w>` spans for Flag Mode and Bengali Gloss, which can push long articles over the limit. When that happens, `wiki_demo.py` unwraps the `<w>` spans in-place and shows `FALLBACK_SIZE_NOTICE` rather than crashing or failing the request.

## 6. SQLite Foreign Key Enforcement

SQLite disables foreign-key cascades by default per connection unless `PRAGMA foreign_keys = ON` is executed. Keep connection initialization inside `db.py` so `note_comments` cascades and constraints behave identically to PostgreSQL.

## 7. Regex Digit Classes (`[0-9]`, Never `\d`)

In Python 3 Unicode regexes, `\d` matches Bengali digits `০-৯`! `engine.TOKEN_RE` deliberately uses explicit `[0-9]` so Bengali digits and Bengali citations (`[১২]`) always match `BN_NUM` / `BN_CITATION` instead of `ASCII_NUM`.

## 8. Unicode NFC Excludes `য়`, `ড়`, `ঢ়`

Unicode NFC keeps `য়`, `ড়`, and `ঢ়` decomposed as base + nukta (`U+09BC`) because they are composition exclusions. `g2p.normalize_bengali()` explicitly canonicalizes them to precomposed `U+09DF`, `U+09DC`, and `U+09DD` so G2P parsing and DB lookups stay deterministic.

## 9. `sync_readme.py --check` Fails Fast in CI

Editing `data/perso_arabic_lexicon.json`, `data/affix_rules.json`, `g2p.py`, `renderer.py`, or `engine.py` constants (`PREFIX_IPA_HINTS`, `SUFFIX_IPA_HINTS`, `BN_TO_PA_DIGITS`, `NON_LEFT_JOINING`, `DIRECT_JOIN_SUFFIXES`) will cause `./scripts/verify.sh verify-fast` and CI to fail until you run `.venv/bin/python scripts/sync_readme.py --write`.

## 10. Vercel Function Region Must Match Neon Postgres (`sin1`)

Without `"regions": ["sin1"]` in `vercel.json`, Vercel defaults Python functions to `iad1` (US East) while Neon Postgres (`dobhashi-db`) lives in `sin1` (Singapore), adding ~220ms per SQL round trip (`~1.5s` for `/api/exceptions` and `3–6s` for multi-statement writes). Keep `"regions": ["sin1"]` pinned in `vercel.json`, prefer single-round-trip Postgres CTEs / `RETURNING` + `_run_atomic_stmt` in `db.py`, and use `engine.invalidate_cache()` (not eager `refresh_cache()`) on writes.

## 11. Secret-Free Public Repository Discipline

Because this repository is public, never commit `.env`, `.env.local`, `dobhashi_demo.db`, API keys (`nvapi-...`), database URLs, Cloudflare Access AUD tags, personal email addresses, or private local filesystem paths into `docs/memory/`, `README.md`, `GEMINI.md`, or code comments.
