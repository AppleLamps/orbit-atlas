"""Parsing and building the local MPC Isolated Tracklet File index."""

import errno
import gzip
import io
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from orbit_atlas import itf_index as itf


def mpc(track="K26A00Z", when="2020 05 01.25", ra="12 00 00.00", dec="-45 30 00.0",
        station="W84", note="C"):
    return f"{track:>12}  {note}{when:17}{ra:12}{dec:12}{'':21}{station:3}".encode("ascii")


def gz(path, lines):
    with gzip.open(path, "wb") as f:
        f.write(b"\n".join(lines) + b"\n")
    return path


class ParseTests(unittest.TestCase):
    def test_fields(self):
        raw = mpc()
        self.assertEqual(len(raw), 80)
        line, tracklet, station, utc_us, ra, dec, cell, kept = itf.parse(7, raw)
        self.assertEqual((line, tracklet, station, kept), (7, "K26A00Z", "W84", raw))
        when = datetime(2020, 5, 1, 6, tzinfo=timezone.utc)
        self.assertEqual(utc_us, itf.utc_us(when))
        self.assertEqual(itf.iso(utc_us), "2020-05-01T06:00:00Z")
        self.assertAlmostEqual(ra, 180.0, places=9)
        self.assertAlmostEqual(dec, -45.5, places=9)
        self.assertEqual(cell, itf.cell(180.0, -45.5))

    def test_negative_zero_degrees_keeps_its_sign(self):
        self.assertAlmostEqual(itf.parse(1, mpc(dec="-00 30 00.0"))[5], -0.5)
        self.assertAlmostEqual(itf.parse(1, mpc(dec="+00 30 00.0"))[5], 0.5)

    def test_fractional_day_to_microseconds(self):
        utc_us = itf.parse(1, mpc(when="2020 05 01.000001"))[3]
        self.assertEqual(utc_us - itf.utc_us(datetime(2020, 5, 1, tzinfo=timezone.utc)), 86_400)

    def test_rejected_lines(self):
        good = mpc()
        for label, raw in {
            "short": good[:79], "long": good + b" ",
            "satellite second line": mpc(note="s"), "roving second line": mpc(note="v"),
            "radar": mpc(note="R"), "two-character station": mpc(station="W8"),
            "station punctuation": mpc(station="W8!"), "hour 24": mpc(ra="24 00 00.00"),
            "minute 60": mpc(ra="12 60 00.00"), "declination 91": mpc(dec="+91 00 00.0"),
            "no sign": mpc(dec=" 45 30 00.0"), "month 13": mpc(when="2020 13 01.25"),
            "day nan": mpc(when="2020 05 nan"), "missing field": mpc(ra="12 00"),
            "not ascii": good[:20] + "é".encode() + good[22:],
        }.items():
            with self.subTest(label):
                if label not in ("short", "long"):
                    self.assertEqual(len(raw), 80)  # rejected for its content, not its length
                self.assertIsNone(itf.parse(1, raw))


class CellAndTimeTests(unittest.TestCase):
    def test_cell_edges(self):
        self.assertEqual(itf.cell(0, -90), 0)
        self.assertEqual(itf.cell(359.999, 89.999), 89 * 180 + 179)
        self.assertEqual(itf.cell(0, 90), itf.cell(0, 89.999))  # the pole joins the top band
        self.assertEqual(itf.cell(360, 0), itf.cell(0, 0))
        self.assertEqual(itf.cell(-1, 0), itf.cell(359, 0))

    def test_utc_microseconds_round_trip(self):
        for when in [datetime(1972, 1, 1, tzinfo=timezone.utc),
                     datetime(2026, 6, 1, 3, 4, 5, 678901, tzinfo=timezone.utc),
                     datetime(2099, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)]:
            with self.subTest(when=when):
                self.assertEqual(itf.iso(itf.utc_us(when)), when.isoformat().replace("+00:00", "Z"))
                self.assertEqual(itf.utc_us(when), round(when.timestamp() * 1_000_000))
        local = datetime(2026, 6, 1, 8, 0, tzinfo=timezone(timedelta(hours=5)))
        self.assertEqual(itf.utc_us(local), itf.utc_us(datetime(2026, 6, 1, 3, tzinfo=timezone.utc)))


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "itf.sqlite3"
        quiet = patch("sys.stdout", io.StringIO())  # build() reports progress
        quiet.start()
        self.addCleanup(quiet.stop)

    def build(self, lines, **kw):
        return itf.build(gz(self.root / "itf.txt.gz", lines), self.db, minimum=kw.pop("minimum", 1),
                         source_time="fixture", **kw)

    def count(self):
        with closing(itf.connect(self.db)) as c:
            return c.execute("SELECT count(*) FROM obs").fetchone()[0]

    def test_snapshot_contents(self):
        lines = [mpc(track="a", when="2020 05 02.5"), b"header text", mpc(track="b", when="2020 05 01.5"),
                 mpc(note="s")]
        meta = self.build(lines)
        self.assertEqual(meta["source_url"], itf.URL)
        self.assertEqual((meta["observations"], meta["unindexed_lines"]), (2, 2))
        self.assertEqual((meta["first_utc"], meta["last_utc"]), ("2020-05-01T12:00:00Z", "2020-05-02T12:00:00Z"))
        with closing(itf.connect(self.db)) as c:
            self.assertEqual(itf.metadata(c)["sha256"], meta["sha256"])
            self.assertEqual([r[0] for r in c.execute("SELECT line FROM raw_other ORDER BY line")], [2, 4])
            self.assertEqual(c.execute("SELECT raw FROM raw_other WHERE line=2").fetchone()[0], b"header text")
            self.assertEqual({r[0] for r in c.execute("SELECT tracklet FROM obs")}, {"a", "b"})
            self.assertTrue(itf.has_path_index(c))
        self.assertEqual(list(self.root.glob(".atlas-itf-*")), [])

    def test_refusals_leave_existing_files_alone(self):
        source = gz(self.root / "itf.txt.gz", [mpc()])
        with self.assertRaisesRegex(ValueError, "must differ"):
            itf.build(source, source, minimum=1)
        with self.assertRaisesRegex(ValueError, "main orbit catalog"):
            itf.build(source, self.root / "solar_system.sqlite", minimum=1)
        other = self.root / "other.sqlite3"
        with closing(sqlite3.connect(other)) as c:
            c.execute("CREATE TABLE keep(x)")
            c.commit()
        with self.assertRaisesRegex(ValueError, "not an Orbit Atlas ITF index"):
            itf.build(source, other, minimum=1)
        with closing(sqlite3.connect(other)) as c:
            self.assertEqual(c.execute("SELECT name FROM sqlite_master").fetchall(), [("keep",)])

    def test_failed_rebuild_keeps_the_previous_snapshot(self):
        self.build([mpc(track=str(i)) for i in range(3)])
        with self.assertRaisesRegex(ValueError, "Previous ITF index left in place"):
            self.build([mpc()], minimum=2)
        self.assertEqual(self.count(), 3)
        self.assertEqual(list(self.root.glob(".atlas-itf-*")), [])
        self.build([mpc()])
        self.assertEqual(self.count(), 1)

    def test_full_size_build_checks_disk_space(self):
        with patch.object(itf.shutil, "disk_usage", return_value=itf.shutil._ntuple_diskusage(1, 1, 0)):
            with self.assertRaisesRegex(OSError, "4 GB free"):
                self.build([mpc()], minimum=1_000_000)

    def test_schema_version_is_checked(self):
        self.build([mpc()])
        with closing(sqlite3.connect(self.db)) as c:
            c.execute("UPDATE metadata SET value='0' WHERE key='schema_version'")
            c.commit()
        with closing(itf.connect(self.db)) as c, self.assertRaisesRegex(ValueError, "Refresh the ITF index"):
            itf.metadata(c)


class LocationTests(unittest.TestCase):
    def test_precedence(self):
        with TemporaryDirectory() as root:
            root = Path(root)
            config, legacy = root / "data" / "itf-location.json", root / "itf-location.json"
            config.parent.mkdir()
            with patch.multiple(itf, CONFIG=config, LEGACY_CONFIG=legacy, DATA=root / "data"), \
                    patch.dict("os.environ", {"ORBIT_ATLAS_ITF": ""}):
                self.assertEqual(itf.location(), root / "data" / "itf.sqlite3")
                legacy.write_text(json.dumps({"sqlite": str(root / "legacy.sqlite3")}))
                self.assertEqual(itf.location(), (root / "legacy.sqlite3").resolve())
                itf.activate(root / "chosen.sqlite3")
                self.assertEqual(json.loads(config.read_text()), {"sqlite": str((root / "chosen.sqlite3").resolve())})
                self.assertEqual(itf.location(), (root / "chosen.sqlite3").resolve())
                with patch.dict("os.environ", {"ORBIT_ATLAS_ITF": str(root / "env.sqlite3")}):
                    self.assertEqual(itf.location(), (root / "env.sqlite3").resolve())
                self.assertEqual(sorted(p.name for p in config.parent.iterdir()), ["itf-location.json"])


class DownloadTests(unittest.TestCase):
    def test_incomplete_download_is_removed(self):
        class Response(io.BytesIO):
            headers = {"Content-Length": "999", "Last-Modified": "Sun, 13 Dec 2026 00:00:00 GMT"}

        with TemporaryDirectory() as root, patch.object(itf, "urlopen", return_value=Response(b"short")):
            with self.assertRaisesRegex(OSError, "Incomplete ITF download"):
                itf.fetch(Path(root))
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_complete_download(self):
        class Response(io.BytesIO):
            headers = {"Content-Length": "5", "Last-Modified": "Sun, 13 Dec 2026 00:00:00 GMT"}

        with TemporaryDirectory() as root, patch.object(itf, "urlopen", return_value=Response(b"bytes")):
            path, stamp, origin = itf.fetch(Path(root))
            self.assertEqual((path.read_bytes(), stamp, origin),
                             (b"bytes", "Sun, 13 Dec 2026 00:00:00 GMT", itf.URL))

    def test_primary_url(self):
        self.assertEqual(itf.URL, "https://data.minorplanetcenter.net/iau/ITF/itf.txt.gz")

    def test_falls_back_when_primary_fails(self):
        class Response(io.BytesIO):
            headers = {"Content-Length": "5", "Last-Modified": "Sun, 13 Dec 2026 00:00:00 GMT"}

        calls = []

        def urlopen(req, timeout=50):
            calls.append(req.full_url)
            if req.full_url == itf.URL:
                raise OSError("TLS handshake failed")
            return Response(b"bytes")

        with TemporaryDirectory() as root, patch.object(itf, "urlopen", side_effect=urlopen):
            path, stamp, origin = itf.fetch(Path(root))
            self.assertEqual(calls, [itf.URL, itf.FALLBACK_URL])
            self.assertEqual((path.read_bytes(), stamp, origin),
                             (b"bytes", "Sun, 13 Dec 2026 00:00:00 GMT", itf.FALLBACK_URL))


    def test_disk_full_does_not_try_the_other_mirror(self):
        class Response(io.BytesIO):
            headers = {"Content-Length": "5"}

        class FullDisk(io.BytesIO):
            def write(self, data):
                raise OSError(errno.ENOSPC, "No space left on device")

        calls = []

        def urlopen(req, timeout=50):
            calls.append(req.full_url)
            return Response(b"bytes")

        real_open = Path.open

        def open_cache(path, mode="r", *a, **kw):
            return FullDisk() if path.name.startswith(".atlas-itf-") and "w" in mode else real_open(path, mode, *a, **kw)

        with TemporaryDirectory() as root, patch.object(itf, "urlopen", side_effect=urlopen), \
                patch.object(Path, "open", open_cache):
            with self.assertRaises(OSError) as caught:
                itf.fetch(Path(root))
            self.assertEqual(caught.exception.errno, errno.ENOSPC)
            self.assertNotIsInstance(caught.exception, itf.TransportError)
            self.assertEqual(calls, [itf.URL])
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_incomplete_download_does_not_try_the_other_mirror(self):
        class Response(io.BytesIO):
            headers = {"Content-Length": "999"}

        calls = []

        def urlopen(req, timeout=50):
            calls.append(req.full_url)
            return Response(b"short")

        with TemporaryDirectory() as root, patch.object(itf, "urlopen", side_effect=urlopen):
            with self.assertRaisesRegex(OSError, "Incomplete ITF download"):
                itf.fetch(Path(root))
            self.assertEqual(calls, [itf.URL])

    def test_falls_back_after_connection_reset_mid_transfer(self):
        class Dropped(io.BytesIO):
            headers = {"Content-Length": "5"}

            def read(self, *a):
                raise ConnectionResetError("reset by peer")

        class Response(io.BytesIO):
            headers = {"Content-Length": "5"}

        def urlopen(req, timeout=50):
            return Dropped() if req.full_url == itf.URL else Response(b"bytes")

        with TemporaryDirectory() as root, patch.object(itf, "urlopen", side_effect=urlopen):
            path, _, origin = itf.fetch(Path(root))
            self.assertEqual((path.read_bytes(), origin), (b"bytes", itf.FALLBACK_URL))
            self.assertEqual(sorted(Path(root).iterdir()), [path])

    def test_both_mirrors_failing_reports_both_errors(self):
        def urlopen(req, timeout=50):
            if req.full_url == itf.URL:
                raise URLError("TLS handshake failed")
            raise HTTPError(req.full_url, 503, "Service Unavailable", {}, None)

        with TemporaryDirectory() as root, patch.object(itf, "urlopen", side_effect=urlopen):
            with self.assertRaises(itf.TransportError) as caught:
                itf.fetch(Path(root))
            self.assertEqual(list(Path(root).iterdir()), [])
        message = str(caught.exception)
        self.assertIn("TLS handshake failed", message)
        self.assertIn("503", message)
        chain, exc = [], caught.exception
        while exc is not None:
            chain.append(exc)
            exc = exc.__cause__ or exc.__context__
        self.assertTrue(any(isinstance(e, URLError) and "TLS handshake" in str(e) for e in chain))
        self.assertTrue(any(isinstance(e, HTTPError) for e in chain))


if __name__ == "__main__":
    unittest.main()
