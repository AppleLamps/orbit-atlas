"""Local read-only MCP tools over stdio. pip install 'mcp>=1.12,<2'"""

from mcp.server.fastmcp import FastMCP
from atlas import lookup, search, fields, ROOT
from sky_match import sky_match
import json

mcp = FastMCP("Orbit Atlas")
mcp.tool()(sky_match)


@mcp.tool()
def describe_catalog() -> dict:
    """Catalog coverage, field names, filter conventions and units. Call before searching."""
    return {
        "snapshot": json.loads((ROOT / "counts.json").read_text()),
        "fields": fields,
        "sky_match": "Offline primary and MPC TNO predictions for X05/W84, and local ITF matching. Use J2000 degrees, UTC midpoints and a radius in arcseconds.",
        "units": "au, degrees, days, km. JD TDB for epochs. Moon elements are planet-centered. See additional_orbits for frame.",
        "filters": 'Use exact keys or min_, max_, lt_, gt_ prefixes. Example {"class":"TNO","gt_q_au":50}. Dates YYYY-MM-DD. Multiple filters are AND. latest_obs includes MPC. last_obs, arc_days and n_obs use the primary solution only. Null means unknown. The inactive/short-arc lists do not establish novelty.',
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
    return lookup(identifier)


@mcp.tool()
def search_catalog(
    filters: dict, order: str = "id", limit: int = 20, offset: int = 0
) -> list[dict]:
    """Filter numeric properties, dates and classes. Prefix a sort field with - for descending. Use describe_catalog first. Max 100 per call. Page using offset."""
    return search(filters, order, min(limit, 100), offset)


if __name__ == "__main__":
    mcp.run(transport="stdio")
