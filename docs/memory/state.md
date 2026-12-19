---
type: project-state
project: dobhashi
last_verified: 2026-12-20
---

# Dobhashi — Current State

Overwrite this file on substantive state-changing tasks. Keep it concise (`<= 70` lines).

## Verified Baseline

- **Branch:** `feat/workbench`
- **Living Docs:** `README.md` documents the full 7-layer pipeline, worked sentence trace, G2P/renderer rules, exception precedence, and Transliteration Changelog. Five reference blocks are auto-synced and gated by `scripts/sync_readme.py --check` in `./scripts/verify.sh verify-fast`.
- **Frontend:** React + TypeScript + Vite SPA in `frontend/` compiles cleanly (`tsc --noEmit && npm run build`) into auth-gated `web_dist/` (no `public/` Edge CDN bypass).
- **Backend & Data:** FastAPI (`web_app.py`), dual SQLite/PostgreSQL (`db.py`) with 10 tables, `deleted_seeds` tombstones, and `lexicon_revision` cache coherence.
- **Seed Inventory:** 724 lexicon entries (including 8 multi-word phrases), 7 prefix rules, 36 suffix rules.
- **Security:** Cloudflare Access JWT gate (`auth.py`), Fernet-encrypted AI API key storage (`DOBHASHI_SETTINGS_SECRET`), SSRF-hardened AI base URL validation (`ai_nim.py`), and secret scrubbing on provider errors.
- **CI:** `.github/workflows/ci.yml` runs `./scripts/verify.sh verify-full` on Python 3.12 + Node 22.

## Active Focus

- Living documentation (`README.md`, `scripts/sync_readme.py`), shared `docs/memory/`, `GEMINI.md`, and `teammate_prompt.md` are complete and gated in CI.
- Next milestone: public repo publication, Vercel deployment, and Cloudflare Access setup.

## Open Notes / Risks

- Any future linguistic rule, G2P, renderer, affix, or seed JSON change must run `.venv/bin/python scripts/sync_readme.py --write` and update `README.md` prose + Transliteration Changelog before committing.
- Keep `DOBHASHI_SETTINGS_SECRET` configured in production whenever storing an AI API key inside `workbench_settings`.
