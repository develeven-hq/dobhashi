---
type: project-hub
project: dobhashi
status: active
last_verified: 2026-12-20
tags: [dobhashi, bengali, perso-arabic, transliteration, fastapi, react]
---

# Dobhashi — Shared Project Hub

Pronunciation-preserving Bengali (`bn`) to Perso-Arabic (`bn-Arab`) transliteration engine, live Wikipedia RTL proxy, and collaborative linguistic review workbench.

## Repository Map

| Module / Directory | Role |
| --- | --- |
| `g2p.py` | Bengali normalization (NFC + precomposed `য়`/`ড়`/`ঢ়` + split-kar), variant folding (`VARIANT_FOLD_TABLE`), and rule-based Bengali G2P (`Phoneme`, `g2p_phonemes`, `bengali_to_ipa`). |
| `renderer.py` | Phoneme-to-Perso-Arabic Urdu/Shahmukhi Unicode renderer (`clean` and `vocalized` modes, `CONSONANT_MAP`, hamza hiatus, Bari Ye final glide). |
| `db.py` | Dual-backend SQLite / PostgreSQL store managing 10 tables (`lexicon_entries`, `prefix_rules`, `suffix_rules`, `review_queue`, `app_meta`, `deleted_seeds`, `correction_notes`, `note_comments`, `golden_tests`, `workbench_settings`) with Postgres `autocommit=True`, `schema_version` fast-path, tombstones, and `lexicon_revision` coherence. |
| `engine.py` | 7-layer transliteration pipeline (`DobhashiEngine`) with in-memory snapshots, `lexicon_revision` cache coherence, `batch_mode()`, and `preview_with_candidate()`. |
| `auth.py` | Cloudflare Access RS256 JWT verification (`CloudflareAccessVerifier`), optional `DOBHASHI_ADMIN_TOKEN`, and local dev auth fallback. |
| `ai_nim.py` | SSRF-hardened NVIDIA NIM / OpenAI-compatible client with reasoning control, chat-only model filtering, live chat probes, `<think>`-safe JSON parsing, deterministic few-shot selection, and secret scrubbing. |
| `wiki_demo.py` | Wikimedia REST HTML converter injecting RTL layout, protected LTR `<bdi>` spans, Flag Mode + Bengali Gloss overlay, and size-cap `<w>` unwrap fallback. |
| `web_app.py` | FastAPI API with lazy lock-guarded DB init, auth-gated `web_dist/` SPA serving, Wikipedia proxy, AI endpoints, and seed diff/export routes. |
| `frontend/` | React + TypeScript + Vite SPA (7 tabs: Translator, Notes, Lexicon & Rules, Scanner, Golden Tests, Wikipedia, Settings) building into `web_dist/`. |
| `data/` | Canonical JSON seeds: `perso_arabic_lexicon.json` and `affix_rules.json`. |
| `scripts/` | `sync_readme.py` (living README generator/checker), `verify.sh`, `export_lexicon.py`, `import_wiktionary.py`. |
| `tests/` | `test_dobhashi.py` (engine/G2P/renderer/wiki) and `test_workbench_backend.py` (DB, auth, AI, HTTP API, README sync). |
| `demo.py` | Interactive CLI and built-in regression test suite (`--test`). |

## Key Shared Memory Spokes

- [[state|Current State]] — Live repo status, verified baseline, and active focus (overwrite-only).
- [[decisions|Architectural Decisions]] — Why the stack, storage, AI triage, security guards, and memory layout are built this way.
- [[gotchas|Technical Gotchas]] — Non-obvious traps in Vercel, Nemotron parsing, Wikipedia size caps, SQLite, and CI.

## Primary Documentation

- Living linguistic specification & user guide: `README.md` (5 auto-synced blocks checked by `scripts/sync_readme.py --check`).
- AI & engineering conventions: `GEMINI.md`.
- New teammate AI bootstrap prompt: `teammate_prompt.md`.
- Verification gate: `./scripts/verify.sh verify-fast` and `./scripts/verify.sh verify-full`.

## Team Memory Rule

This folder (`docs/memory/`) is the **single shared, Git-synced source of truth** for the project. Keep it strictly free of secrets, API keys, database URLs, personal emails, and machine-specific paths. Personal Obsidian vaults should link here rather than duplicating state.
