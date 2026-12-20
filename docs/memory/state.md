---
type: project-state
project: dobhashi
last_verified: 2026-12-20
---

# Dobhashi — Current State

Overwrite this file on substantive state-changing tasks. Keep it concise (`<= 70` lines).

## Verified Baseline

- **Branch:** `main` (public repo `develeven-hq/dobhashi`, auto-deployed to Vercel on push).
- **Living Docs:** `README.md` documents the 7-layer pipeline, worked sentence trace, G2P/renderer rules, exception precedence, and Transliteration Changelog. Five reference blocks are auto-synced and gated by `scripts/sync_readme.py --check` in `./scripts/verify.sh verify-fast`.
- **Frontend:** React + TypeScript + Vite SPA in `frontend/` compiles cleanly (`tsc --noEmit && npm run build`) into auth-gated `web_dist/` (no `public/` Edge CDN bypass). `SettingsTab` tracks unsaved changes with a top Save/Discard bar, fetches chat models using unsaved form credentials, and runs live chat probes.
- **Backend & Data:** FastAPI (`web_app.py`) with lazy lock-guarded `DobhashiDB` initialization (static routes `/`, `/assets/*`, `/favicon.ico`, `/api/me` never block on Postgres) and dual SQLite/PostgreSQL store (`db.py`, 10 tables, `deleted_seeds` tombstones, `lexicon_revision` cache coherence). Postgres uses `autocommit=True` + explicit `with conn.transaction():` write blocks and a read-only `app_meta['schema_version']` fast-path to prevent deploy DDL deadlocks.
- **AI Client:** `ai_nim.py` defaults to `nvidia/nemotron-3.5-lightning-30b-a3b`, disables unbounded thinking on NVIDIA NIM (`chat_template_kwargs: {"enable_thinking": false}` with 400/422 plain-OpenAI fallback), uses a 4096-token budget / 40s timeout, filters non-chat models out of `/api/ai/models`, supports `POST /api/ai/models`, and probes `/chat/completions` on `POST /api/ai/test` (`verify_chat: true`).
- **Seed Inventory:** 724 lexicon entries (including 8 multi-word phrases), 7 prefix rules, 36 suffix rules.
- **Security:** Cloudflare Access RS256 JWT gate (`auth.py`), Fernet-encrypted AI API key storage (`DOBHASHI_SETTINGS_SECRET`), SSRF-hardened AI base URL validation (`ai_nim.py`), env-key URL scoping, and secret scrubbing on provider errors.
- **CI:** `.github/workflows/ci.yml` runs `./scripts/verify.sh verify-full` on Python 3.12 + Node 22 (**58/58** unit + HTTP tests + `demo.py --test`).

## Active Focus

- Production workbench is live and verified at sub-second cold/warm loads with working NVIDIA NIM chat probes and note AI suggestions (`nvidia/nemotron-3.5-super-vl-120b-a12b` and `nvidia/nemotron-3.5-lightning-30b-a3b`).
- Remaining external ops step: enable Cloudflare Zero Trust Access in front of the production domain and configure `CF_ACCESS_AUD` + `CF_ACCESS_TEAM_DOMAIN`.

## Open Notes / Risks

- Whenever transliteration rules, G2P, renderer, affixes, or lexicon seeds change, run `.venv/bin/python scripts/sync_readme.py --write` and update `README.md` prose + Transliteration Changelog before committing.
- Whenever Python dependencies change in `pyproject.toml`, run `uv lock` and commit `uv.lock` (Vercel's Python builder resolves from `uv.lock` when present).
- Keep `DOBHASHI_SETTINGS_SECRET` configured in production whenever storing an AI API key inside `workbench_settings`.
