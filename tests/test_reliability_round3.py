"""Third agent test report: uncertainty after the last observation, orbit input checks,
flagged MPC fields, duplicate magnitudes and ITF coverage."""

import gzip
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from orbit_atlas import itf_index as itf
from orbit_atlas.atlas import lookup, search
from orbit_atlas.orbit_tools import itf_path_search, predict_orbit

WHEN = "2026-12-14T08:00:00Z"
# Horizons RA/Dec 3-sigma (arcsec) at X05 for WHEN, fetched 2026-12-13.
HORIZONS_3SIGMA = {"1999 OC4": 1127.1, "486958": 12.78, "136199": 0.036, "90377": 0.085}


class UncertaintyEstimateTests(unittest.TestCase):
    def test_estimate_tracks_horizons_within_a_factor_of_four(self):
        for name, horizons in HORIZONS_3SIGMA.items():
            with self.subTest(name=name):
                est = predict_orbit(name, WHEN, "X05")["reliability"]["uncertainty_3sigma_arcsec_estimate"]
                self.assertLess(est / horizons, 4)
                self.assertGreater(est / horizons, 0.25)

    def test_long_unobserved_orbit_is_not_good(self):
        r = predict_orbit("1999 OC4", WHEN, "X05")
        self.assertEqual(r["reliability"]["level"], "weak")
        self.assertGreater(r["reliability"]["years_outside_observed_arc"], 25)
        self.assertIn("arcminutes", r["warning"])
        self.assertIn("after the last observation", r["warning"])

    def test_recently_observed_orbits_stay_good(self):
        for name in ("Sedna", "Eris", "Arrokoth"):
            with self.subTest(name=name):
                self.assertEqual(predict_orbit(name, WHEN, "X05")["reliability"]["level"], "good")


class OrbitInputTests(unittest.TestCase):
    def elements(self):
        rec = lookup("Arrokoth")["records"][0]
        return {k: rec[k] for k in ("epoch_jd", "a_au", "e", "i_deg", "node_deg", "peri_deg", "ma_deg")}

    def test_wrong_frame_labels_are_rejected(self):
        for extra in ({"frame": "barycentric"}, {"center": "SSB"}, {"frame": "ICRF equatorial"}):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "heliocentric J2000 ecliptic"):
                predict_orbit(json.dumps({**self.elements(), **extra}), WHEN)

    def test_matching_frame_labels_and_unknown_keys(self):
        ok = predict_orbit(json.dumps({**self.elements(), "center": "Sun", "frame": "J2000 ecliptic"}), WHEN)
        self.assertNotIn("input_note", ok)
        noted = predict_orbit(json.dumps({**self.elements(), "H": 14, "color": "red"}), WHEN)
        self.assertIn("Ignored keys: H, color", noted["input_note"])
        self.assertEqual(noted["orbit"]["ignored_keys"], ["H", "color"])

    def test_every_missing_element_is_listed(self):
        orbit = {k: v for k, v in self.elements().items() if k not in ("peri_deg", "ma_deg", "e")}
        with self.assertRaisesRegex(ValueError, "Missing orbital elements: e; peri_deg; ma_deg or tp_jd"):
            predict_orbit(json.dumps(orbit), WHEN)


class CatalogFieldTests(unittest.TestCase):
    def test_flagged_fields_are_consistent_everywhere(self):
        rec = lookup("2016 LB89")["records"][0]
        self.assertIsNone(rec["mpc_last_obs"])
        self.assertEqual(rec["latest_obs"], rec["last_obs"])
        self.assertIn("do not use", rec["mpc_orbit"]["flagged"])
        self.assertEqual(search({"designation": "2016 LB89", "min_latest_obs": "2025-01-01"}), [])
        self.assertEqual(len(search({"designation": "2016 LB89", "max_latest_obs": "2016-12-31"})), 1)

    def test_dh_mag_changes_sign_with_direction(self):
        forward = lookup("2026 HF26")["records"][0]["possible_duplicates"][0]
        reverse = next(d for d in lookup("706")["records"][0]["possible_duplicates"] if d["designation"] == "2026 HF26")
        self.assertAlmostEqual(forward["dh_mag"], 0.27, places=2)  # 11.38 - 11.11
        self.assertAlmostEqual(reverse["dh_mag"], -forward["dh_mag"], places=6)

    def test_naif_id_and_numeric_condition_code(self):
        self.assertEqual(lookup("Pluto")["records"][0]["naif_id"], 999)
        self.assertEqual(search({"class": "TNO", "gt_q_au": 50, "max_condition_code": 5}, "-q_au", 10),
                         search({"class": "TNO", "gt_q_au": 50, "max_condition_code": "5"}, "-q_au", 10))


class ItfCoverageTests(unittest.TestCase):
    def test_outside_coverage_and_growth_note(self):
        line = f"{'lead':>12}  C{'2014 04 27.13269':17}{'14 10 21.92':12}{'-12 26 00.4':12}{'':21}W84"
        with TemporaryDirectory() as root:
            gz, db = Path(root) / "f.gz", Path(root) / "itf.sqlite3"
            gz.write_bytes(gzip.compress(line.encode()))
            itf.build(gz, db, minimum=1, source_time="fixture")
            with patch("orbit_atlas.itf_index.location", return_value=db):
                later = itf_path_search("2025 NQ549", "2030-01-01", "2031-01-01")
                self.assertEqual(later["status"], "outside_coverage")
                self.assertIn("says nothing about the sky", later["message"])
                inside = itf_path_search("486958", "2014-04-20", "2014-05-10")
                self.assertEqual(inside["status"], "searched")
                self.assertTrue(any("growth_arcsec_per_day is 0" in n for n in inside["notes"]))
                self.assertTrue(any("Only part of the window" in n for n in inside["notes"]))
                self.assertIn("its position can still sit far from the prediction", inside["message"])


if __name__ == "__main__":
    unittest.main()
