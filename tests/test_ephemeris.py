"""The shared ephemeris module: Earth range, observers and light time."""

import math
import unittest
from datetime import timedelta

from orbit_atlas import ephemeris as eph

ELEMENTS = {"epoch_jd": 2460862.0, "a_au": 98.8707, "e": 0.40408, "i_deg": 39.9071,
            "node_deg": 78.258, "peri_deg": 124.074, "ma_deg": 18.059, "tp_jd": None,
            "period_days": 2 * math.pi / (0.01720209895 / 98.8707 ** 1.5)}


class EarthTests(unittest.TestCase):
    def test_earth_is_about_one_au_from_the_sun_across_the_range(self):
        for jd in (eph.EARTH_FIRST_JD, 2451545.0, eph.EARTH_LAST_JD - 5):
            with self.subTest(jd=jd):
                self.assertAlmostEqual(math.dist(eph.earth(jd), (0, 0, 0)), 1, delta=0.02)

    def test_earth_refuses_dates_outside_earth_bin_at_both_ends(self):
        for jd in (eph.EARTH_BIN_START_JD - 30, eph.EARTH_LAST_JD + 400):
            with self.subTest(jd=jd), self.assertRaises(ValueError):
                eph.earth(jd)


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.t = eph.parse_utc("2026-06-01T03:00:00Z")

    def test_unknown_codes_give_the_geocenter(self):
        jd, center = eph.observer(self.t, eph.GEOCENTER)
        self.assertEqual(center, eph.earth(jd))
        self.assertEqual(eph.observer(self.t, "nonsense"), (jd, center))

    def test_sites_sit_one_earth_radius_from_the_geocenter(self):
        jd, center = eph.observer(self.t)
        for code in eph.SITES:
            with self.subTest(code=code):
                _, site = eph.observer(self.t, code)
                self.assertAlmostEqual(math.dist(site, center) / eph.EARTH_RADIUS_AU, 1, delta=0.01)

    def test_tt_runs_69_184_seconds_ahead_of_utc_after_2017(self):
        utc_jd = 2440587.5 + self.t.timestamp() / 86400
        self.assertAlmostEqual((eph.tt_jd(self.t) - utc_jd) * 86400, 69.184, places=3)


class PositionTests(unittest.TestCase):
    def test_light_time_places_the_body_at_emission(self):
        obs = eph.observer(eph.parse_utc("2026-06-01T03:00:00Z"))
        ra, dec, delta, r = eph.position(ELEMENTS, obs)
        x, y, z = eph.heliocentric(ELEMENTS, obs[0] - delta * eph.LIGHT_DAYS_AU)
        self.assertAlmostEqual(math.dist((x, y, z), obs[1]), delta, delta=1e-9)
        self.assertAlmostEqual(math.degrees(math.atan2(y - obs[1][1], x - obs[1][0])) % 360, ra, places=9)
        self.assertAlmostEqual(math.hypot(x, y, z), r, delta=1e-9)

    def test_tp_form_matches_mean_anomaly_form(self):
        n = 360 / ELEMENTS["period_days"]
        other = {**ELEMENTS, "ma_deg": None, "tp_jd": ELEMENTS["epoch_jd"] - ELEMENTS["ma_deg"] / n}
        for days in (0, 400, 4000):
            jd = ELEMENTS["epoch_jd"] + days
            with self.subTest(days=days):
                self.assertLess(math.dist(eph.heliocentric(ELEMENTS, jd), eph.heliocentric(other, jd)), 1e-9)

    def test_motion_over_an_hour_is_small_for_a_distant_orbit(self):
        t = eph.parse_utc("2026-06-01T03:00:00Z")
        a = eph.position(ELEMENTS, eph.observer(t, "X05"))
        b = eph.position(ELEMENTS, eph.observer(t + timedelta(hours=1), "X05"))
        self.assertLess(math.hypot(*eph.offset(a, b)), 10)


if __name__ == "__main__":
    unittest.main()
