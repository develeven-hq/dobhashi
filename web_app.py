"""FastAPI web workbench, API, and Bengali Wikipedia RTL proxy for Dobhashi.

Run locally with:
    uvicorn web_app:app --reload
Then open:
    http://127.0.0.1:8000

On Vercel, ``pyproject.toml`` exposes ``web_app:app`` natively on Fluid Compute.
When ``CF_ACCESS_AUD`` is configured, every route (except a minimized
``GET /api/health`` probe) requires a verified Cloudflare Access JWT.
"""

from __future__ import annotations

import os
import re
import threading
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import asdict
from html import escape as html_escape
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlencode, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

import ai_nim
import wiki_demo
from auth import AuthConfig, CurrentUser
from db import DobhashiDB, is_default_ai_base_url
from engine import DobhashiEngine
from g2p import normalize_bengali

BASE_DIR = Path(__file__).resolve().parent
WEB_DIST_DIR = BASE_DIR / "web_dist"
PUBLIC_DIR = BASE_DIR / "public"
LEGACY_STATIC_INDEX = BASE_DIR / "static" / "index.html"
OVERLAY_FALLBACK_DIR = BASE_DIR / "frontend" / "wiki-overlay"
FRONTEND_PUBLIC_DIR = BASE_DIR / "frontend" / "public"
README_PATH = BASE_DIR / "README.md"

MAX_WIKI_RESPONSE_BYTES = 4_200_000  # Keep margin below Vercel's 4.5 MB body cap
MAX_WIKI_TITLE_LEN = 250
MAX_SCANNER_TEXT_LEN = 100_000

VALID_NOTE_STATUSES = frozenset({"open", "ai_ready", "needs_discussion", "resolved", "dismissed"})
VALID_AI_TRIGGER_MODES = frozenset({"auto", "manual"})
_BENGALI_SENTENCE_SPLIT_RE = re.compile(r"[।\n!?]+")


def _resolve_spa_dir() -> Path:
    if (WEB_DIST_DIR / "index.html").exists():
        return WEB_DIST_DIR
    if (PUBLIC_DIR / "index.html").exists():
        return PUBLIC_DIR
    return LEGACY_STATIC_INDEX.parent


def _resolve_index_path() -> Path:
    candidate = _resolve_spa_dir() / "index.html"
    if candidate.exists():
        return candidate
    return LEGACY_STATIC_INDEX


def _resolve_overlay_asset(filename: str) -> Path:
    dist_file = WEB_DIST_DIR / filename
    if dist_file.is_file():
        return dist_file
    return OVERLAY_FALLBACK_DIR / filename


def _resolve_public_asset(filename: str) -> Path:
    dist_file = WEB_DIST_DIR / filename
    if dist_file.is_file():
        return dist_file
    return FRONTEND_PUBLIC_DIR / filename


def _safe_redirect_path(request: Request) -> str:
    path = request.url.path or "/"
    if not path.startswith("/") or path.startswith("//"):
        path = "/"
    query = request.url.query
    if query:
        return f"{path}?{query}"
    return path


def _host_without_port(raw_host: str | None) -> str:
    if not raw_host:
        return ""
    text = raw_host.strip().lower()
    if text.startswith("["):
        end = text.find("]")
        return text[1:end] if end > 1 else text
    return text.split(":", 1)[0]


def _normalize_url_for_compare(raw: str) -> str:
    parsed = urlsplit((raw or "").strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    default_port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    host_part = f"[{host}]" if ":" in host else host
    netloc = f"{host_part}:{port}" if port is not None and port != default_port else host_part
    path = parsed.path.rstrip("/")
    return f"{scheme}://{netloc}{path}"


def _extract_context_snippet(text: str, needle: str, max_len: int = 240) -> str:
    if not text or not needle:
        return ""
    for part in _BENGALI_SENTENCE_SPLIT_RE.split(text):
        cleaned = re.sub(r"\s+", " ", part).strip()
        if needle in cleaned:
            if len(cleaned) <= max_len:
                return cleaned
            idx = cleaned.find(needle)
            start = max(0, idx - 90)
            end = min(len(cleaned), idx + len(needle) + 90)
            return cleaned[start:end].strip()
    return ""


def _serialize_result_bundle(result: Any) -> dict[str, Any]:
    return {
        "clean": result.clean,
        "vocalized": result.vocalized,
        "tokens": result.tokens,
        "segments": result.segments,
    }


def _resolve_candidate_payload(bn_word: str, candidate: dict[str, Any]) -> dict[str, Any]:
    save_mode = str(candidate.get("save_mode", "word") or "word").strip().lower()
    if save_mode == "root":
        target_bn = str(candidate.get("root_bn") or candidate.get("bn_word") or bn_word).strip()
        target_pa_clean = str(candidate.get("root_pa_clean") or candidate.get("pa_clean") or "").strip()
        target_pa_voc = str(
            candidate.get("root_pa_vocalized")
            or candidate.get("pa_vocalized")
            or target_pa_clean
        ).strip()
    else:
        target_bn = str(candidate.get("bn_word") or bn_word).strip()
        target_pa_clean = str(candidate.get("pa_clean") or "").strip()
        target_pa_voc = str(candidate.get("pa_vocalized") or target_pa_clean).strip()

    if not target_bn or not target_pa_clean:
        raise ValueError("Candidate must include non-empty Bengali word and pa_clean.")

    return {
        "bn_word": target_bn,
        "pa_clean": target_pa_clean,
        "pa_vocalized": target_pa_voc or target_pa_clean,
        "ipa": str(candidate.get("ipa") or "").strip(),
        "origin": str(candidate.get("origin") or "custom").strip().lower() or "custom",
        "category": str(candidate.get("category") or "custom").strip().lower() or "custom",
        "allow_suffix_split": bool(candidate.get("allow_suffix_split", True)),
        "priority": int(candidate.get("priority", 100) if candidate.get("priority") is not None else 100),
    }


class TranslateRequest(BaseModel):
    text: str = Field(
        default="",
        max_length=20_000,
        description="Bengali or mixed-script text to transliterate (max 20,000 chars).",
    )


class ExceptionUpsertRequest(BaseModel):
    bn_word: str = Field(..., min_length=1, max_length=200, description="Bengali word or multi-word phrase.")
    pa_clean: str = Field(..., min_length=1, max_length=300, description="Clean Perso-Arabic output.")
    pa_vocalized: str | None = Field(
        default=None,
        max_length=400,
        description="Vocalized Perso-Arabic output (defaults to pa_clean if omitted).",
    )
    ipa: str = Field(default="", max_length=200, description="IPA transcription.")
    category: str = Field(default="custom", max_length=80, description="Lexicon category label.")
    origin: str = Field(
        default="custom",
        max_length=80,
        description="Etymological origin (arabic, persian, turkic, bengali, custom).",
    )
    allow_suffix_split: bool = Field(
        default=True,
        description="Allow suffix splitting when this word appears as a stem.",
    )


class BulkImportRequest(BaseModel):
    entries: list[ExceptionUpsertRequest] = Field(default_factory=list, max_length=1000)


class PreviewCandidate(BaseModel):
    save_mode: Literal["root", "word"] = "word"
    bn_word: str = Field(default="", max_length=200)
    pa_clean: str = Field(default="", max_length=300)
    pa_vocalized: str | None = Field(default=None, max_length=400)
    ipa: str = Field(default="", max_length=200)
    origin: str = Field(default="custom", max_length=80)
    category: str = Field(default="custom", max_length=80)
    allow_suffix_split: bool = True
    root_bn: str = Field(default="", max_length=200)
    root_pa_clean: str = Field(default="", max_length=300)
    root_pa_vocalized: str | None = Field(default=None, max_length=400)


class PreviewRuleRequest(BaseModel):
    bn_word: str = Field(..., min_length=1, max_length=200)
    context_sentence: str = Field(default="", max_length=2000)
    candidate: PreviewCandidate


class NoteCreateRequest(BaseModel):
    bn_word: str = Field(..., min_length=1, max_length=200)
    context_sentence: str = Field(default="", max_length=2000)
    source_page: str = Field(default="translator", max_length=300)
    error_type: str = Field(default="other", max_length=80)
    note: str = Field(default="", max_length=2000)


class NotePatchRequest(BaseModel):
    status: str | None = Field(default=None, max_length=40)
    note: str | None = Field(default=None, max_length=2000)
    error_type: str | None = Field(default=None, max_length=80)


class NoteCommentRequest(BaseModel):
    body: str = Field(..., min_length=1, max_length=2000)


class NoteApproveRequest(BaseModel):
    save_mode: Literal["root", "word"] = "word"
    bn_word: str | None = Field(default=None, max_length=200)
    pa_clean: str | None = Field(default=None, max_length=300)
    pa_vocalized: str | None = Field(default=None, max_length=400)
    ipa: str | None = Field(default=None, max_length=200)
    origin: str | None = Field(default=None, max_length=80)
    category: str | None = Field(default=None, max_length=80)
    allow_suffix_split: bool = True
    priority: int | None = Field(default=None, ge=0, le=1000)
    root_bn: str | None = Field(default=None, max_length=200)
    root_pa_clean: str | None = Field(default=None, max_length=300)
    root_pa_vocalized: str | None = Field(default=None, max_length=400)
    add_golden: bool = False
    golden_bn_input: str | None = Field(default=None, max_length=2000)
    golden_expected_clean: str | None = Field(default=None, max_length=2000)
    golden_expected_vocalized: str | None = Field(default=None, max_length=2000)
    golden_category: str = Field(default="notes", max_length=80)
    golden_notes: str = Field(default="", max_length=1000)


class PrefixRuleRequest(BaseModel):
    bn_prefix: str = Field(..., min_length=1, max_length=100)
    pa_prefix: str = Field(..., min_length=1, max_length=150)
    pa_vocalized_prefix: str | None = Field(default=None, max_length=200)


class SuffixRuleRequest(BaseModel):
    bn_suffix: str = Field(..., min_length=1, max_length=100)
    pa_suffix: str = Field(..., min_length=1, max_length=150)
    pa_vocalized_suffix: str | None = Field(default=None, max_length=200)


class GoldenTestRequest(BaseModel):
    bn_input: str = Field(..., min_length=1, max_length=2000)
    expected_clean: str = Field(..., min_length=1, max_length=2000)
    expected_vocalized: str = Field(default="", max_length=2000)
    category: str = Field(default="general", max_length=80)
    notes: str = Field(default="", max_length=1000)


class GoldenImportRequest(BaseModel):
    items: list[GoldenTestRequest] = Field(default_factory=list, max_length=2000)


class ScannerRequest(BaseModel):
    text: str | None = Field(default=None, max_length=MAX_SCANNER_TEXT_LEN)
    wiki_title: str | None = Field(default=None, max_length=MAX_WIKI_TITLE_LEN)
    limit: int = Field(default=100, ge=1, le=500)


class SettingsUpdateRequest(BaseModel):
    ai_trigger_mode: str | None = Field(default=None, max_length=20)
    ai_base_url: str | None = Field(default=None, max_length=500)
    ai_model: str | None = Field(default=None, max_length=200)
    ai_few_shot_enabled: bool | None = None
    ai_few_shot_count: int | None = Field(default=None, ge=0, le=50)
    orthography_style_guide: str | None = Field(default=None, max_length=20_000)
    ai_api_key: str | None = Field(default=None, max_length=500)
    clear_api_key: bool | None = None


class AIModelsRequest(BaseModel):
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=500)
    include_non_chat: bool = False


class AITestRequest(BaseModel):
    base_url: str | None = Field(default=None, max_length=500)
    api_key: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    verify_chat: bool = False


def _build_proxy_header(title: str, mode: str, font: str) -> str:
    """Build the compact sticky top bar injected into proxied Wikipedia pages."""
    encoded_title = quote(title.strip(), safe="")
    clean_url = f"/wiki/{encoded_title}?{urlencode({'mode': 'clean', 'font': font})}"
    voc_url = f"/wiki/{encoded_title}?{urlencode({'mode': 'vocalized', 'font': font})}"
    naskh_url = f"/wiki/{encoded_title}?{urlencode({'mode': mode, 'font': 'naskh'})}"
    nastaliq_url = f"/wiki/{encoded_title}?{urlencode({'mode': mode, 'font': 'nastaliq'})}"
    notes_href = f"/#notes?source=wiki:{encoded_title}"
    safe_title = html_escape(title)

    clean_cls = "active" if mode == "clean" else ""
    voc_cls = "active" if mode == "vocalized" else ""
    naskh_cls = "active" if font == "naskh" else ""
    nastaliq_cls = "active" if font == "nastaliq" else ""

    return f"""  <header class="dobhashi-banner" id="db-proxy-bar" data-wiki-title="{safe_title}">
    <div class="dobhashi-banner-inner">
      <div class="proxy-bar-group">
        <a class="proxy-home-link" href="/">← Dobhashi Studio</a>
        <form class="proxy-search-form" action="/wiki" method="get">
          <input type="text" name="title" value="{safe_title}" placeholder="বাংলা উইকিপিডিয়া..." aria-label="Bengali Wikipedia title" required>
          <input type="hidden" name="mode" value="{mode}">
          <input type="hidden" name="font" value="{font}">
          <button type="submit">Go</button>
        </form>
      </div>
      <div class="proxy-bar-group">
        <div class="proxy-seg" role="group" aria-label="Rendering mode">
          <a href="{clean_url}" class="{clean_cls}">Clean</a>
          <a href="{voc_url}" class="{voc_cls}">Vocalized</a>
        </div>
        <div class="proxy-seg" role="group" aria-label="Arabic font">
          <a href="{naskh_url}" class="{naskh_cls}">Naskh</a>
          <a href="{nastaliq_url}" class="{nastaliq_cls}">Nastaliq</a>
        </div>
        <button id="db-toggle-flag" class="db-overlay-btn" type="button" aria-pressed="false">Flag Mode</button>
        <button id="db-toggle-gloss" class="db-overlay-btn" type="button" aria-pressed="false">Bengali Gloss</button>
        <button id="db-refresh-article" class="db-overlay-btn" type="button">Re-render Fresh</button>
        <a id="db-article-notes-badge" class="db-notes-badge" href="{notes_href}" data-count="0">0 notes</a>
      </div>
    </div>
  </header>"""


def _build_proxy_error_html(title: str, error_msg: str, mode: str, font: str) -> str:
    safe_title = html_escape(title)
    safe_err = html_escape(error_msg)
    header = _build_proxy_header(title=title, mode=mode, font=font)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Wikipedia Proxy Error — Dobhashi</title>
  <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;600;700&family=Noto+Sans+Bengali:wght@400;600&display=swap" rel="stylesheet">
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; background: #f6f4ef; color: #171614; font-family: "IBM Plex Sans", system-ui, sans-serif; }}
    .dobhashi-banner {{ background: #171614; color: #f6f4ef; padding: 0.7rem 1.25rem; border-bottom: 2px solid #0f4c3a; }}
    .dobhashi-banner-inner {{ max-width: 1040px; margin: 0 auto; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 0.65rem; }}
    .proxy-bar-group {{ display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; }}
    .proxy-home-link {{ padding: 0.35rem 0.65rem; background: #ffffff; color: #171614; font-weight: 600; font-size: 0.84rem; text-decoration: none; }}
    .proxy-search-form {{ display: inline-flex; border: 1px solid #5a5650; background: #24221f; }}
    .proxy-search-form input {{ border: none; background: transparent; color: #ffffff; padding: 0.35rem 0.6rem; font-family: "Noto Sans Bengali", sans-serif; width: 170px; }}
    .proxy-search-form button {{ border: none; border-left: 1px solid #5a5650; background: #0f4c3a; color: #ffffff; padding: 0.35rem 0.65rem; font-weight: 600; cursor: pointer; }}
    .proxy-seg {{ display: inline-flex; border: 1px solid #5a5650; }}
    .proxy-seg a {{ padding: 0.32rem 0.6rem; font-size: 0.8rem; font-weight: 600; text-decoration: none; color: #d6d2c9; background: #24221f; border-right: 1px solid #5a5650; }}
    .proxy-seg a:last-child {{ border-right: none; }}
    .proxy-seg a.active {{ background: #0f4c3a; color: #ffffff; }}
    .db-overlay-btn, .db-notes-badge {{ display: inline-flex; align-items: center; padding: 0.32rem 0.65rem; background: #24221f; color: #e9e5dc; border: 1px solid #5a5650; font-size: 0.8rem; font-weight: 600; text-decoration: none; cursor: pointer; }}
    .db-notes-badge {{ color: #e9d8a6; }}
    main {{ max-width: 720px; margin: 3rem auto; padding: 2rem; background: #ffffff; border: 1px solid #1c1917; }}
    h1 {{ margin-top: 0; color: #991b1b; font-size: 1.4rem; }}
    .err {{ padding: 0.85rem 1rem; background: #fef2f2; border: 1px solid #991b1b; color: #7f1d1d; }}
    .presets {{ margin-top: 1.25rem; display: flex; flex-wrap: wrap; gap: 0.5rem; }}
    .presets a {{ padding: 0.4rem 0.75rem; border: 1px solid #1c1917; color: #171614; text-decoration: none; font-family: "Noto Sans Bengali", sans-serif; }}
    .presets a:hover {{ background: #0f4c3a; color: #ffffff; }}
  </style>
</head>
<body>
{header}
  <main>
    <h1>Could not load Wikipedia article “{safe_title}”</h1>
    <div class="err">{safe_err}</div>
    <p>Try searching for another Bengali Wikipedia article above, or open a known article:</p>
    <div class="presets">
      <a href="/wiki/{quote('ঢাকা', safe='')}?mode={mode}&font={font}">ঢাকা</a>
      <a href="/wiki/{quote('বাংলাদেশ', safe='')}?mode={mode}&font={font}">বাংলাদেশ</a>
      <a href="/wiki/{quote('বাংলা ভাষা', safe='')}?mode={mode}&font={font}">বাংলা ভাষা</a>
      <a href="/wiki/{quote('ইতিহাস', safe='')}?mode={mode}&font={font}">ইতিহাস</a>
    </div>
  </main>
</body>
</html>"""


def create_app(
    db_path: str | Path | None = None,
    database_url: str | None = None,
    admin_token: str | None = None,
    read_only: bool | None = None,
    cf_aud: str | None = None,
    cf_team_domain: str | None = None,
    allowed_emails: str | None = None,
    public_origin: str | None = None,
) -> FastAPI:
    """Create a configured FastAPI application bound to SQLite or PostgreSQL."""
    auth_config = AuthConfig.from_env(
        cf_aud=cf_aud,
        cf_team_domain=cf_team_domain,
        allowed_emails=allowed_emails,
        admin_token=admin_token,
        read_only=read_only,
        public_origin=public_origin,
    )
    effective_read_only = auth_config.read_only
    allow_localhost_ai = not auth_config.cf_access_enabled
    public_origin_host = (
        urlsplit(auth_config.public_origin).hostname.lower()
        if auth_config.public_origin and urlsplit(auth_config.public_origin).hostname
        else ""
    )

    state: dict[str, object] = {}
    db_init_lock = threading.Lock()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Keep ASGI startup non-blocking so static SPA assets (/, /assets/*, /api/me)
        # serve immediately without waiting on remote Postgres cold starts.
        try:
            yield
        finally:
            engine = state.pop("engine", None)
            db = state.pop("db", None)
            if engine is not None:
                engine.close()  # type: ignore[union-attr]
            if db is not None:
                db.close()  # type: ignore[union-attr]

    def get_db() -> DobhashiDB:
        db = state.get("db")
        if db is not None:
            return db  # type: ignore[return-value]
        with db_init_lock:
            db = state.get("db")
            if db is None:
                created_db = DobhashiDB(
                    db_path=db_path,
                    database_url=database_url,
                    check_same_thread=False,
                )
                state["db"] = created_db
                state["engine"] = DobhashiEngine(db=created_db)
                db = created_db
            return db  # type: ignore[return-value]

    def get_engine() -> DobhashiEngine:
        get_db()
        return state["engine"]  # type: ignore[return-value]

    def require_api_user(request: Request) -> CurrentUser:
        user = auth_config.authenticate_request(request)
        request.state.authenticated_user = user
        return user

    def require_write_user(request: Request) -> CurrentUser:
        user = auth_config.check_write_access(request)
        request.state.authenticated_user = user
        return user

    def _browser_auth_or_redirect(request: Request) -> CurrentUser | RedirectResponse:
        if not auth_config.cf_access_enabled:
            user = auth_config.authenticate_request(request)
            request.state.authenticated_user = user
            return user
        try:
            user = auth_config.authenticate_request(request)
            request.state.authenticated_user = user
            return user
        except HTTPException as exc:
            if exc.status_code == 401 and auth_config.public_origin and public_origin_host:
                req_host = _host_without_port(request.headers.get("host"))
                if req_host and req_host != public_origin_host:
                    target = f"{auth_config.public_origin}{_safe_redirect_path(request)}"
                    return RedirectResponse(url=target, status_code=302)
            raise

    def _optional_authenticated_user(request: Request) -> CurrentUser | None:
        if not auth_config.cf_access_enabled:
            user = auth_config.authenticate_request(request)
            request.state.authenticated_user = user
            return user
        try:
            user = auth_config.authenticate_request(request)
            request.state.authenticated_user = user
            return user
        except HTTPException:
            return None

    fastapi_app = FastAPI(
        title="Dobhashi Transliteration Workbench",
        description=(
            "Pronunciation-preserving Bengali-to-Perso-Arabic transliteration "
            "workbench, AI-assisted lexicon curation, and Wikipedia RTL proxy."
        ),
        lifespan=lifespan,
        docs_url=None if auth_config.cf_access_enabled else "/docs",
        redoc_url=None if auth_config.cf_access_enabled else "/redoc",
        openapi_url=None if auth_config.cf_access_enabled else "/openapi.json",
    )

    if auth_config.cf_access_enabled:
        @fastapi_app.middleware("http")
        async def _cf_access_no_store_middleware(request: Request, call_next):
            response = await call_next(request)
            if (
                "cache-control" not in response.headers
                and getattr(request.state, "authenticated_user", None) is not None
            ):
                response.headers["Cache-Control"] = "private, no-store"
            return response

    # ------------------------------------------------------------------
    # Static SPA & Interactive Overlay Assets (auth-gated under CF Access)
    # ------------------------------------------------------------------

    @fastapi_app.get("/", response_model=None)
    def serve_index(request: Request):
        auth_result = _browser_auth_or_redirect(request)
        if isinstance(auth_result, RedirectResponse):
            return auth_result
        index_path = _resolve_index_path()
        if not index_path.exists():
            raise HTTPException(status_code=500, detail="index.html not found.")
        return FileResponse(index_path, media_type="text/html; charset=utf-8")

    @fastapi_app.get("/favicon.ico", include_in_schema=False)
    def serve_favicon_ico() -> Response:
        icon_path = _resolve_public_asset("favicon.ico")
        if not icon_path.is_file():
            return Response(status_code=204)
        return FileResponse(
            icon_path,
            media_type="image/x-icon",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @fastapi_app.get("/favicon.svg", include_in_schema=False)
    def serve_favicon_svg() -> FileResponse:
        icon_path = _resolve_public_asset("favicon.svg")
        if not icon_path.is_file():
            raise HTTPException(status_code=404, detail="favicon.svg not found.")
        return FileResponse(
            icon_path,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @fastapi_app.get("/apple-touch-icon.png", include_in_schema=False)
    def serve_apple_touch_icon() -> FileResponse:
        icon_path = _resolve_public_asset("apple-touch-icon.png")
        if not icon_path.is_file():
            raise HTTPException(status_code=404, detail="apple-touch-icon.png not found.")
        return FileResponse(
            icon_path,
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @fastapi_app.get("/wiki-overlay.js", dependencies=[Depends(require_api_user)])
    def serve_wiki_overlay_js() -> FileResponse:
        js_path = _resolve_overlay_asset("wiki-overlay.js")
        if not js_path.is_file():
            raise HTTPException(status_code=404, detail="wiki-overlay.js not found.")
        return FileResponse(js_path, media_type="application/javascript; charset=utf-8")

    @fastapi_app.get("/wiki-overlay.css", dependencies=[Depends(require_api_user)])
    def serve_wiki_overlay_css() -> FileResponse:
        css_path = _resolve_overlay_asset("wiki-overlay.css")
        if not css_path.is_file():
            raise HTTPException(status_code=404, detail="wiki-overlay.css not found.")
        return FileResponse(css_path, media_type="text/css; charset=utf-8")

    @fastapi_app.get("/assets/{asset_path:path}", dependencies=[Depends(require_api_user)])
    def serve_spa_asset(asset_path: str) -> FileResponse:
        assets_dir = (WEB_DIST_DIR / "assets").resolve()
        if not asset_path or "\x00" in asset_path:
            raise HTTPException(status_code=400, detail="Invalid asset path.")
        candidate = (assets_dir / asset_path).resolve()
        try:
            candidate.relative_to(assets_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid asset path.") from exc
        if not candidate.is_file():
            raise HTTPException(status_code=404, detail="Asset not found.")
        return FileResponse(candidate)

    # ------------------------------------------------------------------
    # Health, Identity & Core Transliteration
    # ------------------------------------------------------------------

    @fastapi_app.get("/api/health")
    def api_health(request: Request) -> dict[str, object]:
        user = _optional_authenticated_user(request)
        if auth_config.cf_access_enabled and user is None:
            return {"status": "ok"}
        db = get_db()
        return {
            "status": "ok",
            "storage": db.storage_backend,
            "lexicon_count": db.count_lexicon(),
            "writes_enabled": not effective_read_only,
            "requires_admin_token": bool(auth_config.admin_token),
            "auth_mode": user.auth_mode if user is not None else "local_dev",
        }

    @fastapi_app.get("/api/me")
    def api_me(user: CurrentUser = Depends(require_api_user)) -> dict[str, object]:
        return {
            "email": user.email,
            "display_name": user.display_name,
            "auth_mode": user.auth_mode,
            "writes_enabled": not effective_read_only,
            "requires_admin_token": bool(auth_config.admin_token),
        }

    @fastapi_app.post("/api/translate", dependencies=[Depends(require_api_user)])
    def api_translate(payload: TranslateRequest) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        result = engine.transliterate(
            payload.text,
            log_unknown=not effective_read_only,
        )
        return {
            "clean": result.clean,
            "vocalized": result.vocalized,
            "tokens": result.tokens,
            "segments": result.segments,
            "flagged_words": sorted(db.list_flagged_words()),
        }

    @fastapi_app.post("/api/preview-rule", dependencies=[Depends(require_api_user)])
    def api_preview_rule(payload: PreviewRuleRequest) -> dict[str, object]:
        engine = get_engine()
        try:
            sim_candidate = _resolve_candidate_payload(
                payload.bn_word,
                payload.candidate.model_dump(),
            )
            word_before = engine.transliterate(payload.bn_word, log_unknown=False)
            word_after = engine.preview_with_candidate(payload.bn_word, sim_candidate)
            ctx_text = payload.context_sentence.strip()
            ctx_before = engine.transliterate(ctx_text, log_unknown=False) if ctx_text else None
            ctx_after = engine.preview_with_candidate(ctx_text, sim_candidate) if ctx_text else None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "bn_word": normalize_bengali(payload.bn_word.strip()),
            "context_sentence": ctx_text,
            "candidate": sim_candidate,
            "before": {
                "word": _serialize_result_bundle(word_before),
                "context": _serialize_result_bundle(ctx_before) if ctx_before is not None else None,
            },
            "after": {
                "word": _serialize_result_bundle(word_after),
                "context": _serialize_result_bundle(ctx_after) if ctx_after is not None else None,
            },
        }

    # ------------------------------------------------------------------
    # Correction Notes & AI Suggestion Workflow
    # ------------------------------------------------------------------

    @fastapi_app.get("/api/notes", dependencies=[Depends(require_api_user)])
    def api_list_notes(
        status: str | None = Query(default=None),
        error_type: str | None = Query(default=None),
        flagged_by: str | None = Query(default=None),
        source_page: str | None = Query(default=None),
        q: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=500),
    ) -> dict[str, object]:
        db = get_db()
        notes = db.list_notes(
            status=status,
            error_type=error_type,
            flagged_by=flagged_by,
            source_page=source_page,
            query=q,
            limit=limit,
        )
        counts = db.count_notes_by_status(source_page=source_page)
        return {
            "items": [asdict(n) for n in notes],
            "counts": counts,
            "total": len(notes),
        }

    @fastapi_app.get("/api/notes/{note_id}", dependencies=[Depends(require_api_user)])
    def api_get_note(note_id: int) -> dict[str, object]:
        db = get_db()
        note = db.get_note(note_id)
        if note is None:
            raise HTTPException(status_code=404, detail=f"Note {note_id} not found.")
        comments = db.list_note_comments(note_id)
        return {
            "note": asdict(note),
            "comments": [asdict(c) for c in comments],
        }

    @fastapi_app.post("/api/notes")
    def api_create_note(
        payload: NoteCreateRequest,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        clean_bn = normalize_bengali(payload.bn_word.strip())
        if not clean_bn:
            raise HTTPException(status_code=400, detail="bn_word must not be empty.")

        snapshot = engine.transliterate(clean_bn, log_unknown=False)
        first_token = snapshot.tokens[0] if snapshot.tokens else {}
        source_layer = (
            "phrase"
            if " " in clean_bn and len(snapshot.tokens) > 1
            else str(first_token.get("source_layer") or "")
        )
        ipa_guess = " ".join(
            str(t.get("ipa") or "").strip() for t in snapshot.tokens if t.get("ipa")
        ).strip()

        note, created = db.create_or_bump_note(
            bn_word=clean_bn,
            current_pa_clean=snapshot.clean,
            current_pa_vocalized=snapshot.vocalized,
            source_layer=source_layer,
            ipa_guess=ipa_guess,
            context_sentence=payload.context_sentence.strip(),
            source_page=payload.source_page.strip() or "translator",
            error_type=payload.error_type.strip() or "other",
            note=payload.note.strip(),
            flagged_by=user.email,
        )
        return {"note": asdict(note), "created": created}

    @fastapi_app.patch("/api/notes/{note_id}")
    def api_patch_note(
        note_id: int,
        payload: NotePatchRequest,
        _user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        if payload.status is not None:
            target_status = payload.status.strip().lower()
        else:
            existing = db.get_note(note_id)
            if existing is None:
                raise HTTPException(status_code=404, detail=f"Note {note_id} not found.")
            target_status = existing.status.strip().lower()
        if target_status not in VALID_NOTE_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid status '{target_status}'. Allowed: {sorted(VALID_NOTE_STATUSES)}.",
            )
        updated = db.update_note_status(
            note_id,
            target_status,
            note=payload.note,
            error_type=payload.error_type,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Note {note_id} not found.")
        return {"note": asdict(updated)}

    @fastapi_app.post("/api/notes/{note_id}/comments")
    def api_add_note_comment(
        note_id: int,
        payload: NoteCommentRequest,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        body = payload.body.strip()
        if not body:
            raise HTTPException(status_code=400, detail="Comment body must not be empty.")
        comment = db.add_note_comment_if_exists(note_id, author_email=user.email, body=body)
        if comment is None:
            raise HTTPException(status_code=404, detail=f"Note {note_id} not found.")
        return {"comment": asdict(comment)}

    @fastapi_app.post("/api/notes/{note_id}/suggest")
    def api_suggest_note(
        note_id: int,
        _user: CurrentUser = Depends(require_write_user),
    ):
        db = get_db()
        note = db.get_note(note_id)
        if note is None:
            raise HTTPException(status_code=404, detail=f"Note {note_id} not found.")

        settings = db.get_workbench_settings(include_secret=True)
        model = str(settings.get("ai_model") or "").strip()
        base_url = str(settings.get("ai_base_url") or "").strip()
        api_key = str(settings.get("ai_api_key") or "").strip()
        style_guide = str(settings.get("orthography_style_guide") or "")
        few_shot_enabled = bool(settings.get("ai_few_shot_enabled", True))
        few_shot_count = int(settings.get("ai_few_shot_count", 12) or 12)

        few_shot_entries = (
            ai_nim.select_few_shot_examples(
                note.bn_word,
                note.error_type,
                db.list_lexicon_entries(),
                limit=max(0, min(few_shot_count, 40)),
            )
            if few_shot_enabled and few_shot_count > 0
            else []
        )

        try:
            suggestion = ai_nim.suggest_transliteration(
                note=note,
                style_guide=style_guide,
                few_shot_entries=few_shot_entries,
                prefixes=db.get_prefix_rules(),
                suffixes=db.get_suffix_rules(),
                base_url=base_url,
                api_key=api_key,
                model=model,
                allow_localhost=allow_localhost_ai,
            )
        except (ai_nim.AIProviderError, ValueError) as exc:
            err_msg = str(exc) or type(exc).__name__
            errored = db.save_note_ai_suggestion(note_id, {}, model=model, error=err_msg)
            return JSONResponse(
                status_code=502,
                content={
                    "detail": err_msg,
                    "note": asdict(errored) if errored is not None else asdict(note),
                },
            )

        ready = db.save_note_ai_suggestion_and_status(
            note_id,
            suggestion,
            model=model,
            status="ai_ready",
        )
        assert ready is not None
        return {"note": asdict(ready), "suggestion": suggestion}

    @fastapi_app.post("/api/notes/{note_id}/approve")
    def api_approve_note(
        note_id: int,
        payload: NoteApproveRequest,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        note = db.get_note(note_id)
        if note is None:
            raise HTTPException(status_code=404, detail=f"Note {note_id} not found.")

        save_mode = payload.save_mode
        if save_mode == "root":
            target_bn = (payload.root_bn or note.ai_root_bn or payload.bn_word or note.bn_word).strip()
            target_pa_clean = (
                payload.root_pa_clean
                or note.ai_root_pa_clean
                or payload.pa_clean
                or note.ai_pa_clean
                or ""
            ).strip()
            target_pa_voc = (
                payload.root_pa_vocalized
                or note.ai_root_pa_vocalized
                or payload.pa_vocalized
                or note.ai_pa_vocalized
                or target_pa_clean
            ).strip()
        else:
            target_bn = (payload.bn_word or note.bn_word).strip()
            target_pa_clean = (payload.pa_clean or note.ai_pa_clean or "").strip()
            target_pa_voc = (payload.pa_vocalized or note.ai_pa_vocalized or target_pa_clean).strip()

        if not target_bn or not target_pa_clean:
            raise HTTPException(
                status_code=400,
                detail="Both target Bengali word and pa_clean are required to approve.",
            )

        origin = (payload.origin or note.ai_origin or "custom").strip().lower() or "custom"
        category = (payload.category or note.ai_category or "custom").strip().lower() or "custom"
        ipa = (payload.ipa if payload.ipa is not None else note.ai_ipa or note.ipa_guess or "").strip()
        priority = (
            payload.priority
            if payload.priority is not None
            else (90 if category == "custom" else 80)
        )

        entry = db.upsert_lexicon_entry(
            bn_word=target_bn,
            pa_clean=target_pa_clean,
            pa_vocalized=target_pa_voc or target_pa_clean,
            ipa=ipa,
            category=category,
            allow_suffix_split=payload.allow_suffix_split,
            priority=priority,
            origin=origin,
            updated_by=user.email,
        )
        engine.invalidate_cache()

        resolved = db.mark_note_resolved(
            note_id,
            resolved_bn_word=entry.bn_word,
            resolved_pa_clean=entry.pa_clean,
            resolved_by=user.email,
        )
        assert resolved is not None

        golden_test = None
        if payload.add_golden:
            golden_input = (
                (payload.golden_bn_input or "").strip()
                or note.bn_word
            )
            provided_clean = (payload.golden_expected_clean or "").strip()
            provided_voc = (payload.golden_expected_vocalized or "").strip()
            if not provided_clean or not provided_voc:
                re_eval = engine.transliterate(golden_input, log_unknown=False)
                expected_clean = provided_clean or re_eval.clean
                expected_voc = provided_voc or re_eval.vocalized
            else:
                expected_clean = provided_clean
                expected_voc = provided_voc
            golden_test = asdict(
                db.upsert_golden_test(
                    bn_input=golden_input,
                    expected_clean=expected_clean,
                    expected_vocalized=expected_voc,
                    category=payload.golden_category.strip() or "notes",
                    notes=payload.golden_notes.strip() or f"Locked from note #{note_id}",
                    created_by=user.email,
                )
            )

        return {
            "note": asdict(resolved),
            "entry": asdict(entry),
            "golden_test": golden_test,
        }

    # ------------------------------------------------------------------
    # Lexicon Exceptions & Review Queue
    # ------------------------------------------------------------------

    @fastapi_app.get("/api/exceptions", dependencies=[Depends(require_api_user)])
    def api_list_exceptions(
        q: str | None = Query(default=None, description="Optional search filter."),
        origin: str | None = Query(default=None, description="Optional etymological origin filter."),
    ) -> dict[str, object]:
        db = get_db()
        entries = db.list_lexicon_entries(query=q, origin=origin)
        return {
            "items": [asdict(entry) for entry in entries],
            "total": len(entries),
        }

    @fastapi_app.post("/api/exceptions")
    def api_upsert_exception(
        payload: ExceptionUpsertRequest,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        entry = db.upsert_lexicon_entry(
            bn_word=payload.bn_word,
            pa_clean=payload.pa_clean,
            pa_vocalized=payload.pa_vocalized,
            ipa=payload.ipa,
            category=payload.category or "custom",
            allow_suffix_split=payload.allow_suffix_split,
            priority=90 if (payload.category or "custom") == "custom" else 50,
            origin=payload.origin or "custom",
            updated_by=user.email,
        )
        engine.invalidate_cache()
        return {"entry": asdict(entry)}

    @fastapi_app.put("/api/exceptions/{entry_id}")
    def api_update_exception_by_id(
        entry_id: int,
        payload: ExceptionUpsertRequest,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        updated = db.update_lexicon_entry_by_id(
            entry_id,
            bn_word=payload.bn_word,
            pa_clean=payload.pa_clean,
            pa_vocalized=payload.pa_vocalized,
            ipa=payload.ipa,
            category=payload.category or "custom",
            origin=payload.origin or "custom",
            allow_suffix_split=payload.allow_suffix_split,
            updated_by=user.email,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Lexicon entry {entry_id} not found.")
        engine.invalidate_cache()
        return {"entry": asdict(updated)}

    @fastapi_app.post("/api/exceptions/import")
    def api_bulk_import_exceptions(
        payload: BulkImportRequest,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        imported = db.bulk_upsert_lexicon_entries(
            [item.model_dump() for item in payload.entries],
            updated_by=user.email,
        )
        engine.invalidate_cache()
        return {"imported": imported, "total": db.count_lexicon()}

    @fastapi_app.delete("/api/exceptions/{bn_word:path}")
    def api_delete_exception(
        bn_word: str,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        deleted = db.delete_lexicon_entry(bn_word, deleted_by=user.email)
        if not deleted:
            raise HTTPException(
                status_code=404,
                detail=f"Lexicon entry '{bn_word}' not found.",
            )
        engine.invalidate_cache()
        return {"deleted": True, "bn_word": bn_word}

    @fastapi_app.get("/api/review-queue", dependencies=[Depends(require_api_user)])
    def api_review_queue(
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, object]:
        db = get_db()
        items = db.get_review_queue(limit=limit)
        return {
            "items": [asdict(item) for item in items],
            "total": db.count_review_queue(),
        }

    @fastapi_app.delete("/api/review-queue")
    def api_clear_review_queue(
        _user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        cleared = db.clear_review_queue()
        return {"cleared": cleared}

    @fastapi_app.delete("/api/review-queue/{bn_word:path}")
    def api_delete_review_word(
        bn_word: str,
        _user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        deleted = db.delete_review_word(bn_word)
        if not deleted:
            raise HTTPException(
                status_code=404,
                detail=f"Review queue word '{bn_word}' not found.",
            )
        return {"deleted": True, "bn_word": bn_word}

    # ------------------------------------------------------------------
    # Affix Rules & Documentation
    # ------------------------------------------------------------------

    @fastapi_app.get("/api/rules/prefixes", dependencies=[Depends(require_api_user)])
    def api_list_prefixes() -> dict[str, object]:
        db = get_db()
        rules = db.get_prefix_rules()
        return {"items": [asdict(r) for r in rules], "total": len(rules)}

    @fastapi_app.post("/api/rules/prefixes")
    def api_upsert_prefix(
        payload: PrefixRuleRequest,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        rule = db.upsert_prefix_rule(
            bn_prefix=payload.bn_prefix,
            pa_prefix=payload.pa_prefix,
            pa_vocalized_prefix=(payload.pa_vocalized_prefix or payload.pa_prefix).strip(),
            updated_by=user.email,
        )
        engine.invalidate_cache()
        return {"rule": asdict(rule)}

    @fastapi_app.delete("/api/rules/prefixes/{bn_prefix:path}")
    def api_delete_prefix(
        bn_prefix: str,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        deleted = db.delete_prefix_rule(bn_prefix, deleted_by=user.email)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Prefix rule '{bn_prefix}' not found.")
        engine.invalidate_cache()
        return {"deleted": True, "bn_prefix": bn_prefix}

    @fastapi_app.get("/api/rules/suffixes", dependencies=[Depends(require_api_user)])
    def api_list_suffixes() -> dict[str, object]:
        db = get_db()
        rules = db.get_suffix_rules()
        return {"items": [asdict(r) for r in rules], "total": len(rules)}

    @fastapi_app.post("/api/rules/suffixes")
    def api_upsert_suffix(
        payload: SuffixRuleRequest,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        rule = db.upsert_suffix_rule(
            bn_suffix=payload.bn_suffix,
            pa_suffix=payload.pa_suffix,
            pa_vocalized_suffix=(payload.pa_vocalized_suffix or payload.pa_suffix).strip(),
            updated_by=user.email,
        )
        engine.invalidate_cache()
        return {"rule": asdict(rule)}

    @fastapi_app.delete("/api/rules/suffixes/{bn_suffix:path}")
    def api_delete_suffix(
        bn_suffix: str,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        deleted = db.delete_suffix_rule(bn_suffix, deleted_by=user.email)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Suffix rule '{bn_suffix}' not found.")
        engine.invalidate_cache()
        return {"deleted": True, "bn_suffix": bn_suffix}

    @fastapi_app.get("/api/rules/readme", dependencies=[Depends(require_api_user)])
    def api_rules_readme() -> dict[str, object]:
        if README_PATH.is_file():
            return {"content": README_PATH.read_text(encoding="utf-8"), "exists": True}
        return {
            "content": "# Dobhashi Rules\n\nNo README.md file was found in the repository root.",
            "exists": False,
        }

    # ------------------------------------------------------------------
    # Golden Tests Regression Suite
    # ------------------------------------------------------------------

    @fastapi_app.get("/api/golden", dependencies=[Depends(require_api_user)])
    def api_list_golden(category: str | None = Query(default=None)) -> dict[str, object]:
        db = get_db()
        items = db.list_golden_tests(category=category)
        return {"items": [asdict(item) for item in items], "total": len(items)}

    @fastapi_app.get("/api/golden/export", dependencies=[Depends(require_api_user)])
    def api_export_golden() -> dict[str, object]:
        db = get_db()
        items = [asdict(item) for item in db.list_golden_tests()]
        return {"target": "golden", "items": items, "total": len(items)}

    @fastapi_app.post("/api/golden")
    def api_upsert_golden(
        payload: GoldenTestRequest,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        item = db.upsert_golden_test(
            bn_input=payload.bn_input,
            expected_clean=payload.expected_clean,
            expected_vocalized=payload.expected_vocalized,
            category=payload.category,
            notes=payload.notes,
            created_by=user.email,
        )
        return {"test": asdict(item)}

    @fastapi_app.post("/api/golden/import")
    def api_import_golden(
        payload: GoldenImportRequest,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        try:
            imported = db.bulk_upsert_golden_tests(
                [row.model_dump() for row in payload.items],
                created_by=user.email,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"imported": imported, "total": db.count_golden_tests()}

    @fastapi_app.post("/api/golden/run", dependencies=[Depends(require_api_user)])
    def api_run_golden() -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        tests = db.list_golden_tests()
        results: list[dict[str, object]] = []
        passed = 0
        for test in tests:
            actual = engine.transliterate(test.bn_input, log_unknown=False)
            clean_ok = actual.clean == test.expected_clean
            voc_ok = (
                True
                if not test.expected_vocalized
                else actual.vocalized == test.expected_vocalized
            )
            ok = clean_ok and voc_ok
            if ok:
                passed += 1
            results.append(
                {
                    "id": test.id,
                    "bn_input": test.bn_input,
                    "category": test.category,
                    "notes": test.notes,
                    "expected_clean": test.expected_clean,
                    "actual_clean": actual.clean,
                    "expected_vocalized": test.expected_vocalized,
                    "actual_vocalized": actual.vocalized,
                    "passed": ok,
                    "clean_ok": clean_ok,
                    "vocalized_ok": voc_ok,
                }
            )
        return {
            "total": len(tests),
            "passed": passed,
            "failed": len(tests) - passed,
            "results": results,
        }

    @fastapi_app.delete("/api/golden/{test_id}")
    def api_delete_golden(
        test_id: int,
        _user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        deleted = db.delete_golden_test(test_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Golden test {test_id} not found.")
        return {"deleted": True, "id": test_id}

    # ------------------------------------------------------------------
    # Corpus & Wikipedia Scanner
    # ------------------------------------------------------------------

    @fastapi_app.post("/api/scanner/scan", dependencies=[Depends(require_api_user)])
    def api_scanner_scan(payload: ScannerRequest) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        wiki_title = (payload.wiki_title or "").strip()
        raw_text = (payload.text or "").strip()
        if not wiki_title and not raw_text:
            raise HTTPException(
                status_code=400,
                detail="Provide either 'text' or 'wiki_title' to scan.",
            )

        if wiki_title:
            try:
                raw_html = wiki_demo.fetch_bengali_wikipedia_html(
                    wiki_title,
                    user_agent=wiki_demo.DEFAULT_USER_AGENT,
                )
            except wiki_demo.WikiFetchError as exc:
                status = 404 if "404" in str(exc) else 502
                raise HTTPException(status_code=status, detail=str(exc)) from exc
            scan_text = wiki_demo.extract_wiki_plain_text(raw_html)[:MAX_SCANNER_TEXT_LEN]
            source = f"wiki:{wiki_title}"
        else:
            scan_text = raw_text
            source = "text"

        result = engine.transliterate(scan_text, log_unknown=False)
        layer_counts: Counter[str] = Counter()
        g2p_counts: Counter[str] = Counter()
        g2p_meta: dict[str, dict[str, str]] = {}

        for tok in result.tokens:
            layer = str(tok.get("source_layer") or "")
            layer_counts[layer] += 1
            if layer == "g2p_fallback":
                word = normalize_bengali(str(tok.get("original") or "").strip())
                if not word:
                    continue
                g2p_counts[word] += 1
                if word not in g2p_meta:
                    g2p_meta[word] = {
                        "current_clean": str(tok.get("clean") or ""),
                        "current_vocalized": str(tok.get("vocalized") or ""),
                        "ipa": str(tok.get("ipa") or ""),
                        "context_sentence": _extract_context_snippet(scan_text, word),
                    }

        flagged = db.list_flagged_words()
        items = [
            {
                "bn_word": word,
                "count": count,
                "current_clean": g2p_meta[word]["current_clean"],
                "current_vocalized": g2p_meta[word]["current_vocalized"],
                "ipa": g2p_meta[word]["ipa"],
                "context_sentence": g2p_meta[word]["context_sentence"],
                "flagged": word in flagged,
            }
            for word, count in g2p_counts.most_common(payload.limit)
        ]

        total_tokens = len(result.tokens)
        g2p_total = layer_counts.get("g2p_fallback", 0)
        coverage_pct = (
            round(((total_tokens - g2p_total) / total_tokens) * 100.0, 2)
            if total_tokens > 0
            else 100.0
        )

        return {
            "source": source,
            "total_tokens": total_tokens,
            "layer_counts": dict(layer_counts),
            "coverage_pct": coverage_pct,
            "unique_g2p_count": len(g2p_counts),
            "items": items,
        }

    # ------------------------------------------------------------------
    # Settings & AI Provider Helpers
    # ------------------------------------------------------------------

    @fastapi_app.get("/api/settings", dependencies=[Depends(require_api_user)])
    def api_get_settings() -> dict[str, object]:
        db = get_db()
        return {"settings": db.get_workbench_settings(include_secret=False)}

    @fastapi_app.put("/api/settings")
    def api_update_settings(
        payload: SettingsUpdateRequest,
        user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        updates = payload.model_dump(exclude_none=True)

        if "ai_api_key" in updates:
            raw_key = str(updates["ai_api_key"]).strip()
            if raw_key == "" and not updates.get("clear_api_key"):
                del updates["ai_api_key"]
            elif raw_key != "":
                updates["ai_api_key"] = raw_key

        if "ai_trigger_mode" in updates:
            mode_val = str(updates["ai_trigger_mode"]).strip().lower()
            if mode_val not in VALID_AI_TRIGGER_MODES:
                raise HTTPException(
                    status_code=400,
                    detail="ai_trigger_mode must be 'auto' or 'manual'.",
                )
            updates["ai_trigger_mode"] = mode_val

        if "ai_base_url" in updates:
            try:
                validated_url = ai_nim.validate_ai_base_url(
                    str(updates["ai_base_url"]),
                    allow_localhost=allow_localhost_ai,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            current = db.get_workbench_settings(include_secret=False)
            current_url = str(current.get("ai_base_url") or "")
            url_changed = (
                _normalize_url_for_compare(validated_url)
                != _normalize_url_for_compare(current_url)
            )
            has_new_key = bool(str(updates.get("ai_api_key") or "").strip())
            api_key_source = current.get("api_key_source")
            if url_changed and not has_new_key:
                if api_key_source == "db" and not updates.get("clear_api_key"):
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "Changing ai_base_url while a DB-stored API key is saved requires "
                            "providing a new ai_api_key or setting clear_api_key=true."
                        ),
                    )
                if api_key_source == "env" and not is_default_ai_base_url(validated_url):
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "Changing ai_base_url away from the default NVIDIA NIM endpoint "
                            "while using an env-backed API key requires providing a new ai_api_key."
                        ),
                    )
            updates["ai_base_url"] = validated_url

        updated = db.update_workbench_settings(updates, updated_by=user.email)
        return {"settings": updated}

    def _resolve_ai_credentials(
        settings: dict[str, Any],
        *,
        candidate_base_url: str,
        supplied_key: str,
        action_label: str,
    ) -> tuple[str, str]:
        stored_base_url = str(settings.get("ai_base_url") or "").strip()
        raw_target_url = candidate_base_url or stored_base_url
        try:
            validated_url = ai_nim.validate_ai_base_url(
                raw_target_url,
                allow_localhost=allow_localhost_ai,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        same_as_stored = (
            not candidate_base_url
            or (
                bool(stored_base_url)
                and _normalize_url_for_compare(validated_url)
                == _normalize_url_for_compare(stored_base_url)
            )
        )
        if supplied_key:
            api_key = supplied_key
        elif same_as_stored:
            api_key = str(settings.get("ai_api_key") or "")
        else:
            raise HTTPException(
                status_code=400,
                detail=f"An explicit api_key is required when {action_label} a different AI base URL.",
            )
        return validated_url, api_key

    @fastapi_app.get("/api/ai/models", dependencies=[Depends(require_api_user)])
    def api_ai_models(include_non_chat: bool = Query(default=False)) -> dict[str, object]:
        db = get_db()
        settings = db.get_workbench_settings(include_secret=True)
        try:
            models = ai_nim.fetch_available_models(
                base_url=str(settings.get("ai_base_url") or ""),
                api_key=str(settings.get("ai_api_key") or ""),
                allow_localhost=allow_localhost_ai,
                chat_only=not include_non_chat,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ai_nim.AIProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"models": models}

    @fastapi_app.post("/api/ai/models")
    def api_ai_models_post(
        payload: AIModelsRequest,
        _user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        settings = db.get_workbench_settings(include_secret=True)
        validated_url, api_key = _resolve_ai_credentials(
            settings,
            candidate_base_url=(payload.base_url or "").strip(),
            supplied_key=(payload.api_key or "").strip(),
            action_label="fetching models from",
        )
        try:
            models = ai_nim.fetch_available_models(
                base_url=validated_url,
                api_key=api_key,
                allow_localhost=allow_localhost_ai,
                chat_only=not payload.include_non_chat,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ai_nim.AIProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"models": models}

    @fastapi_app.post("/api/ai/test")
    def api_ai_test(
        payload: AITestRequest,
        _user: CurrentUser = Depends(require_write_user),
    ) -> dict[str, object]:
        db = get_db()
        settings = db.get_workbench_settings(include_secret=True)
        validated_url, api_key = _resolve_ai_credentials(
            settings,
            candidate_base_url=(payload.base_url or "").strip(),
            supplied_key=(payload.api_key or "").strip(),
            action_label="testing",
        )

        model = (payload.model or str(settings.get("ai_model") or "")).strip()
        try:
            models = ai_nim.fetch_available_models(
                base_url=validated_url,
                api_key=api_key,
                allow_localhost=allow_localhost_ai,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ai_nim.AIProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        model_ids = {m.get("id", "") for m in models}
        model_found = bool(model) and model in model_ids
        response_data: dict[str, object] = {
            "ok": True,
            "model": model,
            "model_found": model_found,
            "models_count": len(models),
        }

        if payload.verify_chat and model:
            try:
                reply = ai_nim.probe_chat_model(
                    base_url=validated_url,
                    api_key=api_key,
                    model=model,
                    allow_localhost=allow_localhost_ai,
                )
                response_data["chat_ok"] = True
                response_data["chat_reply"] = reply
            except (ai_nim.AIProviderError, ValueError) as exc:
                response_data["ok"] = False
                response_data["chat_ok"] = False
                response_data["chat_error"] = str(exc) or type(exc).__name__

        return response_data

    # ------------------------------------------------------------------
    # Sync Diff & Export
    # ------------------------------------------------------------------

    @fastapi_app.get("/api/sync/diff", dependencies=[Depends(require_api_user)])
    def api_sync_diff() -> dict[str, object]:
        db = get_db()
        return db.get_seed_diff()

    @fastapi_app.get("/api/sync/export", dependencies=[Depends(require_api_user)])
    def api_sync_export(target: str = Query(...)) -> dict[str, object]:
        db = get_db()
        clean_target = target.strip().lower()
        if clean_target == "lexicon":
            items = [asdict(entry) for entry in db.list_lexicon_entries()]
            return {"target": "lexicon", "items": items, "total": len(items)}
        if clean_target == "custom":
            diff = db.get_seed_diff()
            items = list(diff["lexicon"]["added"]) + list(diff["lexicon"]["modified"])
            deleted = list(diff["lexicon"]["deleted"])
            return {
                "target": "custom",
                "items": items,
                "deleted": deleted,
                "total": len(items),
            }
        if clean_target == "affixes":
            prefixes = [asdict(r) for r in db.get_prefix_rules()]
            suffixes = [asdict(r) for r in db.get_suffix_rules()]
            return {
                "target": "affixes",
                "prefixes": prefixes,
                "suffixes": suffixes,
                "total": len(prefixes) + len(suffixes),
            }
        if clean_target == "golden":
            items = [asdict(item) for item in db.list_golden_tests()]
            return {"target": "golden", "items": items, "total": len(items)}
        raise HTTPException(
            status_code=400,
            detail="Invalid export target. Expected one of: lexicon, custom, affixes, golden.",
        )

    # ------------------------------------------------------------------
    # Live Interactive Bengali Wikipedia Proxy
    # ------------------------------------------------------------------

    @fastapi_app.get("/wiki", response_model=None)
    def wiki_redirect(
        request: Request,
        title: str = Query(default="ঢাকা"),
        mode: Literal["clean", "vocalized"] = Query(default="clean"),
        font: Literal["naskh", "nastaliq"] = Query(default="naskh"),
    ) -> RedirectResponse:
        auth_result = _browser_auth_or_redirect(request)
        if isinstance(auth_result, RedirectResponse):
            return auth_result
        clean_title = title.strip()[:MAX_WIKI_TITLE_LEN] or "ঢাকা"
        encoded = quote(clean_title, safe="")
        qs = urlencode({"mode": mode, "font": font})
        return RedirectResponse(url=f"/wiki/{encoded}?{qs}", status_code=302)

    @fastapi_app.get("/wiki/{title:path}", response_class=HTMLResponse, response_model=None)
    def wiki_proxy(
        request: Request,
        title: str,
        mode: Literal["clean", "vocalized"] = Query(default="clean"),
        font: Literal["naskh", "nastaliq"] = Query(default="naskh"),
        nocache: bool = Query(default=False),
    ):
        auth_result = _browser_auth_or_redirect(request)
        if isinstance(auth_result, RedirectResponse):
            return auth_result
        del nocache  # Always rendered fresh with private, no-store for authenticated workbench.

        engine = get_engine()
        clean_title = title.strip()
        if not clean_title:
            return RedirectResponse(url="/wiki/ঢাকা", status_code=302)
        if len(clean_title) > MAX_WIKI_TITLE_LEN:
            err_html = _build_proxy_error_html(
                title=clean_title[:60] + "...",
                error_msg=f"Article title exceeds maximum length ({MAX_WIKI_TITLE_LEN} chars).",
                mode=mode,
                font=font,
            )
            return HTMLResponse(content=err_html, status_code=400)

        sticky_bar = _build_proxy_header(title=clean_title, mode=mode, font=font)
        try:
            html_doc, _stats = wiki_demo.render_wiki_page_html(
                title=clean_title,
                engine=engine,
                mode=mode,
                font=font,
                link_mode="proxy",
                proxy_prefix="/wiki",
                custom_header_html=sticky_bar,
                user_agent=wiki_demo.DEFAULT_USER_AGENT,
                log_unknown=False,
                interactive=True,
                max_bytes=MAX_WIKI_RESPONSE_BYTES,
                overlay_assets_prefix="",
            )
            if len(html_doc.encode("utf-8")) > MAX_WIKI_RESPONSE_BYTES:
                err_html = _build_proxy_error_html(
                    title=clean_title,
                    error_msg=(
                        "This Wikipedia article is too large to return through the "
                        "serverless proxy (4.5 MB limit). Try a shorter article."
                    ),
                    mode=mode,
                    font=font,
                )
                return HTMLResponse(content=err_html, status_code=413)

            return HTMLResponse(
                content=html_doc,
                status_code=200,
                headers={"Cache-Control": "private, no-store"},
            )
        except wiki_demo.WikiFetchError as exc:
            status = 404 if "404" in str(exc) else 502
            err_html = _build_proxy_error_html(
                title=clean_title,
                error_msg=str(exc),
                mode=mode,
                font=font,
            )
            return HTMLResponse(content=err_html, status_code=status)

    return fastapi_app


app = create_app()
