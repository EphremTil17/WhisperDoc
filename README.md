# WhisperDoc - Speech-to-Text System v3.3.0

Press a hotkey, speak, and your words appear wherever your cursor is. WhisperDoc is private, fast dictation for the desktop. Run it on your own GPU server, or send it straight to Groq or OpenRouter with your own key.

<img width="3375" height="3363" alt="WhisperDoc Github Preview" src="https://github.com/user-attachments/assets/c2c3037a-171c-42dc-a3e6-e72b8ef94d09" />

## Demo Video:

https://github.com/user-attachments/assets/906170ee-6d2a-4bf5-a881-926f03e0862a

## Highlights

- **Your choice of engine.** Self-host Whisper or NVIDIA Parakeet in Docker (on a GPU or the CPU), or use Groq or any of OpenRouter's speech models. You pick with one selector in the app.
- **Fast.** On a desktop GPU, Parakeet turns a 9-second clip into text in about 75 ms. Groq has text back about 0.2–0.3 s after you let go of the hotkey. The connection opens while you talk, so the upload never waits on it.
- **Models picked on evidence.** The OpenRouter list is live, with each model's current latency and its word error rate. New models appear and retired ones are flagged, without an app update.
- **Output styles.** Clean, Pro, Casual, Tech (exact function names, file paths and commands for coding agents) or your own. A rewrite takes about 0.26 s on Groq. On OpenRouter you choose the rewrite model.
- **Private by design.** The server never logs what you said. Incognito keeps nothing, zero data retention on OpenRouter is on by default, keys stay in Windows Credential Manager, and history is encrypted.
- **A hardened server.** It runs non-root in a read-only container, with OIDC sign-in with PKCE, a handshake before any audio is accepted, and automatic bans that double with each repeat offence and cover a whole IPv6 /64.
- **Yours to shape.** Every server setting lives in one `.env`, the engine layer is pluggable, and you can write your own styles. [Published benchmarks](docs/benchmarks/README.md) back every default.

## Server optimizations

Measured on public English test sets through the backend's own code ([report](docs/benchmarks/local_engines.md)). None of them costs measurable accuracy.

- **Parakeet TDT 0.6B v2 stays the model:** best mean word error rate tested (6.48%). Parakeet v3, TDT 1.1B, Phonon and Nemotron 3.5 ASR all score worse in English.
- **Long dictations are transcribed while you speak:** release-to-text for 95 s falls from 0.80 s to 0.25 s, with identical text.
- **Collapsed windows are re-sent in halves:** Parakeet's rare long-window dropouts are recovered (3-minute test dictations: 5.15% → 2.08% errors).
- **Whisper cuts at pauses and carries context forward:** fewer errors than one whole-file pass on real long speech (TED talks 3.50% → 2.79%), and text about 0.3–0.6 s after release instead of 1–17 s.
- **Whisper runs in `int8_float16`:** float16's accuracy within noise, with 1.1 GB less GPU memory and ~7% more speed.
- **parakeet.cpp v0.6.1:** ~15% faster per request.
- **Leaner, non-root images:** Parakeet API 634 MB → 246 MB, Whisper API 5.23 GB → 2.57 GB.
- **Parakeet on the CPU:** no GPU needed. About half the LibriSpeech error rate published for Windows voice typing's cloud engine, 3x faster than Whisper turbo on a CPU (1.7 s per 28 s of speech on an i7-14700K, 4.2 s on a 4-core laptop), in 1.2 GB.
- **Optional, more accurate Parakeet:** `PARAKEET_MAX_AUDIO_SECONDS=300` decodes each dictation whole on a GPU, for 5–6% fewer errors on real long speech at the cost of the wait after release ([setup](docs/setup.md#configuration)).

## Quick start

**Just the app:** install the latest [Windows release](https://github.com/EphremTil17/WhisperDoc/releases/latest), open **Account**, choose **Groq** (free) or **OpenRouter**, and paste your key.

**Your own server** (Linux, Docker):

```bash
git clone https://github.com/EphremTil17/WhisperDoc.git
cd WhisperDoc
./setup.sh
```

It picks GPU or CPU, generates an API key, builds and starts the server, and waits until it is healthy. A GPU must be an NVIDIA RTX 20 series or newer (compute capability 7.5+) on driver 580 or newer; anything older runs on the CPU, where Parakeet stays about as accurate as on a GPU. Other systems, manual steps and configuration are in the [Setup guide](docs/setup.md).

## Clients

### Flutter Client (Windows) v3.3.0

The main app: a quiet window with a global hotkey and auto-paste, three sources (your server, Groq, OpenRouter), output styles, local encrypted history, and microphone hot-plug. → [Flutter client guide](flutter_client/README.md)

### Python Terminal Client v3.3.0

A lightweight Windows client for your own server, for fallback and debugging. → [Terminal client guide](terminal_client/README.md)

## Documentation

| Guide | What's in it |
|---|---|
| [Setup](docs/setup.md) | Installing the app, running a server (script or manual), configuration, troubleshooting |
| [Architecture and security](docs/architecture.md) | How the pieces fit, identity, active defense, the container, privacy |
| [Benchmarks](docs/benchmarks/README.md) | Speech engines, OpenRouter speech and rewrite models, style prompts, and how to rerun them |
| [Development](docs/development.md) | Local development, tests, pre-commit hooks, CI/CD, releases, contributing |
| [Backend](backend/README.md) | API endpoints, code layout, engines |
| [Backend protocol](docs/protocol.md) | The WebSocket and HTTP contract the clients speak, errors and limits |
| [Release notes](docs/release_notes/) and [changelog](docs/CHANGELOG.md) | What changed in each version |
| [Roadmap](docs/roadmap.md) | What's planned further out |

## Project Phases

| Phase | Description | Status |
|---|---|---|
| Phase 1 | Core Backend & REST API | ✅ Complete |
| Phase 2 | WebSocket Streaming | ✅ Complete |
| Phase 3 | Robust Dev Terminal Client | ✅ Complete |
| Phase 4 | Flutter Windows Client | ✅ Complete |
| Phase 5 | Dynamic Model Loading | ✅ Complete |
| Phase 6 | Architecture Refactoring | ✅ Complete |
| Phase 7 | Infrastructure Hardening | ✅ Complete |
| Phase 8 | Client and Backend Hardening | ✅ Complete |
| Phase 9 | OIDC Identity Hardening & Verification Suite (v2.13.0) | ✅ Complete |
| Phase 10 | Optimization and Weight Shedding (v2.14.0) | ✅ Complete |
| Phase 11 | Error Handling & Update Controls (v2.20.0) | ✅ Complete |
| Phase 12 | UI and Functional Improvements | 🚧 In Progress |
| Phase 13 | Multi-Engine ASR Abstraction (v2.23.0) | ✅ Complete |
| Phase 14 | Multi-Connection Path [Groq Cloud] (v2.24.0) | ✅ Complete |
| Phase 15 | Client-Edge Dictation Profiles (v3.0.0) | ✅ Complete |
| Phase 16 | Security Maintenance, Audits & Pen Testing (v3.1.0) | 🚧 In Progress |
| Phase 17 | OpenRouter Source, Model Choice & Open Benchmarks (v3.3.0) | ✅ Complete |

## License

[GNU General Public License v3.0](LICENSE). Groq, OpenRouter, OpenAI Whisper, NVIDIA Parakeet and other names are trademarks of their owners; WhisperDoc is not affiliated with them.
