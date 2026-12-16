"""Fourth agent test report and the Horizons calibration sweep.

HORIZONS holds JPL Horizons astrometric positions at X05 (RA deg, Dec deg, larger 3-sigma
in arcsec), fetched 2026-12-13 for the v1.0.0 snapshot's objects. The tests check that the
tool's error estimate brackets its real difference from Horizons, and that `good` is honest."""

import json
import unittest
from math import hypot

from orbit_atlas import sky_match as sky
from orbit_atlas.atlas import lookup
from orbit_atlas.orbit_tools import MAX_ARCSEC, predict_orbit

HORIZONS = {
    # designation: {utc: (ra, dec, 3-sigma arcsec)}
    "90377": {"2027-01-01T00:00:00Z": (61.521825771, 8.691360346, 0.086)},
    "1999 OC4": {"2026-12-14T08:00:00Z": (351.928875, -4.622056, 1127.1)},
}


def offset(a, b):
    return hypot(*sky._offset(a, b))


class EstimateTests(unittest.TestCase):
    def test_sedna_estimate_covers_the_real_difference(self):
        # Report bug 4: the estimate was 0.105 arcsec while Sedna sat 0.41 arcsec from Horizons,
        # nearly all of it two-body error. With the planets modelled it sits 0.004 arcsec away,
        # and the orbit uncertainty, close to Horizons' own 3-sigma, dominates the estimate.
        (when, (ra, dec, three_sigma)), = HORIZONS["90377"].items()
        r = predict_orbit("Sedna", when, "X05")
        actual = offset((ra, dec), (r["ra_deg"], r["dec_deg"]))
        rel = r["reliability"]
        self.assertLess(actual, 0.02)
        self.assertGreater(rel["position_error_arcsec_estimate"], actual)
        self.assertLess(three_sigma / 3, rel["uncertainty_3sigma_arcsec_estimate"])
        self.assertLess(rel["uncertainty_3sigma_arcsec_estimate"], three_sigma * 3)
        self.assertLess(rel["model_error_arcsec_estimate"], rel["uncertainty_3sigma_arcsec_estimate"])
        self.assertEqual(rel["level"], "good")

    def test_long_unobserved_orbit_estimate_matches_horizons(self):
        (when, (ra, dec, three_sigma)), = HORIZONS["1999 OC4"].items()
        r = predict_orbit("1999 OC4", when, "X05")
        estimate = r["reliability"]["position_error_arcsec_estimate"]
        self.assertLess(offset((ra, dec), (r["ra_deg"], r["dec_deg"])), estimate)
        self.assertLess(three_sigma / 3, estimate)
        self.assertLess(estimate, three_sigma * 3)

    def test_model_error_grows_with_time_and_nearness(self):
        def model(name, when):
            return predict_orbit(name, when, "500")["reliability"]["model_error_arcsec_estimate"]
        self.assertLess(model("Sedna", "2026-12-14"), 0.1)
        self.assertLess(model("Sedna", "2028-12-14"), 0.1)
        # Horizons: Ceres was 570 and 4400 arcsec from two-body in 2028 and 2036, and within
        # 0.04 arcsec of the perturbed model through 2041.
        self.assertLess(model("Ceres", "2028-12-14"), 1)
        self.assertLess(model("Ceres", "2036-12-14"), 5)
        self.assertGreater(model("Ceres", "2036-12-14"), model("Ceres", "2028-12-14"))
        self.assertGreater(model("Ceres", "2036-12-14"), model("Sedna", "2036-12-14"))

    def test_estimates_are_capped_at_the_whole_sky(self):
        # Report bug 3: 2016 LB89 reported "30433.6 degrees".
        r = predict_orbit("2016 LB89", "2026-12-14T08:00:00Z", "X05")
        rel = r["reliability"]
        self.assertEqual(rel["uncertainty_3sigma_arcsec_estimate"], MAX_ARCSEC)
        self.assertEqual(rel["position_error_arcsec_estimate"], MAX_ARCSEC)
        self.assertIn("more than 180 degrees", r["warning"])
        self.assertNotIn("30433", r["warning"])

    def test_good_means_within_a_minute_of_arc(self):
        for name, when in (("Sedna", "2026-12-14"), ("Eris", "2026-12-14"), ("Arrokoth", "2026-06-01"),
                           ("Ceres", "2026-12-14"), ("Hektor", "2026-12-14")):
            with self.subTest(name=name):
                rel = predict_orbit(name, when, "500")["reliability"]
                self.assertEqual(rel["level"], "good")
                self.assertLess(rel["position_error_arcsec_estimate"], 60)
                self.assertIsNone(rel["warning"])
        # Two-body, these were minutes of arc off and not good; integrated, they stay good.
        for name, when in (("Ceres", "2029-06-01"), ("Hektor", "2031-12-14"), ("Sedna", "2046-12-14")):
            with self.subTest(name=name):
                rel = predict_orbit(name, when, "500")["reliability"]
                self.assertEqual(rel["level"], "good")
                self.assertLess(rel["position_error_arcsec_estimate"], 60)
        # An orbit unobserved for decades is not good, whatever the model.
        (when, _), = HORIZONS["1999 OC4"].items()
        rel = predict_orbit("1999 OC4", when, "500")["reliability"]
        self.assertNotEqual(rel["level"], "good")
        self.assertGreater(rel["position_error_arcsec_estimate"], 60)


class SkyMatchTests(unittest.TestCase):
    def test_matches_carry_the_estimate(self):
        # Report bug 2: Sky Match showed only "good" for an orbit with a 36 arcsec estimate.
        r = sky.sky_match(298.3647480121, -19.1402808003, "2026-06-01T03:00:00Z", "X05", 1)
        rel = r["matches"][0]["reliability"]
        predicted = predict_orbit("Arrokoth", "2026-06-01T03:00:00Z", "X05")["reliability"]
        for key in ("position_error_arcsec_estimate", "uncertainty_3sigma_arcsec_estimate",
                    "model_error_arcsec_estimate", "earth_distance_au"):
            self.assertEqual(rel[key], predicted[key])
        self.assertAlmostEqual(rel["position_error_arcsec_estimate"], 36.2, delta=1)

    def test_horizons_position_matches_arrokoth(self):
        # An independent check: Horizons' own position, not the tool's prediction.
        r = sky.sky_match(298.364745823, -19.140281134, "2026-06-01T03:00:00Z", "X05", 1)
        self.assertEqual(r["matches"][0]["designation"], "486958")
        self.assertLess(r["matches"][0]["separation_arcsec"], 0.05)


class PredictOrbitContextTests(unittest.TestCase):
    def test_duplicates_and_skipped_solutions_are_reported(self):
        hf26 = predict_orbit("2026 HF26", "2026-12-14T00:00:00Z", "W84")
        self.assertEqual(hf26["possible_duplicates"][0]["designation"], "706")
        self.assertIn("Hirundo", hf26["duplicate_note"])
        self.assertNotIn("possible_duplicates", predict_orbit("Sedna", "2027-01-01", "500"))
        lb89 = predict_orbit("2016 LB89", "2026-12-14T00:00:00Z")
        self.assertEqual(lb89["orbit"]["solution"], "primary")
        self.assertIn("flagged", lb89["orbit"]["solution_note"])

    def test_dates_and_argument_order(self):
        self.assertEqual(predict_orbit("Sedna", "2026-12-14", "500")["utc"], "2026-12-14T00:00:00Z")
        with self.assertRaisesRegex(ValueError, "solution must be"):
            predict_orbit("Sedna", "not a time", solution="newest")
        with self.assertRaisesRegex(ValueError, "Could not read"):
            predict_orbit("Sedna", "not a time")

    def test_implausible_elements_are_rejected(self):
        base = {"epoch_jd": 2461200.5, "a_au": 44, "e": 0.05, "i_deg": 2, "node_deg": 150,
                "peri_deg": 180, "ma_deg": 10}
        for change, message in (({"epoch_jd": 0}, "not a plausible Julian date"),
                                ({"epoch_jd": 61200}, "2400000.5"),
                                ({"a_au": 1e-9}, "inside the Sun"), ({"e": 0.999999}, "inside the Sun"),
                                ({"arc": ["x", "y"]}, "arc dates must be YYYY-MM-DD")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                predict_orbit(json.dumps({**base, **change}), "2027-01-01")

    def test_long_range_model_error_keeps_growing(self):
        def model(name, when):
            return predict_orbit(name, when, "500", solution="primary")["reliability"]["model_error_arcsec_estimate"]
        # Horizons: two-body put distant objects about 100 arcsec off at 15 years and 400 at 65;
        # Sedna, Eris and Arrokoth stayed within 0.02 arcsec of the perturbed model.
        self.assertGreater(model("Sedna", "2091-12-14"), model("Sedna", "2041-12-14"))
        self.assertLess(model("Sedna", "2091-12-14"), 0.1)
        self.assertLess(model("Eris", "2091-12-14"), 0.1)

    def test_non_numeric_elements_name_the_field(self):
        orbit = {"epoch_jd": 2461200.5, "a_au": "ten", "e": 0.1, "i_deg": 5, "node_deg": 10,
                 "peri_deg": 20, "ma_deg": 30}
        with self.assertRaisesRegex(ValueError, "a_au must be a number, not 'ten'"):
            predict_orbit(json.dumps(orbit), "2027-01-01T00:00:00Z", "X05")

    def test_frame_keys_are_explained(self):
        rec = lookup("Arrokoth")["records"][0]
        orbit = {k: rec[k] for k in ("epoch_jd", "a_au", "e", "i_deg", "node_deg", "peri_deg", "ma_deg")}
        noted = predict_orbit(json.dumps({**orbit, "H": 11}), "2026-06-01", "500")
        self.assertIn("frame or center key is only checked", noted["input_note"])


class CatalogTextTests(unittest.TestCase):
    def test_oversized_ids_find_nothing(self):
        self.assertEqual(lookup("spk:99999999999999999999")["matches"], 0)

    def test_flag_note_no_longer_mentions_only_sky_match(self):
        for name in ("2003 QN125", "2016 LB89"):
            with self.subTest(name=name):
                note = lookup(name)["records"][0]["orbit_flags"][0]["note"]
                self.assertIn("Do not use this MPC solution", note)
                self.assertNotIn("Sky Match ignores this MPC orbit", note)


if __name__ == "__main__":
    unittest.main()
