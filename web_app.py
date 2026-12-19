"""FastAPI web preview app and Bengali Wikipedia RTL proxy for Dobhashi.

Run locally with:
    uvicorn web_app:app --reload
Then open:
    http://127.0.0.1:8000

On Vercel, ``pyproject.toml`` exposes ``web_app:app`` natively on Fluid Compute
and ``public/index.html`` is promoted directly to the Edge CDN.
"""

from __future__ import annotations

import hmac
import os
from contextlib import asynccontextmanager
from dataclasses import asdict
from html import escape as html_escape
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlencode

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from db import DobhashiDB
from engine import DobhashiEngine
from wiki_demo import DEFAULT_USER_AGENT, WikiFetchError, render_wiki_page_html

BASE_DIR = Path(__file__).resolve().parent
PUBLIC_INDEX = BASE_DIR / "public" / "index.html"
LEGACY_STATIC_INDEX = BASE_DIR / "static" / "index.html"
MAX_WIKI_RESPONSE_BYTES = 4_200_000  # Keep margin below Vercel's 4.5 MB body cap
MAX_WIKI_TITLE_LEN = 250


def _resolve_index_path() -> Path:
    if PUBLIC_INDEX.exists():
        return PUBLIC_INDEX
    return LEGACY_STATIC_INDEX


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


def _build_proxy_header(title: str, mode: str, font: str) -> str:
    """Build the compact sticky top bar injected into proxied Wikipedia pages."""
    encoded_title = quote(title.strip(), safe="")
    clean_url = f"/wiki/{encoded_title}?{urlencode({'mode': 'clean', 'font': font})}"
    voc_url = f"/wiki/{encoded_title}?{urlencode({'mode': 'vocalized', 'font': font})}"
    naskh_url = f"/wiki/{encoded_title}?{urlencode({'mode': mode, 'font': 'naskh'})}"
    nastaliq_url = f"/wiki/{encoded_title}?{urlencode({'mode': mode, 'font': 'nastaliq'})}"
    safe_title = html_escape(title)

    clean_cls = "active" if mode == "clean" else ""
    voc_cls = "active" if mode == "vocalized" else ""
    naskh_cls = "active" if font == "naskh" else ""
    nastaliq_cls = "active" if font == "nastaliq" else ""

    return f"""  <header class="dobhashi-banner">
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
) -> FastAPI:
    """Create a configured FastAPI application bound to SQLite or PostgreSQL."""
    effective_admin_token = (
        admin_token.strip()
        if admin_token is not None
        else os.environ.get("DOBHASHI_ADMIN_TOKEN", "").strip()
    )
    effective_read_only = (
        bool(read_only)
        if read_only is not None
        else os.environ.get("DOBHASHI_READ_ONLY", "").strip().lower()
        in ("1", "true", "yes")
    )

    state: dict[str, object] = {}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        db = DobhashiDB(
            db_path=db_path,
            database_url=database_url,
            check_same_thread=False,
        )
        engine = DobhashiEngine(db=db)
        state["db"] = db
        state["engine"] = engine
        try:
            yield
        finally:
            engine.close()
            db.close()

    def get_db() -> DobhashiDB:
        if "db" not in state:
            db = DobhashiDB(
                db_path=db_path,
                database_url=database_url,
                check_same_thread=False,
            )
            state["db"] = db
            state["engine"] = DobhashiEngine(db=db)
        return state["db"]  # type: ignore[return-value]

    def get_engine() -> DobhashiEngine:
        get_db()
        return state["engine"]  # type: ignore[return-value]

    def require_write_access(
        x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    ) -> None:
        if effective_read_only:
            raise HTTPException(
                status_code=403,
                detail="Lexicon editing is disabled in read-only mode.",
            )
        if effective_admin_token:
            provided = (x_admin_token or "").strip()
            if not hmac.compare_digest(provided, effective_admin_token):
                raise HTTPException(
                    status_code=401,
                    detail="Valid X-Admin-Token header required.",
                )

    fastapi_app = FastAPI(
        title="Dobhashi Transliteration Studio",
        description="Pronunciation-preserving Bengali-to-Perso-Arabic transliteration preview & Wikipedia RTL proxy.",
        lifespan=lifespan,
    )

    @fastapi_app.get("/", response_class=FileResponse)
    def serve_index() -> FileResponse:
        index_path = _resolve_index_path()
        if not index_path.exists():
            raise HTTPException(status_code=500, detail="index.html not found.")
        return FileResponse(index_path, media_type="text/html; charset=utf-8")

    @fastapi_app.get("/api/health")
    def api_health() -> dict[str, object]:
        db = get_db()
        return {
            "status": "ok",
            "storage": db.storage_backend,
            "lexicon_count": db.count_lexicon(),
            "writes_enabled": not effective_read_only,
            "requires_admin_token": bool(effective_admin_token),
        }

    @fastapi_app.post("/api/translate")
    def api_translate(payload: TranslateRequest) -> dict[str, object]:
        engine = get_engine()
        result = engine.transliterate(
            payload.text,
            log_unknown=not effective_read_only,
        )
        return {
            "clean": result.clean,
            "vocalized": result.vocalized,
            "tokens": result.tokens,
        }

    @fastapi_app.get("/api/exceptions")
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

    @fastapi_app.post("/api/exceptions", dependencies=[Depends(require_write_access)])
    def api_upsert_exception(payload: ExceptionUpsertRequest) -> dict[str, object]:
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
        )
        engine.refresh_cache()
        return {"entry": asdict(entry)}

    @fastapi_app.post("/api/exceptions/import", dependencies=[Depends(require_write_access)])
    def api_bulk_import_exceptions(payload: BulkImportRequest) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        imported = db.bulk_upsert_lexicon_entries(
            [item.model_dump() for item in payload.entries]
        )
        engine.refresh_cache()
        return {"imported": imported, "total": db.count_lexicon()}

    @fastapi_app.delete(
        "/api/exceptions/{bn_word:path}",
        dependencies=[Depends(require_write_access)],
    )
    def api_delete_exception(bn_word: str) -> dict[str, object]:
        db = get_db()
        engine = get_engine()
        deleted = db.delete_lexicon_entry(bn_word)
        if not deleted:
            raise HTTPException(
                status_code=404,
                detail=f"Lexicon entry '{bn_word}' not found.",
            )
        engine.refresh_cache()
        return {"deleted": True, "bn_word": bn_word}

    @fastapi_app.get("/api/review-queue")
    def api_review_queue(
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, object]:
        db = get_db()
        items = db.get_review_queue(limit=limit)
        return {
            "items": [asdict(item) for item in items],
            "total": db.count_review_queue(),
        }

    @fastapi_app.get("/wiki")
    def wiki_redirect(
        title: str = Query(default="ঢাকা"),
        mode: Literal["clean", "vocalized"] = Query(default="clean"),
        font: Literal["naskh", "nastaliq"] = Query(default="naskh"),
    ) -> RedirectResponse:
        clean_title = title.strip()[:MAX_WIKI_TITLE_LEN] or "ঢাকা"
        encoded = quote(clean_title, safe="")
        qs = urlencode({"mode": mode, "font": font})
        return RedirectResponse(url=f"/wiki/{encoded}?{qs}", status_code=302)

    @fastapi_app.get("/wiki/{title:path}", response_class=HTMLResponse)
    def wiki_proxy(
        title: str,
        mode: Literal["clean", "vocalized"] = Query(default="clean"),
        font: Literal["naskh", "nastaliq"] = Query(default="naskh"),
        nocache: bool = Query(default=False),
    ) -> HTMLResponse:
        engine = get_engine()
        clean_title = title.strip()
        if not clean_title:
            return RedirectResponse(url="/wiki/ঢাকা", status_code=302)  # type: ignore[return-value]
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
            html_doc, _stats = render_wiki_page_html(
                title=clean_title,
                engine=engine,
                mode=mode,
                font=font,
                link_mode="proxy",
                proxy_prefix="/wiki",
                custom_header_html=sticky_bar,
                user_agent=DEFAULT_USER_AGENT,
                log_unknown=False,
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

            cache_header = (
                "no-store"
                if nocache
                else "public, s-maxage=3600, stale-while-revalidate=86400"
            )
            return HTMLResponse(
                content=html_doc,
                status_code=200,
                headers={"Cache-Control": cache_header},
            )
        except WikiFetchError as exc:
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
