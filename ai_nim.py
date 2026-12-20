"""NVIDIA NIM / OpenAI-compatible AI client for the Dobhashi workbench.

Provides:
- SSRF-hardened base URL validation (``validate_ai_base_url``)
- Model discovery with Nemotron pinning (``fetch_available_models``)
- Deterministic few-shot lexicon selection (``select_few_shot_examples``)
- Nemotron ``<think>``-safe JSON parsing (``parse_nim_json_response``)
- Transliteration suggestion requests (``suggest_transliteration``)
"""

from __future__ import annotations

import ipaddress
import json
import math
import re
import socket
import time
from typing import Any
from urllib.parse import urlparse

import requests

from db import (
    CorrectionNote,
    LexiconEntry,
    PrefixRule,
    SuffixRule,
    is_default_ai_base_url,
)
from g2p import canonicalize_bn_variants, normalize_bengali

_MAX_TIMEOUT_SECONDS = 45.0
_RETRY_BACKOFF_SECONDS = 0.8
_MIN_RETRY_REMAINING_SECONDS = 0.1
_EXPLICIT_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_NON_CHAT_MODEL_RE = re.compile(
    r"(?:^|[/\-_])("
    r"embed(?:ding|qa)?|nvclip|rerank(?:er)?|safety[-_]?guard|nemoguard|"
    r"video[-_]?detector|gliner\d*|pii|calibration|decider|decision|"
    r"whisper|tts|asr|flux|sdxl|stable[-_]?diffusion"
    r")(?:$|[/\-_0-9])",
    re.IGNORECASE,
)
_VALID_SAVE_MODES = frozenset({"root", "word"})
_REQUIRED_KEYS = ("pa_clean", "save_mode", "origin", "category", "confidence")
_OPTIONAL_STR_KEYS = (
    "pa_vocalized",
    "ipa",
    "root_bn",
    "root_pa_clean",
    "root_pa_vocalized",
    "reasoning",
)
_ETYMOLOGY_ARABIC_CHARS = frozenset("قخغفزذضظعحصثط")
_DIACRITIC_CHARS = frozenset("\u064e\u064f\u0650\u0651\u0652")
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_UNCLOSED_THINK_RE = re.compile(r"<think>", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


class AIProviderError(RuntimeError):
    """Raised when an outbound AI provider call or response parsing fails."""


def _is_unsafe_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if not ip.is_global:
        return True
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None and not mapped.is_global:
        return True
    return False


def _validate_resolved_ip(
    raw_ip: str,
    *,
    allow_localhost: bool,
    is_explicit_loopback: bool,
    host_label: str,
) -> None:
    try:
        ip = ipaddress.ip_address(raw_ip)
    except ValueError as exc:
        raise ValueError(f"Invalid IP address resolved for host '{host_label}'.") from exc

    if allow_localhost and is_explicit_loopback and ip.is_loopback:
        return

    if _is_unsafe_ip(ip):
        raise ValueError(f"Blocked disallowed AI base URL target IP for host '{host_label}'.")


def validate_ai_base_url(url: str, *, allow_localhost: bool = False) -> str:
    """Validate and normalize an OpenAI-compatible AI base URL with SSRF protection.

    Enforces HTTPS (unless ``allow_localhost=True`` and the host is an explicit
    loopback literal/name), forbids embedded userinfo/query/fragment components,
    and rejects all non-global IP targets (private, loopback, link-local,
    CGNAT RFC 6598, reserved, multicast, unspecified) both for raw literals
    and resolved DNS records.
    """
    if not isinstance(url, str):
        raise ValueError("AI base URL must be a string.")
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("AI base URL must not be empty.")
    if _CTRL_CHARS_RE.search(cleaned):
        raise ValueError("AI base URL must not contain control characters.")
    if "?" in cleaned or "#" in cleaned:
        raise ValueError("AI base URL must not contain query parameters or fragments.")

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("https", "http"):
        raise ValueError("AI base URL must use https (or http for localhost when allowed).")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("AI base URL must not contain embedded credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError("AI base URL must not contain query parameters or fragments.")

    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise ValueError("AI base URL must include a valid hostname.")

    # Triggers ValueError on malformed/out-of-range ports.
    port = parsed.port
    is_explicit_loopback = hostname in _EXPLICIT_LOOPBACK_HOSTS
    if scheme == "http" and not (allow_localhost and is_explicit_loopback):
        raise ValueError("AI base URL must use https in production.")

    try:
        ipaddress.ip_address(hostname)
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    if is_ip_literal:
        _validate_resolved_ip(
            hostname,
            allow_localhost=allow_localhost,
            is_explicit_loopback=is_explicit_loopback,
            host_label=hostname,
        )
    else:
        resolve_port = port if port is not None else (443 if scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(hostname, resolve_port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ValueError(f"Could not resolve AI base URL host '{hostname}'.") from exc
        if not infos:
            raise ValueError(f"No IP addresses resolved for AI base URL host '{hostname}'.")
        for info in infos:
            sockaddr = info[4]
            if not sockaddr:
                raise ValueError(f"Invalid DNS record for AI base URL host '{hostname}'.")
            _validate_resolved_ip(
                str(sockaddr[0]),
                allow_localhost=allow_localhost,
                is_explicit_loopback=is_explicit_loopback,
                host_label=hostname,
            )

    host_part = f"[{hostname}]" if ":" in hostname else hostname
    netloc = f"{host_part}:{port}" if port is not None else host_part
    path = parsed.path.rstrip("/")
    return f"{scheme}://{netloc}{path}"


def _scrub_secret(text: str, secret: str) -> str:
    cleaned = _CTRL_CHARS_RE.sub(" ", text or "").strip()
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    if len(cleaned) > 240:
        cleaned = cleaned[:237] + "..."
    return cleaned


def _require_api_key(api_key: str) -> str:
    key = (api_key or "").strip()
    if not key:
        raise AIProviderError("AI API key is not configured.")
    return key


def _effective_budget(timeout: float) -> float:
    val = float(timeout)
    if math.isnan(val) or math.isinf(val):
        return _MAX_TIMEOUT_SECONDS
    return min(max(val, 0.1), _MAX_TIMEOUT_SECONDS)


def _request_with_retry(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    api_key: str,
    timeout: float,
    json_payload: dict[str, Any] | None = None,
) -> requests.Response:
    budget = _effective_budget(timeout)
    deadline = time.monotonic() + budget
    sender = requests.get if method == "GET" else requests.post

    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            raise AIProviderError("AI provider request timed out.")
        req_timeout = min(remaining, _MAX_TIMEOUT_SECONDS)
        connect_t = min(5.0, req_timeout / 2.0)
        read_t = req_timeout - connect_t
        timeout_tuple = (connect_t, read_t)
        try:
            if method == "GET":
                response = sender(
                    url,
                    headers=headers,
                    timeout=timeout_tuple,
                    allow_redirects=False,
                )
            else:
                response = sender(
                    url,
                    headers=headers,
                    json=json_payload,
                    timeout=timeout_tuple,
                    allow_redirects=False,
                )
        except requests.RequestException as exc:
            detail = _scrub_secret(str(exc), api_key)
            raise AIProviderError(f"AI provider request failed: {detail}") from None

        status = response.status_code
        if 300 <= status < 400:
            raise AIProviderError(f"AI provider returned an unexpected redirect (HTTP {status}).")

        if status == 429 or 500 <= status < 600:
            remaining_after = deadline - time.monotonic()
            if attempt == 0 and remaining_after > _RETRY_BACKOFF_SECONDS + _MIN_RETRY_REMAINING_SECONDS:
                time.sleep(_RETRY_BACKOFF_SECONDS)
                continue
            snippet = _scrub_secret(getattr(response, "text", "") or "", api_key)
            suffix = f": {snippet}" if snippet else ""
            raise AIProviderError(f"AI provider temporarily unavailable (HTTP {status}){suffix}")

        if status >= 400:
            snippet = _scrub_secret(getattr(response, "text", "") or "", api_key)
            suffix = f": {snippet}" if snippet else ""
            raise AIProviderError(f"AI provider returned HTTP {status}{suffix}")

        return response

    raise AIProviderError("AI provider request failed after retry.")


def _is_non_chat_model(model_id: str) -> bool:
    """Return True for embedding, guard, detector, reranker, or media-only model IDs."""
    return bool(_NON_CHAT_MODEL_RE.search(model_id or ""))


def fetch_available_models(
    *,
    base_url: str,
    api_key: str,
    timeout: float = 15.0,
    allow_localhost: bool = False,
    chat_only: bool = True,
) -> list[dict[str, str]]:
    """Fetch available models from an OpenAI-compatible ``/models`` endpoint.

    When ``chat_only=True`` (default), filters out obvious non-chat models
    (embeddings, safety guards, video detectors, CLIP, rerankers, etc.) unless
    filtering would remove every single model. Pins chat Nemotron models first,
    sorted alphabetically within each group.
    """
    validated_url = validate_ai_base_url(base_url, allow_localhost=allow_localhost)
    key = _require_api_key(api_key)

    response = _request_with_retry(
        "GET",
        f"{validated_url}/models",
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
        },
        api_key=key,
        timeout=timeout,
    )

    try:
        payload = response.json()
    except ValueError as exc:
        raise AIProviderError("AI provider returned invalid JSON for model list.") from exc

    raw_items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(raw_items, list):
        raise AIProviderError("AI provider model list response is missing a 'data' array.")

    seen: set[str] = set()
    models: list[dict[str, str]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        owned_by = str(item.get("owned_by") or "").strip()
        models.append({"id": model_id, "owned_by": owned_by})

    if chat_only:
        filtered = [m for m in models if not _is_non_chat_model(m["id"])]
        if filtered:
            models = filtered

    models.sort(key=lambda m: (0 if "nemotron" in m["id"].lower() else 1, m["id"].lower()))
    return models


def _shared_prefix_len(a: str, b: str) -> int:
    count = 0
    for ch_a, ch_b in zip(a, b):
        if ch_a != ch_b:
            break
        count += 1
    return count


def _shared_suffix_len(a: str, b: str) -> int:
    return _shared_prefix_len(a[::-1], b[::-1])


def _char_bigrams(text: str) -> set[str]:
    if len(text) < 2:
        return {text} if text else set()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def select_few_shot_examples(
    bn_word: str,
    error_type: str,
    entries: list[LexiconEntry],
    limit: int = 12,
) -> list[LexiconEntry]:
    """Select the most relevant curated lexicon entries for few-shot prompting."""
    if limit <= 0 or not entries:
        return []

    target = normalize_bengali((bn_word or "").strip())
    target_canon = canonicalize_bn_variants(target)
    target_bigrams = _char_bigrams(target_canon)
    err = (error_type or "").strip().lower()

    scored: list[tuple[tuple[float, int, str], LexiconEntry]] = []
    for entry in entries:
        word_norm = normalize_bengali((entry.bn_word or "").strip())
        if not word_norm:
            continue
        word_canon = canonicalize_bn_variants(entry.bn_canonical or word_norm)
        if word_norm == target or (target_canon and word_canon == target_canon):
            continue

        score = 0.0
        if target_canon:
            score += _shared_prefix_len(target_canon, word_canon) * 3.0
            score += _shared_suffix_len(target_canon, word_canon) * 2.0
            entry_bigrams = _char_bigrams(word_canon)
            if target_bigrams and entry_bigrams:
                overlap = len(target_bigrams & entry_bigrams)
                score += (overlap / max(len(target_bigrams | entry_bigrams), 1)) * 5.0

        origin_lower = (entry.origin or "").strip().lower()
        if "etymology" in err:
            if origin_lower in ("arabic", "persian", "turkish"):
                score += 4.0
            if any(ch in _ETYMOLOGY_ARABIC_CHARS for ch in (entry.pa_clean or "")):
                score += 2.0
        elif "diacritic" in err or "vowel" in err:
            if any(ch in _DIACRITIC_CHARS for ch in (entry.pa_vocalized or "")):
                score += 4.0
        elif "split" in err or "affix" in err or "boundary" in err:
            if entry.allow_suffix_split:
                score += 3.0
            if len(word_canon) >= 4:
                score += 1.0
        elif origin_lower in ("arabic", "persian", "turkish"):
            score += 1.5

        scored.append(((score, int(entry.priority or 0), word_norm), entry))

    scored.sort(key=lambda item: (-item[0][0], -item[0][1], item[0][2]))
    return [entry for _, entry in scored[:limit]]


def _extract_json_object(cleaned_text: str) -> dict[str, Any]:
    candidates: list[str] = []
    for match in _CODE_FENCE_RE.finditer(cleaned_text):
        inner = match.group(1).strip()
        if inner:
            candidates.append(inner)
    candidates.append(cleaned_text.strip())

    decoder = json.JSONDecoder()
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            obj = None
        if obj is not None:
            if not isinstance(obj, dict):
                raise AIProviderError("AI response JSON must be an object.")
            return obj

        pos = 0
        while True:
            idx = candidate.find("{", pos)
            if idx < 0:
                break
            try:
                obj, _ = decoder.raw_decode(candidate[idx:])
            except json.JSONDecodeError:
                pos = idx + 1
                continue
            if isinstance(obj, dict):
                return obj
            pos = idx + 1

    raise AIProviderError("AI response did not contain a valid JSON object.")


def _normalize_optional_str(data: dict[str, Any], key: str) -> str:
    val = data.get(key)
    if val is None:
        return ""
    if not isinstance(val, (str, int, float)):
        raise AIProviderError(f"AI response field '{key}' must be a string.")
    if isinstance(val, bool):
        raise AIProviderError(f"AI response field '{key}' must be a string.")
    return str(val).strip()


def parse_nim_json_response(raw_text: str) -> dict[str, Any]:
    """Parse a Nemotron / OpenAI-compatible JSON suggestion response.

    Strips ``<think>...</think>`` reasoning blocks and markdown code fences,
    rejects truncated unclosed ``<think>`` blocks, extracts the JSON object,
    validates required keys, and normalizes optional keys.
    """
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise AIProviderError("AI response content was empty.")

    without_think = _THINK_BLOCK_RE.sub("", raw_text)
    if _UNCLOSED_THINK_RE.search(without_think):
        raise AIProviderError("AI response contained an unclosed <think> reasoning block.")

    cleaned = without_think.strip()
    if not cleaned:
        raise AIProviderError("AI response was empty after stripping reasoning block.")

    parsed = _extract_json_object(cleaned)

    missing = [key for key in _REQUIRED_KEYS if key not in parsed]
    if missing:
        raise AIProviderError(f"AI response missing required keys: {', '.join(missing)}.")

    pa_clean = parsed["pa_clean"]
    if not isinstance(pa_clean, str) or not pa_clean.strip():
        raise AIProviderError("AI response 'pa_clean' must be a non-empty string.")
    pa_clean = pa_clean.strip()

    save_mode = parsed["save_mode"]
    if not isinstance(save_mode, str) or save_mode.strip().lower() not in _VALID_SAVE_MODES:
        raise AIProviderError("AI response 'save_mode' must be 'root' or 'word'.")
    save_mode = save_mode.strip().lower()

    origin = parsed["origin"]
    if not isinstance(origin, str) or not origin.strip():
        raise AIProviderError("AI response 'origin' must be a non-empty string.")
    origin = origin.strip().lower()

    category = parsed["category"]
    if not isinstance(category, str) or not category.strip():
        raise AIProviderError("AI response 'category' must be a non-empty string.")
    category = category.strip().lower()

    conf_raw = parsed["confidence"]
    if isinstance(conf_raw, bool) or not isinstance(conf_raw, (int, float)):
        raise AIProviderError("AI response 'confidence' must be a finite number.")
    confidence = float(conf_raw)
    if math.isnan(confidence) or math.isinf(confidence):
        raise AIProviderError("AI response 'confidence' must be a finite number.")
    confidence = max(0.0, min(1.0, confidence))

    normalized: dict[str, Any] = {
        "pa_clean": pa_clean,
        "save_mode": save_mode,
        "origin": origin,
        "category": category,
        "confidence": confidence,
    }
    for opt_key in _OPTIONAL_STR_KEYS:
        normalized[opt_key] = _normalize_optional_str(parsed, opt_key)

    return normalized


def _build_suggestion_messages(
    *,
    note: CorrectionNote,
    style_guide: str,
    few_shot_entries: list[LexiconEntry],
    prefixes: list[PrefixRule],
    suffixes: list[SuffixRule],
) -> list[dict[str, str]]:
    system_prompt = (
        "You are an expert Dobhashi (Bengali-to-Perso-Arabic / Urdu-Shahmukhi Unicode) "
        "orthographer and lexicographer collaborating directly with the user. "
        "Follow the orthography style guide strictly.\n\n"
        f"{(style_guide or '').strip()}\n\n"
        "Keep any internal reasoning very brief, then respond with ONLY a single JSON object "
        "(no surrounding prose) containing:\n"
        '- "save_mode": "root" (when saving a reusable stem/root is best) or "word" (exact surface form)\n'
        '- "pa_clean": unvocalized Perso-Arabic spelling\n'
        '- "pa_vocalized": fully vocalized Perso-Arabic spelling with diacritics\n'
        '- "ipa": Bengali pronunciation in IPA\n'
        '- "origin": etymological origin (e.g. "arabic", "persian", "turkish", "bengali", "sanskrit", "english", "other")\n'
        '- "category": lexicon category (e.g. "loanword", "proper_noun", "phrase", "irregular", "native")\n'
        '- "confidence": number from 0.0 to 1.0\n'
        '- "root_bn": Bengali root/stem if save_mode is "root" (else "")\n'
        '- "root_pa_clean": unvocalized root spelling (else "")\n'
        '- "root_pa_vocalized": vocalized root spelling (else "")\n'
        '- "reasoning": concise, direct explanation speaking directly to the user in first/second '
        'person ("I"/"you"). Never refer to the user in the third person (do not write '
        '"the reviewer", "the user", or "the author")'
    )

    few_shot_lines = [
        f"- {e.bn_word} => clean: {e.pa_clean} | vocalized: {e.pa_vocalized} | "
        f"ipa: {e.ipa} | origin: {e.origin} | category: {e.category}"
        for e in few_shot_entries
    ]
    prefix_list = ", ".join(f"{p.bn_prefix}-({p.pa_prefix})" for p in prefixes[:40]) or "none"
    suffix_list = ", ".join(f"-{s.bn_suffix}({s.pa_suffix})" for s in suffixes[:60]) or "none"

    user_parts = [
        "Please review this flagged Bengali word:",
        f"- bn_word: {note.bn_word}",
        f"- current_pa_clean: {note.current_pa_clean}",
        f"- current_pa_vocalized: {note.current_pa_vocalized}",
        f"- source_layer: {note.source_layer}",
        f"- ipa_guess: {note.ipa_guess}",
        f"- error_type: {note.error_type}",
        f"- my_note: {note.note}",
        f"- context_sentence: {note.context_sentence}",
        f"- source_page: {note.source_page}",
        "",
        f"Active prefixes: {prefix_list}",
        f"Active suffixes: {suffix_list}",
    ]
    if few_shot_lines:
        user_parts.extend(["", "Relevant curated lexicon examples:", *few_shot_lines])

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n".join(user_parts)},
    ]


def _coerce_message_text(raw_content: Any) -> str:
    """Normalize string or OpenAI-style multimodal content-block lists into plain text."""
    if isinstance(raw_content, str):
        return raw_content.strip()
    if isinstance(raw_content, list):
        parts: list[str] = []
        for item in raw_content:
            if isinstance(item, str) and item.strip():
                parts.append(item.strip())
            elif isinstance(item, dict):
                text_val = item.get("text")
                if isinstance(text_val, str) and text_val.strip():
                    parts.append(text_val.strip())
                elif isinstance(text_val, dict) and isinstance(text_val.get("value"), str):
                    val = text_val["value"].strip()
                    if val:
                        parts.append(val)
        return "\n".join(parts).strip()
    return ""


def _extract_choice_fields(payload: Any) -> tuple[str, str, str, str]:
    """Return ``(content_text, reasoning_text, refusal_text, finish_reason)`` from a chat payload."""
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if not isinstance(choices, list) or not choices:
        raise AIProviderError("AI provider response is missing 'choices'.")
    choice = choices[0] if isinstance(choices[0], dict) else {}
    finish_reason = str(choice.get("finish_reason") or "").strip().lower()
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}

    content_text = _coerce_message_text(message.get("content"))
    reasoning_text = _coerce_message_text(
        message.get("reasoning_content")
        if message.get("reasoning_content") is not None
        else message.get("reasoning")
    )
    refusal_text = _coerce_message_text(message.get("refusal"))
    return content_text, reasoning_text, refusal_text, finish_reason


def _post_chat_completion(
    *,
    validated_url: str,
    api_key: str,
    model_id: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    timeout: float,
    disable_thinking: bool,
) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    base_payload: dict[str, Any] = {
        "model": model_id,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    payload = dict(base_payload)
    if disable_thinking:
        payload["chat_template_kwargs"] = {"enable_thinking": False}

    deadline = time.monotonic() + _effective_budget(timeout)
    try:
        response = _request_with_retry(
            "POST",
            f"{validated_url}/chat/completions",
            headers=headers,
            api_key=api_key,
            timeout=max(0.1, deadline - time.monotonic()),
            json_payload=payload,
        )
    except AIProviderError as exc:
        # Some models/gateways reject vendor-specific chat_template_kwargs with HTTP 400/422.
        err_str = str(exc)
        remaining = deadline - time.monotonic()
        if (
            disable_thinking
            and ("HTTP 400" in err_str or "HTTP 422" in err_str)
            and remaining > 1.0
        ):
            response = _request_with_retry(
                "POST",
                f"{validated_url}/chat/completions",
                headers=headers,
                api_key=api_key,
                timeout=remaining,
                json_payload=base_payload,
            )
        else:
            raise

    try:
        data = response.json()
    except ValueError as exc:
        raise AIProviderError("AI provider returned invalid JSON response.") from exc
    if not isinstance(data, dict):
        raise AIProviderError("AI provider returned a non-object JSON response.")
    return data


def probe_chat_model(
    *,
    base_url: str,
    api_key: str,
    model: str,
    timeout: float = 20.0,
    allow_localhost: bool = False,
) -> str:
    """Verify that ``model`` responds to a minimal ``/chat/completions`` request."""
    validated_url = validate_ai_base_url(base_url, allow_localhost=allow_localhost)
    key = _require_api_key(api_key)
    model_id = (model or "").strip()
    if not model_id:
        raise AIProviderError("AI model ID is not configured.")

    prefer_no_thinking = is_default_ai_base_url(validated_url)
    messages = [{"role": "user", "content": "Reply with the single word OK."}]
    deadline = time.monotonic() + _effective_budget(timeout)

    data = _post_chat_completion(
        validated_url=validated_url,
        api_key=key,
        model_id=model_id,
        messages=messages,
        temperature=0.0,
        max_tokens=128,
        timeout=max(0.1, deadline - time.monotonic()),
        disable_thinking=prefer_no_thinking,
    )
    content, reasoning, refusal, finish_reason = _extract_choice_fields(data)
    if content:
        cleaned = _THINK_BLOCK_RE.sub("", content).strip()
        if cleaned:
            return cleaned[:120]
    if refusal:
        raise AIProviderError(f"AI model refused the test prompt: {refusal[:160]}")

    # Retry once with thinking disabled if a reasoning model consumed max_tokens on thinking.
    remaining = deadline - time.monotonic()
    if not prefer_no_thinking and reasoning and finish_reason == "length" and remaining > 2.0:
        data = _post_chat_completion(
            validated_url=validated_url,
            api_key=key,
            model_id=model_id,
            messages=messages,
            temperature=0.0,
            max_tokens=128,
            timeout=remaining,
            disable_thinking=True,
        )
        content, reasoning, refusal, finish_reason = _extract_choice_fields(data)
        if content:
            cleaned = _THINK_BLOCK_RE.sub("", content).strip()
            if cleaned:
                return cleaned[:120]

    if reasoning:
        raise AIProviderError(
            "Selected model spent its token budget on internal reasoning without returning a final "
            f"message (finish_reason={finish_reason or 'unknown'}). Try a faster chat model like "
            "nvidia/nemotron-3.5-lightning-30b-a3b."
        )
    suffix = f" (finish_reason={finish_reason})" if finish_reason else ""
    raise AIProviderError(
        f"Selected model did not return assistant chat content{suffix}. "
        "Verify that it is a chat-completion model (not an embedding or guard model)."
    )


def suggest_transliteration(
    *,
    note: CorrectionNote,
    style_guide: str,
    few_shot_entries: list[LexiconEntry],
    prefixes: list[PrefixRule],
    suffixes: list[SuffixRule],
    base_url: str,
    api_key: str,
    model: str,
    timeout: float = 40.0,
    allow_localhost: bool = False,
) -> dict[str, Any]:
    """Request a structured transliteration suggestion from an OpenAI-compatible NIM API."""
    validated_url = validate_ai_base_url(base_url, allow_localhost=allow_localhost)
    key = _require_api_key(api_key)
    model_id = (model or "").strip()
    if not model_id:
        raise AIProviderError("AI model ID is not configured.")

    messages = _build_suggestion_messages(
        note=note,
        style_guide=style_guide,
        few_shot_entries=few_shot_entries,
        prefixes=prefixes,
        suffixes=suffixes,
    )

    deadline = time.monotonic() + _effective_budget(timeout)
    prefer_no_thinking = is_default_ai_base_url(validated_url)

    payload = _post_chat_completion(
        validated_url=validated_url,
        api_key=key,
        model_id=model_id,
        messages=messages,
        temperature=0.1,
        max_tokens=4096,
        timeout=max(0.1, deadline - time.monotonic()),
        disable_thinking=prefer_no_thinking,
    )

    content, reasoning, refusal, finish_reason = _extract_choice_fields(payload)

    # If a non-NIM reasoning model exhausted max_tokens inside reasoning_content, retry once
    # with thinking disabled when sufficient time budget remains.
    remaining = deadline - time.monotonic()
    if not content and not prefer_no_thinking and reasoning and finish_reason == "length" and remaining > 3.0:
        try:
            retry_payload = _post_chat_completion(
                validated_url=validated_url,
                api_key=key,
                model_id=model_id,
                messages=messages,
                temperature=0.1,
                max_tokens=4096,
                timeout=remaining,
                disable_thinking=True,
            )
            content, reasoning, refusal, finish_reason = _extract_choice_fields(retry_payload)
        except AIProviderError:
            pass

    if content:
        return parse_nim_json_response(content)

    # Some OpenAI-compatible reasoning backends misplace the final JSON inside reasoning_content.
    if reasoning and finish_reason != "length":
        try:
            return parse_nim_json_response(reasoning)
        except AIProviderError:
            pass

    if refusal:
        raise AIProviderError(f"AI model refused the request: {refusal[:180]}")

    if reasoning:
        raise AIProviderError(
            "AI model exhausted its output token limit while reasoning without producing a final "
            f"JSON answer (finish_reason={finish_reason or 'unknown'}). "
            "Switch to a faster chat model such as nvidia/nemotron-3.5-lightning-30b-a3b."
        )

    suffix = f" (finish_reason={finish_reason})" if finish_reason else ""
    raise AIProviderError(
        f"AI provider response is missing assistant message content{suffix}. "
        "Confirm the selected model supports chat completions."
    )
