"""The /ws wire format: error codes and frames, typed client fields, versions.

docs/protocol.md describes every frame; this module is the code side of it.
"""

from typing import Any

from fastapi import WebSocket


class ErrorCode:
    """Values of an error frame's "error_code" field (string enum)."""

    AUTH_FAILED = "AUTH_FAILED"
    HANDSHAKE_REQUIRED = "HANDSHAKE_REQUIRED"
    VERSION_OUTDATED = "VERSION_OUTDATED"
    IP_BANNED = "IP_BANNED"
    MAX_CONNECTIONS = "MAX_CONNECTIONS"
    MALFORMED_JSON = "MALFORMED_JSON"
    INVALID_EVENT = "INVALID_EVENT"
    DUPLICATE_HANDSHAKE = "DUPLICATE_HANDSHAKE"
    NO_AUDIO = "NO_AUDIO"
    BUFFER_EXCEEDED = "BUFFER_EXCEEDED"
    TRANSCRIPTION_FAILED = "TRANSCRIPTION_FAILED"
    SERVER_ERROR = "SERVER_ERROR"


def error_frame(code: int, error_code: str, message: str) -> dict[str, Any]:
    """The JSON error frame every refusal sends before any close."""
    return {
        "event": "error",
        "code": code,
        "error_code": error_code,
        "message": message,
    }


def str_field(data: dict, key: str, default: str) -> str:
    """A client JSON field that must be a string; any other type reads as default."""
    value = data.get(key, default)
    return value if isinstance(value, str) else default


def is_lower(v1: str, v2: str) -> bool:
    """Return True if semver v1 < v2.  Fail-secure: unparseable → True."""
    try:
        v1_parts = [int(p) for p in v1.split("+")[0].split("-")[0].split(".")]
        v2_parts = [int(p) for p in v2.split("+")[0].split("-")[0].split(".")]
        for i in range(3):
            p1 = v1_parts[i] if i < len(v1_parts) else 0
            p2 = v2_parts[i] if i < len(v2_parts) else 0
            if p1 < p2:
                return True
            if p1 > p2:
                return False
        return False
    except Exception:
        return True


def get_client_host(websocket: WebSocket) -> str:
    client = websocket.client
    return client.host if client else "unknown"


def describe_client(websocket: WebSocket) -> str:
    client = websocket.client
    return str(client) if client else "unknown"
