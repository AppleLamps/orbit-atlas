"""Second agent test report: Earth approaches, missing uncertainty, solution choice,
Sky Match reliability, observability and input messages."""

import gzip
import sqlite3
import unittest
from contextlib import closing
from math import hypot
from pathlib import Path
from tempfile import TemporaryDirectory

from orbit_atlas import itf_index as itf
from orbit_atlas import sky_match as sky
from orbit_atlas.atlas import lookup, search, unpack
from orbit_atlas.orbit_tools import predict_orbit


class EarthApproachTests(unittest.TestCase):
    def test_apophis_flyby_is_unconstrained(self):
        for when in ("2029-04-13T12:00:00Z", "2029-04-13T21:00:00Z"):
            with self.subTest(when=when):
                r = predict_orbit("Apophis", when, "500")
                self.assertEqual(r["reliability"]["level"], "unconstrained")
                self.assertLess(r["reliability"]["earth_distance_au"], 0.05)
                self.assertIn("Earth's gravity", r["warning"])

    def test_apophis_after_flyby_is_unconstrained(self):
        r = predict_orbit("Apophis", "2031-01-01T00:00:00Z", "500")
        self.assertEqual(r["reliability"]["level"], "unconstrained")
        self.assertIn("closest_earth_approach_since_epoch", r["reliability"])
        self.assertTrue(r["reliability"]["closest_earth_approach_since_epoch"]["utc"].startswith("2029-04-1"))

    def test_near_earth_objects_away_from_encounters_can_be_good(self):
        # Earth and the other planets are modelled, so a well-observed near-Earth object is
        # rated on its own terms until an encounter. Before the 2029 flyby Apophis stayed
        # within an arcsecond of Horizons.
        r = predict_orbit("Apophis", "2026-12-19T00:00:00Z", "500")
        self.assertEqual(r["reliability"]["level"], "good")
        self.assertFalse(any("near-Earth object" in x for x in r["reliability"]["reasons"]))
        before = predict_orbit("Apophis", "2029-04-10T00:00:00Z", "500")["reliability"]
        self.assertNotEqual(before["level"], "unconstrained")
        self.assertIn("Earth's gravity", " ".join(before["reasons"]))

    def test_distant_objects_stay_good(self):
        r = predict_orbit("Sedna", "2027-01-01T00:00:00Z", "X05")
        self.assertEqual(r["reliability"]["level"], "good")
        self.assertNotIn("closest_earth_approach_since_epoch", r["reliability"])


class MissingUncertaintyTests(unittest.TestCase):
    def test_orbits_without_uncertainty_are_unknown(self):
        r = predict_orbit("Pluto", "2027-01-01T00:00:00Z", "X05", solution="primary")
        self.assertEqual(r["reliability"]["level"], "unknown")
        self.assertIn("no condition code or uncertainty", r["warning"])

    def test_long_extrapolation_warns_of_degrees(self):
        r = predict_orbit("3D", "2027-01-01T00:00:00Z", "500")
        self.assertEqual(r["reliability"]["level"], "unconstrained")  # lost since the 1850s
        self.assertGreater(r["reliability"]["years_from_epoch"], 150)
        # No uncertainty on record, so there is no combined estimate, only the model's own error.
        self.assertIsNone(r["reliability"]["position_error_arcsec_estimate"])
        self.assertGreater(r["reliability"]["model_error_arcsec_estimate"], 36000)  # over 10 degrees
        self.assertIn("degrees", r["warning"])


class SolutionChoiceTests(unittest.TestCase):
    def test_auto_uses_the_much_newer_mpc_epoch(self):
        auto = predict_orbit("Pluto", "2027-01-01T00:00:00Z", "X05")
        self.assertEqual(auto["orbit"]["solution"], "mpc")
        self.assertIn("years closer", auto["orbit"]["solution_note"])
        self.assertEqual(auto["reliability"]["level"], "good")
        primary = predict_orbit("Pluto", "2027-01-01T00:00:00Z", "X05", solution="primary")
        gap = hypot(*sky._offset((auto["ra_deg"], auto["dec_deg"]), (primary["ra_deg"], primary["dec_deg"])))
        # Two-body, the 2016 orbit was 111 arcsec off by 2027; integrated, the two agree.
        self.assertLess(gap, 1)

    def test_auto_keeps_a_current_jpl_orbit(self):
        r = predict_orbit("Arrokoth", "2026-06-01T03:00:00Z", "X05")
        self.assertEqual(r["orbit"]["solution"], "primary")
        self.assertNotIn("solution_note", r["orbit"])

    def test_solution_input(self):
        with self.assertRaisesRegex(ValueError, "solution must be"):
            predict_orbit("Pluto", "2027-01-01T00:00:00Z", solution="newest")
        with self.assertRaisesRegex(ValueError, "flagged"):
            predict_orbit("2016 LB89", "2026-12-14T00:00:00Z", solution="mpc")
        self.assertEqual(predict_orbit("2016 LB89", "2026-12-14T00:00:00Z")["orbit"]["solution"], "primary")


class SkyMatchReliabilityTests(unittest.TestCase):
    def test_each_match_is_rated(self):
        r = sky.sky_match(255.886934315, -23.414915953, "2026-12-14T00:00:00Z", "X05", 5)  # Horizons
        lb89 = next(m for m in r["matches"] if m["designation"] == "2016 LB89")
        self.assertEqual(lb89["reliability"]["level"], "unconstrained")
        self.assertIsNone(lb89["n_oppositions"])  # its flagged MPC fit's count is withheld
        self.assertIn("too close to the Sun", r["observability"]["note"])
        good = sky.sky_match(298.3647480121, -19.1402808003, "2026-06-01T03:00:00Z", "X05", 1)
        self.assertEqual(good["matches"][0]["reliability"]["level"], "good")
        self.assertNotIn("note", good["observability"])

    def test_observatory_message_names_the_value(self):
        with self.assertRaisesRegex(ValueError, "'500'"):
            sky.sky_match(1, 2, "2026-06-01T03:00:00Z", "500", 30)


class ObservabilityTests(unittest.TestCase):
    def test_solar_elongation(self):
        near_sun = predict_orbit("2026 HF26", "2026-12-14T00:00:00Z", "W84")["observability"]
        self.assertAlmostEqual(near_sun["solar_elongation_deg"], 9.5, delta=0.3)
        self.assertIn("too close to the Sun", near_sun["note"])
        dark_sky = predict_orbit("Arrokoth", "2026-06-01T03:00:00Z", "X05")["observability"]
        self.assertGreater(dark_sky["solar_elongation_deg"], 90)
        self.assertNotIn("note", dark_sky)


class LookupAndInputTests(unittest.TestCase):
    def test_packed_designations(self):
        self.assertEqual(unpack("K14M69U"), "2014 MU69")
        self.assertEqual(unpack("J95X00A"), "1995 XA")
        self.assertEqual(unpack("K07Tf8A"), "2007 TA418")
        self.assertEqual(unpack("A0345"), "100345")
        self.assertEqual(unpack("~0000"), "620000")
        self.assertIsNone(unpack("2014 MU69"))
        r = lookup("K14M69U")
        self.assertEqual((r["matches"], r["unpacked_designation"], r["records"][0]["name"]),
                         (1, "2014 MU69", "Arrokoth"))

    def test_flagged_mpc_fields_are_withheld(self):
        rec = lookup("2016 LB89")["records"][0]
        self.assertIsNone(rec["n_oppositions"])
        self.assertEqual(rec["latest_obs"], rec["last_obs"])
        self.assertIn("mpc_fields_withheld", rec)
        row, = search({"designation": "2016 LB89"})
        self.assertIsNone(row["n_oppositions"])

    def test_messages_name_the_problem(self):
        with self.assertRaisesRegex(ValueError, "Unknown sort field 'qau'.*q_au"):
            search({}, "-qau")
        with self.assertRaisesRegex(ValueError, r"convert .*\+05:00 to UTC"):
            sky._time("2026-06-01T03:00:00+05:00")

    def test_itf_unindexed_lines_are_explained(self):
        line = f"{'lead':>12}  C{'2014 04 27.13269':17}{'14 10 21.92':12}{'-12 26 00.4':12}{'':21}W84"
        with TemporaryDirectory() as root:
            gz, db = Path(root) / "f.gz", Path(root) / "itf.sqlite3"
            gz.write_bytes(gzip.compress(line.encode() + b"\nnot a position"))
            itf.build(gz, db, minimum=1, source_time="fixture")
            with closing(sqlite3.connect(db)) as c:
                meta = itf.metadata(c)
        self.assertEqual(meta["unindexed_lines"], 1)
        self.assertIn("not searched", meta["unindexed_lines_note"])


if __name__ == "__main__":
    unittest.main()
