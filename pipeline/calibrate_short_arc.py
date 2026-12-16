"""Calibrate the position uncertainty of short-arc orbits against the catalog itself.

Many objects have a JPL orbit from an arc of 60 days or less and an MPC solution whose last
observation is at least 180 days later. At dates the MPC arc covers but the JPL arc does not,
the MPC orbit stands in for the truth, so the JPL orbit's offset from it is the actual error of
a short-arc prediction. This script samples those pairs, stratified by class, arc length,
condition code, time past the arc and orbit origin, and measures that error.

  python pipeline/calibrate_short_arc.py sample --out D:/OrbitAtlasData/short-arc/samples.jsonl
  python pipeline/calibrate_short_arc.py fit --samples D:/OrbitAtlasData/short-arc/samples.jsonl

sample writes one JSON line per object and date. fit fits the 3-sigma estimate used by
orbit_atlas/orbit_tools.py (SHORT_ARC_*) and reports how the old and new estimates compare
with the actual errors. Standard library only; sample takes about 8 minutes on 10 processes. The defaults reproduce
the constants in orbit_tools.py from the 2026-12-16 snapshot.
"""

import argparse
import json
import random
import sqlite3
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from math import exp, hypot, log, sqrt
from multiprocessing import Pool
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from orbit_atlas import ephemeris as eph  # noqa: E402
from orbit_atlas import orbit_tools as ot  # noqa: E402
from orbit_atlas.fetch import DB  # noqa: E402

PAIRS = """
select o.id, o.designation, o.class, o.orbit_origin, o.condition_code, o.arc_days, o.n_obs, o.rms,
       o.first_obs, o.last_obs, o.sigma_a_au, m.last_obs as mpc_last, m.arc_years, m.n_oppositions
from objects o join mpc_orbits m on m.id = o.id
where o.arc_days <= 60 and o.last_obs glob '[12][0-9][0-9][0-9]-*' and m.last_obs glob '[12][0-9][0-9][0-9]-*'
  and julianday(m.last_obs) - julianday(o.last_obs) >= 180 and o.kind != 'comet'
"""
CLASS_GROUP = {"MBA": "MBA", "IMB": "IMB", "OMB": "OMB", "MCA": "MCA", "TJN": "TJN", "TNO": "TNO+CEN",
               "CEN": "TNO+CEN"}
DATES_AFTER = 4
MIN_DAYS = 10
FIRST_DATE = datetime(1973, 1, 1, tzinfo=timezone.utc)
LAST_DATE = datetime(2098, 12, 1, tzinfo=timezone.utc)


def _day(text):
    return datetime.fromisoformat(text[:10]).replace(tzinfo=timezone.utc)


def arc_bucket(days):
    return "<2" if days < 2 else "2-7" if days < 7 else "7-20" if days < 20 else "20-60"


def gap_bucket(days):
    years = days / 365.25
    return "<2y" if years < 2 else "2-5y" if years < 5 else "5-10y" if years < 10 else ">10y"


def stratum(row):
    gap = (_day(row["mpc_last"]) - _day(row["last_obs"])).days
    return (CLASS_GROUP.get(row["class"], "other"), arc_bucket(row["arc_days"]), row["condition_code"],
            gap_bucket(gap), "MPC" if (row["orbit_origin"] or "").startswith("MPC") else "JPL")


def pairs():
    db = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    with db:
        return [dict(r) for r in db.execute(PAIRS)]


def _measure(orb, truth, t):
    obs = eph.observer(t)
    ra, dec, delta, r = eph.position(orb, obs)
    ra2, dec2, _, _ = eph.position(truth, obs)
    actual = hypot(*eph.offset((ra, dec), (ra2, dec2)))
    jd = ot._jd_utc(t)
    sigma, source = ot._orbit_uncertainty(orb, [jd])
    code_only = dict(orb, quality=dict(orb["quality"], sigma_a_au=None))
    cc_sigma, _ = ot._orbit_uncertainty(code_only, [jd])
    return {"utc": t.isoformat()[:19] + "Z", "r_au": round(r, 5), "delta_au": round(delta, 5),
            "actual_arcsec": round(actual, 4),
            "old_3sigma_arcsec": None if sigma is None else round(min(3 * sigma, ot.MAX_ARCSEC), 3),
            "old_source": source,
            "code_3sigma_arcsec": None if cc_sigma is None else round(min(3 * cc_sigma, ot.MAX_ARCSEC), 3)}


def measure(row):
    """Offsets of the JPL short-arc orbit from the MPC long-arc orbit at dates after the JPL arc,
    and at one date before it when the MPC arc reaches back further."""
    rng = random.Random(row["id"])
    try:
        orb = ot._catalog_orbit(f"id:{row['id']}", "primary")
        truth = ot._catalog_orbit(f"id:{row['id']}", "mpc")
    except ValueError as exc:
        return [{"id": row["id"], "skipped": str(exc)}]
    first, last, mpc_last = _day(row["first_obs"]), _day(row["last_obs"]), _day(row["mpc_last"])
    gap = (mpc_last - last).days
    dates = []
    for k in range(DATES_AFTER):
        days = MIN_DAYS * (gap / MIN_DAYS) ** ((k + rng.random()) / DATES_AFTER)
        dates.append(("after", last + timedelta(days=days, hours=rng.uniform(0, 24)), days))
    years = (row["arc_years"] or "").split("-")
    if len(years) == 2 and years[0].isdigit():
        start = datetime(int(years[0]) + 1, 1, 1, tzinfo=timezone.utc)  # inside the MPC arc for sure
        if (first - start).days > MIN_DAYS:
            days = MIN_DAYS * ((first - start).days / MIN_DAYS) ** rng.random()
            dates.append(("before", first - timedelta(days=days, hours=rng.uniform(0, 24)), days))
    out = []
    for side, t, days in dates:
        if not FIRST_DATE <= t <= LAST_DATE:
            continue
        try:
            m = _measure(orb, truth, t)
        except (ValueError, ZeroDivisionError, OverflowError) as exc:
            out.append({"id": row["id"], "skipped": f"{t:%Y-%m-%d}: {exc}"})
            continue
        out.append({"id": row["id"], "designation": row["designation"], "class": row["class"],
                    "origin": row["orbit_origin"], "code": row["condition_code"], "arc_days": row["arc_days"],
                    "n_obs": row["n_obs"], "rms": row["rms"], "sigma_a_au": row["sigma_a_au"],
                    "a_au": orb["a_au"], "first_obs": row["first_obs"], "last_obs": row["last_obs"],
                    "mpc_last": row["mpc_last"], "side": side, "days_outside": round(days, 2),
                    "stratum": "|".join(row["stratum"]), "weight": row["weight"], **m})
    eph._TRAJECTORIES.clear()
    return out


def sample(args):
    rows = pairs()
    groups = defaultdict(list)
    for row in rows:
        row["stratum"] = stratum(row)
        groups[row["stratum"]].append(row)
    rng = random.Random(args.seed)
    chosen = []
    for key in sorted(groups):
        members = groups[key]
        take = members if len(members) <= args.per_stratum else rng.sample(members, args.per_stratum)
        for row in take:
            row["weight"] = len(members) / len(take)  # objects in the population per sampled object
        chosen += take
    if args.limit:
        chosen = rng.sample(chosen, args.limit)
    print(f"{len(rows):,} pairs in {len(groups)} strata; sampling {len(chosen):,} objects", flush=True)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    started, done, written = time.time(), 0, 0
    with Pool(args.processes) as pool, out.open("w", encoding="utf-8") as f:
        for result in pool.imap_unordered(measure, chosen, chunksize=4):
            for rec in result:
                f.write(json.dumps(rec) + "\n")
                written += "skipped" not in rec
            done += 1
            if done % 200 == 0:
                print(f"  {done:,}/{len(chosen):,} objects, {written:,} positions, "
                      f"{time.time() - started:.0f} s", flush=True)
    print(f"Wrote {written:,} positions for {done:,} objects to {out} in {time.time() - started:.0f} s")


# ---------------------------------------------------------------- fit

def solve(xs, ys, ws):
    """Weighted least squares by the normal equations (a handful of unknowns)."""
    n = len(xs[0])
    a = [[sum(w * x[i] * x[j] for x, w in zip(xs, ws)) for j in range(n)] for i in range(n)]
    b = [sum(w * x[i] * y for x, y, w in zip(xs, ys, ws)) for i in range(n)]
    for col in range(n):  # Gauss-Jordan with partial pivoting
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        a[col], a[pivot], b[col], b[pivot] = a[pivot], a[col], b[pivot], b[col]
        for r in range(n):
            if r != col:
                f = a[r][col] / a[col][col]
                a[r] = [u - f * v for u, v in zip(a[r], a[col])]
                b[r] -= f * b[col]
    return [b[i] / a[i][i] for i in range(n)]


def median_fit(xs, ys, ws, rounds=60):
    """Weighted median (L1) regression by iteratively reweighted least squares."""
    beta = solve(xs, ys, ws)
    for _ in range(rounds):
        res = [y - sum(c * v for c, v in zip(beta, x)) for x, y in zip(xs, ys)]
        beta = solve(xs, ys, [w / max(abs(e), 1e-3) for w, e in zip(ws, res)])
    return beta


def features(rec):
    return ot.short_arc_features(rec["arc_days"], rec["days_outside"], rec["r_au"], rec["delta_au"], int(rec["code"]))


def new_estimate(rec):
    """The 3-sigma estimate orbit_tools gives with the current SHORT_ARC_* constants."""
    sigma = ot.short_arc_sigma(rec["arc_days"], rec["days_outside"], rec["r_au"], rec["delta_au"], int(rec["code"]))
    return min(3 * sigma, ot.MAX_ARCSEC)


def weighted_quantile(values, weights, q):
    pairs_ = sorted(zip(values, weights))
    total, run = sum(weights), 0.0
    for v, w in pairs_:
        run += w
        if run >= q * total:
            return v
    return pairs_[-1][0]


def report(name, ratios, weights):
    """ratio = estimate / actual for each position."""
    if not ratios:
        return f"{name}: none"
    lr = [log(r) for r in ratios]
    med = exp(weighted_quantile(lr, weights, 0.5))
    tot = sum(weights)
    share = lambda f: sum(w for r, w in zip(ratios, weights) if f(r)) / tot
    return (f"{name}: n={len(ratios):,}, median ratio {med:.3g}, within x3 {share(lambda r: 1/3 <= r <= 3):.0%}, "
            f"within x10 {share(lambda r: 0.1 <= r <= 10):.0%}, actual below estimate {share(lambda r: r >= 1):.1%}, "
            f"below twice the estimate {share(lambda r: r >= 0.5):.1%}, "
            f"estimate over 10x actual {share(lambda r: r > 10):.0%}, under actual/3 {share(lambda r: r < 1/3):.1%}")


def fit(args):
    recs = [json.loads(line) for line in open(args.samples, encoding="utf-8")]
    recs = [r for r in recs if "skipped" not in r and r["actual_arcsec"] > 0]
    ids = sorted({r["id"] for r in recs})
    rng = random.Random(1)
    test_ids = set(rng.sample(ids, len(ids) // 2))
    train = [r for r in recs if r["id"] not in test_ids and r["side"] == "after"]
    test = [r for r in recs if r["id"] in test_ids]
    # Positions near 180 degrees are saturated: the orbit is lost, and the angle no longer grows.
    fit_set = [r for r in train if r["actual_arcsec"] < 90 * 3600]
    xs = [features(r) for r in fit_set]
    ys = [log(r["actual_arcsec"]) for r in fit_set]
    ws = [r["weight"] for r in fit_set]
    beta = median_fit(xs, ys, ws)
    resid = [y - sum(c * v for c, v in zip(beta, x)) for x, y in zip(xs, ys)]
    scatter = (weighted_quantile(resid, ws, 0.84) - weighted_quantile(resid, ws, 0.16)) / 2
    # Median actual error = 0.6745 sigma for a one-dimensional Gaussian: 3 sigma = 3 / 0.6745 x median.
    names = ["ln_scale", "ln_years", "ln_years^2", "ln_arc_over_10d", "ln_r", "ln_delta", "condition_code",
             "ln_r_over_6_beyond_6au"]
    print(f"{len(recs):,} positions of {len(ids):,} objects; fit on {len(fit_set):,} 'after' positions of "
          f"{len(ids) - len(test_ids):,} objects")
    print("median ln(actual arcsec) =", ", ".join(f"{n} {b:+.4f}" for n, b in zip(names, beta)))
    print(f"residual scatter (16-84%, ln): +-{scatter:.3f}  (x{exp(scatter):.2f})")
    # The ln(years)^2 term turns the curve over; past the turn, or past the data, hold the fitted
    # value and grow it in proportion to time.
    turn = exp(-beta[1] / (2 * beta[2])) if beta[2] < 0 else float("inf")
    span = weighted_quantile([r["days_outside"] / 365.25 for r in fit_set], ws, 0.99)
    max_years = round(min(turn, span), 1)
    ot.SHORT_ARC_COEFFICIENTS, ot.SHORT_ARC_MAX_YEARS = tuple(beta), max_years
    print(f"curve turns over at {turn:.1f} years; 99% of the fit set lies within {span:.1f} years")
    print(f"3-sigma estimate = {ot.SHORT_ARC_THREE_SIGMA:.3f} x exp(median model)")
    print("\nPaste into orbit_atlas/orbit_tools.py:")
    print(f"SHORT_ARC_COEFFICIENTS = ({', '.join(f'{b:.4f}' for b in beta)})")
    print(f"SHORT_ARC_MAX_YEARS = {max_years}")
    new = new_estimate
    json.dump({"coefficients": dict(zip(names, beta)), "max_years": max_years,
               "three_sigma_factor": ot.SHORT_ARC_THREE_SIGMA, "scatter_ln": scatter,
               "positions": len(recs), "objects": len(ids), "fit_positions": len(fit_set)},
              open(Path(args.samples).with_suffix(".fit.json"), "w"), indent=1)

    for label, subset in (("held-out, after the arc", [r for r in test if r["side"] == "after"]),
                          ("held-out, before the arc", [r for r in test if r["side"] == "before"])):
        print(f"\n== {label} (ratio = 3-sigma estimate / actual error; weighted to the population)")
        for tag, pick in (("all", lambda r: True),
                          ("condition-code orbits (no sigma_a)", lambda r: r["old_source"] == "condition_code"),
                          ("JPL orbits with sigma_a", lambda r: r["old_source"] == "sigma_a_au")):
            rows = [r for r in subset if pick(r)]
            w = [r["weight"] for r in rows]
            print(f"-- {tag}")
            old = [(r["old_3sigma_arcsec"] / r["actual_arcsec"], r["weight"]) for r in rows if r["old_3sigma_arcsec"]]
            code = [(r["code_3sigma_arcsec"] / r["actual_arcsec"], r["weight"]) for r in rows if r["code_3sigma_arcsec"]]
            print("   " + report("today's estimate", [a for a, _ in old], [b for _, b in old]))
            print("   " + report("condition-code estimate", [a for a, _ in code], [b for _, b in code]))
            print("   " + report("new estimate", [new(r) / r["actual_arcsec"] for r in rows], w))
    test_after = [r for r in test if r["side"] == "after"]
    for key, fn in (("class", lambda r: CLASS_GROUP.get(r["class"], "other")),
                    ("arc", lambda r: arc_bucket(r["arc_days"])),
                    ("code", lambda r: r["code"]),
                    ("time outside", lambda r: gap_bucket(r["days_outside"]))):
        print(f"\n== held-out after the arc, new estimate by {key}")
        for value in sorted({fn(r) for r in test_after}):
            rows = [r for r in test_after if fn(r) == value]
            print("   " + report(f"{value}", [new(r) / r["actual_arcsec"] for r in rows], [r["weight"] for r in rows]))
            print("   " + report(f"{value} (condition code)",
                                 [r["code_3sigma_arcsec"] / r["actual_arcsec"] for r in rows],
                                 [r["weight"] for r in rows]))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--out", required=True)
    s.add_argument("--per-stratum", type=int, default=25)
    s.add_argument("--processes", type=int, default=10)
    s.add_argument("--seed", type=int, default=2026)
    s.add_argument("--limit", type=int, help="measure only this many sampled objects (a quick trial)")
    f = sub.add_parser("fit")
    f.add_argument("--samples", required=True)
    args = p.parse_args()
    sample(args) if args.cmd == "sample" else fit(args)


if __name__ == "__main__":
    main()
