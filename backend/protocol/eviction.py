"""Which sockets the background sweep closes, and why.

Three timers, all from backend/.env.template: a hello must arrive within
HANDSHAKE_TIMEOUT_SECONDS, any frame within IDLE_TIMEOUT_SECONDS, and an
authenticated socket must send audio within NO_AUDIO_GRACE_SECONDS of
connecting and then within IDLE_TIMEOUT_SECONDS of its last audio.
"""

from dataclasses import dataclass
from typing import Any

from fastapi import WebSocket

from logging_config import log
from protocol.messages import describe_client
from security.governance import (
    HANDSHAKE_TIMEOUT_SECONDS,
    IDLE_TIMEOUT_SECONDS,
    NO_AUDIO_GRACE_SECONDS,
)


@dataclass(frozen=True, slots=True)
class Eviction:
    websocket: WebSocket
    close_code: int
    reason: str
    # A missed handshake counts toward a ban; idling does not.
    violation: bool = False


def stale_connections(
    connections: dict[WebSocket, dict[str, Any]], now: float
) -> list[Eviction]:
    """The sockets to close at time ``now``."""
    evictions = []
    for websocket, data in connections.items():
        # A long transcription (CPU engine, 5-minute buffer) sends nothing
        # while it runs; it is work in progress, not an idle slot.
        if data.get("transcribing"):
            continue
        idle_time = now - data["last_activity"]

        if not data["handshake_completed"] and idle_time > HANDSHAKE_TIMEOUT_SECONDS:
            log.warning(
                f"Closing un-handshaked connection from {describe_client(websocket)} (Timeout)"
            )
            evictions.append(Eviction(websocket, 1008, "Handshake timeout", True))
            continue

        if idle_time > IDLE_TIMEOUT_SECONDS:
            log.warning(
                f"Closing inactive connection for client {describe_client(websocket)}"
            )
            evictions.append(Eviction(websocket, 4000, "Inactivity timeout"))
            continue

        if data["handshake_completed"] and _hogs_slot(data, now):
            log.warning(
                f"Closing slot-hogging connection from {describe_client(websocket)} (no audio activity)"
            )
            evictions.append(Eviction(websocket, 4001, "No audio activity"))

    return evictions


def _hogs_slot(data: dict[str, Any], now: float) -> bool:
    """Anti-slot-hogging: an authenticated socket that never sends audio
    (keep-alive pings only) loses its slot. last_audio_received is set only by
    audio frames, so short push-to-talk clips never trip it."""
    last_audio = data.get("last_audio_received")
    if last_audio is None:
        return now - data["connected_at"] > NO_AUDIO_GRACE_SECONDS
    return now - last_audio > IDLE_TIMEOUT_SECONDS
