#!/usr/bin/env bash
set -euo pipefail
RENDER_ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${RENDER_CPUS:?Set the allocated CPU set, e.g. 44-47}"
RENDER_IMAGE=sha256:bad516f66001abca759454cc43e4fd11e5b19aa55d36bdc2043817291c8083c4
docker run --rm --cpuset-cpus "$RENDER_CPUS" --cpus 1 --memory 2g --memory-swap 2g \
  --user "$(id -u):$(id -g)" -v "$RENDER_ROOT/pipeline/render-runtime:/work" \
  --entrypoint /bin/bash "$RENDER_IMAGE" -lc \
  'cc -O2 -fPIC -shared /work/pastix_affinity.c -o /work/libpastix_affinity.so -ldl && cc -O2 -ffp-contract=off -fno-fast-math -fPIC -shared /work/legacy_uv_raster.c -o /work/liblegacy_uv_raster.so -lm'
