# dobhashi — Project Memory

- **Architecture:** Pronunciation-preserving Bengali-to-Perso-Arabic (Dobhashi) transliteration engine with curated Arabic/Persian root lexicon (`data/perso_arabic_lexicon.json`, dual-backend SQLite/PostgreSQL `db.py` with SHA-256 seed fingerprinting), variant-folded & affix+root layered pipeline with in-memory snapshot caching (`engine.py`), rule-based Bengali G2P (`g2p.py`), Urdu/Shahmukhi Unicode renderer (`renderer.py`), Wikimedia REST RTL HTML converter (`wiki_demo.py`), FastAPI web preview + live Wikipedia proxy (`web_app.py`, CDN-promoted `public/index.html`), Vercel Python 3.12 deployment config (`pyproject.toml`, `vercel.json`, `.vercelignore`), Wiktionary root importer (`scripts/import_wiktionary.py`), JSON lexicon exporter (`scripts/export_lexicon.py`), and interactive CLI (`demo.py`).
- **Stack:** Python 3.12+ (`.venv`), `sqlite3`/`unicodedata`/`re` (stdlib), `requests`, `beautifulsoup4`, `fastapi`, `uvicorn`, `psycopg[binary]`, vanilla HTML/CSS/JS frontend (`public/index.html`).
- **Verification Commands:**
  - `verify-fast`: `./scripts/verify.sh verify-fast` (compile check + unit/HTTP integration tests)
  - `verify-full`: `./scripts/verify.sh verify-full` (`verify-fast` + CLI suite)
- **Dev & Run Commands:**
  - Setup: `uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt`
  - Run web preview server: `.venv/bin/uvicorn web_app:app --reload` (`http://127.0.0.1:8000`)
  - Run interactive CLI: `.venv/bin/python demo.py`
  - Run test suite mode: `.venv/bin/python demo.py --test`
  - Run static Wikipedia demo: `.venv/bin/python wiki_demo.py --title ঢাকা --output output_wiki.html`
  - Export custom overrides: `.venv/bin/python scripts/export_lexicon.py --only-custom --output custom_overrides.json`
- **Environment Variables:** `DOBHASHI_DB_PATH` (SQLite path override), `DATABASE_URL` / `DATABASE_URL_POOLED` / `POSTGRES_URL` (Neon Postgres on Vercel), `DOBHASHI_ADMIN_TOKEN` (protects mutating endpoints via `X-Admin-Token`), `DOBHASHI_READ_ONLY` (`1` disables writes & queue logging), `DOBHASHI_WIKI_USER_AGENT` (Wikimedia API User-Agent header).
- **Obsidian Pointers:** `~/antigravity-brain/projects/dobhashi/{Hub.md,state.md}`, `~/antigravity-brain/Infra_Map.md`.
