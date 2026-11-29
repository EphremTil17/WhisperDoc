# WhisperDoc - Speech-to-Text System v3.4.0

Press a hotkey, speak, and your words appear wherever your cursor is. WhisperDoc is private, fast dictation for the desktop. Run it on your own GPU server, or send it straight to Groq or OpenRouter with your own key.

<img width="3840" height="2160" alt="WhisperDoc: press a hotkey, think out loud, and the text lands in any text box" src="https://github.com/user-attachments/assets/b7044cb8-4ade-4b70-960b-d97510a85bfa" />

## Demo Video:

https://github.com/user-attachments/assets/9228ab8e-0323-4dc1-96bd-0b71c889a26f

## Highlights

- **Your choice of engine.** Self-host Whisper or NVIDIA Parakeet in Docker (on a GPU or the CPU), or use Groq or any of OpenRouter's speech models. You pick with one selector in the app.
- **Fast.** On a desktop GPU, Parakeet turns a 9-second clip into text in about 75 ms. Groq has text back about 0.2–0.3 s after you let go of the hotkey. The connection opens while you talk, so the upload never waits on it.
- **Models picked on evidence.** The OpenRouter list is live, with each model's current latency and its word error rate. New models appear and retired ones are flagged, without an app update.
- **Output styles.** Clean, Pro, Casual, Tech (exact function names, file paths and commands for coding agents) or your own. A rewrite takes about 0.26 s on Groq. On OpenRouter you choose the rewrite model.
- **Private by design.** The server never logs what you said. Incognito keeps nothing, zero data retention on OpenRouter is on by default, keys stay in Windows Credential Manager, and history is encrypted.
- **A hardened server.** It runs non-root in a read-only container, with OIDC sign-in with PKCE, a handshake before any audio is accepted, and automatic bans that double with each repeat offence and cover a whole IPv6 /64.
- **Yours to shape.** Every server setting lives in one `.env`, the engine layer is pluggable, and you can write your own styles. [Published benchmarks](docs/benchmarks/README.md) back every default.

## The self-hosted server

One Docker Compose stack on your own Linux machine, set up by one script. Every setting below is a line in `.env`, documented in `backend/.env.template`.

**Engines and speed**

- **Two engines, GPU or CPU:** Whisper (any faster-whisper model) or NVIDIA Parakeet. `./setup.sh` checks the GPU and its driver and falls back to the CPU when they're too old.
- **Transcribed while you speak:** long dictations are cut at natural pauses and each part is transcribed during the recording, so only the last few seconds are left when you let go.
- **Whisper loads on demand:** the model warms up the moment a client signs in, and leaves GPU memory after 30 idle minutes (`MODEL_TIMEOUT_SECONDS`).
- **Parakeet in its own container:** parakeet.cpp runs as a sidecar with no capabilities, so a native crash can't take down the API. Its model file is checked against a pinned SHA-256 when it's downloaded.
- **Fair under load:** each person transcribes one dictation at a time without blocking anyone else, up to `MAX_CONNECTIONS` (10) at once.

**Sign-in and defense**

- **Bring your own identity provider:** OIDC sign-in works with any provider that publishes discovery and signs with RS256 (the reference setup uses Authentik). Signing-key rotation needs no restart. A static API key covers clients without sign-in.
- **Handshake first:** no audio is accepted until a client authenticates. A client that streams audio before then is dropped and counted toward a ban.
- **Automatic bans:** 5 failed attempts in a minute ban an address for 5 minutes. Repeat bans double up to 24 h, IPv6 is banned by its whole /64, and connection floods are cut off. A sign-in rejected while your identity provider is down doesn't count.
- **Version gate:** clients older than `MIN_CLIENT_VERSION` are refused, and older than `SEC_CLIENT_VERSION` they're told to update.
- **Locked-down container:** a read-only filesystem with `/tmp` as the only writable path, a non-root user, all capabilities dropped, `no-new-privileges`, and a port bound to `127.0.0.1` for your reverse proxy. `X-Forwarded-For` is trusted only from Docker's own networks.
- **Bounded everything:** dictations are capped at 5 minutes. Silent or abandoned connections close on their own (15 s to authenticate, 2 minutes without audio, 5 minutes idle).

**Privacy and operations**

- **Nothing you say is logged:** the server logs a transcript's length, never its text. Transcripts are stripped of ANSI sequences and control characters before they're sent back.
- **Uploads off by default:** `POST /transcribe` (audio files over HTTP, for scripts) answers 404 until you turn it on.
- **Easy to diagnose:** `GET /health` reports the model state. Every error carries a structured code, and a 4-character connection id ties a client's log to the server's.
- **Restarts itself:** both containers restart unless you stop them, and the Parakeet sidecar has a health check.

How it's secured in depth: [Architecture and security](docs/architecture.md). The wire format: [Backend protocol](docs/protocol.md).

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

### Flutter Client (Windows) v3.4.0

The main app: a small, quiet window that stays out of the way until you press the hotkey.

- **Dictate anywhere:** a global hotkey (Alt+Q by default, any chord you like) starts and stops recording from any app, even after the PC wakes from sleep. The text is copied and pasted where your cursor is, as plain text, and only after the clipboard write succeeds, so stale clipboard contents are never pasted.
- **Three sources, one switch:** your server, Groq (free tier) or OpenRouter, chosen at the top of **Account**. Recording starts instantly while the connection opens in the background, and cloud uploads reuse a connection warmed while you talk.
- **Pick models on evidence:** OpenRouter's speech models are listed live, most accurate first, with each one's current latency and word error rate. Models being retired are flagged. Zero data retention is on by default.
- **Output styles:** Raw, Clean, Pro, Casual and Tech, plus up to three of your own prompts. Tech keeps your words and writes function names, paths and commands exactly, ready for a coding agent. If a rewrite fails, the raw transcript is pasted and the reason is shown.
- **Groq tuned for dictation:** choose the language and the words to expect (names, jargon). Rate limits are tracked so you're told before a request is refused.
- **Captions, not chrome:** crimson on near-black in a 420×600 window, showing one status cue with the one action that fixes it, a live pixel meter, your last transcript set as captions, and a moving contour map you can turn off.
- **Private by default:** sign-in uses OIDC with PKCE in your system browser, and your token goes only to servers you trust. Keys live in Windows Credential Manager. History keeps the newest 100 dictations, each encrypted with AES-256-GCM, and Incognito keeps nothing.
- **Handles the real world:** microphones are picked up the moment they're plugged in. A banned or outdated client shows a countdown or an update prompt. An unreachable server shows **Try again** while the app backs off, and only one copy of the app runs at a time.

→ [Flutter client guide](flutter_client/README.md)

### Python Terminal Client v3.4.0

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
| Phase 12 | UI and Functional Improvements (v3.2.0) | ✅ Complete |
| Phase 13 | Multi-Engine ASR Abstraction (v2.23.0) | ✅ Complete |
| Phase 14 | Multi-Connection Path [Groq Cloud] (v2.24.0) | ✅ Complete |
| Phase 15 | Client-Edge Dictation Profiles (v3.0.0) | ✅ Complete |
| Phase 16 | Security Maintenance, Audits & Pen Testing (v3.1.0) | 🚧 In Progress |
| Phase 17 | OpenRouter Source, Model Choice & Open Benchmarks (v3.3.0) | ✅ Complete |
| Phase 18 | Streaming Transcription, CPU Engines & Lean Images (v3.4.0) | ✅ Complete |

## License

[GNU General Public License v3.0](LICENSE). Groq, OpenRouter, OpenAI Whisper, NVIDIA Parakeet and other names are trademarks of their owners; WhisperDoc is not affiliated with them.
