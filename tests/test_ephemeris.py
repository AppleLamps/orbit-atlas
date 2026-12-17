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

    def test_unknown_codes_raise_instead_of_giving_the_geocenter(self):
        jd, center = eph.observer(self.t, eph.GEOCENTER)
        self.assertEqual(center, eph.earth(jd))
        with self.assertRaisesRegex(ValueError, "'nonsense'"):
            eph.observer(self.t, "nonsense")

    def test_sites_sit_one_earth_radius_from_the_geocenter(self):
        jd, center = eph.observer(self.t)
        for code in ("X05", "W84", "T09", "F51", "691"):
            with self.subTest(code=code):
                _, site = eph.observer(self.t, code)
                self.assertAlmostEqual(math.dist(site, center) / eph.EARTH_RADIUS_AU, 1, delta=0.01)

    def test_tt_runs_69_184_seconds_ahead_of_utc_after_2017(self):
        utc_jd = 2440587.5 + self.t.timestamp() / 86400
        self.assertAlmostEqual((eph.tt_jd(self.t) - utc_jd) * 86400, 69.184, places=3)


class KeplerTests(unittest.TestCase):
    def test_light_time_places_the_body_at_emission(self):
        obs = eph.observer(eph.parse_utc("2026-06-01T03:00:00Z"))
        ra, dec, delta, r = eph.kepler_position(ELEMENTS, obs)
        x, y, z = eph.kepler_heliocentric(ELEMENTS, obs[0] - delta * eph.LIGHT_DAYS_AU)
        self.assertAlmostEqual(math.dist((x, y, z), obs[1]), delta, delta=1e-9)
        self.assertAlmostEqual(math.degrees(math.atan2(y - obs[1][1], x - obs[1][0])) % 360, ra, places=9)
        self.assertAlmostEqual(math.hypot(x, y, z), r, delta=1e-9)

    def test_tp_form_matches_mean_anomaly_form(self):
        n = 360 / ELEMENTS["period_days"]
        other = {**ELEMENTS, "ma_deg": None, "tp_jd": ELEMENTS["epoch_jd"] - ELEMENTS["ma_deg"] / n}
        for days in (0, 400, 4000):
            jd = ELEMENTS["epoch_jd"] + days
            with self.subTest(days=days):
                self.assertLess(math.dist(eph.kepler_heliocentric(ELEMENTS, jd),
                                          eph.kepler_heliocentric(other, jd)), 1e-9)

    def test_motion_over_an_hour_is_small_for_a_distant_orbit(self):
        t = eph.parse_utc("2026-06-01T03:00:00Z")
        a = eph.position(ELEMENTS, eph.observer(t, "X05"))
        b = eph.position(ELEMENTS, eph.observer(t + timedelta(hours=1), "X05"))
        self.assertLess(math.hypot(*eph.offset(a, b)), 10)


class PlanetTests(unittest.TestCase):
    def test_outer_planets_from_planets_bin_agree_with_standish(self):
        # Standish's elements are within a few hundred arcsec of DE441 for the outer planets.
        for name in eph.PLANETS_BIN_ORDER:
            for jd in (2415100.5, 2451545.0, 2488000.5):
                with self.subTest(name=name, jd=jd):
                    a, b = eph.planet(name, jd), eph.planet_approximate(name, jd)
                    self.assertLess(math.dist(a, b) / math.dist(a, (0, 0, 0)) * 206265, 1500)

    def test_planets_bin_reproduces_its_own_samples(self):
        # Horizons DE441 Jupiter barycenter at JD 2451545.0 TDB, heliocentric ICRF.
        jupiter = eph.planet("Jupiter", 2451545.0)
        self.assertLess(math.dist(jupiter, (4.0011772, 2.7365787, 1.0755123)), 1e-6)

    def test_outside_planets_bin_falls_back_on_standish(self):
        jd = eph.PLANETS_BIN_START_JD - 100
        self.assertEqual(eph.planet("Saturn", jd), eph.planet_approximate("Saturn", jd))


class TrajectoryTests(unittest.TestCase):
    def test_without_planets_the_integration_is_the_kepler_orbit(self):
        path = eph.Trajectory(ELEMENTS, perturbed=False)
        for days in (-3000, -10, 0.25, 365, 7000):
            jd = ELEMENTS["epoch_jd"] + days
            with self.subTest(days=days):
                exact = eph.kepler_heliocentric(ELEMENTS, jd)
                self.assertLess(math.dist(path.heliocentric(jd), exact) / math.dist(exact, (0, 0, 0)), 1e-10)

    def test_light_time_is_consistent_on_the_integrated_path(self):
        path = eph.Trajectory(ELEMENTS)
        obs = eph.observer(eph.parse_utc("2026-06-01T03:00:00Z"))
        ra, dec, delta, r = path.position(obs)
        x, y, z = path.heliocentric(obs[0] - delta * eph.LIGHT_DAYS_AU)
        seen = (math.degrees(math.atan2(y - obs[1][1], x - obs[1][0])) % 360,
                math.degrees(math.atan2(z - obs[1][2], math.hypot(x - obs[1][0], y - obs[1][1]))))
        self.assertLess(math.hypot(*eph.offset((ra, dec), seen)), 1e-4)

    def test_kept_steps_serve_later_requests(self):
        path = eph.Trajectory(ELEMENTS)
        far = path.heliocentric(ELEMENTS["epoch_jd"] + 3650)
        steps = path.steps
        self.assertEqual(path.heliocentric(ELEMENTS["epoch_jd"] + 3650), far)
        path.heliocentric(ELEMENTS["epoch_jd"] + 3649.5)
        self.assertLess(path.steps - steps, 5)

    def test_a_century_from_the_epoch_is_the_limit(self):
        with self.assertRaisesRegex(ValueError, "up to 100 years"):
            eph.Trajectory(ELEMENTS).heliocentric(ELEMENTS["epoch_jd"] + 101 * 365.25)
        far = {**ELEMENTS, "epoch_jd": ELEMENTS["epoch_jd"] - 150 * 365.25}
        obs = eph.observer(eph.parse_utc("2026-06-01T03:00:00Z"))
        self.assertEqual(eph.position(far, obs), eph.kepler_position(far, obs))


# JPL Horizons geocentric astrometric positions (RA, Dec degrees), fetched 2026-12-16 for the
# snapshot's JPL orbits, with the largest difference the perturbed model may show. Two-body,
# these were 5543, 4964, 394, 2903 and 582 arcsec off.
HORIZONS = (
    ("Ceres", "2041-12-14T00:00:00Z", 221.79054885, -9.16609678, 0.1),        # JPL#48, 15 years out
    ("Hektor", "2066-12-14T00:00:00Z", 310.456042383, -26.656984578, 0.1),    # JPL#139, 40 years
    ("Sedna", "2091-12-14T00:00:00Z", 108.722056662, 15.014308791, 0.1),      # JPL#51, 65 years
    ("Apophis", "2029-04-10T00:00:00Z", 212.594207566, -30.16622075, 1.0),    # JPL#220, 0.013 AU from Earth
    ("1P", "2030-01-01T00:00:00Z", 123.209962841, 2.874611488, 30.0),         # JPL#75; outgassing not modelled
)


@unittest.skipUnless(eph.EARTH_BIN.exists() and (eph.PLANETS_BIN.exists()), "needs data files")
class HorizonsTests(unittest.TestCase):
    def test_perturbed_positions_match_horizons(self):
        from orbit_atlas.fetch import DB
        if not DB.exists():
            self.skipTest("needs the catalog database")
        from orbit_atlas.orbit_tools import parse_orbit
        for name, utc, ra, dec, limit in HORIZONS:
            with self.subTest(name=name):
                orb = parse_orbit(name, solution="primary")
                predicted = eph.position(orb, eph.observer(eph.parse_utc(utc)))
                self.assertLess(math.hypot(*eph.offset((ra, dec), predicted[:2])), limit)


if __name__ == "__main__":
    unittest.main()
