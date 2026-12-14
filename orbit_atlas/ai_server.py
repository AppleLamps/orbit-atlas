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
from orbit_atlas.atlas import lookup, search, fields, snapshot_date, DATA
from orbit_atlas.sky_match import sky_match
from orbit_atlas.orbit_tools import itf_path_search, predict_orbit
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
        "sky_match": "Offline primary and MPC TNO predictions for X05/W84, and local ITF matching. Use J2000 degrees, UTC midpoints and a radius in arcseconds.",
        "orbit_tools": "predict_orbit gives the position of any orbit (catalog designation or JSON heliocentric elements) at a UTC time from X05, W84 or the geocenter. itf_path_search searches the local MPC Isolated Tracklet File along that orbit's path between two dates, with a radius that can grow outside the observed arc, and tests each tracklet's motion. sky_match accepts the same orbit input and reports it as supplied_orbit. Leads are not official linkages. Every prediction carries reliability.level (good, weak, unconstrained or unknown) built from the catalog's condition code, arc and sigma fields; when a warning is present, pass it on and never report an unconstrained position as a location.",
        "duplicates": "get_object and sky_match results may list possible_duplicates: other records that may be the same body because JPL and MPC have not linked them yet. Evidence 'position' means a short-arc object lies within 60 arcsec (heliocentric) of the other orbit at its observation midpoint; tier A is under 10 arcsec. 'mpc_extended_link' and 'curated' come from MPC. These are candidates, not official identifications. snapshot.possible_duplicate_pairs counts pairs; possible_duplicates_by_evidence counts evidence rows, and a pair can carry two kinds of evidence, so those can sum to more than the pair count. orbit_flags lists MPC solutions that Sky Match ignores.",
        "units": "au, degrees, days, km. JD TDB for epochs. Moon elements are planet-centered. See additional_orbits for frame.",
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
) -> list[dict]:
    """Filter numeric properties, dates and classes. Prefix a sort field with - for descending. Use describe_catalog first. Max 100 per call. Page using offset."""
    return search(filters, order, min(limit, 100), offset)


if __name__ == "__main__":
    start_background_fetch()  # first run: download the database while the server starts
    mcp.run(transport="stdio")
