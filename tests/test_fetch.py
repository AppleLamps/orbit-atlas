"""Downloader tests against a local HTTP server standing in for GitHub Releases."""

import gzip
import hashlib
import http.server
import io
import json
import shutil
import threading
import unittest
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from orbit_atlas import fetch


class RangeHandler(http.server.SimpleHTTPRequestHandler):
    """Serves files with HTTP Range support, as GitHub's release storage does."""

    ignore_range = False  # some servers answer a Range request with the whole file

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = Path(self.translate_path(self.path))
        if not path.is_file():
            self.send_error(404)
            return
        data = path.read_bytes()
        start = 0
        rng = None if self.ignore_range else self.headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].split("-")[0])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        self.wfile.write(data[start:])


class RedirectHandler(http.server.BaseHTTPRequestHandler):
    """/hop redirects to the "to" URL; anything else records its headers."""

    seen = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/hop?to="):
            self.send_response(302)
            self.send_header("Location", self.path.split("=", 1)[1])
            self.end_headers()
            return
        RedirectHandler.seen.append(dict(self.headers))
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")


def start(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def sha(b):
    return hashlib.sha256(b).hexdigest()


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        self.served, self.data = root / "served", root / "data"
        self.served.mkdir()
        self.data.mkdir()
        self.db_bytes = b"SQLite format 3\x00" + bytes(range(256)) * 4000
        self.gz = gzip.compress(self.db_bytes, mtime=0)
        (self.served / "solar_system.sqlite.gz").write_bytes(self.gz)
        self.parquet = b"PAR1" + b"x" * 50000
        (self.served / "Solar-System.parquet").write_bytes(self.parquet)

        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(RangeHandler, directory=str(self.served))
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}/"

        manifest = {
            "release": "test",
            "repository": "example/orbit-atlas",
            "files": {
                "solar_system.sqlite": {
                    "asset": "solar_system.sqlite.gz", "url": base + "solar_system.sqlite.gz",
                    "compression": "gzip", "download_bytes": len(self.gz),
                    "download_sha256": sha(self.gz), "bytes": len(self.db_bytes),
                    "sha256": sha(self.db_bytes), "required": True,
                },
                "Solar-System.parquet": {
                    "asset": "Solar-System.parquet", "url": base + "Solar-System.parquet",
                    "compression": None, "download_bytes": len(self.parquet),
                    "download_sha256": sha(self.parquet), "bytes": len(self.parquet),
                    "sha256": sha(self.parquet), "required": False,
                },
            },
        }
        (self.data / "manifest.json").write_text(json.dumps(manifest))
        for name, value in {
            "DATA": self.data, "MANIFEST": self.data / "manifest.json",
            "DB": self.data / "solar_system.sqlite",
        }.items():
            p = patch.object(fetch, name, value)
            p.start()
            self.addCleanup(p.stop)
        env = patch.dict("os.environ", {"GITHUB_TOKEN": "", "GH_TOKEN": ""})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_downloads_unpacks_and_verifies_database(self):
        self.assertTrue(fetch.ensure_database())
        self.assertEqual((self.data / "solar_system.sqlite").read_bytes(), self.db_bytes)
        self.assertFalse((self.data / "Solar-System.parquet").exists())
        self.assertEqual(list(self.data.glob("*.part")), [])
        self.assertFalse(fetch.ensure_database())  # already present: no download
        self.assertEqual(fetch.STATUS["state"], "ready")

    def test_optional_files_and_status(self):
        fetch.fetch(include_optional=True)
        self.assertEqual((self.data / "Solar-System.parquet").read_bytes(), self.parquet)
        self.assertEqual(fetch.main(["--verify"]), 0)

    def test_resumes_partial_download(self):
        (self.data / "solar_system.sqlite.gz.part").write_bytes(self.gz[: len(self.gz) // 2])
        fetch.fetch()
        self.assertEqual((self.data / "solar_system.sqlite").read_bytes(), self.db_bytes)

    def test_corrupt_download_is_rejected(self):
        (self.served / "solar_system.sqlite.gz").write_bytes(b"\x00" * len(self.gz))
        with self.assertRaises(RuntimeError):
            fetch.fetch()
        self.assertFalse((self.data / "solar_system.sqlite").exists())
        self.assertFalse((self.data / "solar_system.sqlite.gz.part").exists())
        self.assertEqual(fetch.STATUS["state"], "failed")
        self.assertIn("failed", fetch.missing_message())

    def test_retries_when_the_asset_lookup_fails(self):
        real, calls = fetch._source, []

        def flaky(info, man):
            calls.append(info["asset"])
            if len(calls) == 1:
                raise fetch.urllib.error.URLError("temporary DNS failure")
            return real(info, man)

        with patch.object(fetch, "_source", flaky), patch.object(fetch.time, "sleep"):
            fetch.fetch()
        self.assertEqual((self.data / "solar_system.sqlite").read_bytes(), self.db_bytes)
        self.assertEqual(len(calls), 2)

    def test_missing_asset_reports_http_error(self):
        (self.served / "solar_system.sqlite.gz").unlink()
        with self.assertRaisesRegex(RuntimeError, "HTTP 404"):
            fetch.fetch()

    def test_server_that_ignores_range_restarts_the_file(self):
        (self.data / "solar_system.sqlite.gz.part").write_bytes(self.gz[: len(self.gz) // 3])
        with patch.object(RangeHandler, "ignore_range", True):
            fetch.fetch()
        self.assertEqual((self.data / "solar_system.sqlite").read_bytes(), self.db_bytes)

    def test_oversized_partial_file_is_discarded(self):
        (self.data / "solar_system.sqlite.gz.part").write_bytes(self.gz + b"junk")
        fetch.fetch()
        self.assertEqual((self.data / "solar_system.sqlite").read_bytes(), self.db_bytes)

    def test_progress_reports_reach_the_total(self):
        messages = []
        self.assertTrue(fetch.ensure_database(progress=messages.append))
        self.assertIn("not downloaded yet", messages[0])
        self.assertIn("(100%", "".join(messages))
        self.assertEqual(messages[-1], "unpacking solar_system.sqlite\n")
        self.assertEqual(fetch.STATUS["done"], len(self.gz))

    def test_status_and_verify_exit_codes(self):
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(fetch.main(["--status"]), 1)
        self.assertIn("solar_system.sqlite: missing", out.getvalue())
        self.assertIn("not downloaded (optional)", out.getvalue())
        fetch.fetch()
        with patch("sys.stdout", io.StringIO()):
            self.assertEqual(fetch.main(["--status"]), 0)
            self.assertEqual(fetch.main(["--verify"]), 0)
        # Same size, different bytes: only --verify notices.
        damaged = bytearray(self.db_bytes)
        damaged[100] ^= 0xFF
        (self.data / "solar_system.sqlite").write_bytes(bytes(damaged))
        out = io.StringIO()
        with patch("sys.stdout", out):
            self.assertEqual(fetch.main(["--status"]), 0)
            self.assertEqual(fetch.main(["--verify"]), 1)
        self.assertIn("CHECKSUM MISMATCH", out.getvalue())

    def test_force_downloads_again(self):
        fetch.fetch()
        (self.data / "solar_system.sqlite").write_bytes(b"x" * len(self.db_bytes))
        fetch.fetch()  # same size: treated as present
        self.assertEqual((self.data / "solar_system.sqlite").read_bytes(), b"x" * len(self.db_bytes))
        fetch.fetch(force=True)
        self.assertEqual((self.data / "solar_system.sqlite").read_bytes(), self.db_bytes)

    def test_refuses_to_start_without_disk_space(self):
        with patch.object(fetch.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(10**9, 10**9, 100)):
            with self.assertRaisesRegex(RuntimeError, "needs .* GB free"):
                fetch.fetch()
        self.assertFalse(list(self.data.glob("*.part")))
        self.assertIn("download failed", fetch.missing_message())


class TokenTests(unittest.TestCase):
    """With GITHUB_TOKEN, assets come from the API, and the token never leaves api.github.com."""

    man = {"release": "v9", "repository": "example/orbit-atlas"}
    info = {"asset": "solar_system.sqlite.gz",
            "url": "https://github.com/example/orbit-atlas/releases/download/v9/solar_system.sqlite.gz"}

    def fake_api(self, response):
        calls = []

        def opener(url, headers, timeout=60):
            calls.append((url, headers))
            if isinstance(response, Exception):
                raise response
            return io.BytesIO(json.dumps(response).encode())

        return calls, patch.object(fetch, "_open", opener)

    def test_asset_url_comes_from_the_release_api(self):
        calls, opener = self.fake_api({"assets": [
            {"name": "other.bin", "url": "https://api.github.com/repos/example/orbit-atlas/releases/assets/1"},
            {"name": "solar_system.sqlite.gz", "url": "https://api.github.com/repos/example/orbit-atlas/releases/assets/2"},
        ]})
        with opener, patch.dict("os.environ", {"GITHUB_TOKEN": "", "GH_TOKEN": "secret"}):
            url, headers = fetch._source(self.info, self.man)
        self.assertEqual(url, "https://api.github.com/repos/example/orbit-atlas/releases/assets/2")
        self.assertEqual(headers["Authorization"], "Bearer secret")
        self.assertEqual(headers["Accept"], "application/octet-stream")
        self.assertEqual(calls[0][0], "https://api.github.com/repos/example/orbit-atlas/releases/tags/v9")

    def test_without_a_token_the_public_url_is_used(self):
        calls, opener = self.fake_api({})
        with opener, patch.dict("os.environ", {"GITHUB_TOKEN": "", "GH_TOKEN": ""}):
            url, headers = fetch._source(self.info, self.man)
        self.assertEqual((url, calls), (self.info["url"], []))
        self.assertNotIn("Authorization", headers)

    def test_api_failures(self):
        def http_error(code):
            return fetch.urllib.error.HTTPError("https://api.github.com/x", code, "error", {}, None)

        with patch.dict("os.environ", {"GITHUB_TOKEN": "secret"}):
            _, opener = self.fake_api({"assets": []})
            with opener, self.assertRaisesRegex(FileNotFoundError, "has no asset"):
                fetch._source(self.info, self.man)
            for code in (401, 403, 404):
                _, opener = self.fake_api(http_error(code))
                with self.subTest(code=code), opener, self.assertRaisesRegex(RuntimeError, f"HTTP {code}"):
                    fetch._source(self.info, self.man)
            _, opener = self.fake_api(http_error(502))  # retried by _download
            with opener, self.assertRaises(fetch.urllib.error.HTTPError):
                fetch._source(self.info, self.man)

    def test_redirects_keep_the_token_only_on_the_same_host(self):
        first, second = start(RedirectHandler), start(RedirectHandler)
        for server in (first, second):
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        a = f"http://127.0.0.1:{first.server_port}"
        b = f"http://127.0.0.1:{second.server_port}"
        RedirectHandler.seen = []
        for target in (b + "/storage", a + "/same-host"):
            with fetch._open(f"{a}/hop?to={target}", {"Authorization": "Bearer secret",
                                                     "Range": "bytes=5-"}) as r:
                self.assertEqual(r.read(), b"ok")
        other_host, same_host = RedirectHandler.seen
        self.assertNotIn("Authorization", other_host)
        self.assertEqual(other_host["Range"], "bytes=5-")
        self.assertEqual(same_host["Authorization"], "Bearer secret")


if __name__ == "__main__":
    unittest.main()
