"""Offline two-body predictions for the catalog's trans-Neptunian objects."""

from bisect import bisect_right
from contextlib import closing
from datetime import datetime, timedelta, timezone
from math import (
    atan2, cos, degrees, dist, hypot, isfinite, prod, radians, remainder, sin, sqrt, tau,
)
from pathlib import Path
import re
import struct

from orbit_atlas.atlas import _has_table, connect, duplicates_for, flag_note

EARTH_BIN = Path(__file__).resolve().parent.parent / "data" / "earth.bin"

# MPC east longitude (degrees), rho cos(phi'), rho sin(phi') in Earth radii.
SITES = {"X05": (289.25058, 0.864981, -0.500958),
         "W84": (289.19358, 0.865572, -0.499793)}
EARTH_RADIUS_AU = 6378.137 / 149597870.7
LIGHT_DAYS_AU = 499.004783836 / 86400
OBLIQUITY = radians(84381.448 / 3600)
LEAPS = (197207, 197301, 197401, 197501, 197601, 197701, 197801, 197901,
         198001, 198107, 198207, 198307, 198507, 198801, 199001, 199101,
         199207, 199307, 199407, 199601, 199707, 199901, 200601, 200901,
         201207, 201507, 201701)


UTC_TIME = re.compile(
    r"(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d)(?:\.(\d{1,6}))?)?(?:Z|\+00:00)?"
)


def _time(value):
    match = UTC_TIME.fullmatch(value) if isinstance(value, str) else None
    if not match:
        if isinstance(value, str) and re.search(r"[+-]\d\d:?\d\d$", value.strip()):
            raise ValueError(f"Times must be UTC: convert {value} to UTC and end it with Z, "
                             "as in 2026-06-01T03:00:00Z.")
        raise ValueError(f"Could not read {value!r} as a time. Use a UTC midpoint such as 2026-06-01T03:00:00Z.")
    # Built from the parts: datetime.fromisoformat on Python 3.10 accepts only
    # 3 or 6 fractional digits, and the pattern above allows 1 to 6.
    *parts, fraction = match.groups()
    try:
        t = datetime(*(int(p or 0) for p in parts), int((fraction or "").ljust(6, "0")),
                     tzinfo=timezone.utc)
    except ValueError:
        raise ValueError(f"{value} is not a real UTC date and time.") from None
    if not 1972 <= t.year < 2100:
        raise ValueError("Earth positions cover 1972 through 2099 UTC.")
    return t


def _earth(jd):
    """Eight-point Lagrange interpolation of ERFA epv00 samples (pipeline/build_earth.py)."""
    index = (jd - 2441305.5) / 3
    start = int(index) - 3
    with EARTH_BIN.open("rb") as f:
        f.seek(24 * start)
        block = f.read(8 * 24)
    if len(block) != 8 * 24:
        raise ValueError("Incomplete earth.bin. Restore the bundled Earth positions.")
    samples = struct.iter_unpack("<3d", block)
    x = index - start
    weights = [prod((x - j) / (i - j) for j in range(8) if j != i) for i in range(8)]
    return tuple(sum(w * p for w, p in zip(weights, axis)) for axis in zip(*samples))


def _observer(t, code):
    utc = 2440587.5 + t.timestamp() / 86400
    # TT approximates TDB to milliseconds. Assume no future leap seconds.
    tai_utc = 10 + bisect_right(LEAPS, t.year * 100 + t.month)
    jd = utc + (tai_utc + 32.184) / 86400
    lon, r, z = SITES[code]
    # Earth rotation angle with UT1 approximated by UTC, first-order pole precession.
    angle = radians(lon) + tau * (0.779057273264 + 1.0027378119113545 * (utc - 2451545))
    tilt = radians(0.5566) * (jd - 2451545) / 36525
    x, y = r * cos(angle), r * sin(angle)
    site = (x * cos(tilt) + z * sin(tilt), y, z * cos(tilt) - x * sin(tilt))
    return jd, tuple(p + s * EARTH_RADIUS_AU for p, s in zip(_earth(jd), site))


def _eccentric(mean, e):
    """Solve Kepler's equation, starting outside the flat region near e = 1."""
    mean = remainder(mean, tau)
    angle = mean + (0.85 if mean >= 0 else -0.85) * e
    for _ in range(30):
        delta = (angle - e * sin(angle) - mean) / (1 - e * cos(angle))
        angle -= delta
        if abs(delta) < 1e-13:
            return angle
    raise ArithmeticError("Kepler solver did not converge")


def _usable(row):
    phase = "tp_jd" if row["ma_deg"] is None else "ma_deg"
    required = ("a_au", "e", "i_deg", "node_deg", "peri_deg", "epoch_jd", "period_days", phase)
    return (
        all(row[k] is not None and isfinite(row[k]) for k in required)
        and 0 <= row["e"] < 1
        and row["a_au"] > 0
        and row["period_days"] > 0
    )


def _predict(row, observer):
    jd, (ox, oy, oz) = observer
    a, e = row["a_au"], row["e"]
    node, peri, inc = map(radians, (row["node_deg"], row["peri_deg"], row["i_deg"]))
    rate = tau / row["period_days"]
    if row["ma_deg"] is None:
        mean = rate * (jd - row["tp_jd"])
    else:
        mean = radians(row["ma_deg"]) + rate * (jd - row["epoch_jd"])

    # Evaluate the body at emission, keeping the topocenter at reception.
    delay = 0
    for _ in range(5):
        angle = _eccentric(mean - rate * delay, e)
        u = a * (cos(angle) - e)
        v = a * sqrt(1 - e * e) * sin(angle)
        p = u * cos(peri) - v * sin(peri)
        q = u * sin(peri) + v * cos(peri)
        x = p * cos(node) - q * cos(inc) * sin(node)
        y = p * sin(node) + q * cos(inc) * cos(node)
        z = q * sin(inc)
        dx = x - ox
        dy = y * cos(OBLIQUITY) - z * sin(OBLIQUITY) - oy
        dz = y * sin(OBLIQUITY) + z * cos(OBLIQUITY) - oz
        updated = hypot(dx, dy, dz) * LIGHT_DAYS_AU
        if abs(updated - delay) < 1e-10:
            break
        delay = updated
    return degrees(atan2(dy, dx)) % 360, degrees(atan2(dz, hypot(dx, dy)))


def _offset(first, second):
    """Great-circle displacement in arcseconds along local east and north."""
    dra = radians(second[0] - first[0])
    d1, d2 = radians(first[1]), radians(second[1])
    east = cos(d2) * sin(dra)
    north = cos(d1) * sin(d2) - sin(d1) * cos(d2) * cos(dra)
    dot = sin(d1) * sin(d2) + cos(d1) * cos(d2) * cos(dra)
    length = hypot(east, north)
    scale = degrees(atan2(length, dot)) * 3600 / length if length else 0
    return east * scale, north * scale


def _position(ra, dec):
    ra, dec = float(ra), float(dec)
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("RA must be in [0, 360) and Dec in [-90, 90] degrees.")
    return ra, dec


def _motion(offset, hours):
    return {"east_arcsec_h": offset[0] / hours, "north_arcsec_h": offset[1] / hours}


def _orbit_rows(db):
    # MPC fits flagged in orbit_flags were built from another object's observations.
    flagged = (
        " AND NOT EXISTS (SELECT 1 FROM orbit_flags f"
        " WHERE f.id = o.id AND f.solution = 'mpc_alternate')"
        if _has_table(db, "orbit_flags") else ""
    )
    return db.execute("""
        SELECT o.id, o.designation, o.name, o.source, o.solution, o.orbit_origin,
               o.arc_days, o.epoch_jd, o.a_au, o.e, o.i_deg, o.node_deg, o.peri_deg,
               o.ma_deg, o.tp_jd, o.period_days, o.last_obs, 'primary' AS solution_kind,
               (SELECT m.n_oppositions FROM mpc_orbits m WHERE m.id = o.id""" + flagged + """) AS n_oppositions
        FROM objects o WHERE o.class = 'TNO'
        UNION ALL
        SELECT o.id, o.designation, o.name, 'MPC', m.ref, 'MPC extended elements',
               NULL, m.epoch_jd, m.a_au, m.e, m.i_deg, m.node_deg, m.peri_deg,
               m.ma_deg, m.tp_jd, 360.0 / NULLIF(m.n_deg_day, 0), m.last_obs,
               'mpc_alternate', m.n_oppositions
        FROM objects o JOIN mpc_orbits m ON m.id = o.id WHERE o.class = 'TNO'""" + flagged + """
        ORDER BY id, solution_kind DESC
    """)


def _excluded_solutions(db):
    if not _has_table(db, "orbit_flags"):
        return []
    rows = [dict(r) for r in db.execute("""
        SELECT f.id, o.designation, f.solution, f.flag, f.note
        FROM orbit_flags f JOIN objects o ON o.id = f.id
        WHERE o.class = 'TNO' AND f.solution = 'mpc_alternate' ORDER BY f.id""")]
    for row in rows:
        row["note"] = flag_note(row["note"])
    return rows


def _orbit_prediction(row, first, observer, second, start, end, observed, hours, radius):
    predicted = _predict(row, observer)
    sep = hypot(*_offset(first, predicted))
    predicted2 = _predict(row, end)
    initial = predicted if start is None else _predict(row, start)
    offset = _offset(initial, predicted2)
    arc = row["arc_days"]
    item = {k: row[k] for k in (
        "id", "designation", "name", "source", "solution", "orbit_origin", "epoch_jd",
        "arc_days", "last_obs", "solution_kind", "n_oppositions",
    )}
    item.update(ra_deg=predicted[0], dec_deg=predicted[1], separation_arcsec=sep,
                motion=_motion(offset, hours), score_arcsec=sep,
                # MPC lists no arc length, but an orbit seen at two or more oppositions spans far more than 30 days.
                short_arc=(arc <= 30 if arc is not None
                           else False if (row["n_oppositions"] or 0) >= 2 else None),
                within_first_radius=sep <= radius,
                status="catalog_orbit_candidate" if sep <= radius else "outside_first_radius")
    if second is not None:
        error = dist(observed, offset)
        sep2 = hypot(*_offset(second, predicted2))
        item.update(ra2_deg=predicted2[0], dec2_deg=predicted2[1], separation2_arcsec=sep2,
                    motion_error_arcsec_h=error / abs(hours),
                    score_arcsec=hypot(sep, error), within_second_radius=sep2 <= radius)
        if sep <= radius < sep2:
            item["status"] = "first_exposure_only"
    return item


def sky_match(
    ra_deg: float, dec_deg: float, utc: str, observatory: str, radius_arcsec: float,
    ra2_deg: float | None = None, dec2_deg: float | None = None, utc2: str | None = None,
    limit: int = 30, itf_waypoints: str | None = None, orbit: str | dict | None = None,
) -> dict:
    """Check primary and MPC TNO orbits and the local ITF. Specify decimal-degree
    positions, UTC midpoints, X05 or W84 and a first-position radius in arcseconds.
    Observatory codes ignore case. Sky Match is topocentric, so it rejects 500 (the
    geocenter), which predict_orbit accepts. Each match carries reliability with
    position_error_arcsec_estimate: use a radius at least that large, and read a
    separation smaller than that estimate as agreement, never as precision.
    Supply a second exposure at the same station to compare motion. Optional ITF
    waypoints use CSV lines UTC,station,RA,Dec[,east_arcsec_h,north_arcsec_h].
    Optional orbit (any catalog designation, or JSON heliocentric elements as an object or
    as text) is also predicted at the exposures and reported as supplied_orbit.
    A missing or unmatched prediction is not evidence of discovery.
    """
    from orbit_atlas.itf_query import search_itf

    first = _position(ra_deg, dec_deg)
    t = _time(utc)
    code = observatory.strip().upper()
    if code not in SITES:
        raise ValueError(f"Unsupported observatory {observatory!r}. Sky Match is topocentric: choose Rubin (X05) or DECam (W84).")
    radius, limit = float(radius_arcsec), int(limit)
    if not 0 < radius <= 648000 or not 1 <= limit <= 100:
        raise ValueError("Use a radius in (0, 648000] arcsec and a limit from 1 to 100.")
    second = t2 = observed = None
    observer = _observer(t, code)
    if any(v is not None for v in (ra2_deg, dec2_deg, utc2)):
        if ra2_deg is None or dec2_deg is None or utc2 is None:
            raise ValueError("Supply RA, Dec and UTC together for the second exposure.")
        second = _position(ra2_deg, dec2_deg)
        t2 = _time(utc2)
        hours = (t2 - t).total_seconds() / 3600
        if hours == 0:
            raise ValueError("The two UTC midpoints must differ.")
        observed = _offset(first, second)
        start = None
        end = _observer(t2, code)
    else:
        start = _observer(t - timedelta(minutes=30), code)
        end = _observer(t + timedelta(minutes=30), code)
        hours = 1

    scanned, matches, work = set(), [], {}
    solutions_scanned = solutions_skipped = 0
    with closing(connect()) as c:
        snapshot = c.execute("select date(max(downloaded_utc)) from provenance").fetchone()[0]
        excluded = _excluded_solutions(c)
        for row in _orbit_rows(c):
            scanned.add(row["id"])
            solutions_scanned += 1
            if not _usable(row):
                solutions_skipped += 1
                continue
            try:
                position = _predict(row, observer)
            except (ArithmeticError, OverflowError, ValueError):
                solutions_skipped += 1
                continue
            # Most solutions are nowhere near the field. Group first, then compute
            # second-exposure predictions only for objects with a first-position hit.
            run = work.setdefault(row["id"], [False, []])
            run[0] |= hypot(*_offset(first, position)) <= radius
            run[1].append(row)
        duplicates = {i: duplicates_for(c, i) for i, (hit, _) in work.items() if hit}
    for hit, rows in work.values():
        if not hit:
            continue
        predicted = []
        for row in rows:
            try:
                predicted.append(_orbit_prediction(
                    row, first, observer, second, start, end, observed, hours, radius
                ))
            except (ArithmeticError, OverflowError, ValueError):
                solutions_skipped += 1
        predicted.sort(
            key=lambda o: (not o["within_first_radius"],
                           o["status"] == "first_exposure_only",
                           o["score_arcsec"], o["solution_kind"] != "primary")
        )
        if predicted and predicted[0]["within_first_radius"]:
            matches.append({**predicted[0], "orbit_predictions": predicted})
    matches.sort(key=lambda m: (m["status"] == "first_exposure_only", m["score_arcsec"],
                                m["separation_arcsec"], m["id"]))
    listed = {m["id"] for m in matches}
    for m in matches[:limit]:
        m["possible_duplicates"] = [
            {**d, "in_results": d["id"] in listed} for d in duplicates.get(m["id"], [])
        ]
    anchors = [(first, t, code)]
    if second is not None:
        anchors.append((second, t2, code))
    tracklets = search_itf(anchors, itf_waypoints, radius)
    from orbit_atlas.orbit_tools import compare_orbit, match_reliability, observability, observer as site
    for m in matches[:limit]:
        m["reliability"] = match_reliability(m, t)
    supplied = None
    if orbit:
        supplied = compare_orbit(orbit, first, t, code, radius, second, t2)
    return {
        "snapshot_utc": snapshot, "snapshot_date": snapshot, "observatory": code, "class": "TNO",
        "observability": observability(first[0], first[1], site(t, code)),
        "model": "Approximate topocentric J2000, two-body with light time",
        "scanned": len(scanned), "skipped": len(scanned)-len(work),
        "solutions_scanned": solutions_scanned, "solutions_skipped": solutions_skipped,
        "excluded_solutions": excluded,
        "total": len(matches), "catalog_status": (
            "catalog_orbit_candidates" if matches else "no_catalog_match_in_search"
        ),
        **({} if matches else {"note": (
            "No cataloged TNO orbit falls within the radius. This does not establish a discovery: "
            "the catalog is a snapshot, Sky Match covers TNOs only with two-body orbits, and the object "
            "may be a known body outside that set. Check MPChecker or SkyBoT and the MPC before "
            "reporting it as new.")}),
        "observed_motion": _motion(observed, hours) if second else None,
        "matches": matches[:limit], "itf": tracklets, "supplied_orbit": supplied,
    }
