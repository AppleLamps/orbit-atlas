"""Offline predictions for the catalog's trans-Neptunian objects: a two-body screen, then
the perturbed model (orbit_atlas/ephemeris.py) for every solution near the field."""

from contextlib import closing
from datetime import timedelta
from math import dist, hypot, isfinite

from orbit_atlas.atlas import _has_table, connect, duplicates_for, flag_note
from orbit_atlas import ephemeris
from orbit_atlas.ephemeris import (is_geocentric, observatory as _observatory, observer as _observer,
                                   offset as _offset, parse_utc as _time)

# The screen admits solutions within the radius plus SCREEN_FACTOR times the two-body model's
# typical error (which individual orbits exceed by up to about 5) plus SCREEN_PAD_ARCSEC.
SCREEN_FACTOR = 10
SCREEN_PAD_ARCSEC = 2.0
# Above this many admitted solutions (a very wide radius), predictions stay two-body.
REFINE_LIMIT = 300


def _predict(row, obs):
    """Astrometric RA and Dec (degrees) of a catalog orbit row, from the perturbed model."""
    return ephemeris.position(row, obs)[:2]


def _predict_two_body(row, obs):
    return ephemeris.kepler_position(row, obs)[:2]


def _screen(row, obs):
    """Two-body (RA, Dec) and the margin (arcsec) to add to the radius for this solution."""
    ra, dec, delta, _ = ephemeris.kepler_position(row, obs)
    years = abs(obs[0] - row["epoch_jd"]) / 365.25
    drift = ephemeris.two_body_drift_au(row, years) / max(delta, 1e-6) * 206264.8
    return (ra, dec), SCREEN_FACTOR * drift + SCREEN_PAD_ARCSEC


def _usable(row):
    phase = "tp_jd" if row["ma_deg"] is None else "ma_deg"
    required = ("a_au", "e", "i_deg", "node_deg", "peri_deg", "epoch_jd", "period_days", phase)
    return (
        all(row[k] is not None and isfinite(row[k]) for k in required)
        and 0 <= row["e"] < 1
        and row["a_au"] > 0
        and row["period_days"] > 0
    )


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


def _orbit_prediction(row, first, observer, second, start, end, observed, hours, radius, predict=_predict):
    predicted = predict(row, observer)
    sep = hypot(*_offset(first, predicted))
    predicted2 = predict(row, end)
    initial = predicted if start is None else predict(row, start)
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
    positions, UTC midpoints, any ground-based MPC observatory code (X05, W84, T09, F51, ...)
    and a first-position radius in arcseconds. Observatory codes ignore case. Sky Match is
    topocentric, so it rejects 500 (the geocenter), which predict_orbit accepts, and codes
    with no fixed place on Earth (spacecraft, roving observers). Each match carries reliability with
    position_error_arcsec_estimate: use a radius at least that large, and read a
    separation smaller than that estimate as agreement, never as precision.
    Supply a second exposure at the same station to compare motion. Optional ITF
    waypoints use CSV lines UTC,station,RA,Dec[,east_arcsec_h,north_arcsec_h].
    Optional orbit (any catalog designation, or JSON heliocentric elements as an object or
    as text) is also predicted at the exposures and reported as supplied_orbit.
    TNOs only: asteroids, Centaurs and comets are not checked, so no match for them means nothing.
A missing or unmatched prediction is not evidence of discovery.
    """
    from orbit_atlas.itf_query import search_itf

    first = _position(ra_deg, dec_deg)
    t = _time(utc)
    code = observatory.strip().upper()
    if is_geocentric(code):  # raises ValueError for an unknown code or a spacecraft
        raise ValueError(f"Unsupported observatory {observatory!r}: Sky Match is topocentric and needs "
                         "the ground-based MPC code of the telescope that took the exposure, such as X05 "
                         "(Rubin), W84 (DECam), T09 (Subaru) or F51 (Pan-STARRS 1). For the geocenter, "
                         "use predict_orbit with observatory 500.")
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
                screened, margin = _screen(row, observer)
            except (ArithmeticError, OverflowError, ValueError):
                solutions_skipped += 1
                continue
            # Most solutions are nowhere near the field. Screen with the fast two-body model,
            # then compute perturbed predictions only for objects that pass.
            run = work.setdefault(row["id"], [False, []])
            run[0] |= hypot(*_offset(first, screened)) <= radius + margin
            run[1].append(row)
        duplicates = {i: duplicates_for(c, i) for i, (hit, _) in work.items() if hit}
    admitted = sum(len(rows) for hit, rows in work.values() if hit)
    refine = admitted <= REFINE_LIMIT
    predict = _predict if refine else _predict_two_body
    for hit, rows in work.values():
        if not hit:
            continue
        predicted = []
        for row in rows:
            try:
                predicted.append(_orbit_prediction(
                    row, first, observer, second, start, end, observed, hours, radius, predict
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
        "snapshot_utc": snapshot, "snapshot_date": snapshot, "observatory": code,
        "observatory_name": _observatory(code)[3], "class": "TNO",
        "observability": observability(first[0], first[1], site(t, code)),
        "model": ("Topocentric J2000 with light time. Solutions are screened with the two-body model "
                  "and predicted by integrating each orbit under the Sun and the planets"
                  if refine else
                  f"Topocentric J2000, two-body with light time: the radius admitted {admitted} solutions, "
                  f"more than the {REFINE_LIMIT} that are integrated with the planets, so expect the "
                  "two-body model's errors (minutes of arc a few years from an orbit's epoch)"),
        "scanned": len(scanned), "skipped": len(scanned)-len(work),
        "solutions_scanned": solutions_scanned, "solutions_skipped": solutions_skipped,
        "excluded_solutions": excluded,
        "total": len(matches), "catalog_status": (
            "catalog_orbit_candidates" if matches else "no_catalog_match_in_search"
        ),
        **({} if matches else {"note": (
            "No cataloged TNO orbit falls within the radius. This does not establish a discovery: "
            "the catalog is a snapshot, Sky Match covers TNOs only, and the object "
            "may be a known body outside that set. Check MPChecker or SkyBoT and the MPC before "
            "reporting it as new.")}),
        "observed_motion": _motion(observed, hours) if second else None,
        "matches": matches[:limit], "itf": tracklets, "supplied_orbit": supplied,
    }
