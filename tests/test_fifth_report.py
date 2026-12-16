"""Regressions from the fifth tester report: orbits inside the Sun, estimates that look
more precise than they are, false clashing-bounds notes, and repeated or stale notes."""

import asyncio
import json
import unittest

from orbit_atlas.orbit_tools import predict_orbit
from orbit_atlas.sky_match import _excluded_solutions, connect

try:
    from orbit_atlas import ai_server
except ImportError:  # mcp is missing, or is the incompatible 2.x series
    ai_server = None

BASE = {"epoch_jd": 2461200.5, "a_au": 44, "e": 0.05, "i_deg": 2, "node_deg": 150,
        "peri_deg": 180, "ma_deg": 10}


def supplied(**change):
    return predict_orbit(json.dumps({**BASE, **change}), "2027-01-01", "500")


class SunTests(unittest.TestCase):
    def test_orbit_wholly_inside_the_sun_is_rejected(self):
        # The report's case: q 0.003 AU and e 0.2 give an aphelion of 0.0045 AU.
        with self.assertRaisesRegex(ValueError, "whole orbit inside the Sun"):
            predict_orbit(json.dumps({**{k: v for k, v in BASE.items() if k != "a_au"},
                                      "q_au": 0.003, "e": 0.2}), "2027-01-01")
        with self.assertRaisesRegex(ValueError, "inside the Sun"):
            supplied(a_au=0.004, e=0.0)

    def test_sungrazers_are_kept_with_a_note(self):
        grazer = supplied(a_au=3.0, e=0.9993)  # perihelion 0.0021 AU, like the Kreutz comets
        self.assertIn("inside the Sun", grazer["orbit"]["orbit_note"])
        self.assertNotIn("orbit_note", supplied()["orbit"])
        # Every catalogued comet with a perihelion inside the Sun still predicts.
        self.assertIn("ra_deg", grazer)
        # The smallest catalogued perihelion is 0.0011 AU (C/2007 M5); anything below 0.001 is an error.
        with self.assertRaisesRegex(ValueError, "deep inside the Sun"):
            supplied(a_au=3.0, e=0.9999)


class HonestEstimateTests(unittest.TestCase):
    def test_supplied_orbit_has_no_combined_estimate(self):
        rel = supplied()["reliability"]
        self.assertEqual(rel["level"], "unknown")
        self.assertIsNone(rel["position_error_arcsec_estimate"])
        self.assertIsNone(rel["uncertainty_3sigma_arcsec_estimate"])
        self.assertIsNone(rel["uncertainty_source"])
        self.assertGreater(rel["model_error_arcsec_estimate"], 0)
        self.assertIn("cannot be estimated", rel["warning"])
        self.assertIn("under 1 arcsecond", rel["warning"])
        self.assertNotIn("tens of arcseconds", rel["warning"])

    def test_warning_never_contradicts_the_numbers(self):
        for name, when in (("Sedna", "2027-01-01"), ("2016 LB89", "2027-01-01"), ("Pluto", "2030-01-01"),
                           ("Apophis", "2027-01-01"), ("1P", "2027-01-01"), ("2003 QN125", "2027-06-01")):
            with self.subTest(name=name):
                rel = predict_orbit(name, when, "500")["reliability"]
                total = rel["position_error_arcsec_estimate"]
                if rel["level"] == "good":
                    self.assertIsNone(rel["warning"])
                    self.assertLess(total, 60)
                if total is None:
                    self.assertIsNone(rel["uncertainty_3sigma_arcsec_estimate"])
                elif rel["warning"] and "Expect errors of about" in rel["warning"]:
                    self.assertGreater(total, 60)

    def test_good_always_means_under_60_arcsec_combined(self):
        # 2023 UJ92: orbit 27 arcsec. Its two-body model error was 59, each under 60 and together
        # 65; the perturbed model's is far smaller, so the old model error is put back here.
        from unittest.mock import patch
        with patch("orbit_atlas.orbit_tools.model_error_estimate", return_value=59.0):
            rel = predict_orbit("id:54529148", "2027-03-01", "500")["reliability"]
        self.assertGreater(rel["position_error_arcsec_estimate"], 60)
        self.assertEqual(rel["level"], "weak")
        self.assertIn("together about", rel["warning"])

    def test_condition_code_stands_in_for_a_missing_sigma(self):
        with connect() as db:
            row = db.execute("""select designation from objects where sigma_a_au is null
                                and condition_code = '2' and class = 'MBA' and last_obs > '2024'
                                order by id limit 1""").fetchone()
        db.close()
        rel = predict_orbit(row[0], "2027-01-01", "500", solution="primary")["reliability"]
        self.assertEqual(rel["uncertainty_source"], "condition_code")
        self.assertGreater(rel["uncertainty_3sigma_arcsec_estimate"], 0)
        self.assertIsNotNone(rel["position_error_arcsec_estimate"])
        self.assertEqual(predict_orbit("Sedna", "2027-01-01", "500")["reliability"]["uncertainty_source"],
                         "sigma_a_au")


class NoteTests(unittest.TestCase):
    def test_duplicate_note_names_each_object_once(self):
        note = predict_orbit("2016 LB89", "2027-01-01", "500")["duplicate_note"]
        self.assertEqual(note.count("2025 MH352"), 1)

    def test_sky_match_shows_the_corrected_flag_note(self):
        with connect() as db:
            excluded = _excluded_solutions(db)
        db.close()
        self.assertTrue(excluded)
        for flag in excluded:
            self.assertNotIn("Sky Match ignores this MPC orbit", flag["note"])
            self.assertIn("Do not use this MPC solution", flag["note"])


@unittest.skipIf(ai_server is None, 'needs the MCP SDK: python -m pip install "mcp>=1.12,<2"')
class BoundsNoteTests(unittest.TestCase):
    def notes(self, filters):
        result = asyncio.run(ai_server.mcp.call_tool("search_catalog", {"filters": filters, "limit": 3}))
        text, = [part.text for part in (result[0] if isinstance(result, tuple) else result)]
        out = json.loads(text)
        return out, [n for n in out.get("notes", []) if "cannot both hold" in n]

    def test_equal_inclusive_bounds_are_not_a_clash(self):
        out, clash = self.notes({"min_n_oppositions": 500, "max_n_oppositions": 500})
        self.assertEqual(clash, [])
        out, clash = self.notes({"min_n_oppositions": 20, "max_n_oppositions": 20, "class": "TNO"})
        self.assertEqual(clash, [])
        self.assertTrue(all(r["n_oppositions"] == 20 for r in out["rows"]))

    def test_real_clashes_are_reported(self):
        for filters in ({"gt_q_au": 40, "lt_q_au": 40}, {"min_q_au": 40, "lt_q_au": 40},
                        {"gt_q_au": 40, "max_q_au": 40}, {"min_q_au": 50, "max_q_au": 40},
                        {"gt_q_au": "50", "lt_q_au": "40"}, {"min_q_au": "50", "max_q_au": 40},
                        {"min_first_obs": "2020-01-01", "max_first_obs": "2019-01-01"},
                        {"min_q_au": 10, "gt_q_au": 40, "max_q_au": 40}):
            with self.subTest(filters=filters):
                out, clash = self.notes(filters)
                self.assertEqual(len(clash), 1)
                self.assertEqual(out["rows"], [])


@unittest.skipIf(ai_server is None, 'needs the MCP SDK: python -m pip install "mcp>=1.12,<2"')
class OrbitArgumentTests(unittest.TestCase):
    """MCP clients send JSON elements as text or as an object. Both must reach every orbit tool."""
    def call(self, name, arguments):
        result = asyncio.run(ai_server.mcp.call_tool(name, arguments))
        text, = [part.text for part in (result[0] if isinstance(result, tuple) else result)]
        return json.loads(text)

    def test_predict_orbit_takes_text_object_or_designation(self):
        as_text = self.call("predict_orbit", {"orbit": json.dumps(BASE), "utc": "2027-01-01"})
        as_object = self.call("predict_orbit", {"orbit": BASE, "utc": "2027-01-01"})
        self.assertEqual(as_text["ra_deg"], as_object["ra_deg"])
        for name in ("Sedna", "433", "2016 LB89"):
            self.assertIn("ra_deg", self.call("predict_orbit", {"orbit": name, "utc": "2027-01-01"}))

    def test_sky_match_takes_text_or_object(self):
        args = {"ra_deg": 298.3647, "dec_deg": -19.1403, "utc": "2026-06-01T03:00:00Z",
                "observatory": "X05", "radius_arcsec": 30}
        for orbit in (json.dumps(BASE), BASE, "Arrokoth"):
            with self.subTest(orbit=type(orbit).__name__):
                out = self.call("sky_match", {**args, "orbit": orbit})
                self.assertIn("ra_deg", out["supplied_orbit"])

    def test_itf_path_search_takes_text_or_object(self):
        for orbit in (json.dumps(BASE), BASE):
            out = self.call("itf_path_search", {"orbit": orbit, "start": "2025-01-01", "end": "2025-01-10"})
            self.assertIn("status", out)


if __name__ == "__main__":
    unittest.main()
