"""Exports stream one catalog row per object, with aliases, and match the bundled files."""

import json
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from orbit_atlas import export
from orbit_atlas.atlas import DATA, connect

try:
    import pyarrow.parquet as pq
except ImportError:
    pq = None


def by_id(path):
    with path.open(encoding="utf-8") as f:
        return {row["id"]: row for row in map(json.loads, f)}


class JsonLinesTests(unittest.TestCase):
    def test_class_export_matches_the_bundled_file(self):
        with TemporaryDirectory() as root:
            out = Path(root) / "tno.jsonl"
            export.run(out, "TNO")
            rows = by_id(out)
        with closing(connect()) as c:
            self.assertEqual(len(rows), c.execute("select count(*) from objects where class='TNO'").fetchone()[0])
        self.assertTrue(all(r["class"] == "TNO" and isinstance(r["aliases"], list) for r in rows.values()))
        self.assertIn("Arrokoth", next(r for r in rows.values() if r["designation"] == "486958")["aliases"])
        # data/TNO.jsonl is shipped with the repository; it must come from this snapshot.
        self.assertEqual(rows, by_id(DATA / "TNO.jsonl"))

    def test_refusals(self):
        with TemporaryDirectory() as root:
            existing = Path(root) / "kept.jsonl"
            existing.write_text("keep\n")
            with self.assertRaises(FileExistsError):
                export.run(existing, "IEO")
            self.assertEqual(existing.read_text(), "keep\n")
            with self.assertRaisesRegex(ValueError, "parquet or .jsonl"):
                export.run(Path(root) / "out.csv", "IEO")


@unittest.skipIf(pq is None, "needs pyarrow")
class ParquetTests(unittest.TestCase):
    def test_parquet_matches_json_lines(self):
        with TemporaryDirectory() as root:
            out = Path(root) / "ieo.parquet"
            export.run(out, "IEO")
            table = pq.read_table(out).to_pylist()
            export.run(Path(root) / "ieo.jsonl", "IEO")
            self.assertEqual({r["id"]: r for r in table}, by_id(Path(root) / "ieo.jsonl"))

    def test_bundled_parquet_matches_the_bundled_json_lines(self):
        rows = {r["id"]: r for r in pq.read_table(DATA / "TNO.parquet").to_pylist()}
        self.assertEqual(rows, by_id(DATA / "TNO.jsonl"))


if __name__ == "__main__":
    unittest.main()
