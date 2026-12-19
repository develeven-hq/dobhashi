# Teammate Onboarding Prompt (Copy & Paste)

After cloning this repository (`git clone https://github.com/develeven-hq/dobhashi.git`), paste the prompt below into your AI coding assistant from inside the cloned `dobhashi` folder.

---

```text
You are helping me onboard onto the `dobhashi` repository (public GitHub repo: `https://github.com/develeven-hq/dobhashi`).

Please complete these steps carefully and safely:

1. **Read project ground truth first:**
   - Read `GEMINI.md`, `README.md`, and `docs/memory/{Hub.md,state.md,decisions.md,gotchas.md}`.
   - Understand that `docs/memory/` inside this repository is the single shared, Git-synced source of truth for the whole team.

2. **Check my personal Obsidian vault safely (read-only first):**
   - Ask or inspect whether I use a personal Obsidian vault on this machine.
   - Do NOT modify, overwrite, or reorganize any of my existing vault notes, templates, or rules.
   - If I do have a personal vault, propose and add ONLY a lightweight pointer note for `dobhashi` (e.g., `projects/dobhashi/Pointer.md` or matching my vault's existing naming convention) that points directly to this repo's `docs/memory/{Hub.md,state.md,decisions.md,gotchas.md}` and `README.md` so syncing via Git keeps my project context up to date without vault-sync conflicts. If I don't use Obsidian, skip this step.

3. **Bootstrap local development:**
   - Create the Python 3.12+ virtual environment and install dependencies:
     `uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt`
     (or `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` if `uv` is not installed).
   - Install frontend dependencies and build `web_dist/`:
     `(cd frontend && npm ci && npm run build)`
   - Copy `.env.example` to `.env.local` if `.env.local` does not already exist (never overwrite an existing `.env.local` and never commit it).

4. **Verify everything works:**
   - Run `./scripts/verify.sh verify-full` and confirm every check passes (Python byte-compile, `scripts/sync_readme.py --check`, `tsc --noEmit`, `vite build`, all unit/HTTP tests, and `demo.py --test`).
   - Show me the command to start the local workbench (`.venv/bin/uvicorn web_app:app --reload` -> `http://127.0.0.1:8000`) and confirm readiness without leaving stray background servers running unless I ask.

5. **Adopt the repo's standing rules for all future work:**
   - After substantive state-changing tasks, overwrite `docs/memory/state.md` concisely (`<= 70` lines) and record durable design choices or traps in `docs/memory/decisions.md` / `docs/memory/gotchas.md`.
   - Whenever transliteration rules, G2P (`g2p.py`), renderer (`renderer.py`), affix rules (`data/affix_rules.json`), engine constants (`engine.py`), or lexicon seeds (`data/perso_arabic_lexicon.json`) change, run `.venv/bin/python scripts/sync_readme.py --write` AND update `README.md` prose + Transliteration Changelog before committing.
   - Public-repo privacy rule: NEVER commit or write secrets, API keys (`nvapi-...`), database URLs, Cloudflare Access AUD tags, personal email addresses, or private local filesystem paths into any repo file (including `docs/memory/`, `README.md`, `GEMINI.md`, or comments).
   - Never build frontend assets into `public/` (always `web_dist/` so FastAPI auth gating is preserved).
```
