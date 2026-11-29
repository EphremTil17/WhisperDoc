# WhisperDoc Flutter Client v3.4.0

The WhisperDoc desktop app for Windows. Press a global hotkey, speak, and your words are pasted wherever your cursor is. It transcribes on your own WhisperDoc server, or directly on **Groq** or **OpenRouter** with your own key; the cloud sources never touch the server.

## What it does

- **Dictate anywhere**: a global hotkey (Alt+Q by default) starts and stops recording from any app, and keeps working after the PC sleeps. The transcript is copied and pasted at your cursor as plain text, only after the clipboard write succeeds.
- **Three sources, one selector**: **Self-hosted**, **Groq** or **OpenRouter**, at the top of Account. Recording starts at once while the connection opens in the background; a cloud upload reuses an HTTPS connection warmed while you talk.
- **Self-hosted**: streams 16 kHz PCM over a WebSocket after an authenticated handshake. The server transcribes long dictations while you speak, so text arrives a fraction of a second after release.
- **Groq**: `whisper-large-v3-turbo` or `whisper-large-v3`, a language picked by name, and **Words to expect** for names and jargon. Rate limits are tracked on the client, so a request Groq would certainly refuse is never sent.
- **OpenRouter**: every speech model OpenRouter serves right now, with its maker, live latency and word error rate (a fixed Artificial Analysis snapshot from 2026-11-23, in `speech_model_accuracy.dart`), most accurate first. Models being retired are marked by date, and a retired choice is flagged on the home screen rather than swapped silently. Zero data retention is on by default and enforced on every request.
- **Output styles**: Raw, Clean, Pro, Casual and Tech, plus up to three of your own prompts (2,000 characters each). Tech keeps your words and writes code, paths and commands exactly. Styles run on Groq or OpenRouter (Qwen3.8 27B by default, or any OpenRouter model id); if a rewrite fails, the raw transcript is pasted and the reason is shown.
- **Captions interface**: crimson on near-black in a borderless 420×600 window. One status cue (`[ ready ]`, `[ listening ]`, `[ transcribing ]`, `[ server offline ]` …) with the one action that fixes it, a live pixel meter, the last transcript set as captions, and a contour map that can be switched off.
- **History and Logs**: the newest 100 dictations, each encrypted; the Logs panel for troubleshooting, without transcript text.
- **Real-world resilience**: microphones are picked up the moment they are plugged in (Core Audio notifications), a banned or outdated client shows a countdown or an update prompt, reconnects back off from 2 s to once a minute, and only one copy runs at a time.

## Security and privacy

- **Sign-in**: OIDC with PKCE in the system browser, never an in-app web view. The token is sent only to the built-in server or one you approved with **Trust server**, and trust is forgotten on sign-out.
- **Keys and tokens** live in Windows secure storage, never in plain-text settings.
- **Transport**: `wss://` for anything public. Plain `ws://` is allowed only when the host resolves to private or loopback addresses.
- **Handshake cage**: audio is buffered locally and sent only after the server acknowledges an authenticated handshake.
- **Errors by code**: server errors are routed by their structured `error_code`, never by message text, and server text is shown sanitized, on one line.
- **Safe paste**: a server transcript is accepted only after a dictation ends, once, within two minutes, then sanitized; nothing the server sends unasked is pasted.
- **History at rest**: a Drift (SQLite) database with every entry encrypted with AES-256-GCM under a per-installation key; clearing it also vacuums the database.
- **Incognito**: nothing is kept in history and the session is marked incognito on the server. With a cloud source it is local only: the cloud service still processes the audio.

## Architecture

```
lib/
├── controllers/      # State orchestration (RecordingController, ProfileController)
├── infrastructure/   # Foundations: DI, theme and tokens, constants, database, utils
├── logic/            # Pure domain logic: models, mappers, processors, formatters
├── services/
│   ├── auth/         # OIDC and the session
│   ├── hardware/     # Audio capture, devices and the hotkey
│   ├── transcription/# Cloud speech (Groq, OpenRouter), model catalog, output styles
│   ├── transport/    # WebSocket connection and handshake
│   └── utility/      # Logging, secure storage, settings, updates
├── ui/               # Screens, panels and shared widgets
└── main.dart         # Bootstrap
```

- **Dependency injection** with `get_it`; controllers own state and listen to services (Provider + ChangeNotifier).
- **One cloud engine interface** (`SpeechEngine`, `ChatEngine`): Groq and OpenRouter share buffering, the 25 MB cap, sanitizing and error handling.
- **Native Win32** through `ffi`/`win32` for the clipboard, keyboard simulation and the hotkey, whose isolate blocks on `GetMessage` so it survives sleep and respawns when the shortcut changes.
- **The runner** creates the borderless window before Flutter starts, holds the single-instance mutex and forwards microphone hot-plug events over a platform channel.

| Component | Technology |
| --- | --- |
| Framework | Flutter (Windows), Dart 3.14 |
| State | Provider + ChangeNotifier |
| Database | Drift / SQLite, AES-256-GCM entries |
| Secure storage | flutter_secure_storage |
| Networking | web_socket_channel; Groq and OpenRouter REST (http) |
| Native | win32, ffi |

## Prerequisites

- Windows 10 or 11
- Flutter SDK 3.50+ (Dart 3.14; the client uses the separate `material_ui` package)
- A running WhisperDoc server, **or** a [Groq API key](https://console.groq.com) (free tier), **or** an [OpenRouter API key](https://openrouter.ai/keys) with credits

## Build and run

1. **Install dependencies**
   ```bash
   flutter pub get
   ```
2. **Configure**: copy `env.json.template` to `env.json` and fill in your OIDC settings.

3. **Run in development**
   ```bash
   flutter run -d windows --dart-define-from-file=env.json
   ```
4. **Build a release**
   ```bash
   # Templatized production build command:
   flutter build windows --release --build-name=<version> --build-number=<build_number> --obfuscate --split-debug-info=build/symbols --dart-define-from-file=env.json

   # Example for current v3.4.0 release:
   flutter build windows --release --build-name=3.4.0 --build-number=1 --obfuscate --split-debug-info=build/symbols --dart-define-from-file=env.json
   ```
   Build from a PowerShell prompt whose path starts with an uppercase `C:\`. A lowercase `c:\` path makes Flutter delete the generated C++ client wrapper files.

5. **Package the installer**
   ```powershell
   # Paths in the script are relative to it, so this works from any checkout:
   & "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" windows\installer\whisperdoc_setup.iss
   # Output: windows\installer\WhisperDoc_Setup_v<version>.exe
   ```
   Official installers are built by the **Release** workflow when a `vX.Y.Z` tag is pushed, and attached to a draft GitHub Release. Local packaging is for testing.

Tests, analysis and CI: [Development](../docs/development.md).

## Configuration

Two full-window panels hold every setting. Each change saves on its own.

**Account** (the person icon, top right):

- **Source selector** (top of Account): **Self-hosted**, **Groq** or **OpenRouter**. Switching to a cloud source without its key opens the key field.
  - _Self-hosted_: **Server address** (e.g. `ws://localhost:9989/ws`; `http(s)://` and bare hosts are accepted), **Sign in**, and an optional **Developer key**. A custom server you sign in to asks once before your sign-in is sent to it.
  - _Groq_: **Groq API key**, **Model**, **Language** (picked by name), and **Words to expect** for names and domain terms.
  - _OpenRouter_: **OpenRouter API key**, **Model** (the live list, with latency and word error rate), **Rewrite model** for output styles (Qwen3.8 27B unless you enter another OpenRouter model id; it is checked with a one-word rewrite before it is saved), **Zero data retention** (on by default; turning it off asks first) and **Language**.
- **App**: Version, update when one is available, and **Logs**.

**Settings** (the sliders icon, bottom right):

- **Recording**: Microphone and the level meter.
- **Shortcut**: The global hotkey (default Alt+Q).
- **When you stop**: Copy to clipboard, and paste where your cursor is.
- **Appearance**: Moving background. Turn it off for a still map on slower computers.

## Known limitations

- **Hot reload hangs in development.** The hotkey isolate blocks in a native `GetMessage` loop, the price of a hotkey that survives sleep. Use hot restart (`Shift+R`), press the hotkey once to unblock the isolate, or restart the app. Release builds are unaffected.
- **Windows only.** Hotkeys, paste and microphone hot-plug go through Win32.

## What changed

Per-version details are in the [changelog](../docs/CHANGELOG.md) and the [release notes](../docs/release_notes/). Recent client changes:

- **v3.4.0**: the default hotkey is Alt+Q. Installs that never changed the shortcut move to it; a shortcut you chose is kept.
- **v3.3.0**: OpenRouter as a third source with a live model list and zero data retention, the rewrite model, the Tech style that keeps your words, and screen-reader fixes in Account.
- **v3.2.0**: the captions interface, sign-in scope with **Trust server**, the transcript gate, and a reworked connection lifecycle.

## License

See the root project [LICENSE](../LICENSE).
