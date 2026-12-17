"""Orbit Atlas MCP server: read-only catalog tools over stdio.

Install the one dependency with  python -m pip install "mcp>=1.12,<2"
Start it with  python -m orbit_atlas.ai_server  from the repository root,
or point an MCP client at this file's absolute path.

The server instructions and tool descriptions below are written for AI agents that see
only this server, not the repository: keep them self-contained.
"""

import sys
from pathlib import Path

if __package__ in (None, ""):
    # Started by file path, as MCP client configs do: make the package importable.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import json
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from orbit_atlas import itf_index
from orbit_atlas import orbit_fit as orbit_fit_module
from orbit_atlas import orbit_tools
from orbit_atlas import sky_match as sky
from orbit_atlas.atlas import (coverage, lookup, search, fields, snapshot_date, text_values, DATA,
                               _date_key, dates, numeric)
from orbit_atlas.ephemeris import observatory_list
from orbit_atlas.orbit_tools import orbit_quality
from orbit_atlas.fetch import DB, missing_message, start_background_fetch

GUIDE = Path(__file__).resolve().parent.parent / "AI-GUIDE.md"

INSTRUCTIONS = """\
Orbit Atlas is an offline snapshot of about 1.6 million solar-system bodies (JPL SBDB and the \
Minor Planet Center), an orbit integrator for sky positions, and an optional local index of the MPC \
Isolated Tracklet File (ITF: observations not yet linked to any known object). Nothing is live and \
nothing goes to the internet. Call describe_catalog once first: it gives the snapshot date, fields, \
units and whether the ITF index is installed.

Pick the tool by the question:
- What is this object; its orbit, size, observation dates, other names -> get_object.
- Which objects, or how many, meet conditions (TNOs with q > 50 AU, comets with i > 90) -> \
search_catalog; total_matching is the count.
- Where is an object, or an orbit given as elements, in the sky at a time -> predict_orbit.
- A moving source measured at RA/Dec by a ground-based telescope (any MPC observatory code, such \
as X05 for Rubin or T09 for Subaru): is it a known TNO? -> sky_match. It checks TNOs only; a \
main-belt asteroid or comet never matches there.
- Was an object, or a candidate orbit, observed on other nights in unlinked survey data \
(precovery, recovery, linking a short arc) -> itf_path_search, with control_paths=8 to measure \
how many leads chance alone gives.
- Does a lead, a tracklet or a set of MPC 80-column observations belong to an object or orbit; \
what orbit do they give together -> fit_orbit. Its verdict is fits, partly fits (some \
observations rejected, the rest fit) or does not fit, with a result per tracklet and residuals \
per observation, and its fitted orbit (with covariance) can go back into the other tools.
Questions the tools cannot answer: live or current orbits, sky searches over all object classes \
at once, positions seen from spacecraft or roving observers (only ground-based MPC observatory \
codes and the geocenter, 500, are accepted), and official identifications. Say so and suggest JPL \
Horizons or the MPC.

How to use the answers:
- Name objects by designation or id:N after a lookup; names can be shared (Io is a moon and an \
asteroid). When get_object returns several matches, pick one by designation or ask.
- Give times in UTC, ISO 8601 ending in Z (2026-06-01T03:00:00Z). Convert local times first.
- State snapshot_date, and the ITF snapshot date for ITF results.
- Every prediction has reliability.level (good, weak, unconstrained, unknown) and \
position_error_arcsec_estimate. Pass on any warning. Quote positions no more precisely than \
that estimate, and never give an unconstrained or unknown position as where the object is.
- A missing match is never evidence of a discovery, and an ITF lead or Sky Match candidate is \
never an official identification. Report a lead with separation_arcsec, search_radius_arcsec and, \
when measured, chance_leads_as_close; test it with fit_orbit before calling it likely, and report \
the verdict, each tracklet's result, rms_arcsec and any rejected observations.
- Read every notes, note and message field before answering: they flag placeholder orbits, \
sparse fields, partial coverage and ambiguous names.
The full guide is the orbit-atlas://guide resource when your client reads resources."""

mcp = FastMCP("Orbit Atlas", instructions=INSTRUCTIONS)

# Parameter types shared by the tools. Descriptions become each argument's schema description.
Orbit = Annotated[str | dict, Field(description=(
    "A catalog object: name, designation or id:N (resolve ambiguous names with get_object "
    "first). Or an orbit as JSON heliocentric J2000 ecliptic elements, as an object or as text: "
    "epoch_jd (TDB), a_au or q_au, e (< 1), i_deg, node_deg, peri_deg, and ma_deg or tp_jd; "
    "optional label, arc as [first_utc_date, last_utc_date] of the observations, and covariance "
    "(the 6x6 state covariance a fit_orbit result carries). The orbit field of a fit_orbit result "
    "can be passed as it is."))]
Utc = Annotated[str, Field(description=(
    "UTC time, ISO 8601 ending in Z, such as 2026-06-01T03:00:00Z. A bare date YYYY-MM-DD "
    "means 00:00 UTC. Years 1972 to 2099."))]


@mcp.resource("orbit-atlas://guide", name="Orbit Atlas guide", mime_type="text/markdown",
              description="How to choose tools, read results and report them.")
def guide() -> str:
    return GUIDE.read_text(encoding="utf-8")


@mcp.tool()
def describe_catalog() -> dict:
    """Call once before anything else. Returns snapshot_date (state it with every answer),
    object counts, searchable field names, filter syntax, units, which tool answers which
    question (tools), and whether the local ITF index for itf_path_search is installed (itf)."""
    try:
        path = itf_index.location()
        if path.is_file():
            from contextlib import closing
            with closing(itf_index.connect(path)) as db:
                meta = itf_index.metadata(db)
            itf = {"status": "installed", "observations": meta.get("observations"),
                   "covers_utc": [meta.get("first_utc"), meta.get("last_utc")],
                   "downloaded": meta.get("source_modified")}
        else:
            itf = {"status": "not_installed",
                   "note": "itf_path_search and Sky Match's ITF check need it. The user can build it with "
                           "python -m orbit_atlas.itf_index (about 4 GB of disk)."}
    except Exception as exc:  # a broken index must not break the catalog description
        itf = {"status": "unavailable", "note": str(exc)}
    return {
        "snapshot_date": snapshot_date() if DB.exists() else None,
        "snapshot_note": "Orbits and coverage are as of snapshot_date (UTC) and never update by themselves. State this date when you report results.",
        "snapshot": json.loads((DATA / "counts.json").read_text()),
        "database": "ready" if DB.exists() else missing_message(),
        "itf": itf,
        "tools": {
            "get_object": "Facts about one named object: orbit, size, observation dates, aliases, the MPC's independent orbit, possible duplicate records.",
            "search_catalog": "Lists or counts objects meeting conditions on the fields below. total_matching is the exact count.",
            "predict_orbit": "Sky position (RA/Dec J2000), distance and motion of one object or supplied orbit at a UTC time, from any ground-based MPC observatory code or the geocenter (500), with a reliability rating.",
            "sky_match": "Which cataloged TNOs lie near a measured position from any ground-based MPC observatory; TNOs only. Also checks the ITF near the exposure.",
            "itf_path_search": "Unlinked ITF tracklets along an object's or orbit's predicted path between two dates; control_paths measures the chance-lead rate.",
            "fit_orbit": "Fits an object's or orbit's elements to MPC 80-column observations and ITF tracklets (such as itf_path_search leads): verdict fits, partly fits (some observations rejected, the rest fit) or does not fit, a result per tracklet, RMS, residuals per observation, rejected outliers, and a fitted orbit with covariance.",
        },
        "fields": fields,
        "sky_match": "Offline primary and MPC TNO predictions, topocentric for the exposure's observatory (two-body screen, then the Sun-and-planets model for candidates), and local ITF matching. Use J2000 degrees, UTC midpoints and a radius in arcseconds.",
        "orbit_tools": "predict_orbit gives the position of any orbit (catalog designation or JSON heliocentric elements) at a UTC time from any ground-based MPC observatory code or the geocenter (500). For a designation it uses the JPL orbit, or the MPC solution when that epoch is at least a year closer to the time (solution='primary' or 'mpc' forces one); orbit.solution_note says when it switched. Its observability block gives the solar elongation and says when an object is too close to the Sun to observe. itf_path_search searches the local MPC Isolated Tracklet File along that orbit's path between two dates, with a radius that can grow outside the observed arc, and tests each tracklet's motion; with control_paths (8 is a good start) it also searches shifted copies of the path and reports chance_control.expected_chance_leads and each lead's chance_leads_as_close, the number of equally close chance leads per path (near or above 1 means a coincidence explains the lead as easily). sky_match accepts the same orbit input and reports it as supplied_orbit. Leads are not official linkages. Every prediction carries reliability: level (good, weak, unconstrained or unknown) and position_error_arcsec_estimate, which combines the orbit-fit uncertainty since the last observation with the model's own error. For an orbit from an arc of 60 days or less without a sigma, the orbit uncertainty comes from a model calibrated on the catalog's own short-arc orbits (uncertainty_source short_arc): the real offset stays inside the 3-sigma estimate about 90% of the time and inside twice it about 96%. Positions integrate the orbit under the Sun and planets up to 100 years from the epoch (hundredths of an arcsec for most objects, arcseconds for comets and near-Earth objects years out) and fall back to two-body beyond that; the model field names the model used. good means an estimated error under 60 arcsec; unknown means there is no uncertainty for that orbit (a supplied orbit without a covariance, or a catalog orbit without one), and position_error_arcsec_estimate is then null with model_error_arcsec_estimate as a lower bound. An orbit from fit_orbit carries its covariance, and its estimate comes from that (uncertainty_source covariance). fit_orbit tests leads: it fits the orbit to the lead's tracklet (or MPC 80-column lines) and says fits or does not fit. When a warning is present, pass it on, and never report an unconstrained position as a location. Sky Match rows carry the same reliability for the solution they were predicted from.",
        "duplicates": "get_object and sky_match results may list possible_duplicates: other records that may be the same body because JPL and MPC have not linked them yet. Evidence 'position' means a short-arc object lies within 60 arcsec (heliocentric) of the other orbit at its observation midpoint; tier A is under 10 arcsec. 'mpc_extended_link' and 'curated' come from MPC. These are candidates, not official identifications. snapshot.possible_duplicate_pairs counts pairs; possible_duplicates_by_evidence counts evidence rows, and a pair can carry two kinds of evidence, so those can sum to more than the pair count. orbit_flags lists MPC solutions that Sky Match ignores.",
        "units": "au, degrees, days, km. JD TDB for epochs. Moon elements are planet-centered. See additional_orbits for frame.",
        "times": "Give times in UTC, ending in Z (2026-06-01T03:00:00Z). A time without a zone is read as UTC; convert any other offset first.",
        "observatories": {
            "accepted": "Any MPC observatory code with a fixed place on Earth, in any case: predict_orbit, sky_match and itf_path_search predict topocentrically from it. 500 is the geocenter (predict_orbit only; sky_match needs the telescope's own code).",
            "not_accepted": "Codes not in the MPC list, and spacecraft and roving observers (C51 WISE, 250 Hubble, 274 JWST, 247 roving observer): both raise an error naming the code. itf_path_search still searches their tracklets, from the geocenter with a wider radius, and marks those leads topocentric: false.",
            "examples": {"X05": "Vera C. Rubin Observatory (LSST), Cerro Pachon", "W84": "DECam on the Blanco 4 m, Cerro Tololo",
                         "T09": "Subaru Telescope, Maunakea", "F51": "Pan-STARRS 1, Haleakala",
                         "G96": "Mt. Lemmon Survey", "691": "Spacewatch, Kitt Peak"},
            "list": observatory_list(),
        },
        "filters": 'Use exact keys or min_, max_, lt_, gt_ prefixes. Example {"class":"TNO","gt_q_au":50}. Dates YYYY-MM-DD (or YYYY, YYYY-MM). Multiple filters are AND. latest_obs includes MPC. last_obs, arc_days and n_obs use the primary solution only. Null means unknown. The inactive/short-arc lists do not establish novelty.',
        "kinds": [
            "planet",
            "moon",
            "star",
            "dwarf planet",
            "minor planet",
            "comet",
            "interstellar",
        ],
    }


@mcp.tool()
def get_object(identifier: Annotated[str, Field(description=(
        "Exact name (Sedna), designation (2003 VB12, 90377, (136199) Eris), packed designation "
        "(K14M69U), spk:N, naif:N or id:N. Case-insensitive; no fuzzy matching."))]) -> dict:
    """Look up one object by exact identifier. Returns up to 20 matching records with the
    primary (JPL) orbit, the MPC's independent orbit, physical data, observation dates, aliases
    and possible duplicate records. Check matches: a shared name (Io) returns several records,
    and then you choose one by designation before using its orbit. Use search_catalog for
    questions about many objects."""
    if not identifier or not identifier.strip():
        raise ValueError("Enter a name, designation or ID.")
    result = lookup(identifier)
    if result["matches"] == 0:
        result["note"] = "No catalog object matches this name. Check the spelling, or try a provisional designation or spk:/naif: ID."
    elif result["matches"] > 1:
        result["note"] = f"This name matches {result['matches']} different objects. Choose one by designation before using its orbit."
    result["snapshot_date"] = snapshot_date()
    return result


@mcp.tool()
def search_catalog(
    filters: Annotated[dict, Field(description=(
        'Conditions, all of which must hold. Keys are field names from describe_catalog, exact '
        '({"class": "TNO"}) or with a prefix min_, max_ (inclusive), gt_, lt_ (strict): '
        '{"class": "TNO", "gt_q_au": 50, "max_condition_code": 5}. Dates as YYYY-MM-DD, YYYY-MM '
        "or YYYY. Pass {} for no filter."))],
    order: Annotated[str, Field(description=(
        "Field to sort by; prefix - for descending (-q_au). Objects missing the field sort last."))] = "id",
    limit: Annotated[int, Field(description="Rows to return, at most 100.")] = 20,
    offset: Annotated[int, Field(description="Rows to skip, for paging while has_more is true.")] = 0,
) -> dict:
    """List or count objects that meet conditions. total_matching is the exact number of
    objects matching the filters, so a count needs only one call (limit 1). rows holds one page
    (at most 100); page with offset while has_more is true. Each row carries orbit_quality
    (good, weak, unconstrained or unknown); unconstrained elements are placeholders, and extreme
    values (largest q_au, a_au) are often placeholders. Read notes before answering: they flag
    placeholder orbits, sparse sort fields and impossible filters."""
    asked, limit = int(limit), min(int(limit), 100)
    rows = search(filters, order, limit + 1, offset)
    has_more = len(rows) > limit
    rows = rows[:limit]
    notes = []
    if asked > 100:
        notes.append(f"limit {asked} was capped at 100 rows per call; page with offset while has_more is true.")
    for row in rows:
        row["orbit_quality"] = orbit_quality(row)
    placeholders = sum(r["orbit_quality"] == "unconstrained" for r in rows)
    if placeholders:
        notes.append(f"{placeholders} of these {len(rows)} rows have essentially unconstrained orbits "
                     "(condition code 9, a single night, or a sigma larger than half the value); their "
                     "elements are placeholders. To rank real orbits, add a filter such as "
                     '{"max_condition_code": "5"} or report orbit_quality beside each row.')
    column = (order or "id").removeprefix("-")
    if column not in ("id", "designation", "name", "kind", "class", "source"):
        known, total = coverage(filters, column)
        if total and known < total:
            notes.append(f"{column} is known for {known:,} of the {total:,} objects matching these filters. "
                         "Objects without it sort last, so a ranking by it covers only those "
                         f"{known:,} and can miss the true extremes.")
    if not rows:
        # Bounds are read the way search reads them: numbers for numeric fields, dates for date fields.
        bounds = {}
        for key, value in (filters or {}).items():
            for prefix, side in (("min_", "low"), ("gt_", "low"), ("max_", "high"), ("lt_", "high")):
                field = key[len(prefix):]
                if not key.startswith(prefix) or value in (None, "") or field not in numeric | dates:
                    continue
                order = _date_key(value) if field in dates else float(value)
                strict = prefix in ("gt_", "lt_")
                # Keep the tighter bound when a field has both forms, such as min_ and gt_.
                rank = (order, strict) if side == "low" else (order, not strict)
                held = bounds.setdefault(field, {}).get(side)
                if held is None or (rank > held[0] if side == "low" else rank < held[0]):
                    bounds[field][side] = (rank, key, value, order, strict)
        for field, b in bounds.items():
            if "low" not in b or "high" not in b:
                continue
            (_, low_key, low_given, low, low_strict), (_, high_key, high_given, high, high_strict) = b["low"], b["high"]
            # min_ and max_ include the bound, so equal values clash only when one side is gt_ or lt_.
            if low > high or (low == high and (low_strict or high_strict)):
                notes.append(f"{low_key}={low_given} and {high_key}={high_given} cannot both hold, so no object "
                             f"can match. Check the bounds on {field}.")
        for key in ("class", "kind"):
            value = (filters or {}).get(key)
            if value not in (None, ""):
                valid = text_values(key)
                if str(value).lower() not in {v.lower() for v in valid}:
                    notes.append(f"No object has {key} {value!r}. Valid values: {', '.join(valid)}.")
        if not notes:
            total = coverage(filters, "id")[1]
            if total and offset:
                notes.append(f"offset {offset} is past the last of the {total:,} objects matching these filters.")
            elif not total:
                notes.append("No object matches these filters together. Null fields never match a comparison, "
                             "and MPC-derived fields are withheld for objects whose MPC fit is flagged.")
    out = {"rows": rows, "returned": len(rows), "has_more": has_more,
           "total_matching": coverage(filters, "id")[1], "snapshot_date": snapshot_date()}
    if notes:
        out["notes"] = notes
    return out


@mcp.tool()
def predict_orbit(
    orbit: Orbit,
    utc: Utc,
    observatory: Annotated[str, Field(description=(
        "MPC observatory code of the site: any code with a fixed place on Earth (X05 Rubin, W84 DECam, "
        "T09 Subaru, F51 Pan-STARRS 1, ...), or 500 for the geocenter. Unknown codes and spacecraft "
        "or roving observers (C51, 250, 247, ...) raise an error."))] = "500",
    solution: Annotated[str, Field(description=(
        "For a catalog object: auto (the JPL orbit, or the MPC solution when its epoch is at least a "
        "year closer to utc), primary (JPL) or mpc."))] = "auto",
) -> dict:
    """Where an object, or an orbit given as elements, appears in the sky at a UTC time: RA and
    Dec (astrometric J2000 degrees), distances (delta_au from the observer, r_au from the Sun),
    motion (arcsec/hour east and north) and solar elongation. The orbit is integrated under the
    Sun and planets. reliability.level and position_error_arcsec_estimate say how far to trust
    it: quote the position no more precisely than that estimate, pass on any warning, and never
    give an unconstrained or unknown position as the object's location. For checking a
    measured detection against all known TNOs use sky_match instead."""
    return orbit_tools.predict_orbit(orbit, utc, observatory, solution)


@mcp.tool()
def sky_match(
    ra_deg: Annotated[float, Field(description="Measured right ascension, astrometric J2000, decimal degrees.")],
    dec_deg: Annotated[float, Field(description="Measured declination, astrometric J2000, decimal degrees.")],
    utc: Annotated[str, Field(description="UTC midpoint of the exposure, ISO 8601 ending in Z (2026-06-01T03:00:00Z).")],
    observatory: Annotated[str, Field(description=(
        "MPC code of the ground-based telescope that took the exposure (X05 Rubin, W84 DECam, T09 "
        "Subaru, F51 Pan-STARRS 1, ...). The geocenter (500), spacecraft and unknown codes are not "
        "accepted."))],
    radius_arcsec: Annotated[float, Field(description=(
        "Search radius at the first exposure, arcsec. 60 suits most TNOs; a match's "
        "position_error_arcsec_estimate can be larger for poorly known orbits."))],
    ra2_deg: Annotated[float | None, Field(description="Second exposure RA, same object and site. Give all three second-exposure fields or none.")] = None,
    dec2_deg: Annotated[float | None, Field(description="Second exposure Dec.")] = None,
    utc2: Annotated[str | None, Field(description="Second exposure UTC midpoint.")] = None,
    limit: Annotated[int, Field(description="Matches to return, at most 100; total counts all.")] = 30,
    itf_waypoints: Annotated[str | None, Field(description=(
        "Optional extra ITF checks: newline-separated UTC,station,RA,Dec[,east_arcsec_h,north_arcsec_h] "
        "rows built from genuine predictions."))] = None,
    orbit: Annotated[str | dict | None, Field(description=(
        "Optional object or orbit (as for predict_orbit) to predict at the same exposures, "
        "reported as supplied_orbit."))] = None,
) -> dict:
    """Is a moving source measured by a ground-based telescope (any MPC observatory code) a
    known trans-Neptunian object? Compares the position (and, with two exposures, the motion),
    seen from that observatory, with every cataloged TNO orbit, primary and MPC solutions, and
    checks the local ITF near the exposure. TNOs
    only: asteroids, Centaurs and comets are not checked, so no match for them means nothing.
    matches are ranked by score_arcsec; each has separation_arcsec and reliability. Report
    snapshot_date, the separation and motion, and the reliability level. A match is a candidate
    identification, and no match never shows a discovery."""
    return sky.sky_match(ra_deg, dec_deg, utc, observatory, radius_arcsec, ra2_deg, dec2_deg, utc2,
                         limit, itf_waypoints, orbit)


@mcp.tool()
def itf_path_search(
    orbit: Orbit,
    start: Annotated[str, Field(description="Window start, UTC date or time (a bare date means 00:00).")],
    end: Annotated[str, Field(description="Window end, UTC date or time (a bare date means the end of that day). At most 60 years after start.")],
    radius_arcsec: Annotated[float, Field(description=(
        "Search radius inside the orbit's observed arc, arcsec (up to 7200). Make it at least the "
        "position_error_arcsec_estimate predict_orbit gives inside the arc; 30 is typical."))] = 30,
    growth_arcsec_per_day: Annotated[float, Field(description=(
        "How fast the radius grows per day outside the observed arc, where the prediction gets worse; "
        "0 keeps it fixed. Start with 1 for a TNO with a short arc and widen in steps (2, 5) only "
        "while chance_control.expected_chance_leads for motion_consistent stays well below 1. When "
        "predict_orbit's reliability.uncertainty_source is short_arc, size the radius to cover twice "
        "uncertainty_3sigma_arcsec_estimate at both ends of the window: calibrated on the catalog's "
        "own short-arc orbits, the real offset stays inside that about 96% of the time. For other "
        "sources widen in steps."))] = 0.0,
    max_radius_arcsec: Annotated[float, Field(description="Cap on the growing radius, arcsec (up to 36000).")] = 1800,
    limit: Annotated[int, Field(description="Leads to return, at most 500; lead_count counts all.")] = 50,
    include_inconsistent: Annotated[bool, Field(description="Also return tracklets whose motion disagrees with the prediction.")] = False,
    control_paths: Annotated[int, Field(description=(
        "0, or an even number from 2 to 24: search that many copies of the path shifted in ecliptic "
        "longitude, where the object cannot be, to measure how many leads chance gives. Use 8 "
        "whenever you will report leads; each path costs about one more search."))] = 0,
) -> dict:
    """Search the local MPC Isolated Tracklet File (unlinked observations) along an object's or
    orbit's predicted path between two dates: precovery, recovery, or finding more nights for a
    short arc. Each tracklet is predicted topocentrically from its own station (leads from
    spacecraft or roving observers are predicted from the geocenter with a wider radius and say
    topocentric: false). Each lead is a tracklet inside the search radius; status
    motion_consistent means its measured rate matches the prediction, motion_unverified that it
    is too short to test.
    With control_paths, chance_control.expected_chance_leads gives the leads expected by chance
    and each lead gets chance_leads_as_close (near 0: chance rarely does as well; near or above
    1: a coincidence explains it as easily). summary states the outcome in one sentence. status
    not_installed means the ITF index is missing; outside_coverage means nothing was searched.
    Report the ITF snapshot date, radius model, each lead's separation_arcsec against
    search_radius_arcsec, and that leads are unconfirmed until an orbit fit includes them: pass
    the orbit and a lead (or its tracklet id) to fit_orbit to test it."""
    return orbit_tools.itf_path_search(orbit, start, end, radius_arcsec, growth_arcsec_per_day,
                                       max_radius_arcsec, limit, include_inconsistent, control_paths)


@mcp.tool()
def fit_orbit(
    orbit: Orbit,
    observations: Annotated[str | list[str | dict], Field(description=(
        "What to fit, as a list (or newline-separated text) mixing: MPC 80-column observation lines "
        "(optical, from ground-based observatories); ITF tracklet ids such as t830011, or "
        "STATION:id such as T09:t830011 when an id is used by several stations; and lead objects "
        "exactly as itf_path_search returns them. Tracklet ids need the local ITF index."))],
    sigma_arcsec: Annotated[float, Field(description=(
        "Astrometric uncertainty per coordinate given to every observation, arcsec (0.001 to 60). "
        "0.5 suits most survey astrometry; 0.1 to 0.2 suits Rubin, Subaru or Gaia-calibrated data."))] = 0.5,
    anchor: Annotated[bool, Field(description=(
        "True (default): a catalog object keeps what its catalog orbit already knows, through "
        "pseudo-observations across its observed arc weighted by its uncertainty; an orbit from "
        "fit_orbit is held by its covariance. False: fit the observations alone, starting from the orbit."))] = True,
) -> dict:
    """Does a set of observations belong to an object or orbit? Fits the six orbital elements to
    the observations by differential correction (each observation predicted from its own
    station with the Sun-and-planets model, weighted least squares, iterated to convergence) and
    rejects observations beyond 3 sigma for the whole set. Use it to test itf_path_search leads:
    pass the object and the lead or its tracklet id; with alternatives on one night, pass them
    together and see which is rejected.
    verdict is fits (nothing rejected and the chi-square test passes), partly fits (some
    observations rejected, the rest pass; the usual result for same-night alternatives when one
    is the object) or does not fit, and summary says why in one sentence. tracklets gives each
    tracklet's result: fits, rejected, partly rejected or does not fit. rms_arcsec is the
    residual RMS per coordinate over the kept observations; observations lists
    residual_ra_arcsec and residual_dec_arcsec for each, and rejected the outliers. chi_square
    gives the probability of residuals this large by chance. orbit is the fitted orbit with its
    covariance (null when the best fit is unbound): pass it to predict_orbit, itf_path_search,
    sky_match or fit_orbit, whose reliability then comes from that covariance. element_sigmas
    gives 1-sigma element uncertainties. anchor reports how the catalog orbit held the fit
    (largest_shift_arcsec: how far it moved).
    A fit makes a lead likelier; it is never an official linkage. Report the verdict, each
    tracklet's result, rms_arcsec, rejected observations, the ITF snapshot date, and read notes."""
    return orbit_fit_module.fit_orbit(orbit, observations, sigma_arcsec, anchor)


if __name__ == "__main__":
    start_background_fetch()  # first run: download the database while the server starts
    mcp.run(transport="stdio")
