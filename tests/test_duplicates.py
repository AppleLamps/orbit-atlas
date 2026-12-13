"""Checks for possible-duplicate flags and their use in Sky Match."""

import sqlite3
import unittest
from contextlib import closing

from orbit_atlas import duplicates
from orbit_atlas import sky_match as sky
from orbit_atlas.atlas import connect, record, resolve


class StoredDuplicateTests(unittest.TestCase):
    def test_known_pairs_and_flags(self):
        with closing(connect()) as c:
            hf26, = resolve(c, "2026 HF26")
            hit = {d["id"]: d for d in record(c, hf26)["possible_duplicates"]}
            hirundo, = resolve(c, "706")
            self.assertEqual(hit[hirundo]["evidence"], "position")
            self.assertEqual(hit[hirundo]["tier"], "A")
            mw109, = resolve(c, "2025 MW109")
            self.assertIn(resolve(c, "139P")[0],
                          {d["id"] for d in record(c, mw109)["possible_duplicates"]})
            lb89, = resolve(c, "2016 LB89")
            self.assertEqual(record(c, lb89)["orbit_flags"][0]["flag"],
                             "fit_includes_other_object")
            self.assertNotIn("possible_duplicates", record(c, resolve(c, "Arrokoth")[0]))

    def test_sky_match_skips_flagged_mpc_orbit(self):
        with closing(connect()) as c:
            lb89, = resolve(c, "2016 LB89")
            kinds = [r["solution_kind"] for r in sky._orbit_rows(c) if r["id"] == lb89]
            self.assertEqual(kinds, ["primary"])
            excluded = sky._excluded_solutions(c)
        self.assertIn(lb89, {e["id"] for e in excluded})

    def test_sky_match_annotates_results(self):
        result = sky.sky_match(298.3647480121, -19.1402808003, "2026-06-01T03:00:00Z", "X05", 1)
        self.assertEqual(result["matches"][0]["possible_duplicates"], [])
        self.assertTrue(result["excluded_solutions"])


class FlagRuleTests(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.c.executescript("""
            create table objects(id integer primary key, designation text, n_obs integer,
                                 first_obs text, last_obs text);
            create table mpc_orbits(id integer primary key, n_obs integer, arc_years text,
                                    last_obs text);
            create table conflicts(alias text, retained_id integer, excluded_id integer, reason text);
        """)

    def rows(self, objects, mpc):
        self.c.executemany("insert into objects values(?,?,?,?,?)", objects)
        self.c.executemany("insert into mpc_orbits values(?,?,?,?)", mpc)
        self.c.execute("insert into conflicts values('NEW',1,2,'')")
        return duplicates._mpc_link_rows(self.c)

    def test_merged_fit_is_flagged(self):
        pairs, flags = self.rows(
            [(1, "NEW", 14, "2025-06-25", "2025-07-20"), (2, "OLD", 4, "2016-06-09", "2016-06-10")],
            [(1, 14, None, "2025-07-20"), (2, 16, "2016-2025", "2025-07-20")])
        self.assertEqual(len(pairs), 1)
        self.assertEqual([f[0] for f in flags], [2])

    def test_own_arc_is_not_flagged(self):
        _, flags = self.rows(
            [(1, "NEW", 10, "2021-09-04", "2021-09-15"), (2, "OLD", 33, "2010-11-02", "2022-11-26")],
            [(1, 8, None, "2021-09-15"), (2, 33, "2010-2022", "2022-11-26")])
        self.assertEqual(flags, [])

    def test_comet_fragments_are_not_pairs(self):
        self.assertTrue(duplicates._fragments("73P-BO", "73P-N"))
        self.assertFalse(duplicates._fragments("2026 SW11", "2026 SA12"))


if __name__ == "__main__":
    unittest.main()
