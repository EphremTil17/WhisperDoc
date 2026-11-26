"""
Engine Factory: single point of ASR engine selection.

Reads ASR_ENGINE from the environment at call time (not import time) so that
patch.dict(os.environ) in tests applies correctly without reimport tricks.

Both concrete engine imports are deferred inside their respective branches so
each runtime loads only the implementation selected for this process.
"""

import os

from engine.base_engine import BaseEngine
from logging_config import log


def create_engine() -> BaseEngine:
    """
    Instantiate and return the configured ASR engine.

    Reads ASR_ENGINE from the environment:
      'whisper'  -> WhisperEngine backed by faster-whisper + ModelManager
      'parakeet' -> ParakeetEngine backed by an isolated native sidecar

    Raises ValueError on unrecognised engine names to ensure fast failure
    at startup rather than a silent misconfiguration fallback.
    """
    engine_name = os.getenv("ASR_ENGINE", "whisper").lower()
    log.info(f"ASR engine selection: '{engine_name}'")

    if engine_name == "whisper":
        from engine.whisper_engine import WhisperEngine

        return WhisperEngine(
            model_name=os.getenv("MODEL_NAME", "large-v3-turbo"),
            device=os.getenv("MODEL_DEVICE", "cuda"),
            compute_type=os.getenv("MODEL_COMPUTE_TYPE", "int8_float16"),
        )

    if engine_name == "parakeet":
        from engine.parakeet_engine import ParakeetEngine

        return ParakeetEngine(
            base_url=os.getenv("PARAKEET_BASE_URL", "http://parakeet:8080"),
            connect_timeout_seconds=float(
                os.getenv("PARAKEET_CONNECT_TIMEOUT_SECONDS", "2")
            ),
            request_timeout_seconds=float(
                os.getenv("PARAKEET_REQUEST_TIMEOUT_SECONDS", "30")
            ),
            startup_timeout_seconds=float(
                os.getenv("PARAKEET_STARTUP_TIMEOUT_SECONDS", "120")
            ),
            warmup_seconds=float(os.getenv("PARAKEET_WARMUP_SECONDS", "10")),
            max_audio_seconds=float(os.getenv("PARAKEET_MAX_AUDIO_SECONDS", "30")),
        )

    raise ValueError(
        f"Unknown ASR_ENGINE: '{engine_name}'. "
        "Valid options are: 'whisper', 'parakeet'."
    )
