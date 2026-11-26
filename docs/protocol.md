# Backend protocol

The contract between the WhisperDoc backend and its clients: the WebSocket the apps dictate over, and the HTTP endpoints. The source of truth is the [`protocol`](../backend/protocol/) package (the session in `websocket_handler.py`, frames and error codes in `messages.py`, transcription in `utterance.py`, timers in `eviction.py`) and [`api_server.py`](../backend/api_server.py); this page describes what they do.

## Endpoints

| Endpoint | Auth | What it does |
|---|---|---|
| `GET /health` | none | `{"status": "online", "model": "loaded" \| "idle", "timestamp": <unix s>}`. `idle` is healthy: models load on demand. The terminal client calls it before connecting; the Flutter app does not |
| `GET /ws` | in the handshake | The dictation socket, below |
| `POST /transcribe` | `Authorization: Bearer <token>` | Off by default: 404 for everyone. With `ENABLE_FILE_UPLOADS=true` (`./setup.sh --uploads`) it transcribes one uploaded audio file, below. Neither app uses it; it is for scripts |

A token is the static API key or an OIDC access token (RS256 JWT). Either works on either door. The socket takes no subprotocol, header or query parameter: the token travels only in the client hello.

## WebSocket `/ws`

### Sequence

```
client                                   server
  | ---- connect ----------------------->  |
  | <--- {"event":"hello", ...} ---------  |  server hello, at once (or an IP_BANNED /
  |                                         |  MAX_CONNECTIONS error frame instead)
  | ---- {"event":"hello", ...} -------->  |  client hello, within 15 s; it need not
  |                                         |  wait for the server hello
  | <--- {"event":"authenticated", ...} -  |
  | ---- binary PCM frames ------------->  |  while the user speaks
  | ---- {"event":"end-of-stream"} ----->  |  key released
  | <--- {"event":"transcription", ...} -  |  or an error frame
  |      ... next utterance on the same socket ...
```

### Frames

**Server hello** (sent on connect):
```json
{"event": "hello", "server": "WhisperDoc Backend", "version": "3.3.0",
 "min_version": "3.0.0", "sec_version": "3.1.0", "status": "ready", "cid": "a1f3"}
```
`status` is `ready` when the model is resident, `idle` when it will load on first use (the server starts loading it as soon as a client authenticates). `cid` is a random 4-hex-digit connection id for matching client and server logs. A client older than `min_version` is refused; older than `sec_version` is only logged.

**Client hello** (must be the first frame):
```json
{"event": "hello", "token": "<key or JWT>", "auth_type": "api_key",
 "version": "3.3.0", "client": "flutter_windows", "incognito": false}
```
- `token`, `version` and `client` must be strings, and `incognito` a JSON boolean. A field of the wrong type counts as missing: a non-string token fails authentication, and a missing or unparseable version is treated as outdated once the server sets `MIN_CLIENT_VERSION` above `0.0.0` (the shipped `.env.template` sets `3.0.0`; the code's own default of `0.0.0` accepts any version).
- `auth_type` is `"oidc"` (the token must be a valid JWT) or `"api_key"` (the default: the static key, or a JWT, which then runs as its own `sub`).
- `incognito: true` only marks the session in server logs. Transcript text is never logged either way.

**Authenticated**: `{"event": "authenticated", "status": "success", "cid": "a1f3"}`.

**Audio**: binary frames of 16 kHz, mono, signed 16-bit little-endian PCM, any size up to the 1 MiB frame limit (the apps send whatever their audio library hands them, typically tens of milliseconds). Frames accumulate until `end-of-stream`; one utterance may hold at most 9,600,000 bytes, 5 minutes.

**End of stream**: `{"event": "end-of-stream"}`. The server answers with one transcription or error frame, then the socket is ready for the next utterance.

**Transcription**:
```json
{"event": "transcription", "text": "Hello world.",
 "segments": [{"start": 0.0, "end": 1.4, "text": "Hello world."}],
 "processing_time": 0.061}
```
`text` is the segments joined with spaces. Terminal escape sequences, control characters, bidi marks and overrides, the BOM and tag characters are already stripped server-side, and line/paragraph separators become spaces; clients that paste should still sanitize. `processing_time` is the engine's time in seconds; with Parakeet it includes the parts of a long dictation decoded while it was still being recorded, so it can exceed the wait after key release.

**Keep-alive**: `{"event": "ping"}` gets `{"event": "pong"}` once authenticated (before the hello it is `HANDSHAKE_REQUIRED`). The terminal client sends one every 45 s. The Flutter app uses WebSocket protocol pings, which keep NATs and tunnels open but never reach the server's handler, so they don't reset its inactivity timer; dictating does.

### Errors

Every refusal is a JSON frame before any close:
```json
{"event": "error", "code": 1008, "error_code": "AUTH_FAILED", "message": "API Key Authentication failed"}
```
Branch on `error_code`; `message` is for display, except two fixed formats the Flutter app parses: `IP Banned. Cooldown: <s>s` (the ban countdown) and `Update required: v<min> (Client: <v>)` (the update prompt).

| `error_code` | `code` | Socket | Counts toward a ban | When |
|---|---|---|---|---|
| `AUTH_FAILED` | 403 | closed, 1008 | yes | bad token |
| `VERSION_OUTDATED` | 1008 | closed, 1008 | yes | client below `min_version` |
| `HANDSHAKE_REQUIRED` | 1008 | closed, 1008 | yes | audio or another event before the hello |
| `MALFORMED_JSON` | 1008 | closed, 1008 | yes | text frame that is not a JSON object |
| `IP_BANNED` | 1008 | closed, 1008 (reason repeats the message) | — | on connect while banned; message `IP Banned. Cooldown: <s>s` |
| `MAX_CONNECTIONS` | 1008 | closed, 1008 | no | server full (10 sockets) |
| `DUPLICATE_HANDSHAKE` | 1008 | closed, 1008 | no | a second hello |
| `INVALID_EVENT` | 1008 | closed, 1008 | no | unknown event after the hello |
| `BUFFER_EXCEEDED` | 1009 | closed, 1009 | no | utterance over 5 minutes |
| `SERVER_ERROR` | 1011 | closed, 1011 | no | unexpected server fault |
| `NO_AUDIO` | 422 | **stays open** | no | `end-of-stream` with no audio |
| `TRANSCRIPTION_FAILED` | 1011 | **stays open** | no | the engine failed; the next utterance starts clean |

The Flutter app ends the session on the first eight codes ([`websocket_service.dart`](../flutter_client/lib/services/transport/websocket_service.dart), `_sessionErrorCodes`) and treats the rest as operational; `BUFFER_EXCEEDED` and `SERVER_ERROR` then arrive as a close and take the reconnect path.

### Closes without an error frame

The sweep that closes these runs every 10 s, so each can fire up to 10 s after its limit.

| Close code | Reason | When |
|---|---|---|
| 1008 | `Handshake timeout` | no client hello within 15 s (counts toward a ban) |
| 4000 | `Inactivity timeout` | no frame for 300 s |
| 4001 | `No audio activity` | authenticated but no audio for 120 s after connecting, or 300 s since the last audio |
| 1009 | — | a single frame over 1 MiB (closed by uvicorn) |

On 4000 or 4001 a client should go idle and reconnect on next use: the terminal client does both, the Flutter app goes idle on 4001 and reconnects with backoff on 4000. The 120 s and 300 s values are `backend/.env.template`'s, which Compose loads; without it the code falls back to 360 s and 375 s.

A socket busy transcribing is never closed by these timers.

### Bans and limits

Per client: its IPv4 address, or its IPv6 /64 (one subscriber's whole block), as seen in the `X-Forwarded-For` hop added by the trusted proxy. 5 violations within 60 s ban the client for 300 s, and each further ban that starts within a day of the previous one ending lasts twice as long (600 s, 1,200 s, ... up to 24 h). More than 50 connection attempts within 60 s ban it for 60 s. A failed key on `POST /transcribe` is a violation too, and a ban applies to both doors. All of these come from `backend/.env.template` (`BAN_*` including `BAN_MAX_SECONDS`, `FLOOD_*`, `IDLE_TIMEOUT_SECONDS`, `NO_AUDIO_GRACE_SECONDS`, `HANDSHAKE_TIMEOUT_SECONDS`, `MAX_CONNECTIONS`, `MAX_BUFFER_SIZE`).

Each identity (the static key, or a JWT's `sub`) transcribes one utterance at a time; other identities are not blocked.

## HTTP `POST /transcribe`

Only when the server runs with `ENABLE_FILE_UPLOADS=true`; otherwise every request gets `404 {"detail": "Not Found"}` before any authentication, so it counts toward no ban.

Multipart upload with one `file` field, accepted when its content type is `audio/*` or its name ends in `.wav`, `.mp3`, `.m4a`, `.flac` or `.ogg`. Authentication and size are checked from the headers before the body is read. The `Bearer ` prefix is optional.

| Status | Body | When |
|---|---|---|
| 200 | `{"text", "language", "segments", "processing_time", "timestamp"}` | transcribed |
| 400 | `{"detail": ...}` | not audio, undecodable, or decoding took over 60 s |
| 401 | `{"detail": "Invalid API Key"}` | missing or bad token (a violation) |
| 411 | `{"detail": "Content-Length required"}` | chunked upload |
| 413 | `{"detail": ...}` | body over 25 MiB (26,214,400 bytes) or a non-numeric `Content-Length`, or audio over 5 minutes |
| 422 | FastAPI validation error | no `file` field |
| 429 | `{"detail": "IP Banned. Cooldown: <s>s"}`, `Retry-After: <s>` | client banned |
| 500 | `{"detail": "Transcription failed (ref <id>)"}` | engine failure; the id matches the server log |
| 500 | `{"error", "message", "ref"}` | any other unexpected fault |

All uploads share one transcription slot, like a single WebSocket identity.
