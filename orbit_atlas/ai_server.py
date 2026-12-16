"""Orbit Atlas MCP server: read-only catalog tools over stdio.

Install the one dependency with  python -m pip install "mcp>=1.12,<2"
Start it with  python -m orbit_atlas.ai_server  from the repository root,
or point an MCP client at this file's absolute path.
"""

import sys
from pathlib import Path

if __package__ in (None, ""):
    # Started by file path, as MCP client configs do: make the package importable.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.fastmcp import FastMCP
from orbit_atlas.atlas import (coverage, lookup, search, fields, snapshot_date, text_values, DATA,
                               _date_key, dates, numeric)
from orbit_atlas.sky_match import sky_match
from orbit_atlas.orbit_tools import itf_path_search, orbit_quality, predict_orbit
from orbit_atlas.fetch import DB, missing_message, start_background_fetch
import json

mcp = FastMCP("Orbit Atlas")
mcp.tool()(sky_match)
mcp.tool()(predict_orbit)
mcp.tool()(itf_path_search)


@mcp.tool()
def describe_catalog() -> dict:
    """Catalog coverage, field names, filter conventions and units. Call before searching."""
    return {
        "snapshot_date": snapshot_date() if DB.exists() else None,
        "snapshot_note": "Orbits and coverage are as of snapshot_date (UTC) and never update by themselves. State this date when you report results.",
        "snapshot": json.loads((DATA / "counts.json").read_text()),
        "database": "ready" if DB.exists() else missing_message(),
        "fields": fields,
        "sky_match": "Offline primary and MPC TNO predictions for X05/W84 (two-body screen, then the Sun-and-planets model for candidates), and local ITF matching. Use J2000 degrees, UTC midpoints and a radius in arcseconds.",
        "orbit_tools": "predict_orbit gives the position of any orbit (catalog designation or JSON heliocentric elements) at a UTC time from X05, W84 or the geocenter. For a designation it uses the JPL orbit, or the MPC solution when that epoch is at least a year closer to the time (solution='primary' or 'mpc' forces one); orbit.solution_note says when it switched. Its observability block gives the solar elongation and says when an object is too close to the Sun to observe. itf_path_search searches the local MPC Isolated Tracklet File along that orbit's path between two dates, with a radius that can grow outside the observed arc, and tests each tracklet's motion; with control_paths (8 is a good start) it also searches shifted copies of the path and reports chance_control.expected_chance_leads and each lead's chance_leads_as_close, the number of equally close chance leads per path (near or above 1 means a coincidence explains the lead as easily). sky_match accepts the same orbit input and reports it as supplied_orbit. Leads are not official linkages. Every prediction carries reliability: level (good, weak, unconstrained or unknown) and position_error_arcsec_estimate, which combines the orbit-fit uncertainty since the last observation with the model's own error. Positions integrate the orbit under the Sun and planets up to 100 years from the epoch (hundredths of an arcsec for most objects, arcseconds for comets and near-Earth objects years out) and fall back to two-body beyond that; the model field names the model used. good means an estimated error under 60 arcsec; unknown means there is no uncertainty for that orbit (a supplied orbit, or a catalog orbit without one), and position_error_arcsec_estimate is then null with model_error_arcsec_estimate as a lower bound. When a warning is present, pass it on, and never report an unconstrained position as a location. Sky Match rows carry the same reliability for the solution they were predicted from.",
        "duplicates": "get_object and sky_match results may list possible_duplicates: other records that may be the same body because JPL and MPC have not linked them yet. Evidence 'position' means a short-arc object lies within 60 arcsec (heliocentric) of the other orbit at its observation midpoint; tier A is under 10 arcsec. 'mpc_extended_link' and 'curated' come from MPC. These are candidates, not official identifications. snapshot.possible_duplicate_pairs counts pairs; possible_duplicates_by_evidence counts evidence rows, and a pair can carry two kinds of evidence, so those can sum to more than the pair count. orbit_flags lists MPC solutions that Sky Match ignores.",
        "units": "au, degrees, days, km. JD TDB for epochs. Moon elements are planet-centered. See additional_orbits for frame.",
        "times": "Give times in UTC, ending in Z (2026-06-01T03:00:00Z). A time without a zone is read as UTC; convert any other offset first.",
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
def get_object(identifier: str) -> dict:
    """Exact name, designation, provisional ID, spk:number, naif:number, or id:number. Up to 20 matching records with alternate solutions and aliases. Always check matches."""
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
    filters: dict, order: str = "id", limit: int = 20, offset: int = 0
) -> dict:
    """Filter numeric properties, dates and classes. Prefix a sort field with - for descending. Use describe_catalog first. Max 100 rows per call; page with offset while has_more is true. Each row carries orbit_quality (good, weak, unconstrained or unknown); unconstrained elements are placeholders. Read notes before answering: they flag placeholder orbits and sparse sort fields."""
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
    out = {"rows": rows, "returned": len(rows), "has_more": has_more, "snapshot_date": snapshot_date()}
    if notes:
        out["notes"] = notes
    return out


if __name__ == "__main__":
    start_background_fetch()  # first run: download the database while the server starts
    mcp.run(transport="stdio")
