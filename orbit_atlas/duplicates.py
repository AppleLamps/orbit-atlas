"""Flag catalog records that may describe the same body. Build step; needs NumPy.

JPL SBDB is the master list, so an object that JPL has not yet linked to an
older designation appears as two records. This module looks for such pairs
and records them without merging or deleting anything.

  python -m orbit_atlas.duplicates                 add or refresh the tables in data/solar_system.sqlite
  python -m orbit_atlas.duplicates --list          print the stored pairs
  python -m orbit_atlas.duplicates --list --tier A print only the closest position matches

Tables written:
  possible_duplicates  one row per direction of each candidate pair
  orbit_flags          orbit solutions that Sky Match should not use
"""

import argparse
import json
import sqlite3
import time
from pathlib import Path

try:
    import numpy as np
except ImportError:  # only the position scan needs NumPy
    np = None

DATA = Path(__file__).resolve().parent.parent / "data"
K = 0.01720209895  # Gaussian gravitational constant, radians per day at 1 AU
SHORT_ARC_DAYS = 30
MAX_SEP_ARCSEC = 60.0
TIER_A_ARCSEC = 10.0
MAX_DH = 1.0
# Element tolerances for a candidate pair (log a, e, degrees).
TOL_LOG_A, TOL_E, TOL_I, TOL_NODE, TOL_LAMBDA = 0.05, 0.05, 0.5, 5.0, 10.0
LOW_INCLINATION = 3.5  # below this the node is poorly determined

# Links confirmed by hand where the source files disagree. Each entry is
# (designation, other designation, note).
CURATED = [
    ("2025 MW109", "139P",
     "MPC identifier service lists 2025 MW109 as a secondary designation of "
     "139P/Vaisala-Oterma (checked 2026-12-13). JPL keeps a separate asteroid record."),
]

SCHEMA = [
    "drop table if exists possible_duplicates",
    "drop table if exists orbit_flags",
    """create table possible_duplicates(
        id integer, other_id integer, evidence text, tier text,
        separation_arcsec real, epoch_jd real, dh_mag real, note text,
        primary key(id, other_id, evidence)) without rowid""",
    """create table orbit_flags(
        id integer, solution text, flag text, note text,
        primary key(id, solution, flag)) without rowid""",
]


def _jd(date):
    """Julian date at 0h UTC for YYYY-MM-DD. Unknown month or day becomes mid-period."""
    if not date:
        return float("nan")
    parts = date[:10].split("-")
    if len(parts) == 3 and parts[1] == "??":
        parts[1:] = ["07", "02"]  # unknown month: the middle of the year
    elif len(parts) == 3 and parts[2] == "??":
        parts[2] = "15"
    try:
        y, m, d = (int(x) for x in parts)
    except ValueError:
        return float("nan")
    if m <= 2:
        y, m = y - 1, m + 12
    a = y // 100
    return int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + 2 - a + a // 4 - 1524.5


def _load(c):
    rows = c.execute("""
        select o.id, o.designation, o.kind, o.epoch_jd, o.a_au, o.e, o.i_deg, o.node_deg,
               o.peri_deg, o.ma_deg, o.arc_days, o.first_obs, o.last_obs, o.h_mag,
               m.n_oppositions
        from objects o left join mpc_orbits m using(id)
        where o.kind in ('minor planet', 'dwarf planet', 'comet')
          and o.e < 0.99 and o.a_au > 0 and o.epoch_jd is not null and o.ma_deg is not null
          and o.i_deg is not null and o.node_deg is not null and o.peri_deg is not null
    """).fetchall()
    cols = list(zip(*rows))

    def num(k):
        return np.array([np.nan if v is None else v for v in cols[k]], float)

    A = {"id": np.array(cols[0], np.int64), "des": list(cols[1]), "kind": list(cols[2])}
    for k, name in enumerate("ep a e inc node peri M arc".split(), 3):
        A[name] = num(k)
    A["first"] = np.array([_jd(v) for v in cols[11]])
    A["last"] = np.array([_jd(v) for v in cols[12]])
    A["H"], A["nopp"] = num(13), num(14)
    A["t"] = np.where(np.isnan(A["first"]), A["last"], (A["first"] + A["last"]) / 2)
    A["la"] = np.log(A["a"])
    A["n"] = np.degrees(K / A["a"] ** 1.5)
    A["lam0"] = A["node"] + A["peri"] + A["M"]
    A["short"] = (
        ((A["arc"] <= SHORT_ARC_DAYS) | np.isnan(A["arc"]))
        & ~(A["nopp"] > 1) & ~np.isnan(A["t"])
    )
    return A


def _positions(A, idx, t):
    """Heliocentric ecliptic positions (AU) from two-body elements at times t (JD)."""
    a, e = A["a"][idx], A["e"][idx]
    mean = np.remainder(np.radians(A["M"][idx]) + K / a ** 1.5 * (t - A["ep"][idx]) + np.pi,
                        2 * np.pi) - np.pi
    E = mean + 0.85 * e * np.sign(mean)
    for _ in range(25):
        E = E - (E - e * np.sin(E) - mean) / (1 - e * np.cos(E))
    x, y = a * (np.cos(E) - e), a * np.sqrt(1 - e * e) * np.sin(E)
    w, O, I = (np.radians(A[k][idx]) for k in ("peri", "node", "inc"))
    cw, sw, cO, sO, cI, sI = np.cos(w), np.sin(w), np.cos(O), np.sin(O), np.cos(I), np.sin(I)
    return np.stack([(cw * cO - sw * sO * cI) * x + (-sw * cO - cw * sO * cI) * y,
                     (cw * sO + sw * cO * cI) * x + (-sw * sO + cw * cO * cI) * y,
                     sw * sI * x + cw * sI * y], -1)


def _angle(d):
    return np.abs(np.remainder(d + 180, 360) - 180)


def _cells(A, idx, widths):
    if not len(idx):
        return {}  # a pass with no orbits, e.g. none at low inclination
    keys = np.stack([np.floor(A[k][idx] / w).astype(np.int64) for k, w in widths], 1)
    order = np.lexsort(keys.T[::-1])
    keys, idx = keys[order], idx[order]
    starts = np.r_[0, np.nonzero(np.any(keys[1:] != keys[:-1], axis=1))[0] + 1]
    ends = np.r_[starts[1:], len(idx)]
    return {tuple(keys[s]): idx[s:e] for s, e in zip(starts, ends)}


def _scan(A, candidates, shorts, widths, use_node):
    """Yield (short index, other index, separation arcsec) for close pairs."""
    cells = _cells(A, candidates, widths)
    node_bins = int(round(360 / widths[2][1])) if use_node else None
    offsets = np.array(np.meshgrid(*[(-1, 0, 1)] * len(widths))).reshape(len(widths), -1).T
    for key, group in _cells(A, shorts, widths).items():
        near = []
        for off in offsets:
            k = [a + b for a, b in zip(key, off)]
            if use_node:
                k[2] %= node_bins
            if tuple(k) in cells:
                near.append(cells[tuple(k)])
        if not near:
            continue
        cand = np.unique(np.concatenate(near))
        step = max(1, 2_000_000 // len(cand))
        for i in range(0, len(group), step):
            s_idx = group[i:i + step]
            S, C = s_idx[:, None], cand[None, :]
            m = ((np.abs(A["la"][S] - A["la"][C]) < TOL_LOG_A)
                 & (np.abs(A["e"][S] - A["e"][C]) < TOL_E)
                 & (np.abs(A["inc"][S] - A["inc"][C]) < TOL_I) & (S != C))
            if use_node:
                m &= _angle(A["node"][S] - A["node"][C]) < TOL_NODE
            si, ci = np.nonzero(m)
            if not len(si):
                continue
            s, o = s_idx[si], cand[ci]
            t = A["t"][s]
            lam_s = A["lam0"][s] + A["n"][s] * (t - A["ep"][s])
            lam_o = A["lam0"][o] + A["n"][o] * (t - A["ep"][o])
            keep = _angle(lam_s - lam_o) < TOL_LAMBDA
            s, o, t = s[keep], o[keep], t[keep]
            if not len(s):
                continue
            ps, po = _positions(A, s, t), _positions(A, o, t)
            rs, ro = np.linalg.norm(ps, axis=1), np.linalg.norm(po, axis=1)
            cos = np.clip((ps * po).sum(1) / rs / ro, -1, 1)
            sep = np.degrees(np.arccos(cos)) * 3600
            ok = (sep < MAX_SEP_ARCSEC) & (np.abs(rs - ro) / rs < 0.01)
            yield from zip(s[ok], o[ok], sep[ok])


def find_position_pairs(A, log=print):
    found = {}
    everything = np.arange(len(A["a"]))
    shorts = np.nonzero(A["short"])[0]
    passes = [
        ("all inclinations", everything, shorts,
         [("la", TOL_LOG_A), ("inc", TOL_I), ("node", TOL_NODE)], True),
        ("low inclination", np.nonzero(A["inc"] < LOW_INCLINATION + TOL_I)[0],
         shorts[A["inc"][shorts] < LOW_INCLINATION], [("la", TOL_LOG_A), ("inc", TOL_I)], False),
    ]
    for label, cand, short, widths, use_node in passes:
        t0 = time.time()
        for s, o, sep in _scan(A, cand, short, widths, use_node):
            key = (min(s, o), max(s, o))
            if key not in found or sep < found[key][0]:
                found[key] = (float(sep), int(s))
        log(f"duplicate scan, {label}: {len(found)} pairs so far, {time.time() - t0:.0f} s")
    return found


def _fragments(a, b):
    """Fragments of one comet (73P-B, 73P-C) are separate bodies by design."""
    return "-" in a + b and a.split("-")[0] == b.split("-")[0]


def _years(text):
    if not text:
        return None
    try:
        first, last = text.split("-")
        return int(first), int(last)
    except ValueError:
        return None


def _mpc_link_rows(c):
    """Pairs the MPC extended file linked, and MPC fits built from both objects."""
    pairs, flags = [], []
    for alias, retained, excluded in c.execute(
        "select alias, retained_id, excluded_id from conflicts"
    ).fetchall():
        info = {}
        for i in (retained, excluded):
            info[i] = c.execute("""select o.designation, o.n_obs, o.first_obs, o.last_obs,
                       m.n_obs, m.arc_years, m.last_obs
                       from objects o left join mpc_orbits m using(id) where o.id=?""",
                                (i,)).fetchone()
        r, x = info[retained], info[excluded]
        note = (f"The MPC extended file listed {r[0]} as a secondary designation of {x[0]}. "
                "JPL and this catalog keep both records.")
        pairs.append((retained, excluded, "mpc_extended_link", "MPC", None, None, None, note))
        # Flag the excluded object's MPC fit when its span covers the retained object's
        # observing years but JPL's own arc for it does not, and MPC used more observations.
        span = _years(x[5]) or ((int(x[6][:4]),) * 2 if x[6] else None)
        own = (int(x[2][:4]) if x[2] and x[2][:4].isdigit() else None,
               int(x[3][:4]) if x[3] else None)
        other = {int(d[:4]) for d in (r[2], r[3]) if d and d[:4].isdigit()}
        if span and other and x[4] and x[1] is not None and x[4] > x[1] and all(
            span[0] <= y <= span[1] and not (own[0] and own[0] <= y <= (own[1] or own[0]))
            for y in other
        ):
            flags.append((excluded, "mpc_alternate", "fit_includes_other_object",
                          f"The MPC extended-file orbit for {x[0]} uses {x[4]} observations "
                          f"spanning {x[5] or x[6]}, which include the observations of {r[0]}. "
                          f"JPL fits {x[0]} with {x[1]}. Do not use this MPC solution. Sky Match skips it, and predictions use the JPL orbit."))
    return pairs, flags


def build_rows(c, log=print):
    if np is None:
        raise SystemExit("The duplicate scan needs NumPy: python -m pip install numpy")
    A = _load(c)
    log(f"duplicate scan: {len(A['a'])} orbits, {int(A['short'].sum())} short arcs")
    found = find_position_pairs(A, log)
    rows = []
    for (x, y), (sep, s) in found.items():
        if _fragments(A["des"][x], A["des"][y]):
            continue
        dh = A["H"][x] - A["H"][y]
        if np.isfinite(dh) and abs(dh) > MAX_DH:
            continue
        o = y if s == x else x
        inside = A["first"][o] <= A["t"][s] <= A["last"][o]
        note = (f"{A['des'][s]} (arc {'unknown' if np.isnan(A['arc'][s]) else int(A['arc'][s])} d) "
                f"lies {sep:.1f} arcsec from the {A['des'][o]} orbit at its observation midpoint. "
                + ("Its dates fall inside the other object's observed span."
                   if inside else "No overlap with the other object's JPL observing span."))
        tier = "A" if sep < TIER_A_ARCSEC else "B"
        dh = None if not np.isfinite(dh) else round(float(dh), 2)
        rows.append((int(A["id"][x]), int(A["id"][y]), "position", tier, round(sep, 2),
                     float(A["t"][s]), dh, note))
    pairs, flags = _mpc_link_rows(c)
    rows += pairs
    for des, other, note in CURATED:
        ids = [c.execute("select id from aliases where alias=?", (d,)).fetchall()
               for d in (des, other)]
        if all(len(i) == 1 for i in ids):
            rows.append((ids[0][0][0], ids[1][0][0], "curated", "MPC", None, None, None, note))
        else:
            log("curated link skipped, designation not unique:", des, other)
    # dh_mag is the row object's H minus the other's, so it changes sign in the reverse row.
    both = rows + [(b, a, ev, tier, sep, t, None if dh is None else -dh, note)
                   for a, b, ev, tier, sep, t, dh, note in rows]
    return both, flags


def apply(c, log=print):
    """Write possible_duplicates and orbit_flags into an open read-write connection."""
    rows, flags = build_rows(c, log)
    c.execute("savepoint duplicates")
    try:
        for statement in SCHEMA:
            c.execute(statement)
        c.executemany("insert or replace into possible_duplicates values(?,?,?,?,?,?,?,?)", rows)
        c.executemany("insert or replace into orbit_flags values(?,?,?,?)", flags)
        c.execute("create index if not exists duplicates_by_other on possible_duplicates(other_id)")
        c.execute("release duplicates")
    except BaseException:
        c.execute("rollback to duplicates")
        c.execute("release duplicates")
        raise
    c.commit()
    counts = summary(c)
    log("possible duplicates:", counts)
    return counts


def summary(c):
    pairs = c.execute(
        "select count(distinct min(id,other_id)||':'||max(id,other_id)) from possible_duplicates"
    ).fetchone()[0]
    by = dict(c.execute("""select evidence||case when evidence='position' then ' '||tier else '' end,
                           count(*)/2 from possible_duplicates group by 1"""))
    flags = c.execute("select count(*) from orbit_flags").fetchone()[0]
    return {"possible_duplicate_pairs": pairs, "possible_duplicates_by_evidence": by,
            "orbit_flags": flags}


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=str(DATA / "solar_system.sqlite"))
    parser.add_argument("--list", action="store_true", help="print stored pairs and exit")
    parser.add_argument("--tier", help="with --list, only this tier (A, B or MPC)")
    a = parser.parse_args()
    db = Path(a.db)
    if a.list:
        c = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
        q = """select p.tier, p.evidence, p.separation_arcsec, x.designation, y.designation, p.note
               from possible_duplicates p join objects x on x.id=p.id join objects y on y.id=p.other_id
               where p.id < p.other_id""" + (" and p.tier=?" if a.tier else "") + \
            " order by p.tier, p.separation_arcsec"
        for row in c.execute(q, (a.tier.upper(),) if a.tier else ()):
            print(" | ".join("" if v is None else str(v) for v in row))
        c.close()
        return
    c = sqlite3.connect(db)
    counts = apply(c)
    c.close()
    path = db.with_name("counts.json")
    if path.exists():
        data = json.loads(path.read_text())
        data.update(counts)
        path.write_text(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
