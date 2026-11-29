"""One dictation, from its audio to the transcript the client receives.

Engines that offer a stream (EngineStream) decode the fixed parts of an
utterance while it is still being recorded; the rest, or the whole utterance
for batch engines, is decoded at end-of-stream. Each identity transcribes one
utterance at a time, so one user cannot starve the others.
"""

import asyncio
import os
import tempfile
import wave
from collections import defaultdict
from typing import Any

from engine.base_engine import BaseEngine, TranscriptionResult
from logging_config import log
from security.sanitizer import Sanitizer

# Output sanitization gate. Fail-safe parsing: any value other than "false"
# keeps it on. Disable only for raw-output benchmarking.
SANITIZE_TRANSCRIPTS = (
    os.getenv("SANITIZE_TRANSCRIPTS", "true").strip().lower() != "false"
)


def sanitized_segments(result: TranscriptionResult) -> list[dict[str, Any]]:
    """Segments as JSON-ready dicts, sanitized once per segment.

    Shared by the WebSocket and HTTP paths so both apply the same output
    gate; the full text is derived from these to stay consistent.
    """
    return [
        {
            "start": s.start,
            "end": s.end,
            "text": Sanitizer.sanitize(s.text) if SANITIZE_TRANSCRIPTS else s.text,
        }
        for s in result.segments
    ]


class Transcriber:
    """Runs utterances through the engine under per-identity locks.

    ``data`` is a connection's state dict (see ConnectionManager.connect); the
    utterance's stream and its running commit live in it between frames.
    """

    def __init__(
        self, engine: BaseEngine, user_semaphores: defaultdict[str, asyncio.Semaphore]
    ):
        self.engine = engine
        self.user_semaphores = user_semaphores

    def start_ready_commit(self, data: dict[str, Any]) -> None:
        """Transcribe fixed parts of the utterance while it is still arriving.

        Only for engines that offer a stream (EngineStream); one commit runs
        at a time per connection, in the background, so audio keeps flowing.
        After end-of-stream only the unfixed tail is left to decode.
        """
        if "stream" not in data:
            data["stream"] = self.engine.open_stream()  # None: batch engine
        stream = data["stream"]
        running = data.get("commit_task")
        if stream is None or data.get("stream_failed"):
            return
        if running is not None and not running.done():
            return
        if stream.has_ready_work(len(data["buffer"])):
            data["commit_task"] = asyncio.create_task(
                self._commit(data, stream, bytes(data["buffer"]))
            )

    @staticmethod
    def abandon(data: dict[str, Any]) -> None:
        """The connection closed mid-utterance: its stream decodes no further
        windows, so a CPU server that fell behind isn't kept busy for nobody."""
        stream = data.get("stream")
        if stream is not None:
            stream.abandon()

    async def transcribe(
        self, data: dict[str, Any], buffer: bytearray
    ) -> TranscriptionResult:
        """The finished utterance's transcript; ``buffer`` is cleared."""
        stream = await self._take_stream(data)
        return await self._run_engine(data, buffer, stream)

    async def _commit(self, data: dict[str, Any], stream, pcm: bytes) -> None:
        try:
            async with self.user_semaphores[data.get("user_id", "anonymous")]:
                await asyncio.to_thread(stream.commit, pcm)
        except Exception as e:
            # Not fatal: end-of-stream falls back to the batch path.
            data["stream_failed"] = True
            log.warning(f"[{data.get('id', '????')}] Early transcription failed: {e}")

    async def _take_stream(self, data: dict[str, Any]):
        """The utterance's stream once its commits settled, or None (batch)."""
        running = data.get("commit_task")
        if running is not None:
            await running  # _commit never raises
        stream = data.pop("stream", None)
        data.pop("commit_task", None)
        if data.pop("stream_failed", False):
            return None
        return stream

    async def _run_engine(
        self, data: dict[str, Any], buffer: bytearray, stream
    ) -> TranscriptionResult:
        """Transcribe one utterance under the identity's concurrency lock."""
        user_id = data.get("user_id", "anonymous")
        conn_id = data.get("id", "????")
        if stream is not None:
            pcm = bytes(buffer)
            buffer.clear()
            async with self.user_semaphores[user_id]:
                return await asyncio.to_thread(stream.finish, pcm)

        tmp_path = None
        try:
            # Write WAV outside the GPU semaphore — this is pure IO and does
            # not need to block other users' transcriptions.
            tmp_path = await asyncio.to_thread(self._write_wav_temp, buffer)
            buffer.clear()
            # IPC GUARD: Per-Identity Concurrency Lock
            # Ensures User A cannot bomb the GPU while User B remains unblocked.
            async with self.user_semaphores[user_id]:
                log.debug(f"[{conn_id}] IPC-LOCK ACQUIRED. Running transcription...")
                # engine.transcribe() is synchronous and handles load-on-demand
                # internally. Run in a thread to keep the WebSocket loop alive.
                return await asyncio.to_thread(self.engine.transcribe, tmp_path)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception as e:
                    log.debug(f"[{conn_id}] Failed to delete temp file {tmp_path}: {e}")

    @staticmethod
    def _write_wav_temp(buffer: bytearray) -> str:
        """Write raw PCM buffer to a temporary WAV file (sync, for use with to_thread)."""
        with tempfile.NamedTemporaryFile(delete=False, suffix=".wav") as tmp:
            with wave.open(tmp, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)  # 16-bit
                wf.setframerate(16000)
                wf.writeframes(buffer)
            return tmp.name
