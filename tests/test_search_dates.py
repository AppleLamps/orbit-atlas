"""Date filters and sorting must follow time order, including years before 1000."""

import sqlite3
import unittest
from contextlib import closing

from orbit_atlas.atlas import _date_key, _date_sql, search

# Stored dates are not zero-padded before year 1000.
IN_ORDER = ["-146-08-06", "-43-05-30", "240-11-10", "962-01-28", "1499-09-06",
            "2025-07", "2025-07-15", "2025-??-??", "2026-12-01"]


class DateKeyTests(unittest.TestCase):
    def test_sql_and_python_keys_agree_and_sort(self):
        with closing(sqlite3.connect(":memory:")) as c:
            keys = [c.execute("select " + _date_sql("x") + " from (select ? as x)", (d,)).fetchone()[0]
                    for d in IN_ORDER]
            self.assertEqual(keys, [_date_key(d) for d in IN_ORDER])
            self.assertEqual(sorted(keys), keys)
            self.assertIsNone(c.execute("select " + _date_sql("null")).fetchone()[0])

    def test_bad_dates(self):
        for value in ["yesterday", "2020/01/01", "12345", "2020-1-1", ""]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                _date_key(value)


class CatalogDateTests(unittest.TestCase):
    def test_old_comets_sort_and_filter_by_time(self):
        newest = search({"min_latest_obs": "2026-12-01"}, "-latest_obs", 5)
        self.assertTrue(all(r["latest_obs"] >= "2026-12-01" for r in newest))
        ancient = search({"max_first_obs": "1000-01-01"}, "first_obs", 50)
        self.assertEqual([r["designation"] for r in ancient][:3], ["-146 P1", "-43 K1", "240 V1"])
        self.assertIn("962 B1", [r["designation"] for r in ancient])
        self.assertEqual(search({"lt_latest_obs": "0001-01-01"}, "id", 5)[0]["designation"], "-146 P1")


if __name__ == "__main__":
    unittest.main()
