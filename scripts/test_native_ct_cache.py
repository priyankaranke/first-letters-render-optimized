"""Decisive cache failure-path checks; uses tiny local HTTP bytes, never CT data."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

spec = importlib.util.spec_from_file_location('native_ct_cache', Path(__file__).resolve().parents[1] / 'pipeline/native_ct_cache.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CacheChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.counts = Counter()
        self.failures = Counter()
        self.truncate = set()
        self.body = {'0/0.0.0': b'\x00native', '0/1.0.0': b'\xffbytes'}
        self.attrs = b'{"multiscales":[{"datasets":[{"path":"0"},{"path":"1"}]}]}'
        self.array = json.dumps({'zarr_format': 2, 'shape': [6, 4, 4], 'chunks': [2, 2, 2], 'dtype': '|u1', 'compressor': None, 'fill_value': 0, 'order': 'C', 'filters': None}).encode()
        outer = self

        class Origin(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                key = self.path.removeprefix('/volume/')
                outer.counts[key] += 1
                if key in ('.zattrs', '.zgroup', '0/.zarray', '1/.zarray'):
                    body = outer.attrs if key == '.zattrs' else b'{"zarr_format":2}' if key == '.zgroup' else outer.array
                    status = 200
                elif outer.failures[key]:
                    outer.failures[key] -= 1
                    status, body = 503, b'origin unavailable'
                else:
                    body = outer.body.get(key, b'')
                    status = 200 if key in outer.body else 404
                if key.startswith('0/') and '.z' not in key:
                    time.sleep(0.02)
                self.send_response(status)
                self.send_header('Content-Length', str(len(body) + (3 if key in outer.truncate else 0)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(body)
                outer.truncate.discard(key)

        self.origin = ThreadingHTTPServer(('127.0.0.1', 0), Origin)
        threading.Thread(target=self.origin.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.origin.server_port}/volume/'
        self.cache = self.new_cache()

    def new_cache(self, cap=16):
        return module.NativeCTCache(self.root / 'cache', [self.url], cap_bytes=cap, workers=4, timeout=2, capacity_timeout=0.05)

    def tearDown(self):
        self.cache.close()
        self.origin.shutdown()
        self.origin.server_close()
        self.temp.cleanup()

    def error(self, status, method, *args):
        with self.assertRaises(module.CacheError) as raised:
            method(*args)
        self.assertEqual(raised.exception.status, status)

    def test_http_metadata_dedup_restart_last_claim_and_receipt(self):
        server = module.make_server(self.cache, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        client = module.CacheClient(f'http://127.0.0.1:{server.server_port}', timeout=5)
        try:
            source = client.register_source(self.url)['source_key']
            for key, expected in [('.zattrs', self.attrs), ('1/.zarray', self.array)]:
                with urlopen(client.base + '/' + source + '/' + key) as response:
                    self.assertEqual(response.read(), expected)
            with self.assertRaises(HTTPError) as rejected:
                urlopen(client.base + '/' + source + '/0/0.0.0')
            self.assertEqual(rejected.exception.code, 409)
            rejected.exception.close()
            client.claim(source, 'a', ['0/0.0.0', '0/1.0.0', '0/2.0.0'])
            client.claim(source, 'b', ['0/0/0/0'])
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(client.prefetch, ['a', 'b']))
            self.assertEqual(results[0]['missing'], 1)
            self.assertEqual(self.counts['0/0.0.0'], 1)
            self.assertEqual(self.counts['0/2.0.0'], 1)
            with urlopen(client.base + '/' + source + '/0/0/0/0') as response:
                self.assertEqual(response.read(), self.body['0/0.0.0'])
            self.error(409, client.release, 'a', 30)
            receipt = client.release('a', 31)
            self.assertEqual(receipt['keys'], ['0/0.0.0', '0/1.0.0', '0/2.0.0'])
            self.assertTrue(self.cache._path(source, '0/0.0.0').exists())
            self.assertFalse(self.cache._path(source, '0/1.0.0').exists())
            with self.cache.open_chunk(source, '0/0.0.0') as (_, stream):
                client.release('b', 31)
                self.assertTrue(self.cache._path(source, '0/0.0.0').exists())
                self.assertEqual(stream.read(), self.body['0/0.0.0'])
            self.assertFalse(self.cache._path(source, '0/0.0.0').exists())
        finally:
            server.shutdown()
            server.server_close()
        self.cache.close()
        self.cache = self.new_cache()
        self.assertEqual(self.cache.receipt('a')['plan_hash'], receipt['plan_hash'])
        self.cache.claim(source, 'a', receipt['keys'])
        self.cache.prefetch('a')
        self.assertEqual(self.counts['0/0.0.0'], 2)
        self.assertEqual(self.counts['0/2.0.0'], 1)  # Genuine sparse404 survives restart.

    def test_transfer_errors_truncation_recreation_and_identity(self):
        source = self.cache.register_source(self.url)['source_key']
        self.cache.claim(source, 'a', ['0/0.0.0', '0/1.0.0'])
        self.failures['0/1.0.0'] = 2
        self.truncate.add('0/0.0.0')
        self.cache.prefetch('a')
        self.assertEqual(self.counts['0/0.0.0'], 2)
        self.assertEqual(self.counts['0/1.0.0'], 3)
        self.assertEqual(self.cache._path(source, '0/0.0.0').read_bytes(), self.body['0/0.0.0'])
        self.assertFalse(list(self.cache.objects.glob('*/*.part')))
        self.cache.release('a', 31)
        self.body['0/0.0.0'] = b'CHANGED'
        self.cache.claim(source, 'a', ['0/0.0.0', '0/1.0.0'])
        self.error(409, self.cache.prefetch, 'a')
        self.assertFalse(self.cache._path(source, '0/0.0.0').exists())
        self.attrs += b'\n'
        changed = self.cache.register_source(self.url)['source_key']
        self.assertNotEqual(source, changed)
        self.error(409, self.cache.claim, changed, 'a', ['0/0.0.0'])
        self.error(403, self.cache.register_source, self.url + 'unapproved/')

    def test_v3_discovery_uses_origin404_without_rekeying_v2(self):
        source = self.cache.register_source(self.url)['source_key']
        self.cache.claim(source, 'a', ['0/0.0.0'])
        self.cache.prefetch('a')
        before = self.cache.receipt('a')
        server = module.make_server(self.cache, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}/{source}/'
        try:
            for key in ('zarr.json', '0/zarr.json', '1/zarr.json'):
                for method in ('HEAD', 'GET'):
                    with self.assertRaises(HTTPError) as missing:
                        urlopen(Request(base + key, method=method))
                    self.assertEqual(missing.exception.code, 404)
                    missing.exception.close()
                self.assertEqual(self.counts[key], 1)
            self.assertEqual(self.cache.receipt('a'), before)
            self.assertEqual(self.cache._path(source, '0/0.0.0').read_bytes(), self.body['0/0.0.0'])
            self.assertEqual(self.cache.register_source(self.url)['source_key'], source)
            # An undeclared discovery group must not be mistaken for sparsity.
            with self.assertRaises(HTTPError) as invalid:
                urlopen(Request(base + '2/zarr.json', method='HEAD'))
            self.assertEqual(invalid.exception.code, 409)
            invalid.exception.close()
        finally:
            server.shutdown()
            server.server_close()
        # New identities must not expose an unexpected200 discovery document.
        self.attrs += b'\n'
        other = self.cache.register_source(self.url)['source_key']
        self.body['0/zarr.json'] = b'{"zarr_format":3}'
        self.error(409, self.cache.discovery_metadata, other, '0/zarr.json')
        with self.cache.lock:
            self.assertIsNone(self.cache.db.execute('SELECT 1 FROM metadata WHERE source=? AND key=?',
                                                   (other, '0/zarr.json')).fetchone())

    def test_protected_capacity_and_non404_failure(self):
        self.cache.close()
        self.cache = self.new_cache(cap=7)
        source = self.cache.register_source(self.url)['source_key']
        self.cache.claim(source, 'a', ['0/0.0.0'])
        self.cache.claim(source, 'b', ['0/1.0.0'])
        self.cache.prefetch('a')
        self.error(507, self.cache.prefetch, 'b')
        self.assertTrue(self.cache._path(source, '0/0.0.0').exists())
        self.assertLessEqual(self.cache.stats()['ready_bytes'] + self.cache.stats()['reserved_bytes'], 7)
        self.cache.release('a', 31)
        self.failures['0/1.0.0'] = 3
        self.error(502, self.cache.prefetch, 'b')
        with self.cache.lock:
            row = self.cache.db.execute('SELECT state FROM chunks WHERE source=? AND key=?', (source, '0/1.0.0')).fetchone()
        self.assertIsNone(row)  # Failure never becomes sparse zero/missing.
        self.cache.prefetch('b')
        self.assertEqual(self.cache.stats()['ready_bytes'], len(self.body['0/1.0.0']))


if __name__ == '__main__':
    unittest.main()
