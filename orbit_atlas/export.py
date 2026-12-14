"""Stream one catalog row per object including aliases to JSON Lines or Parquet."""

import argparse, json
from contextlib import closing
from orbit_atlas.atlas import connect
from pathlib import Path


def rows(c, cl):
    sql = "select c.*, (select json_group_array(alias) from aliases where id=c.id) as aliases from catalog c"
    if cl:
        sql += " where c.class=?"
    for r in c.execute(sql, (cl,) if cl else ()):
        x = dict(r)
        x["aliases"] = json.loads(x["aliases"])
        yield x


def run(out, cl):
    with closing(connect()) as c:
        _write(c, out, cl)


def _write(c, out, cl):
    if out.suffix == ".jsonl":
        with out.open("x", encoding="utf-8") as f:
            for x in rows(c, cl):
                f.write(
                    json.dumps(
                        x, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                    )
                    + "\n"
                )
    elif out.suffix == ".parquet":
        import pyarrow as pa, pyarrow.parquet as pq

        if out.exists():
            raise FileExistsError(out)
        types = {"INTEGER": pa.int64(), "TEXT": pa.string(), "REAL": pa.float64()}
        schema = pa.schema(
            [
                (r[1], types.get(r[2].upper(), pa.string()))
                for r in c.execute("pragma table_info(catalog)")
            ]
            + [("aliases", pa.list_(pa.string()))]
        )
        buf = []
        with pq.ParquetWriter(out, schema, compression="zstd") as f:
            for x in rows(c, cl):
                buf.append(x)
                if len(buf) == 25000:
                    f.write_table(pa.Table.from_pylist(buf, schema=schema))
                    buf.clear()
            if buf:
                f.write_table(pa.Table.from_pylist(buf, schema=schema))
    else:
        raise ValueError("Use .parquet or .jsonl")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("--class", dest="cl")
    args = p.parse_args()
    run(args.output, args.cl)
