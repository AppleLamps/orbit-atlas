"""Prediction reliability, orbit input checks and search input handling (from the agent test report)."""

import json
import unittest

from orbit_atlas import sky_match as sky
from orbit_atlas.atlas import lookup, search, snapshot_date
from orbit_atlas.orbit_tools import parse_orbit, predict_orbit

ARROKOTH = {"epoch_jd": None}  # filled from the catalog in setUpClass


class ReliabilityTests(unittest.TestCase):
    def test_unconstrained_orbit_is_flagged(self):
        # 2013 NH83: one night, condition code 9, sigma_q about 1e8 AU.
        r = predict_orbit("2013 NH83", "2026-12-14T00:00:00Z", "500")
        self.assertEqual(r["reliability"]["level"], "unconstrained")
        self.assertIn("essentially unconstrained", r["warning"])
        self.assertIn("observed on a single night", r["reliability"]["reasons"])
        self.assertEqual(r["reliability"]["condition_code"], "9")
        self.assertEqual(list(r)[0], "warning")  # the warning comes first in the result

    def test_short_arc_orbit_is_unconstrained_or_weak(self):
        r = predict_orbit("2025 NQ549", "2023-08-13T13:00:00Z", "X05")
        self.assertIn(r["reliability"]["level"], ("weak", "unconstrained"))
        self.assertTrue(r["warning"])

    def test_good_orbit_near_epoch_has_no_warning(self):
        for name, when in (("Sedna", "2027-01-01T00:00:00Z"), ("Arrokoth", "2026-06-01T03:00:00Z")):
            with self.subTest(name=name):
                r = predict_orbit(name, when, "X05")
                self.assertEqual(r["reliability"]["level"], "good")
                self.assertIsNone(r["reliability"]["warning"])
                self.assertNotIn("warning", r)

    def test_far_from_epoch_the_planets_keep_ceres_on_track(self):
        # Horizons puts Ceres 1.2 degrees from the two-body position in 2036; the perturbed
        # model stays within 0.04 arcsec of it out to 2041.
        r = predict_orbit("Ceres", "2035-01-01T00:00:00Z", "500")
        self.assertEqual(r["reliability"]["level"], "good")
        self.assertLess(r["reliability"]["model_error_arcsec_estimate"], 5)
        self.assertIn("planets", r["model"])
        near = predict_orbit("Ceres", "2026-12-14T08:00:00Z", "500")["reliability"]
        self.assertEqual(near["level"], "good")

    def test_beyond_a_century_the_model_is_two_body(self):
        r = predict_orbit("3D", "2027-01-01T00:00:00Z", "500")
        self.assertIn("Two-body", r["model"])
        self.assertIn("two-body model error", r["warning"])

    def test_supplied_orbit_has_unknown_reliability(self):
        orbit = {"epoch_jd": 2461000.5, "a_au": 44.0, "e": 0.05, "i_deg": 2.0,
                 "node_deg": 150.0, "peri_deg": 180.0, "ma_deg": 10.0}
        r = predict_orbit(json.dumps(orbit), "2026-06-01T00:00:00Z", "500")
        self.assertEqual(r["reliability"]["level"], "unknown")
        self.assertIn("no uncertainty information", r["warning"])

    def test_sky_match_supplied_orbit_carries_reliability(self):
        result = sky.sky_match(298.3647480121, -19.1402808003, "2026-06-01T03:00:00Z", "X05", 1,
                               orbit="Arrokoth")
        self.assertEqual(result["supplied_orbit"]["reliability"]["level"], "good")


class OrbitInputTests(unittest.TestCase):
    def catalog_elements(self, name):
        rec = lookup(name)["records"][0]
        return {k: rec[k] for k in ("epoch_jd", "a_au", "q_au", "e", "i_deg", "node_deg",
                                    "peri_deg", "ma_deg", "tp_jd")}

    def test_planets_are_refused(self):
        for name in ("Earth", "Jupiter"):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "planet"):
                predict_orbit(name, "2026-06-01T03:00:00Z", "X05")

    def test_dwarf_planets_still_work(self):
        self.assertIn("ra_deg", predict_orbit("Pluto", "2026-06-01T03:00:00Z", "500"))

    def test_consistent_catalog_copy_is_accepted(self):
        orbit = self.catalog_elements("Arrokoth")  # carries both a/q and ma/tp
        self.assertEqual(parse_orbit(orbit)["a_au"], orbit["a_au"])

    def test_conflicting_size_is_rejected(self):
        orbit = self.catalog_elements("Arrokoth")
        orbit["q_au"] = 10.0
        with self.assertRaisesRegex(ValueError, "a_au and q_au disagree"):
            parse_orbit(orbit)

    def test_conflicting_phase_is_rejected(self):
        orbit = self.catalog_elements("Arrokoth")
        orbit["tp_jd"] = 2400000.5
        with self.assertRaisesRegex(ValueError, "ma_deg and tp_jd disagree"):
            parse_orbit(orbit)


class SearchInputTests(unittest.TestCase):
    def test_text_equality_ignores_case(self):
        upper = search({"class": "TNO", "gt_q_au": 50}, "-q_au", 10)
        self.assertEqual(len(upper), 10)
        self.assertEqual(search({"class": "tno", "gt_q_au": 50}, "-q_au", 10), upper)
        self.assertEqual(search({"kind": "Dwarf Planet"}), search({"kind": "dwarf planet"}))
        self.assertEqual(len(search({"kind": "Dwarf Planet"})), 5)

    def test_numeric_errors_name_the_field(self):
        with self.assertRaisesRegex(ValueError, "gt_q_au needs a number"):
            search({"gt_q_au": "fifty"})

    def test_impossible_dates_are_rejected(self):
        for bad in ("2026-13-45", "2026-00-01", "2025-02-30", "2026-04-31"):
            with self.subTest(date=bad), self.assertRaises(ValueError):
                search({"min_first_obs": bad})
        search({"min_first_obs": "2024-02-29"})  # leap day is fine
        search({"min_first_obs": "2024-02"})


class SkyMatchFieldTests(unittest.TestCase):
    def test_no_match_carries_a_caution(self):
        r = sky.sky_match(10.0, 10.0, "2026-06-01T03:00:00Z", "X05", 1)
        self.assertEqual(r["total"], 0)
        self.assertIn("does not establish a discovery", r["note"])

    def test_primary_solution_reports_oppositions(self):
        r = sky.sky_match(298.3647480121, -19.1402808003, "2026-06-01T03:00:00Z", "X05", 1)
        top = r["matches"][0]
        self.assertEqual(top["designation"], "486958")
        self.assertEqual(top["n_oppositions"], 5)
        alternates = [p for p in top["orbit_predictions"] if p["solution_kind"] == "mpc_alternate"]
        self.assertEqual(len(alternates), 1)
        self.assertIs(alternates[0]["short_arc"], False)  # five oppositions is never a short arc

    def test_snapshot_date(self):
        self.assertEqual(snapshot_date(), "2026-12-16")


if __name__ == "__main__":
    unittest.main()
