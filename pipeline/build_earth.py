"""Optional offline rebuild of earth.bin with pyerfa 2.0.1.5 and NumPy."""

from pathlib import Path

import erfa
import numpy as np


if __name__ == "__main__":
    # Heliocentric Earth in equatorial J2000 axes, AU. Pad the interpolation window.
    dates = np.arange(2441317.5 - 12, 2488069.5 + 15, 3.0)
    heliocentric, _ = erfa.epv00(dates, 0.0)
    heliocentric["p"].astype("<f8").tofile((Path(__file__).resolve().parent.parent / "data" / "earth.bin"))
