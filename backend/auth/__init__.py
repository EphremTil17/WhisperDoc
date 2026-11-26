"""
Authentication Module - Public API
Orchestrates dual-door authentication: Static API Key + OIDC/JWT tokens
"""

from .oidc import idp_unavailable, validate_oidc_token, warmup_oidc

# Import authentication strategies
from .static_key import get_api_key, validate_static_key

STATIC_KEY_IDENTITY = "static_apiKey"


def authenticate(token: str) -> str | None:
    """
    Dual-door authentication: the caller's identity, or None.

    Door #1: Static API Key (constant-time comparison) -> STATIC_KEY_IDENTITY
    Door #2: OIDC JWT Token (cryptographic verification) -> its ``sub`` claim

    The identity keys per-user concurrency, so a JWT must map to its own
    subject whichever door it came through, never to the shared static key.
    """
    if not token or not token.strip():
        return None

    token = token.strip()

    # Door #1: Static API Key
    if validate_static_key(token):
        return STATIC_KEY_IDENTITY

    # Door #2: OIDC JWT Token (auto-detect by presence of 2 dots)
    if token.count(".") == 2:
        payload = validate_oidc_token(token)
        if payload:
            return str(payload.get("sub", "unknown"))

    return None


def rejection_counts(token: str) -> bool:
    """Whether a rejected token counts as a violation against the client.

    A JWT rejected while the IdP is unreachable may well be valid: the outage
    is not the client's guess, and with escalating bans a shared address
    would otherwise be locked out for up to a day. Anything else counts.
    """
    return not (token.strip().count(".") == 2 and idp_unavailable())


def validate_token(token: str) -> bool:
    """True if the token passes either door (see authenticate).

    Used by the HTTP upload guard, which checks the Authorization header
    before any request body is read.
    """
    return authenticate(token) is not None


# Re-export public functions for convenience
__all__ = [
    "STATIC_KEY_IDENTITY",
    "authenticate",
    "rejection_counts",
    "validate_token",
    "get_api_key",
    "warmup_oidc",
]
