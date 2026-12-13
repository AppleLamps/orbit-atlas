"""Prepare typed source tables for catalog assembly."""

from pathlib import Path
import duckdb as db, orjson, sys
import pyarrow as pa, pyarrow.parquet as pq
from download import fields


def prepare_mpc(folder):
    m = folder / "m.parquet"
    if not m.exists():
        db.sql("set threads=3; set memory_limit='4GB'")
        db.sql(
            """copy (select "Number" as num, Name,Principal_desig as pd,Other_desigs as alt, Epoch,M, Peri,Node,i,e,a,Ref,Num_obs,Last_obs,Orbit_type,Num_opps,Perihelion_dist,Aphelion_dist,H,Arc_years,U,rms,n,Tp from read_json('mpc.gz',format='array',compression='gzip',sample_size=-1)) to 'm.parquet' """.replace(
                "'mpc.gz'", "'" + str(folder / "mpc.gz").replace("'", "''") + "'"
            ).replace("'m.parquet'", "'" + str(m).replace("'", "''") + "'")
        )


def prepare_jpl(folder):
    for p in sorted(folder.glob("page-*.json")):
        dest = p.with_suffix(".parquet")
        if dest.exists() and dest.stat().st_mtime >= p.stat().st_mtime:
            continue
        x = orjson.loads(p.read_bytes())
        if x["fields"] != fields.split(",") or x["signature"]["version"] != "1.0":
            raise ValueError("Check JPL fields/version")
        if int(x["count"]) != int(
            orjson.loads((folder / "count.json").read_bytes())["count"]
        ):
            raise ValueError("SBDB changed mid-build. Restart in a new folder.")
        data = {}
        for k, col in zip(x["fields"], zip(*x["data"], strict=True), strict=True):
            if k in ("spkid", "n_obs_used"):
                data[k] = pa.array(col).cast(pa.int64())
            elif (
                k
                in "epoch a e q ad i om w ma tp per H diameter albedo data_arc sigma_a sigma_e sigma_i sigma_q moid rms".split()
            ):
                data[k] = pa.array(col).cast(pa.float64())
            else:
                data[k] = pa.array(
                    [None if t is None else str(t).strip() for t in col], pa.string()
                )
        pq.write_table(pa.table(data), dest.with_suffix(".partial"))
        dest.with_suffix(".partial").replace(dest)
        print(dest, flush=True)
        del x, data


if __name__ == "__main__":
    prepare_jpl(Path(sys.argv[1]))
