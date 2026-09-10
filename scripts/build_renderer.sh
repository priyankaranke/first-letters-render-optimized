#!/usr/bin/env bash
set -euo pipefail
RENDER_ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${RENDER_CPUS:?Set the allocated CPU set}"
: "${VC_SOURCE_ROOT:?Set a clean pinned VC source checkout root containing volume-cartographer}"
# Source snapshot: ScrollPrize/villa 1e3f4c021f4e53bea3867772ed05f51a7e586a9c.
# A configured build cache from the same source/compiler can be reused.
cd "$VC_SOURCE_ROOT"
patch -p1 < "$RENDER_ROOT/patches/native-sampling-locality.patch"
docker run --rm --cpuset-cpus "$RENDER_CPUS" --cpus 2 --memory 16g --memory-swap 16g \
  -v "$VC_SOURCE_ROOT:/opt/grow" --entrypoint /bin/bash \
  sha256:bad516f66001abca759454cc43e4fd11e5b19aa55d36bdc2043817291c8083c4 -lc \
  'cmake -S /opt/grow/volume-cartographer -B /opt/grow/build -G Ninja -DCMAKE_BUILD_TYPE=Release -DVC_USE_OPENMP=ON -DVC_WITH_CUDA_SPARSE=OFF -DVC_USE_PCH=OFF -DVC_BUILD_TESTS=OFF && cmake --build /opt/grow/build --target vc_render_tifxyz -j2'
cp "$VC_SOURCE_ROOT/build/bin/vc_render_tifxyz" "$RENDER_ROOT/pipeline/render-runtime/vc_render_tifxyz"
