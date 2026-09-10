# First Letters canonical CPU rendering

Reusable migration and CPU optimization for the legacy VC3D segment preparation contract. Existing grown XYZ geometry is reused; published Lasagna geometry and review coordinates remain immutable.

## Accepted production contract

`geometry_contract = vc3d_legacy_flatboi50_uv20_alignz_v1`

1. Transform a copied source into native group-0 voxel coordinates when `matrix_to_hr` is nonidentity. Preserve invalid sentinels, grid topology and winding. Reject reflected/degenerate transforms.
2. `vc_tifxyz2obj SOURCE surface.obj`.
3. `flatboi surface.obj 50 symmetric_dirichlet` with one PaStiX/OpenMP/BLAS thread and no early stopping. The pinned binary predates `--tol=0`; its unconditional fixed-iteration loop has identical tolerance semantics. Require all 51 recorded energies (initial plus 50 updates) finite.
4. Legacy integer-degree Z alignment, directional UV-to-XYZ scales, full-bounds UV rasterization at step 20. Both UV extrema map to first/last finite raster samples; XYZ remains float32.
5. Native `vc_render_tifxyz -g 0 --scale 1 -n 31 --slice-step 1 --pyramid 0`, ordinary uint8 TIFFs, no quick-TIFF, crop or resize in production.
6. Review MAX uses rendered indices 14–17, physical offsets −1, 0, +1, +2. This is equivalent to indices 31–34 of an odd 65-plane reference. CT preparation reuses the same native TIFFs; it must not resample the mesh with another interpolation or rounding implementation.

Canonical child IDs append `-legacyuv20-v1`. Both case and review metadata retain `legacy_source_case_id`, full `logical_surface_id` ancestry, source geometry hashes, and a new geometry fingerprint. Never transfer polygon XY between changed UV layouts without a verified physical mapping. Existing owner rejections, holds, regrow requests, and scoped approvals remain authoritative.

## Runtime and setup

Pinned existing container:
`sha256:bad516f66001abca759454cc43e4fd11e5b19aa55d36bdc2043817291c8083c4`

Corresponding upstream VC source snapshot: `ScrollPrize/villa` revision `1e3f4c021f4e53bea3867772ed05f51a7e586a9c`. The container supplies `flatboi`, `vc_tifxyz2obj`, `vc_render_tifxyz`, GCC and their native libraries. Runtime Python used for the accepted comparison: CPython 3.11, NumPy 2.4.6, Pillow; shared sampling imports also require SciPy, requests, and numcodecs. No GPU is used.

Run `RENDER_CPUS=ALLOCATED_CPU_SET scripts/build_runtime.sh` with access to the pinned image. Copy `pipeline/` into the survey pipeline directory, which is the root for relative case and source paths. The runtime build writes the two local shared libraries, which are excluded from Git.

Launch an isolated authorized conversion with the runtime Python:

```sh
taskset -c ALLOCATED_CPU_SET python pipeline/render_surface.py SOURCE_CASE_JSON --canonical-child --ignore-hold
```

Normal production must create `canonical_case(source_case)` as a separate job before invoking the renderer. It respects `engine.json` / `defer_new_renders`. The coordinator supplies the job's CPU affinity (at most four CPUs) and an **explicit** `FIRST_LETTERS_RENDER_CGROUP_PARENT` shared memory slice. CPU numbers do not imply ownership, so borrowed growth CPUs use the same explicit parent. `FIRST_LETTERS_RENDER_MEMORY_GIB` defaults to 10 for the VC subprocess; the shared slice must collectively cover all renderer containers and Python helpers. Optimizer runs use their separately reserved cgroup and leave the production parent unset. Do not start multiple unaccounted Docker containers outside the collective cap.

`canonical_render_dir` points to `rendered-31/00.tif` through `30.tif`. Consumers must compare their dimensions and review MAX against the saved case before binding inference. Orientation-specific model bands and inference aggregation are handled by the inference owner; this repository does not substitute another aggregation algorithm.

## Accepted improvements and measured evidence

On the real PHerc0343 29.31 cm² production source (93,025 vertices, 184,832 faces), the pinned flatboi conversion took 66.002 seconds; original legacy normalization took 13.188 seconds including file output. The ordered C raster candidate took 1.962 seconds for rasterization including the unchanged Python directional-scale calculation, and 3.636 seconds for loading, alignment, rasterization and comparison input reading. The latter omits output writing, so these are not identical timer scopes.

The resulting 418 × 408 × 3 normalized geometry matched **every one of 511,632 float32 values**, including invalid sentinels: zero differing values, maximum absolute difference 0, exact validity mask. `scripts/compare_normalizer.py` reproduces the comparison against an existing canonical raster without regrowing or flattening it again. The C kernel preserves face order and first-finite ownership, and is compiled without fast-math or floating-point contraction. NumPy's original alignment and directional scaling remain unchanged.

The pinned PaStiX 5 library otherwise fails inside a nonzero CPU allocation because it attempts to bind ordinal CPU 0. `pastix_affinity.c` maps that ordinal into the original permitted CPU set, then performs the real affinity syscall. It does not change solver arithmetic, thread counts, or kernel-enforced CPU restrictions. `WANDB_DISABLED=1` avoids an old optional logging loop, without changing geometry.

The first complete canonical 31-plane render is still running. A 15-second sample of the real process found substantial HTTP/TLS/network-copy work and only approximately 6% of samples in the scalar sampling loop itself; worker state was predominantly remote-I/O waiting. An experimental sampling-locality patch is present under `patches/` but is **not accepted or enabled in production** yet. It preserves full-band geometry generation and partitions only sample/prefetch calls into narrower column blocks. It still needs native uint8 pixel equality evidence and measured throughput before adoption. No end-to-end speedup is claimed yet.

## Retention and limits

Keep native grown XYZ, normalized XYZ, flattened OBJ/UV topology, source IDs and transforms, validity, recipe/code identity, review decisions and model-output bindings. This repository intentionally contains no CT chunks, meshes, checkpoints, inference outputs, access tokens or private host credentials. Production source immutability and review authorization are responsibilities of the coordinator. The initial exact accelerator evidence is one real production mesh on the pinned Linux/AArch64 runtime; it does not certify different NumPy/compiler/backend combinations automatically.
