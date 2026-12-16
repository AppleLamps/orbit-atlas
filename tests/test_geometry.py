"""Properties of the shared geometry, and agreement between independent implementations."""

import json
import math
import random
import unittest

from orbit_atlas import ephemeris as eph
from orbit_atlas import itf_index as itf
from orbit_atlas import orbit_tools as ot
from orbit_atlas import sky_match as sky
from orbit_atlas.itf_query import _advance, _cells

try:
    import numpy as np
    from orbit_atlas import duplicates
except ImportError:
    np = None

UTC = "2026-06-01T03:00:00Z"
ELEMENTS = {"epoch_jd": 2460862.0, "a_au": 98.8707, "e": 0.40408, "i_deg": 39.9071,
            "node_deg": 78.258, "peri_deg": 124.074, "ma_deg": 18.059}


def separation(a, b):
    return math.hypot(*sky._offset(a, b))


class KeplerTests(unittest.TestCase):
    def test_solution_satisfies_the_equation(self):
        for e in (0.0, 0.1, 0.5, 0.9, 0.99, 0.999999):
            for mean in (-7.0, -math.pi, -1e-9, 0.0, 1e-9, 0.3, 3.0, math.pi, 10.0, 1000.0):
                with self.subTest(e=e, mean=mean):
                    angle = eph.eccentric_anomaly(mean, e)
                    residual = math.remainder(angle - e * math.sin(angle) - mean, math.tau)
                    self.assertLess(abs(residual), 1e-12)


class SkyOffsetTests(unittest.TestCase):
    def test_offset_length_is_the_great_circle_angle(self):
        rng = random.Random(1)
        for _ in range(500):
            a = (rng.uniform(0, 360), math.degrees(math.asin(rng.uniform(-1, 1))))
            b = (rng.uniform(0, 360), math.degrees(math.asin(rng.uniform(-1, 1))))
            expected = ot._angle(ot._unit(*a), ot._unit(*b))
            self.assertAlmostEqual(separation(a, b), expected, delta=1e-6 * max(1, expected))
            self.assertAlmostEqual(separation(a, b), separation(b, a), delta=1e-6 * max(1, expected))

    def test_directions(self):
        east, north = sky._offset((10, 0), (10 + 1 / 3600, 0))
        self.assertAlmostEqual(east, 1, places=6)
        self.assertAlmostEqual(north, 0, places=9)
        east, north = sky._offset((359.9999, 0), (0.0001, 0))  # across RA 0
        self.assertAlmostEqual(east, 0.72, places=4)
        self.assertEqual(sky._offset((10, 20), (10, 20)), (0, 0))

    def test_advance_inverts_offset(self):
        rng = random.Random(2)
        for _ in range(500):
            start = (rng.uniform(0, 360), rng.uniform(-80, 80))
            east, north = rng.uniform(-300, 300), rng.uniform(-300, 300)
            hours = rng.uniform(-3, 3)
            moved = sky._offset(start, _advance(start, east, north, hours))
            self.assertAlmostEqual(moved[0], east * hours, delta=1e-6)
            self.assertAlmostEqual(moved[1], north * hours, delta=1e-6)

    def test_cells_cover_every_point_of_the_cap(self):
        rng = random.Random(3)
        cases = [(rng.uniform(0, 360), rng.uniform(-85, 85), rng.choice([2, 60, 900, 7200, 36000]))
                 for _ in range(150)]
        cases += [(0.01, 0, 3600), (359.99, 10, 3600), (120, 89.9, 1800), (240, -89.5, 3600), (0, 0, 400000)]
        for ra, dec, radius in cases:
            cells = set(_cells(ra, dec, radius))
            for _ in range(60):
                bearing, reach = rng.uniform(0, math.tau), radius * math.sqrt(rng.random())
                point = _advance((ra, dec), reach * math.sin(bearing), reach * math.cos(bearing), 1)
                self.assertIn(itf.cell(*point), cells, (ra, dec, radius, point))


class OrbitAgreementTests(unittest.TestCase):
    def test_sky_match_and_orbit_tools_share_one_ephemeris(self):
        # Both modules once carried their own copy of this geometry; they must use ephemeris.
        for name in ("observer", "position", "earth", "heliocentric"):
            self.assertIs(getattr(ot, name), getattr(eph, name))
        self.assertIs(sky._observer, eph.observer)
        self.assertIs(sky._time, eph.parse_utc)
        t = sky._time(UTC)
        orb = ot.parse_orbit("486958")
        for code in ("X05", "W84"):
            with self.subTest(code=code):
                obs = eph.observer(t, code)
                self.assertEqual(sky._predict(orb, obs), eph.position(orb, obs)[:2])

    def test_mean_anomaly_and_perihelion_time_forms_agree(self):
        orb = ot.parse_orbit(ELEMENTS)
        n = 360 / orb["period_days"]
        tp = ELEMENTS["epoch_jd"] - ELEMENTS["ma_deg"] / n
        other = ot.parse_orbit({**ELEMENTS, "ma_deg": None, "tp_jd": tp})
        obs = ot.observer(sky._time(UTC), "X05")
        self.assertLess(separation(ot.position(orb, obs)[:2], ot.position(other, obs)[:2]), 1e-5)

    def test_distances_follow_the_ellipse(self):
        orb = ot.parse_orbit(ELEMENTS)
        q, big_q = orb["a_au"] * (1 - orb["e"]), orb["a_au"] * (1 + orb["e"])
        start = sky._time("1980-01-01T00:00:00Z")
        for days in range(0, 40000, 997):
            obs = ot.observer(start + ot.timedelta(days=days))
            ra, dec, delta, r = ot.position(orb, obs)
            self.assertTrue(q - 1e-9 <= r <= big_q + 1e-9)
            earth = math.dist(obs[1], (0, 0, 0))
            self.assertTrue(abs(r - earth) - 1e-6 <= delta <= r + earth + 1e-6)

    def test_geocentric_and_topocentric_differ_by_parallax(self):
        t = sky._time(UTC)
        orb = ot.parse_orbit(ELEMENTS)
        geo = ot.position(orb, ot.observer(t, "500"))
        topo = ot.position(orb, ot.observer(t, "X05"))
        self.assertLess(separation(geo[:2], topo[:2]), ot.EARTH_RADIUS_ARCSEC_AU / geo[2] * 1.01)
        self.assertGreater(separation(geo[:2], topo[:2]), 0)

    @unittest.skipIf(np is None, "needs NumPy")
    def test_duplicate_scan_positions_match_orbit_tools(self):
        orb = ot.parse_orbit(ELEMENTS)
        A = {k: np.array([v]) for k, v in {
            "a": orb["a_au"], "e": orb["e"], "M": orb["ma_deg"], "ep": orb["epoch_jd"],
            "peri": orb["peri_deg"], "node": orb["node_deg"], "inc": orb["i_deg"]}.items()}
        sun = (0.0, 0.0, 0.0)
        for jd in (2444000.5, 2460862.0, 2470000.5):
            with self.subTest(jd=jd):
                ra, dec, _, r = eph.kepler_position(orb, (jd, sun))
                emitted = jd - r * eph.LIGHT_DAYS_AU  # kepler_position corrects for light time
                x, y, z = duplicates._positions(A, np.array([0]), np.array([emitted]))[0]
                eq = (x, y * math.cos(eph.OBLIQUITY) - z * math.sin(eph.OBLIQUITY),
                      y * math.sin(eph.OBLIQUITY) + z * math.cos(eph.OBLIQUITY))
                other = (math.degrees(math.atan2(eq[1], eq[0])) % 360,
                         math.degrees(math.asin(eq[2] / math.dist(eq, sun))))
                self.assertLess(separation((ra, dec), other), 1e-3)
                self.assertAlmostEqual(math.dist(eq, sun), r, delta=1e-9 * r)


class DateParsingTests(unittest.TestCase):
    @unittest.skipIf(np is None, "needs NumPy")
    def test_julian_dates(self):
        self.assertEqual(duplicates._jd("2000-01-01"), 2451544.5)
        self.assertEqual(duplicates._jd("1858-11-17"), 2400000.5)
        rng = random.Random(4)
        for _ in range(200):
            d = ot.datetime(1900, 1, 1) + ot.timedelta(days=rng.randrange(80000))
            expected = d.replace(tzinfo=ot.timezone.utc).timestamp() / 86400 + 2440587.5
            self.assertEqual(duplicates._jd(d.date().isoformat()), expected)
        # Unknown parts fall in the middle of the year or month, never outside it.
        self.assertEqual(duplicates._jd("2025-??-??"), duplicates._jd("2025-07-02"))
        self.assertEqual(duplicates._jd("2025-02-??"), duplicates._jd("2025-02-15"))
        self.assertLess(duplicates._jd("2025-??-??"), duplicates._jd("2026-01-01"))
        for value in (None, "", "garbage", "2025"):
            self.assertTrue(math.isnan(duplicates._jd(value)))
        self.assertEqual(duplicates._years("2016-2025"), (2016, 2025))
        self.assertIsNone(duplicates._years("1 opp"))
        self.assertIsNone(duplicates._years(None))


if __name__ == "__main__":
    unittest.main()
