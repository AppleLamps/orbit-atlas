"""Positions for any orbit, and a search of the local MPC Isolated Tracklet File (ITF)
along an orbit's predicted path. Standard library only.

  python -m orbit_atlas.orbit_tools predict "2025 NQ549" --utc 2027-08-01T04:00:00Z --observatory X05
  python -m orbit_atlas.orbit_tools itf-path "2025 NQ549" --start 2020-01-01 --end 2026-12-13 --growth 1
  python -m orbit_atlas.orbit_tools itf-path '{"epoch_jd":2460862.0,"a_au":98.87,...}' --start 2025-06-01 --end 2025-08-01

An orbit is a catalog designation or name, or JSON elements: heliocentric J2000 ecliptic
epoch_jd, a_au (or q_au), e (below 1), i_deg, node_deg, peri_deg, and ma_deg (or tp_jd).
Optional keys: label, arc as [first_utc_date, last_utc_date] for the radius growth model, and
covariance (a fit_orbit result's 6x6 state covariance), which sets the position uncertainty.
Predictions integrate the orbit under the Sun and the planets, with light time, up to 100 years
from the orbit epoch, and are two-body beyond (orbit_atlas/ephemeris.py). Leads from the ITF are
never official linkages.
"""

import argparse
from bisect import bisect_right
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import re
from math import atan2, cos, degrees, dist, exp, hypot, isfinite, log, radians, sin, sqrt, tau
import sqlite3

from orbit_atlas import itf_index as itf
from orbit_atlas.atlas import _has_table, connect, duplicates_for, resolve
from orbit_atlas.ephemeris import (
    EARTH_FIRST_JD, EARTH_LAST_JD, OBLIQUITY, earth, heliocentric, is_geocentric, observatories,
    observatory as _observatory, observer, offset as _offset, parse_utc as _time, perturbed_span,
    position, trajectory, two_body_drift_au,
)
from orbit_atlas.itf_query import _cells

GAUSS = 0.01720209895
EARTH_RADIUS_ARCSEC_AU = 8.794  # horizontal parallax in arcsec at 1 au


# ---------------------------------------------------------------- orbit input

def _number(d, key):
    v = d.get(key)
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number, not {v!r}.") from None
    if not isfinite(v):
        raise ValueError(f"{key} must be a finite number.")
    return v


def _date(value):
    try:
        return datetime.fromisoformat(str(value)[:10]).date().isoformat()
    except ValueError:
        raise ValueError(f"arc dates must be YYYY-MM-DD, not {value!r}.") from None


SUN_RADIUS_AU = 0.00465
ORBIT_KEYS = {"epoch_jd", "a_au", "q_au", "e", "i_deg", "node_deg", "peri_deg", "ma_deg", "tp_jd", "label", "arc",
              "covariance"}
FRAME_KEYS = {"frame", "center", "centre", "origin", "reference_frame", "ref_frame", "coordinate_frame",
              "coordinates", "plane", "system"}
WRONG_FRAME = re.compile(r"bary|ssb|geo|topo|equat|icrf|of.?date|earth|planet", re.I)


def parse_orbit(orbit, solution="primary", near_jd=None):
    """Return a normalized heliocentric elliptical orbit from a designation, JSON text or dict.
    For a designation, solution and near_jd choose the catalog solution (see _catalog_orbit)."""
    if isinstance(orbit, str):
        text = orbit.strip()
        if not text:
            raise ValueError("Enter a designation or JSON orbital elements.")
        if text.startswith("{"):
            try:
                orbit = json.loads(text)
            except json.JSONDecodeError:
                raise ValueError("The orbit JSON could not be read.") from None
        else:
            return _catalog_orbit(text, solution, near_jd)
    if not isinstance(orbit, dict):
        raise ValueError("An orbit is a designation, JSON text or a dictionary of elements.")
    # A frame or centre label must agree with what the tool assumes: heliocentric J2000 ecliptic.
    for key in FRAME_KEYS & set(orbit):
        value = str(orbit[key])
        if WRONG_FRAME.search(value):
            raise ValueError(f"{key}={value!r}: these elements must be heliocentric J2000 ecliptic. "
                             "Convert barycentric, geocentric or equatorial elements before using them.")
    missing = [k for k in ("e", "epoch_jd", "i_deg", "node_deg", "peri_deg") if _number(orbit, k) is None]
    if _number(orbit, "a_au") is None and _number(orbit, "q_au") is None:
        missing.append("a_au or q_au")
    if _number(orbit, "ma_deg") is None and _number(orbit, "tp_jd") is None:
        missing.append("ma_deg or tp_jd")
    if missing:
        raise ValueError("Missing orbital elements: " + "; ".join(missing) + ".")
    e = _number(orbit, "e")
    a = _number(orbit, "a_au")
    q = _number(orbit, "q_au")
    if e is None or not 0 <= e < 1:
        raise ValueError("Supply an eccentricity e from 0 to below 1 (elliptical orbits only).")
    if a is not None and q is not None and abs(a * (1 - e) - q) > 1e-4 * max(q, 1e-9):
        raise ValueError(f"a_au and q_au disagree: a_au*(1-e) is {a * (1 - e):.6g} AU but q_au is "
                         f"{q:.6g} AU. Supply only one of them.")
    if a is None and q is not None:
        a = q / (1 - e)
    if a is None or a <= 0:
        raise ValueError("Supply a_au or q_au greater than zero.")
    if a * (1 + e) < SUN_RADIUS_AU:
        raise ValueError(f"These elements put the whole orbit inside the Sun (aphelion {a * (1 + e):.2g} AU; "
                         f"the Sun's radius is {SUN_RADIUS_AU} AU). Check a_au, q_au and e.")
    if a * (1 - e) < 0.001:  # closer than any catalogued sungrazer
        raise ValueError(f"These elements put perihelion at {a * (1 - e):.2g} AU, deep inside the Sun. "
                         "Check a_au, q_au and e.")
    epoch = _number(orbit, "epoch_jd")
    if not 2000000 <= epoch <= 3000000:
        raise ValueError(f"epoch_jd {epoch:g} is not a plausible Julian date. Today is near 2461000; "
                         "a modified Julian date needs 2400000.5 added.")
    out = {"a_au": a, "e": e}
    for key in ("epoch_jd", "i_deg", "node_deg", "peri_deg"):
        v = _number(orbit, key)
        if v is None:
            raise ValueError(f"Supply {key}.")
        out[key] = v
    if not 0 <= out["i_deg"] <= 180:
        raise ValueError("i_deg must be between 0 and 180.")
    out["ma_deg"] = _number(orbit, "ma_deg")
    out["tp_jd"] = _number(orbit, "tp_jd")
    if out["ma_deg"] is None and out["tp_jd"] is None:
        raise ValueError("Supply ma_deg or tp_jd.")
    if out["ma_deg"] is not None and out["tp_jd"] is not None:
        from_tp = degrees(GAUSS / a ** 1.5 * (out["epoch_jd"] - out["tp_jd"])) % 360
        gap = abs((out["ma_deg"] - from_tp + 180) % 360 - 180)
        if gap > 0.01:
            raise ValueError(f"ma_deg and tp_jd disagree: tp_jd implies a mean anomaly of {from_tp:.4f} deg "
                             f"at epoch_jd, against ma_deg {out['ma_deg']:.4f}. Supply only one of them.")
    out["period_days"] = tau / (GAUSS / a ** 1.5)
    out["label"] = str(orbit.get("label") or "supplied orbit")[:80]
    out["source"] = "supplied"
    out["quality"] = None
    ignored = sorted(set(orbit) - ORBIT_KEYS - FRAME_KEYS)
    if ignored:
        out["ignored_keys"] = ignored
    if a * (1 - e) < SUN_RADIUS_AU:
        out["orbit_note"] = (f"Perihelion ({a * (1 - e):.2g} AU) lies inside the Sun (radius {SUN_RADIUS_AU} "
                             "AU): a body on this orbit does not survive perihelion.")
    arc = orbit.get("arc")
    if arc:
        if not (isinstance(arc, (list, tuple)) and len(arc) == 2):
            raise ValueError("arc must be [first_date, last_date].")
        out["first_obs"], out["last_obs"] = sorted((_date(arc[0]), _date(arc[1])))
    else:
        out["first_obs"] = out["last_obs"] = None
    if orbit.get("covariance") is not None:
        out["covariance"] = _covariance_matrix(orbit["covariance"])
        arc_days = None
        if out["first_obs"]:
            arc_days = (datetime.fromisoformat(out["last_obs"]) - datetime.fromisoformat(out["first_obs"])).days
        # A fitted orbit's uncertainty comes from its covariance, not from catalog quality codes.
        out["quality"] = {"condition_code": None, "arc_days": arc_days, "n_obs": None, "n_oppositions": None,
                          "q_au": a * (1 - e), "sigma_a_au": None, "sigma_q_au": None, "neo": None,
                          "covariance": True}
    return out


def _covariance_matrix(value):
    """The 6 x 6 state covariance of a fitted orbit (see orbit_fit.COVARIANCE_BASIS)."""
    matrix = value.get("matrix") if isinstance(value, dict) else value
    try:
        matrix = [[float(x) for x in row] for row in matrix]
    except (TypeError, ValueError):
        matrix = None
    if (not matrix or len(matrix) != 6 or any(len(row) != 6 for row in matrix)
            or not all(isfinite(x) for row in matrix for x in row)
            or any(matrix[i][i] < 0 for i in range(6))
            or any(abs(matrix[i][j] - matrix[j][i]) > 1e-9 * (abs(matrix[i][j]) + abs(matrix[j][i]) + 1e-300)
                   for i in range(6) for j in range(i))):
        raise ValueError("covariance must be the symmetric 6 x 6 state covariance that fit_orbit returns "
                         "(heliocentric J2000 equatorial x, y, z in au and vx, vy, vz in au/day).")
    return matrix


def _catalog_orbit(label, solution="primary", near_jd=None):
    """A catalog orbit. solution is primary (JPL SBDB), mpc (the MPC extended solution) or
    auto: the MPC solution when its epoch is at least a year closer to near_jd."""
    if solution not in ("primary", "mpc", "auto"):
        raise ValueError("solution must be auto, primary or mpc.")
    with closing(connect()) as c:
        ids = resolve(c, label)
        if not ids:
            raise ValueError(f"No catalog object matches {label!r}.")
        if len(ids) > 1:
            names = [c.execute("select designation from objects where id=?", (i,)).fetchone()[0]
                     for i in ids[:6]]
            raise ValueError(f"{label!r} matches {len(ids)} objects ({', '.join(names)}). "
                             "Use a unique designation or id:number.")
        r = c.execute("""select id, designation, name, kind, class, source, solution, epoch_jd, a_au, e,
                         i_deg, node_deg, peri_deg, ma_deg, tp_jd, period_days, first_obs, last_obs,
                         condition_code, arc_days, n_obs, q_au, sigma_a_au, sigma_q_au, neo
                         from objects where id=?""", (ids[0],)).fetchone()
        m = c.execute("select * from mpc_orbits where id=?", (ids[0],)).fetchone()
        flagged = bool(c.execute("select 1 from orbit_flags where id=? and solution='mpc_alternate'",
                                 (ids[0],)).fetchone()) if _has_table(c, "orbit_flags") else False
    if r["kind"] in ("moon", "star"):
        raise ValueError("Moons and the Sun have no heliocentric orbit here.")
    if r["kind"] == "planet":
        raise ValueError(f"{r['name'] or r['designation']} is a planet. Its single-epoch elements here are "
                         "too coarse for sky positions; use JPL Horizons for planets.")
    usable_mpc = (m is not None and not flagged and m["e"] is not None and 0 <= m["e"] < 1
                  and m["a_au"] and m["epoch_jd"] is not None)
    if solution == "mpc" and not usable_mpc:
        raise ValueError(f"{r['designation']} has no usable MPC solution"
                         + (" (it is flagged in orbit_flags)." if flagged else "."))
    def clean(d):
        return d if d and d[:4].isdigit() and "?" not in d else None
    use_mpc = solution == "mpc" or (
        solution == "auto" and usable_mpc and near_jd is not None
        and (r["epoch_jd"] is None or abs(m["epoch_jd"] - near_jd) + 365.25 < abs(r["epoch_jd"] - near_jd)))
    skipped_flagged = (solution == "auto" and flagged and m is not None and near_jd is not None
                       and m["epoch_jd"] is not None and r["epoch_jd"] is not None
                       and abs(m["epoch_jd"] - near_jd) + 365.25 < abs(r["epoch_jd"] - near_jd))
    # Opposition counts and dates from a flagged MPC fit include another object's observations.
    oppositions = m["n_oppositions"] if m is not None and not flagged else None
    if use_mpc:
        out = {k: m[k] for k in ("a_au", "e", "epoch_jd", "i_deg", "node_deg", "peri_deg", "ma_deg", "tp_jd")}
        out["period_days"] = 360.0 / m["n_deg_day"] if m["n_deg_day"] else tau / (GAUSS / m["a_au"] ** 1.5)
        out["source"] = f"MPC {m['ref'] or ''}".strip()
        out["solution"] = "mpc"
        # The observing history belongs to the object: JPL's first date, and the later last date.
        lasts = [d for d in (clean(m["last_obs"]), clean(r["last_obs"])) if d]
        out["first_obs"], out["last_obs"] = clean(r["first_obs"]), max(lasts) if lasts else None
        uncertainty = m["uncertainty"]
        # JPL's sigmas describe the same object's orbit; they drive the uncertainty estimate.
        out["quality"] = {"condition_code": uncertainty, "arc_days": None, "n_obs": m["n_obs"],
                          "n_oppositions": oppositions, "q_au": m["q_au"], "sigma_a_au": r["sigma_a_au"],
                          "sigma_q_au": r["sigma_q_au"], "neo": r["neo"]}
        if solution == "auto":
            out["solution_note"] = (f"Used the MPC solution: its epoch is "
                                    f"{abs(r['epoch_jd'] - near_jd) / 365.25 - abs(m['epoch_jd'] - near_jd) / 365.25:.1f}"
                                    " years closer to this time than the JPL orbit's.")
    else:
        if r["e"] is None or not 0 <= r["e"] < 1 or not r["a_au"] or r["epoch_jd"] is None:
            raise ValueError(f"{r['designation']} has no elliptical heliocentric orbit in the catalog "
                             "(parabolic and hyperbolic orbits, e of 1 or more, are not supported).")
        out = {k: r[k] for k in ("a_au", "e", "epoch_jd", "i_deg", "node_deg", "peri_deg", "ma_deg", "tp_jd")}
        out["period_days"] = r["period_days"] or tau / (GAUSS / r["a_au"] ** 1.5)
        out["source"] = f"{r['source']} {r['solution'] or ''}".strip()
        out["solution"] = "primary"
        out["first_obs"], out["last_obs"] = clean(r["first_obs"]), clean(r["last_obs"])
        out["quality"] = {k: r[k] for k in ("condition_code", "arc_days", "n_obs", "q_au", "sigma_a_au",
                                             "sigma_q_au", "neo")}
        out["quality"]["n_oppositions"] = oppositions
    if skipped_flagged:
        out["solution_note"] = ("The MPC solution has an epoch closer to this time, but it is flagged in "
                                "orbit_flags (fitted with another object's observations), so the JPL orbit "
                                "is used.")
    out["label"] = r["name"] or r["designation"]
    out["id"], out["designation"], out["kind"] = r["id"], r["designation"], r["kind"]
    return out


def _jd_utc(t):
    return t.timestamp() / 86400 + 2440587.5


def _years_outside(orb, jds):
    """Years the requested times lie before the first or after the last observation."""
    def jd_of(d):
        try:
            return _jd_utc(datetime.fromisoformat(d).replace(tzinfo=timezone.utc))
        except ValueError:
            return None
    first = jd_of(orb["first_obs"]) if orb.get("first_obs") else None
    last = jd_of(orb["last_obs"]) if orb.get("last_obs") else None
    if last is None:
        return None
    first = last if first is None else first
    return max(max(first - jd, jd - last, 0) for jd in jds) / 365.25


def _closest_earth_approach(orb, jd_from, jd_to):
    """(distance au, TT JD) of the closest approach to Earth between two dates on the predicted
    path, by sampling and then refining. Only the part inside the Earth ephemeris (1972 to
    2099) is searched. On the perturbed path the samples are the integrator's own steps,
    which shorten near Earth."""
    lo, hi = max(min(jd_from, jd_to), EARTH_FIRST_JD), min(max(jd_from, jd_to), EARTH_LAST_JD - 4)
    if hi <= lo:
        return None
    if perturbed_span(orb, lo) and perturbed_span(orb, hi):
        path = trajectory(orb)
        path.heliocentric(lo), path.heliocentric(hi)
        samples = [t for t in path.times if lo <= t <= hi]
    else:
        step = max(0.5, (hi - lo) / 4000)
        samples = sorted(set([lo + i * step for i in range(int((hi - lo) / step) + 1)] + [hi]))
    best, when = None, None
    for jd in samples:
        d = dist(heliocentric(orb, jd), earth(jd))
        if best is None or d < best:
            best, when = d, jd
    # refine around the sampled minimum
    i = samples.index(when)
    a, b = samples[max(0, i - 1)], samples[min(len(samples) - 1, i + 1)]
    for _ in range(40):
        m1, m2 = a + (b - a) / 3, b - (b - a) / 3
        if dist(heliocentric(orb, m1), earth(m1)) < dist(heliocentric(orb, m2), earth(m2)):
            b = m2
        else:
            a = m1
    when = (a + b) / 2
    return dist(heliocentric(orb, when), earth(when)), when


def _intrinsic(orb):
    """Orbit-quality assessment from the catalog's own fields: (level, hard, soft)."""
    q = orb.get("quality")
    hard, soft = [], []
    if q is None:
        return "unknown", ["supplied orbit with no uncertainty information"], soft
    code = str(q["condition_code"]) if q.get("condition_code") is not None else None
    u = int(code) if code and code.isdigit() else None
    if code is None and q.get("sigma_q_au") is None and q.get("sigma_a_au") is None and not q.get("covariance"):
        hard.append("the catalog gives no condition code or uncertainty for this orbit")
        level = "unknown"
    else:
        level = None
    arc = q.get("arc_days")
    if u == 9:
        hard.append("condition code 9, the poorest orbit quality")
    if code in ("E", "D"):
        soft.append(f"MPC uncertainty flag {code}")
    for sig, val, name in ((q.get("sigma_q_au"), q.get("q_au"), "perihelion"),
                           (q.get("sigma_a_au"), orb["a_au"], "semimajor axis")):
        if sig is not None and val:
            ratio = sig / val
            if ratio > 0.5:
                hard.append(f"{name} uncertainty {sig:.3g} AU against a value of {val:.3g} AU")
            elif ratio > 0.05:
                soft.append(f"{name} uncertainty {100 * ratio:.0f}% of its value")
    one_night = orb.get("first_obs") and orb.get("first_obs") == orb.get("last_obs")
    if (arc is not None and arc < 2) or (arc is None and one_night):
        hard.append("observed on a single night")
    elif arc is not None and arc <= 30:
        soft.append(f"observed over only {arc:.0f} days")
    if u is not None and 6 <= u <= 8:
        soft.append(f"condition code {u}")
    if q.get("n_oppositions") == 1 and (arc is None or arc > 30):
        soft.append("observed at a single opposition")
    if level is None:
        unconstrained = [h for h in hard]
        level = "unconstrained" if unconstrained else "weak" if soft else "good"
    return level, hard, soft


def orbit_quality(row):
    """good, weak, unconstrained or unknown for a catalog row, ignoring time (used for searches)."""
    orb = {"a_au": row.get("a_au") or 0, "e": row.get("e") or 0,
           "first_obs": row.get("first_obs"), "last_obs": row.get("last_obs"),
           "quality": {k: row.get(k) for k in ("condition_code", "arc_days", "n_obs", "n_oppositions",
                                               "q_au", "sigma_a_au", "sigma_q_au", "neo")}}
    if not orb["a_au"]:
        return None
    return _intrinsic(orb)[0]


def _years_since_observed(orb, jd):
    """Years from the nearest end of the observed arc (0 inside it), or None if unknown."""
    def jd_of(d):
        try:
            return _jd_utc(datetime.fromisoformat(d).replace(tzinfo=timezone.utc))
        except (TypeError, ValueError):
            return None
    last = jd_of(orb.get("last_obs"))
    if last is None:
        return None
    first = jd_of(orb.get("first_obs")) or last
    return max(first - jd, jd - last, 0) / 365.25


# Short arcs without a sigma_a_au: a model of the actual error, fitted by
# pipeline/calibrate_short_arc.py to the catalog's own short-arc JPL orbits (arcs of 60 days or
# less) against their MPC orbits from arcs at least 180 days longer. The model gives the median
# actual error; SHORT_ARC_THREE_SIGMA turns that into 3 sigma for a one-dimensional Gaussian
# (the error runs along the orbit), keeping the 3-sigma meaning of the other estimates.
SHORT_ARC_MAX_DAYS = 60
SHORT_ARC_MIN_DAYS_OUTSIDE = 10   # the calibration starts 10 days outside the arc
SHORT_ARC_COEFFICIENTS = (1.0638, 0.9793, -0.1635, -0.7271, 0.5627, -0.5061, 0.6775, -1.1044)
SHORT_ARC_MAX_YEARS = 9.4         # past the calibrated span the error grows in proportion to time
SHORT_ARC_THREE_SIGMA = 3 / 0.6745  # the median of |z| for a standard normal is 0.6745


def short_arc_features(arc_days, days_outside, r_au, delta_au, code):
    """The terms of the short-arc model, shared with pipeline/calibrate_short_arc.py."""
    lt = log(max(days_outside, SHORT_ARC_MIN_DAYS_OUTSIDE) / 365.25)
    return [1.0, lt, lt * lt, log(max(arc_days, 2.0) / 10), log(r_au), log(delta_au), float(code),
            max(log(r_au / 6), 0.0)]


def short_arc_sigma(arc_days, days_outside, r_au, delta_au, code):
    """1-sigma sky-plane error (arcsec) of an orbit from a short arc, from the calibrated model."""
    days = max(days_outside, SHORT_ARC_MIN_DAYS_OUTSIDE)
    held = min(days, SHORT_ARC_MAX_YEARS * 365.25)
    terms = short_arc_features(arc_days, held, r_au, delta_au, code)
    median = exp(sum(c * v for c, v in zip(SHORT_ARC_COEFFICIENTS, terms))) * days / held
    return SHORT_ARC_THREE_SIGMA * median / 3


def _arc_days(orb):
    """Length of the observed arc in days, from the catalog or from first_obs and last_obs."""
    arc = (orb.get("quality") or {}).get("arc_days")
    if arc is not None:
        return arc
    try:
        first = datetime.fromisoformat(orb["first_obs"])
        last = datetime.fromisoformat(orb["last_obs"])
    except (KeyError, TypeError, ValueError):
        return None
    return (last - first).days


def uncertainty_estimate(orb, jds):
    """Rough 1-sigma sky-plane uncertainty (arcsec) at the given TT Julian dates.

    The dominant error away from the observations is drift along the orbit from the
    uncertainty in mean motion: 1.5 * (sigma_a / a) * n * (time since observed), scaled by
    r / delta to an angle on the sky. The time is floored at 0.25 years. It omits the
    mean-anomaly uncertainty, so treat it as an order of magnitude.

    Without sigma_a, an orbit from an arc of 60 days or less with a condition code uses the
    short-arc model (short_arc_sigma), calibrated on the catalog's own short-arc orbits.
    Otherwise it falls back on the condition code, which is defined by the in-orbit
    longitude runoff in arcsec per decade: code U spans 648000^((U-1)/9) to 648000^(U/9).
    The class midpoint over the time since observed stands in for 3 sigma. That fallback is
    coarser and leans high: against Horizons' 3-sigma for 398 predictions its median was 1.8
    times Horizons, within a factor of 3 for 60% and a factor of 10 for 87%.
    Returns None when neither is available (a supplied orbit)."""
    return _orbit_uncertainty(orb, jds)[0]


def _orbit_uncertainty(orb, jds):
    """(1-sigma arcsec or None, source) where source is covariance, sigma_a_au, short_arc,
    condition_code or None."""
    if orb.get("covariance") is not None:
        from orbit_atlas.orbit_fit import sky_sigma
        return max(sky_sigma(orb, jd) for jd in jds), "covariance"
    q = orb.get("quality") or {}
    sigma_a = q.get("sigma_a_au")
    code = str(q["condition_code"]) if q.get("condition_code") is not None else ""
    arc = _arc_days(orb)
    source = ("sigma_a_au" if sigma_a and orb.get("a_au") and orb.get("period_days")
              else "short_arc" if code.isdigit() and arc is not None and arc <= SHORT_ARC_MAX_DAYS
              else "condition_code" if code.isdigit() else None)
    if source is None:
        return None, None
    worst = 0.0
    for jd in jds:
        gap = _years_since_observed(orb, jd)
        if gap is None:
            return None, None
        helio = heliocentric(orb, jd)
        r = sqrt(sum(x * x for x in helio))
        delta = dist(helio, earth(jd)) if EARTH_FIRST_JD <= jd < EARTH_LAST_JD - 4 else r
        if source == "short_arc":
            worst = max(worst, short_arc_sigma(arc, gap * 365.25, r, max(delta, 1e-6), int(code)))
            continue
        if source == "sigma_a_au":
            n_deg_year = 360.0 / (orb["period_days"] / 365.25)
            drift = 1.5 * sigma_a / orb["a_au"] * n_deg_year * max(gap, 0.25) * 3600
        else:
            drift = 648000 ** ((int(code) - 0.5) / 9) * max(gap, 0.25) / 10 / 3
        worst = max(worst, drift * r / max(delta, 1e-6))
    return worst, source


MAX_ARCSEC = 648000.0  # 180 degrees: no two points on the sky are farther apart


def _size(arcsec):
    """A sky angle in the unit a person would use."""
    if arcsec >= MAX_ARCSEC:
        return "more than 180 degrees (anywhere on the sky)"
    if arcsec >= 3600:
        return f"{arcsec / 3600:.1f} degrees"
    if arcsec >= 120:
        return f"{arcsec / 60:.0f} arcminutes"
    return f"{arcsec:.2g} arcseconds" if arcsec < 10 else f"{arcsec:.0f} arcseconds"


def _perturbed_shift_au(orb, years):
    """Typical displacement (au) of the perturbed model from JPL Horizons, measured in December
    2026 for 110 objects of every class at 0.5 to 20 years from the epoch (660 positions) and
    five more out to 65 years. The median was 0.005 to 0.04 arcsec in every class; this follows
    the 75th percentile. It grows as years^2: orbits within 7 AU of the Sun feel the planets
    left out (the Moon apart from Earth, the asteroids) and the approximate inner-planet
    positions most. Comets also feel outgassing forces, which are not modelled."""
    q = orb["a_au"] * (1 - orb["e"])
    rate = 2e-8 if orb.get("kind") == "comet" else 5e-9 if q < 7 else 5e-10
    return rate * years * years


PERTURBED_FLOOR_ARCSEC = 0.01  # agreement with Horizons near the epoch, for every orbit


def model_error_estimate(orb, jds):
    """Typical error (arcsec) of the prediction model itself at the given TT Julian dates:
    the perturbed model within 100 years of the orbit epoch, the two-body model beyond.
    Individual objects can differ from this by a factor of about 5, more for comets and
    after close planetary encounters."""
    worst = 0.0
    for jd in jds:
        years = abs(jd - orb["epoch_jd"]) / 365.25
        perturbed = perturbed_span(orb, jd)
        shift = _perturbed_shift_au(orb, years) if perturbed else two_body_drift_au(orb, years)
        helio = heliocentric(orb, jd)
        delta = (dist(helio, earth(jd)) if EARTH_FIRST_JD <= jd < EARTH_LAST_JD - 4
                 else sqrt(sum(x * x for x in helio)))
        angle = shift / max(delta, 1e-6) * 206264.8
        worst = max(worst, hypot(angle, PERTURBED_FLOOR_ARCSEC) if perturbed else angle)
    return min(worst, MAX_ARCSEC)


def reliability(orb, times):
    """How far to trust positions from this orbit at the given UTC datetimes.

    level is good (estimated error under 60 arcsec), weak (up to 1 degree, or a weakly
    determined orbit), unconstrained (worse, or an Earth encounter) or unknown (no uncertainty
    information: a supplied orbit, or a catalog orbit without a condition code or sigma).
    position_error_arcsec_estimate combines the orbit-fit uncertainty with the prediction
    model's own error. warning is a sentence to pass on whenever it is present."""
    jds = [_jd_utc(t) for t in times]
    years_epoch = max(abs(jd - orb["epoch_jd"]) for jd in jds) / 365.25
    outside = _years_outside(orb, jds)
    level, hard, soft = _intrinsic(orb)

    # 1. Close Earth encounters. Earth's gravity is modelled, with the Moon's mass added to
    # Earth's, but an encounter magnifies any error in the orbit, and inside about 0.01 AU the
    # Moon's separate pull matters. Against Horizons, Apophis stayed within an arcsecond until
    # three days before its 2029 flyby and was off by degrees afterwards.
    perturbed = all(perturbed_span(orb, jd) for jd in jds)
    model_name = "perturbed model" if perturbed else "two-body model"
    near_now = min(dist(heliocentric(orb, jd), earth(jd)) for jd in jds)
    target = max(jds) if max(jds) > orb["epoch_jd"] else min(jds)
    approach = _closest_earth_approach(orb, orb["epoch_jd"], target)
    closest = None
    if near_now < 0.01:
        hard.append(f"{near_now:.4f} AU from Earth at this time, deep in an encounter where Earth's gravity "
                    "magnifies any error in the orbit and the Moon's pull is not modelled separately")
    elif near_now < 0.05:
        soft.append(f"{near_now:.3f} AU from Earth at this time; Earth's gravity magnifies any error in the orbit")
    if approach and approach[0] < 0.05 and approach[0] < near_now - 1e-6:
        closest = {"distance_au": round(approach[0], 6), "utc": _utc_iso(approach[1])}
        (hard if approach[0] < 0.01 else soft).append(
            f"the predicted path passes within {approach[0]:.4f} AU of Earth around {closest['utc'][:10]}, "
            "between the orbit epoch and this time; an encounter that close magnifies any error in the "
            "orbit, and the Moon's pull is not modelled separately")
    if orb.get("kind") == "comet" and years_epoch > 3:
        soft.append(f"a comet {years_epoch:.0f} years from its orbit epoch; outgassing forces are not modelled")

    # 2. Orbit-fit uncertainty, grown over the time since the object was last observed.
    sigma, sigma_source = _orbit_uncertainty(orb, jds)
    if sigma_source == "short_arc":
        # The calibrated short-arc estimate already accounts for condition code 9 (it was as
        # accurate for code 9 as for the other codes), so the estimate decides the level.
        for reason in [h for h in hard if h.startswith("condition code 9")]:
            hard.remove(reason)
            soft.append(reason)
        if level == "unconstrained" and not hard:
            level = "weak"  # the remaining reasons, and the estimate below, can still raise it
    three = None if sigma is None else min(3 * sigma, MAX_ARCSEC)
    gap = max((g for g in (_years_since_observed(orb, jd) for jd in jds) if g is not None), default=None)
    if three is not None and three > 60:
        since = f", {gap:.1f} years after the last observation" if gap and gap >= 1 else ""
        (hard if three > 3600 else soft).append(f"estimated 3-sigma orbit uncertainty {_size(three)}{since}")

    # 3. The model's own error, which grows with time from the orbit epoch.
    model = model_error_estimate(orb, jds)
    if model > 60:
        (hard if model > 3600 else soft).append(
            f"{model_name} error about {_size(model)} at {years_epoch:.1f} years from the orbit epoch"
            + ("" if perturbed else " (beyond 100 years the planets' pull is not modelled)"))
    # Without an orbit uncertainty the model error is only a lower bound, so no total is given.
    total = None if three is None else min(hypot(three, model), MAX_ARCSEC)
    floor = model if total is None else total
    if three is None and level != "unknown":
        soft.append("the orbit uncertainty cannot be estimated (no observation dates on record)")
    # Each part can sit under a threshold while the two together cross it.
    if total is not None and total > 3600 and max(three, model) <= 3600:
        hard.append(f"orbit uncertainty and model error together about {_size(total)}")
    elif total is not None and total > 60 and max(three, model) <= 60:
        soft.append(f"orbit uncertainty and model error together about {_size(total)}")

    if hard and (level != "unknown" or floor > 3600 or near_now < 0.05 or (closest and closest["distance_au"] < 0.01)):
        level = "unconstrained"
    elif soft and level == "good":
        level = "weak"
    if outside and level != "good":
        # Extrapolation matters for weak orbits; a well-determined orbit stays accurate beyond its arc.
        soft.append(f"{outside:.1f} years outside the observed arc")

    reasons = hard + soft
    warning = None
    if level == "unconstrained":
        warning = ("This position is essentially unconstrained (" + "; ".join(reasons) + "). It can be "
                   "wrong by degrees or more. Use it only as the centre of a wide search, never as a location.")
    elif level == "unknown":
        adds = f"about {_size(model)}" if model >= 1 else "under 1 arcsecond"
        warning = ("There is no uncertainty information for this orbit (" + "; ".join(reasons) + "), so its "
                   f"position error cannot be estimated. The {model_name} alone adds {adds}; "
                   "the error from the elements themselves is unknown and may be far larger. Confirm with "
                   "JPL Horizons.")
    elif level == "weak":
        expect = (f"Expect errors of about {_size(total)}" if total is not None and total > 60 else
                  f"The estimated error is about {_size(floor)}, but an orbit this weakly determined can be "
                  "off by much more")
        warning = (f"Treat this position as approximate ({'; '.join(reasons)}). {expect}; "
                   "confirm with JPL Horizons, which reports the uncertainty.")
    detail = dict(orb.get("quality") or {})
    detail.pop("q_au", None)
    detail.pop("neo", None)
    def rounded(x):
        return None if x is None else float(f"{x:.3g}")
    out = {"level": level, "reasons": reasons, "warning": warning,
           "position_error_arcsec_estimate": rounded(total),
           "uncertainty_3sigma_arcsec_estimate": rounded(three),
           "uncertainty_source": sigma_source,
           "model_error_arcsec_estimate": rounded(model),
           "years_from_epoch": round(years_epoch, 2),
           "years_outside_observed_arc": None if outside is None else round(outside, 2),
           "earth_distance_au": round(near_now, 6),
           **detail}
    if closest:
        out["closest_earth_approach_since_epoch"] = closest
    return out


def _utc_iso(jd_tt):
    t = datetime(2000, 1, 1, 12, tzinfo=timezone.utc) + timedelta(days=jd_tt - 2451545.0 - 69.184 / 86400)
    return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def solar_elongation(ra, dec, obs):
    """Angle (deg) between the Sun and a sky position, seen from an observer (jd, equatorial xyz)."""
    _, (ox, oy, oz) = obs
    sun = (-ox, -oy, -oz)
    obj = (cos(radians(dec)) * cos(radians(ra)), cos(radians(dec)) * sin(radians(ra)), sin(radians(dec)))
    norm = sqrt(sum(s * s for s in sun))
    cosang = sum(s * o for s, o in zip(sun, obj)) / norm
    return degrees(atan2(sqrt(max(0.0, 1 - cosang * cosang)), cosang))


def observability(ra, dec, obs):
    elong = solar_elongation(ra, dec, obs)
    out = {"solar_elongation_deg": round(elong, 2)}
    if elong < 30:
        out["note"] = (f"Only {elong:.1f} degrees from the Sun: too close to the Sun to observe from the "
                       "ground at night.")
    elif elong < 50:
        out["note"] = f"{elong:.1f} degrees from the Sun: observable only low in twilight."
    return out


def model_description(orb, jd):
    if perturbed_span(orb, jd):
        return ("Integrated from the orbit epoch under the Sun (with general relativity) and the planets "
                "Mercury to Neptune, with light time")
    return "Two-body heliocentric with light time (more than 100 years from the orbit epoch)"


def _rate(orb, t, code):
    a = position(orb, observer(t - timedelta(minutes=30), code))
    b = position(orb, observer(t + timedelta(minutes=30), code))
    east, north = _offset(a, b)
    return east, north


def predict_orbit(orbit: str | dict, utc: str, observatory: str = "500", solution: str = "auto") -> dict:
    """Predict where any orbit appears at a UTC time. orbit is a catalog designation or JSON
    elements, as an object or as text (heliocentric J2000 ecliptic: epoch_jd, a_au or q_au,
    e < 1, i_deg, node_deg, peri_deg, ma_deg or tp_jd). observatory is any MPC observatory code
    with a fixed place on Earth (X05, T09, F51, ...) or 500 for the geocenter; unknown codes and
    spacecraft raise ValueError.
    The orbit is integrated from its epoch under the Sun and the planets, with light time (two-body
    more than 100 years from the epoch).
    For a designation, solution is auto (the JPL orbit, or the MPC solution when its epoch is at
    least a year closer to utc), primary or mpc. utc takes a full UTC time or a bare date (read as
    00:00 UTC). Observatory codes ignore case. The result's reliability says how far to trust it
    and estimates the position error; pass on any warning."""
    if solution not in ("auto", "primary", "mpc"):
        raise ValueError("solution must be auto, primary or mpc.")
    code = ("500" if observatory is None else str(observatory)).strip().upper()
    geocentric = is_geocentric(code)  # raises ValueError for an unknown code or a spacecraft
    t = _when(utc)  # a bare date (2026-12-14) is read as 00:00 UTC; the result echoes the time used
    orb = parse_orbit(orbit, solution, _jd_utc(t))
    obs = observer(t, code)
    ra, dec, dist, r = position(orb, obs)
    east, north = _rate(orb, t, code)
    rel = reliability(orb, [t])
    out = {"orbit": _summary(orb), "utc": t.isoformat().replace("+00:00", "Z"),
           "observatory": code, "observatory_name": _observatory(code)[3],
           "ra_deg": ra, "dec_deg": dec, "delta_au": dist, "r_au": r,
           "motion": {"east_arcsec_h": east, "north_arcsec_h": north},
           "reliability": rel, "observability": observability(ra, dec, obs),
           "model": model_description(orb, obs[0]) + (", geocentric" if geocentric else ", topocentric")}
    if orb.get("ignored_keys"):
        out["input_note"] = (f"Ignored keys: {', '.join(orb['ignored_keys'])}. The elements read are "
                             f"{', '.join(sorted(ORBIT_KEYS))}; a frame or center key is only checked "
                             "to confirm heliocentric J2000 ecliptic.")
    if orb.get("id") is not None:
        with closing(connect()) as c:
            twins = duplicates_for(c, orb["id"])
        if twins:
            out["possible_duplicates"] = [{k: d[k] for k in ("designation", "name", "evidence", "tier",
                                                              "separation_arcsec")} for d in twins]
            names = ", ".join(dict.fromkeys(d["name"] or d["designation"] for d in twins))
            out["duplicate_note"] = (f"This record may be the same body as {names}. If it is, that record's "
                                     "orbit may be better determined: run predict_orbit on it and compare "
                                     "the reliability.")
    if rel["warning"]:
        out = {"warning": rel["warning"], **out}
    return out


def _summary(orb):
    keys = ("label", "designation", "id", "source", "solution", "solution_note", "epoch_jd", "a_au", "e",
            "i_deg", "node_deg", "peri_deg", "ma_deg", "tp_jd", "first_obs", "last_obs", "ignored_keys",
            "orbit_note")
    return {k: orb.get(k) for k in keys if orb.get(k) is not None}


def match_reliability(match, t):
    """Reliability of the solution a Sky Match row was predicted from, at time t."""
    try:
        solution = "mpc" if match.get("solution_kind") == "mpc_alternate" else "primary"
        rel = reliability(_catalog_orbit(f"id:{match['id']}", solution), [t])
    except ValueError as exc:
        return {"level": "unknown", "reasons": [str(exc)], "warning": None}
    keep = ("level", "reasons", "warning", "position_error_arcsec_estimate",
            "uncertainty_3sigma_arcsec_estimate", "uncertainty_source", "model_error_arcsec_estimate",
            "condition_code",
            "years_from_epoch", "years_outside_observed_arc", "earth_distance_au")
    return {k: rel.get(k) for k in keep}


def compare_orbit(orbit, first, t, code, radius, second=None, t2=None):
    """Sky Match helper: predicted positions of a supplied orbit at one or two exposures."""
    orb = parse_orbit(orbit)
    ra, dec, dist, r = position(orb, observer(t, code))
    sep = hypot(*_offset(first, (ra, dec)))
    out = {"orbit": _summary(orb), "ra_deg": ra, "dec_deg": dec, "delta_au": dist, "r_au": r,
           "separation_arcsec": sep, "within_first_radius": sep <= radius,
           "reliability": reliability(orb, [t] if t2 is None else [t, t2])}
    if second is None:
        east, north = _rate(orb, t, code)
        out["motion"] = {"east_arcsec_h": east, "north_arcsec_h": north}
        return out
    ra2, dec2, _, _ = position(orb, observer(t2, code))
    hours = (t2 - t).total_seconds() / 3600
    pe, pn = _offset((ra, dec), (ra2, dec2))
    oe, on = _offset(first, second)
    out.update(ra2_deg=ra2, dec2_deg=dec2, separation2_arcsec=hypot(*_offset(second, (ra2, dec2))),
               motion={"east_arcsec_h": pe / hours, "north_arcsec_h": pn / hours},
               motion_error_arcsec_h=hypot(oe - pe, on - pn) / abs(hours))
    out["within_second_radius"] = out["separation2_arcsec"] <= radius
    return out


# ---------------------------------------------------------------- ITF path search

def _when(value, end=False):
    text = str(value).strip()
    if len(text) == 10:
        text += "T23:59:59Z" if end else "T00:00:00Z"
    return _time(text)


def _unit(ra, dec):
    ra, dec = radians(ra), radians(dec)
    return cos(dec) * cos(ra), cos(dec) * sin(ra), sin(dec)


def _angle(u, v):
    d = max(-1.0, min(1.0, sum(a * b for a, b in zip(u, v))))
    c = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
    return degrees(atan2(hypot(*c), d)) * 3600


def _radius_model(orb, base, growth, cap):
    def jd_of(d):
        return datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp() / 86400 + 2440587.5
    first = jd_of(orb["first_obs"]) if orb.get("first_obs") else orb["epoch_jd"]
    last = jd_of(orb["last_obs"]) + 1 if orb.get("last_obs") else orb["epoch_jd"]
    first, last = min(first, last), max(first, last)
    def radius(jd_utc):
        outside = max(0.0, first - jd_utc, jd_utc - last)
        return min(cap, base + growth * outside)
    return radius, (first, last)


def _iso_utc(text):
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")) if text else None
    except ValueError:
        return None


def _connect_itf(path):
    # Read-only file; query_only stays off so a TEMP table can hold the path.
    c = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA trusted_schema=OFF")
    c.execute("PRAGMA temp_store=MEMORY")
    return c


CONTROL_MAX_PATHS = 24
CONTROL_MIN_STEP_DEG = 1.0
CONTROL_MAX_OFFSET_DEG = 60.0
LEAD_STATUSES = ("motion_consistent", "motion_unverified", "motion_inconsistent")


def _ecliptic_shift(deg):
    """(ra, dec) -> (ra, dec) rotated about the ecliptic pole by deg degrees of longitude."""
    c, s = cos(radians(deg)), sin(radians(deg))
    ce, se = cos(OBLIQUITY), sin(OBLIQUITY)
    def shift(ra, dec):
        x, y, z = _unit(ra, dec)
        y, z = ce * y + se * z, -se * y + ce * z  # equatorial to ecliptic
        x, y = c * x - s * y, s * x + c * y
        y, z = ce * y - se * z, se * y + ce * z  # and back
        return degrees(atan2(y, x)) % 360, degrees(atan2(z, hypot(x, y)))
    return shift


def _ecliptic_latitude(ra, dec):
    x, y, z = _unit(ra, dec)
    return degrees(atan2(-sin(OBLIQUITY) * y + cos(OBLIQUITY) * z, hypot(x, cos(OBLIQUITY) * y + sin(OBLIQUITY) * z)))


def _corridor(samples, radius):
    """(cell, t0 us, t1 us) spans of the ITF index that the path's search area crosses."""
    rows = {}
    for (ta, ra, dec, dist), (tb, rb, db, distb) in zip(samples, samples[1:]):
        ua, ub = _unit(ra, dec), _unit(rb, db)
        mid = tuple(x + y for x, y in zip(ua, ub))
        mra, mdec = degrees(atan2(mid[1], mid[0])) % 360, degrees(atan2(mid[2], hypot(mid[0], mid[1])))
        jd = ta.timestamp() / 86400 + 2440587.5
        reach = (_angle(ua, ub) / 2 + max(radius(jd), radius(jd + (tb - ta).total_seconds() / 86400))
                 + EARTH_RADIUS_ARCSEC_AU / min(dist, distb) + 60)
        lo, hi = itf.utc_us(ta), itf.utc_us(tb) + 1
        for c in _cells(mra, mdec, reach):
            rows.setdefault(c, []).append((lo, hi))
    merged = []
    for c, spans in rows.items():
        spans.sort()
        cur = list(spans[0])
        for lo, hi in spans[1:]:
            if lo <= cur[1]:
                cur[1] = max(cur[1], hi)
            else:
                merged.append((c, *cur))
                cur = [lo, hi]
        merged.append((c, *cur))
    return merged


def _fixed_station(code):
    """Whether an MPC station code has a fixed place on Earth in the MPC list."""
    found = observatories().get(code)
    return found is not None and found[0] is not None


def _scan_path(db, samples, predict, radius, include_inconsistent):
    """Tracklets within radius of a path. samples are geocentric (utc, ra, dec, delta) along it;
    predict(utc, code) gives (ra, dec, delta) from a site. Returns leads and counts."""
    db.execute("DROP TABLE IF EXISTS temp.path")
    db.execute("CREATE TEMP TABLE path(cell INTEGER, t0 INTEGER, t1 INTEGER)")
    db.executemany("INSERT INTO temp.path VALUES(?,?,?)", _corridor(samples, radius))
    found = db.execute("""SELECT o.line, o.station, o.tracklet, o.utc_us, o.ra, o.dec
        FROM obs o JOIN temp.path p ON o.cell = p.cell AND o.utc_us >= p.t0 AND o.utc_us < p.t1""").fetchall()
    sample_t = [itf.utc_us(s[0]) for s in samples]
    sample_u = [_unit(s[1], s[2]) for s in samples]
    hits = []
    for row in found:
        k = max(1, min(len(sample_t) - 1, bisect_right(sample_t, row["utc_us"])))
        ta, tb = sample_t[k - 1], sample_t[k]
        f = 0 if tb == ta else (row["utc_us"] - ta) / (tb - ta)
        approx = tuple(a + f * (b - a) for a, b in zip(sample_u[k - 1], sample_u[k]))
        when = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=row["utc_us"])
        jd = row["utc_us"] / 86_400_000_000 + 2440587.5
        limit_sep = radius(jd) + EARTH_RADIUS_ARCSEC_AU / samples[k][3]
        if _angle(approx, _unit(row["ra"], row["dec"])) > limit_sep + 60 + _angle(sample_u[k - 1], sample_u[k]) * 0.05:
            continue
        # Each tracklet is predicted from its own station. A station with no fixed place on Earth
        # (a spacecraft or roving observer) is predicted from the geocenter, and the radius
        # widened by the parallax of one Earth radius.
        fixed = _fixed_station(row["station"])
        code = row["station"] if fixed else "500"
        pra, pdec, dist = predict(when, code)
        sep = hypot(*_offset((pra, pdec), (row["ra"], row["dec"])))
        allowed = radius(jd) + (0 if fixed else EARTH_RADIUS_ARCSEC_AU / dist)
        if sep <= allowed:
            hits.append((row, sep, allowed, when, code))
    groups = {}
    for row, sep, allowed, when, code in hits:
        key = (row["station"], row["tracklet"] or f"line{row['line']}", row["utc_us"] // itf.MICRODAY)
        if key not in groups or sep < groups[key][1]:
            groups[key] = (row, sep, allowed, when, code)
    leads, inconsistent = [], 0
    for (station, tracklet, _), (row, sep, allowed, when, code) in groups.items():
        if row["tracklet"]:
            fam = db.execute("""SELECT * FROM obs WHERE station=? AND tracklet=? AND utc_us BETWEEN ? AND ?
                ORDER BY utc_us, line""", (station, row["tracklet"], row["utc_us"] - itf.MICRODAY // 2,
                                           row["utc_us"] + itf.MICRODAY // 2)).fetchall()
        else:
            fam = [db.execute("SELECT * FROM obs WHERE line=?", (row["line"],)).fetchone()]
        a = predict(when - timedelta(minutes=30), code)
        b = predict(when + timedelta(minutes=30), code)
        pe, pn = _offset(a[:2], b[:2])
        test, status = None, "motion_unverified"
        if len(fam) >= 2:
            a, b = fam[0], fam[-1]
            hours = (b["utc_us"] - a["utc_us"]) / 3.6e9
            if hours >= 1 / 6:
                oe, on = _offset((a["ra"], a["dec"]), (b["ra"], b["dec"]))
                oe, on = oe / hours, on / hours
                err = hypot(oe - pe, on - pn)
                tol = max(1.0, 0.15 * hypot(pe, pn)) + 0.7 / hours
                status = "motion_consistent" if err <= tol else "motion_inconsistent"
                test = {"observed_rate": [oe, on], "rate_error_arcsec_h": err,
                        "tolerance_arcsec_h": tol, "baseline_hours": hours}
        if status == "motion_inconsistent":
            inconsistent += 1
            if not include_inconsistent:
                continue
        leads.append({"tracklet": row["tracklet"] or None, "station": station,
                      "utc": itf.iso(row["utc_us"]),  # the observation nearest the prediction
                      "tracklet_first_utc": itf.iso(fam[0]["utc_us"]),
                      "tracklet_last_utc": itf.iso(fam[-1]["utc_us"]),
                      "separation_arcsec": sep,
                      "search_radius_arcsec": allowed, "status": status,
                      "topocentric": code == station,
                      "predicted_rate": [pe, pn], "motion_test": test,
                      "observations": len(fam),
                      "mpc80": [x["raw"].decode("ascii", "replace") for x in fam[:24]]})
    return {"scanned": len(found), "hits": len(hits), "tracklets": len(groups), "leads": leads,
            "inconsistent": inconsistent}


def _control_offsets(samples, radius, paths):
    """Ecliptic-longitude offsets (degrees) for control paths that stay clear of the real path:
    at least twice the largest search radius plus parallax and a minute of arc from it."""
    jds = [_jd_utc(s[0]) for s in samples]
    clear = (2 * max(radius(jd) for jd in jds)
             + 2 * EARTH_RADIUS_ARCSEC_AU / min(s[3] for s in samples) + 60) / 3600
    lat = max(abs(_ecliptic_latitude(s[1], s[2])) for s in samples)
    step = max(CONTROL_MIN_STEP_DEG, clear / max(cos(radians(lat)), 1e-3) * 1.05)
    offsets, skipped, nearest = [], [], None
    real = [_unit(s[1], s[2]) for s in samples]
    for k in range(1, paths // 2 + 1):
        for sign in (1, -1):
            off = sign * k * step
            if abs(off) > CONTROL_MAX_OFFSET_DEG:
                skipped.append(round(off, 4))
                continue
            shift = _ecliptic_shift(off)
            gap = min(_angle(u, _unit(*shift(s[1], s[2]))) for u, s in zip(real, samples)) / 3600
            if gap < clear:
                skipped.append(round(off, 4))
                continue
            offsets.append(off)
            nearest = gap if nearest is None else min(nearest, gap)
    return offsets, skipped, nearest, clear


def _count(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _path_summary(leads, include_inconsistent, inconsistent, control):
    """One sentence an agent can report: what was found, and whether chance explains it."""
    n = {k: sum(l["status"] == k for l in leads) for k in LEAD_STATUSES}
    if not leads:
        text = ("No leads along the path. That does not show the object was not observed: the ITF holds "
                "only tracklets not yet linked to any object, and survey coverage has gaps.")
    else:
        parts = [f"{n['motion_consistent']} motion-consistent", f"{n['motion_unverified']} motion-unverified"]
        if include_inconsistent:
            parts.append(f"{n['motion_inconsistent']} motion-inconsistent")
        text = f"{_count(len(leads), 'lead')} along the path ({', '.join(parts)})."
    if not include_inconsistent and inconsistent:
        text += f" {_count(inconsistent, 'tracklet')} in the radius had the wrong motion and were left out."
    if control is None:
        if leads:
            text += (" The chance rate was not measured; rerun with control_paths=8 before calling any lead "
                     "more than a coincidence.")
    elif not control["paths"]:
        text += " No control path could be placed, so the chance rate is unknown."
    else:
        exp = control["expected_chance_leads"]["motion_consistent"]
        if exp:
            text += f" Shifted control paths averaged {exp:.2g} motion-consistent chance leads each."
        else:
            text += (f" Shifted control paths found no motion-consistent leads (fewer than "
                     f"{control['zero_means_below']:g} per path expected by chance).")
        best = [l for l in leads if l["status"] == "motion_consistent"]
        if best:
            chance = min(l["chance_leads_as_close"] for l in best)
            text += (" Chance is an unlikely explanation for the closest motion-consistent lead."
                     if chance < 0.1 else
                     " Chance explains even the closest motion-consistent lead about as well."
                     if chance >= 0.5 else
                     " Chance cannot be ruled out for the closest motion-consistent lead.")
    nights = {}
    for l in leads:
        if l["status"] == "motion_consistent":
            nights.setdefault(l["utc"][:10], set()).add(l["tracklet"] or l["utc"])
    crowded = sorted(d for d, t in nights.items() if len(t) > 1)
    if crowded:
        text += (f" Several motion-consistent leads share a night ({', '.join(crowded)}): they are "
                 "alternatives, and at most one per night can be the object.")
    return text + (" Leads are unconfirmed until an orbit fit includes them: test one with fit_orbit "
                   "(the orbit plus the lead's tracklet)." if leads else "")


def itf_path_search(orbit: str | dict, start: str, end: str, radius_arcsec: float = 30,
                    growth_arcsec_per_day: float = 0.0, max_radius_arcsec: float = 1800,
                    limit: int = 50, include_inconsistent: bool = False,
                    control_paths: int = 0) -> dict:
    """Search the local MPC Isolated Tracklet File along an orbit's predicted path between two
    UTC dates. orbit is a catalog designation or JSON elements (see predict_orbit). The search
    radius is radius_arcsec inside the orbit's observed arc and grows by growth_arcsec_per_day
    outside it, up to max_radius_arcsec. Tracklets are tested against the predicted motion.
    start and end take a date or a full UTC time. Each lead's utc is the observation nearest
    the prediction; tracklet_first_utc and tracklet_last_utc bound the tracklet. An index_note
    in the result means the local ITF index is an older build and searches are slow until
    python -m orbit_atlas.itf_index --upgrade is run. Leads are not official identifications;
    report the ITF snapshot date.
    control_paths (an even number from 2 to 24; 0 turns it off) repeats the search along copies
    of the path rotated a few degrees in ecliptic longitude, where the object cannot be, with
    the same radius and motion cuts. chance_control then gives the leads expected by chance,
    and each lead gets chance_leads_as_close. Each control path costs about one more search."""
    orb = parse_orbit(orbit)
    t0, t1 = _when(start), _when(end, end=True)
    if t1 <= t0:
        raise ValueError("The end date must follow the start date.")
    if (t1 - t0).days > 365 * 60:
        raise ValueError("Search at most 60 years at a time.")
    base, growth, cap = float(radius_arcsec), float(growth_arcsec_per_day), float(max_radius_arcsec)
    limit, paths = int(limit), int(control_paths)
    if not (0 < base <= 7200 and 0 <= growth <= 3600 and base <= cap <= 36000 and 1 <= limit <= 500):
        raise ValueError("Use radius 0-7200 arcsec, growth 0-3600 arcsec/day, max radius 36000, limit 1-500.")
    if paths != control_paths or not (paths == 0 or (2 <= paths <= CONTROL_MAX_PATHS and paths % 2 == 0)):
        raise ValueError(f"control_paths is 0 (off) or an even number from 2 to {CONTROL_MAX_PATHS}.")
    radius, arc = _radius_model(orb, base, growth, cap)
    path = itf.location()
    if not path.is_file():
        return {"status": "not_installed", "message": "ITF not searched: local index is not installed.",
                "summary": ("Nothing was searched: the local ITF index is not installed. The user can build it "
                            "with python -m orbit_atlas.itf_index (about 4 GB of disk)."),
                "leads": []}

    # Geocentric samples. Steps shrink so each segment moves at most about 1 degree.
    samples, t = [], t0
    while True:
        ra, dec, dist, _ = position(orb, observer(t, "500"))
        samples.append((t, ra, dec, dist))
        if t >= t1:
            break
        step = 1.0
        if len(samples) > 1:
            move = _angle(_unit(*samples[-2][1:3]), _unit(ra, dec)) / 3600
            gap = (samples[-1][0] - samples[-2][0]).total_seconds() / 86400
            if move > 0:
                step = max(1 / 24, min(1.0, gap / move))
        t = min(t1, t + timedelta(days=step))
        if len(samples) > 400_000:
            raise ValueError("The orbit moves too fast for this window. Search a shorter period.")

    def predict(when, code):
        return position(orb, observer(when, code))[:3]

    try:
        with closing(itf.connect(path)) as meta_db:
            meta = itf.metadata(meta_db)
            indexed = itf.has_path_index(meta_db)
        cover = [_iso_utc(meta.get("first_utc")), _iso_utc(meta.get("last_utc"))]
        if all(cover) and (t1 < cover[0] or t0 > cover[1]):
            return {"status": "outside_coverage", "snapshot": meta, "orbit": _summary(orb),
                    "window": [t0.isoformat().replace("+00:00", "Z"), t1.isoformat().replace("+00:00", "Z")],
                    "lead_count": 0, "leads": [],
                    "message": (f"Nothing was searched: the window lies outside the ITF snapshot's observations "
                                f"({cover[0]:%Y-%m-%d} to {cover[1]:%Y-%m-%d}). Zero leads here says nothing "
                                "about the sky."),
                    "summary": (f"Nothing was searched: the ITF snapshot covers {cover[0]:%Y-%m-%d} to "
                                f"{cover[1]:%Y-%m-%d}, outside this window.")}
        with closing(_connect_itf(path)) as db:
            found = _scan_path(db, samples, predict, radius, include_inconsistent)
            control = None
            if paths:
                offsets, skipped, nearest, clear = _control_offsets(samples, radius, paths)
                per_path, chance = [], []
                for off in offsets:
                    shift = _ecliptic_shift(off)
                    moved = [(s[0], *shift(s[1], s[2]), s[3]) for s in samples]
                    def shifted(when, code, shift=shift):
                        ra, dec, dist = predict(when, code)
                        return (*shift(ra, dec), dist)
                    got = _scan_path(db, moved, shifted, radius, True)["leads"]
                    counts = {k: sum(l["status"] == k for l in got) for k in LEAD_STATUSES}
                    per_path.append({"offset_deg": round(off, 4), **counts})
                    chance += [(l["status"], l["separation_arcsec"] / l["search_radius_arcsec"]) for l in got]
                control = {"paths": len(offsets), "skipped_offsets_deg": skipped,
                           "minimum_clearance_deg": round(clear, 4),
                           "closest_to_real_path_deg": None if nearest is None else round(nearest, 4),
                           "per_path": per_path}
                if offsets:
                    control["expected_chance_leads"] = {
                        k: sum(p[k] for p in per_path) / len(offsets) for k in LEAD_STATUSES}
                    # A status no control path produced is rarer than this, at 95% confidence.
                    control["zero_means_below"] = round(3 / len(offsets), 3)
                    for lead in found["leads"]:
                        q = lead["separation_arcsec"] / lead["search_radius_arcsec"]
                        lead["chance_leads_as_close"] = sum(
                            st == lead["status"] and r <= q for st, r in chance) / len(offsets)
    except (sqlite3.Error, OSError, KeyError) as exc:
        return {"status": "unavailable", "message": f"ITF not searched: {exc}", "leads": [],
                "summary": f"Nothing was searched: the ITF index could not be read ({exc})."}
    leads = found["leads"]
    order = {k: i for i, k in enumerate(LEAD_STATUSES)}
    leads.sort(key=lambda d: (order[d["status"]], d["separation_arcsec"] / d["search_radius_arcsec"]))
    note = {} if indexed else {"index_note": "This ITF index predates the path-search index, so every "
                               "search reads the whole file. Run python -m orbit_atlas.itf_index --upgrade."}
    notes = []
    if all(cover) and (t0 < cover[0] or t1 > cover[1]):
        notes.append(f"Only part of the window is covered: the ITF snapshot's observations run "
                     f"{cover[0]:%Y-%m-%d} to {cover[1]:%Y-%m-%d}.")
    if growth == 0 and (_jd_utc(t0) < arc[0] or _jd_utc(t1) > arc[1]):
        notes.append(f"growth_arcsec_per_day is 0, so the radius stays {base:g} arcsec outside the observed "
                     "arc, where the prediction's error grows. Set a growth rate to widen it there.")
    unfixed = sorted({l["station"] for l in leads if not l["topocentric"]})
    if unfixed:
        notes.append(f"Leads from {', '.join(unfixed)} (no fixed place on Earth: a spacecraft or roving "
                     "observer) were predicted from the geocenter with the radius widened by the parallax "
                     "of one Earth radius. That does not cover a spacecraft far from Earth; check those "
                     "leads against the observer position the MPC reports with each observation.")
    if control is not None and not control["paths"]:
        notes.append("No control path stayed clear of the real path within 60 degrees of ecliptic longitude "
                     "(the search radius is too large, or the path runs too close to the ecliptic pole), so "
                     "the chance rate was not measured.")
    if notes:
        note["notes"] = notes
    out = {**note, "status": "searched", "snapshot": meta, "orbit": _summary(orb),
           "window": [t0.isoformat().replace("+00:00", "Z"), t1.isoformat().replace("+00:00", "Z")],
           "radius_model": {"radius_arcsec": base, "growth_arcsec_per_day": growth,
                            "max_radius_arcsec": cap, "arc_jd_utc": list(arc)},
           "reliability": reliability(orb, [t0, t1]),
           "rows_in_corridor": found["scanned"], "candidate_observations": found["hits"],
           "candidate_tracklets": found["tracklets"],
           "lead_count": len(leads),
           "motion_inconsistent_excluded": 0 if include_inconsistent else found["inconsistent"],
           "leads": leads[:limit],
           "message": ("Positions from the perturbed model (two-body beyond 100 years from the epoch). "
                       "motion_consistent means only that a tracklet's measured rate "
                       "matches the predicted rate; its position can still sit far from the prediction "
                       "(compare separation_arcsec with search_radius_arcsec). A lead is not an official "
                       "linkage; test it with fit_orbit, which fits the orbit to the lead's tracklet "
                       "and says whether it fits.")}
    out["summary"] = _path_summary(leads, include_inconsistent, found["inconsistent"], control)
    if control is not None:
        control["message"] = (
            "Each control path is the predicted path rotated about the ecliptic pole by offset_deg and "
            "searched with the same radius and motion cuts. The object cannot be on it, so its leads are "
            "chance coincidences with unrelated tracklets in similar sky. expected_chance_leads is the mean "
            "per control path; compare it with this search's leads of the same status. A lead's "
            "chance_leads_as_close is the mean number per control path of leads with its status at least "
            "as close relative to the search radius: near 0 means chance rarely does as well, near or above "
            "1 means a coincidence explains it as easily. A zero only means less than zero_means_below. "
            "Against 250 searches along fake orbits, the estimate ran about 25% below the chance "
            "motion_consistent leads actually found, and matched for the others. It measures chance "
            "alignments only, not another real object on a similar path.")
        out["chance_control"] = control
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("predict")
    a.add_argument("orbit"); a.add_argument("--utc", required=True); a.add_argument("--observatory", default="500")
    b = sub.add_parser("itf-path")
    b.add_argument("orbit"); b.add_argument("--start", required=True); b.add_argument("--end", required=True)
    b.add_argument("--radius", type=float, default=30); b.add_argument("--growth", type=float, default=0.0)
    b.add_argument("--max-radius", type=float, default=1800); b.add_argument("--limit", type=int, default=50)
    b.add_argument("--include-inconsistent", action="store_true")
    b.add_argument("--control-paths", type=int, default=0,
                   help="Search this many shifted copies of the path (even, 2-24) to measure chance leads.")
    x = p.parse_args()
    if x.cmd == "predict":
        out = predict_orbit(x.orbit, x.utc, x.observatory)
    else:
        out = itf_path_search(x.orbit, x.start, x.end, x.radius, x.growth, x.max_radius, x.limit,
                              x.include_inconsistent, x.control_paths)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
