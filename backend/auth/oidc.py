"""
OIDC/JWT Authentication Module
Handles OpenID Connect provider discovery, JWKS caching, and JWT validation
"""

import json
import os
import threading
import time
from typing import Any, Dict, Optional
from urllib.parse import urlparse

import jwt
import requests
from cachetools import TTLCache
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from jwt.algorithms import RSAAlgorithm
from jwt.exceptions import ExpiredSignatureError, InvalidTokenError

from logging_config import log

# OIDC Configuration
OIDC_ISSUER_URL = os.getenv("OIDC_ISSUER_URL", "").strip()
OIDC_CLIENT_ID = os.getenv("OIDC_CLIENT_ID", "").strip()
OIDC_API_RESOURCE = os.getenv("OIDC_API_RESOURCE", "https://api.whisperdoc.com").strip()
OIDC_CONFIG_CACHE_SECONDS = int(os.getenv("OIDC_CONFIG_CACHE_SECONDS", "3600"))
OIDC_JWKS_CACHE_SECONDS = int(os.getenv("OIDC_JWKS_CACHE_SECONDS", "3600"))


# Validate OIDC URL to prevent injection attacks
def _validate_oidc_url(url: str) -> bool:
    """Validates OIDC issuer URL for security."""
    if not url:
        return True  # Empty is valid (OIDC disabled)

    if " " in url or "\n" in url or "\t" in url:
        log.error("OIDC_ISSUER_URL contains invalid characters")
        return False

    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        log.error(f"OIDC_ISSUER_URL must be an absolute URL: {url}")
        return False

    # Must be HTTPS in production (allow HTTP for localhost testing)
    if not _is_secure_or_loopback(parsed):
        log.error(f"OIDC_ISSUER_URL must use HTTPS (or localhost): {url}")
        return False

    return True


def _normalize_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path.rstrip("/") or ""
    return parsed._replace(
        scheme=parsed.scheme.lower(),
        netloc=parsed.netloc.lower(),
        path=path,
        params="",
        query="",
        fragment="",
    ).geturl()


def _origin_tuple(url: str) -> tuple[str, str, int]:
    parsed = urlparse(url)
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme.lower() == "https" else 80
    return parsed.scheme.lower(), (parsed.hostname or "").lower(), port


def _is_loopback_host(hostname: str) -> bool:
    normalized = hostname.lower()
    return normalized in {"localhost", "127.0.0.1", "::1"}


def _is_secure_or_loopback(parsed) -> bool:
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()
    return scheme == "https" or (scheme == "http" and _is_loopback_host(hostname))


def _validate_same_origin(url: str, label: str) -> bool:
    if not url:
        log.error(f"OIDC discovery missing {label}")
        return False

    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        log.error(f"OIDC {label} must be an absolute URL: {url}")
        return False

    if not _is_secure_or_loopback(parsed):
        log.error(f"OIDC {label} must use HTTPS (or localhost): {url}")
        return False

    if _origin_tuple(url) != _origin_tuple(OIDC_ISSUER_URL):
        log.error(
            f"OIDC {label} must stay on the configured issuer origin. "
            f"Expected origin={_origin_tuple(OIDC_ISSUER_URL)}, got origin={_origin_tuple(url)}"
        )
        return False

    return True


if OIDC_ISSUER_URL and not _validate_oidc_url(OIDC_ISSUER_URL):
    log.warning("OIDC configuration invalid. OIDC authentication disabled.")
    OIDC_ISSUER_URL = ""

# OIDC caches (TTL-based). TTLCache is not thread-safe, and validation runs in
# worker threads (asyncio.to_thread, FastAPI's threadpool), so all access goes
# through _cache_lock. Holding it across the fetch also collapses concurrent
# cache misses into one network request. Re-entrant: fetch_jwks needs the config.
_oidc_config_cache: TTLCache = TTLCache(maxsize=1, ttl=OIDC_CONFIG_CACHE_SECONDS)
_jwks_cache: TTLCache = TTLCache(maxsize=10, ttl=OIDC_JWKS_CACHE_SECONDS)
_cache_lock = threading.RLock()
_JWKS_REFETCH_COOLDOWN_SECONDS = 60
# -inf means "never": time.monotonic() counts from boot, so 0.0 would block
# the first refetch on a host that booted less than a cooldown ago.
_last_jwks_refetch = float("-inf")
# After a failed IdP fetch, fail fast for a while instead of retrying per token:
# every JWT-shaped token (any client can send one) would otherwise hold the
# cache lock for a 10 s timeout and pile up worker threads during an outage.
_FETCH_FAILURE_BACKOFF_SECONDS = 30
_last_fetch_failure = float("-inf")
_IDP_TIMEOUT_SECONDS = 10


def _idp_get(url: str) -> Any:
    """GET from the IdP. Redirects are refused: they would bypass the
    same-origin check that jwks_uri passed."""
    response = requests.get(url, timeout=_IDP_TIMEOUT_SECONDS, allow_redirects=False)
    response.raise_for_status()
    if response.is_redirect:
        raise ValueError(f"IdP redirected {url}; redirects are not followed")
    return response.json()


def _cached_fetch(cache: TTLCache, key: str, download) -> Optional[Dict[str, Any]]:
    """Serve ``key`` from ``cache``, else download it, backing off after failures."""
    global _last_fetch_failure
    if key in cache:
        return cache[key]
    if time.monotonic() - _last_fetch_failure < _FETCH_FAILURE_BACKOFF_SECONDS:
        return None
    value = download()
    if value is None:
        _last_fetch_failure = time.monotonic()
        return None
    cache[key] = value
    return value


def _fetch_oidc_configuration() -> Optional[Dict[str, Any]]:
    """Cached OIDC discovery document; None if OIDC is off or the fetch failed."""
    if not OIDC_ISSUER_URL:
        return None
    return _cached_fetch(_oidc_config_cache, "config", _download_oidc_configuration)


def _download_oidc_configuration() -> Optional[Dict[str, Any]]:
    """Fetch and validate .well-known/openid-configuration (no caching)."""
    try:
        # Normalize issuer URL (remove trailing slash)
        issuer = OIDC_ISSUER_URL.rstrip("/")
        discovery_url = f"{issuer}/.well-known/openid-configuration"

        log.info(f"Fetching OIDC configuration from {discovery_url}")
        config = _idp_get(discovery_url)
        if not isinstance(config, dict):
            log.warning("OIDC discovery document is not a JSON object")
            return None
        discovered_issuer = config.get("issuer")
        if not isinstance(discovered_issuer, str) or not discovered_issuer.strip():
            log.warning("OIDC discovery document missing valid issuer")
            return None

        if _normalize_url(discovered_issuer) != _normalize_url(OIDC_ISSUER_URL):
            log.warning(
                "OIDC discovery issuer mismatch. "
                f"Expected {_normalize_url(OIDC_ISSUER_URL)}, got {_normalize_url(discovered_issuer)}"
            )
            return None

        jwks_uri = config.get("jwks_uri")
        if not isinstance(jwks_uri, str) or not _validate_same_origin(
            jwks_uri, "jwks_uri"
        ):
            return None

        log.success(f"OIDC configuration loaded. Issuer: {config.get('issuer')}")
        return config
    except Exception as e:
        log.warning(f"Failed to fetch OIDC configuration: {e}")
        return None


def _fetch_jwks() -> Optional[Dict[str, Any]]:
    """Cached JWKS; None if OIDC is off or the fetch failed."""
    return _cached_fetch(_jwks_cache, "jwks", _download_jwks)


def _download_jwks() -> Optional[Dict[str, Any]]:
    """Fetch the JWKS named by the (validated, same-origin) discovery document."""
    config = fetch_oidc_configuration()
    if not config:
        return None

    jwks_uri = config["jwks_uri"]
    try:
        log.debug(f"Fetching JWKS from {jwks_uri}")
        jwks = _idp_get(jwks_uri)
        if not isinstance(jwks, dict) or not isinstance(jwks.get("keys"), list):
            log.error("JWKS is not an object with a 'keys' list")
            return None
        log.success(f"JWKS loaded and cached ({len(jwks['keys'])} keys)")
        return jwks
    except Exception as e:
        log.error(f"Failed to fetch JWKS: {e}")
        return None


def fetch_oidc_configuration() -> Optional[Dict[str, Any]]:
    """Thread-safe, cached OIDC discovery document (see _cache_lock)."""
    with _cache_lock:
        return _fetch_oidc_configuration()


def fetch_jwks() -> Optional[Dict[str, Any]]:
    """Thread-safe, cached JWKS (see _cache_lock)."""
    with _cache_lock:
        return _fetch_jwks()


def _refetch_jwks_for_unknown_kid() -> Optional[Dict[str, Any]]:
    """Download the JWKS again once so rotated signing keys are picked up.

    Rate-limited: an unknown ``kid`` is attacker-controlled, so without a
    cooldown every forged token would trigger a request to the IdP. The
    cached keys are replaced only by a successful download, so a forged
    ``kid`` during an IdP outage can't throw away keys that still work.
    """
    global _last_jwks_refetch, _last_fetch_failure
    with _cache_lock:
        now = time.monotonic()
        if now - _last_jwks_refetch < _JWKS_REFETCH_COOLDOWN_SECONDS:
            return None
        _last_jwks_refetch = now
        jwks = _download_jwks()
        if jwks is None:
            _last_fetch_failure = time.monotonic()
            return None
        _jwks_cache["jwks"] = jwks
        return jwks


def idp_unavailable() -> bool:
    """True while the IdP is failing (inside the backoff after a failed fetch).

    A token rejected then may be valid, so callers don't count it against the
    client: the IdP's outage is not the client's guess.
    """
    with _cache_lock:
        return time.monotonic() - _last_fetch_failure < _FETCH_FAILURE_BACKOFF_SECONDS


def _find_signing_key(jwks: Dict[str, Any], kid: str) -> Optional[Dict[str, Any]]:
    return next((k for k in jwks.get("keys", []) if k.get("kid") == kid), None)


def validate_oidc_token(token: str) -> Optional[Dict[str, Any]]:
    """
    Validates an OIDC JWT token by verifying its signature and claims.

    Returns:
        dict: Decoded token payload if valid
        None: If token is invalid or OIDC is not configured
    """
    if not OIDC_ISSUER_URL:
        return None

    jwks = fetch_jwks()
    if not jwks:
        log.warning("Cannot validate JWT: JWKS unavailable")
        return None

    try:
        # Decode header to find key ID
        unverified_header = jwt.get_unverified_header(token)
        kid = unverified_header.get("kid")

        if not kid:
            log.warning("JWT missing 'kid' in header")
            return None

        # Find matching public key; an unknown kid may mean the IdP rotated keys.
        rsa_key = _find_signing_key(jwks, kid)
        if not rsa_key:
            refreshed = _refetch_jwks_for_unknown_kid()
            if refreshed:
                rsa_key = _find_signing_key(refreshed, kid)

        if not rsa_key:
            log.warning(f"No matching key found for kid: {kid}")
            return None

        # PyJWT accepts a single string (or list) for the audience parameter.
        # For OIDC ID Tokens, the primary audience is the Client ID.
        # Fallback to OIDC_API_RESOURCE if Client ID is not set.
        target_audience = OIDC_CLIENT_ID or OIDC_API_RESOURCE

        # Identify our expected issuer (Discovery config is the source of truth)
        oidc_config = fetch_oidc_configuration()
        if not oidc_config:
            log.warning("OIDC Validation failed: Configuration unavailable.")
            return None

        expected_issuer_raw = oidc_config.get("issuer")
        if not expected_issuer_raw:
            log.warning("OIDC Validation failed: Discovery doc missing 'issuer'.")
            return None

        # Build the RSA public key from the JWK. RSAAlgorithm.from_jwk needs only
        # kty/n/e and returns a cryptography public-key object, so extra JWK fields
        # (use, key_ops, x5c) cannot perturb verification.
        public_key = RSAAlgorithm.from_jwk(json.dumps(rsa_key))
        if not isinstance(public_key, RSAPublicKey):
            # A JWKS entry advertised for RS256 must be an RSA public key; a
            # private key or other key type indicates a malformed/hostile JWKS.
            log.warning(f"JWKS entry for kid {kid} is not an RSA public key")
            return None

        # jwt.decode verifies the signature first, then the registered claims.
        # Pinning algorithms=["RS256"] defeats algorithm-confusion (HS256 with the
        # public key as secret) and 'none' downgrade attacks; the issuer is checked
        # against the discovery document after signature verification.
        payload = jwt.decode(
            token,
            public_key,
            algorithms=["RS256"],
            audience=target_audience,
            issuer=expected_issuer_raw,
            leeway=10,
            options={
                "verify_signature": True,
                "verify_exp": True,
                "verify_nbf": True,
                "verify_iat": True,
                "verify_aud": True,
                "verify_iss": True,
            },
        )

        # Keep auth logs non-PII. The stable subject claim is enough for audit correlation.
        log.info(f"JWT validated successfully for sub={payload.get('sub', 'unknown')}")

        return payload

    except ExpiredSignatureError:
        log.warning("JWT validation failed: Token expired")
        return None
    except InvalidTokenError as e:
        # Covers bad signature, audience/issuer mismatch, nbf/iat problems.
        log.warning(f"JWT validation failed: {e}")
        return None
    except Exception as e:
        # Key construction (from_jwk) or other unexpected errors: fail closed.
        log.warning(f"JWT validation failed: {e}")
        return None


def warmup_oidc():
    """
    Pre-fetches OIDC configuration and JWKS during server startup.
    This ensures the first request doesn't experience cache-miss latency.
    Implements graceful degradation: logs warnings but doesn't fail startup.
    """
    if not OIDC_ISSUER_URL:
        log.info("OIDC authentication disabled (OIDC_ISSUER_URL not set)")
        return

    log.info(f"Warming up OIDC authentication (Issuer: {OIDC_ISSUER_URL})")

    config = fetch_oidc_configuration()
    if not config:
        log.warning(
            "OIDC warmup failed: Could not fetch configuration. OIDC authentication will be unavailable until provider is reachable."
        )
        return

    jwks = fetch_jwks()
    if not jwks:
        log.warning(
            "OIDC warmup failed: Could not fetch JWKS. OIDC authentication will be unavailable until provider is reachable."
        )
        return

    log.success("OIDC warmup complete. JWT authentication ready.")
