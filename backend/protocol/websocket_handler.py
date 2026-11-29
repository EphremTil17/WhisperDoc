"""The /ws session: connection lifecycle, routing, and the handshake.

The pieces it composes live beside it: the wire format in messages.py, one
utterance's transcription in utterance.py, and the idle timers in eviction.py.
"""

import asyncio
import json
import os
import secrets
import time
from collections import defaultdict
from typing import Any, Dict

from fastapi import WebSocket

from auth import authenticate, rejection_counts
from engine.base_engine import BaseEngine
from logging_config import log
from protocol import utterance
from protocol.eviction import Eviction, stale_connections
from protocol.messages import (
    ErrorCode,
    describe_client,
    error_frame,
    get_client_host,
    is_lower,
    str_field,
)
from protocol.utterance import Transcriber, sanitized_segments
from security.governance import MAX_CONNECTIONS, SecurityGovernance

# Max buffer size (in bytes) for 5 minutes of 16kHz, 16-bit mono audio
MAX_BUFFER_SIZE = int(os.getenv("MAX_BUFFER_SIZE", "9600000"))


class ConnectionManager:
    """Manages WebSocket connection lifecycle, protocol state, and audio processing."""

    def __init__(
        self,
        engine: BaseEngine,
        app_version: str,
        min_client_version: str = "0.0.0",
        sec_client_version: str = "0.0.0",
    ):
        self.active_connections: Dict[WebSocket, Dict[str, Any]] = {}
        self.engine = engine
        self.app_version = app_version
        self.min_client_version = min_client_version
        self.sec_client_version = sec_client_version
        self.governance = SecurityGovernance()
        self.last_tracker_cleanup = time.time()

        # Identity-Pinned Concurrency (IPC) Guard: 1 transcription per user at a
        # time, shared with HTTP uploads (api_server) and pruned hourly here.
        self.user_semaphores = defaultdict(lambda: asyncio.Semaphore(1))
        self.transcriber = Transcriber(engine, self.user_semaphores)

        # Background tasks, owned by start()/stop() (called from the app lifespan)
        self._cleanup_task: asyncio.Task | None = None
        self._warmup_task: asyncio.Task | None = None

        log.info(
            f"ConnectionManager initialized. Proxy-Ready. Max Connections: {MAX_CONNECTIONS}"
        )
        if not utterance.SANITIZE_TRANSCRIPTS:
            log.warning(
                "Transcript sanitization DISABLED (SANITIZE_TRANSCRIPTS=false). "
                "Raw model output is sent to clients; re-enable after benchmarking."
            )

    # ------------------------------------------------------------------
    # Service lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Start background maintenance. Requires a running event loop."""
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(
                self._cleanup_inactive_connections()
            )

    async def stop(self) -> None:
        """Cancel background tasks and wait for them to finish."""
        tasks = [t for t in (self._cleanup_task, self._warmup_task) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._cleanup_task = self._warmup_task = None

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    async def connect(self, websocket: WebSocket):
        ip = get_client_host(websocket)

        # 1. Check for Active Bans
        is_banned, remaining = self.governance.is_ip_banned(ip)
        if is_banned:
            log.warning(
                f"BANNED CLIENT: {ip} rejected. Active ban in effect. Retry in {remaining}s."
            )
            message = f"IP Banned. Cooldown: {remaining}s"
            await websocket.accept()
            await websocket.send_json(error_frame(1008, ErrorCode.IP_BANNED, message))
            await websocket.close(code=1008, reason=message)
            return

        # 2. Max Connections Check
        if len(self.active_connections) >= MAX_CONNECTIONS:
            log.warning(
                f"Connection rejected for {describe_client(websocket)}: Max connections reached."
            )
            message = "Max concurrent connections reached"
            await websocket.accept()
            await websocket.send_json(
                error_frame(1008, ErrorCode.MAX_CONNECTIONS, message)
            )
            await websocket.close(code=1008, reason=message)
            return

        # 3. Track Attempt
        self.governance.record_connection_attempt(ip)

        await websocket.accept()
        # Random, not derived from id(): object addresses repeat across
        # connections, which made log lines of two sessions share an id.
        conn_id = secrets.token_hex(2)
        now = time.time()
        self.active_connections[websocket] = {
            "buffer": bytearray(),
            "last_activity": now,
            "connected_at": now,
            "last_audio_received": None,
            "handshake_completed": False,
            "id": conn_id,
            "incognito": False,
        }
        log.info(f"[{conn_id}] WebSocket client connected from {ip}")

        await websocket.send_json(
            {
                "event": "hello",
                "server": "WhisperDoc Backend",
                "version": self.app_version,
                "min_version": self.min_client_version,
                "sec_version": self.sec_client_version,
                "status": "ready" if self.engine.is_loaded() else "idle",
                "cid": conn_id,
            }
        )

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            data = self.active_connections.pop(websocket)
            conn_id = data.get("id", "????")
            self.transcriber.abandon(data)
            log.info(
                f"[{conn_id}] WebSocket client disconnected: {describe_client(websocket)}"
            )

    async def _reject(
        self,
        websocket: WebSocket,
        *,
        code: int,
        close_code: int,
        error_code: str,
        message: str,
        record_violation: bool = False,
        do_disconnect: bool = False,
    ) -> None:
        """Send a structured error JSON and close the WebSocket.

        The JSON payload carries the human-readable message; the close frame
        carries only the code. Echoing messages into the close reason was
        unsafe: some embed client-supplied values (e.g. the client version),
        and close reasons are capped at 123 bytes, so a long one made close()
        raise.
        """
        if record_violation:
            self.governance.record_protocol_violation(get_client_host(websocket))
        await websocket.send_json(error_frame(code, error_code, message))
        await websocket.close(code=close_code)
        if do_disconnect:
            self.disconnect(websocket)

    # ------------------------------------------------------------------
    # Background cleanup
    # ------------------------------------------------------------------

    async def _cleanup_inactive_connections(self):
        while True:
            try:
                await asyncio.sleep(10)
                now = time.time()
                stale = self._identify_stale_connections(now)
                await self._execute_disconnections(stale)
                self._run_hourly_maintenance(now)
            except Exception as e:
                log.error(f"Error in cleanup task: {e}")

    def _identify_stale_connections(self, now: float) -> list[Eviction]:
        """The sockets to close now (see eviction.py), violations recorded."""
        evictions = stale_connections(self.active_connections, now)
        for eviction in evictions:
            if eviction.violation:
                self.governance.record_protocol_violation(
                    get_client_host(eviction.websocket)
                )
        return evictions

    async def _execute_disconnections(self, evictions: list[Eviction]) -> None:
        """Close and remove stale connections."""
        for eviction in evictions:
            try:
                await eviction.websocket.close(
                    code=eviction.close_code, reason=eviction.reason
                )
            except Exception as e:
                log.debug(f"Error closing WebSocket ({eviction.reason}): {e}")
            self.disconnect(eviction.websocket)

    def _run_hourly_maintenance(self, now: float) -> None:
        """Prune security trackers and stale IPC semaphores (every ~1 hour)."""
        if now - self.last_tracker_cleanup <= 3600:
            return
        self.governance.clear_old_trackers()
        active_user_ids = {
            d.get("user_id")
            for d in self.active_connections.values()
            if d.get("user_id")
        }
        # A held semaphore (an HTTP upload, or a transcription that outlived its
        # socket) must survive: deleting it would hand the next request a fresh
        # one and break the one-at-a-time guarantee.
        stale_ids = [
            uid
            for uid, sem in self.user_semaphores.items()
            if uid not in active_user_ids and not sem.locked()
        ]
        for uid in stale_ids:
            del self.user_semaphores[uid]
        if stale_ids:
            log.debug(f"Maintenance: Pruned {len(stale_ids)} stale IPC semaphore(s).")
        self.last_tracker_cleanup = now
        log.debug("Maintenance: Security trackers cleared.")

    # ------------------------------------------------------------------
    # Message routing
    # ------------------------------------------------------------------

    async def handle_message(self, websocket: WebSocket, message):
        connection_data = self.active_connections.get(websocket)
        if not connection_data:
            return

        connection_data["last_activity"] = time.time()

        if isinstance(message, str):
            await self._handle_text_message(websocket, message, connection_data)
        elif isinstance(message, bytes):
            await self._handle_binary_message(websocket, message, connection_data)

    async def _handle_text_message(
        self,
        websocket: WebSocket,
        message: str,
        connection_data: Dict[str, Any],
    ) -> None:
        conn_id = connection_data.get("id", "????")

        try:
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                data = None
            # Every client frame is a JSON object; anything else ([], "x", 42)
            # is malformed, not a server fault, and counts toward a ban.
            if not isinstance(data, dict):
                log.warning(f"[{conn_id}] Protocol Violation: Malformed JSON.")
                await self._reject(
                    websocket,
                    code=1008,
                    close_code=1008,
                    error_code=ErrorCode.MALFORMED_JSON,
                    message="Malformed JSON",
                    record_violation=True,
                )
                return

            event = data.get("event")
            handshake_done = connection_data.get("handshake_completed", False)

            if not handshake_done:
                await self._handle_handshake(
                    websocket, data, event, connection_data, conn_id
                )
                return

            # Post-handshake event routing
            if event == "hello":
                await self._reject(
                    websocket,
                    code=1008,
                    close_code=1008,
                    error_code=ErrorCode.DUPLICATE_HANDSHAKE,
                    message="Handshake already completed",
                )
                return

            if event == "end-of-stream":
                log.info(f"[{conn_id}] Received EOS.")
                await self.transcribe_and_send(websocket)
            elif event == "ping":
                await websocket.send_json({"event": "pong"})
            else:
                await self._reject(
                    websocket,
                    code=1008,
                    close_code=1008,
                    error_code=ErrorCode.INVALID_EVENT,
                    message=f"Invalid event: {event}",
                )

        except Exception as e:
            log.error(f"[{conn_id}] Error in text handler: {e}")
            try:
                await websocket.send_json(
                    error_frame(1011, ErrorCode.SERVER_ERROR, "Internal server error")
                )
                await websocket.close(code=1011)
            except Exception as ce:
                log.debug(
                    f"[{conn_id}] Error closing WebSocket after handler error: {ce}"
                )

    async def _handle_binary_message(
        self,
        websocket: WebSocket,
        message: bytes,
        connection_data: Dict[str, Any],
    ) -> None:
        conn_id = connection_data.get("id", "????")
        handshake_done = connection_data.get("handshake_completed", False)

        if not handshake_done:
            await self._reject(
                websocket,
                code=1008,
                close_code=1008,
                error_code=ErrorCode.HANDSHAKE_REQUIRED,
                message="Handshake required",
                record_violation=True,
            )
            return

        connection_data["last_audio_received"] = time.time()
        buffer = connection_data["buffer"]
        # Exact cap: checking only the size before appending let one frame
        # overshoot the limit by up to the WebSocket frame size.
        if len(buffer) + len(message) <= MAX_BUFFER_SIZE:
            buffer.extend(message)
            self.transcriber.start_ready_commit(connection_data)
        else:
            log.warning(f"[{conn_id}] Resource Exhaustion: Buffer limit reached.")
            await self._reject(
                websocket,
                code=1009,
                close_code=1009,
                error_code=ErrorCode.BUFFER_EXCEEDED,
                message="Buffer limit exceeded",
                do_disconnect=True,
            )

    # ------------------------------------------------------------------
    # Handshake
    # ------------------------------------------------------------------

    async def _handle_handshake(
        self,
        websocket: WebSocket,
        data: dict,
        event: str | None,
        connection_data: Dict[str, Any],
        conn_id: str,
    ) -> None:
        if event != "hello":
            log.warning(
                f"[{conn_id}] Protocol Violation: Expected 'hello', got '{event}'."
            )
            await self._reject(
                websocket,
                code=1008,
                close_code=1008,
                error_code=ErrorCode.HANDSHAKE_REQUIRED,
                message="Handshake required",
                record_violation=True,
            )
            return

        # Client-supplied fields are typed here, once: a non-string token or
        # version used to raise deep inside auth and surface as SERVER_ERROR.
        token = str_field(data, "token", "")
        auth_type = str_field(data, "auth_type", "api_key")
        client_version = str_field(data, "version", "0.0.0")
        client_type = str_field(data, "client", "unknown")[:64]

        # 1. Version Validation (Hardened Gate)
        if is_lower(client_version, self.min_client_version):
            log.warning(
                f"[{conn_id}] BLOCKED: Outdated client ({client_version}) < MIN ({self.min_client_version})"
            )
            await self._reject(
                websocket,
                code=1008,
                close_code=1008,
                error_code=ErrorCode.VERSION_OUTDATED,
                message=f"Update required: v{self.min_client_version} (Client: {client_version})",
                record_violation=True,
            )
            return

        if is_lower(client_version, self.sec_client_version):
            log.info(
                f"[{conn_id}] ADVISORY: Outdated client ({client_version}) < SEC ({self.sec_client_version})"
            )
        else:
            log.debug(
                f"[{conn_id}] HANDSHAKE: Client version {client_version} verified."
            )

        # 2. Authentication
        user_id = await self._authenticate(
            websocket, token, auth_type, connection_data, conn_id
        )
        if user_id is None:
            return  # _authenticate already rejected

        connection_data["handshake_completed"] = True
        connection_data["auth_type"] = auth_type
        # Strict: the string "false" must not switch incognito on.
        connection_data["incognito"] = data.get("incognito") is True
        log.info(
            f"[{conn_id}] Handshake Verified ({auth_type}) | {client_type} (v{client_version}) | Incognito: {connection_data['incognito']}"
        )

        await websocket.send_json(
            {"event": "authenticated", "status": "success", "cid": conn_id}
        )

        # TRIGGER WARMUP: Load model in background if not already loaded.
        # Guard skips the task entirely for reconnecting clients whose model is still hot,
        # avoiding a pointless thread spawn and last_used timestamp churn.
        warmup_running = self._warmup_task is not None and not self._warmup_task.done()
        if not self.engine.is_loaded() and not warmup_running:
            self._warmup_task = asyncio.create_task(self._warmup_model())

    async def _authenticate(
        self,
        websocket: WebSocket,
        token: str,
        auth_type: str,
        connection_data: Dict[str, Any],
        conn_id: str,
    ) -> str | None:
        """Validate credentials and return user_id, or reject and return None.

        Validation can fetch discovery/JWKS over the network (up to the request
        timeout on a cache miss or IdP outage), so it runs in a worker thread
        rather than stalling every connection on the event loop.
        """
        if auth_type == "oidc":
            from auth.oidc import validate_oidc_token

            payload = await asyncio.to_thread(validate_oidc_token, token)
            if not payload:
                log.warning(f"[{conn_id}] OIDC Authentication Failed.")
                await self._reject(
                    websocket,
                    code=403,
                    close_code=1008,
                    error_code=ErrorCode.AUTH_FAILED,
                    message="OIDC Authentication failed",
                    record_violation=rejection_counts(token),
                )
                return None

            # The stable OIDC subject is the identity, and the only claim
            # logged: email is personal data the server has no need to keep.
            user_sub = payload.get("sub", "unknown")
            connection_data["user_id"] = user_sub
            log.info(f"[{conn_id}] OIDC verified for sub={user_sub}")
            return user_sub

        # Static API key, or a JWT sent through this door: either way the
        # identity is the door's own (the static key, or the token's sub).
        identity = await asyncio.to_thread(authenticate, token)
        if identity is None:
            log.warning(f"[{conn_id}] API Key Authentication Failed.")
            await self._reject(
                websocket,
                code=403,
                close_code=1008,
                error_code=ErrorCode.AUTH_FAILED,
                message="API Key Authentication failed",
                record_violation=rejection_counts(token),
            )
            return None
        connection_data["user_id"] = identity
        return identity

    async def _warmup_model(self):
        """Background task to ensure model is loaded into GPU."""
        try:
            log.info("BACKGROUND: Triggering model warmup...")
            # to_thread prevents blocking the event loop during the 2-5s load
            await asyncio.to_thread(self.engine.warmup)
            log.debug("BACKGROUND: Model warmup attempt completed.")
        except Exception as e:
            log.error(f"BACKGROUND: Model warmup failed: {e}")

    # ------------------------------------------------------------------
    # End of an utterance
    # ------------------------------------------------------------------

    async def transcribe_and_send(self, websocket: WebSocket):
        data = self.active_connections.get(websocket)
        if not data:
            return

        buffer = data["buffer"]
        conn_id = data.get("id", "????")
        is_incognito = data.get("incognito", False)

        if not buffer:
            log.warning(f"[{conn_id}] Transcription requested but buffer is empty.")
            await websocket.send_json(
                error_frame(422, ErrorCode.NO_AUDIO, "No audio data received")
            )
            return

        # Atomically consume this utterance before any fallible IO or inference.
        # A replacement buffer lets a subsequent recording start cleanly even
        # when this transcription fails; retaining the old buffer poisoned the
        # WebSocket session by appending every retry to rejected audio.
        data["buffer"] = bytearray()

        try:
            data["transcribing"] = True
            try:
                result = await self.transcriber.transcribe(data, buffer)
            finally:
                data["transcribing"] = False
                data["last_activity"] = time.time()

            # Sanitize each segment once and derive full_text from the results,
            # so the text always matches its segments.
            safe_segments = sanitized_segments(result)
            full_text = " ".join(seg["text"] for seg in safe_segments)

            # Never the words themselves: whoever reads the server log would
            # see the start of everything people dictate.
            log.success(
                f"[{conn_id}] Transcription complete "
                f"({len(full_text)} chars{', incognito' if is_incognito else ''})"
            )

            await websocket.send_json(
                {
                    "event": "transcription",
                    "text": full_text,
                    "segments": safe_segments,
                    "processing_time": result.processing_time,
                }
            )

        except Exception as e:
            log.error(f"[{conn_id}] Transcription failed: {e}")
            await websocket.send_json(
                error_frame(
                    1011, ErrorCode.TRANSCRIPTION_FAILED, "Transcription failed"
                )
            )
        finally:
            # Clear the detached PCM allocation even if WAV creation failed.
            buffer.clear()
