"""Shared two-body geometry: UTC parsing, Earth and observer positions, and the
Kepler and light-time solution behind every prediction. Standard library only.

Orbits are heliocentric J2000 ecliptic elements in a mapping with a_au, e, i_deg,
node_deg, peri_deg, period_days, epoch_jd and ma_deg (or tp_jd when ma_deg is None).
Positions are heliocentric J2000 equatorial in au; Julian dates are TT, which
approximates TDB to milliseconds.
"""

from bisect import bisect_right
from datetime import datetime, timezone
from math import atan2, cos, degrees, hypot, prod, radians, remainder, sin, sqrt, tau
from pathlib import Path
import re
import struct

EARTH_BIN = Path(__file__).resolve().parent.parent / "data" / "earth.bin"
# earth.bin holds one sample every 3 days from EARTH_BIN_START_JD (pipeline/build_earth.py).
EARTH_BIN_START_JD = 2441305.5
EARTH_FIRST_JD, EARTH_LAST_JD = 2441317.5, 2488069.5  # 1972-01-01 to 2100-01-01

# MPC east longitude (degrees), rho cos(phi'), rho sin(phi') in Earth radii.
SITES = {"X05": (289.25058, 0.864981, -0.500958),
         "W84": (289.19358, 0.865572, -0.499793)}
GEOCENTER = "500"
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

_EARTH = None


def parse_utc(value):
    """A timezone-aware UTC datetime from ISO text, limited to the years earth.bin covers."""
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


def offset(first, second):
    """Great-circle displacement in arcseconds along local east and north."""
    dra = radians(second[0] - first[0])
    d1, d2 = radians(first[1]), radians(second[1])
    east = cos(d2) * sin(dra)
    north = cos(d1) * sin(d2) - sin(d1) * cos(d2) * cos(dra)
    dot = sin(d1) * sin(d2) + cos(d1) * cos(d2) * cos(dra)
    length = hypot(east, north)
    scale = degrees(atan2(length, dot)) * 3600 / length if length else 0
    return east * scale, north * scale


def earth(jd):
    """Heliocentric equatorial Earth position (au): eight-point Lagrange interpolation
    of ERFA epv00 samples in earth.bin, which is read once."""
    global _EARTH
    if _EARTH is None:
        _EARTH = EARTH_BIN.read_bytes()
    index = (jd - EARTH_BIN_START_JD) / 3
    start = int(index) - 3
    block = _EARTH[24 * start: 24 * (start + 8)]
    if start < 0 or len(block) != 192:
        raise ValueError("Earth positions cover 1972 through 2099 UTC.")
    samples = list(struct.iter_unpack("<3d", block))
    x = index - start
    weights = [prod((x - j) / (i - j) for j in range(8) if j != i) for i in range(8)]
    return tuple(sum(w * p[axis] for w, p in zip(weights, samples)) for axis in range(3))


def tt_jd(t):
    """TT Julian date of a UTC datetime, assuming no leap seconds after 2017."""
    utc = 2440587.5 + t.timestamp() / 86400
    return utc + (10 + bisect_right(LEAPS, t.year * 100 + t.month) + 32.184) / 86400


def observer(t, code=GEOCENTER):
    """(TT Julian date, heliocentric equatorial position in au) of an MPC site in SITES.
    Any other code gives the geocenter; callers check the code they accept."""
    utc = 2440587.5 + t.timestamp() / 86400
    jd = tt_jd(t)
    center = earth(jd)
    if code not in SITES:
        return jd, center
    lon, r, z = SITES[code]
    # Earth rotation angle with UT1 approximated by UTC, first-order pole precession.
    angle = radians(lon) + tau * (0.779057273264 + 1.0027378119113545 * (utc - 2451545))
    tilt = radians(0.5566) * (jd - 2451545) / 36525
    x, y = r * cos(angle), r * sin(angle)
    site = (x * cos(tilt) + z * sin(tilt), y, z * cos(tilt) - x * sin(tilt))
    return jd, tuple(p + s * EARTH_RADIUS_AU for p, s in zip(center, site))


def eccentric_anomaly(mean, e):
    """Solve Kepler's equation, starting outside the flat region near e = 1."""
    mean = remainder(mean, tau)
    angle = mean + (0.85 if mean >= 0 else -0.85) * e
    for _ in range(30):
        delta = (angle - e * sin(angle) - mean) / (1 - e * cos(angle))
        angle -= delta
        if abs(delta) < 1e-13:
            return angle
    raise ArithmeticError("Kepler solver did not converge")


def heliocentric(orb, jd):
    """Heliocentric J2000 equatorial position (au) of a two-body orbit at a TT Julian date."""
    a, e = orb["a_au"], orb["e"]
    node, peri, inc = map(radians, (orb["node_deg"], orb["peri_deg"], orb["i_deg"]))
    rate = tau / orb["period_days"]
    mean = (rate * (jd - orb["tp_jd"]) if orb["ma_deg"] is None
            else radians(orb["ma_deg"]) + rate * (jd - orb["epoch_jd"]))
    angle = eccentric_anomaly(mean, e)
    u, v = a * (cos(angle) - e), a * sqrt(1 - e * e) * sin(angle)
    p, q = u * cos(peri) - v * sin(peri), u * sin(peri) + v * cos(peri)
    x = p * cos(node) - q * cos(inc) * sin(node)
    y = p * sin(node) + q * cos(inc) * cos(node)
    z = q * sin(inc)
    return x, y * cos(OBLIQUITY) - z * sin(OBLIQUITY), y * sin(OBLIQUITY) + z * cos(OBLIQUITY)


def position(orb, obs):
    """Astrometric RA, Dec (deg), observer distance and heliocentric distance (au).
    The body is placed at emission time and the observer at reception."""
    jd, (ox, oy, oz) = obs
    delay = 0.0
    for _ in range(6):
        x, y, z = heliocentric(orb, jd - delay)
        dx, dy, dz = x - ox, y - oy, z - oz
        distance = hypot(dx, dy, dz)
        updated = distance * LIGHT_DAYS_AU
        if abs(updated - delay) < 1e-10:
            break
        delay = updated
    return degrees(atan2(dy, dx)) % 360, degrees(atan2(dz, hypot(dx, dy))), distance, hypot(x, y, z)
