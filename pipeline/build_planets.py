"""Rebuild data/planets.bin: heliocentric J2000 equatorial positions (au) of the Jupiter,
Saturn, Uranus and Neptune system barycenters from JPL Horizons (DE441), every 20 days.

Standard library only:  python pipeline/build_planets.py
Layout: little-endian doubles, one record per sample of x, y, z for each planet in
orbit_atlas.ephemeris.PLANETS_BIN_ORDER, starting at PLANETS_BIN_START_JD (TDB).
"""

import struct
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from orbit_atlas.ephemeris import (  # noqa: E402
    PLANETS_BIN, PLANETS_BIN_ORDER, PLANETS_BIN_START_JD, PLANETS_BIN_STEP, PLANETS_BIN_STOP_JD,
)

HORIZONS = "https://ssd.jpl.nasa.gov/api/horizons.api"
BARYCENTERS = {"Jupiter": "5", "Saturn": "6", "Uranus": "7", "Neptune": "8"}


def vectors(command):
    params = {"format": "text", "COMMAND": command, "EPHEM_TYPE": "VECTORS", "CENTER": "500@10",
              "REF_PLANE": "FRAME", "VEC_TABLE": "1", "OUT_UNITS": "AU-D", "CSV_FORMAT": "YES",
              "TIME_TYPE": "TDB", "START_TIME": f"JD {PLANETS_BIN_START_JD}",
              "STOP_TIME": f"JD {PLANETS_BIN_STOP_JD}", "STEP_SIZE": f"{PLANETS_BIN_STEP:g} d"}
    query = urllib.parse.urlencode({k: (v if k == "format" else f"'{v}'") for k, v in params.items()})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(f"{HORIZONS}?{query}", timeout=120) as response:
                text = response.read().decode()
            break
        except OSError:
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))
    if "$$SOE" not in text:
        raise RuntimeError(f"Horizons returned no vectors for {command}:\n{text[-800:]}")
    rows = text.split("$$SOE")[1].split("$$EOE")[0].strip().splitlines()
    out = []
    for row in rows:
        cells = row.split(",")
        out.append((float(cells[0]), *(float(c) for c in cells[2:5])))
    return out


def main():
    tables = {name: vectors(BARYCENTERS[name]) for name in PLANETS_BIN_ORDER}
    count = round((PLANETS_BIN_STOP_JD - PLANETS_BIN_START_JD) / PLANETS_BIN_STEP) + 1
    with PLANETS_BIN.open("wb") as f:
        for i in range(count):
            for name in PLANETS_BIN_ORDER:
                jd, x, y, z = tables[name][i]
                if abs(jd - (PLANETS_BIN_START_JD + i * PLANETS_BIN_STEP)) > 1e-6:
                    raise RuntimeError(f"{name}: sample {i} is at JD {jd}")
                f.write(struct.pack("<3d", x, y, z))
    print(f"Wrote {count} samples of {len(PLANETS_BIN_ORDER)} planets to {PLANETS_BIN}")


if __name__ == "__main__":
    main()
