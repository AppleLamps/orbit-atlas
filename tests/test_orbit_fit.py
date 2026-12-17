"""fit_orbit: differential correction of an orbit to MPC 80-column lines and ITF tracklets."""

import gzip
import json
import math
import random
import unittest
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from orbit_atlas import ephemeris as eph
from orbit_atlas import itf_index as itf
from orbit_atlas import orbit_tools as ot
from orbit_atlas.fetch import DB
from orbit_atlas.orbit_fit import (_limit, _quad, _scaled_inverse, chi2_probability, fit_orbit, mpc80_line,
                                   read_observations)

KEYS = ("epoch_jd", "a_au", "e", "i_deg", "node_deg", "peri_deg", "ma_deg")
ANTEROS = {"epoch_jd": 2461200.5, "a_au": 1.43102051406163, "e": 0.2561964014618939,
           "i_deg": 8.708585797766592, "node_deg": 246.2739400470308, "peri_deg": 338.4910802354919,
           "ma_deg": 15.55496588011172}
ARROKOTH = {"epoch_jd": 2461000.5, "a_au": 44.58, "e": 0.0375, "i_deg": 2.45, "node_deg": 158.9,
            "peri_deg": 176.0, "ma_deg": 316.0}


def lines_for(orbit, start, nights, stations=("X05", "T09", "F51"), sigma=0.0, seed=0, name="synthetic"):
    """Two observations an hour apart on each night, from each station in turn, with Gaussian noise."""
    orb, rng, out = ot.parse_orbit(orbit), random.Random(seed), []
    first = eph.parse_utc(start)
    for k, night in enumerate(nights):
        station = stations[k % len(stations)]
        for hour in (0, 1):
            t = first + timedelta(days=night, hours=hour)
            ra, dec, _, _ = eph.position(orb, eph.observer(t, station))
            ra += rng.gauss(0, sigma) / 3600 / math.cos(math.radians(dec))
            dec += rng.gauss(0, sigma) / 3600
            out.append(mpc80_line(ra, dec, t, station, name))
    return out


def shifted(line, arcsec):
    """The same line moved north by arcsec."""
    raw = line.encode()
    _, name, station, us, ra, dec, _, _ = itf.parse(1, raw)
    return mpc80_line(ra, dec + arcsec / 3600, itf.iso(us), station, name)


class StateTests(unittest.TestCase):
    def test_elements_survive_a_round_trip_through_the_state(self):
        for orbit in (ANTEROS, ARROKOTH, {**ARROKOTH, "e": 0.0}, {**ANTEROS, "i_deg": 179.0, "e": 0.9}):
            orb = ot.parse_orbit(orbit)
            jd, r, v = eph.state_from_elements(orb)
            mu = (math.tau / orb["period_days"]) ** 2 * orb["a_au"] ** 3
            back = eph.elements_from_state(jd, r, v, mu)
            again = ot.parse_orbit({k: back[k] for k in KEYS})
            _, r2, v2 = eph.state_from_elements(again)
            self.assertLess(max(abs(a - b) for a, b in zip(list(r) + list(v), list(r2) + list(v2))), 1e-10)

    def test_an_unbound_state_raises(self):
        with self.assertRaises(ValueError):
            eph.elements_from_state(2461000.5, (1.0, 0.0, 0.0), (0.0, 0.03, 0.0))

    def test_chi_square_probability(self):
        self.assertAlmostEqual(chi2_probability(11.829, 2), 0.0027, places=5)
        self.assertAlmostEqual(chi2_probability(4.0, 4), 0.406, places=3)
        self.assertIsNone(chi2_probability(1.0, 0))
        # 3 sigma for the whole set: one observation of n is tested at 0.0027 / n.
        self.assertAlmostEqual(_limit(0.0027, 1), 11.829, places=3)
        self.assertAlmostEqual(math.exp(-_limit(0.0027, 16) / 2) * 16, 0.0027)


class ObservationTests(unittest.TestCase):
    def test_lines_round_trip(self):
        for ra, dec, utc in ((0.0, -89.99, "2026-01-01T00:00:00Z"), (359.99999999, 12.3456789, "2026-06-30T23:59:59.99Z"),
                             (180.123456, -0.0000001, "2025-03-04T12:00:00Z")):
            line = mpc80_line(ra, dec, utc, "t09", "abc")
            self.assertEqual(len(line), 80)
            _, name, station, us, ra2, dec2, _, _ = itf.parse(1, line.encode())
            self.assertEqual((name, station), ("abc", "T09"))
            self.assertLess(abs(eph.offset((ra, dec), (ra2, dec2))[0]), 0.008)
            self.assertLess(abs(dec2 - dec) * 3600, 0.006)
            self.assertLess(abs(us - itf.utc_us(eph.parse_utc(utc))), 44_000)

    def test_bad_input_is_explained(self):
        good = mpc80_line(10, 10, "2026-01-01T00:00:00Z", "X05")
        cases = {"Supply observations": [], "exactly 80 characters": [good + " "],
                 "second line of a spacecraft": [good[:14] + "s" + good[15:]],
                 "Unknown observatory code": [good[:77] + "ZZZ"],
                 "no fixed place on Earth": [good[:77] + "C51"]}
        for text, observations in cases.items():
            with self.subTest(text), self.assertRaises(ValueError) as caught:
                read_observations(observations, 0.5)
            self.assertIn(text, str(caught.exception))
        with patch("orbit_atlas.itf_index.location", return_value=Path("missing-itf.sqlite3")):
            with self.assertRaises(ValueError) as caught:
                read_observations(["t830011"], 0.5)
        self.assertIn("ITF index", str(caught.exception))
        with self.assertRaises(ValueError):
            fit_orbit(json.dumps(ARROKOTH), [good], sigma_arcsec=0)

    def test_text_and_duplicates(self):
        lines = lines_for(ARROKOTH, "2026-06-01T03:00:00Z", [0])
        records, meta = read_observations("\r\n".join(lines + lines[:1]), 0.3)
        self.assertEqual((len(records), meta), (2, None))
        self.assertEqual({r["sigma"] for r in records}, {0.3})


@unittest.skipUnless(DB.exists(), "needs the catalog database: python -m orbit_atlas.fetch")
class FitTests(unittest.TestCase):
    def test_noisy_observations_recover_the_orbit(self):
        # Arrokoth seen 16 times over 395 days from three stations with 0.2 arcsec of noise; the
        # fit starts from a perturbed orbit and has no anchor.
        lines = lines_for(ARROKOTH, "2025-05-20T05:00:00Z", [0, 1, 7, 30, 60, 365, 366, 395], sigma=0.2, seed=3)
        start = dict(ARROKOTH, a_au=ARROKOTH["a_au"] * 1.002, e=ARROKOTH["e"] + 0.003,
                     i_deg=ARROKOTH["i_deg"] + 0.02, node_deg=ARROKOTH["node_deg"] + 0.02,
                     peri_deg=ARROKOTH["peri_deg"] - 0.05, ma_deg=ARROKOTH["ma_deg"] + 0.1)
        r = fit_orbit(json.dumps(start), lines, sigma_arcsec=0.2)
        self.assertEqual(r["verdict"], "fits", r["summary"])
        self.assertTrue(r["converged"])
        self.assertLess(abs(r["rms_arcsec"] - 0.2), 0.08)
        self.assertEqual(r["chi_square"]["degrees_of_freedom"], 2 * 16 - 6)
        self.assertEqual(len(r["observations"]), 16)
        # The truth lies inside the fitted covariance: Mahalanobis distance of the state.
        _, tr, tv = eph.state_from_elements(ot.parse_orbit(ARROKOTH))
        _, fr, fv = eph.state_from_elements(ot.parse_orbit(r["orbit"]))
        diff = [a - b for a, b in zip(list(fr) + list(fv), list(tr) + list(tv))]
        self.assertLess(_quad(diff, _scaled_inverse(r["orbit"]["covariance"]["matrix"])[0]), 20.1)
        for key, sigma in r["element_sigmas"].items():
            delta = r["orbit"][key] - ARROKOTH[key]
            if key.endswith("_deg") and key != "i_deg":
                delta = (delta + 180) % 360 - 180
            self.assertLess(abs(delta), 4 * sigma, key)
        self.assertAlmostEqual(r["orbit"]["a_au"], ARROKOTH["a_au"], delta=0.05)

    def test_an_offset_tracklet_is_rejected(self):
        lines = lines_for(ARROKOTH, "2026-05-20T05:00:00Z", [0, 1, 30, 31, 60], sigma=0.1, seed=1)
        decoy = [shifted(line, 5) for line in lines_for(ARROKOTH, "2026-06-05T05:00:00Z", [0], name="decoy")]
        r = fit_orbit(json.dumps(ARROKOTH), lines + decoy, sigma_arcsec=0.1, anchor=False)
        self.assertEqual(r["verdict"], "partly fits", r["summary"])
        self.assertIn("decoy", r["summary"])
        results = {t["tracklet"]: t["result"] for t in r["tracklets"]}
        self.assertEqual(results.pop("decoy"), "rejected")
        self.assertEqual(set(results.values()), {"fits"})
        rejected = [o for o in r["observations"] if o["rejected"]]
        self.assertEqual({o["tracklet"] for o in rejected}, {"decoy"})
        self.assertEqual(len(rejected), len(r["rejected"]))
        self.assertLess(r["rms_arcsec"], 0.2)
        self.assertGreater(min(abs(o["residual_dec_arcsec"]) for o in rejected), 3)

    def test_catalog_orbit_is_anchored_and_tells_its_tracklets_apart(self):
        lines = lines_for("Arrokoth", "2026-06-01T03:00:00Z", [0], sigma=0.05, seed=2, name="good")
        bad = [shifted(line, 30) for line in lines_for("Arrokoth", "2026-06-01T05:00:00Z", [0], name="bad")]
        good = fit_orbit("Arrokoth", lines, sigma_arcsec=0.1)
        self.assertEqual(good["verdict"], "fits", good["summary"])
        self.assertEqual(good["anchor"]["pseudo_observations"], 30)
        self.assertLess(good["anchor"]["largest_shift_arcsec"], 0.1)
        self.assertEqual(good["chi_square"]["degrees_of_freedom"], 4)
        self.assertEqual([(t["tracklet"], t["result"]) for t in good["tracklets"]], [("good", "fits")])
        both = fit_orbit("Arrokoth", lines + bad, sigma_arcsec=0.1)
        self.assertEqual(both["verdict"], "partly fits", both["summary"])
        self.assertTrue(both["summary"].startswith("partly fits: 2 of 4 observations (good)"), both["summary"])
        self.assertEqual({o["tracklet"] for o in both["observations"] if o["rejected"]}, {"bad"})
        self.assertEqual([(t["tracklet"], t["observations"], t["rejected"], t["result"]) for t in both["tracklets"]],
                         [("good", 2, 0, "fits"), ("bad", 2, 2, "rejected")])
        alone = fit_orbit("Arrokoth", bad, sigma_arcsec=0.1)
        self.assertEqual(alone["verdict"], "does not fit")
        self.assertIn(alone["tracklets"][0]["result"], ("rejected", "does not fit"))

    def test_the_fitted_covariance_sets_the_prediction_uncertainty(self):
        lines = lines_for(ARROKOTH, "2026-05-20T05:00:00Z", [0, 1, 30, 31, 60], sigma=0.1, seed=4)
        r = fit_orbit(json.dumps(ARROKOTH), lines, sigma_arcsec=0.1, anchor=False)
        supplied = ot.predict_orbit(json.dumps(ARROKOTH), "2026-08-01T00:00:00Z", "X05")["reliability"]
        self.assertEqual(supplied["level"], "unknown")
        fitted = ot.predict_orbit(r["orbit"], "2026-08-01T00:00:00Z", "X05")["reliability"]
        self.assertEqual(fitted["uncertainty_source"], "covariance")
        self.assertNotEqual(fitted["level"], "unknown")
        self.assertGreater(fitted["position_error_arcsec_estimate"], 0)
        self.assertLess(fitted["position_error_arcsec_estimate"], 60)
        years = ot.predict_orbit(r["orbit"], "2036-08-01T00:00:00Z", "X05")["reliability"]
        self.assertGreater(years["position_error_arcsec_estimate"], fitted["position_error_arcsec_estimate"])
        # A fitted orbit seeds a further fit, held by its covariance.
        more = lines_for(ARROKOTH, "2026-09-01T03:00:00Z", [0], sigma=0.1, seed=5)
        again = fit_orbit(r["orbit"], more, sigma_arcsec=0.1)
        self.assertEqual(again["verdict"], "fits", again["summary"])
        self.assertIn("covariance", again["anchor"])
        with self.assertRaises(ValueError):
            ot.parse_orbit({**ARROKOTH, "covariance": [[1, 0], [0, 1]]})


class TrackletTests(unittest.TestCase):
    def test_tracklets_by_id_station_and_lead(self):
        lines = (lines_for(ANTEROS, "2026-05-31T06:00:00Z", [0], stations=("T09",), name="tk1")
                 + lines_for(ANTEROS, "2026-06-02T06:00:00Z", [0], stations=("F51",), name="tk2")
                 + lines_for(ANTEROS, "2026-06-03T06:00:00Z", [0], stations=("X05",), name="tk2"))
        with TemporaryDirectory() as root:
            gz, db = Path(root) / "f.gz", Path(root) / "itf.sqlite3"
            with gzip.open(gz, "wb") as f:
                f.write("\n".join(lines).encode("ascii"))
            with patch("sys.stdout"):
                itf.build(gz, db, minimum=1, source_time="fixture")
            with patch("orbit_atlas.itf_index.location", return_value=db):
                one, meta = read_observations(["tk1"], 0.5)
                self.assertEqual([(r["station"], r["source"]) for r in one], [("T09", "itf")] * 2)
                self.assertIn("first_utc", meta)
                with self.assertRaises(ValueError) as caught:
                    read_observations(["tk2"], 0.5)
                self.assertIn("several stations", str(caught.exception))
                self.assertEqual({r["station"] for r in read_observations(["f51:tk2"], 0.5)[0]}, {"F51"})
                lead = {"tracklet": "tk2", "station": "X05", "tracklet_first_utc": "2026-06-03T06:00:00Z",
                        "tracklet_last_utc": "2026-06-03T07:00:00Z"}
                self.assertEqual(len(read_observations([lead], 0.5)[0]), 2)
                with self.assertRaises(ValueError):
                    read_observations(["X05:nothing"], 0.5)
                if DB.exists():
                    r = fit_orbit(json.dumps(ANTEROS), ["tk1", "F51:tk2", lead], sigma_arcsec=0.2)
                    self.assertEqual(r["verdict"], "fits", r["summary"])
                    self.assertLess(r["rms_arcsec"], 0.05)
                    self.assertEqual(r["itf_snapshot"]["source_modified"], "fixture")


def _real_index():
    try:
        path = itf.location()
        if not path.is_file() or not DB.exists():
            return False
        with closing(itf.connect(path)) as db:
            return db.execute("SELECT 1 FROM obs WHERE station='T09' AND tracklet='t830011'").fetchone() is not None
    except Exception:
        return False


@unittest.skipUnless(_real_index(), "needs the catalog and the local ITF index with tracklet t830011")
class RealIndexTests(unittest.TestCase):
    def test_2025_nq549_leads(self):
        # itf_path_search "2025 NQ549" with growth 2 finds two T09 tracklets on 2023-08-13; at most
        # one can be the object.
        ok = fit_orbit("2025 NQ549", ["T09:t830011"])
        self.assertEqual(ok["verdict"], "fits", ok["summary"])
        self.assertLess(ok["rms_arcsec"], 0.1)
        bad = fit_orbit("2025 NQ549", ["T09:t830012"])
        self.assertEqual(bad["verdict"], "does not fit")
        self.assertEqual(bad["tracklets"][0]["result"], "does not fit")
        both = fit_orbit("2025 NQ549", ["T09:t830011", "T09:t830012"])
        self.assertEqual(both["verdict"], "partly fits", both["summary"])
        self.assertEqual({t["tracklet"]: t["result"] for t in both["tracklets"]},
                         {"t830011": "fits", "t830012": "rejected"})
        self.assertEqual({o["tracklet"] for o in both["observations"] if o["rejected"]}, {"t830012"})
        self.assertLess(both["rms_arcsec"], 0.1)

    def test_rl00js0_tracklets(self):
        rl = {"label": "RL00js0", "epoch_jd": 2460862.0, "a_au": 98.8707, "e": 0.40408, "i_deg": 39.9071,
              "node_deg": 78.258, "peri_deg": 124.074, "ma_deg": 18.059, "arc": ["2016-06-07", "2026-06-12"]}
        r = fit_orbit(json.dumps(rl), ["X05:RL00js0"], sigma_arcsec=0.15)
        self.assertEqual(r["verdict"], "fits", r["summary"])
        self.assertEqual(len(r["observations"]), 11)
        self.assertLess(r["rms_arcsec"], 0.15)


if __name__ == "__main__":
    unittest.main()
