"""Offline regression checks for the December 2026 catalog."""

import math
import unittest

from orbit_atlas import ephemeris as eph
from orbit_atlas import sky_match as sky

UTC = "2026-06-01T03:00:00Z"


class SkyMatchTests(unittest.TestCase):
    def test_topocentric_predictions(self):
        # Independent Cartesian two-body integration, ERFA epv00 and c2t06a.
        for code, ra, dec in [
            ("X05", 298.3647480121, -19.1402808003),
            ("W84", 298.3647480605, -19.1402808511),
        ]:
            with self.subTest(code=code):
                result = sky.sky_match(ra, dec, UTC, code, 0.00005)
                self.assertEqual(result["scanned"], 8483)
                self.assertEqual(result["skipped"], 0)
                self.assertEqual(result["snapshot_utc"], "2026-12-13")
                self.assertIsNone(result["observed_motion"])
                hit, = result["matches"]
                self.assertEqual(hit["name"], "Arrokoth")
                self.assertEqual(hit["source"], "SBDB")
                self.assertFalse(hit["short_arc"])
                self.assertAlmostEqual(hit["motion"]["east_arcsec_h"], -1.81, delta=0.02)
                self.assertAlmostEqual(hit["motion"]["north_arcsec_h"], -0.30, delta=0.02)

    def test_old_epoch_and_missing_mean_anomaly(self):
        hit, = sky.sky_match(339.781124, -8.633096, UTC, "W84", 1)["matches"]
        self.assertEqual(hit["designation"], "2002 PD153")
        self.assertEqual(hit["arc_days"], 2)
        self.assertTrue(hit["short_arc"])
        hit, = sky.sky_match(308.386596704, -23.039411332, UTC, "X05", 0.001)["matches"]
        self.assertEqual(hit["name"], "Pluto")
        self.assertEqual(hit["epoch_jd"], 2457588.5)

    def test_motion_reorders_neighbors_before_limit(self):
        first = (204.64230, -9.82585, UTC, "X05", 15)
        near, far = sky.sky_match(*first)["matches"]
        self.assertEqual(near["designation"], "2026 EO131")
        self.assertLess(near["separation_arcsec"], far["separation_arcsec"])
        result = sky.sky_match(*first, 204.63025, -9.82119, "2026-06-02T03:00:00Z", limit=1)
        self.assertEqual(result["total"], 2)
        best, = result["matches"]
        self.assertEqual(best["designation"], "2026 EJ148")
        self.assertLess(best["motion_error_arcsec_h"], 0.01)
        self.assertIsNotNone(result["observed_motion"])
        self.assertIn("separation2_arcsec", best)

    def test_unknown_arc_and_empty_radius(self):
        args = (2.47956, -2.15886, UTC, "X05")
        hit, = sky.sky_match(*args, 1)["matches"]
        self.assertIsNone(hit["arc_days"])
        # JPL gives no arc for 2020 UD101, but MPC saw it at two oppositions: not a short arc.
        self.assertEqual(hit["n_oppositions"], 2)
        self.assertIs(hit["short_arc"], False)
        self.assertEqual(sky.sky_match(*args, 0.001)["matches"], [])

    def test_wrap_pole_and_eccentric_orbit(self):
        east, north = sky._offset((359.999, 60), (0.001, 60))
        self.assertAlmostEqual(east, 3.6, places=6)
        self.assertAlmostEqual(north, 0, places=3)
        self.assertAlmostEqual(math.hypot(*sky._offset((0, 90), (180, 89))), 3600)
        e = 0.999589840267
        angle = eph.eccentric_anomaly(1e-6, e)
        self.assertAlmostEqual(angle - e * math.sin(angle), 1e-6, places=14)

    def test_bad_requests(self):
        args = dict(ra_deg=1, dec_deg=2, utc=UTC, observatory="X05", radius_arcsec=30)
        for change in [
            dict(ra_deg=360), dict(dec_deg=-91), dict(ra_deg=math.nan),
            dict(radius_arcsec=math.inf), dict(radius_arcsec=0), dict(limit=0),
            dict(observatory="500"), dict(utc="2026-02-30T04:00:00Z"),
            dict(utc="2026-06-01"), dict(utc="2026-06-01T04:00:00-03:00"),
            dict(utc="2100-01-01T00:00:00Z"), dict(ra2_deg=0, dec2_deg=0),
            dict(ra2_deg=0, dec2_deg=0, utc2=UTC),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                sky.sky_match(**(args | change))

    def test_fractional_seconds_any_length(self):
        # datetime.fromisoformat on Python 3.10 accepts only 3 or 6 digits.
        for text, micro in [("2026-06-01T03:00:00.5Z", 500000), ("2026-06-01T03:00:00.12", 120000),
                            ("2026-06-01T03:00:00.1234", 123400), ("2026-06-01T03:00:00.12345+00:00", 123450),
                            ("2026-06-01 03:00", 0)]:
            with self.subTest(text=text):
                t = sky._time(text)
                self.assertEqual((t.microsecond, t.utcoffset().total_seconds()), (micro, 0))


if __name__ == "__main__":
    unittest.main()
