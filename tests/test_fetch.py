"""Downloader tests against a local HTTP server standing in for GitHub Releases."""

import gzip
import hashlib
import http.server
import json
import threading
import unittest
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from orbit_atlas import fetch


class RangeHandler(http.server.SimpleHTTPRequestHandler):
    """Serves files with HTTP Range support, as GitHub's release storage does."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = Path(self.translate_path(self.path))
        if not path.is_file():
            self.send_error(404)
            return
        data = path.read_bytes()
        start = 0
        rng = self.headers.get("Range")
        if rng:
            start = int(rng.split("=")[1].split("-")[0])
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        self.wfile.write(data[start:])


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


if __name__ == "__main__":
    unittest.main()
