# Native compressed CT cache

`native_ct_cache.py` is a standard-library localhost service. It stores the
original compressed HTTP chunk bytes and never decodes CT arrays or creates
fill values. The renderer owns the exact conservative native chunk plan.

Launch under the separately approved CPU/memory unit, after checking port 23980:

```sh
python native_ct_cache.py \
  --root /path/to/native-ct-cache \
  --volumes /path/to/pipeline/volumes.json \
  --port 23980 --capacity-bytes 128000000000 --downloads 12
```

The allowed sources are exactly the `volume_url` entries in `volumes.json`.
Registration retrieves root metadata and every dataset's declared `.zarray`
and optional attributes. The source key hashes the official URL and exact
metadata byte hashes/statuses. Metadata for all declared pyramid groups is
served unchanged. Chunk data is restricted to in-bounds, explicitly claimed
native group 0 keys; slash and dot requests canonicalize to its declared
`dimension_separator`.

VC may probe root or declared-group `zarr.json` with HEAD before opening v2.
These discovery probes lazily fetch the origin and retain only a genuine404,
without changing the pinned v2 identity or existing downloaded bytes. An
unexpected200 returns409 and requires a new source identity/policy; it is never
silently exposed as a different sampling format.

```python
from native_ct_cache import CacheClient

cache = CacheClient("http://127.0.0.1:23980")
source = cache.register_source(volume["volume_url"])
cache.claim(source["source_key"], case_id, native_chunk_keys)
result = cache.prefetch(case_id)  # Waits for durable bytes or explicit failure.
proxy_root = cache.base + "/" + source["source_key"] + "/"
# Render all 31 TIFFs from proxy_root and finish their durable commit first.
receipt = cache.release(case_id, committed_tiffs=31)
```

The equivalent JSON endpoints are POST `/control/register` (`url`),
`/control/claim` (`source_key`, `case_id`, `keys`), `/control/prefetch`
(`case_id`), `/control/release` (`case_id`, `committed_tiffs=31`), and
`/control/receipt` (`case_id`). GET `/health` reports ready/reserved bytes,
capacity, active fetches and live cases. The release count is a caller assertion;
the renderer must make it only after the complete TIFF set commits.

Concurrent consumers share each in-flight source/key fetch. Downloads use a
bounded pool, temporary files, fsync, atomic rename and a durable SQLite WAL
ledger. Only a real origin 404 becomes retained sparse-missing state. Other
HTTP errors and interrupted/truncated transfers are retried then reported;
they never become zero chunks. Errors remain retryable through the same claim.

HTTP 409 indicates an unknown identity, an unclaimed/out-of-bounds-plan access,
an immutable plan conflict or changed bytes during recreation. Invalid chunk
syntax or array bounds return 400. HTTP 502 indicates an upstream transfer or
metadata failure. HTTP 507 indicates disk-capacity backpressure: queued/active
claims or readers protect the bytes, so the caller should retry after a case
releases, rather than treating this as a sparse region. Only origin 404 has the
sparse interpretation. The 128 GB default is decimal compressed-payload
capacity; SQLite metadata and compact recreation records are additional.

Release removes payloads only when no other queued/active case claims them
and no current reader holds them. The source metadata, full canonical key plan,
plan hash, and previously downloaded chunk hashes remain in SQLite. The JSON
receipt contains the source identity and full plan, allowing the same case to
be claimed and prefetched again. Recreated bytes are checked against recorded
hashes. Keep `cache.sqlite3` and its service directory when clearing payloads;
the release API performs the authorized clearing while retaining these records.
The process lock prevents two services from mutating one cache directory.

Validation: `python scripts/test_native_ct_cache.py` runs four local synthetic
HTTP checks, with no CT data. They cover exact metadata/bytes, shared fetches,
dot/slash keys, explicit off-plan errors, last-claim and reader protection,
restart/recreation receipts, persistent404, transient503 and truncation retries,
changed-byte rejection, allowlisting, protected-capacity507, and v3 HEAD/GET
discovery with preserved v2 claims/bytes and explicit unexpected200 rejection.
All pass.
Real integration also succeeded: all 3,801 planned native chunks (7.73 GB) were
durably staged in 51.10 seconds, reused for a complete 31-plane native render,
and released after TIFF fsync. The full output matched the existing pinned
reference band at all 4,047,360 uint8 pixels. Last-consumer release left zero
payload bytes and retained the recreation ledger; cache OOM events stayed zero.
