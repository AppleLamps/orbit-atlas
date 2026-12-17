"""Shared geometry and orbit propagation: UTC parsing, Earth, planet and observer positions,
and the perturbed and two-body orbit solutions behind every prediction. Standard library only.

Orbits are heliocentric J2000 ecliptic elements in a mapping with a_au, e, i_deg,
node_deg, peri_deg, period_days, epoch_jd and ma_deg (or tp_jd when ma_deg is None).
Positions are heliocentric J2000 equatorial in au; Julian dates are TT, which
approximates TDB to milliseconds.

position() and heliocentric() integrate the orbit from its epoch under the Sun and the
planets (Trajectory), and fall back on the two-body Kepler orbit (kepler_position,
kepler_heliocentric) more than MAX_SPAN_DAYS from the epoch.
"""

from bisect import bisect_right, insort
from datetime import datetime, timezone
from math import atan2, cos, degrees, hypot, prod, radians, remainder, sin, sqrt, tau
from collections import OrderedDict
from pathlib import Path
import re
import struct

EARTH_BIN = Path(__file__).resolve().parent.parent / "data" / "earth.bin"
# earth.bin holds one sample every 3 days from EARTH_BIN_START_JD (pipeline/build_earth.py).
EARTH_BIN_START_JD = 2441305.5
EARTH_FIRST_JD, EARTH_LAST_JD = 2441317.5, 2488069.5  # 1972-01-01 to 2100-01-01

# The MPC's list of observatory codes (pipeline/build_observatories.py): east longitude
# (degrees), rho cos(phi') and rho sin(phi') in Earth radii, and the name.
OBSERVATORIES_FILE = Path(__file__).resolve().parent.parent / "data" / "observatories.tsv"
GEOCENTER = "500"
_OBSERVATORIES = None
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


def observatories():
    """{code: (east longitude deg, rho cos phi', rho sin phi', name)} for every MPC code in
    data/observatories.tsv, read once. The coordinates are None for observers with no fixed
    place on Earth (spacecraft, roving observers)."""
    global _OBSERVATORIES
    if _OBSERVATORIES is None:
        table = {}
        with OBSERVATORIES_FILE.open(encoding="utf-8") as f:
            for line in f:
                if line.startswith("#") or line.startswith("code\t"):
                    continue
                code, lon, rc, rs, name = line.rstrip("\r\n").split("\t")
                table[code] = ((float(lon), float(rc), float(rs)) if lon else (None, None, None)) + (name,)
        _OBSERVATORIES = table
    return _OBSERVATORIES


def observatory_list():
    """Where the observatory list came from: source URL, retrieval date and counts."""
    info = {}
    with OBSERVATORIES_FILE.open(encoding="utf-8") as f:
        for line in f:
            if not line.startswith("#"):
                break
            for key in ("Source", "Retrieved"):
                if line.startswith(f"# {key}: "):
                    info[key.lower()] = line[len(key) + 4:].split(" (")[0].strip()
    table = observatories()
    return {**info, "codes": len(table), "ground_based": sum(1 for v in table.values() if v[1])}


def observatory(code):
    """(east longitude deg, rho cos phi', rho sin phi', name) of an MPC observatory code with a
    fixed place on Earth; the geocenter 500 is (0, 0, 0). Codes ignore case and surrounding
    spaces. Raises ValueError naming the code when it is not in the MPC list or has no fixed
    place on Earth: positions are never silently taken from the geocenter instead."""
    key = str(code).strip().upper()
    found = observatories().get(key)
    if found is None:
        raise ValueError(f"Unknown observatory code {code!r}: it is not in the Minor Planet Center's list "
                         "(data/observatories.tsv). Use a three-character MPC code such as X05 (Rubin), "
                         "T09 (Subaru) or F51 (Pan-STARRS 1), or 500 for the geocenter.")
    if found[0] is None:
        raise ValueError(f"Observatory {key} ({found[3]}) has no fixed place on Earth, so positions cannot be "
                         "predicted from it here: spacecraft and roving observers report their own position "
                         "with each observation. Use a ground-based code, or 500 for the geocenter.")
    return found


def is_geocentric(code):
    """Whether an MPC code with coordinates sits at the Earth's center (500, and 244 for
    geocentric occultations)."""
    _, rc, rs, _ = observatory(code)
    return rc == 0 and rs == 0


def observer(t, code=GEOCENTER):
    """(TT Julian date, heliocentric equatorial position in au) of an MPC observatory code at a
    UTC datetime. Raises ValueError for a code that is unknown or has no fixed place on Earth."""
    lon, r, z, _ = observatory(code)
    utc = 2440587.5 + t.timestamp() / 86400
    jd = tt_jd(t)
    center = earth(jd)
    if r == 0 and z == 0:
        return jd, center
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


def kepler_heliocentric(orb, jd):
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


def kepler_position(orb, obs):
    """Two-body astrometric RA, Dec (deg), observer distance and heliocentric distance (au).
    The body is placed at emission time and the observer at reception."""
    jd, (ox, oy, oz) = obs
    delay = 0.0
    for _ in range(6):
        x, y, z = kepler_heliocentric(orb, jd - delay)
        dx, dy, dz = x - ox, y - oy, z - oz
        distance = hypot(dx, dy, dz)
        updated = distance * LIGHT_DAYS_AU
        if abs(updated - delay) < 1e-10:
            break
        delay = updated
    return degrees(atan2(dy, dx)) % 360, degrees(atan2(dz, hypot(dx, dy))), distance, hypot(x, y, z)


# ------------------------------------------------------------------ planets

GM_SUN = 0.01720209895 ** 2  # au^3/day^2 (Gaussian constant)
C_AU_DAY = 173.1446326846693  # speed of light, au/day
# Keplerian elements for approximate positions of the major planets, valid 1800 to 2050
# (E. M. Standish, JPL; ssd.jpl.nasa.gov/planets/approx_pos.html, Table 1): a (au), e,
# I, L, longitude of perihelion, longitude of node (deg, J2000 ecliptic), each with its
# rate per Julian century, and the Sun/planet-system mass ratio (DE440 values). They are
# used for the inner planets, and for the outer planets outside planets.bin's years.
PLANETS = {
    "Mercury": ((0.38709927, 0.20563593, 7.00497902, 252.25032350, 77.45779628, 48.33076593),
                (0.00000037, 0.00001906, -0.00594749, 149472.67411175, 0.16047689, -0.12534081),
                6023657.33),
    "Venus": ((0.72333566, 0.00677672, 3.39467605, 181.97909950, 131.60246718, 76.67984255),
              (0.00000390, -0.00004107, -0.00078890, 58517.81538729, 0.00268329, -0.27769418),
              408523.718),
    "Earth-Moon": ((1.00000261, 0.01671123, -0.00001531, 100.46457166, 102.93768193, 0.0),
                   (0.00000562, -0.00004392, -0.01294668, 35999.37244981, 0.32327364, 0.0),
                   328900.5596),
    "Mars": ((1.52371034, 0.09339410, 1.84969142, -4.55343205, -23.94362959, 49.55953891),
             (0.00001847, 0.00007882, -0.00813131, 19140.30268499, 0.44441088, -0.29257343),
             3098703.59),
    "Jupiter": ((5.20288700, 0.04838624, 1.30439695, 34.39644051, 14.72847983, 100.47390909),
                (-0.00011607, -0.00013253, -0.00183714, 3034.74612775, 0.21252668, 0.20469106),
                1047.348625),
    "Saturn": ((9.53667594, 0.05386179, 2.48599187, 49.95424423, 92.59887831, 113.66242448),
               (-0.00125060, -0.00050991, 0.00193609, 1222.49362201, -0.41897216, -0.28867794),
               3497.9018),
    "Uranus": ((19.18916464, 0.04725744, 0.77263783, 313.23810451, 170.95427630, 74.01692503),
               (-0.00196176, -0.00004397, -0.00242939, 428.48202785, 0.40805281, 0.04240589),
               22902.944),
    "Neptune": ((30.06992276, 0.00859048, 1.77004347, -55.12002969, 44.96476227, 131.78422574),
                (0.00026291, 0.00005105, 0.00035372, 218.45945325, -0.32241464, -0.01183482),
                19412.237),
}
PLANET_GM = {name: GM_SUN / ratio for name, (_, _, ratio) in PLANETS.items()}

# planets.bin: DE441 system barycenters from JPL Horizons (pipeline/build_planets.py), the
# outer planets only. Standish's elements place Jupiter and Saturn a few hundred arcseconds
# off, and that alone leaves arcseconds of error in a main-belt orbit after a decade.
PLANETS_BIN = Path(__file__).resolve().parent.parent / "data" / "planets.bin"
PLANETS_BIN_ORDER = ("Jupiter", "Saturn", "Uranus", "Neptune")
PLANETS_BIN_START_JD = 2414940.5  # 1899-10-13, four samples before 1900
PLANETS_BIN_STEP = 20.0
PLANETS_BIN_STOP_JD = PLANETS_BIN_START_JD + 3661 * PLANETS_BIN_STEP  # 2100-03-30
_PLANETS_BIN = None


def _ecliptic_to_equatorial(x, y, z):
    return x, y * cos(OBLIQUITY) - z * sin(OBLIQUITY), y * sin(OBLIQUITY) + z * cos(OBLIQUITY)


def planet_approximate(name, jd):
    """Heliocentric J2000 equatorial position (au) of a planet's system barycenter from
    Standish's approximate elements: within about 20 arcsec for the inner planets and a few
    hundred for the outer ones between 1972 and 2100, checked against Horizons."""
    base, rate, _ = PLANETS[name]
    t = (jd - 2451545.0) / 36525
    a, e, inc, mean_long, peri_long, node = (b + r * t for b, r in zip(base, rate))
    peri, node, inc = radians(peri_long - node), radians(node), radians(inc)
    angle = eccentric_anomaly(radians(mean_long - peri_long), e)
    u, v = a * (cos(angle) - e), a * sqrt(1 - e * e) * sin(angle)
    p, q = u * cos(peri) - v * sin(peri), u * sin(peri) + v * cos(peri)
    return _ecliptic_to_equatorial(p * cos(node) - q * cos(inc) * sin(node),
                                   p * sin(node) + q * cos(inc) * cos(node), q * sin(inc))


def _outer_planets(jd):
    """DE441 positions of the planets in PLANETS_BIN_ORDER, or None outside planets.bin."""
    global _PLANETS_BIN
    index = (jd - PLANETS_BIN_START_JD) / PLANETS_BIN_STEP
    start = int(index) - 3
    if start < 0 or index > (PLANETS_BIN_STOP_JD - PLANETS_BIN_START_JD) / PLANETS_BIN_STEP - 4:
        return None
    if _PLANETS_BIN is None:
        _PLANETS_BIN = PLANETS_BIN.read_bytes()
    size = 24 * len(PLANETS_BIN_ORDER)
    block = _PLANETS_BIN[size * start: size * (start + 8)]
    if len(block) != 8 * size:
        raise ValueError("Incomplete planets.bin. Restore it from the repository, or rebuild it "
                         "with python pipeline/build_planets.py.")
    samples = list(struct.iter_unpack("<3d", block))
    x = index - start
    weights = [prod((x - j) / (i - j) for j in range(8) if j != i) for i in range(8)]
    count = len(PLANETS_BIN_ORDER)
    return [tuple(sum(w * samples[k * count + p][axis] for k, w in enumerate(weights)) for axis in range(3))
            for p in range(count)]


def planet(name, jd):
    """Heliocentric J2000 equatorial position (au) of a planet's system barycenter: DE441
    from planets.bin for the outer planets, earth.bin for Earth (the planet, not the
    Earth-Moon barycenter), Standish's elements otherwise."""
    if name in PLANETS_BIN_ORDER:
        outer = _outer_planets(jd)
        if outer is not None:
            return outer[PLANETS_BIN_ORDER.index(name)]
    if name == "Earth-Moon" and EARTH_FIRST_JD <= jd < EARTH_LAST_JD - 4:
        return earth(jd)
    return planet_approximate(name, jd)


def _perturbers(jd):
    """(GM, heliocentric equatorial position) of each planet system at a TT Julian date."""
    outer = _outer_planets(jd)
    out = []
    for name, gm in PLANET_GM.items():
        if outer is not None and name in PLANETS_BIN_ORDER:
            out.append((gm, outer[PLANETS_BIN_ORDER.index(name)]))
        else:
            out.append((gm, planet(name, jd)))
    return out


def sun_barycentric(jd):
    """Position (au) of the Sun relative to the barycenter of the Sun and the planets."""
    total, sx, sy, sz = GM_SUN, 0.0, 0.0, 0.0
    for gm, (px, py, pz) in _perturbers(jd):
        total += gm
        sx, sy, sz = sx - gm * px, sy - gm * py, sz - gm * pz
    return sx / total, sy / total, sz / total


def _sun_barycentric_state(jd):
    """(position, velocity) of the Sun about the barycenter; velocity by central difference."""
    before, after = sun_barycentric(jd - 0.5), sun_barycentric(jd + 0.5)
    return sun_barycentric(jd), tuple(b - a for a, b in zip(before, after))


def _barycentric_acceleration(jd, r, v, mu):
    """Acceleration (au/day^2) of a body at barycentric r, v: the Sun with its first-order
    general relativistic term, and each planet system as a point mass."""
    perturbers = _perturbers(jd)
    total, sx, sy, sz = GM_SUN, 0.0, 0.0, 0.0
    for gm, (px, py, pz) in perturbers:
        total += gm
        sx, sy, sz = sx - gm * px, sy - gm * py, sz - gm * pz
    sx, sy, sz = sx / total, sy / total, sz / total
    x, y, z = r[0] - sx, r[1] - sy, r[2] - sz  # heliocentric
    r2 = x * x + y * y + z * z
    dist = sqrt(r2)
    k = -mu / (r2 * dist)
    vx, vy, vz = v
    g = mu / (C_AU_DAY * C_AU_DAY * dist * r2)
    radial = g * (4 * mu / dist - (vx * vx + vy * vy + vz * vz))
    along = 4 * g * (x * vx + y * vy + z * vz)
    ax = (k + radial) * x + along * vx
    ay = (k + radial) * y + along * vy
    az = (k + radial) * z + along * vz
    for gm, (px, py, pz) in perturbers:
        dx, dy, dz = px - x, py - y, pz - z  # both heliocentric, so the difference is frame-free
        d3 = (dx * dx + dy * dy + dz * dz) ** 1.5
        ax, ay, az = ax + gm * dx / d3, ay + gm * dy / d3, az + gm * dz / d3
    return ax, ay, az


def state_from_elements(orb):
    """(TT Julian date, position, velocity) at the orbit epoch, heliocentric J2000 equatorial,
    in au and au/day. The two-body mean motion of the elements sets the Sun's GM."""
    a, e = orb["a_au"], orb["e"]
    node, peri, inc = map(radians, (orb["node_deg"], orb["peri_deg"], orb["i_deg"]))
    rate = tau / orb["period_days"]
    jd = orb["epoch_jd"]
    mean = (rate * (jd - orb["tp_jd"]) if orb["ma_deg"] is None else radians(orb["ma_deg"]))
    angle = eccentric_anomaly(mean, e)
    root = sqrt(1 - e * e)
    u, v = a * (cos(angle) - e), a * root * sin(angle)
    speed = rate * a / (1 - e * cos(angle))  # sqrt(mu * a) / r
    du, dv = -speed * sin(angle), speed * root * cos(angle)

    def rotate(u, v):
        p, q = u * cos(peri) - v * sin(peri), u * sin(peri) + v * cos(peri)
        return _ecliptic_to_equatorial(p * cos(node) - q * cos(inc) * sin(node),
                                       p * sin(node) + q * cos(inc) * cos(node), q * sin(inc))
    return jd, rotate(u, v), rotate(du, dv)


def elements_from_state(jd, r, v, mu=GM_SUN):
    """Heliocentric J2000 ecliptic elements (a_au, e, i_deg, node_deg, peri_deg, ma_deg and
    epoch_jd) of a bound orbit from a heliocentric J2000 equatorial state (au, au/day): the
    inverse of state_from_elements. Raises ValueError for an unbound state."""
    c, s = cos(OBLIQUITY), sin(OBLIQUITY)
    x, y, z = r[0], r[1] * c + r[2] * s, -r[1] * s + r[2] * c
    vx, vy, vz = v[0], v[1] * c + v[2] * s, -v[1] * s + v[2] * c
    radius = sqrt(x * x + y * y + z * z)
    speed2 = vx * vx + vy * vy + vz * vz
    energy = speed2 / 2 - mu / radius
    if energy >= 0:
        raise ValueError("The orbit is unbound (eccentricity 1 or more).")
    a = -mu / (2 * energy)
    hx, hy, hz = y * vz - z * vy, z * vx - x * vz, x * vy - y * vx
    h = sqrt(hx * hx + hy * hy + hz * hz)
    rv = x * vx + y * vy + z * vz
    ex, ey, ez = (((speed2 - mu / radius) * p - rv * q) / mu for p, q in ((x, vx), (y, vy), (z, vz)))
    e = sqrt(ex * ex + ey * ey + ez * ez)
    inc = atan2(hypot(hx, hy), hz)
    node = atan2(hx, -hy) if hypot(hx, hy) > 1e-15 * h else 0.0
    px, py = cos(node), sin(node)  # toward the ascending node
    qx, qy, qz = -cos(inc) * py, cos(inc) * px, sin(inc)  # in the plane, 90 degrees ahead
    peri = atan2(ex * qx + ey * qy + ez * qz, ex * px + ey * py) if e > 1e-12 else 0.0
    # True anomaly: the angle from perihelion to the body, in the orbit plane.
    u = atan2(x * qx + y * qy + z * qz, x * px + y * py)
    nu = u - peri
    anomaly = atan2(sqrt(1 - e * e) * sin(nu), e + cos(nu))
    mean = anomaly - e * sin(anomaly)
    return {"epoch_jd": jd, "a_au": a, "e": e, "i_deg": degrees(inc), "node_deg": degrees(node) % 360,
            "peri_deg": degrees(peri) % 360, "ma_deg": degrees(mean) % 360}


# Dormand-Prince 5(4) coefficients.
_DP_C = (0, 1 / 5, 3 / 10, 4 / 5, 8 / 9, 1, 1)
_DP_A = ((), (1 / 5,), (3 / 40, 9 / 40), (44 / 45, -56 / 15, 32 / 9),
         (19372 / 6561, -25360 / 2187, 64448 / 6561, -212 / 729),
         (9017 / 3168, -355 / 33, 46732 / 5247, 49 / 176, -5103 / 18656),
         (35 / 384, 0, 500 / 1113, 125 / 192, -2187 / 6784, 11 / 84))
_DP_E = (71 / 57600, 0, -71 / 16695, 71 / 1920, -17253 / 339200, 22 / 525, -1 / 40)
TOLERANCE = 1e-11  # local error per step, relative to the size of position and velocity
MAX_SPAN_DAYS = 100 * 365.25  # longest integration from an orbit epoch


def two_body_drift_au(orb, years):
    """Typical displacement (au) of the two-body model from the truth after a number of years
    from the epoch. Measured against JPL Horizons (December 2026) for 132 objects at 0.5 to
    10.5 years and 22 objects out to 65 years: about 0.0006 AU x years^2 for the first few
    years and then about 0.002 AU per year for orbits that stay beyond 7 AU; for orbits that
    come within 7 AU of the Sun, about 0.001 AU x years^2 and then 0.012 AU per year.
    Individual objects differ from this by a factor of about 5."""
    q = orb["a_au"] * (1 - orb["e"])
    return (min(1e-3 * years * years, 0.012 * years) if q < 7
            else min(6e-4 * years * years, 0.002 * years))


def perturbed_span(orb, jd):
    """Whether a time is close enough to the orbit epoch for the perturbed model."""
    return abs(jd - orb["epoch_jd"]) <= MAX_SPAN_DAYS


class Trajectory:
    """An orbit carried from its epoch by numerical integration about the solar-system
    barycenter, under the Sun (with general relativity) and the planets from Mercury to
    Neptune. Every accepted step is kept, so later times start from the nearest one.
    With perturbed=False it is the two-body Kepler orbit, heliocentric, for testing."""

    def __init__(self, orb, perturbed=True):
        jd, r, v = state_from_elements(orb)
        self._start(jd, r, v, (tau / orb["period_days"]) ** 2 * orb["a_au"] ** 3, perturbed)

    @classmethod
    def from_state(cls, jd, r, v, mu=GM_SUN):
        """A perturbed trajectory from a heliocentric J2000 equatorial state (au, au/day)."""
        self = cls.__new__(cls)
        self._start(jd, tuple(r), tuple(v), mu, True)
        return self

    def _start(self, jd, r, v, mu, perturbed):
        self.mu = mu
        self.perturbed = perturbed
        self.epoch = jd
        if perturbed:
            sun_r, sun_v = _sun_barycentric_state(jd)
            r = tuple(a + b for a, b in zip(r, sun_r))
            v = tuple(a + b for a, b in zip(v, sun_v))
        self.times = [jd]           # sorted
        self.states = {jd: r + v}   # barycentric when perturbed
        self.steps = 0

    def _derivative(self, jd, y):
        if self.perturbed:
            return y[3:] + _barycentric_acceleration(jd, y[:3], y[3:], self.mu)
        x, yy, z = y[:3]
        k = -self.mu / (x * x + yy * yy + z * z) ** 1.5
        return y[3:] + (k * x, k * yy, k * z)

    def _keep(self, jd, y):
        if jd not in self.states:
            insort(self.times, jd)
            self.states[jd] = y

    def _integrate(self, jd0, y, jd1):
        direction = 1 if jd1 >= jd0 else -1
        h = direction * min(4.0, abs(jd1 - jd0))
        jd, k1 = jd0, self._derivative(jd0, y)
        while (jd1 - jd) * direction > 1e-9:
            if abs(h) > abs(jd1 - jd):
                h = jd1 - jd
            ks = [k1]
            for stage in range(1, 7):
                weights = _DP_A[stage]
                yi = tuple(y[i] + h * sum(w * k[i] for w, k in zip(weights, ks)) for i in range(6))
                ks.append(self._derivative(jd + _DP_C[stage] * h, yi))
            # yi from the last stage is the fifth-order solution (first same as last).
            err = [h * sum(w * k[i] for w, k in zip(_DP_E, ks)) for i in range(6)]
            ratio = max(sqrt(sum(c * c for c in err[:3])) / sqrt(sum(c * c for c in yi[:3])),
                        sqrt(sum(c * c for c in err[3:])) / sqrt(sum(c * c for c in yi[3:]))) / TOLERANCE
            self.steps += 1
            if ratio <= 1:
                jd, y, k1 = (jd1 if abs(jd1 - jd - h) < 1e-9 else jd + h), yi, ks[6]
                self._keep(jd, y)
            h *= min(4.0, max(0.2, 0.9 * (ratio or 1e-10) ** -0.2))
        return y

    def _barycentric(self, jd):
        if jd not in self.states:
            if abs(jd - self.epoch) > MAX_SPAN_DAYS:
                raise ValueError(f"{abs(jd - self.epoch) / 365.25:.0f} years from the orbit epoch; "
                                 "the perturbed model integrates up to 100 years")
            i = bisect_right(self.times, jd)
            # Start from the nearest kept state on the side of the epoch, so a step
            # never has to cross back over ground already covered.
            candidates = [t for t in self.times[max(0, i - 1): i + 1]]
            start = min(candidates, key=lambda t: abs(t - jd))
            # The last step can stop a hair short of jd; the state is kept under jd itself.
            self._keep(jd, self._integrate(start, self.states[start], jd))
        return self.states[jd]

    def state(self, jd):
        """(position, velocity) at a TT Julian date, heliocentric J2000 equatorial."""
        y = self._barycentric(jd)
        if not self.perturbed:
            return y[:3], y[3:]
        sun_r, sun_v = _sun_barycentric_state(jd)
        return (tuple(a - b for a, b in zip(y[:3], sun_r)), tuple(a - b for a, b in zip(y[3:], sun_v)))

    def heliocentric(self, jd):
        """Position (au) at a TT Julian date, heliocentric J2000 equatorial."""
        y = self._barycentric(jd)
        if not self.perturbed:
            return y[:3]
        return tuple(a - b for a, b in zip(y[:3], sun_barycentric(jd)))

    def position(self, obs):
        """Astrometric RA, Dec (deg), observer distance and heliocentric distance (au),
        with the body moved back along its path for light time."""
        jd, (ox, oy, oz) = obs
        r, v = self.state(jd)
        k = -self.mu / sum(c * c for c in r) ** 1.5
        delay = 0.0
        for _ in range(6):
            x, y, z = (r[i] - v[i] * delay + 0.5 * k * r[i] * delay * delay for i in range(3))
            dx, dy, dz = x - ox, y - oy, z - oz
            distance = hypot(dx, dy, dz)
            updated = distance * LIGHT_DAYS_AU
            if abs(updated - delay) < 1e-10:
                break
            delay = updated
        return (degrees(atan2(dy, dx)) % 360, degrees(atan2(dz, hypot(dx, dy))),
                distance, hypot(x, y, z))


_TRAJECTORIES = OrderedDict()
_ELEMENT_KEYS = ("epoch_jd", "a_au", "e", "i_deg", "node_deg", "peri_deg", "ma_deg", "tp_jd", "period_days")


def trajectory(orb):
    """The cached perturbed Trajectory for an orbit, keyed by its elements."""
    key = tuple(orb[k] for k in _ELEMENT_KEYS)
    found = _TRAJECTORIES.get(key)
    if found is None:
        found = _TRAJECTORIES[key] = Trajectory(orb)
        if len(_TRAJECTORIES) > 256:
            _TRAJECTORIES.popitem(last=False)
    else:
        _TRAJECTORIES.move_to_end(key)
    return found


def heliocentric(orb, jd):
    """Heliocentric J2000 equatorial position (au) at a TT Julian date: perturbed within
    MAX_SPAN_DAYS of the epoch, two-body beyond."""
    if perturbed_span(orb, jd):
        return trajectory(orb).heliocentric(jd)
    return kepler_heliocentric(orb, jd)


def position(orb, obs):
    """Astrometric RA, Dec (deg), observer distance and heliocentric distance (au): perturbed
    within MAX_SPAN_DAYS of the epoch, two-body beyond."""
    if perturbed_span(orb, obs[0]):
        return trajectory(orb).position(obs)
    return kepler_position(orb, obs)
