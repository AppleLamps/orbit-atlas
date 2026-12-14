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
        self.addCleanup(self.c.close)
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


@unittest.skipIf(duplicates.np is None, "the scan needs NumPy")
class ScanTests(unittest.TestCase):
    """duplicates.apply on a small catalog with the released schema."""

    BASE = dict(kind="minor planet", epoch_jd=2460800.5, a_au=44.0, e=0.1, i_deg=10.0,
                node_deg=100.0, peri_deg=50.0, ma_deg=200.0, h_mag=7.0)

    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        self.addCleanup(self.c.close)
        with closing(connect()) as live:
            for name in ("objects", "mpc_orbits", "aliases", "conflicts"):
                self.c.execute(live.execute("select sql from sqlite_master where name=?",
                                            (name,)).fetchone()[0])

    def add(self, i, designation, arc, first, last, **change):
        row = {**self.BASE, **change, "id": i, "designation": designation, "arc_days": arc,
               "first_obs": first, "last_obs": last}
        self.c.execute(f"insert into objects({','.join(row)}) values({','.join('?' * len(row))})",
                       list(row.values()))

    def test_scan_finds_only_real_candidates(self):
        long_arc, short_arc = ("2010-01-01", "2025-01-01"), ("2025-06-01", "2025-06-06")
        self.add(1, "OLD", 5479, *long_arc)
        self.add(2, "NEW", 5, *short_arc, ma_deg=200.001)               # 3 arcsec away: tier A
        self.add(3, "FAR", 5, *short_arc, ma_deg=230.0)                 # elsewhere on the orbit
        self.add(4, "BRIGHT", 5, *short_arc, ma_deg=200.002, h_mag=4.0)  # 3 mag brighter
        self.add(5, "73P-B", 5479, *long_arc, kind="comet", a_au=3.06, e=0.69)
        self.add(6, "73P-C", 5, *short_arc, kind="comet", a_au=3.06, e=0.69, ma_deg=200.001)
        # Nearly flat orbits: the node is unreliable, so only the second pass pairs these.
        self.add(7, "FLAT", 5479, *long_arc, a_au=60.0, i_deg=0.001, node_deg=10.0, peri_deg=90.0)
        self.add(8, "FLAT2", 5, *short_arc, a_au=60.0, i_deg=0.001, node_deg=40.0, peri_deg=60.0)
        self.c.execute("insert into conflicts values('NEW2', 1, 3, 'secondary conflicts with primary')")
        log = []
        counts = duplicates.apply(self.c, lambda *parts: log.append(" ".join(map(str, parts))))
        pairs = {(a, b): (evidence, tier) for a, b, evidence, tier in self.c.execute(
            "select id, other_id, evidence, tier from possible_duplicates")}
        self.assertEqual(pairs[(1, 2)], ("position", "A"))
        self.assertEqual(pairs[(2, 1)], ("position", "A"))
        self.assertEqual(pairs[(7, 8)][0], "position")
        self.assertEqual(pairs[(1, 3)], ("mpc_extended_link", "MPC"))
        self.assertEqual(pairs[(3, 1)], ("mpc_extended_link", "MPC"))
        involved = {i for pair in pairs for i in pair}
        self.assertNotIn(4, involved)
        self.assertFalse({5, 6} & involved)
        self.assertEqual(counts["possible_duplicate_pairs"], 3)
        self.assertTrue(any("curated link skipped" in str(m) for m in log))
        sep, note = self.c.execute(
            "select separation_arcsec, note from possible_duplicates where id=1 and other_id=2").fetchone()
        self.assertLess(sep, 10)
        self.assertIn("No overlap", note)  # 2025-06 falls after OLD's last observation

    def test_apply_replaces_previous_results(self):
        self.add(1, "OLD", 5479, "2010-01-01", "2025-01-01")
        self.add(2, "NEW", 5, "2025-06-01", "2025-06-06", ma_deg=200.001)
        duplicates.apply(self.c, lambda *a: None)
        self.c.execute("update objects set ma_deg=260 where id=2")
        counts = duplicates.apply(self.c, lambda *a: None)
        self.assertEqual(counts["possible_duplicate_pairs"], 0)
        self.assertEqual(self.c.execute("select count(*) from possible_duplicates").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
