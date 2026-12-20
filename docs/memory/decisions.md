---
type: project-decisions
project: dobhashi
last_verified: 2026-12-20
---

# Dobhashi — Architectural Decisions

Record durable *why* decisions here so teammates do not accidentally undo them.

## 1. Vite SPA Built into `web_dist/` (No `public/` Bypass)

- **Decision:** Build `frontend/` into `web_dist/` and serve it through FastAPI (`web_app.py`), rather than placing built assets in `public/`.
- **Why:** On Vercel, files in `public/` are promoted to the Edge CDN and served **before** Python routes run. That would bypass Cloudflare Access JWT verification (`auth.py`) and leak the Workbench UI to unauthenticated visitors. Serving `web_dist/` from FastAPI guarantees every HTML/JS/CSS asset sits behind the auth gate (except the minimized `GET /api/health` probe).

## 2. Dual SQLite / PostgreSQL Parity + `deleted_seeds` Tombstones

- **Decision:** Keep a single `DobhashiDB` abstraction supporting SQLite (local dev, CLI, tests) and PostgreSQL (production Neon Postgres), with SHA-256 seed fingerprinting, `app_meta.lexicon_revision`, and a `deleted_seeds` tombstone table.
- **Why:** Teammates can run the full Workbench locally with zero database setup, while production shares persistent collaborative state. Tombstones ensure deleting a seeded word or affix in the UI never silently resurrects on the next restart or `seed_defaults(force=True)`. Re-upserting the same word clears its tombstone.

## 3. Client-Chained NVIDIA NIM AI Calls (Not Vercel `BackgroundTasks`)

- **Decision:** Batch AI triage is orchestrated from the browser (`NotesTab.tsx`), issuing per-note requests sequentially/in controlled batches rather than relying on FastAPI `BackgroundTasks` on serverless functions.
- **Why:** Serverless Python runtimes (Vercel Functions) can freeze or terminate immediately after returning the HTTP response, dropping background tasks mid-flight. Client-chained requests provide deterministic progress, cancellation on unmount, and clear error visibility.

## 4. SSRF & API-Key Exfiltration Guards in `ai_nim.py`

- **Decision:** Because the **Settings** tab allows configuring an OpenAI-compatible `ai_base_url`, `validate_ai_base_url()` enforces HTTPS (HTTP only for explicit loopback when `allow_localhost=True`), forbids userinfo/query/fragment/control characters, and rejects any non-global IP literal or DNS record (private, loopback, link-local, RFC 6598 CGNAT, reserved, multicast, unspecified). Outbound errors scrub the active API key via `_scrub_secret()`.
- **Why:** Prevents SSRF probing of internal networks or cloud metadata endpoints and prevents secret leakage into UI toasts, logs, or `correction_notes.ai_error`.

## 5. Shared In-Repo `docs/memory/` vs. Personal Obsidian Vaults

- **Decision:** Store project Hub, state, decisions, and gotchas directly inside the repository under `docs/memory/` and keep `README.md` auto-synced with live code via `scripts/sync_readme.py`.
- **Why:** The repository is collaborative and Git-backed. Keeping shared memory inside the repo ensures every teammate (and their AI coding assistant) reads the exact same state without vault-sync conflicts, while personal Obsidian vaults remain clean and hold only a lightweight pointer note.

## 6. Living README Enforced in CI

- **Decision:** Embed 5 marked reference blocks (`AUTO_LEXICON_STATS`, `AUTO_PREFIX_RULES`, `AUTO_SUFFIX_RULES`, `AUTO_RENDERER_MAP`, `AUTO_VARIANT_RULES`) in `README.md` generated from live `g2p.py`, `renderer.py`, `engine.py`, and `data/*.json`, and run `scripts/sync_readme.py --check` inside `./scripts/verify.sh verify-fast`.
- **Why:** Documentation drifts quickly when linguists and developers iterate on rules. Automated drift checks make stale rule tables fail CI immediately.

## 7. Postgres `autocommit=True`, `schema_version` Fast-Path & Lazy DB Init

- **Decision:** Connect to PostgreSQL with `autocommit=True` (`connect_timeout=10`) and wrap writes in explicit `with self.conn.transaction():` blocks; skip DDL and advisory locks on warm schemas via a read-only `app_meta['schema_version']` check; and initialize `DobhashiDB` lazily under a `threading.Lock` in `web_app.py` instead of eagerly in ASGI `lifespan`.
- **Why:** With `autocommit=False`, read queries left connections `IDLE IN TRANSACTION` holding `ACCESS SHARE` locks, deadlocking new Vercel deployments that ran `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` (`ACCESS EXCLUSIVE` lock) during `lifespan` and timing out every route (including `/` and `/assets/*`) at 60s. Lazy init + `autocommit=True` + `schema_version` fast-path keeps cold starts sub-second and compatible with Neon PgBouncer pooling.

## 8. NVIDIA NIM Reasoning Control, Chat-Only Model Filtering & Live Chat Probes

- **Decision:** Scope `NVIDIA_NIM_API_KEY` env fallback strictly to the default NVIDIA NIM endpoint; pass `chat_template_kwargs: {"enable_thinking": false}` on NVIDIA NIM (with automatic plain-OpenAI retry on HTTP 400/422) and a 4096-token / 40s budget; filter non-chat models (embeddings, safety guards, CLIP, detectors, PII) out of `/api/ai/models` by default; and run a live `/chat/completions` probe in `POST /api/ai/test` when `verify_chat=true`.
- **Why:** Nemotron 3.5 reasoning models otherwise exhaust output tokens inside `reasoning_content` (returning `content: null` or 20s timeouts), while `/v1/models` mixes non-chat models into the picker and `/models`-only connection tests gave false positives.
