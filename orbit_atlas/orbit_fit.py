"""Orbit fit by differential correction: does an orbit pass through a set of observations?

  python -m orbit_atlas.orbit_fit "2025 NQ549" t830011
  python -m orbit_atlas.orbit_fit '{"epoch_jd":2460862.0,...}' RL00js0 --sigma 0.2
  python -m orbit_atlas.orbit_fit Arrokoth --mpc80 lines.txt

The six unknowns are the heliocentric J2000 equatorial position and velocity at the orbit
epoch. Each observation is predicted from its own station with the perturbed model in
orbit_atlas/ephemeris.py (Sun, planets, light time); the partial derivatives are numerical, the
corrections weighted least squares, iterated to convergence. Standard library only.

A catalog orbit is anchored by pseudo-observations: positions the catalog orbit itself gives
across its observed arc, seen from the geocenter, weighted so that they alone determine the
semimajor axis as well as the catalog says it is known (sigma_a_au, or the condition code's
equivalent). The catalog does not store the real observations of known objects, so this is how
"catalog object plus new tracklets" keeps what the catalog orbit already knows. An orbit with a
covariance (a fit_orbit result) is anchored by that covariance instead. Supplied elements with
neither are fitted to the observations alone. Leads are never official linkages.
"""

import argparse
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from math import exp, hypot, log, sqrt, tau

from orbit_atlas import ephemeris as eph
from orbit_atlas import itf_index as itf

SIGMA_ARCSEC = 0.5          # default astrometric uncertainty per coordinate
PSEUDO_COUNT = 30           # pseudo-observations across a catalog orbit's arc
REJECT_P = 0.0027           # 3 sigma for the whole set: with n observations, each is tested at REJECT_P / n
RESTORE_P = 0.01            # a rejected observation comes back above RESTORE_P / n
MAX_ITERATIONS = 25
MAX_REJECTION_ROUNDS = 12
STEP = 1e-6                 # relative size of the state changes for numerical partials
FIT_P_LIMIT = 0.0027        # chi-square probability below this (3 sigma) means the data disagree
GAUSS = 0.01720209895
COVARIANCE_BASIS = ("heliocentric J2000 equatorial position (au) and velocity (au/day) at epoch_jd: "
                    "x, y, z, vx, vy, vz")


# ---------------------------------------------------------------- small linear algebra

def _eigh(matrix):
    """Eigenvalues and eigenvectors (as columns) of a small symmetric matrix: cyclic Jacobi."""
    n = len(matrix)
    a = [list(map(float, row)) for row in matrix]
    v = [[float(i == j) for j in range(n)] for i in range(n)]
    for _ in range(100):
        off = sum(a[i][j] ** 2 for i in range(n) for j in range(i + 1, n))
        if off <= 1e-32 * sum(a[i][i] ** 2 for i in range(n)) or off == 0:
            break
        for p in range(n):
            for q in range(p + 1, n):
                if a[p][q] == 0:
                    continue
                theta = (a[q][q] - a[p][p]) / (2 * a[p][q])
                t = (1.0 if theta >= 0 else -1.0) / (abs(theta) + sqrt(theta * theta + 1))
                c = 1 / sqrt(t * t + 1)
                s = t * c
                for k in range(n):
                    akp, akq = a[k][p], a[k][q]
                    a[k][p], a[k][q] = c * akp - s * akq, s * akp + c * akq
                for k in range(n):
                    apk, aqk = a[p][k], a[q][k]
                    a[p][k], a[q][k] = c * apk - s * aqk, s * apk + c * aqk
                for k in range(n):
                    vkp, vkq = v[k][p], v[k][q]
                    v[k][p], v[k][q] = c * vkp - s * vkq, s * vkp + c * vkq
    return [a[i][i] for i in range(n)], v


def _scaled_inverse(matrix, cutoff=1e-14):
    """Inverse of a symmetric positive semi-definite matrix, with its diagonal scaled to 1 first;
    directions with eigenvalues below cutoff (relative) are dropped. Returns (inverse, dropped)."""
    n = len(matrix)
    d = [sqrt(matrix[i][i]) if matrix[i][i] > 0 else 1.0 for i in range(n)]
    scaled = [[matrix[i][j] / (d[i] * d[j]) for j in range(n)] for i in range(n)]
    vals, vecs = _eigh(scaled)
    top = max(vals)
    keep = [k for k in range(n) if vals[k] > cutoff * top]
    inv = [[sum(vecs[i][k] * vecs[j][k] / vals[k] for k in keep) / (d[i] * d[j]) for j in range(n)]
           for i in range(n)]
    return inv, n - len(keep)


def _quad(vec, matrix):
    return sum(vec[i] * matrix[i][j] * vec[j] for i in range(len(vec)) for j in range(len(vec)))


def chi2_probability(chi2, dof):
    """Probability that a chi-square variable with an even number of degrees of freedom exceeds chi2."""
    if dof <= 0:
        return None
    half, term, total = chi2 / 2, 1.0, 1.0
    for i in range(1, dof // 2):
        term *= half / i
        total += term
        if term < 1e-17 * total:
            break
    if half > 700:  # exp underflows; the sum can still be large, so work in logs
        from math import log
        return exp(log(total) - half) if log(total) - half > -745 else 0.0
    return min(1.0, total * exp(-half))


# ---------------------------------------------------------------- observations

def _utc(us):
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=us)


def _iso(t):
    return t.isoformat().replace("+00:00", "Z")


def _items(observations):
    if observations is None:
        return []
    if isinstance(observations, (str, dict)):
        observations = [observations]
    out = []
    for item in observations:
        if isinstance(item, str):
            out.extend(line for line in item.replace("\r\n", "\n").split("\n") if line.strip())
        elif isinstance(item, dict):
            out.append(item)
        else:
            raise ValueError("Each observation is an MPC 80-column line, an ITF tracklet id or an "
                             "itf_path_search lead.")
    return out


def _itf_rows(ref, db):
    """ITF observations for a tracklet reference: 'id', 'STATION:id', or a lead object."""
    window = None
    if isinstance(ref, dict):
        tracklet = str(ref.get("tracklet") or "").strip()
        station = str(ref.get("station") or "").strip().upper()
        bounds = [ref.get("tracklet_first_utc") or ref.get("utc"), ref.get("tracklet_last_utc") or ref.get("utc")]
        if all(bounds):
            try:
                lo, hi = (datetime.fromisoformat(str(b).replace("Z", "+00:00")) for b in bounds)
                window = (itf.utc_us(lo - timedelta(hours=1)), itf.utc_us(hi + timedelta(hours=1)))
            except ValueError:
                raise ValueError(f"Could not read the times of lead {ref!r}.") from None
    else:
        station, _, tracklet = str(ref).strip().rpartition(":")
        station = station.strip().upper()
        tracklet = tracklet.strip()
    if not tracklet:
        raise ValueError(f"No tracklet id in {ref!r}.")
    stations = [station] if station else list(eph.observatories())
    rows = []
    for code in stations:
        sql = "SELECT station, tracklet, utc_us, ra, dec, raw FROM obs WHERE station=? AND tracklet=?"
        args = [code, tracklet]
        if window:
            sql += " AND utc_us BETWEEN ? AND ?"
            args += list(window)
        rows += db.execute(sql + " ORDER BY utc_us", args).fetchall()
    if not rows:
        raise ValueError(f"The local ITF index has no tracklet {tracklet!r}"
                         + (f" from station {station}" if station else "") + ".")
    found = sorted({r["station"] for r in rows})
    if len(found) > 1:
        raise ValueError(f"Tracklet id {tracklet!r} occurs at several stations ({', '.join(found)}). "
                         f"Name one, as in {found[0]}:{tracklet}, or pass the itf_path_search lead itself.")
    return rows


def _observer(t, station, label):
    try:
        return eph.observer(t, station)
    except ValueError as exc:
        raise ValueError(f"Observation {label} at {_iso(t)}: {exc}") from None


def mpc80_line(ra_deg, dec_deg, utc, station, name="synthetic"):
    """An MPC 80-column optical line for a position: RA to 0.001 s, Dec to 0.01 arcsec, time to
    1e-6 day. For tests and for turning predictions into fit_orbit input."""
    t = utc if isinstance(utc, datetime) else eph.parse_utc(utc)
    midnight = t.replace(hour=0, minute=0, second=0, microsecond=0)
    units = round((t - midnight).total_seconds() / 0.0864)  # millionths of a day
    if units >= 1_000_000:
        midnight, units = midnight + timedelta(days=1), 0
    ms = round((ra_deg % 360) / 15 * 3_600_000) % 86_400_000
    cs = round(abs(dec_deg) * 360_000)
    text = (f"{name[:12]:>12}  C{midnight.year:04d} {midnight.month:02d} {midnight.day:02d}.{units:06d}"
            f"{ms // 3_600_000:02d} {ms // 60_000 % 60:02d} {ms % 60_000 / 1000:06.3f}"
            f"{'-' if dec_deg < 0 else '+'}{cs // 360_000:02d} {cs // 6000 % 60:02d} {cs % 6000 / 100:05.2f}"
            f"{'':21}{station.strip().upper():>3}")
    if len(text) != 80:
        raise ValueError(f"Could not format an 80-column line for {name!r} at {station!r}.")
    return text


def read_observations(observations, sigma):
    """Observation records from MPC 80-column lines and ITF tracklet references, and the ITF
    snapshot used (None when no tracklet was read)."""
    items = _items(observations)
    if not items:
        raise ValueError("Supply observations: MPC 80-column lines, ITF tracklet ids, or "
                         "itf_path_search leads.")
    records, seen, meta, refs = [], set(), None, []
    for n, item in enumerate(items, 1):
        if isinstance(item, str) and len(item.rstrip("\r\n")) >= 30:
            line = item.rstrip("\r\n")
            raw = line.encode("ascii", "replace")
            parsed = itf.parse(n, raw) if len(raw) == 80 else None
            if parsed is None:
                if len(raw) == 80 and raw[14:15] in (b"s", b"v", b"r", b"R"):
                    raise ValueError(f"Line {n} is the second line of a spacecraft, roving-observer or radar "
                                     "record; these observations cannot be used here.")
                raise ValueError(f"Line {n} is not an MPC 80-column optical observation (each line must be "
                                 f"exactly 80 characters): {line!r}")
            _, tracklet, station, us, ra, dec, _, _ = parsed
            records.append({"source": "mpc80", "tracklet": tracklet or None, "station": station,
                            "us": us, "ra": ra, "dec": dec, "raw": line})
        else:
            refs.append(item)
    if refs:
        path = itf.location()
        if not path.is_file():
            raise ValueError("ITF tracklets need the local ITF index, which is not installed. Build it with "
                             "python -m orbit_atlas.itf_index, or pass the MPC 80-column lines instead.")
        with closing(itf.connect(path)) as db:
            meta = itf.metadata(db)
            for ref in refs:
                for r in _itf_rows(ref, db):
                    records.append({"source": "itf", "tracklet": r["tracklet"], "station": r["station"],
                                    "us": r["utc_us"], "ra": r["ra"], "dec": r["dec"],
                                    "raw": r["raw"].decode("ascii", "replace")})
    out = []
    for r in records:
        key = (r["station"], r["us"], round(r["ra"], 6), round(r["dec"], 6))
        if key in seen:
            continue
        seen.add(key)
        t = _utc(r["us"])
        label = r["tracklet"] or f"from {r['station']}"
        out.append({**r, "utc": t, "sigma": sigma, "observer": _observer(t, r["station"], label)})
    out.sort(key=lambda r: r["us"])
    return out, meta


# ---------------------------------------------------------------- the model

def _predict(state, epoch, mu, observations):
    path = eph.Trajectory.from_state(epoch, state[:3], state[3:], mu)
    return [path.position(o["observer"])[:2] for o in observations]


def _steps(state):
    r = sqrt(sum(x * x for x in state[:3]))
    v = sqrt(sum(x * x for x in state[3:]))
    return [STEP * (r if k < 3 else v) for k in range(6)]


def _partials(state, epoch, mu, observations, base=None):
    """Columns d(east, north)/d(state_k) in arcsec per unit, flattened per observation.
    Forward differences from base when it is given, central differences otherwise."""
    cols = []
    for k, h in enumerate(_steps(state)):
        plus = list(state)
        plus[k] += h
        up = _predict(plus, epoch, mu, observations)
        if base is None:
            minus = list(state)
            minus[k] -= h
            down = _predict(minus, epoch, mu, observations)
            pairs, width = zip(down, up), 2 * h
        else:
            pairs, width = zip(base, up), h
        col = []
        for a, b in pairs:
            e, n = eph.offset(a, b)
            col += [e / width, n / width]
        cols.append(col)
    return cols


def _residuals(observations, predicted):
    out = []
    for o, p in zip(observations, predicted):
        out += list(eph.offset(p, (o["ra"], o["dec"])))  # observed minus computed, east and north
    return out


def _chi2(observations, active, res, state, prior):
    total = sum((res[2 * i] ** 2 + res[2 * i + 1] ** 2) / observations[i]["sigma"] ** 2 for i in active)
    if prior:
        x0, inverse = prior
        total += _quad([a - b for a, b in zip(state, x0)], inverse)
    return total


def _normal(observations, active, cols, res, state, prior):
    n = [[0.0] * 6 for _ in range(6)]
    g = [0.0] * 6
    for i in active:
        w = 1 / observations[i]["sigma"] ** 2
        for c in (2 * i, 2 * i + 1):
            for k in range(6):
                jk = cols[k][c] * w
                g[k] += jk * res[c]
                row = n[k]
                for m in range(k, 6):
                    row[m] += jk * cols[m][c]
    for k in range(6):
        for m in range(k):
            n[k][m] = n[m][k]
    if prior:
        x0, inverse = prior
        diff = [a - b for a, b in zip(x0, state)]
        for k in range(6):
            g[k] += sum(inverse[k][m] * diff[m] for m in range(6))
            for m in range(6):
                n[k][m] += inverse[k][m]
    return n, g


def _solve(state, epoch, mu, observations, active, prior):
    """Damped Gauss-Newton from state. Returns (state, predicted, chi2, iterations, converged)."""
    predicted = _predict(state, epoch, mu, observations)
    res = _residuals(observations, predicted)
    chi2 = _chi2(observations, active, res, state, prior)
    damping = 0.0
    for iteration in range(1, MAX_ITERATIONS + 1):
        cols = _partials(state, epoch, mu, observations, predicted)
        n, g = _normal(observations, active, cols, res, state, prior)
        d = [sqrt(n[k][k]) if n[k][k] > 0 else 1.0 for k in range(6)]
        scaled = [[n[i][j] / (d[i] * d[j]) for j in range(6)] for i in range(6)]
        vals, vecs = _eigh(scaled)
        top = max(vals)
        gs = [g[k] / d[k] for k in range(6)]
        improved = False
        for _ in range(12):
            step = [0.0] * 6
            for k in range(6):
                if vals[k] <= 1e-14 * top:
                    continue
                along = sum(vecs[i][k] * gs[i] for i in range(6)) / (vals[k] + damping * top)
                for i in range(6):
                    step[i] += vecs[i][k] * along
            trial = [x + s / dk for x, s, dk in zip(state, step, d)]
            try:
                trial_pred = _predict(trial, epoch, mu, observations)
            except (ValueError, ArithmeticError, OverflowError):
                damping = max(1e-6, damping * 10)
                continue
            trial_res = _residuals(observations, trial_pred)
            trial_chi2 = _chi2(observations, active, trial_res, trial, prior)
            if trial_chi2 <= chi2 * (1 + 1e-12) + 1e-12:
                improved = True
                change = chi2 - trial_chi2
                state, predicted, res, chi2 = trial, trial_pred, trial_res, trial_chi2
                damping = damping / 10 if damping > 1e-6 else 0.0
                small = sqrt(sum(s * s for s in step)) < 1e-9
                if change <= 1e-8 * max(chi2, 1.0) or small:
                    return state, predicted, chi2, iteration, True
                break
            damping = max(1e-6, damping * 10)
        if not improved:
            # No step lowers chi-square any further: the minimum has been reached.
            return state, predicted, chi2, iteration, True
    return state, predicted, chi2, MAX_ITERATIONS, False


def _covariance(state, epoch, mu, observations, active, prior):
    cols = _partials(state, epoch, mu, observations)
    res = [0.0] * (2 * len(observations))
    n, _ = _normal(observations, active, cols, res, state, prior)
    return _scaled_inverse(n)


# ---------------------------------------------------------------- the catalog anchor

def _date_utc(text, end=False):
    t = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
    return t + timedelta(days=1) if end else t


def _pseudo_times(orb):
    """Times across the catalog arc, preferring those when the object stood at least 90 degrees
    from the Sun (as real observations do)."""
    from orbit_atlas.orbit_tools import solar_elongation
    first = _date_utc(orb["first_obs"])
    last = _date_utc(orb["last_obs"], end=True)
    first = max(first, datetime(1972, 1, 2, tzinfo=timezone.utc))
    last = min(last, datetime(2099, 12, 30, tzinfo=timezone.utc))
    if last <= first:
        return []
    span = (last - first).total_seconds()
    candidates = [first + timedelta(seconds=span * i / 399) for i in range(400)]
    kept = {60: [], 90: []}
    for t in candidates:
        obs = eph.observer(t)
        ra, dec, _, _ = eph.position(orb, obs)
        elong = solar_elongation(ra, dec, obs)
        for limit in kept:
            if elong >= limit:
                kept[limit].append(t)
    pool = next((kept[k] for k in (90, 60) if len(kept[k]) >= PSEUDO_COUNT), candidates)
    if len(pool) <= PSEUDO_COUNT:
        return pool
    return [pool[round(i * (len(pool) - 1) / (PSEUDO_COUNT - 1))] for i in range(PSEUDO_COUNT)]


def _target_sigma_a(orb):
    """(1-sigma semimajor-axis uncertainty in au, description) from the catalog, or (None, why)."""
    q = orb.get("quality") or {}
    if q.get("sigma_a_au"):
        return q["sigma_a_au"], f"sigma_a_au {q['sigma_a_au']:.3g} AU"
    code = str(q.get("condition_code") or "")
    if code.isdigit():
        # reliability(): condition code U means a 3-sigma runoff of 648000^((U-0.5)/9) arcsec per
        # decade along the orbit, and a runoff rate is 1.5 * (sigma_a / a) * mean motion.
        drift = 648000 ** ((int(code) - 0.5) / 9) / 10 / 3  # 1 sigma, arcsec per year
        motion = 360 * 3600 / (orb["period_days"] / 365.25)  # arcsec per year
        sigma_a = drift / (1.5 * motion) * orb["a_au"]
        return sigma_a, f"condition code {code} (equivalent sigma_a about {sigma_a:.3g} AU)"
    return None, "the catalog gives no sigma_a_au or condition code for this orbit"


def _sigma_a(state, covariance, mu):
    """1-sigma semimajor axis (au) from a state covariance: 1/a = 2/r - v^2/mu."""
    r = sqrt(sum(x * x for x in state[:3]))
    v2 = sum(x * x for x in state[3:])
    a = 1 / (2 / r - v2 / mu)
    grad = [2 * a * a * x / r ** 3 for x in state[:3]] + [2 * a * a * x / mu for x in state[3:]]
    return sqrt(max(0.0, _quad(grad, covariance)))


def _anchor(orb, state, epoch, mu):
    """Pseudo-observations from the catalog orbit, or (None, reason)."""
    if not orb.get("first_obs") or not orb.get("last_obs"):
        return None, "the catalog gives no observation dates for this orbit"
    target, how = _target_sigma_a(orb)
    if target is None:
        return None, how
    times = _pseudo_times(orb)
    if len(times) < 3:
        return None, "the catalog arc falls outside 1972 to 2099, where Earth positions are available"
    pseudo = []
    for t in times:
        obs = eph.observer(t)
        ra, dec, _, _ = eph.position(orb, obs)
        pseudo.append({"source": "pseudo", "tracklet": None, "station": "500", "utc": t, "ra": ra,
                       "dec": dec, "sigma": 1.0, "observer": obs})
    active = range(len(pseudo))
    covariance, _ = _covariance(state, epoch, mu, pseudo, active, None)
    unit = _sigma_a(state, covariance, mu)
    sigma = max(target / unit, 1e-4) if unit > 0 else 1.0
    for p in pseudo:
        p["sigma"] = sigma
    info = {"pseudo_observations": len(pseudo), "arc": [orb["first_obs"], orb["last_obs"]],
            "sigma_arcsec": float(f"{sigma:.4g}"), "calibrated_to": how,
            "note": ("Positions the catalog orbit gives across its observed arc, seen from the geocenter. "
                     "Their uncertainty is set so that they alone determine the semimajor axis as well as "
                     "the catalog says it is known; they stand in for the catalog's own observations, "
                     "which the catalog does not store.")}
    return (pseudo, info), None


# ---------------------------------------------------------------- the result

def _night(o):
    """Observations of one tracklet on one night share a key."""
    return o["station"], o["tracklet"] or o["us"], o["us"] // itf.MICRODAY


def _limit(p, n):
    """Chi-square (2 degrees of freedom) that one of n good observations exceeds with probability p
    in all: the survival function is exp(-x / 2), split over n tests."""
    return -2 * log(p / max(1, n))


def _rejecting_fit(every, new, state, epoch, mu, prior, anchored):
    """Fit, then reject outliers among the new observations (indexes in new) until none is left
    beyond the 3-sigma limit for the whole set (_limit). A fixed 3-sigma limit per observation
    would reject a good observation from 16 about 4% of the time. Each round tries removing each tracklet-night that holds an outlier, and
    the single worst observation, and keeps whichever leaves the most probable fit: rejecting the
    worst observation first can throw out the right tracklet when two alternatives pull against
    each other. A rejected observation comes back once it falls back below the 1% limit."""
    def run(rejected, start):
        active = [i for i in range(len(every)) if i not in rejected]
        s, predicted, chi2, iterations, converged = _solve(start, epoch, mu, every, active, prior)
        res = _residuals(every, predicted)
        norm = {i: (res[2 * i] ** 2 + res[2 * i + 1] ** 2) / every[i]["sigma"] ** 2 for i in new}
        return {"state": s, "predicted": predicted, "chi2": chi2, "iterations": iterations,
                "converged": converged, "res": res, "norm": norm, "rejected": set(rejected)}

    def score(fit):
        dof = 2 * (len(new) - len(fit["rejected"])) - (0 if anchored else 6)
        p = chi2_probability(fit["chi2"], dof)
        return (-1.0 if p is None else p, -len(fit["rejected"]))

    reject, restore = _limit(REJECT_P, len(new)), _limit(RESTORE_P, len(new))
    fit = run(set(), state)
    for _ in range(MAX_REJECTION_ROUNDS):
        back = {i for i in fit["rejected"] if fit["norm"][i] < restore}
        if back:
            fit = run(fit["rejected"] - back, fit["state"])
            continue
        outliers = [i for i in new if i not in fit["rejected"] and fit["norm"][i] > reject]
        if not outliers:
            break
        options = []
        for key in dict.fromkeys(_night(every[i]) for i in outliers):
            options.append(frozenset(i for i in new if i not in fit["rejected"] and _night(every[i]) == key))
        options.append(frozenset([max(outliers, key=lambda i: fit["norm"][i])]))
        trials = []
        for members in dict.fromkeys(options):
            left = len(new) - len(fit["rejected"]) - len(members)
            if not anchored and left < 4:
                continue  # fewer than 8 measurements cannot test six unknowns
            trials.append(run(fit["rejected"] | members, fit["state"]))
        if not trials:
            break
        fit = max(trials, key=score)
    return fit


def _element_sigmas(state, epoch, covariance, mu):
    base = eph.elements_from_state(epoch, state[:3], state[3:], mu)
    keys = ("a_au", "e", "i_deg", "node_deg", "peri_deg", "ma_deg")
    cols = []
    for k, h in enumerate(_steps(state)):
        plus, minus = list(state), list(state)
        plus[k] += h
        minus[k] -= h
        up = eph.elements_from_state(epoch, plus[:3], plus[3:], mu)
        down = eph.elements_from_state(epoch, minus[:3], minus[3:], mu)
        col = []
        for key in keys:
            diff = up[key] - down[key]
            if key.endswith("_deg") and key != "i_deg":
                diff = (diff + 180) % 360 - 180
            col.append(diff / (2 * h))
        cols.append(col)
    out = {}
    for j, key in enumerate(keys):
        grad = [cols[k][j] for k in range(6)]
        out[key] = float(f"{sqrt(max(0.0, _quad(grad, covariance))):.3g}")
    return base, out


def sky_sigma(orb, jd_utc):
    """1-sigma major axis (arcsec) of the geocentric sky position at a UTC Julian date, from the
    state covariance carried by a fitted orbit."""
    covariance = orb["covariance"]
    jd, r, v = eph.state_from_elements(orb)
    mu = (tau / orb["period_days"]) ** 2 * orb["a_au"] ** 3
    t = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(days=jd_utc - 2440587.5)
    obs = [{"observer": eph.observer(t)}]
    cols = _partials(list(r) + list(v), jd, mu, obs)
    p = [[cols[k][axis] for k in range(6)] for axis in (0, 1)]
    s = [[_quad_pair(p[a], p[b], covariance) for b in (0, 1)] for a in (0, 1)]
    half = (s[0][0] + s[1][1]) / 2
    return sqrt(half + sqrt(max(0.0, ((s[0][0] - s[1][1]) / 2) ** 2 + s[0][1] ** 2)))


def _quad_pair(u, w, matrix):
    return sum(u[i] * matrix[i][j] * w[j] for i in range(6) for j in range(6))


def _count(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _label(record):
    return record["tracklet"] or f"{record['station']} {_iso(record['utc'])[:10]}"


def _names(records):
    names = list(dict.fromkeys(_label(r) for r in records))
    return ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")


def _tracklets(rows, kept_fit):
    """One entry per tracklet (or station and night for MPC lines without one), in input order.
    result is rejected when all its observations were rejected, partly rejected when some were,
    and otherwise fits when the kept observations fit, or does not fit when they do not."""
    groups = {}
    for row in rows:
        key = (row["station"], row["tracklet"] or row["utc"][:10])
        groups.setdefault(key, []).append(row)
    out = []
    for (station, name), members in groups.items():
        dropped = sum(r["rejected"] for r in members)
        result = ("rejected" if dropped == len(members) else "partly rejected" if dropped else
                  "fits" if kept_fit else "does not fit")
        out.append({"tracklet": members[0]["tracklet"], "station": station,
                    "night": None if members[0]["tracklet"] else name,
                    "observations": len(members), "rejected": dropped,
                    "largest_residual_sigma": max(r["residual_sigma"] for r in members), "result": result})
    return out


def fit_orbit(orbit, observations, sigma_arcsec: float = SIGMA_ARCSEC, anchor: bool = True) -> dict:
    """Fit an orbit to observations by differential correction and say whether they fit.

    orbit is a catalog designation or JSON elements, as for predict_orbit, and is the starting
    point. observations is a list (or newline-separated text) of MPC 80-column lines, ITF
    tracklet ids ('t830011' or 'T09:t830011') and itf_path_search lead objects. sigma_arcsec is
    the astrometric uncertainty per coordinate given to every observation. A catalog orbit is
    anchored by pseudo-observations across its observed arc (anchor=False fits the observations
    alone); an orbit carrying a covariance from an earlier fit is anchored by that covariance.

    Observations whose residual lies beyond 3 sigma for the whole set (each of n observations
    tested at probability 0.0027 / n) are rejected, a tracklet-night or a single observation at a
    time, whichever leaves the more probable fit, and the fit repeated. verdict is "fits" when
    the fit converged, no observation was rejected and the chi-square test passes at 3 sigma;
    "partly fits" when some observations were rejected and the rest pass it (as when same-night
    alternatives are passed together and one is the object); otherwise "does not fit". summary
    says why in one sentence, and tracklets gives the result for each tracklet. orbit in the
    result carries the fitted elements and their covariance, and can be passed to predict_orbit,
    itf_path_search, sky_match or fit_orbit."""
    from orbit_atlas.orbit_tools import _summary, parse_orbit

    sigma = float(sigma_arcsec)
    if not 0.001 <= sigma <= 60:
        raise ValueError("sigma_arcsec must be between 0.001 and 60.")
    start = parse_orbit(orbit)
    records, itf_meta = read_observations(observations, sigma)
    epoch = start["epoch_jd"]
    mu = eph.GM_SUN
    gaussian = dict(start, period_days=tau / (GAUSS / start["a_au"] ** 1.5))
    _, r0, v0 = eph.state_from_elements(gaussian)
    state0 = list(r0) + list(v0)
    years = max(abs(eph.tt_jd(r["utc"]) - epoch) for r in records) / 365.25
    if years > 100:
        raise ValueError(f"An observation lies {years:.0f} years from the orbit epoch; the model integrates "
                         "up to 100 years.")

    notes, prior, anchor_info, pseudo = [], None, None, []
    if not anchor:
        notes.append("anchor=False: the starting orbit only seeds the fit; nothing holds it to the catalog arc.")
    elif start.get("covariance") is not None:
        prior = (state0, _scaled_inverse(start["covariance"])[0])
        anchor_info = {"covariance": "the covariance supplied with the orbit, as a prior on the state"}
    elif start.get("id") is not None:
        made, why = _anchor(start, state0, epoch, mu)
        if made:
            pseudo, anchor_info = made
        else:
            notes.append(f"Not anchored to the catalog arc: {why}. The observations alone determine the fit.")
    else:
        notes.append("A supplied orbit without a covariance has no uncertainty to anchor it, so the "
                     "observations alone determine the fit; the elements only seed it.")

    every = pseudo + records
    new = list(range(len(pseudo), len(every)))
    anchored = bool(pseudo) or prior is not None
    fit = _rejecting_fit(every, new, state0, epoch, mu, prior, anchored)
    state, predicted, chi2 = fit["state"], fit["predicted"], fit["chi2"]
    iterations, converged, res, norm, rejected = (fit[k] for k in ("iterations", "converged", "res", "norm",
                                                                   "rejected"))

    active = [i for i in range(len(every)) if i not in rejected]
    covariance, dropped = _covariance(state, epoch, mu, every, active, prior)
    accepted = [i for i in new if i not in rejected]
    dof = 2 * len(accepted) - (0 if anchored else 6)
    probability = chi2_probability(chi2, dof)
    scale = max(1.0, chi2 / dof) if dof > 0 else 1.0
    covariance = [[c * scale for c in row] for row in covariance]

    try:
        elements, sigmas = _element_sigmas(state, epoch, covariance, mu)
    except ValueError:
        elements, sigmas = None, None
        notes.append("The best fit is unbound (eccentricity 1 or more), so it has no elements here; a bound "
                     "orbit fits these observations worse still.")

    rms = (sqrt(sum(res[2 * i] ** 2 + res[2 * i + 1] ** 2 for i in accepted) / (2 * len(accepted)))
           if accepted else None)
    rows = []
    for i in new:
        o = every[i]
        rows.append({"source": o["source"], "tracklet": o["tracklet"], "station": o["station"],
                     "utc": _iso(o["utc"]), "ra_deg": o["ra"], "dec_deg": o["dec"],
                     "residual_ra_arcsec": round(res[2 * i], 4), "residual_dec_arcsec": round(res[2 * i + 1], 4),
                     "residual_sigma": round(sqrt(norm[i]), 3), "rejected": i in rejected})
    bad = [every[i] for i in new if i in rejected]

    if anchor_info is not None and pseudo:
        strain = [hypot(res[2 * i], res[2 * i + 1]) for i in range(len(pseudo))]
        anchor_info["largest_shift_arcsec"] = round(max(strain), 4)
        anchor_info["shift_note"] = ("How far the fitted orbit moved from the catalog orbit at the "
                                     "pseudo-observations; compare with sigma_arcsec.")

    first = min(o["utc"] for o in records)
    last = max(o["utc"] for o in records)
    arc_first = min([d for d in (start.get("first_obs"), first.date().isoformat()) if d])
    arc_last = max([d for d in (start.get("last_obs"), last.date().isoformat()) if d])
    fitted = None
    if elements is not None:
        fitted = {"label": f"{start.get('label') or 'orbit'} (fit_orbit)",
                  **{k: elements[k] for k in ("epoch_jd", "a_au", "e", "i_deg", "node_deg", "peri_deg", "ma_deg")},
                  "arc": [arc_first, arc_last],
                  "covariance": {"basis": COVARIANCE_BASIS, "matrix": covariance}}

    count = len(new)
    good = [every[i] for i in accepted]
    passes = probability is None or probability >= FIT_P_LIMIT
    where = (" of an orbit that still keeps the catalog arc within its uncertainty" if pseudo else
             " of an orbit consistent with its prior covariance" if prior else " of the fitted orbit")
    test = (f", but {2 * len(good)} measurements cannot overdetermine 6 unknowns, so any orbit through them "
            "would fit" if probability is None else f" (chi-square probability {probability:.2g})")
    if bad:
        worst = max(hypot(res[2 * i], res[2 * i + 1]) for i in new if i in rejected)
        beyond = (f"lie beyond 3 sigma (for {_count(count, 'observation')}) of the best orbit"
                  f"{' that keeps the catalog arc' if anchored else ''}, up to {worst:.3g} arcsec away, "
                  "and were rejected")
    if not converged:
        verdict = "does not fit"
        summary = (f"does not fit: the fit did not converge in {MAX_ITERATIONS} iterations, so these "
                   "observations and this orbit could not be reconciled.")
    elif bad and good and passes:
        verdict = "partly fits"
        summary = (f"partly fits: {len(good)} of {_count(count, 'observation')} ({_names(good)}) lie within "
                   f"{rms:.2g} arcsec RMS{where}{test}; the other {len(bad)} ({_names(bad)}) {beyond}.")
    elif bad:
        verdict = "does not fit"
        summary = f"does not fit: {len(bad)} of {_count(count, 'observation')} ({_names(bad)}) {beyond}"
        summary += (f"; the other {len(good)} ({_names(good)}) still fail the chi-square test "
                    f"(probability {probability:.2g})." if good else ".")
    elif not passes:
        verdict = "does not fit"
        summary = (f"does not fit: no observation is an outlier on its own, but together they pull the orbit "
                   f"further than {'the catalog arc allows' if anchored else 'their uncertainty allows'} "
                   f"(chi-square probability {probability:.2g}).")
    else:
        verdict = "fits"
        summary = (f"fits: all {_count(count, 'observation')} ({_names(records)}) lie within "
                   f"{rms:.2g} arcsec RMS{where}{test}.")
    if dropped:
        notes.append(f"{_count(dropped, 'direction')} of the six unknowns are not determined by these data; "
                     "the covariance leaves them out, so it understates the uncertainty.")
    if scale > 1:
        notes.append(f"The residuals are larger than sigma_arcsec allows (reduced chi-square {scale:.3g}), so the "
                     "covariance was scaled up by that factor.")

    out = {"verdict": verdict, "summary": summary, "rms_arcsec": None if rms is None else round(rms, 4),
           "rms_note": "Per coordinate, over the observations that were not rejected.",
           "observations": rows,
           "tracklets": _tracklets(rows, verdict != "does not fit"),
           "rejected": [f"{r['tracklet'] or r['station']} {_iso(r['utc'])}" for r in bad],
           "chi_square": {"value": round(chi2, 4), "degrees_of_freedom": dof,
                          "probability": None if probability is None else float(f"{probability:.3g}")},
           "sigma_arcsec": sigma, "orbit": fitted,
           "element_sigmas": sigmas, "starting_orbit": _summary(start),
           "anchor": anchor_info, "iterations": iterations, "converged": converged,
           "message": ("A fit that succeeds makes a lead likelier; it is not an official linkage. The fitted "
                       "orbit can be passed to predict_orbit, itf_path_search or sky_match, whose reliability "
                       "then comes from its covariance.")}
    if itf_meta:
        out["itf_snapshot"] = itf_meta  # as itf_path_search reports it: dates covered, download time
    if notes:
        out["notes"] = notes
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("orbit")
    p.add_argument("tracklets", nargs="*", help="ITF tracklet ids, or STATION:id")
    p.add_argument("--mpc80", help="file of MPC 80-column observation lines")
    p.add_argument("--sigma", type=float, default=SIGMA_ARCSEC)
    p.add_argument("--no-anchor", action="store_true")
    x = p.parse_args()
    observations = list(x.tracklets)
    if x.mpc80:
        with open(x.mpc80, encoding="ascii") as f:
            observations.append(f.read())
    print(json.dumps(fit_orbit(x.orbit, observations, x.sigma, not x.no_anchor), indent=2, default=str))


if __name__ == "__main__":
    main()
