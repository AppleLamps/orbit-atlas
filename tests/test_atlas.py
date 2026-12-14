"""Catalog lookups and searches against the released database."""

import io
import json
import math
import sqlite3
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from orbit_atlas import atlas
from orbit_atlas.atlas import connect, lookup, record, resolve, search


class ConnectTests(unittest.TestCase):
    def test_database_is_read_only(self):
        with closing(connect()) as c:
            for statement in ["insert into aliases values('x', 1, 'test')",
                              "create table scratch(x)", "delete from objects where id=1"]:
                with self.subTest(statement=statement), self.assertRaises(sqlite3.Error):
                    c.execute(statement)

    def test_missing_database_names_the_fix(self):
        with patch.object(atlas, "DB", Path("/nonexistent/solar_system.sqlite")):
            with self.assertRaises(FileNotFoundError) as caught:
                connect()
        self.assertIn("orbit_atlas.fetch", str(caught.exception))


class ResolveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = connect()

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_spellings_of_one_object(self):
        for labels in [
            ("Ceres", "ceres", "CERES", "1", "00001", "(1)", " Ceres ", "id:20000001", "spk:20000001"),
            ("2014 MU69", "2014mu69", "2014 mu69", "Arrokoth", "  2014   MU69 "),
            ("1I", "A/2017 U1", "Oumuamua"),
        ]:
            with self.subTest(labels=labels):
                ids = {tuple(resolve(self.c, label)) for label in labels}
                self.assertEqual(len(ids), 1, ids)
                self.assertEqual(len(next(iter(ids))), 1)

    def test_prefixes(self):
        self.assertEqual(resolve(self.c, "id:399"), [399])
        self.assertEqual(resolve(self.c, "naif:399"), [399])
        # spk: only names small bodies; a planet id there is not a match.
        self.assertEqual(resolve(self.c, "spk:399"), [])
        self.assertEqual(resolve(self.c, "id:123456789012"), [])

    def test_no_match_and_injection(self):
        for label in ["", "   ", "()", "no such body 9999", "' OR 1=1 --", "%", "_"]:
            with self.subTest(label=label):
                self.assertEqual(resolve(self.c, label), [])

    def test_shared_names_return_every_body(self):
        self.assertGreater(len(resolve(self.c, "ATLAS")), 20)


class RecordTests(unittest.TestCase):
    def test_record_layout(self):
        with closing(connect()) as c:
            ceres = record(c, resolve(c, "Ceres")[0])
            pluto = record(c, resolve(c, "Pluto")[0])
            self.assertIsNone(record(c, 123456789012))
        self.assertEqual(ceres["name"], "Ceres")
        self.assertEqual(ceres["aliases"], sorted(ceres["aliases"]))
        self.assertIn("1943 XB", ceres["aliases"])
        self.assertEqual(ceres["mpc_orbit"]["id"], ceres["id"])
        self.assertAlmostEqual(ceres["a_au"], ceres["mpc_orbit"]["a_au"], delta=0.01)
        self.assertNotIn("additional_orbits", ceres)
        horizons = [o for o in pluto["additional_orbits"] if o["source"] == "Horizons"]
        self.assertEqual(len(horizons), 1)
        self.assertIsInstance(horizons[0]["details"], dict)
        self.assertNotIn("details_json", horizons[0])

    def test_lookup_caps_records_but_reports_all_matches(self):
        result = lookup("ATLAS")
        self.assertGreater(result["matches"], 20)
        self.assertEqual(len(result["records"]), 20)
        self.assertEqual(lookup("no such body 9999"), {"matches": 0, "records": []})


class SearchTests(unittest.TestCase):
    def test_comparison_operators(self):
        edge = search({"class": "TNO"}, "q_au", 1, 100)[0]["q_au"]
        at = {r["id"] for r in search({"class": "TNO", "q_au": edge}, limit=500)}
        self.assertTrue(at)
        # min_ and max_ include the bound; gt_ and lt_ exclude it.
        both = {r["id"] for r in search({"class": "TNO", "min_q_au": edge, "max_q_au": edge}, limit=500)}
        self.assertEqual(both, at)
        self.assertEqual(search({"class": "TNO", "gt_q_au": edge, "max_q_au": edge}), [])
        self.assertEqual(search({"class": "TNO", "min_q_au": edge, "lt_q_au": edge}), [])
        le = search({"class": "TNO", "max_q_au": edge}, "id", 500)
        lt = search({"class": "TNO", "lt_q_au": edge}, "id", 500)
        self.assertTrue(all(r["q_au"] <= edge for r in le))
        self.assertTrue(all(r["q_au"] < edge for r in lt))
        self.assertEqual(len(le) - len(lt), len(at))

    def test_sorting_and_paging(self):
        rows = search({"class": "TNO"}, "-a_au", 60)
        values = [r["a_au"] for r in rows]
        self.assertEqual(values, sorted(values, reverse=True))
        first, second = search({"class": "TNO"}, "-a_au", 30, 0), search({"class": "TNO"}, "-a_au", 30, 30)
        self.assertEqual(first + second, rows)
        ids = [r["id"] for r in search({"class": "TNO"}, "id", 50)]
        self.assertEqual(ids, sorted(ids))

    def test_nulls_sort_last_both_ways(self):
        for order in ("diameter_km", "-diameter_km"):
            with self.subTest(order=order):
                rows = search({"class": "TNO"}, order, 500, 0)
                self.assertIsNotNone(rows[0]["diameter_km"])
        # Past the last known diameter, only nulls remain.
        known = len(search({"class": "TNO", "min_diameter_km": 0}, "id", 500))
        self.assertLess(known, 500)
        tail = search({"class": "TNO"}, "diameter_km", 5, known)
        self.assertTrue(tail and all(r["diameter_km"] is None for r in tail))

    def test_limit_and_offset(self):
        self.assertEqual(len(search({"class": "TNO"}, limit=10**6)), 500)
        self.assertEqual(search({"class": "TNO"}, limit="3"), search({"class": "TNO"}, limit=3))
        # Impossible values are errors, so a mistake never looks like a real (short) answer.
        for kw in (dict(limit=0), dict(limit=-1), dict(offset=-5), dict(limit="many")):
            with self.subTest(**kw), self.assertRaises(ValueError):
                search({"class": "TNO"}, **kw)

    def test_label_narrows_the_search(self):
        tno = search({"class": "TNO"}, label="Arrokoth")
        self.assertEqual([r["designation"] for r in tno], ["486958"])
        self.assertEqual(search({"class": "MBA"}, label="Arrokoth"), [])
        self.assertEqual(search(label="no such body 9999"), [])
        self.assertGreater(len(search(label="ATLAS", limit=500)), 20)

    def test_empty_filters_are_ignored(self):
        self.assertEqual(search({"class": "TNO", "min_q_au": "", "e": None}, limit=5),
                         search({"class": "TNO"}, limit=5))

    def test_rejected_input(self):
        for filters, order in [({"nope": 1}, "id"), ({"min_nope": 1}, "id"),
                               ({"q_au": "far"}, "id"), ({"q_au": math.inf}, "id"),
                               ({"q_au": "nan"}, "id"), ({}, "nope"), ({}, "-nope"),
                               ({"id; drop table objects": 1}, "id"), ({}, "id; drop table objects")]:
            with self.subTest(filters=filters, order=order), self.assertRaises(ValueError):
                search(filters, order)


class CommandLineTests(unittest.TestCase):
    def run_main(self, *argv):
        out = io.StringIO()
        with patch("orbit_atlas.fetch.ensure_database"), redirect_stdout(out):
            atlas.main(list(argv))
        return json.loads(out.getvalue())

    def test_lookup_and_search(self):
        found = self.run_main("Eris")
        self.assertEqual((found["matches"], found["records"][0]["name"]), (1, "Eris"))
        rows = self.run_main("--filters", '{"class": "TNO", "gt_q_au": 50}', "--order=-q_au", "--limit", "3")
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["q_au"] > 50 for r in rows))
        labelled = self.run_main("Eris", "--filters", '{"class": "TNO"}')
        self.assertEqual([r["name"] for r in labelled], ["Eris"])


if __name__ == "__main__":
    unittest.main()
