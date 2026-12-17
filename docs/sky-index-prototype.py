"""Prototype of a sky index for Sky Match over every small body, for timing only.

Not part of the package: it measures the design in docs/sky-match-all-bodies.md. Standard
library only; run from anywhere with the catalog downloaded (python -m orbit_atlas.fetch).

build: geocentric two-body positions of every elliptical small body, sampled each day (every
6 hours for near-Earth objects) over a short span near the catalog epoch, filed under the 2-degree
ITF sky cells each body's path crosses in each time bucket. The ids of one (bucket, cell) are
sorted, delta-encoded as varints and zlib-compressed. Elements go in a bodies table, standing in
for the yearly osculating elements a real index would store.

query: synthetic detections (a random body's topocentric two-body position from X05 at a random
time), then cell lookup, two-body screen and perturbed refine, each timed.

  python docs/sky-index-prototype.py build --out sky-index-proto.sqlite3 --bucket-days 4
  python docs/sky-index-prototype.py query --index sky-index-proto.sqlite3 --radius 60
"""
import argparse
import random
import sqlite3
import statistics
import sys
import time
import zlib
from array import array
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from math import asin, cos, degrees, floor, hypot, radians, sin
from multiprocessing import Pool
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from orbit_atlas import ephemeris as eph  # noqa: E402
from orbit_atlas.itf_index import cell  # noqa: E402

CATALOG = ROOT / "data" / "solar_system.sqlite"
START = datetime(2027, 1, 1, tzinfo=timezone.utc)
DAYS = 60
BUCKETS = (1, 2, 4, 8)          # bucket lengths (days) whose entry counts are measured
STORED = 4                      # the bucket length actually stored (build --bucket-days)
NEA_STEP = 0.25                 # days between samples for objects that come within 1.3 AU
STEP = 1.0
MARGIN_DEG = 0.5                # lookup margin: half a sample step of motion, plus parallax
COLUMNS = "id, epoch_jd, a_au, e, i_deg, node_deg, peri_deg, ma_deg, tp_jd, period_days"
NAMES = [c.strip() for c in COLUMNS.split(",")]
WHERE = ("kind in ('minor planet','dwarf planet','comet') and e >= 0 and e < 1 and a_au > 0 "
         "and epoch_jd is not null and period_days > 0 and i_deg is not null and node_deg is not null "
         "and peri_deg is not null and (ma_deg is not null or tp_jd is not null)")


def connect(path):
    db = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def orbit(row):
    return {k: row[k] for k in row.keys()}


def observers():
    """Geocentric observer (Earth center) every NEA_STEP days over the span."""
    out = []
    n = int(DAYS / NEA_STEP) + 1
    for k in range(n):
        out.append(eph.observer(START + timedelta(days=k * NEA_STEP)))
    return out


def work(chunk):
    """Index entries for one chunk of dense row numbers: (counts per bucket length, stored entries)."""
    first, rows = chunk
    obs = observers()
    per = int(round(STEP / NEA_STEP))
    counts = Counter()
    stored = defaultdict(lambda: array("I"))
    started = time.perf_counter()
    positions = 0
    for offset, row in enumerate(rows):
        dense = first + offset
        orb = dict(zip(NAMES, row))
        fast = orb["a_au"] * (1 - orb["e"]) < 1.3
        idx = range(0, len(obs)) if fast else range(0, len(obs), per)
        samples = []  # (day, cell)
        for k in idx:
            ra, dec, _, _ = eph.kepler_position(orb, obs[k])
            samples.append((k * NEA_STEP, cell(ra, dec)))
        positions += len(samples)
        for length in BUCKETS:
            seen = set()
            for day, c in samples:
                b = min(int(day // length), DAYS // length - 1)
                seen.add((b, c))
                if day % length == 0 and day > 0:  # a boundary sample belongs to both buckets
                    seen.add((int(day // length) - 1, c))
            counts[length] += len(seen)
            if length == STORED:
                for key in seen:
                    stored[key].append(dense)
    return counts, {k: v.tobytes() for k, v in stored.items()}, positions, time.perf_counter() - started


def _bucket(days):
    global STORED
    STORED = days


def varints(values):
    out, previous = bytearray(), 0
    for v in values:
        d = v - previous
        previous = v
        while d >= 0x80:
            out.append((d & 0x7F) | 0x80)
            d >>= 7
        out.append(d)
    return bytes(out)


def unvarints(data):
    out, value, shift, previous = [], 0, 0, 0
    for byte in data:
        value |= (byte & 0x7F) << shift
        if byte & 0x80:
            shift += 7
            continue
        previous += value
        out.append(previous)
        value, shift = 0, 0
    return out


def build(args):
    global STORED
    STORED = args.bucket_days
    with connect(CATALOG) as db:
        rows = [tuple(r) for r in db.execute(f"select {COLUMNS} from objects where {WHERE} order by id")]
    n = len(rows)
    size = 4000
    chunks = [(i, rows[i:i + size]) for i in range(0, n, size)]
    print(f"{n:,} bodies, {DAYS} days from {START:%Y-%m-%d}, {len(chunks)} chunks", flush=True)
    counts, merged = Counter(), defaultdict(list)
    started, cpu, positions = time.time(), 0.0, 0
    with Pool(args.processes, initializer=_bucket, initargs=(STORED,)) as pool:
        for k, (c, stored, p, seconds) in enumerate(pool.imap_unordered(work, chunks)):
            counts.update(c)
            cpu += seconds
            positions += p
            for key, blob in stored.items():
                merged[key].append(blob)
            if (k + 1) % 50 == 0:
                print(f"  {k + 1}/{len(chunks)} chunks, {time.time() - started:.0f} s", flush=True)
    wall = time.time() - started
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    db = sqlite3.connect(out)
    db.execute("create table cells(bucket integer, cell integer, n integer, ids blob, primary key(bucket, cell)) without rowid")
    db.execute(f"create table bodies(dense integer primary key, {COLUMNS.replace(', ', ' real, ')} real)")
    db.executemany(f"insert into bodies values ({','.join('?' * 11)})", [(i, *tuple(r)) for i, r in enumerate(rows)])
    raw = packed = 0
    for (b, c), blobs in sorted(merged.items()):
        ids = array("I")
        for blob in blobs:
            ids.frombytes(blob)
        ids = sorted(ids)
        data = zlib.compress(varints(ids), 6)
        raw += 4 * len(ids)
        packed += len(data)
        db.execute("insert into cells values (?,?,?,?)", (b, c, len(ids), data))
    db.execute("create table meta(key text primary key, value text)")
    db.executemany("insert into meta values (?,?)", [("start", START.isoformat()), ("days", str(DAYS)),
                                                     ("bucket_days", str(STORED))])
    db.commit()
    db.execute("vacuum")
    db.close()
    print(f"build: {wall:.0f} s wall on {args.processes} processes, {cpu:.0f} s CPU, {positions:,} positions "
          f"({cpu / positions * 1e6:.1f} us each including filing)")
    for length in BUCKETS:
        print(f"  bucket {length} d: {counts[length]:,} entries over {DAYS} d, "
              f"{counts[length] / n / (DAYS / length):.2f} cells per body per bucket, "
              f"{counts[length] * 365 / DAYS / 1e6:.0f} M entries per year")
    print(f"stored bucket {STORED} d: {raw / 1e6:.0f} MB as 32-bit ids, {packed / 1e6:.1f} MB packed "
          f"({packed / max(1, counts[STORED]):.2f} bytes per entry); file {out.stat().st_size / 1e6:.0f} MB")


def cone_cells(ra, dec, radius_deg):
    """2-degree cells that can hold a point within radius_deg (same bounds as itf_query._cells)."""
    low = max(0, int((dec + 90 - radius_deg) // 2))
    high = min(89, int((dec + 90 + radius_deg) // 2))
    if abs(dec) + radius_deg >= 90:
        ra_bins = range(180)
    else:
        width = degrees(asin(min(1, sin(radians(radius_deg)) / cos(radians(dec)))))
        ra_bins = range(floor((ra - width) / 2), floor((ra + width) / 2) + 1)
    return sorted({i * 180 + j % 180 for i in range(low, high + 1) for j in ra_bins})


def query(args):
    idx = connect(args.index)
    n = idx.execute("select count(*) from bodies").fetchone()[0]
    bucket_days = int(idx.execute("select value from meta where key='bucket_days'").fetchone()[0])
    rng = random.Random(5)
    radius = args.radius
    screen_pad = 120.0  # arcsec: yearly osculating elements stay within about 41" for six months
    stats = defaultdict(list)
    found = 0
    for q in range(args.queries):
        dense = rng.randrange(n)
        truth = orbit(idx.execute("select * from bodies where dense=?", (dense,)).fetchone())
        truth.pop("dense")
        t = START + timedelta(days=rng.uniform(0, DAYS - 0.01))
        obs = eph.observer(t, "X05")
        ra, dec, _, _ = eph.kepler_position(truth, obs)

        t0 = time.perf_counter()
        bucket = min(int((t - START).total_seconds() / 86400 // bucket_days), DAYS // bucket_days - 1)
        cells = cone_cells(ra, dec, radius / 3600 + MARGIN_DEG)
        marks = ",".join("?" * len(cells))
        candidates = set()
        for (blob,) in idx.execute(f"select ids from cells where bucket=? and cell in ({marks})", (bucket, *cells)):
            candidates.update(unvarints(zlib.decompress(blob)))
        t1 = time.perf_counter()
        rows = []
        cand = sorted(candidates)
        for i in range(0, len(cand), 900):
            part = cand[i:i + 900]
            rows += idx.execute(f"select * from bodies where dense in ({','.join('?' * len(part))})", part).fetchall()
        t2 = time.perf_counter()
        screened = []
        for row in rows:
            orb = orbit(row)
            dense_id = orb.pop("dense")
            p = eph.kepler_position(orb, obs)
            if hypot(*eph.offset((ra, dec), p[:2])) <= radius + screen_pad:
                screened.append((dense_id, orb))
        t3 = time.perf_counter()
        matches = []
        for dense_id, orb in screened:
            p = eph.position(orb, obs)
            if hypot(*eph.offset((ra, dec), p[:2])) <= radius:
                matches.append(dense_id)
        t4 = time.perf_counter()
        eph._TRAJECTORIES.clear()
        found += dense in matches or dense in [d for d, _ in screened]
        for key, value in (("cells", len(cells)), ("candidates", len(candidates)), ("screened", len(screened)),
                           ("matches", len(matches)), ("lookup_s", t1 - t0), ("load_s", t2 - t1),
                           ("screen_s", t3 - t2), ("refine_s", t4 - t3), ("total_s", t4 - t0)):
            stats[key].append(value)
    print(f"{args.queries} queries, radius {radius}\", lookup margin {MARGIN_DEG} deg, screen pad {screen_pad}\"; "
          f"the true body passed the screen in {found}/{args.queries}")
    for key, values in stats.items():
        values.sort()
        pct = lambda f: values[min(len(values) - 1, int(f * len(values)))]
        print(f"  {key:12s} median {statistics.median(values):10.4g}  90% {pct(0.9):10.4g}  max {values[-1]:10.4g}")


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--out", required=True)
    b.add_argument("--processes", type=int, default=10)
    b.add_argument("--bucket-days", type=int, default=4, choices=BUCKETS)
    q = sub.add_parser("query")
    q.add_argument("--index", required=True)
    q.add_argument("--queries", type=int, default=200)
    q.add_argument("--radius", type=float, default=60.0)
    args = p.parse_args()
    build(args) if args.cmd == "build" else query(args)


if __name__ == "__main__":
    main()
