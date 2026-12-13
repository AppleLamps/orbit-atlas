"""python -m orbit_atlas: look up objects, filter the catalog, or open the search page (--web)."""

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orbit_atlas.atlas import main

main()
