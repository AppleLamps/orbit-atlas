"""The calibrated uncertainty estimate for short-arc orbits without a sigma_a_au."""

import unittest

from orbit_atlas import orbit_tools as ot
from orbit_atlas.fetch import DB
from orbit_atlas.orbit_tools import predict_orbit, short_arc_features, short_arc_sigma


class ModelTests(unittest.TestCase):
    def test_features_match_the_coefficients(self):
        self.assertEqual(len(short_arc_features(20, 100, 3, 2, 7)), len(ot.SHORT_ARC_COEFFICIENTS))

    def test_the_estimate_behaves(self):
        base = short_arc_sigma(20, 365, 2.8, 2.0, 7)
        self.assertGreater(short_arc_sigma(20, 3 * 365, 2.8, 2.0, 7), base)  # grows with time
        self.assertLess(short_arc_sigma(50, 365, 2.8, 2.0, 7), base)  # a longer arc knows more
        self.assertGreater(short_arc_sigma(20, 365, 2.8, 2.0, 9), base)  # a worse code
        # Inside the arc the time is held at 10 days, the start of the calibration.
        self.assertEqual(short_arc_sigma(20, 0, 2.8, 2.0, 7), short_arc_sigma(20, 10, 2.8, 2.0, 7))
        # Past the calibrated span the estimate grows in proportion to time.
        edge = ot.SHORT_ARC_MAX_YEARS * 365.25
        self.assertAlmostEqual(short_arc_sigma(20, 2 * edge, 40, 39, 9) / short_arc_sigma(20, edge, 40, 39, 9), 2)
        # The 3-sigma factor turns the median of a one-dimensional Gaussian into 3 sigma.
        self.assertAlmostEqual(ot.SHORT_ARC_THREE_SIGMA, 4.448, places=3)


@unittest.skipUnless(DB.exists(), "needs the catalog database: python -m orbit_atlas.fetch")
class CatalogTests(unittest.TestCase):
    def test_2025_nq549_at_its_subaru_precovery(self):
        # 22-day arc, condition code 9, no sigma. Its Subaru (T09) tracklet t830011 of 2023-08-13
        # sits 550 arcsec from this prediction; the old condition-code estimate was 16.5 degrees.
        rel = predict_orbit("2025 NQ549", "2023-08-13T13:04:37Z", "T09")["reliability"]
        self.assertEqual(rel["uncertainty_source"], "short_arc")
        self.assertGreater(rel["uncertainty_3sigma_arcsec_estimate"], 550)
        self.assertLess(rel["uncertainty_3sigma_arcsec_estimate"], 3 * 550)
        self.assertEqual(rel["level"], "weak")  # code 9 no longer forces unconstrained here
        self.assertIn("condition code 9, the poorest orbit quality", rel["reasons"])

    def test_which_orbits_use_it(self):
        self.assertEqual(predict_orbit("2003 UU291", "2027-01-01", "500")["reliability"]["uncertainty_source"],
                         "short_arc")
        # The MPC solution has no arc_days; its arc comes from first_obs and last_obs.
        mpc = predict_orbit("2003 UU291", "2027-01-01", "500", solution="mpc")["reliability"]
        self.assertEqual(mpc["uncertainty_source"], "short_arc")
        # Arcs over 60 days keep the condition code, and a sigma_a_au still comes first.
        self.assertEqual(predict_orbit("2016 AN132", "2027-01-01", "500")["reliability"]["uncertainty_source"],
                         "condition_code")
        self.assertEqual(predict_orbit("Sedna", "2027-01-01", "500")["reliability"]["uncertainty_source"],
                         "sigma_a_au")

    def test_a_single_night_stays_unconstrained(self):
        rel = predict_orbit("2019 EH3", "2027-01-01", "500")["reliability"]
        self.assertEqual(rel["uncertainty_source"], "short_arc")
        self.assertEqual(rel["level"], "unconstrained")
        self.assertIn("observed on a single night", rel["reasons"])


if __name__ == "__main__":
    unittest.main()
