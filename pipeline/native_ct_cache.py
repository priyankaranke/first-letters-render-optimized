#!/usr/bin/env python3
"""Durable, claim-protected proxy for original compressed native OME-Zarr bytes.

Control API: POST /control/{register,claim,prefetch,release,receipt}; GET /health.
Register accepts url; claim accepts source_key, case_id, keys; other controls
accept case_id. Release additionally requires committed_tiffs=31. Chunk GETs
outside a live claim fail with 409. Only origin 404 is cached as sparse missing.
No array decoding, resampling, or synthetic fill occurs in this service.
"""
from __future__ import annotations

import argparse
import concurrent.futures as futures
import contextlib
import fcntl
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlsplit
from urllib.request import Request, urlopen


class CacheError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise CacheError('Source must be an HTTP(S) directory URL without credentials/query/fragment', 400)
    return url.rstrip('/') + '/'


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class NativeCTCache:
    def __init__(self, root, allowed_urls, cap_bytes=128_000_000_000,
                 workers=12, timeout=60, retries=3, capacity_timeout=15):
        if cap_bytes <= 0 or not 1 <= workers <= 32:
            raise ValueError('Positive capacity and 1..32 download workers required')
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.objects = self.root / 'objects'
        self.objects.mkdir(exist_ok=True)
        self.lock_file = (self.root / 'service.lock').open('a+b')
        fcntl.flock(self.lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.allowed_urls = {source_url(url) for url in allowed_urls}
        self.cap = int(cap_bytes)
        self.workers, self.timeout, self.retries = workers, timeout, retries
        self.capacity_timeout = capacity_timeout
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.network = threading.BoundedSemaphore(workers)
        self.pool = futures.ThreadPoolExecutor(workers, thread_name_prefix='native-ct')
        self.inflight = {}
        self.metadata_inflight = {}
        self.readers = {}
        self.prefetching = set()
        self.reserved = 0
        self.db = sqlite3.connect(self.root / 'cache.sqlite3', check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS sources (
                id TEXT PRIMARY KEY, url TEXT NOT NULL, metadata_hash TEXT NOT NULL,
                array_json TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS metadata (
                source TEXT, key TEXT, status INTEGER, body BLOB,
                PRIMARY KEY(source,key));
            CREATE TABLE IF NOT EXISTS cases (
                id TEXT PRIMARY KEY, source TEXT NOT NULL, plan_hash TEXT NOT NULL,
                state TEXT NOT NULL, created REAL NOT NULL, released REAL, committed_tiffs INTEGER);
            CREATE TABLE IF NOT EXISTS claims (
                case_id TEXT NOT NULL, source TEXT NOT NULL, key TEXT NOT NULL,
                PRIMARY KEY(case_id,key));
            CREATE INDEX IF NOT EXISTS claim_keys ON claims(source,key,case_id);
            CREATE TABLE IF NOT EXISTS chunks (
                source TEXT, key TEXT, state TEXT, size INTEGER NOT NULL DEFAULT 0,
                sha256 TEXT, etag TEXT, accessed REAL NOT NULL,
                PRIMARY KEY(source,key));
            CREATE INDEX IF NOT EXISTS chunk_eviction ON chunks(state,accessed);
        ''')
        # A crash may leave a renamed file before its SQLite commit, or a stale
        # ready row after deletion. Reconcile under exclusive process ownership.
        expected = set()
        for row in self.db.execute("SELECT source,key,size FROM chunks WHERE state='ready'").fetchall():
            path = self._path(row['source'], row['key'])
            if path.is_file() and path.stat().st_size == row['size']:
                expected.add(path)
            else:
                self.db.execute("UPDATE chunks SET state='evicted',size=0 WHERE source=? AND key=?", (row['source'], row['key']))
        for path in self.objects.glob('*/*'):
            if path.is_file() and path not in expected:
                path.unlink()
        self.used = self.db.execute("SELECT COALESCE(SUM(size),0) FROM chunks WHERE state='ready'").fetchone()[0]

    @contextlib.contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    def close(self):
        self.pool.shutdown(wait=True)
        with self.lock:
            self.db.close()
            self.lock_file.close()

    def _path(self, source, key):
        return self.objects / source / (digest(key.encode()) + '.chunk')

    def _open(self, url):
        try:
            response = urlopen(Request(url, headers={'Accept-Encoding': 'identity'}), timeout=self.timeout)
        except HTTPError as exc:
            if exc.code == 404:
                exc.close()
                return None
            raise
        if response.status != 200:
            response.close()
            raise CacheError('Unexpected origin HTTP status: ' + str(response.status))
        if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
            response.close()
            raise CacheError('Unexpected transport encoding; refusing transformed native bytes')
        return response

    def _retry(self, operation):
        for attempt in range(self.retries):
            try:
                return operation()
            except HTTPError as exc:
                status = exc.code
                exc.close()
                if status not in (408, 429) and status < 500:
                    raise CacheError('Origin HTTP error ' + str(status)) from exc
                error = 'Origin HTTP error ' + str(status)
            except (OSError, URLError, http.client.HTTPException) as exc:
                error = 'Origin transfer failed: ' + str(exc)
            if attempt + 1 < self.retries:
                time.sleep(min(2.0, 0.2 * 2**attempt))
        raise CacheError(error)

    def _metadata_fetch(self, url):
        def operation():
            with self.network:
                response = self._open(url)
                if response is None:
                    return 404, b''
                with response:
                    body = response.read(16 * 1024 * 1024 + 1)
                    if len(body) > 16 * 1024 * 1024:
                        raise CacheError('Metadata exceeds 16 MiB')
                    length = response.headers.get('Content-Length')
                    if length is not None and len(body) != int(length):
                        raise OSError('Truncated metadata')
                    return 200, body
        with self.lock:
            owner = url not in self.metadata_inflight
            if owner:
                self.metadata_inflight[url] = futures.Future()
            future = self.metadata_inflight[url]
        if not owner:
            return future.result()
        try:
            result = self._retry(operation)
            future.set_result(result)
            return result
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self.lock:
                self.metadata_inflight.pop(url, None)

    def register_source(self, url):
        url = source_url(url)
        if url not in self.allowed_urls:
            raise CacheError('Source URL is absent from the official volume allowlist', 403)
        raw = {key: self._metadata_fetch(url + key) for key in ('.zgroup', '.zattrs', '.zmetadata', '.zarray')}
        try:
            if raw['.zattrs'][0] != 200:
                raise ValueError('OME .zattrs is missing')
            attrs = json.loads(raw['.zattrs'][1])
            groups = {dataset['path'] for scale in attrs['multiscales'] for dataset in scale['datasets']}
            if '0' not in groups:
                raise ValueError('Native dataset 0 is not declared')
            for group in sorted(groups):
                if not isinstance(group, str) or not re.fullmatch(r'[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*', group):
                    raise ValueError('Unsafe dataset path')
                for suffix in ('.zarray', '.zattrs', '.zgroup'):
                    key = group + '/' + suffix
                    raw[key] = self._metadata_fetch(url + quote(key, safe='/'))
                if raw[group + '/.zarray'][0] != 200:
                    raise ValueError('Declared dataset metadata is missing: ' + group)
                json.loads(raw[group + '/.zarray'][1])
            array = json.loads(raw['0/.zarray'][1])
            if array.get('zarr_format') != 2 or len(array['shape']) != 3 or len(array['chunks']) != 3:
                raise ValueError('Expected native three-dimensional Zarr v2')
            if any(type(n) is not int or n <= 0 for n in array['shape'] + array['chunks']):
                raise ValueError('Invalid array dimensions')
            if array.get('dimension_separator', '.') not in ('.', '/'):
                raise ValueError('Unsupported chunk separator')
        except (ValueError, KeyError, TypeError) as exc:
            raise CacheError('Invalid source metadata: ' + str(exc)) from exc
        identity = {key: {'status': status, 'sha256': digest(body)} for key, (status, body) in raw.items()}
        metadata_hash = digest(encoded(identity))
        source = digest(encoded({'url': url, 'metadata_hash': metadata_hash}))
        with self.lock, self.transaction():
            self.db.execute('INSERT OR IGNORE INTO sources VALUES (?,?,?,?,?)', (source, url, metadata_hash, json.dumps(array), time.time()))
            self.db.executemany('INSERT OR IGNORE INTO metadata VALUES (?,?,?,?)', [(source, key, status, body) for key, (status, body) in raw.items()])
        return {'source_key': source, 'metadata_hash': metadata_hash, 'url': url, 'array': array}

    def _source(self, source):
        row = self.db.execute('SELECT * FROM sources WHERE id=?', (source,)).fetchone()
        if row is None:
            raise CacheError('Unknown source identity; register the immutable source first', 409)
        return row

    def discovery_metadata(self, source, key):
        """Honor v3 discovery only when the pinned v2 origin confirms absence.

        A missing discovery document does not change the existing v2 metadata
        identity or claims. An actual v3 document requires a new source policy;
        never expose it to a client already sampling this pinned v2 source.
        """
        with self.lock:
            origin = self._source(source)['url']
            if key != 'zarr.json':
                if not key.endswith('/zarr.json'):
                    raise CacheError('Unsupported metadata discovery key', 400)
                group = key.removesuffix('/zarr.json')
                declared = self.db.execute('SELECT 1 FROM metadata WHERE source=? AND key=? AND status=200',
                                           (source, group + '/.zarray')).fetchone()
                if declared is None:
                    raise CacheError('Discovery group is absent from the pinned source metadata', 409)
            old = self.db.execute('SELECT status,body FROM metadata WHERE source=? AND key=?', (source, key)).fetchone()
            if old is not None:
                return old
        status, body = self._metadata_fetch(origin + quote(key, safe='/'))
        if status != 404:
            raise CacheError('Origin publishes Zarr v3 metadata; a new source identity/policy is required', 409)
        with self.lock:
            self.db.execute('INSERT OR IGNORE INTO metadata VALUES (?,?,?,?)', (source, key, status, body))
        return {'status': status, 'body': body}

    def _key(self, source, key):
        array = json.loads(self._source(source)['array_json'])
        if not isinstance(key, str) or not re.fullmatch(r'0/(?:\d+\.\d+\.\d+|\d+/\d+/\d+)', key):
            raise CacheError('Only planned native dataset 0 chunk keys are accepted', 400)
        coords = [int(n) for n in re.split(r'[./]', key[2:])]
        if any(n >= math.ceil(size / chunk) for n, size, chunk in zip(coords, array['shape'], array['chunks'])):
            raise CacheError('Chunk coordinate is outside native array bounds', 400)
        return '0/' + array.get('dimension_separator', '.').join(map(str, coords))

    def claim(self, source_key, case_id, keys):
        if not isinstance(case_id, str) or not case_id or len(case_id) > 256 or not isinstance(keys, list):
            raise CacheError('A case id and explicit chunk-key list are required', 400)
        with self.lock:
            keys = sorted({self._key(source_key, key) for key in keys})
            if not keys:
                raise CacheError('Empty native chunk plan', 400)
            plan_hash = digest(encoded(keys))
            old = self.db.execute('SELECT * FROM cases WHERE id=?', (case_id,)).fetchone()
            if old and (old['source'] != source_key or old['plan_hash'] != plan_hash):
                raise CacheError('Case id already identifies a different immutable source/plan', 409)
            with self.transaction():
                if not old:
                    self.db.execute('INSERT INTO cases VALUES (?,?,?,?,?,?,?)', (case_id, source_key, plan_hash, 'queued', time.time(), None, None))
                    self.db.executemany('INSERT INTO claims VALUES (?,?,?)', [(case_id, source_key, key) for key in keys])
                elif old['state'] == 'released':
                    self.db.execute("UPDATE cases SET state='queued',released=NULL,committed_tiffs=NULL WHERE id=?", (case_id,))
            return {'case_id': case_id, 'source_key': source_key, 'plan_hash': plan_hash, 'keys': len(keys)}

    def _claimed(self, source, key):
        return self.db.execute("SELECT 1 FROM claims q JOIN cases c ON c.id=q.case_id WHERE q.source=? AND q.key=? AND c.state!='released' LIMIT 1", (source, key)).fetchone() is not None

    def _evict(self, needed=0, purge=False):
        # Caller owns the lock. Keep the ledger/hash and permanent case plan;
        # evict only byte payloads after the last queued/active claim is gone.
        rows = self.db.execute("""SELECT * FROM chunks o WHERE state='ready' AND NOT EXISTS
            (SELECT 1 FROM claims q JOIN cases c ON q.case_id=c.id
             WHERE q.source=o.source AND q.key=o.key AND c.state!='released')
             ORDER BY accessed""").fetchall()
        touched = set()
        with self.transaction():
            for row in rows:
                if not purge and self.used + self.reserved + needed <= self.cap:
                    break
                item = (row['source'], row['key'])
                if item in self.inflight or self.readers.get(item):
                    continue
                path = self._path(*item)
                path.unlink(missing_ok=True)
                touched.add(path.parent)
                self.db.execute("UPDATE chunks SET state='evicted',size=0 WHERE source=? AND key=?", item)
                self.used -= row['size']
        for parent in touched:
            fsync_dir(parent)

    def _reserve(self, count):
        if count > self.cap:
            raise CacheError('Single compressed chunk exceeds the disk-cache capacity', 507)
        deadline = time.monotonic() + self.capacity_timeout
        with self.changed:
            while self.used + self.reserved + count > self.cap:
                self._evict(count)
                remaining = deadline - time.monotonic()
                if self.used + self.reserved + count <= self.cap:
                    break
                if remaining <= 0:
                    raise CacheError('Cache capacity is protected by active/queued claims; retry after a case releases', 507)
                self.changed.wait(remaining)
            self.reserved += count

    def _download(self, source, key):
        with self.lock:
            url = self._source(source)['url'] + quote(key, safe='/')
            previous = self.db.execute('SELECT sha256 FROM chunks WHERE source=? AND key=?', (source, key)).fetchone()
            expected_hash = previous['sha256'] if previous else None
        path = self._path(source, key)
        try:
            path.parent.mkdir()
            fsync_dir(self.objects)
        except FileExistsError:
            pass

        def operation():
            reserved = 0
            temporary = None
            installed = False
            try:
                with self.network:
                    response = self._open(url)
                    if response is None:
                        if expected_hash:
                            raise CacheError('Previously present immutable chunk is now missing', 409)
                        with self.lock:
                            self.db.execute("INSERT OR REPLACE INTO chunks VALUES (?,?,'missing',0,NULL,NULL,?)", (source, key, time.time()))
                        return {'status': 404, 'size': 0}
                    with response:
                        length = response.headers.get('Content-Length')
                        length = int(length) if length is not None else None
                        if length is not None:
                            if length < 0:
                                raise CacheError('Invalid origin Content-Length')
                            self._reserve(length)
                            reserved = length
                        fd, temporary = tempfile.mkstemp(prefix='.download-', suffix='.part', dir=path.parent)
                        sha = hashlib.sha256()
                        count = 0
                        with os.fdopen(fd, 'wb') as output:
                            while True:
                                data = response.read(128 * 1024)
                                if not data:
                                    break
                                count += len(data)
                                if count > reserved:
                                    self._reserve(count - reserved)
                                    reserved = count
                                output.write(data)
                                sha.update(data)
                            if length is not None and count != length:
                                raise OSError('Truncated native chunk transfer')
                            output.flush()
                            os.fsync(output.fileno())
                        checksum = sha.hexdigest()
                        if expected_hash and checksum != expected_hash:
                            raise CacheError('Immutable native chunk bytes changed during recreation', 409)
                        os.replace(temporary, path)
                        temporary = None
                        installed = True
                        fsync_dir(path.parent)
                        with self.lock:
                            self.db.execute("INSERT OR REPLACE INTO chunks VALUES (?,?,'ready',?,?,?,?)", (source, key, count, checksum, response.headers.get('ETag'), time.time()))
                            self.used += count
                            installed = False
                        return {'status': 200, 'size': count, 'sha256': checksum}
            finally:
                if temporary:
                    Path(temporary).unlink(missing_ok=True)
                if installed:
                    path.unlink(missing_ok=True)
                with self.changed:
                    self.reserved -= reserved
                    self.changed.notify_all()
        return self._retry(operation)

    def _future(self, source, key):
        with self.lock:
            item = (source, key)
            row = self.db.execute('SELECT state,size,sha256 FROM chunks WHERE source=? AND key=?', item).fetchone()
            if row and row['state'] in ('ready', 'missing'):
                result = futures.Future()
                result.set_result({'status': 404 if row['state'] == 'missing' else 200, 'size': row['size'], 'sha256': row['sha256']})
                return result
            if item not in self.inflight:
                future = self.pool.submit(self._download, source, key)
                self.inflight[item] = future
                def done(completed):
                    with self.changed:
                        self.inflight.pop(item, None)
                        self.changed.notify_all()
                future.add_done_callback(done)
            return self.inflight[item]

    def prefetch(self, case_id):
        with self.lock:
            case = self.db.execute('SELECT * FROM cases WHERE id=?', (case_id,)).fetchone()
            if case is None or case['state'] == 'released':
                raise CacheError('Prefetch requires a live immutable case claim', 409)
            if case_id in self.prefetching:
                raise CacheError('This case already has a prefetch in progress', 409)
            self.prefetching.add(case_id)
            self.db.execute("UPDATE cases SET state='active' WHERE id=?", (case_id,))
            keys = iter(row['key'] for row in self.db.execute('SELECT key FROM claims WHERE case_id=? ORDER BY key', (case_id,)).fetchall())
            source = case['source']
        result = {'case_id': case_id, 'ready': 0, 'missing': 0, 'bytes': 0}
        pending = set()
        try:
            exhausted = False
            while pending or not exhausted:
                while not exhausted and len(pending) < 2 * self.workers:
                    key = next(keys, None)
                    if key is None:
                        exhausted = True
                    else:
                        pending.add(self._future(source, key))
                if pending:
                    complete, pending = futures.wait(pending, return_when=futures.FIRST_COMPLETED)
                    for future in complete:
                        item = future.result()
                        result['missing' if item['status'] == 404 else 'ready'] += 1
                        result['bytes'] += item['size']
            return result
        finally:
            # Already submitted shared work must finish before release can
            # remove the claim and its bytes, including on a transfer failure.
            futures.wait(pending)
            with self.lock:
                self.prefetching.discard(case_id)

    @contextlib.contextmanager
    def open_chunk(self, source, key):
        with self.lock:
            key = self._key(source, key)
            if not self._claimed(source, key):
                raise CacheError('Native chunk lies outside every active/queued case plan', 409)
            item = (source, key)
            self.readers[item] = self.readers.get(item, 0) + 1
        try:
            result = self._future(source, key).result()
            if result['status'] == 404:
                yield result, None
            else:
                with self._path(source, key).open('rb') as stream:
                    yield result, stream
        finally:
            with self.changed:
                self.readers[item] -= 1
                if not self.readers[item]:
                    del self.readers[item]
                if not self._claimed(source, key):
                    self._evict(purge=True)
                self.changed.notify_all()

    def release(self, case_id, committed_tiffs):
        if type(committed_tiffs) is not int or committed_tiffs != 31:
            raise CacheError('Release requires confirmation that all 31 TIFFs committed', 409)
        with self.changed:
            case = self.db.execute('SELECT * FROM cases WHERE id=?', (case_id,)).fetchone()
            if case is None:
                raise CacheError('Unknown case', 404)
            if case_id in self.prefetching:
                raise CacheError('Cannot release a case while its prefetch is running', 409)
            # The durable source identity and full key plan survive deletion.
            self.db.execute("UPDATE cases SET state='released',released=?,committed_tiffs=31 WHERE id=?", (time.time(), case_id))
            self._evict(purge=True)
            self.changed.notify_all()
            return self.receipt(case_id)

    def receipt(self, case_id):
        with self.lock:
            case = self.db.execute('SELECT * FROM cases WHERE id=?', (case_id,)).fetchone()
            if case is None:
                raise CacheError('Unknown case', 404)
            source = self._source(case['source'])
            keys = [row['key'] for row in self.db.execute('SELECT key FROM claims WHERE case_id=? ORDER BY key', (case_id,))]
            return {'case_id': case_id, 'source_key': source['id'], 'url': source['url'], 'metadata_hash': source['metadata_hash'],
                    'plan_hash': case['plan_hash'], 'keys': keys, 'state': case['state'], 'committed_tiffs': case['committed_tiffs'],
                    'created': case['created'], 'released': case['released']}

    def stats(self):
        with self.lock:
            return {'ready_bytes': self.used, 'reserved_bytes': self.reserved, 'capacity_bytes': self.cap,
                    'inflight': len(self.inflight), 'prefetching': len(self.prefetching),
                    'live_cases': self.db.execute("SELECT COUNT(*) FROM cases WHERE state!='released'").fetchone()[0]}


def make_server(cache, host='127.0.0.1', port=23980):
    if host != '127.0.0.1':
        raise ValueError('The cache control/data service binds localhost only')

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def end_headers(self):
            self.response_started = True
            super().end_headers()

        def log_message(self, fmt, *args):
            if args and str(args[1] if len(args) > 1 else '') not in ('200', '404'):
                super().log_message(fmt, *args)

        def send_bytes(self, status, body, content_type='application/json', head=False):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-transform')
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def fail(self, exc):
            if getattr(self, 'response_started', False):
                # Never append a JSON error to a partially sent native chunk.
                self.close_connection = True
                return
            self.send_bytes(exc.status if isinstance(exc, CacheError) else 500,
                            encoded({'error': str(exc)}))

        def do_POST(self):
            self.response_started = False
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 16 * 1024 * 1024:
                    raise CacheError('Control payload must be 1..16777216 bytes', 413)
                args = json.loads(self.rfile.read(size))
                methods = {'register': cache.register_source, 'claim': cache.claim, 'prefetch': cache.prefetch,
                           'release': cache.release, 'receipt': cache.receipt}
                action = self.path.removeprefix('/control/') if self.path.startswith('/control/') else ''
                if action not in methods:
                    raise CacheError('Unknown control endpoint', 404)
                result = methods[action](**args)
                self.send_bytes(200, encoded(result))
            except (BrokenPipeError, ConnectionResetError):
                pass
            except (ValueError, TypeError) as exc:
                self.fail(CacheError(str(exc), 400))
            except Exception as exc:
                self.fail(exc)

        def do_HEAD(self):
            self.do_GET(head=True)

        def do_GET(self, head=False):
            self.response_started = False
            try:
                if self.path == '/health':
                    self.send_bytes(200, encoded(cache.stats()), head=head)
                    return
                parts = unquote(urlsplit(self.path).path).lstrip('/').split('/', 1)
                if len(parts) != 2:
                    raise CacheError('Expected /SOURCEKEY/relative-key', 400)
                source, key = parts
                with cache.lock:
                    cache._source(source)
                    meta = cache.db.execute('SELECT status,body FROM metadata WHERE source=? AND key=?', (source, key)).fetchone()
                if meta is None and (key == 'zarr.json' or key.endswith('/zarr.json')):
                    meta = cache.discovery_metadata(source, key)
                if meta is not None:
                    self.send_bytes(meta['status'], meta['body'], head=head)
                    return
                with cache.open_chunk(source, key) as (result, stream):
                    if result['status'] == 404:
                        self.send_bytes(404, b'', 'application/octet-stream', head)
                    else:
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/octet-stream')
                        self.send_header('Content-Length', str(result['size']))
                        self.send_header('Cache-Control', 'no-transform')
                        self.send_header('ETag', '"sha256-' + result['sha256'] + '"')
                        self.end_headers()
                        if not head:
                            shutil.copyfileobj(stream, self.wfile, 128 * 1024)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:
                self.fail(exc)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


class CacheClient:
    def __init__(self, base='http://127.0.0.1:23980', timeout=3600):
        self.base, self.timeout = base.rstrip('/'), timeout

    def _post(self, action, **args):
        request = Request(self.base + '/control/' + action, data=encoded(args), headers={'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            with exc:
                detail = exc.read().decode(errors='replace')
            raise CacheError(detail, exc.code) from exc

    def register_source(self, url):
        return self._post('register', url=url)

    def claim(self, source_key, case_id, keys):
        return self._post('claim', source_key=source_key, case_id=case_id, keys=keys)

    def prefetch(self, case_id):
        return self._post('prefetch', case_id=case_id)

    def release(self, case_id, committed_tiffs=31):
        return self._post('release', case_id=case_id, committed_tiffs=committed_tiffs)

    def receipt(self, case_id):
        return self._post('receipt', case_id=case_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--volumes', type=Path, required=True, help='Official volumes.json allowlist')
    parser.add_argument('--port', type=int, default=23980)
    parser.add_argument('--capacity-bytes', type=int, default=128_000_000_000)
    parser.add_argument('--downloads', type=int, default=12)
    args = parser.parse_args()
    configs = json.loads(args.volumes.read_text())
    cache = NativeCTCache(args.root, [row['volume_url'] for row in configs], args.capacity_bytes, args.downloads)
    server = make_server(cache, port=args.port)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        cache.close()


if __name__ == '__main__':
    main()
