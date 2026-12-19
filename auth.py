"""Cloudflare Zero Trust JWT verification and local dev auth fallback for Dobhashi."""

from __future__ import annotations

import hmac
import json
import os
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

import jwt
import requests
from fastapi import HTTPException, Request

AuthMode = Literal["cloudflare_access", "local_dev", "admin_token"]

_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})


def normalize_team_domain(raw: str) -> str:
    """Normalize a Cloudflare Access team domain to bare lowercase hostname."""
    text = raw.strip()
    if not text:
        return ""
    if "://" in text:
        parsed = urlsplit(text)
        host = parsed.netloc.strip().lower()
        path = parsed.path.rstrip("/")
        if not host or path:
            raise ValueError(f"Invalid Cloudflare Access team domain: {raw!r}")
        return host
    host = text.rstrip("/").lower()
    if "/" in host or not host:
        raise ValueError(f"Invalid Cloudflare Access team domain: {raw!r}")
    return host


def parse_allowed_emails(raw: str | Iterable[str] | None) -> frozenset[str]:
    """Parse comma-separated or iterable emails into a lowercase frozenset."""
    if raw is None:
        return frozenset()
    items = raw.split(",") if isinstance(raw, str) else raw
    return frozenset(email.strip().lower() for email in items if isinstance(email, str) and email.strip())


def _parse_bool(raw: bool | str | None, *, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    return raw.strip().lower() in _TRUTHY_VALUES


def display_name_from_claims(email: str, name_claim: object = None) -> str:
    """Return claim name if non-empty, otherwise derive from email local-part."""
    if isinstance(name_claim, str) and name_claim.strip():
        return name_claim.strip()
    local_part = email.split("@", 1)[0].strip()
    return local_part or email


def extract_cf_access_token(request: Request) -> str | None:
    """Extract Cloudflare Access JWT from assertion header or CF_Authorization cookie."""
    header_token = request.headers.get("Cf-Access-Jwt-Assertion")
    if header_token and header_token.strip():
        return header_token.strip()
    cookie_token = request.cookies.get("CF_Authorization")
    if cookie_token and cookie_token.strip():
        return cookie_token.strip()
    return None


@dataclass(frozen=True)
class CurrentUser:
    email: str
    display_name: str
    auth_mode: AuthMode


class CloudflareAccessVerifier:
    """Verify Cloudflare Access RS256 JWTs against cached team JWKS certs."""

    def __init__(
        self,
        team_domain: str,
        audience: str,
        allowed_emails: frozenset[str] | Iterable[str] = frozenset(),
        jwks_ttl: float = 3600.0,
        timeout: float = 10.0,
        min_refresh_interval: float = 30.0,
    ) -> None:
        normalized_domain = normalize_team_domain(team_domain)
        normalized_aud = audience.strip()
        if not normalized_domain:
            raise ValueError("team_domain is required for CloudflareAccessVerifier")
        if not normalized_aud:
            raise ValueError("audience is required for CloudflareAccessVerifier")

        self.team_domain = normalized_domain
        self.audience = normalized_aud
        self.issuer = f"https://{normalized_domain}"
        self.certs_url = f"{self.issuer}/cdn-cgi/access/certs"
        self.allowed_emails = parse_allowed_emails(allowed_emails)
        self.jwks_ttl = float(jwks_ttl)
        self.timeout = float(timeout)
        self.min_refresh_interval = max(0.0, float(min_refresh_interval))

        self._lock = threading.Lock()
        self._refresh_cond = threading.Condition(self._lock)
        self._refresh_in_flight = False
        self._jwks_keys: dict[str, dict[str, Any]] = {}
        self._jwks_fetched_at: float = 0.0
        self._jwks_generation: int = 0

    def _fetch_jwks(self) -> dict[str, Any]:
        """Fetch raw JWKS document from Cloudflare Access certs endpoint."""
        try:
            response = requests.get(self.certs_url, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise HTTPException(
                status_code=503,
                detail="Unable to fetch Cloudflare Access signing keys",
            ) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("keys"), list):
            raise HTTPException(
                status_code=503,
                detail="Invalid JWKS payload from Cloudflare Access",
            )
        return payload

    @staticmethod
    def _parse_jwks_keys(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
        keys: dict[str, dict[str, Any]] = {}
        for entry in payload.get("keys", []):
            if not isinstance(entry, dict):
                continue
            kid = entry.get("kid")
            if isinstance(kid, str) and kid.strip() and entry.get("kty") == "RSA":
                keys[kid.strip()] = entry
        return keys

    def _get_signing_key(self, kid: str) -> Any:
        jwk: dict[str, Any] | None = None
        should_fetch = False

        with self._lock:
            now = time.monotonic()
            has_cache = self._jwks_fetched_at > 0.0 and bool(self._jwks_keys)
            cache_fresh = has_cache and (now - self._jwks_fetched_at < self.jwks_ttl)

            if cache_fresh and kid in self._jwks_keys:
                jwk = self._jwks_keys[kid]
            elif cache_fresh and (now - self._jwks_fetched_at < self.min_refresh_interval):
                # Enforce cooldown so unknown kids cannot storm the certs endpoint
                jwk = None
            elif self._refresh_in_flight:
                if cache_fresh:
                    # Unknown kid while a refresh is already running: fail fast
                    jwk = None
                else:
                    # Cold start / expired cache: coalesce behind in-flight fetch
                    prev_generation = self._jwks_generation
                    while self._refresh_in_flight:
                        self._refresh_cond.wait()
                    if self._jwks_generation == prev_generation:
                        raise HTTPException(
                            status_code=503,
                            detail="Unable to fetch Cloudflare Access signing keys",
                        )
                    jwk = self._jwks_keys.get(kid)
            else:
                self._refresh_in_flight = True
                should_fetch = True

        if should_fetch:
            try:
                payload = self._fetch_jwks()
                new_keys = self._parse_jwks_keys(payload)
            except BaseException:
                with self._lock:
                    self._refresh_in_flight = False
                    self._refresh_cond.notify_all()
                raise
            with self._lock:
                self._jwks_keys = new_keys
                self._jwks_fetched_at = time.monotonic()
                self._jwks_generation += 1
                self._refresh_in_flight = False
                self._refresh_cond.notify_all()
                jwk = self._jwks_keys.get(kid)

        if jwk is None:
            raise HTTPException(status_code=401, detail="Unknown Cloudflare Access signing key")
        try:
            return jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk))
        except (ValueError, TypeError, jwt.PyJWTError) as exc:
            raise HTTPException(status_code=401, detail="Invalid Cloudflare Access signing key") from exc

    def verify_token(self, token: str | None) -> CurrentUser:
        """Validate an RS256 Cloudflare Access JWT and return the authenticated user."""
        if not token or not token.strip():
            raise HTTPException(status_code=401, detail="Missing Cloudflare Access token")
        raw_token = token.strip()

        try:
            header = jwt.get_unverified_header(raw_token)
        except jwt.PyJWTError as exc:
            raise HTTPException(status_code=401, detail="Malformed Cloudflare Access token") from exc

        if header.get("alg") != "RS256":
            raise HTTPException(status_code=401, detail="Unsupported Cloudflare Access token algorithm")

        kid = header.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            raise HTTPException(status_code=401, detail="Missing signing key identifier")

        public_key = self._get_signing_key(kid.strip())

        try:
            claims = jwt.decode(
                raw_token,
                key=public_key,
                algorithms=["RS256"],
                audience=self.audience,
                issuer=self.issuer,
                options={"require": ["exp", "aud", "iss"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise HTTPException(status_code=401, detail="Cloudflare Access token expired") from exc
        except jwt.InvalidAudienceError as exc:
            raise HTTPException(status_code=401, detail="Invalid Cloudflare Access audience") from exc
        except jwt.InvalidIssuerError as exc:
            raise HTTPException(status_code=401, detail="Invalid Cloudflare Access issuer") from exc
        except jwt.PyJWTError as exc:
            raise HTTPException(status_code=401, detail="Invalid Cloudflare Access token") from exc

        raw_email = claims.get("email")
        email = raw_email.strip().lower() if isinstance(raw_email, str) else ""

        if self.allowed_emails:
            if not email or email not in self.allowed_emails:
                raise HTTPException(
                    status_code=403,
                    detail="Email is not authorized to access this workbench",
                )
        elif not email:
            fallback_id = claims.get("common_name") or claims.get("sub")
            if isinstance(fallback_id, str) and fallback_id.strip():
                email = fallback_id.strip().lower()
            else:
                raise HTTPException(status_code=401, detail="Missing identity claim in access token")

        return CurrentUser(
            email=email,
            display_name=display_name_from_claims(email, claims.get("name")),
            auth_mode="cloudflare_access",
        )

    def verify_request(self, request: Request) -> CurrentUser:
        """Extract and verify the Cloudflare Access JWT from an incoming request."""
        return self.verify_token(extract_cf_access_token(request))


@dataclass
class AuthConfig:
    cf_aud: str = ""
    cf_team_domain: str = ""
    allowed_emails: frozenset[str] = frozenset()
    admin_token: str = ""
    read_only: bool = False
    dev_user: str = "dev@local"
    public_origin: str = ""
    verifier: CloudflareAccessVerifier | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self.cf_aud = self.cf_aud.strip()
        self.cf_team_domain = normalize_team_domain(self.cf_team_domain) if self.cf_team_domain else ""
        self.allowed_emails = parse_allowed_emails(self.allowed_emails)
        self.admin_token = self.admin_token.strip()
        self.dev_user = self.dev_user.strip().lower() or "dev@local"
        self.public_origin = self.public_origin.strip().rstrip("/")
        if self.cf_aud:
            if not self.cf_team_domain:
                raise ValueError("CF_ACCESS_TEAM_DOMAIN is required when CF_ACCESS_AUD is set")
            self.verifier = CloudflareAccessVerifier(
                team_domain=self.cf_team_domain,
                audience=self.cf_aud,
                allowed_emails=self.allowed_emails,
            )

    @property
    def cf_access_enabled(self) -> bool:
        return bool(self.cf_aud)

    @classmethod
    def from_env(
        cls,
        *,
        cf_aud: str | None = None,
        cf_team_domain: str | None = None,
        allowed_emails: str | Iterable[str] | None = None,
        admin_token: str | None = None,
        read_only: bool | str | None = None,
        dev_user: str | None = None,
        public_origin: str | None = None,
    ) -> AuthConfig:
        """Build AuthConfig from explicit overrides or environment variables."""
        resolved_aud = os.environ.get("CF_ACCESS_AUD", "") if cf_aud is None else cf_aud
        resolved_domain = (
            os.environ.get("CF_ACCESS_TEAM_DOMAIN", "") if cf_team_domain is None else cf_team_domain
        )
        resolved_emails = (
            os.environ.get("CF_ACCESS_ALLOWED_EMAILS", "") if allowed_emails is None else allowed_emails
        )
        resolved_admin = (
            os.environ.get("DOBHASHI_ADMIN_TOKEN", "") if admin_token is None else admin_token
        )
        resolved_read_only = (
            os.environ.get("DOBHASHI_READ_ONLY", "") if read_only is None else read_only
        )
        resolved_dev_user = os.environ.get("DOBHASHI_DEV_USER", "") if dev_user is None else dev_user
        resolved_origin = (
            os.environ.get("DOBHASHI_PUBLIC_ORIGIN", "") if public_origin is None else public_origin
        )

        return cls(
            cf_aud=resolved_aud,
            cf_team_domain=resolved_domain,
            allowed_emails=parse_allowed_emails(resolved_emails),
            admin_token=resolved_admin,
            read_only=_parse_bool(resolved_read_only, default=False),
            dev_user=resolved_dev_user.strip() or "dev@local",
            public_origin=resolved_origin,
        )

    def _check_admin_header(self, request: Request, *, required: bool) -> CurrentUser | None:
        supplied = request.headers.get("X-Admin-Token")
        if supplied is None or not supplied.strip():
            if required:
                raise HTTPException(status_code=401, detail="Missing or invalid X-Admin-Token")
            return None
        if self.admin_token and hmac.compare_digest(supplied.strip(), self.admin_token):
            return CurrentUser(email="admin@local", display_name="Admin", auth_mode="admin_token")
        raise HTTPException(status_code=401, detail="Invalid X-Admin-Token")

    def authenticate_request(self, request: Request) -> CurrentUser:
        """Resolve the current user under Cloudflare Access, admin token, or local dev mode."""
        if self.cf_access_enabled:
            if self.verifier is None:
                raise HTTPException(
                    status_code=503,
                    detail="Cloudflare Access verifier is not configured",
                )
            return self.verifier.verify_request(request)

        if self.admin_token:
            token_user = self._check_admin_header(request, required=False)
            if token_user is not None:
                return token_user

        return CurrentUser(
            email=self.dev_user,
            display_name=display_name_from_claims(self.dev_user),
            auth_mode="local_dev",
        )

    def check_write_access(self, request: Request) -> CurrentUser:
        """Authorize a mutating request while honoring read-only and legacy admin token modes."""
        if self.read_only:
            raise HTTPException(status_code=403, detail="Instance is running in read-only mode")
        if self.cf_access_enabled:
            return self.authenticate_request(request)
        if self.admin_token:
            user = self._check_admin_header(request, required=True)
            assert user is not None
            return user
        return self.authenticate_request(request)
