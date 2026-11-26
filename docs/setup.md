# Setup

There are two ways to use WhisperDoc:

- **Just the Windows app**, with your own [Groq](https://console.groq.com) key (free) or [OpenRouter](https://openrouter.ai/keys) key (paid). No server needed.
- **Your own server**: the backend runs Whisper or Parakeet on your GPU (or CPU) in Docker, and the clients connect to it.

## Install the Windows app

1. Download `WhisperDoc_Setup_<version>.exe` from the [latest release](https://github.com/EphremTil17/WhisperDoc/releases/latest) and run it.
2. Open **Account** and pick a source at the top: **Groq**, **OpenRouter** or **Self-hosted**.
3. Paste your key (Groq or OpenRouter), or the address of your server (Self-hosted).
4. Press the hotkey (shown on the home screen), speak, press it again. The text lands where your cursor is.

More in the [Flutter client guide](../flutter_client/README.md). A terminal client for Windows is also available: [terminal client guide](../terminal_client/README.md).

## Run your own server

### Requirements

- **Docker Engine with the Compose plugin, 2.24 or newer**, and a user that can run `docker` (in the `docker` group).
- `curl`.
- **For a GPU (recommended)**: an **NVIDIA RTX 20 series or newer GPU** (Turing, compute capability 7.5+) with 3 GB of VRAM or more, **NVIDIA driver 580 or newer** (`nvidia-smi` works), and the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) configured for Docker:
  ```bash
  sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker
  ```
- Python 3 only for the Parakeet engine (to download its model), and [uv](https://docs.astral.sh/uv/) only for local backend development.

Without a GPU both engines run on the CPU: Parakeet (the default for a new CPU install, with an 8-bit model) or Whisper (`small.en`), both in the range of Windows voice typing's cloud engine on LibriSpeech, Parakeet well ahead ([CPU benchmark](benchmarks/local_engines.md#on-the-cpu)). Older GPUs (GTX 10xx and earlier, compute capability below 7.5) are not supported: parakeet.cpp's GPU image is CUDA 13, which cannot run on them, and `./setup.sh` uses the CPU instead. An older driver is refused too; update it to 580 or newer.

### Quick start (Linux)

```bash
git clone https://github.com/EphremTil17/WhisperDoc.git
cd WhisperDoc
./setup.sh
```

It asks up to three questions (engine, developer environment, build now), then:

1. creates `.env` from `backend/.env.template` (mode 600) and generates a random `WHISPER_DOC_API_KEY` into it if it is empty;
2. picks GPU or CPU: the GPU only when `nvidia-smi` works, the GPU and driver meet the requirements above, the Container Toolkit is installed, and a test GPU container starts;
3. downloads the Parakeet model if you chose Parakeet;
4. builds and starts the backend, and waits until `http://localhost:9989/health` answers (the first start downloads the model, which can take a few minutes).

Unattended, or to force a choice:

| Flag | Effect |
|---|---|
| `--engine whisper\|parakeet` | The engine (default: ask, keeping `.env`'s `ASR_ENGINE`) |
| `--cpu` / `--gpu` | Force the device (default: auto-detect). A new CPU install defaults to Parakeet |
| `--uploads` | Also accept audio file uploads over HTTP (`POST /transcribe`, for scripts); off by default, as the apps dictate over the WebSocket |
| `--dev` | Also set up the local backend development environment (uv) |
| `-y`, `--yes` | No prompts: build and start |

```bash
./setup.sh --engine whisper --yes
```

Your API key is in `.env`; show it with `grep WHISPER_DOC_API_KEY .env`.

### Manual setup (any OS with Docker)

1. Create `.env` and set an API key:
   ```bash
   cp backend/.env.template .env
   chmod 600 .env        # Linux/macOS
   ```
   Set `WHISPER_DOC_API_KEY` in `.env` to a long random value (for example the output of `openssl rand -hex 32`). Compose refuses to start without it ("No API KEY set").
2. Choose the engine with `ASR_ENGINE=whisper` or `parakeet`. `COMPOSE_PROFILES=${ASR_ENGINE}` makes the Parakeet container start only for Parakeet. For Parakeet, download its digest-verified model once:
   ```bash
   python3 backend/tools/provision_parakeet.py
   ```
3. **No NVIDIA GPU?** Add these lines to `.env`. For Parakeet (the fastest and most accurate on a CPU), with its 8-bit model (`python3 backend/tools/provision_parakeet.py --variant q8_0`) and the CPU image from `cpu_runtime_image` in `backend/engine/parakeet_manifest.json`:
   ```dotenv
   COMPOSE_FILE=docker-compose.yml:docker-compose.cpu.yml
   PARAKEET_ACCELERATOR=CPU
   PARAKEET_MODEL_FILE=tdt-0.6b-v2-q8_0.gguf
   PARAKEET_IMAGE=ghcr.io/mudler/parakeet.cpp-server@sha256:aabf0487be1db4df62fe80ec2f98d8fb0761a5bf23e85db3b222f57776ba1b4b
   ```
   For Whisper:
   ```dotenv
   COMPOSE_FILE=docker-compose.yml:docker-compose.cpu.yml
   MODEL_DEVICE=cpu
   MODEL_COMPUTE_TYPE=int8
   MODEL_NAME=small.en
   WHISPER_BEAM_SIZE=1
   ```
4. Build, start and check:
   ```bash
   docker compose build backend
   docker compose up -d backend
   curl http://localhost:9989/health
   ```

With Whisper, only the `backend` container runs and holds the model. With Parakeet, `backend` is a model-free API and the `parakeet` container runs the native model, so exactly one model is loaded either way.

### Connect a client

The server listens on `127.0.0.1:9989` only. Clients connect to `ws://localhost:9989/ws` on the same machine. To reach it from elsewhere, put it behind TLS (a reverse proxy or a tunnel such as Cloudflare Tunnel) and connect with `wss://`; the clients refuse plain `ws://` to anything but a local or private address.

- **Flutter app**: Account → **Self-hosted** → **Server address**, then **Sign in** (if the server has OIDC configured) or **Developer key** (the `WHISPER_DOC_API_KEY`).
- **Terminal client**: see its [guide](../terminal_client/README.md).

### Sign-in (optional)

Without OIDC the server accepts only the API key. Sign-in works with any OIDC provider that publishes a discovery document and signs its tokens with RS256; the reference setup uses Authentik.

1. At the provider, create a public client (no secret) that uses PKCE, with the redirect URI `http://localhost:4242/callback` and the scopes `openid profile email offline_access`. In Authentik, that is an OAuth2/OpenID provider of client type *Public*; also pick a **signing key**, or Authentik signs with HS256, which the server refuses.
2. In `.env`, set `OIDC_ISSUER_URL` to the issuer (in Authentik, `https://<host>/application/o/<app-slug>/`) and `OIDC_CLIENT_ID` to the client ID.
3. Build the Flutter app with the same values in `env.json` (see [development](development.md)).

## Configuration

Everything is set in `.env`; `backend/.env.template` documents every variable, including the security limits (bans, flood control, timeouts) and OIDC sign-in.

| Variable | Description | Default |
|---|---|---|
| `ASR_ENGINE` | `whisper` or `parakeet` | `whisper` |
| `MODEL_NAME` | Whisper model, e.g. `small.en`, `large-v3-turbo` (`./setup.sh` sets `small.en` when an install moves to the CPU, unless you chose another model) | `large-v3-turbo` |
| `MODEL_DEVICE` | `cuda` or `cpu` | `cuda` |
| `MODEL_COMPUTE_TYPE` | `int8_float16` on a GPU (same accuracy as `float16`, ~1.1 GB less memory), `int8` on a CPU; a type the device cannot run falls back to one it can | `int8_float16` |
| `API_PORT` | Port the server listens on | `9989` |
| `WHISPER_DOC_API_KEY` | Key for clients without sign-in | none (required) |
| `PARAKEET_ACCELERATOR` | parakeet.cpp device: `CUDA0` (the first GPU) or `CPU`, which also needs the CPU image (`./setup.sh --cpu` sets both) | `CUDA0` |
| `PARAKEET_MAX_AUDIO_SECONDS` | Longest piece sent to Parakeet at once; longer audio is split at quiet points and sent while you speak. `300` (GPU only) sends each dictation whole: 5–6% fewer errors on real long speech, but you wait for the whole decode after release (~2.4 s for 3 minutes), and the GPU's memory peaked ~3.3 GB above idle. On the CPU a long dictation would run past `PARAKEET_REQUEST_TIMEOUT_SECONDS` | `30` |
| `BACKEND_IMAGE_NAME` | Docker image name | `whisperdoc-backend` |
| `ENABLE_FILE_UPLOADS` | `true` accepts audio file uploads at `POST /transcribe`; off, the endpoint answers 404 | `false` |
| `LOG_LEVEL` | `DEBUG`, `INFO` or `SUCCESS` | `INFO` |

## Everyday commands

```bash
docker compose logs -f backend     # follow the server log
docker compose down                # stop
docker compose build backend && docker compose up -d --force-recreate backend   # after an update
```

The model cache lives in `./model-cache`, so restarts don't download again. The Whisper container hands it to its unprivileged user (see the troubleshooting entry below), so deleting it may need `sudo`.

## Troubleshooting

**"No API KEY set" when starting.** `WHISPER_DOC_API_KEY` is empty in `.env`. Run `./setup.sh` (it generates one) or set it by hand.

**A GPU error on `docker compose up`** (Docker can't satisfy the NVIDIA device request). Install and configure the NVIDIA Container Toolkit (see Requirements), or switch to the CPU with `./setup.sh --cpu` or the CPU `.env` lines under Manual setup.

**`bpf_prog_query(BPF_CGROUP_DEVICE) failed: operation not permitted`.** Docker runs rootless, where the NVIDIA Container Toolkit cannot manage device cgroups. Set `no-cgroups = true` under `[nvidia-container-cli]` in `/etc/nvidia-container-runtime/config.toml`, restart Docker (`systemctl --user restart docker`), and rerun `./setup.sh`; until then it uses the CPU. Under rootless Docker the container's users appear on the host shifted into your subordinate ID range.

**"is not supported: WhisperDoc needs an RTX 20 series or newer GPU" or "needs driver 580 or newer".** The GPU or its driver is below the requirements. Update the driver if that is the message; an older GPU runs on the CPU (`./setup.sh --cpu`).

**Files in `model-cache` owned by another user.** The server runs as an unprivileged user (UID 10001) and takes ownership of Whisper's model files at start; `model-cache/parakeet` stays yours. Under rootless Docker the host shows it shifted into your subordinate ID range (110000, say).

**"permission denied" on the Docker socket.** Add yourself to the `docker` group (`sudo usermod -aG docker $USER`), then log out and in.

**"Read-only file system" inside the container.** Expected: the container's root filesystem is read-only by design. Only `/tmp` is writable.

**`/health` takes minutes the first time.** The model is downloading into `./model-cache`. `./setup.sh` waits up to 10 minutes and prints the log if the container stops.
