#!/bin/bash
# WhisperDoc Setup Script
# Prepares .env, picks the ASR engine and CPU or GPU mode, then builds and
# starts the backend in Docker and waits until it reports healthy.
# Run ./setup.sh --help for the flags that make it non-interactive.

set -euo pipefail

# Color codes
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

ENV_FILE=".env"
# The supported GPU floor: parakeet.cpp's image is CUDA 13, which needs a
# Turing or newer GPU (compute capability 7.5: RTX 20 series and later) and
# NVIDIA driver 580 or newer. Older GPUs (GTX 10xx and before) run on the CPU.
MIN_GPU_ARCH=75
MIN_DRIVER_MAJOR=580
CPU_COMPOSE_FILE="docker-compose.yml:docker-compose.cpu.yml"
# The first start downloads the Whisper model before /health answers.
HEALTH_TIMEOUT_SECONDS=600

# Empty means "ask or detect"; flags fill them in.
ENGINE=""
DEVICE=""
DEV_ENV=""
UPLOADS=false
FRESH_ENV=false
ASSUME_YES=false

step() { echo -e "\n${YELLOW}[STEP $1]${NC} $2"; }
ok() { echo -e "${GREEN}[OK]${NC} $*"; }
info() { echo -e "${YELLOW}[INFO]${NC} $*"; }
warn() { echo -e "${RED}[WARN]${NC} $*"; }
die() {
    echo -e "${RED}[ERROR]${NC} $*" >&2
    exit 1
}

usage() {
    cat <<'EOF'
Usage: ./setup.sh [options]

Prepares .env, then builds and starts the WhisperDoc backend in Docker and
waits for http://localhost:<API_PORT>/health. Without options it asks.

  --engine whisper|parakeet  ASR engine (default: ask, keeping .env's ASR_ENGINE)
  --cpu                      Run on the CPU (Parakeet by default on a new install)
  --gpu                      Run on an NVIDIA GPU (default: auto-detect)
  --uploads                  Also accept audio file uploads (POST /transcribe); off by default
  --dev                      Also sync the local backend dev environment (uv)
  -y, --yes                  Build and start without asking; skip all prompts
  -h, --help                 Show this help
EOF
}

parse_args() {
    while (($#)); do
        case "$1" in
            --engine)
                (($# >= 2)) || die "--engine needs a value: whisper or parakeet."
                ENGINE="$2"
                shift
                ;;
            --engine=*) ENGINE="${1#*=}" ;;
            --cpu) DEVICE="cpu" ;;
            --gpu) DEVICE="gpu" ;;
            --uploads) UPLOADS=true ;;
            --dev) DEV_ENV=true ;;
            -y | --yes) ASSUME_YES=true ;;
            -h | --help)
                usage
                exit 0
                ;;
            *) die "Unknown option: $1 (see ./setup.sh --help)" ;;
        esac
        shift
    done
    case "$ENGINE" in
        "" | whisper | parakeet) ;;
        *) die "Unsupported engine '$ENGINE'. Choose whisper or parakeet." ;;
    esac
}

# Reads one answer into REPLY. --yes or a closed stdin leaves it empty, which
# every prompt treats as its default.
ask() {
    REPLY=""
    if [[ "$ASSUME_YES" == false ]]; then
        read -r -p "$1" REPLY || true
    fi
}

confirm() {
    ask "$1 (y/N): "
    [[ "$REPLY" =~ ^[Yy] ]]
}

# --- .env helpers (values are never echoed) ---
env_value() {
    local value
    value=$(sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1)
    value="${value%$'\r'}"
    value="${value#[\"\']}"
    printf '%s' "${value%[\"\']}"
}

set_env_key() {
    local key="$1"
    local value="$2"

    if grep -q "^${key}=" "$ENV_FILE"; then
        sed -i "s|^${key}=.*|${key}=${value}|" "$ENV_FILE"
    else
        printf '\n%s=%s\n' "$key" "$value" >>"$ENV_FILE"
    fi
}

unset_env_key() {
    sed -i "/^$1=/d" "$ENV_FILE"
}

# --- Steps ---
check_docker() {
    step 1 "Checking Docker..."
    command -v docker &>/dev/null ||
        die "Docker could not be found. Install Docker Engine: https://docs.docker.com/engine/install/"
    docker compose version &>/dev/null ||
        die "The Docker Compose plugin is missing. Install it: https://docs.docker.com/compose/install/linux/"
    docker info &>/dev/null ||
        die "Cannot reach the Docker daemon. Start Docker; on 'permission denied', run: sudo usermod -aG docker \$USER (then log out and back in)."
    command -v curl &>/dev/null || die "curl could not be found. Install it, e.g.: sudo apt install curl"
    ok "Docker and Docker Compose $(docker compose version --short) are available."
}

ensure_env_file() {
    step 2 "Setting up the .env file..."
    if [[ -f "$ENV_FILE" ]]; then
        ok ".env already exists; keeping your settings."
        sync_version
    else
        [[ -f backend/.env.template ]] || die "backend/.env.template not found!"
        cp backend/.env.template "$ENV_FILE"
        FRESH_ENV=true
        ok "Created .env from backend/.env.template."
    fi
    chmod 600 "$ENV_FILE"
    ensure_api_key
}

# The version is the code's, not a setting: an .env copied from an older
# template would keep tagging the image and reporting the old version.
sync_version() {
    local version
    version=$(ENV_FILE=backend/.env.template env_value WHISPER_DOC_VERSION)
    [[ "$(env_value WHISPER_DOC_VERSION)" == "$version" ]] && return
    set_env_key WHISPER_DOC_VERSION "$version"
    ok "WHISPER_DOC_VERSION set to $version."
}

ensure_api_key() {
    if [[ -n "$(env_value WHISPER_DOC_API_KEY)" ]]; then
        ok "WHISPER_DOC_API_KEY is already set in .env."
        return
    fi
    # 32 random bytes as 64 hex characters, written straight into .env.
    set_env_key WHISPER_DOC_API_KEY "$(od -An -vtx1 -N32 /dev/urandom | tr -d ' \n')"
    ok "Generated a random WHISPER_DOC_API_KEY in .env (permissions: 600)."
    echo "  Clients authenticate with it. Show it with: grep WHISPER_DOC_API_KEY .env"
}

nvidia_toolkit_installed() {
    command -v nvidia-ctk &>/dev/null || command -v nvidia-container-runtime-hook &>/dev/null
}

choose_device() {
    step 3 "Choosing CPU or GPU..."
    local unsupported=""
    if [[ "$DEVICE" != "cpu" ]] && nvidia-smi &>/dev/null; then
        unsupported=$(gpu_unsupported_reason)
    fi
    if [[ -n "$DEVICE" ]]; then
        [[ -z "$unsupported" ]] || die "${unsupported}. Use --cpu to run on the CPU."
        info "Using the ${DEVICE^^} as requested."
    elif ! nvidia-smi &>/dev/null; then
        DEVICE="cpu"
        info "No NVIDIA GPU detected: transcribing on the CPU."
    elif [[ -n "$unsupported" ]]; then
        DEVICE="cpu"
        warn "${unsupported}."
        echo "  Transcribing on the CPU instead."
    elif ! nvidia_toolkit_installed; then
        DEVICE="cpu"
        warn "NVIDIA GPU found, but Docker cannot use it without the NVIDIA Container Toolkit."
        echo "  Install: https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html"
        echo "  Then run: sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker"
        echo "  and rerun ./setup.sh. Using the CPU for now."
    elif ! gpu_containers_work; then
        DEVICE="cpu"
        echo "  Using the CPU for now; rerun ./setup.sh once a GPU container starts."
    else
        DEVICE="gpu"
        ok "NVIDIA GPU and Container Toolkit detected: transcribing on the GPU (--cpu overrides)."
    fi
    local previous
    previous=$(env_value MODEL_DEVICE)
    previous="${previous/cuda/gpu}"
    if [[ -n "$previous" && "$previous" != "$DEVICE" ]]; then
        info "This install ran on the ${previous^^} before; switching to the ${DEVICE^^}."
        echo "  Models and settings you chose yourself are kept."
    fi
}

# Why the GPU is below the supported floor (MIN_GPU_ARCH, MIN_DRIVER_MAJOR),
# or nothing when it meets it. Anything nvidia-smi can't report counts as
# unsupported: drivers older than R510 don't know the compute_cap field and
# reject the whole query, and those are the GPUs this check exists for.
gpu_unsupported_reason() {
    local name cc driver
    IFS=, read -r name cc driver < <(nvidia-smi --query-gpu=name,compute_cap,driver_version \
        --format=csv,noheader -i "${CUDA_VISIBLE_DEVICES:-0}" 2>/dev/null | head -n 1)
    cc="${cc// /}"
    driver="${driver// /}"
    if [[ ! "$cc" =~ ^[0-9]+\.[0-9]+$ || ! "$driver" =~ ^[0-9]+(\.[0-9]+)*$ ]]; then
        echo "nvidia-smi could not report the GPU's compute capability and driver version, so the driver is likely older than ${MIN_DRIVER_MAJOR}: WhisperDoc needs an RTX 20 series or newer GPU on driver ${MIN_DRIVER_MAJOR} or newer"
    elif ((${cc/./} < MIN_GPU_ARCH)); then
        echo "The ${name} (compute capability ${cc}) is not supported: WhisperDoc needs an RTX 20 series or newer GPU (Turing, compute capability 7.5+)"
    elif ((${driver%%.*} < MIN_DRIVER_MAJOR)); then
        echo "NVIDIA driver ${driver} is not supported: WhisperDoc needs driver ${MIN_DRIVER_MAJOR} or newer"
    fi
}

# An installed toolkit can still fail to attach the GPU (rootless Docker
# without no-cgroups fails with "bpf_prog_query ... operation not permitted"),
# and Compose would then fail at start. A throwaway GPU container finds out now.
gpu_containers_work() {
    local output probe="busybox:1.37"
    # Pulled first, so an offline host or a rate limit isn't mistaken for a
    # GPU problem.
    if ! docker image inspect "$probe" &>/dev/null && ! docker pull -q "$probe" &>/dev/null; then
        warn "Could not pull ${probe} to test a GPU container (offline, or Docker Hub refused it)."
        echo "  Rerun with --gpu to use the GPU without the test, or connect and rerun ./setup.sh."
        return 1
    fi
    if output=$(docker run --rm --gpus all "$probe" true 2>&1); then
        return 0
    fi
    warn "NVIDIA GPU and Container Toolkit found, but Docker cannot start a GPU container:"
    echo "  $({ grep -m 1 'nvidia-container-cli' <<<"$output" || grep -m 1 -i 'error' <<<"$output"; } | cut -c 1-300)"
    local security
    security=$(docker info --format '{{.SecurityOptions}}' 2>/dev/null || true)
    if [[ "$security" == *rootless* ]]; then
        echo "  Docker is rootless: set 'no-cgroups = true' under [nvidia-container-cli] in"
        echo "  /etc/nvidia-container-runtime/config.toml, then restart Docker (systemctl --user restart docker)."
    else
        echo "  Reconfigure the toolkit: sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker"
    fi
    return 1
}

choose_engine() {
    step 4 "Choosing the ASR engine..."
    local current
    current=$(env_value ASR_ENGINE)
    if [[ "$current" != "whisper" && "$current" != "parakeet" ]]; then
        warn "Unsupported ASR_ENGINE='$current' in .env. Falling back to 'whisper'."
        current="whisper"
    fi

    # A new install on the CPU defaults to Parakeet: about 3x faster than
    # Whisper's turbo model there, and the most accurate English engine.
    if [[ "$FRESH_ENV" == true && "$DEVICE" == "cpu" ]]; then
        current="parakeet"
    fi
    if [[ -z "$ENGINE" ]]; then
        prompt_engine "$current"
    fi
    ok "Engine: ${CYAN}${ENGINE}${NC}"
}

prompt_engine() {
    echo "Which backend engine would you like to run?"
    echo -e "  ${CYAN}1)${NC} Whisper (faster-whisper)"
    echo -e "  ${CYAN}2)${NC} Parakeet (parakeet.cpp, English only; the fastest and most accurate, on a GPU or the CPU)"
    ask "Selection (1-2, Enter keeps ${1}): "
    case "$REPLY" in
        1) ENGINE="whisper" ;;
        2) ENGINE="parakeet" ;;
        *) ENGINE="$1" ;;
    esac
}

write_settings() {
    set_env_key ASR_ENGINE "$ENGINE"
    # Literal ${ASR_ENGINE}: Compose interpolates it, so the parakeet profile
    # follows the engine choice and the two can never disagree.
    # shellcheck disable=SC2016
    set_env_key COMPOSE_PROFILES '${ASR_ENGINE}'

    if [[ "$DEVICE" == "cpu" ]]; then
        # Compose reads COMPOSE_FILE from .env, so plain `docker compose`
        # commands keep the CPU override.
        set_env_key COMPOSE_FILE "$CPU_COMPOSE_FILE"
        set_model_device WHISPER_CPU WHISPER_GPU
    else
        if [[ "$(env_value COMPOSE_FILE)" == "$CPU_COMPOSE_FILE" ]]; then
            unset_env_key COMPOSE_FILE
        fi
        set_model_device WHISPER_GPU WHISPER_CPU
    fi
    if [[ "$ENGINE" == "parakeet" ]]; then
        set_parakeet_device "$DEVICE"
    fi
    ok "Saved ASR_ENGINE=${ENGINE} and MODEL_DEVICE=$(env_value MODEL_DEVICE) to .env."
    if [[ "$UPLOADS" == true ]]; then
        set_env_key ENABLE_FILE_UPLOADS true
        ok "File uploads (POST /transcribe) turned on in .env."
    fi
}

# Whisper's defaults per device: device, compute type, model, beam. On the
# CPU, small.en with beam 1 answers in seconds on a 4-core laptop at an
# accuracy in the range of Windows voice typing's engine
# (docs/benchmarks/local_engines.md).
WHISPER_GPU=(cuda int8_float16 large-v3-turbo 3)
WHISPER_CPU=(cpu int8 small.en 1)

# Moves Whisper to a device (the name of its defaults array; the other
# device's array second). Each setting changes only while it still holds the
# other device's default, so a model or beam you chose survives any switch,
# including one forced by a GPU that was briefly unusable.
set_model_device() {
    local -n target=$1 other=$2
    [[ "$(env_value MODEL_DEVICE)" == "${target[0]}" ]] && return
    set_env_key MODEL_DEVICE "${target[0]}"
    replace_default MODEL_COMPUTE_TYPE "${other[1]}" "${target[1]}"
    replace_default MODEL_NAME "${other[2]}" "${target[2]}"
    replace_default WHISPER_BEAM_SIZE "${other[3]}" "${target[3]}"
}

# Sets key to new if it is empty or still holds old (the other device's default).
replace_default() {
    local current
    current=$(env_value "$1")
    if [[ -z "$current" || "$current" == "$2" ]]; then
        set_env_key "$1" "$3"
    fi
}

prepare_local_files() {
    step 5 "Preparing local files..."
    local dir
    # model-cache/parakeet is created here, as you: the Whisper container
    # takes over the rest of model-cache, and Parakeet is provisioned into it.
    for dir in "assets/recordings" "model-cache" "model-cache/parakeet"; do
        if [[ ! -d "$dir" ]]; then
            mkdir -p "$dir"
            ok "Created $dir directory."
        fi
    done
    if [[ "$ENGINE" == "parakeet" ]]; then
        provision_parakeet
    fi
    setup_dev_env
}

# Provisions the model file the sidecar will load: the manifest variant whose
# file PARAKEET_MODEL_FILE names, or the device's default for any other name.
provision_parakeet() {
    local model variant
    model=$(env_value PARAKEET_MODEL_FILE)
    if [[ "$model" == "$(manifest_model q8_0)" ]]; then
        variant="q8_0"
    elif [[ "$model" == "$(manifest_model f16)" ]]; then
        variant="f16"
    elif [[ "$(env_value PARAKEET_ACCELERATOR)" == "CPU" ]]; then
        variant="q8_0"
    else
        variant="f16"
    fi
    echo -e "${CYAN}[MODEL]${NC} Provisioning the digest-verified Parakeet model (${variant})..."
    python3 backend/tools/provision_parakeet.py --variant "$variant"
}

# parakeet.cpp's image, device and model for the GPU or the CPU (the 8-bit
# model: the same speed as f16 on a CPU in 70% of the memory).
# - An official parakeet.cpp image always follows the manifest, so an older
#   pin copied from an earlier template is upgraded and a device change swaps
#   the GPU and CPU builds. A custom image is left alone.
# - The accelerator and model change only on a device change, and the model
#   only while it still holds the other device's default.
set_parakeet_device() {
    command -v python3 &>/dev/null || die "python3 is needed for the Parakeet engine (it reads the model manifest)."
    local image accelerator model other_model current
    if [[ "$1" == "cpu" ]]; then
        image=$(manifest_image cpu_runtime_image)
        model=$(manifest_model q8_0)
        other_model=$(manifest_model f16)
    else
        image=$(manifest_image runtime_image)
        model=$(manifest_model f16)
        other_model=$(manifest_model q8_0)
    fi
    current=$(env_value PARAKEET_IMAGE)
    if [[ "$current" != "$image" && ( -z "$current" || "$current" == "${image%@*}@"* ) ]]; then
        set_env_key PARAKEET_IMAGE "$image"
    fi
    accelerator=$(env_value PARAKEET_ACCELERATOR)
    if [[ "$1" == "cpu" && "$accelerator" != "CPU" ]]; then
        set_env_key PARAKEET_ACCELERATOR CPU
        replace_default PARAKEET_MODEL_FILE "$other_model" "$model"
    elif [[ "$1" == "gpu" && "$accelerator" == "CPU" ]]; then
        set_env_key PARAKEET_ACCELERATOR CUDA0
        replace_default PARAKEET_MODEL_FILE "$other_model" "$model"
    fi
}

manifest_image() {  # manifest key -> image@digest
    python3 -c 'import json, sys; i = json.load(open(sys.argv[1]))[sys.argv[2]]; print(i["reference"].rsplit(":", 1)[0] + "@" + i["digest"])' \
        backend/engine/parakeet_manifest.json "$1"
}

manifest_model() {  # variant -> model file name
    python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["models"][sys.argv[2]]["filename"])' \
        backend/engine/parakeet_manifest.json "$1"
}

setup_dev_env() {
    if [[ -z "$DEV_ENV" ]] &&
        confirm "Also set up the local backend dev environment with uv (only for backend development)?"; then
        DEV_ENV=true
    fi
    if [[ "$DEV_ENV" != true ]]; then
        info "Skipping the local dev environment; Docker installs the backend's dependencies."
        return
    fi
    ensure_uv
    echo -e "${CYAN}[UV]${NC} Syncing backend dev environment for: ${ENGINE}"
    if [[ "$ENGINE" == "parakeet" ]]; then
        (cd backend && uv sync --group dev)
    else
        (cd backend && uv sync --group dev --extra whisper)
    fi
    ok "Backend dev environment ready in backend/.venv."
}

ensure_uv() {
    if command -v uv &>/dev/null; then
        return
    fi
    info "Installing uv with its official installer (https://docs.astral.sh/uv/)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
    command -v uv &>/dev/null ||
        die "uv could not be installed. Install it manually: https://docs.astral.sh/uv/getting-started/installation/"
}

# --- Build & Launch ---
# The shell overrides .env, as it does for Compose.
api_port() {
    local port="${API_PORT:-$(env_value API_PORT)}"
    printf '%s' "${port:-9989}"
}

validate_compose() {
    docker compose config --quiet ||
        die "Docker Compose rejected the configuration above (the CPU override needs Compose 2.24 or newer)."
}

build_and_start() {
    step 6 "Build and start the backend? (Engine: ${CYAN}${ENGINE}${NC}, ${DEVICE^^})"
    echo "  This will run: docker compose build backend && docker compose up -d backend"
    if [[ "$ASSUME_YES" != true ]] && ! confirm "Proceed?"; then
        print_next_steps
        return
    fi
    echo -e "${YELLOW}[BUILD]${NC} Building image (Dockerfile.${ENGINE})..."
    docker compose build backend
    echo -e "${YELLOW}[START]${NC} Starting backend service..."
    docker compose up -d backend
    wait_for_health
    print_success
}

# True once the backend container has stopped or restarted.
backend_crashed() {
    local id
    id=$(docker compose ps -aq backend)
    [[ -z "$id" || "$(docker inspect -f '{{.State.Status}} {{.RestartCount}}' "$id")" != "running 0" ]]
}

wait_for_health() {
    local url started="$SECONDS"
    url="http://127.0.0.1:$(api_port)/health"
    echo -e "${YELLOW}[WAIT]${NC} Waiting for ${url} (the first start downloads the model; up to $((HEALTH_TIMEOUT_SECONDS / 60)) min)..."
    while ((SECONDS - started < HEALTH_TIMEOUT_SECONDS)); do
        if curl -fsS --max-time 5 "$url" &>/dev/null; then
            ok "Backend is healthy after $((SECONDS - started))s."
            return
        fi
        if backend_crashed; then
            break
        fi
        sleep 5
    done
    echo -e "${RED}[ERROR]${NC} The backend did not become healthy. Last log lines:" >&2
    docker compose logs --tail 40 backend >&2 || true
    exit 1
}

print_success() {
    local port
    port=$(api_port)
    echo ""
    echo -e "${GREEN}Setup complete!${NC}"
    echo "--------------------"
    echo "  Health:  curl http://localhost:${port}/health"
    echo "  API key: WHISPER_DOC_API_KEY in .env (grep WHISPER_DOC_API_KEY .env)"
    echo "  Logs:    docker compose logs -f backend"
    echo "  Stop:    docker compose down"
}

print_next_steps() {
    echo ""
    echo -e "${GREEN}Setup complete!${NC}"
    echo "--------------------"
    echo -e "${YELLOW}Next Steps:${NC}"
    echo "  1. (Optional) Review .env, e.g. MODEL_NAME: nano .env"
    echo "  2. Build and start the backend:"
    echo "     docker compose build backend && docker compose up -d backend"
    echo "  3. Check it:"
    echo "     docker compose logs -f backend"
    echo "     curl http://localhost:$(api_port)/health"
}

main() {
    parse_args "$@"
    echo -e "${GREEN}WhisperDoc Setup Script${NC}"
    echo "=========================="
    # Resolve repo root so the script works even when invoked from another directory.
    cd "$(dirname "${BASH_SOURCE[0]}")"

    check_docker
    ensure_env_file
    choose_device
    choose_engine
    write_settings
    prepare_local_files
    validate_compose
    build_and_start
}

main "$@"
