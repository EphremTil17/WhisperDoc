"""
WhisperEngine: faster-whisper backend via ModelManager.

Wraps the existing ModelManager without modifying it. Transcription
parameters are read from environment variables at construction time
and baked in — every transcribe() call uses a consistent config
without per-call overhead or handler-level parameter scatter.
"""

from __future__ import annotations

import os
import time

import numpy as np

from engine.base_engine import (
    BaseEngine,
    EngineStream,
    SegmentResult,
    TranscriptionResult,
)
from engine.model_manager import ModelManager
from engine.silence_chunker import (
    PCM_SAMPLE_WIDTH_BYTES,
    ChunkPolicy,
    ChunkWindow,
    IncrementalChunkPlanner,
    whole_samples,
)
from logging_config import log

_SAMPLE_RATE = 16000

# Transcription hyperparameters — baked in at engine construction.
# Changing these requires a service restart (by design: config via env).
_DEFAULT_BEAM_SIZE = int(os.getenv("WHISPER_BEAM_SIZE", "5"))
_DEFAULT_NO_SPEECH = float(os.getenv("WHISPER_NO_SPEECH_THRESHOLD", "0.6"))
_DEFAULT_LOG_PROB = float(os.getenv("WHISPER_LOG_PROB_THRESHOLD", "-1.0"))
_DEFAULT_CONDITION = (
    os.getenv("WHISPER_CONDITION_ON_PREVIOUS", "True").lower() == "true"
)


class WhisperEngine(BaseEngine):
    """
    ASR engine backed by faster-whisper (CTranslate2) via ModelManager.

    ModelManager owns the WhisperModel lifecycle (load, unload, idle-timeout).
    WhisperEngine owns the transcription contract: parameter baking,
    generator materialization, and TranscriptionResult normalization.
    """

    def __init__(
        self,
        model_name: str,
        device: str,
        compute_type: str,
        beam_size: int = _DEFAULT_BEAM_SIZE,
        language: str = "en",
        no_speech_threshold: float = _DEFAULT_NO_SPEECH,
        log_prob_threshold: float = _DEFAULT_LOG_PROB,
        condition_on_previous_text: bool = _DEFAULT_CONDITION,
    ):
        self._model_manager = ModelManager(
            model_name=model_name,
            device=device,
            compute_type=compute_type,
        )
        self._beam_size = beam_size
        self._language = language
        self._no_speech_threshold = no_speech_threshold
        self._log_prob_threshold = log_prob_threshold
        self._condition_on_previous_text = condition_on_previous_text
        log.info(
            f"WhisperEngine ready: model={model_name}, device={device}, "
            f"requested compute={compute_type}, beam={beam_size}, lang={language}"
        )

    def _decode(
        self, audio: str | np.ndarray, *, initial_prompt: str | None = None
    ) -> tuple[list[SegmentResult], str]:
        """Run faster-whisper on a WAV path or 16 kHz float32 audio.

        IMPORTANT: faster-whisper.transcribe() returns a lazy C++ generator.
        It is materialized HERE, inside the caller's worker thread: iterating
        it outside the thread is undefined behaviour, as the CTranslate2
        context is not thread-safe across boundaries.
        """
        model = self._model_manager.get_model()
        segments_iter, info = model.transcribe(
            audio,
            language=self._language,
            beam_size=self._beam_size,
            no_speech_threshold=self._no_speech_threshold,
            log_prob_threshold=self._log_prob_threshold,
            condition_on_previous_text=self._condition_on_previous_text,
            initial_prompt=initial_prompt,
        )
        # Strip segment text once during materialization — avoids a redundant
        # second pass when joining into full_text.
        segments = [
            SegmentResult(start=s.start, end=s.end, text=s.text.strip())
            for s in segments_iter
        ]
        return segments, info.language

    def transcribe(self, audio_path: str) -> TranscriptionResult:
        """Transcribe a 16kHz/16-bit/mono WAV file in one faster-whisper pass."""
        start = time.time()
        segments_out, language = self._decode(audio_path)
        return TranscriptionResult(
            text=" ".join(s.text for s in segments_out),
            segments=segments_out,
            language=language,
            processing_time=time.time() - start,
        )

    def open_stream(self) -> WhisperStream:
        return WhisperStream(self)

    def warmup(self) -> None:
        """Ensure model is loaded; called in a background thread post-auth."""
        self._model_manager.get_model()

    def is_loaded(self) -> bool:
        """True when the WhisperModel is resident in memory."""
        return self._model_manager.model is not None

    def unload(self) -> None:
        """Delegate VRAM release and memory reclamation to ModelManager."""
        self._model_manager.unload_model()


# Each window stays under Whisper's 30 s encoder input, so no window is ever
# split again inside faster-whisper; cuts land in pauses (silence_chunker).
_STREAM_WINDOW_SECONDS = 28.0
# Text carried into the next window as its prompt (Whisper's prompt holds
# about 224 tokens; 600 characters stays well inside it).
_PROMPT_CHARS = 600


class WhisperStream(EngineStream):
    """One utterance decoded window by window while it is recorded.

    Windows end at pauses, never overlap, and each is decoded with the text
    so far as its prompt. In the 2026-11 lab (docs/benchmarks/local_engines.md)
    this was both faster after key release and more accurate on long real
    speech than one whole-file pass (TED talks 2.79% WER against 3.50%), so
    unlike ParakeetStream it is not byte-identical to transcribe(): it is
    the better transcript.
    """

    def __init__(self, engine: WhisperEngine):
        self._engine = engine
        self._planner = IncrementalChunkPlanner(
            ChunkPolicy.create(
                sample_rate=_SAMPLE_RATE,
                max_audio_seconds=_STREAM_WINDOW_SECONDS,
                overlap_seconds=0.0,
            )
        )
        self._segments: list[SegmentResult] = []
        self._language = engine._language
        self._elapsed = 0.0

    def has_ready_work(self, pcm_bytes: int) -> bool:
        return pcm_bytes // PCM_SAMPLE_WIDTH_BYTES > self._planner.needs_samples

    def commit(self, pcm: bytes) -> None:
        pcm = whole_samples(pcm)
        for window in self._planner.ready(pcm):
            if self._abandoned:
                return
            self._run(pcm, window)

    def finish(self, pcm: bytes) -> TranscriptionResult:
        pcm = whole_samples(pcm)
        for window in self._planner.finish(pcm):
            self._run(pcm, window)
        return TranscriptionResult(
            text=" ".join(s.text for s in self._segments if s.text),
            segments=list(self._segments),
            language=self._language,
            processing_time=self._elapsed,
        )

    def _run(self, pcm: bytes, window: ChunkWindow) -> None:
        audio = (
            np.frombuffer(
                pcm[
                    window.audio_start_sample
                    * PCM_SAMPLE_WIDTH_BYTES : window.audio_end_sample
                    * PCM_SAMPLE_WIDTH_BYTES
                ],
                dtype="<i2",
            ).astype(np.float32)
            / 32768.0
        )
        prompt = " ".join(s.text for s in self._segments)[-_PROMPT_CHARS:] or None
        started = time.time()
        segments, self._language = self._engine._decode(audio, initial_prompt=prompt)
        self._elapsed += time.time() - started
        offset = window.audio_start_sample / _SAMPLE_RATE
        self._segments.extend(
            SegmentResult(start=s.start + offset, end=s.end + offset, text=s.text)
            for s in segments
        )
