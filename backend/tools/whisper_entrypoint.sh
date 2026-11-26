#!/bin/sh
# Runs the Whisper API as the unprivileged whisperdoc user.
#
# Compose bind-mounts ./model-cache, which Docker creates root-owned on first
# start and which images before v3.4 filled as root. Root hands Whisper's part
# of it to whisperdoc, then drops every privilege before the server starts.
# parakeet/ stays with the host user, who provisions Parakeet's model into it
# (backend/tools/provision_parakeet.py) and could not create it once the cache
# belongs to whisperdoc, so it is created first, owned like the cache was.
#
# Some mounts refuse root's chown (NFS with root_squash, WSL /mnt/c without
# the metadata option). That is fine when the cache is writable anyway, so a
# refused chown only stops the start when whisperdoc cannot write the cache.
set -eu

cache=/app/model-cache
if [ "$(id -u)" = 0 ]; then
    if [ ! -e "$cache/parakeet" ]; then
        owner=$(stat -c %u:%g "$cache")
        mkdir "$cache/parakeet" 2>/dev/null && chown "$owner" "$cache/parakeet" 2>/dev/null || true
    fi
    find "$cache" -path "$cache/parakeet" -prune \
        -o ! -user whisperdoc -exec chown -h whisperdoc:whisperdoc {} + 2>/dev/null || true
    if ! setpriv --reuid=whisperdoc --regid=whisperdoc --clear-groups -- test -w "$cache"; then
        echo "whisper_entrypoint: $cache is not writable by uid $(id -u whisperdoc), and this mount refused chown." >&2
        echo "  Make ./model-cache writable for that uid (or mount it with ownership support) and restart." >&2
        exit 1
    fi
    exec setpriv --reuid=whisperdoc --regid=whisperdoc --clear-groups \
        --inh-caps=-all --bounding-set=-all -- "$@"
fi
exec "$@"
