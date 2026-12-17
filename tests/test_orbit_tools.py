"""Tests for supplied-orbit predictions and the ITF path search."""

import gzip
import json
import math
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from orbit_atlas import itf_index as itf
from orbit_atlas import orbit_tools as ot
from orbit_atlas import sky_match as sky

UTC = "2026-06-01T03:00:00Z"
ARROKOTH = (298.3647480121, -19.1402808003)
RL00JS0 = {"label": "RL00js0", "epoch_jd": 2460862.0, "a_au": 98.8707, "e": 0.40408,
           "i_deg": 39.9071, "node_deg": 78.258, "peri_deg": 124.074, "ma_deg": 18.059,
           "arc": ["2016-06-07", "2026-06-12"]}


def mpc80(track, when, ra, dec, station="W84"):
    day = when.day + (when.hour * 3600 + when.minute * 60 + when.second + when.microsecond / 1e6) / 86400
    h = ra / 15
    hh, mm = int(h), int((h - int(h)) * 60)
    ss = (h - hh - mm / 60) * 3600
    sign = "-" if dec < 0 else "+"
    d = abs(dec)
    dd, dm = int(d), int((d - int(d)) * 60)
    ds = (d - dd - dm / 60) * 3600
    return (f"{track:>12}  C{when.year:04d} {when.month:02d} {day:08.5f} "
            f"{hh:02d} {mm:02d} {ss:05.2f} {sign}{dd:02d} {dm:02d} {ds:04.1f}"
            f"{'':22}{station:3}").encode("ascii")


class OrbitInputTests(unittest.TestCase):
    def test_bad_orbits(self):
        good = dict(RL00JS0)
        for change in [dict(e=1.0), dict(e=None), dict(a_au=-1), dict(i_deg=200),
                       dict(ma_deg=None), dict(epoch_jd=None), dict(arc=["2025-01-01"])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                ot.parse_orbit({**good, **change})
        for text in ["", "{not json", "no such object 12345", "ATLAS", "Phobos"]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                ot.parse_orbit(text)

    def test_q_form_matches_a_form(self):
        a = ot.parse_orbit(RL00JS0)
        b = ot.parse_orbit({**RL00JS0, "a_au": None, "q_au": RL00JS0["a_au"] * (1 - RL00JS0["e"])})
        self.assertAlmostEqual(a["a_au"], b["a_au"], places=9)
        t = sky._time(UTC)
        self.assertEqual(ot.position(a, ot.observer(t, "X05"))[:2], ot.position(b, ot.observer(t, "X05"))[:2])


class PredictionTests(unittest.TestCase):
    def test_catalog_orbit_matches_sky_match(self):
        p = ot.predict_orbit("486958", UTC, "X05")
        self.assertLess(math.hypot(*sky._offset(ARROKOTH, (p["ra_deg"], p["dec_deg"]))), 0.001)
        self.assertAlmostEqual(p["motion"]["east_arcsec_h"], -1.81, delta=0.02)
        g = ot.predict_orbit("486958", UTC, "500")
        self.assertLess(math.hypot(*sky._offset(ARROKOTH, (g["ra_deg"], g["dec_deg"]))), 1.0)
        f = ot.predict_orbit("486958", UTC, "F51")  # any ground-based MPC code works
        self.assertLess(math.hypot(*sky._offset(ARROKOTH, (f["ra_deg"], f["dec_deg"]))), 1.0)
        with self.assertRaises(ValueError):
            ot.predict_orbit("486958", UTC, "ZZZ")

    def test_json_orbit_in_sky_match(self):
        row = ot.parse_orbit("486958")
        elements = {k: row[k] for k in ("epoch_jd", "a_au", "e", "i_deg", "node_deg", "peri_deg", "ma_deg")}
        result = sky.sky_match(*ARROKOTH, UTC, "X05", 1, orbit=json.dumps(elements))
        s = result["supplied_orbit"]
        self.assertLess(s["separation_arcsec"], 0.01)
        self.assertTrue(s["within_first_radius"])
        self.assertIsNone(sky.sky_match(*ARROKOTH, UTC, "X05", 1)["supplied_orbit"])
        paired = sky.sky_match(*ARROKOTH, UTC, "X05", 1, 298.36422, -19.14036,
                               "2026-06-01T04:00:00Z", orbit="486958")["supplied_orbit"]
        self.assertIn("separation2_arcsec", paired)
        self.assertLess(paired["motion_error_arcsec_h"], 1.0)


class PathSearchTests(unittest.TestCase):
    def test_synthetic_index(self):
        orb = ot.parse_orbit("486958")
        def at(iso):
            t = sky._time(iso)
            ra, dec, _, _ = ot.position(orb, ot.observer(t, "W84"))
            return t, ra, dec
        rows = []
        for track, iso in [("good1", "2020-05-01T05:00:00Z"), ("good1", "2020-05-01T06:00:00Z"),
                           ("good2", "2020-05-03T05:00:00Z"), ("good2", "2020-05-03T05:40:00Z")]:
            t, ra, dec = at(iso)
            rows.append(mpc80(track, t, ra, dec))
        t, ra, dec = at("2020-05-02T05:00:00Z")
        rows.append(mpc80("decoy", t, ra + 2 / 3600, dec))
        t2 = t + timedelta(hours=1)
        rows.append(mpc80("decoy", t2, ra + 2 / 3600 + 30 / 3600, dec))  # 30"/h eastward
        rows.append(mpc80("far", t, ra + 1, dec))
        with TemporaryDirectory() as root:
            gz, db = Path(root) / "f.gz", Path(root) / "itf.sqlite3"
            with gzip.open(gz, "wb") as f:
                f.write(b"\n".join(rows))
            itf.build(gz, db, minimum=1, source_time="fixture")
            with patch("orbit_atlas.itf_index.location", return_value=db):
                r = ot.itf_path_search("486958", "2020-04-25", "2020-05-10", radius_arcsec=5)
                self.assertEqual(r["status"], "searched")
                self.assertEqual(sorted(l["tracklet"] for l in r["leads"]), ["good1", "good2"])
                self.assertTrue(all(l["status"] == "motion_consistent" for l in r["leads"]))
                self.assertTrue(all(l["separation_arcsec"] < 0.5 for l in r["leads"]))
                self.assertEqual(r["motion_inconsistent_excluded"], 1)
                # Tracklet counts add up: every candidate tracklet is a lead or was excluded.
                self.assertEqual(r["candidate_tracklets"], r["lead_count"] + r["motion_inconsistent_excluded"])
                self.assertGreaterEqual(r["candidate_observations"], r["candidate_tracklets"])
                self.assertNotIn("candidates_in_radius", r)
                # Six years before the epoch a TNO's two-body error was about a minute of arc;
                # the perturbed model's is hundredths of an arcsecond.
                self.assertLess(r["reliability"]["model_error_arcsec_estimate"], 0.1)
                self.assertEqual(r["leads"][0]["tracklet_first_utc"][:10], r["leads"][0]["utc"][:10])
                both = ot.itf_path_search("486958", "2020-04-25", "2020-05-10", radius_arcsec=5,
                                          include_inconsistent=True)
                self.assertIn("decoy", [l["tracklet"] for l in both["leads"]])
                none = ot.itf_path_search("486958", "2021-01-01", "2021-02-01", radius_arcsec=5)
                self.assertEqual(none["leads"], [])
                with self.assertRaises(ValueError):
                    ot.itf_path_search("486958", "2020-05-10", "2020-04-25")
            with patch("orbit_atlas.itf_index.location", return_value=Path(root) / "missing.sqlite3"):
                self.assertEqual(ot.itf_path_search("486958", "2020-04-25", "2020-05-10")["status"],
                                 "not_installed")

    def test_chance_control(self):
        orb = ot.parse_orbit("486958")
        def track(name, shift, t, north=0.0):
            # Two observations an hour apart on a (shifted) predicted path, north arcsec off it.
            out = []
            for when in (t, t + timedelta(hours=1)):
                ra, dec = ot.position(orb, ot.observer(when, "W84"))[:2]
                ra, dec = shift(ra, dec)
                out.append(mpc80(name, when, ra, dec + north / 3600))
            return out
        same = ot._ecliptic_shift(0)
        t = sky._time("2020-05-02T05:00:00Z")
        rows = (track("real", same, t) + track("near4", same, t + timedelta(days=2), north=4)
                + track("plant1", ot._ecliptic_shift(1), t, north=3)
                + track("plant2", ot._ecliptic_shift(-1), t + timedelta(days=1), north=3))
        with TemporaryDirectory() as root:
            gz, db = Path(root) / "f.gz", Path(root) / "itf.sqlite3"
            with gzip.open(gz, "wb") as f:
                f.write(b"\n".join(rows))
            itf.build(gz, db, minimum=1, source_time="fixture")
            with patch("orbit_atlas.itf_index.location", return_value=db):
                plain = ot.itf_path_search("486958", "2020-04-25", "2020-05-10", radius_arcsec=5)
                self.assertNotIn("chance_control", plain)
                self.assertNotIn("chance_leads_as_close", plain["leads"][0])
                r = ot.itf_path_search("486958", "2020-04-25", "2020-05-10", radius_arcsec=5, control_paths=4)
                c = r["chance_control"]
                self.assertEqual([p["offset_deg"] for p in c["per_path"]], [1, -1, 2, -2])
                self.assertEqual([p["motion_consistent"] for p in c["per_path"]], [1, 1, 0, 0])
                self.assertEqual(c["expected_chance_leads"]["motion_consistent"], 0.5)
                self.assertEqual(c["zero_means_below"], 0.75)
                self.assertGreater(c["closest_to_real_path_deg"], c["minimum_clearance_deg"])
                # The planted tracklets sit 3" (0.6 radius) from their paths: chance matches "near4"
                # at 4" but not "real", on the prediction.
                chance = {l["tracklet"]: l["chance_leads_as_close"] for l in r["leads"]}
                self.assertEqual(chance, {"real": 0.0, "near4": 0.5})
                self.assertEqual([l["tracklet"] for l in plain["leads"]], [l["tracklet"] for l in r["leads"]])
                # The summary an agent reports: counts, the chance rate when measured, and alternatives.
                self.assertIn("2 leads along the path (2 motion-consistent", plain["summary"])
                self.assertIn("rerun with control_paths=8", plain["summary"])
                self.assertIn("averaged 0.5 motion-consistent chance leads", r["summary"])
                self.assertIn("unlikely explanation", r["summary"])  # "real" has chance 0
                none = ot.itf_path_search("486958", "2020-05-03", "2020-05-03", radius_arcsec=5)
                self.assertTrue(none["summary"].startswith("No leads along the path."))
                outside = ot.itf_path_search("486958", "2021-01-01", "2021-02-01", radius_arcsec=5)
                self.assertTrue(outside["summary"].startswith("Nothing was searched"))
                # A radius of degrees pushes control paths beyond 60 degrees of longitude.
                wide = ot.itf_path_search("486958", "2020-04-25", "2020-05-10", radius_arcsec=7200,
                                          max_radius_arcsec=36000, growth_arcsec_per_day=3600,
                                          control_paths=8)["chance_control"]
                self.assertTrue(wide["skipped_offsets_deg"])
                self.assertTrue(all(abs(p["offset_deg"]) <= 60 for p in wide["per_path"]))
        for bad in (1, 3, 26, -2, 2.5):
            with self.subTest(control_paths=bad), self.assertRaises(ValueError):
                ot.itf_path_search("486958", "2020-04-25", "2020-05-10", control_paths=bad)

    def test_summary_flags_leads_that_share_a_night(self):
        def lead(name, day):
            return {"tracklet": name, "utc": f"2023-08-{day}T08:00:00Z", "status": "motion_consistent",
                    "chance_leads_as_close": 0.0}
        control = {"paths": 8, "expected_chance_leads": {"motion_consistent": 0.0}, "zero_means_below": 0.375}
        both = ot._path_summary([lead("a", 13), lead("b", 13)], False, 0, control)
        self.assertIn("share a night (2023-08-13)", both)
        self.assertIn("fewer than 0.375 per path", both)
        apart = ot._path_summary([lead("a", 13), lead("b", 14)], False, 0, control)
        self.assertNotIn("share a night", apart)
        weak = ot._path_summary([{**lead("a", 13), "chance_leads_as_close": 0.9}], False, 0, control)
        self.assertIn("explains even the closest", weak)

    def test_ecliptic_shift_keeps_latitude(self):
        for ra, dec in ((298.36, -19.14), (10.0, 60.0), (180.0, -5.0)):
            moved = ot._ecliptic_shift(3)(ra, dec)
            self.assertAlmostEqual(ot._ecliptic_latitude(*moved), ot._ecliptic_latitude(ra, dec), places=9)
            back = ot._ecliptic_shift(-3)(*moved)
            self.assertLess(math.hypot(*sky._offset((ra, dec), back)), 1e-6)

    def test_old_index_upgrade(self):
        orb = ot.parse_orbit("486958")
        t = sky._time("2020-05-01T05:00:00Z")
        ra, dec, _, _ = ot.position(orb, ot.observer(t, "W84"))
        with TemporaryDirectory() as root:
            gz, db = Path(root) / "f.gz", Path(root) / "itf.sqlite3"
            with gzip.open(gz, "wb") as f:
                f.write(mpc80("solo", t, ra, dec))
            itf.build(gz, db, minimum=1, source_time="fixture")
            with closing(itf.connect(db)) as c:
                self.assertTrue(itf.has_path_index(c))
                plan = " ".join(r[3] for r in c.execute(
                    "EXPLAIN QUERY PLAN SELECT o.line FROM obs o JOIN (SELECT 1 AS cell, 0 AS t0, 1 AS t1) p"
                    " ON o.cell = p.cell AND o.utc_us >= p.t0 AND o.utc_us < p.t1"))
                self.assertIn(itf.PATH_INDEX, plan)
            with closing(sqlite3.connect(db)) as c:  # an index built before the path index existed
                c.execute("DROP INDEX " + itf.PATH_INDEX)
            with patch("orbit_atlas.itf_index.location", return_value=db):
                old = ot.itf_path_search("486958", "2020-04-30", "2020-05-02", radius_arcsec=5)
                self.assertIn("index_note", old)
                self.assertEqual([l["tracklet"] for l in old["leads"]], ["solo"])
                self.assertTrue(itf.upgrade(db))
                self.assertFalse(itf.upgrade(db))
                new = ot.itf_path_search("486958", "2020-04-30", "2020-05-02", radius_arcsec=5)
                self.assertNotIn("index_note", new)
                self.assertEqual(new["leads"], old["leads"])

    def test_status_without_an_index(self):
        with TemporaryDirectory() as root:
            for flag in ("--status", "--upgrade"):
                with self.subTest(flag=flag):
                    done = subprocess.run(
                        [sys.executable, "-m", "orbit_atlas.itf_index", flag],
                        env={**os.environ, "ORBIT_ATLAS_ITF": str(Path(root) / "none.sqlite3")},
                        cwd=Path(__file__).resolve().parent.parent, capture_output=True, text=True)
                    self.assertEqual(done.returncode, 1)
                    self.assertIn("No ITF index at", done.stderr)
                    self.assertNotIn("Traceback", done.stderr)

    def test_real_index_recovers_rl00js0(self):
        path = itf.location()
        if not path.is_file():
            self.skipTest("local ITF index not installed")
        r = ot.itf_path_search(json.dumps(RL00JS0), "2025-06-01", "2025-08-01", radius_arcsec=10)
        tracklets = {l["tracklet"] for l in r["leads"]}
        if "RL00js0" not in tracklets and r["lead_count"] == 0:
            self.skipTest("RL00js0 not in this ITF snapshot (it may have been linked)")
        self.assertEqual(tracklets, {"RL00js0"})
        self.assertTrue(any(l["status"] == "motion_consistent" for l in r["leads"]))


class LimitsAndCommandLineTests(unittest.TestCase):
    def test_path_search_limits(self):
        good = dict(orbit="486958", start="2020-01-01", end="2020-02-01")
        for change in [dict(radius_arcsec=0), dict(radius_arcsec=7201), dict(growth_arcsec_per_day=-1),
                       dict(max_radius_arcsec=10, radius_arcsec=20), dict(max_radius_arcsec=36001),
                       dict(limit=0), dict(limit=501), dict(radius_arcsec="nan"),
                       dict(start="1971-12-31"), dict(end="2100-01-01"), dict(start="2020/01/01"),
                       dict(end="2019-12-31")]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                ot.itf_path_search(**{**good, **change})

    def test_corrupt_index_is_reported_not_raised(self):
        with TemporaryDirectory() as root:
            bad = Path(root) / "itf.sqlite3"
            bad.write_bytes(b"not a database" * 100)
            with patch("orbit_atlas.itf_index.location", return_value=bad):
                r = ot.itf_path_search("486958", "2020-04-25", "2020-05-10")
        self.assertEqual((r["status"], r["leads"]), ("unavailable", []))
        self.assertIn("ITF not searched", r["message"])

    def test_predict_command(self):
        done = subprocess.run(
            [sys.executable, "-m", "orbit_atlas.orbit_tools", "predict", "486958", "--utc", UTC,
             "--observatory", "x05"], cwd=Path(__file__).resolve().parent.parent,
            capture_output=True, text=True, check=True)
        out = json.loads(done.stdout)
        self.assertEqual(out["observatory"], "X05")
        self.assertLess(math.hypot(*sky._offset(ARROKOTH, (out["ra_deg"], out["dec_deg"]))), 0.001)
        self.assertEqual(out["orbit"]["designation"], "486958")


if __name__ == "__main__":
    unittest.main()
