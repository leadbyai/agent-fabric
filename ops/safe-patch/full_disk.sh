#!/usr/bin/env bash
# full_disk.py in a container of its own: no network, and a file system of 2 MB in its memory that it fills up.
#   ops/safe-patch/full_disk.sh        needs Docker and this repository's history. DOCKER=docker where no sudo is needed
set -euo pipefail
OPS="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE="python@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b"
FORMS="$(mktemp -d)"
trap '[[ -d "$FORMS" ]] && find "$FORMS" -delete' EXIT
python3 -I "$OPS/safe-patch/installed_forms.py" "$FORMS"
${DOCKER:-sudo docker} run --rm --name safe-patch-full-disk --network none --memory 1g --cpus 2 --cpu-shares 128 --read-only \
  --tmpfs /small:size=2m --tmpfs /tmp:size=128m -v "$OPS:/ops:ro" -v "$FORMS:/forms:ro" --entrypoint timeout "$IMAGE" 1200 python3 -I /ops/safe-patch/full_disk.py
