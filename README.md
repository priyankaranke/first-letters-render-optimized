# First Letters canonical CPU rendering

Reusable migration and CPU optimization for the legacy VC3D segment preparation contract. Existing grown XYZ geometry is reused; published Lasagna geometry and review coordinates remain immutable.

## Reusable source and run status

The September 10, 2026 survey is stopped. This repository preserves its accepted implementation and completed measurements for future reuse. Publishing or checking out the code does not resume any jobs.

The companion sources are [optimized inference](https://github.com/priyankaranke/pherc1447-iterative-ink/tree/codex/first-letters-ct-cache-budget/first-letters-ten-20260909/inference), [optimized grow](https://github.com/priyankaranke/first-letters-grow-optimized/tree/codex/grow-throughput), and the [production controller](https://github.com/priyankaranke/first-letters-grow-optimized/tree/codex/production-area-policy/production-policy). This repository supplies the shared `surface_sampling.py` and `volume_sampling.py` modules required by inference.

## Accepted production contract

`geometry_contract = vc3d_legacy_flatboi50_uv20_alignz_v1`

1. Transform a copied source into native group-0 voxel coordinates when `matrix_to_hr` is nonidentity. Preserve invalid sentinels, grid topology and winding. Reject reflected/degenerate transforms.
2. `vc_tifxyz2obj SOURCE surface.obj`.
3. `flatboi surface.obj 50 symmetric_dirichlet` with one PaStiX/OpenMP/BLAS thread and no early stopping. The pinned binary predates `--tol=0`; its unconditional fixed-iteration loop has identical tolerance semantics. Require all 51 recorded energies (initial plus 50 updates) finite.
4. Legacy integer-degree Z alignment, directional UV-to-XYZ scales, full-bounds UV rasterization at step 20. Both UV extrema map to first/last finite raster samples; XYZ remains float32.
5. Native `vc_render_tifxyz -g 0 --scale 1 -n 31 --slice-step 1 --pyramid 0`, ordinary uint8 TIFFs, no quick-TIFF, crop or resize in production.
6. Review MAX uses rendered indices 14–17, physical offsets −1, 0, +1, +2. This is equivalent to indices 31–34 of an odd 65-plane reference. CT preparation reuses the same native TIFFs; it must not resample the mesh with another interpolation or rounding implementation.

Canonical child IDs append `-legacyuv20-v1`. Both case and review metadata retain `legacy_source_case_id`, full `logical_surface_id` ancestry, source geometry hashes, and a new geometry fingerprint. Never transfer polygon XY between changed UV layouts without a verified physical mapping. Existing owner rejections, holds, regrow requests, and scoped approvals remain authoritative.

Before the survey stopped, the coordinator targeted **15–30 cm²**, centered on **22.5 cm²**, with a **15 cm²** qualification floor. These are historical growth settings; the prior growth target is cancelled. Accepted surfaces in that range must not be automatically expanded; larger existing products remain preserved. Size eligibility and growth dispatch belong to the coordinator. The renderer reports actual grown and valid areas and renders the full supplied geometry, without clipping or resizing to a target area. Cache plans, recreation receipts and retention are independent of this size policy. The policy does not change the fixed 50 flatboi iterations, UV step 20, native 31-plane sampling, existing geometry fingerprints, or historical measurements below.

## Runtime and setup

Pinned existing container image ID:
`sha256:bad516f66001abca759454cc43e4fd11e5b19aa55d36bdc2043817291c8083c4`

The verified portable registry reference is `ghcr.io/scrollprize/villa/volume-cartographer@sha256:bad516f66001abca759454cc43e4fd11e5b19aa55d36bdc2043817291c8083c4`. Pull that reference on a new authorized host before running the scripts.

Corresponding upstream VC source snapshot: `ScrollPrize/villa` revision `1e3f4c021f4e53bea3867772ed05f51a7e586a9c`. The container supplies `flatboi`, `vc_tifxyz2obj`, `vc_render_tifxyz`, GCC and their native libraries. Runtime Python used for the accepted comparison: CPython 3.11, NumPy 2.4.6, Pillow; shared sampling imports also require SciPy, requests, and numcodecs. No GPU is used.

Run `RENDER_CPUS=ALLOCATED_CPU_SET scripts/build_runtime.sh` with access to the pinned image. Copy `pipeline/` into the survey pipeline directory, which is the root for relative case and source paths. The runtime build writes the two local shared libraries, which are excluded from Git.

Launch an isolated authorized conversion with the runtime Python:

```sh
taskset -c ALLOCATED_CPU_SET python pipeline/render_surface.py SOURCE_CASE_JSON --canonical-child --ignore-hold
```

Normal production must create `canonical_case(source_case)` as a separate job before invoking the renderer. It respects `engine.json` / `defer_new_renders`. The coordinator supplies the job's CPU affinity (at most four CPUs) and an **explicit** `FIRST_LETTERS_RENDER_CGROUP_PARENT` shared memory slice. CPU numbers do not imply ownership, so borrowed growth CPUs use the same explicit parent. `FIRST_LETTERS_RENDER_MEMORY_GIB` defaults to 10 for the VC subprocess; the shared slice must collectively cover all renderer containers and Python helpers. Set `FIRST_LETTERS_RENDER_CASE_ID` to the immutable case ID so Docker labels `first_letters.case_id` and `first_letters.role=render` support restart adoption. Optimizer runs use their separately reserved cgroup and leave the production parent unset. Do not start multiple unaccounted Docker containers outside the collective cap.

Build the patched renderer using `scripts/build_renderer.sh`, and start the [native CT cache](pipeline/native_ct_cache.md) before rendering. The renderer defaults to `http://127.0.0.1:23980`; `FIRST_LETTERS_CT_CACHE_URL` overrides it. The cache requires an official `volumes.json` allowlist and a separately bounded service allocation. The accepted deployment used four support CPUs, a 4 GiB cgroup memory cap, 12 concurrent downloads and a 128 GB decimal compressed-payload disk cap. Its file cache is charged within that memory cap. It shares exact source/key bytes across registered overlapping consumers and clears payloads after the last claim and reader release.

`canonical_render_dir` points to `rendered-31/00.tif` through `30.tif`. Consumers must compare their dimensions and review MAX against the saved case before binding inference. Orientation-specific model bands and inference aggregation are handled by the inference owner; this repository does not substitute another aggregation algorithm.

## Accepted improvements and measured evidence

On the real PHerc0343 29.31 cm² production source (93,025 vertices, 184,832 faces), the pinned flatboi conversion took 66.002 seconds; original legacy normalization took 13.188 seconds including file output. The ordered C raster candidate took 1.962 seconds for rasterization including the unchanged Python directional-scale calculation, and 3.636 seconds for loading, alignment, rasterization and comparison input reading. The latter omits output writing, so these are not identical timer scopes.

The resulting 418 × 408 × 3 normalized geometry matched **every one of 511,632 float32 values**, including invalid sentinels: zero differing values, maximum absolute difference 0, exact validity mask. `scripts/compare_normalizer.py` reproduces the comparison against an existing canonical raster without regrowing or flattening it again. The C kernel preserves face order and first-finite ownership, and is compiled without fast-math or floating-point contraction. NumPy's original alignment and directional scaling remain unchanged.

The pinned PaStiX 5 library otherwise fails inside a nonzero CPU allocation because it attempts to bind ordinal CPU 0. `pastix_affinity.c` maps that ordinal into the original permitted CPU set, then performs the real affinity syscall. It does not change solver arithmetic, thread counts, or kernel-enforced CPU restrictions. `WANDB_DISABLED=1` avoids an old optional logging loop, without changing geometry.

The native sampling-locality patch is accepted on a real central band from the same surface: **all 4,047,360 uint8 pixels** (31 × 16 × 8160) matched the pinned renderer exactly, with maximum difference 0. The pinned baseline took 20.256 seconds and 128-column batching took 10.241 seconds (1.98× for this bounded band). This includes startup and remote metadata; it is not a whole-job or aggregate-throughput claim. Full-band geometry and normals are generated identically; the patch only narrows `readMultiSlice` calls, preserving native interpolation and uint8 truncation.

The initial full baseline was interrupted with authorization after excessive remote prefetching. Its partial TIFF bytes and all completed geometry remain preserved; it did not produce a completed 31-plane output and is not counted as a successful timing run. A 15-second sample of that real process found substantial HTTP/TLS/network-copy work and only approximately 6% of samples in the scalar sampling loop itself.

`patches/native-sampling-locality.patch` additionally implements `--chunk-plan-output`, which computes a conservative chunk set from **all** native VC-generated points and normals in 16 × 16 pixel cells, including both slab endpoints and a trilinear halo. It never uses a full-volume/full-surface 3D bounding box or sparse extrema probes. The 31 × 8360 × 8160 first production canvas needs 3,801 native 128³ chunks; planning took approximately six seconds including startup/remote metadata and downloaded no CT payloads. `--chunks-already-staged` suppresses speculative prefetch while preserving actual blocking sample reads.

The first full cache-backed render completed successfully on four Linux/AArch64 CPUs. Durable staging downloaded 7,730,102,272 original compressed bytes across all 3,801 planned chunks in **51.096 seconds**. Reusing those protected chunks after a metadata-discovery compatibility fix took 0.032 seconds. Native rendering then took **40.508 seconds** including process/container startup (35 seconds in the native band loop), producing all 31 ordinary uint8 TIFFs at 8360 × 8160. The full output's existing central reference band again matched **all 4,047,360 pixels exactly**, across all 31 planes. This establishes the cache/locality path's native radiometry on the decisive real band; it is not a claim of comparing every full-canvas pixel against a completed baseline.

Each complete TIFF and its directory were fsynced before the renderer released its cache claim. The first release removed all 7.73 GB of payloads because no other consumers remained; source metadata, the canonical key plan and content hashes remained available for verified recreation. The cache recorded zero OOM events under its 4 GiB cap. Upstream errors, unexpected format discovery, unplanned reads and truncated transfers fail explicitly; only an actual origin 404 has sparse-fill semantics. Full-job speedup is not quantified because the original full baseline never completed, and the component timings were obtained across an interrupted integration run.

Use `scripts/build_renderer.sh` against a clean pinned VC source snapshot to apply the patch and build only the CLI target. `scripts/compare_render_band.py` reproduces the bounded pixel comparison. Both crop width and height must be specified: the pinned CLI ignores a crop when either is zero.

## Retention and limits

Keep native grown XYZ, normalized XYZ, flattened OBJ/UV topology, source IDs and transforms, validity, recipe/code identity, review decisions and model-output bindings. This repository intentionally contains no CT chunks, meshes, checkpoints, inference outputs, access tokens or private host credentials. Production source immutability and review authorization are responsibilities of the coordinator. The initial exact accelerator evidence is one real production mesh on the pinned Linux/AArch64 runtime; it does not certify different NumPy/compiler/backend combinations automatically.
