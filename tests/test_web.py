"""The local web app answers every request with JSON, including failures."""

import json
import sqlite3
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from orbit_atlas import atlas

UTC = "2026-06-01T03:00:00Z"


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.quiet = patch.object(atlas.Handler, "log_message", lambda *args: None)
        cls.quiet.start()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), atlas.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.quiet.stop()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=60) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.load(e)

    def test_successful_requests(self):
        status, rows = self.get("/search?class=TNO&min_q_au=50&limit=2")
        self.assertEqual((status, len(rows)), (200, 2))
        status, body = self.get("/object?id=20136199")
        self.assertEqual((status, body["name"]), (200, "Eris"))

    def test_bad_input_is_400_with_a_message(self):
        for path, text in [
            ("/search?nonsense=1", "Unknown field"),
            ("/search?min_last_obs=yesterday", "YYYY-MM-DD"),
            ("/sky-match?ra_deg=1&dec_deg=2&utc=" + UTC, "sky match fields"),
            ("/sky-match?ra_deg=1&dec_deg=2&utc=" + UTC + "&observatory=X05&radius_arcsec=1&bogus=1",
             "sky match fields"),
            ("/predict?orbit=486958", "Supply utc"),
            ("/itf-path?orbit=486958&start=2020-01-01", "Supply end"),
            ("/predict?orbit=486958&utc=tomorrow", "UTC midpoint"),
            ("/object?id=abc", "invalid literal"),
        ]:
            with self.subTest(path=path):
                status, body = self.get(path)
                self.assertEqual(status, 400)
                self.assertIn(text, body["error"])
        self.assertEqual(self.get("/object?id=-999999999")[0], 404)
        self.assertEqual(self.get("/nowhere")[0], 404)

    def test_server_side_failures_are_json(self):
        def crash(*args, **kwargs):
            raise TypeError("a bug inside sky_match")

        url = f"/sky-match?ra_deg=1&dec_deg=2&utc={UTC}&observatory=X05&radius_arcsec=1"
        with patch("orbit_atlas.sky_match.sky_match", crash), patch("traceback.print_exc"):
            status, body = self.get(url)
        self.assertEqual(status, 500)
        self.assertIn("Internal error (TypeError)", body["error"])

        def no_orbit(*args):
            raise ArithmeticError("Kepler solver did not converge")

        with patch("orbit_atlas.orbit_tools.predict_orbit", no_orbit):
            status, body = self.get(f"/predict?orbit=486958&utc={UTC}")
        self.assertEqual(status, 400)
        self.assertIn("could not be computed", body["error"])

        with patch.object(atlas, "connect", side_effect=FileNotFoundError("The catalog database is not downloaded.")):
            status, body = self.get("/search?class=TNO")
        self.assertEqual((status, body["error"]), (503, "The catalog database is not downloaded."))

        with patch.object(atlas, "connect", side_effect=sqlite3.DatabaseError("file is not a database")):
            status, body = self.get("/object?id=1")
        self.assertEqual(status, 500)
        self.assertIn("file is not a database", body["error"])


class ResolveTests(unittest.TestCase):
    def test_number_and_name_forms(self):
        with closing(atlas.connect()) as c:
            eris = atlas.resolve(c, "Eris")
            self.assertEqual(len(eris), 1)
            for label in ["(136199) Eris", "136199 Eris", "(136199)  eris", "136199"]:
                with self.subTest(label=label):
                    self.assertEqual(atlas.resolve(c, label), eris)
            self.assertEqual(atlas.resolve(c, "(612911) 2004 XR190"), atlas.resolve(c, "2004 XR190"))
            self.assertEqual(atlas.resolve(c, "(1) Eris"), [])  # a number and name that disagree
            self.assertEqual(atlas.resolve(c, "2099 ZZ999"), [])


if __name__ == "__main__":
    unittest.main()
