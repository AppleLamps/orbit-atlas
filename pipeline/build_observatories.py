"""Rebuild data/observatories.tsv from the Minor Planet Center's list of observatory codes.

Standard library only:  python pipeline/build_observatories.py [--source ObsCodes.html]

The MPC publishes the list as fixed-width text inside <pre>: code (columns 1-3), east
longitude in degrees (4-13), rho cos(phi') and rho sin(phi') in Earth radii (14-21 and
22-30), and the name (31 on). phi' is the geocentric latitude. Observers with no fixed
place on Earth (spacecraft, roving observers, non-geocentric occultations) have blank
coordinates and are kept with empty fields. --source reads a saved copy instead of
downloading; the retrieval date written is then the file's modification date.
"""

import argparse
import hashlib
import html
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "observatories.tsv"
SOURCE = "https://minorplanetcenter.net/iau/lists/ObsCodes.html"
COLUMNS = ("code", "longitude_deg", "rho_cos_phi", "rho_sin_phi", "name")


def download():
    request = urllib.request.Request(SOURCE, headers={"User-Agent": "orbit-atlas-pipeline"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.read()
        except OSError:
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))


def parse(text):
    """[(code, longitude, rho_cos, rho_sin, name)] with the MPC's own digits, or empty strings
    for the coordinates of observers that have none."""
    rows, seen = [], set()
    for line in text.splitlines():
        line = line.rstrip()
        if not line or line.startswith(("<", "Code ")):
            continue
        code = line[:3]
        cells = [line[4:13].strip(), line[13:21].strip(), line[21:30].strip()]
        name = html.unescape(line[30:].strip())
        if len(code) != 3 or not code.isalnum() or code in seen or not name:
            raise ValueError(f"Unexpected line in the MPC list: {line!r}")
        if any(cells) and not all(cells):
            raise ValueError(f"Partial coordinates for {code}: {line!r}")
        if all(cells):
            lon, rc, rs = (float(c) for c in cells)
            if not (0 <= lon < 360 and 0 <= rc <= 1.01 and abs(rs) <= 1.01):
                raise ValueError(f"Coordinates out of range for {code}: {line!r}")
            cells[2] = cells[2].lstrip("+")
        seen.add(code)
        rows.append((code, *cells, name))
    if len(rows) < 2000 or "500" not in seen:
        raise ValueError(f"Only {len(rows)} codes read; the MPC page layout may have changed.")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, help="read a saved copy of ObsCodes.html")
    args = parser.parse_args()
    if args.source:
        raw = args.source.read_bytes()
        retrieved = datetime.fromtimestamp(args.source.stat().st_mtime, timezone.utc)
    else:
        raw = download()
        retrieved = datetime.now(timezone.utc)
    rows = parse(raw.decode("utf-8", "replace"))
    fixed = sum(1 for r in rows if r[1])
    header = [
        "# MPC observatory codes: east longitude (degrees), rho cos(phi') and rho sin(phi') (Earth",
        "# radii, phi' the geocentric latitude), as the Minor Planet Center publishes them.",
        f"# Source: {SOURCE}",
        f"# Retrieved: {retrieved:%Y-%m-%d} (SHA-256 of the page {hashlib.sha256(raw).hexdigest()})",
        f"# {len(rows)} codes, {fixed} with a fixed place on Earth. Empty coordinates mark spacecraft,",
        "# roving observers and other observers with no fixed place.",
        "# Rebuild with: python pipeline/build_observatories.py",
        "\t".join(COLUMNS),
    ]
    OUT.write_text("\n".join(header + ["\t".join(r) for r in rows]) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {OUT} ({len(rows)} codes, {fixed} with coordinates).")


if __name__ == "__main__":
    main()
