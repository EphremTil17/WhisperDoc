# WhisperDoc Backend

The self-hosted speech server: FastAPI in a read-only Docker container, with a pluggable engine layer (faster-whisper in-process, or parakeet.cpp in a sidecar container). To run it, see [Setup](../docs/setup.md); for how it is secured, see [Architecture and security](../docs/architecture.md).

## API

| Endpoint | What it does |
|---|---|
| `GET /health` | Server status and whether the model is loaded |
| `POST /transcribe` | Off by default (404); turn on with `ENABLE_FILE_UPLOADS=true` or `./setup.sh --uploads`. Transcribes an uploaded audio file. Needs `Authorization: Bearer <key>` and a `Content-Length`; uploads are capped at 25 MB, checked from the headers before the body is read (401 / 411 / 413) |
| `GET /ws` | The streaming WebSocket: a JSON handshake with a token first, then PCM audio; transcripts come back as JSON |

Every frame, error code, close code, limit and status is in the [protocol reference](../docs/protocol.md).

## Layout

| Path | What it holds |
|---|---|
| `api_server.py` | The FastAPI app: routes, startup, the upload guard |
| `engine/` | The engine interface, Whisper and Parakeet engines, the model manager (load and unload on demand), silence-based chunking for long audio |
| `protocol/` | The `/ws` session: connection lifecycle and handshake (`websocket_handler.py`), frames and error codes (`messages.py`), one utterance's transcription under per-user locks (`utterance.py`), and the idle timers (`eviction.py`) |
| `auth/` | OIDC (JWKS, RS256) and the static API key |
| `security/` | Bans, flood control, and transcript sanitizing |
| `tools/` | Parakeet model provisioning (digest-verified) and its log filter |
| `tests/` | pytest suite, including live API and WebSocket tests against a running container |

## Engines

| Engine | Where it runs | Notes |
|---|---|---|
| Whisper (`ASR_ENGINE=whisper`) | In the API process, on CTranslate2 | GPU (`int8_float16`; RTX 20 series or newer, driver 580+) or CPU (`int8`); any faster-whisper model via `MODEL_NAME` |
| Parakeet (`ASR_ENGINE=parakeet`) | The `parakeet` container (parakeet.cpp) | An NVIDIA GPU, or the CPU (parakeet.cpp's CPU image with the 8-bit model: about 3x faster than Whisper turbo there and about as fast as `small.en`, at better accuracy than either); English; long audio is split at quiet points with timestamp-aware overlap, and each part is transcribed while the dictation is still being recorded, so after key release only the last part is left |

Measurements: [speech engine benchmarks](../docs/benchmarks/README.md#speech-engines) and the [Parakeet report](engine/PARAKEET_BENCHMARK.md).

## Development

See [Development](../docs/development.md#backend) for the local environment, tests and CI.
