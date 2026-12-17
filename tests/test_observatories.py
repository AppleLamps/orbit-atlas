"""MPC observatory codes: the list in data/observatories.tsv, topocentric positions from any
ground-based site, and refusals for unknown codes and spacecraft."""

import gzip
import json
import math
import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from orbit_atlas import ephemeris as eph
from orbit_atlas import itf_index as itf
from orbit_atlas import orbit_tools as ot
from orbit_atlas.fetch import DB

UTC = "2026-06-01T03:00:00Z"

EROS = {"epoch_jd": 2461200.5, "a_au": 1.4582437168, "e": 0.22287796277, "i_deg": 10.828544103,
        "node_deg": 304.26797134, "peri_deg": 178.91813191, "ma_deg": 62.51145502}
ARROKOTH = {"epoch_jd": 2461200.5, "a_au": 44.05257836, "e": 0.035557176450, "i_deg": 2.4506139247,
            "node_deg": 159.03772679, "peri_deg": 188.85074634, "ma_deg": 310.98393099}
ANTEROS = {"epoch_jd": 2461200.5, "a_au": 1.43102051406163, "e": 0.2561964014618939,
           "i_deg": 8.708585797766592, "node_deg": 246.2739400470308, "peri_deg": 338.4910802354919,
           "ma_deg": 15.55496588011172}

# predict_orbit RA and Dec (degrees) before X05 and W84 came from the MPC list, when they were
# hard-coded (commit a602400). They must not move by more than 1e-6 arcsec.
BEFORE = (
    (EROS, "2014-07-15T06:30:00Z", "X05", 270.82367927034113, -32.42698515291923),
    (EROS, "2014-07-15T06:30:00Z", "W84", 270.82367972641595, -32.42699002549678),
    (EROS, "2026-06-01T03:00:00Z", "X05", 152.24275773277967, -4.693017913644527),
    (EROS, "2026-06-01T03:00:00Z", "W84", 152.2427570172613, -4.693021068080805),
    (ARROKOTH, "2014-07-15T06:30:00Z", "X05", 280.9077466248696, -20.914322853740597),
    (ARROKOTH, "2014-07-15T06:30:00Z", "W84", 280.90774664344633, -20.9143229369766),
    (ARROKOTH, "2026-06-01T03:00:00Z", "X05", 298.3647481046646, -19.140280802685428),
    (ARROKOTH, "2026-06-01T03:00:00Z", "W84", 298.3647481530552, -19.140280853538187),
)

# JPL Horizons astrometric RA and Dec (degrees), observer table from the MPC site and from the
# geocenter (500), fetched 2026-12-16 through https://ssd.jpl.nasa.gov/api/horizons.api with
# QUANTITIES=1, EXTRA_PREC=YES, for the JPL solutions in the 2026-12-16 snapshot. The last
# column is the largest difference allowed; the site's parallax moves each object 28 to 147
# arcsec from where the geocenter sees it.
HORIZONS = (
    ("1943", "2026-05-31T06:00:00Z", "T09", 182.114132174, -5.330253470,
     182.114383436, -5.322390641, 0.1),   # Anteros, JPL#1044, 0.132 AU from Subaru
    ("1620", "2026-08-13T10:00:00Z", "F51", 53.342522554, 8.398670806,
     53.329084876, 8.403904236, 0.1),     # Geographos, JPL#1002, 0.170 AU from Pan-STARRS 1
    ("138971", "2026-09-30T08:00:00Z", "691", 117.127775517, 64.717729016,
     117.039714872, 64.733750150, 0.3),   # 2001 CB21, JPL#431, 0.054 AU from Spacewatch
)


def separation(a, b):
    return math.hypot(*eph.offset(a, b))


class ObservatoryListTests(unittest.TestCase):
    def test_list_records_its_source(self):
        info = eph.observatory_list()
        self.assertEqual(info["source"], "https://minorplanetcenter.net/iau/lists/ObsCodes.html")
        self.assertRegex(info["retrieved"], r"^\d{4}-\d\d-\d\d$")
        self.assertGreater(info["codes"], 2700)
        self.assertGreater(info["ground_based"], 2700)

    def test_the_old_hard_coded_sites_are_unchanged(self):
        self.assertEqual(eph.observatory("X05")[:3], (289.25058, 0.864981, -0.500958))
        self.assertEqual(eph.observatory("W84")[:3], (289.19358, 0.865572, -0.499793))
        self.assertEqual(eph.observatory("T09")[3], "Subaru Telescope, Maunakea")

    def test_every_ground_site_sits_about_one_earth_radius_out(self):
        t = eph.parse_utc(UTC)
        jd, center = eph.observer(t)
        for code, (lon, rc, rs, name) in eph.observatories().items():
            if lon is None or (rc == 0 and rs == 0):
                continue
            with self.subTest(code=code):
                _, site = eph.observer(t, code)
                self.assertAlmostEqual(math.dist(site, center) / eph.EARTH_RADIUS_AU, 1, delta=0.005)

    def test_geocentric_codes_give_the_earth_center(self):
        t = eph.parse_utc(UTC)
        jd, center = eph.observer(t, "500")
        self.assertEqual(center, eph.earth(jd))
        self.assertEqual(eph.observer(t, "244"), (jd, center))
        self.assertTrue(eph.is_geocentric("500"))
        self.assertFalse(eph.is_geocentric("T09"))

    def test_codes_ignore_case_and_spaces(self):
        t = eph.parse_utc(UTC)
        self.assertEqual(eph.observer(t, " x05 "), eph.observer(t, "X05"))
        self.assertEqual(ot.predict_orbit(json.dumps(EROS), UTC, "t09")["observatory"], "T09")


class RefusalTests(unittest.TestCase):
    def test_unknown_codes_raise_and_name_the_code(self):
        t = eph.parse_utc(UTC)
        for code in ("ZZZ", "nonsense", "", "X5"):
            with self.subTest(code=code):
                with self.assertRaisesRegex(ValueError, f"Unknown observatory code {code!r}"):
                    eph.observer(t, code)
                with self.assertRaisesRegex(ValueError, "Unknown observatory code"):
                    ot.predict_orbit(json.dumps(EROS), UTC, code)

    def test_space_and_roving_observers_raise(self):
        t = eph.parse_utc(UTC)
        for code, name in (("C51", "WISE"), ("250", "Hubble Space Telescope"),
                           ("274", "James Webb Space Telescope"), ("247", "Roving Observer")):
            with self.subTest(code=code):
                with self.assertRaisesRegex(ValueError, f"{code} \\({name}\\) has no fixed place on Earth"):
                    eph.observer(t, code)
                with self.assertRaisesRegex(ValueError, "no fixed place on Earth"):
                    ot.predict_orbit(json.dumps(EROS), UTC, code)

    @unittest.skipUnless(DB.exists(), "needs the catalog database")
    def test_sky_match_needs_a_ground_based_telescope(self):
        from orbit_atlas import sky_match as sky
        for code, message in (("500", "'500'"), ("244", "'244'"), ("C51", "no fixed place"),
                              ("ZZZ", "Unknown observatory code")):
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, message):
                sky.sky_match(1, 2, UTC, code, 30)


class PositionTests(unittest.TestCase):
    def test_x05_and_w84_predictions_are_unchanged(self):
        # A trajectory continues from the nearest state it has already computed, so earlier
        # calls shift results by about 1e-5 arcsec. Start clean, in the order BEFORE was made.
        eph._TRAJECTORIES.clear()
        for orb, utc, code, ra, dec in BEFORE:
            with self.subTest(utc=utc, code=code):
                r = ot.predict_orbit(json.dumps(orb), utc, code)
                self.assertLess(separation((ra, dec), (r["ra_deg"], r["dec_deg"])), 1e-6)

    @unittest.skipUnless(DB.exists(), "needs the catalog database")
    def test_other_sites_match_horizons(self):
        for body, utc, code, ra, dec, geo_ra, geo_dec, limit in HORIZONS:
            with self.subTest(code=code, body=body):
                r = ot.predict_orbit(body, utc, code, solution="primary")
                self.assertEqual(r["observatory"], code)
                self.assertIn("topocentric", r["model"])
                self.assertLess(separation((ra, dec), (r["ra_deg"], r["dec_deg"])), limit)
                # The geocenter sees it far from the site, so the site's position is being used.
                self.assertGreater(separation((ra, dec), (geo_ra, geo_dec)), 25)
                geo = ot.predict_orbit(body, utc, "500", solution="primary")
                self.assertLess(separation((geo_ra, geo_dec), (geo["ra_deg"], geo["dec_deg"])), limit)

    @unittest.skipUnless(DB.exists(), "needs the catalog database")
    def test_sky_match_accepts_other_sites(self):
        from orbit_atlas import sky_match as sky
        r = sky.sky_match(298.3647, -19.1403, UTC, "t09", 30)
        self.assertEqual((r["observatory"], r["observatory_name"]), ("T09", "Subaru Telescope, Maunakea"))


def mpc80(track, when, ra, dec, station):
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


class PathSearchStationTests(unittest.TestCase):
    def test_each_tracklet_is_predicted_from_its_own_station(self):
        # Anteros 0.13 AU from Earth: Subaru (T09) sees it about 28 arcsec from the geocenter.
        orb = ot.parse_orbit(ANTEROS)
        rows = []
        for track, code, site, shift in (("subaru", "T09", "T09", 0), ("decoy", "T09", "T09", 10 / 3600),
                                         ("wise", "C51", "500", 0)):
            for minutes in (0, 30):
                t = eph.parse_utc("2026-05-31T06:00:00Z") + timedelta(minutes=minutes)
                ra, dec, _, _ = ot.position(orb, ot.observer(t, site))
                rows.append(mpc80(track, t, ra + shift, dec, code))
        with TemporaryDirectory() as root:
            gz, db = Path(root) / "f.gz", Path(root) / "itf.sqlite3"
            with gzip.open(gz, "wb") as f:
                f.write(b"\n".join(rows))
            with patch("sys.stdout"):
                itf.build(gz, db, minimum=1, source_time="fixture")
            with patch("orbit_atlas.itf_index.location", return_value=db):
                r = ot.itf_path_search(json.dumps(ANTEROS), "2026-05-31", "2026-05-31", radius_arcsec=2)
        leads = {l["tracklet"]: l for l in r["leads"]}
        self.assertEqual(sorted(leads), ["subaru", "wise"])
        subaru, wise = leads["subaru"], leads["wise"]
        self.assertTrue(subaru["topocentric"])
        self.assertEqual(subaru["search_radius_arcsec"], 2)  # no parallax padding for a known site
        self.assertLess(subaru["separation_arcsec"], 0.5)
        self.assertEqual(subaru["status"], "motion_consistent")
        self.assertFalse(wise["topocentric"])
        self.assertGreater(wise["search_radius_arcsec"], 60)  # padded by one Earth radius of parallax
        self.assertTrue(any("C51" in n and "geocenter" in n for n in r["notes"]))


if __name__ == "__main__":
    unittest.main()
