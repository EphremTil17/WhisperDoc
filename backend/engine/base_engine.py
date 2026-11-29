"""
Abstract base class for all ASR engine implementations.

The engine contract decouples the orchestration layer (ConnectionManager,
api_server) from any specific model backend. Engines own their full lifecycle:
loading, transcription, idle-timeout unloading, and graceful shutdown.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass
from typing import List


@dataclass
class SegmentResult:
    """A single time-aligned transcript segment."""

    start: float
    end: float
    text: str


@dataclass
class TranscriptionResult:
    """Canonical output of any ASR engine. All engines must produce this shape."""

    text: str
    segments: List[SegmentResult]
    language: str
    processing_time: float


class BaseEngine(abc.ABC):
    """
    Abstract interface every ASR engine must implement.

    Engines are synchronous — callers are responsible for dispatching via
    asyncio.to_thread(). This keeps engines independently testable without
    an event loop and keeps the async boundary in one place (websocket_handler).

    Lifecycle contract:
      - __init__ triggers an initial load (same as ModelManager behaviour).
      - warmup() is idempotent; safe to call when already loaded.
      - unload() releases locally managed model resources. For an isolated
        sidecar, the process supervisor owns model/VRAM teardown.
      - is_loaded() is used by the hello-packet status field only.
    """

    @abc.abstractmethod
    def transcribe(self, audio_path: str) -> TranscriptionResult:
        """
        Transcribe the WAV file at audio_path.

        The file is always 16kHz / 16-bit / mono PCM, written by
        websocket_handler before this call.

        This method is SYNCHRONOUS. The caller wraps it with asyncio.to_thread.
        Both batch mode (full utterance) and the internal model load-on-demand
        path are handled here — the caller does not manage model state.

        # TODO(streaming): add optional on_segment callback for future
        # per-chunk streaming mode:
        #   def transcribe(self, audio_path: str,
        #                  on_segment=None) -> TranscriptionResult
        # When on_segment is provided, the engine should emit partial results
        # as they are produced rather than waiting for the full utterance.
        """
        ...

    @abc.abstractmethod
    def warmup(self) -> None:
        """
        Ensure the model is resident in memory/VRAM.

        Called in a background thread immediately after client authentication,
        using the client's "thinking time" before they start recording.
        Must be idempotent: safe to call when the model is already loaded.
        """
        ...

    @abc.abstractmethod
    def is_loaded(self) -> bool:
        """
        Returns True if the model is currently resident in memory.

        Used only to populate the 'status' field in the WebSocket hello packet
        ('ready' vs 'idle'). Not used as a guard for transcription calls —
        transcribe() handles load-on-demand internally.
        """
        ...

    @abc.abstractmethod
    def unload(self) -> None:
        """
        Release locally managed model weights and perform VRAM/RAM cleanup.

        Called during server shutdown and by the engine's own idle-timeout
        monitor. After unload(), transcribe() and warmup() must be able to
        restore readiness transparently. Externally supervised engines detach
        here; their process supervisor performs the actual model teardown.
        """
        ...

    def open_stream(self) -> EngineStream | None:
        """An incremental transcription of one utterance, or None.

        Engines that can transcribe fixed parts of a recording while the rest
        is still arriving return a fresh EngineStream; the caller then never
        writes a WAV file. The default, None, keeps the batch path: the whole
        utterance goes to transcribe() after end-of-stream.
        """
        return None


class EngineStream(abc.ABC):
    """One utterance transcribed while it is being recorded.

    The caller passes the recording so far (16 kHz mono s16le PCM) each time.
    Methods are SYNCHRONOUS like BaseEngine.transcribe; the caller runs them in
    a worker thread, never two at once for the same stream. By default the
    result equals what transcribe() would return for the finished recording:
    a stream changes when text is produced, not the text. A stream that
    decodes differently on purpose says so and why (WhisperStream: pause-cut,
    prompt-chained windows, measured more accurate on long speech).
    """

    _abandoned = False

    def abandon(self) -> None:
        """The client left before end-of-stream: a running commit() stops
        before its next window. Called on the event loop while commit() may be
        running in a worker thread, so it only sets a flag; the window being
        decoded finishes and releases the user's lock as usual."""
        self._abandoned = True

    @abc.abstractmethod
    def has_ready_work(self, pcm_bytes: int) -> bool:
        """Cheap check, on the event loop: would commit() do anything for a
        recording of this many bytes?"""
        ...

    @abc.abstractmethod
    def commit(self, pcm: bytes) -> None:
        """Transcribe every part of the recording that later audio can no
        longer change."""
        ...

    @abc.abstractmethod
    def finish(self, pcm: bytes) -> TranscriptionResult:
        """Transcribe the rest of the complete recording and return the whole
        utterance."""
        ...
