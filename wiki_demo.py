"""Bengali Wikipedia RTL HTML preview generator for Dobhashi transliteration.

Fetches a Bengali Wikipedia article via the Wikimedia REST API:
    https://bn.wikipedia.org/api/rest_v1/page/html/{title}

Transliterates only Bengali DOM text nodes (skipping <script>, <style>, <code>,
<math>, <pre>, <noscript>, and non-Bengali elements such as lang="en"), wraps
non-Perso-Arabic tokens in <bdi dir="ltr">, rewrites internal Wikipedia links,
and exports a standalone RTL HTML document styled with Google Fonts
(Noto Naskh Arabic & Noto Nastaliq Urdu).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from html import escape as html_escape
from pathlib import Path
from urllib.parse import quote, unquote, urlencode

import requests
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from db import DEFAULT_DB_PATH
from engine import DobhashiEngine

WIKI_REST_BASE = "https://bn.wikipedia.org/api/rest_v1/page/html/"
WIKI_WEB_BASE = "https://bn.wikipedia.org/wiki/"
DEFAULT_USER_AGENT = os.environ.get(
    "DOBHASHI_WIKI_USER_AGENT",
    "DobhashiDemo/1.0 (https://github.com/develeven-hq/dobhashi; dobhashi@users.noreply.github.com)",
)

SKIP_TAGS = frozenset(
    {
        "script",
        "style",
        "code",
        "math",
        "pre",
        "noscript",
        "svg",
        "kbd",
        "samp",
        "var",
        "textarea",
    }
)

BENGALI_CHAR_RE = re.compile(r"[\u0980-\u09ff\u0964\u0965]")

LAYER_SHORT_CODES: dict[str, str] = {
    "phrase": "p",
    "lexicon": "l",
    "stem+suffix": "s",
    "affix+root": "a",
    "g2p_fallback": "g",
}

FALLBACK_SIZE_NOTICE = (
    "Interactive Flag & Gloss spans were omitted because this article exceeds "
    "the response size limit."
)


@dataclass
class WikiConversionStats:
    title_bn: str
    title_pa: str
    output_path: Path
    nodes_converted: int
    layer_counts: dict[str, int]
    interactive: bool = False
    interactive_fallback: bool = False


class WikiFetchError(RuntimeError):
    """Raised when fetching a Wikipedia page fails due to network or HTTP error."""


def fetch_bengali_wikipedia_html(
    title: str,
    user_agent: str = DEFAULT_USER_AGENT,
    timeout: float = 20.0,
) -> str:
    """Fetch raw HTML for a Bengali Wikipedia article via the Wikimedia REST API."""
    encoded_title = quote(title.strip().replace(" ", "_"), safe="")
    url = f"{WIKI_REST_BASE}{encoded_title}"
    headers = {
        "User-Agent": user_agent,
        "Api-User-Agent": user_agent,
        "Accept": "text/html; charset=utf-8",
    }
    try:
        response = requests.get(url, headers=headers, timeout=timeout)
    except requests.exceptions.Timeout as exc:
        raise WikiFetchError(
            f"Timed out after {timeout:.0f}s while fetching '{title}' from bn.wikipedia.org."
        ) from exc
    except requests.exceptions.ConnectionError as exc:
        raise WikiFetchError(
            f"Network connection error while fetching '{title}'. Check internet connectivity."
        ) from exc
    except requests.exceptions.RequestException as exc:
        raise WikiFetchError(f"Request failed for '{title}': {exc}") from exc

    if response.status_code == 404:
        raise WikiFetchError(
            f"Bengali Wikipedia article '{title}' was not found (HTTP 404)."
        )
    if response.status_code in (403, 429):
        raise WikiFetchError(
            f"Wikimedia API returned HTTP {response.status_code} for '{title}'. "
            "Try passing a descriptive --user-agent per Wikimedia API policy."
        )
    if not response.ok:
        raise WikiFetchError(
            f"Wikimedia API returned HTTP {response.status_code} for '{title}'."
        )
    response.encoding = "utf-8"
    return response.text


def _should_skip_node(node: NavigableString) -> bool:
    """Return True if a text node lives inside an excluded tag or non-Bengali lang."""
    if type(node) is not NavigableString:
        # Skip Comment, Declaration, ProcessingInstruction, Doctype, Stylesheet, Script
        return True
    if not BENGALI_CHAR_RE.search(str(node)):
        return True

    parent = node.parent
    while isinstance(parent, Tag):
        if parent.name in SKIP_TAGS:
            return True
        lang = parent.get("lang") or parent.get("xml:lang")
        if isinstance(lang, str):
            norm_lang = lang.strip().lower()
            # Explicitly skip lang="en" (and any non-Bengali language subtree)
            if norm_lang and not norm_lang.startswith("bn"):
                return True
        parent = parent.parent
    return False


# Non-article namespaces that should open on bn.wikipedia.org instead of the local proxy
NON_ARTICLE_PREFIXES = (
    "File:",
    "Image:",
    "Special:",
    "Help:",
    "Category:",
    "Template:",
    "Portal:",
    "Wikipedia:",
    "চিত্র:",
    "ফাইল:",
    "বিশেষ:",
    "সাহায্য:",
    "বিষয়শ্রেণী:",
    "টেমপ্লেট:",
    "উইকিপিডিয়া:",
)


def _rewrite_links_and_assets(
    soup: BeautifulSoup,
    link_mode: str = "external",
    proxy_prefix: str = "/wiki",
    mode: str = "clean",
    font: str = "naskh",
) -> None:
    """Rewrite relative Wikimedia REST links and protocol-relative asset URLs.

    When ``link_mode == 'proxy'``, internal Bengali Wikipedia article links are
    rewritten to ``{proxy_prefix}/{title}?mode=...&font=...`` so browsing stays
    inside the local web preview server.
    """
    query_str = urlencode({"mode": mode, "font": font})

    for tag in soup.find_all(["a", "area"]):
        href = tag.get("href")
        if not isinstance(href, str) or not href:
            continue
        if href.startswith("#"):
            continue

        raw_article: str | None = None
        if href.startswith("./"):
            raw_article = href[2:]
        elif href.startswith("/wiki/"):
            raw_article = href[len("/wiki/"):]
        elif href.startswith("//"):
            tag["href"] = "https:" + href
            tag["target"] = "_blank"
            tag["rel"] = "noopener noreferrer"
            continue

        if raw_article is not None:
            path_part, _, frag_part = raw_article.partition("#")
            decoded_title = unquote(path_part)
            is_non_article = any(
                decoded_title.startswith(prefix) for prefix in NON_ARTICLE_PREFIXES
            )
            if link_mode == "proxy" and decoded_title and not is_non_article:
                encoded = quote(decoded_title, safe="")
                frag = f"#{frag_part}" if frag_part else ""
                tag["href"] = f"{proxy_prefix.rstrip('/')}/{encoded}?{query_str}{frag}"
                tag.attrs.pop("target", None)
                tag.attrs.pop("rel", None)
            else:
                frag = f"#{frag_part}" if frag_part else ""
                tag["href"] = WIKI_WEB_BASE + quote(decoded_title, safe=":/_") + frag
                tag["target"] = "_blank"
                tag["rel"] = "noopener noreferrer"

    for tag in soup.find_all(["img", "source", "link"]):
        for attr in ("src", "href"):
            val = tag.get(attr)
            if isinstance(val, str) and val.startswith("//"):
                tag[attr] = "https:" + val
        srcset = tag.get("srcset")
        if isinstance(srcset, str) and "//" in srcset:
            tag["srcset"] = re.sub(r"(^|,\s*)//", r"\1https://", srcset)


def _needs_ltr_bdi(seg: dict[str, str]) -> bool:
    """Return True if a converted segment should be wrapped in <bdi dir='ltr'>."""
    if seg["source_layer"] == "protected":
        return True
    return False


def extract_wiki_plain_text(raw_html: str) -> str:
    """Extract clean Bengali plain text from Wikipedia HTML, skipping excluded tags and non-Bengali nodes."""
    soup = BeautifulSoup(raw_html, "html.parser")
    body = soup.body if soup.body is not None else soup
    chunks = [
        str(node).strip()
        for node in body.descendants
        if isinstance(node, NavigableString)
        and not isinstance(node, Comment)
        and not _should_skip_node(node)
    ]
    non_empty = [c for c in chunks if c]
    return re.sub(r"\s+", " ", " ".join(non_empty)).strip()


def _build_standalone_html(
    *,
    title: str,
    title_pa: str,
    mode: str,
    font: str,
    nodes_converted: int,
    layer_counts: Counter[str],
    body_inner: str,
    custom_header_html: str | None = None,
    interactive: bool = False,
    overlay_assets_prefix: str = "",
    fallback_notice: str | None = None,
) -> str:
    """Assemble the standalone RTL HTML document around an already-converted body."""
    total_tokens = sum(layer_counts.values())
    lex_hits = layer_counts["lexicon"] + layer_counts["phrase"]
    suffix_hits = layer_counts["stem+suffix"]
    g2p_hits = layer_counts["g2p_fallback"]
    source_url = WIKI_WEB_BASE + quote(title.strip().replace(" ", "_"), safe="")
    body_class = "nastaliq" if font == "nastaliq" else ""
    safe_title = html_escape(title)
    safe_title_pa = html_escape(title_pa)

    body_attrs = f'class="{body_class}"'
    overlay_css_link = ""
    overlay_js_script = ""
    if interactive:
        body_attrs += f' data-wiki-title="{safe_title}"'
        asset_prefix = overlay_assets_prefix.rstrip("/")
        css_href = html_escape(f"{asset_prefix}/wiki-overlay.css", quote=True)
        js_src = html_escape(f"{asset_prefix}/wiki-overlay.js", quote=True)
        overlay_css_link = f'\n  <link rel="stylesheet" href="{css_href}">'
        overlay_js_script = f'\n  <script src="{js_src}" defer></script>'

    fallback_notice_html = ""
    if fallback_notice:
        safe_notice = html_escape(fallback_notice)
        fallback_notice_html = (
            f'\n    <div class="dobhashi-fallback-notice" role="status">{safe_notice}</div>'
        )

    header_block = (
        custom_header_html
        if custom_header_html is not None
        else f"""  <header class="dobhashi-banner">
    <div class="dobhashi-banner-inner">
      <div>
        <strong>Dobhashi RTL Preview</strong> — Original: <bdi dir="ltr">{safe_title}</bdi>
        (<a href="{source_url}" target="_blank" rel="noopener noreferrer">bn.wikipedia.org</a>)
        <div class="dobhashi-meta">
          Mode: <strong>{mode}</strong> · Nodes: {nodes_converted} · Tokens: {total_tokens}
          (Lexicon/Phrase: {lex_hits}, Stem+Suffix: {suffix_hits}, G2P Fallback: {g2p_hits})
        </div>
      </div>
      <button class="font-toggle" type="button" onclick="document.body.classList.toggle('nastaliq')">
        Toggle Naskh / Nastaliq
      </button>
    </div>
  </header>"""
    )

    return f"""<!DOCTYPE html>
<html lang="bn-Arab" dir="rtl">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{safe_title_pa} — Dobhashi Preview</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;500;600;700&family=Noto+Naskh+Arabic:wght@400;600;700&family=Noto+Nastaliq+Urdu:wght@400;600;700&family=Noto+Sans+Bengali:wght@400;600&display=swap" rel="stylesheet">
  <style>
    :root {{
      --bg: #f6f4ef;
      --surface: #ffffff;
      --ink: #171614;
      --muted: #5a5650;
      --border: #d6d2c9;
      --border-strong: #1c1917;
      --accent: #0f4c3a;
      --font-body: "Noto Naskh Arabic", "Noto Nastaliq Urdu", serif;
    }}
    body.nastaliq {{
      --font-body: "Noto Nastaliq Urdu", "Noto Naskh Arabic", serif;
      line-height: 2.55;
    }}
    body.nastaliq p,
    body.nastaliq li,
    body.nastaliq td,
    body.nastaliq th {{
      line-height: 2.55;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 0;
      background: var(--bg);
      color: var(--ink);
      font-family: var(--font-body);
      font-size: 19px;
      line-height: 1.9;
      direction: rtl;
      text-align: right;
    }}
    .dobhashi-banner {{
      position: sticky;
      top: 0;
      z-index: 100;
      background: #171614;
      color: #f6f4ef;
      padding: 0.7rem 1.25rem;
      border-bottom: 2px solid #0f4c3a;
      font-family: "IBM Plex Sans", system-ui, -apple-system, sans-serif;
      direction: ltr;
      text-align: left;
    }}
    .dobhashi-banner-inner {{
      max-width: 1040px;
      margin: 0 auto;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 0.65rem;
    }}
    .dobhashi-meta {{
      font-size: 0.82rem;
      color: #c8c3b8;
    }}
    .dobhashi-banner a {{
      color: #e9d8a6;
    }}
    .proxy-bar-group {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.5rem;
    }}
    .proxy-home-link {{
      display: inline-flex;
      align-items: center;
      padding: 0.35rem 0.65rem;
      background: #ffffff;
      color: #171614 !important;
      border: 1px solid #ffffff;
      font-weight: 600;
      font-size: 0.84rem;
      text-decoration: none;
    }}
    .proxy-home-link:hover {{
      background: #e9e5dc;
      text-decoration: none;
    }}
    .proxy-search-form {{
      display: inline-flex;
      align-items: stretch;
      border: 1px solid #5a5650;
      background: #24221f;
    }}
    .proxy-search-form input {{
      border: none;
      background: transparent;
      color: #ffffff;
      padding: 0.35rem 0.6rem;
      font-family: "Noto Sans Bengali", "IBM Plex Sans", sans-serif;
      font-size: 0.86rem;
      width: 170px;
      outline: none;
    }}
    .proxy-search-form button {{
      border: none;
      border-left: 1px solid #5a5650;
      background: #0f4c3a;
      color: #ffffff;
      padding: 0.35rem 0.65rem;
      font-size: 0.82rem;
      font-weight: 600;
      cursor: pointer;
    }}
    .proxy-seg {{
      display: inline-flex;
      border: 1px solid #5a5650;
    }}
    .proxy-seg a {{
      padding: 0.32rem 0.6rem;
      font-size: 0.8rem;
      font-weight: 600;
      text-decoration: none;
      color: #d6d2c9 !important;
      background: #24221f;
      border-right: 1px solid #5a5650;
    }}
    .proxy-seg a:last-child {{ border-right: none; }}
    .proxy-seg a.active {{
      background: #0f4c3a;
      color: #ffffff !important;
    }}
    .font-toggle {{
      background: #0f4c3a;
      color: #ffffff;
      border: 1px solid #1f7a5e;
      padding: 0.4rem 0.75rem;
      font-weight: 600;
      cursor: pointer;
    }}
    main.dobhashi-article {{
      max-width: 1040px;
      margin: 1.5rem auto 3rem;
      padding: 2rem 2.25rem;
      background: var(--surface);
      border: 1px solid var(--border-strong);
    }}
    .dobhashi-title {{
      font-family: var(--font-body);
      font-size: 2.15rem;
      line-height: 2.3;
      margin: 0 0 0.75rem;
      color: #0f4c3a;
      border-bottom: 2px solid var(--border-strong);
      padding-bottom: 0.5rem;
    }}
    .dobhashi-article-stats {{
      direction: ltr;
      text-align: left;
      font-family: "IBM Plex Mono", monospace;
      font-size: 0.78rem;
      color: var(--muted);
      margin-bottom: 1.25rem;
      padding: 0.45rem 0.7rem;
      background: #f6f4ef;
      border: 1px solid var(--border);
    }}
    .dobhashi-fallback-notice {{
      direction: ltr;
      text-align: left;
      font-family: "IBM Plex Sans", system-ui, -apple-system, sans-serif;
      font-size: 0.82rem;
      color: #78350f;
      background: #fef3c7;
      border: 1px solid #d97706;
      padding: 0.45rem 0.7rem;
      margin-bottom: 1rem;
    }}
    a {{ color: var(--accent); text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    bdi[dir="ltr"] {{
      unicode-bidi: isolate;
      font-family: "IBM Plex Sans", system-ui, -apple-system, sans-serif;
      font-size: 0.85em;
      padding: 0 0.12em;
    }}
    table.infobox, table.wikitable {{
      border-collapse: collapse;
      border: 1px solid var(--border);
      background: #fcfbf8;
      margin: 1rem 0;
      font-size: 0.88em;
      max-width: 100%;
    }}
    table.infobox {{
      float: left;
      margin-right: 1.25rem;
      width: 300px;
    }}
    table.infobox th, table.infobox td,
    table.wikitable th, table.wikitable td {{
      border: 1px solid var(--border);
      padding: 0.35rem 0.55rem;
      vertical-align: top;
    }}
    figure, .thumb {{
      margin: 1rem 0;
      padding: 0.5rem;
      border: 1px solid var(--border);
      background: #faf8f3;
      max-width: 100%;
    }}
    img {{ max-width: 100%; height: auto; }}
    code, pre {{
      direction: ltr;
      unicode-bidi: isolate;
      font-family: "IBM Plex Mono", ui-monospace, SFMono-Regular, monospace;
      font-size: 0.85em;
    }}
    @media (max-width: 720px) {{
      main.dobhashi-article {{ padding: 1.1rem; margin: 0.75rem; }}
      table.infobox {{ float: none; width: 100%; margin-right: 0; }}
    }}
  </style>{overlay_css_link}
</head>
<body {body_attrs}>
{header_block}
  <main class="dobhashi-article">
    <h1 class="dobhashi-title">{safe_title_pa}</h1>
    <div class="dobhashi-article-stats">
      Original: <span style="font-family:'Noto Sans Bengali',sans-serif">{safe_title}</span>
      · Mode: {mode} · Font: {font} · Nodes: {nodes_converted} · Tokens: {total_tokens}
      (Lexicon/Phrase: {lex_hits}, Stem+Suffix: {suffix_hits}, G2P: {g2p_hits})
      · <a href="{source_url}" target="_blank" rel="noopener noreferrer">Source on bn.wikipedia.org</a>
    </div>{fallback_notice_html}
    {body_inner}
  </main>{overlay_js_script}
</body>
</html>
"""
def convert_wiki_html(
    raw_html: str,
    title: str,
    engine: DobhashiEngine,
    mode: str = "clean",
    font: str = "naskh",
    link_mode: str = "external",
    proxy_prefix: str = "/wiki",
    custom_header_html: str | None = None,
    log_unknown: bool = True,
    interactive: bool = False,
    max_bytes: int | None = None,
    overlay_assets_prefix: str = "",
) -> tuple[str, WikiConversionStats]:
    """Convert raw Bengali Wikipedia HTML into a standalone RTL Dobhashi HTML page.

    When ``interactive=True``, transliterated words and phrases are wrapped in
    compact ``<w data-b="..." data-l="...">`` spans (with ``data-i`` for G2P
    fallback tokens) and overlay assets are injected. If ``max_bytes`` is set
    and the interactive UTF-8 payload exceeds ``max_bytes``, unwraps the
    already-converted ``<w>`` tags in place (without re-parsing or
    re-transliterating), strips overlay assets and ``data-wiki-title``, and
    includes the fallback notice banner if it fits within ``max_bytes``.
    """
    if mode not in ("clean", "vocalized"):
        raise ValueError("mode must be 'clean' or 'vocalized'")
    if font not in ("naskh", "nastaliq"):
        raise ValueError("font must be 'naskh' or 'nastaliq'")

    soup = BeautifulSoup(raw_html, "html.parser")

    # Remove <base> tags so local file anchors & rewritten links behave predictably
    for base_tag in soup.find_all("base"):
        base_tag.decompose()

    # Remove script elements from the static preview export
    for script_tag in soup.find_all("script"):
        script_tag.decompose()

    _rewrite_links_and_assets(
        soup,
        link_mode=link_mode,
        proxy_prefix=proxy_prefix,
        mode=mode,
        font=font,
    )

    body = soup.body if soup.body is not None else soup
    # Snapshot candidate text nodes before mutating the DOM
    text_nodes = [
        node
        for node in list(body.descendants)
        if isinstance(node, NavigableString)
        and not isinstance(node, Comment)
        and not _should_skip_node(node)
    ]

    layer_counts: Counter[str] = Counter()
    nodes_converted = 0
    created_w_tags: list[Tag] = []

    with engine.batch_mode():
        for node in text_nodes:
            original_text = str(node)
            result = engine.transliterate(
                original_text,
                log_unknown=log_unknown,
                sample_sentence=original_text.strip()[:220],
            )
            for tok in result.tokens:
                layer_counts[tok["source_layer"]] += 1

            # Build replacement fragment, wrapping protected non-Perso-Arabic tokens in <bdi dir="ltr">
            # and optionally wrapping transliterated Bengali words/phrases in compact <w> spans.
            replacement_nodes: list[NavigableString | Tag] = []
            text_buffer: list[str] = []

            for seg in result.segments:
                rendered = seg[mode]
                layer = seg["source_layer"]
                short_code = LAYER_SHORT_CODES.get(layer) if interactive else None
                if _needs_ltr_bdi(seg):
                    if text_buffer:
                        replacement_nodes.append(NavigableString("".join(text_buffer)))
                        text_buffer.clear()
                    bdi = soup.new_tag("bdi", attrs={"dir": "ltr"})
                    bdi.string = rendered
                    replacement_nodes.append(bdi)
                elif short_code is not None:
                    if text_buffer:
                        replacement_nodes.append(NavigableString("".join(text_buffer)))
                        text_buffer.clear()
                    w_attrs: dict[str, str] = {
                        "data-b": seg["original"],
                        "data-l": short_code,
                    }
                    if layer == "g2p_fallback" and seg.get("ipa"):
                        w_attrs["data-i"] = seg["ipa"]
                    w_tag = soup.new_tag("w", attrs=w_attrs)
                    w_tag.string = rendered
                    created_w_tags.append(w_tag)
                    replacement_nodes.append(w_tag)
                else:
                    text_buffer.append(rendered)

            if text_buffer:
                replacement_nodes.append(NavigableString("".join(text_buffer)))

            if replacement_nodes:
                first = replacement_nodes[0]
                node.replace_with(first)
                cursor = first
                for nxt in replacement_nodes[1:]:
                    cursor.insert_after(nxt)
                    cursor = nxt
                nodes_converted += 1

        title_res = engine.transliterate(title, log_unknown=log_unknown, sample_sentence=title)
        title_pa = title_res.clean if mode == "clean" else title_res.vocalized

    body_inner = body.decode_contents() if isinstance(body, Tag) else str(body)
    html_out = _build_standalone_html(
        title=title,
        title_pa=title_pa,
        mode=mode,
        font=font,
        nodes_converted=nodes_converted,
        layer_counts=layer_counts,
        body_inner=body_inner,
        custom_header_html=custom_header_html,
        interactive=interactive,
        overlay_assets_prefix=overlay_assets_prefix,
    )

    effective_interactive = interactive
    interactive_fallback = False

    if (
        interactive
        and max_bytes is not None
        and len(html_out.encode("utf-8")) > max_bytes
    ):
        for w_tag in created_w_tags:
            w_tag.unwrap()
        plain_body_inner = body.decode_contents() if isinstance(body, Tag) else str(body)
        plain_with_notice = _build_standalone_html(
            title=title,
            title_pa=title_pa,
            mode=mode,
            font=font,
            nodes_converted=nodes_converted,
            layer_counts=layer_counts,
            body_inner=plain_body_inner,
            custom_header_html=custom_header_html,
            interactive=False,
            overlay_assets_prefix=overlay_assets_prefix,
            fallback_notice=FALLBACK_SIZE_NOTICE,
        )
        if len(plain_with_notice.encode("utf-8")) <= max_bytes:
            html_out = plain_with_notice
        else:
            html_out = _build_standalone_html(
                title=title,
                title_pa=title_pa,
                mode=mode,
                font=font,
                nodes_converted=nodes_converted,
                layer_counts=layer_counts,
                body_inner=plain_body_inner,
                custom_header_html=custom_header_html,
                interactive=False,
                overlay_assets_prefix=overlay_assets_prefix,
                fallback_notice=None,
            )
        effective_interactive = False
        interactive_fallback = True

    stats = WikiConversionStats(
        title_bn=title,
        title_pa=title_pa,
        output_path=Path(""),
        nodes_converted=nodes_converted,
        layer_counts=dict(layer_counts),
        interactive=effective_interactive,
        interactive_fallback=interactive_fallback,
    )
    return html_out, stats


def render_wiki_page_html(
    title: str,
    engine: DobhashiEngine,
    mode: str = "clean",
    font: str = "naskh",
    link_mode: str = "proxy",
    proxy_prefix: str = "/wiki",
    custom_header_html: str | None = None,
    user_agent: str = DEFAULT_USER_AGENT,
    log_unknown: bool = False,
    interactive: bool = False,
    max_bytes: int | None = None,
    overlay_assets_prefix: str = "",
) -> tuple[str, WikiConversionStats]:
    """Fetch a Bengali Wikipedia page and return its converted RTL HTML string."""
    raw_html = fetch_bengali_wikipedia_html(title=title, user_agent=user_agent)
    return convert_wiki_html(
        raw_html=raw_html,
        title=title,
        engine=engine,
        mode=mode,
        font=font,
        link_mode=link_mode,
        proxy_prefix=proxy_prefix,
        custom_header_html=custom_header_html,
        log_unknown=log_unknown,
        interactive=interactive,
        max_bytes=max_bytes,
        overlay_assets_prefix=overlay_assets_prefix,
    )


def generate_wiki_preview(
    title: str = "ঢাকা",
    output_path: str | Path = "output_wiki.html",
    mode: str = "clean",
    user_agent: str = DEFAULT_USER_AGENT,
    db_path: str | Path = DEFAULT_DB_PATH,
    engine: DobhashiEngine | None = None,
) -> WikiConversionStats:
    """Fetch a Bengali Wikipedia page, convert it to RTL Dobhashi HTML, and save it."""
    raw_html = fetch_bengali_wikipedia_html(title=title, user_agent=user_agent)

    if engine is not None:
        html_out, stats = convert_wiki_html(
            raw_html=raw_html,
            title=title,
            engine=engine,
            mode=mode,
        )
    else:
        with DobhashiEngine(db_path=db_path) as local_engine:
            html_out, stats = convert_wiki_html(
                raw_html=raw_html,
                title=title,
                engine=local_engine,
                mode=mode,
            )

    out = Path(output_path).resolve()
    out.write_text(html_out, encoding="utf-8")
    stats.output_path = out
    return stats


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch a Bengali Wikipedia article and render an RTL Dobhashi HTML preview."
    )
    parser.add_argument(
        "--title",
        default="ঢাকা",
        help="Bengali Wikipedia article title (default: ঢাকা).",
    )
    parser.add_argument(
        "--output",
        default="output_wiki.html",
        help="Output HTML file path (default: output_wiki.html).",
    )
    parser.add_argument(
        "--mode",
        choices=("clean", "vocalized"),
        default="clean",
        help="Perso-Arabic rendering mode (default: clean).",
    )
    parser.add_argument(
        "--user-agent",
        default=DEFAULT_USER_AGENT,
        help="Custom User-Agent header per Wikimedia API policy.",
    )
    parser.add_argument(
        "--db",
        default=DEFAULT_DB_PATH,
        help=f"SQLite lexicon DB path (default: {DEFAULT_DB_PATH}).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    try:
        stats = generate_wiki_preview(
            title=args.title,
            output_path=args.output,
            mode=args.mode,
            user_agent=args.user_agent,
            db_path=args.db,
        )
    except WikiFetchError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Saved RTL Dobhashi preview: {stats.output_path}")
    print(f"Title: {stats.title_bn} -> {stats.title_pa}")
    print(f"DOM text nodes converted: {stats.nodes_converted}")
    print(f"Token breakdown: {stats.layer_counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
