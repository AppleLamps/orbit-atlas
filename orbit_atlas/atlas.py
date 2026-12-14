"""Read-only CLI, local web app and shared search layer. Standard library only."""

import argparse, calendar, inspect, json, sqlite3, re, traceback, webbrowser, math
from contextlib import closing
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parent
DATA = ROOT / "data"
WEB = PACKAGE / "web"
DB = DATA / "solar_system.sqlite"


def connect():
    if not DB.exists():
        from orbit_atlas.fetch import missing_message

        raise FileNotFoundError(missing_message())
    c = sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    c.execute("pragma query_only=on")
    c.execute("pragma trusted_schema=off")
    return c


def resolve(c, label):
    label = " ".join(str(label).strip().strip("()").split())
    if not label:
        return []
    if re.fullmatch(r"(spk|id):-?\d{1,18}", label, re.I):
        row = c.execute(
            "select id from objects where id=?", (int(label.split(":")[1]),)
        ).fetchone()
        if row and (label.lower().startswith("id:") or row[0] >= 1000000):
            return [row[0]]
    variants = {label}
    match = re.fullmatch(r"(\d{4}|[A-Z]\d{3})([a-zA-Z]{1,2}\d*(?:-[a-zA-Z]+)?)", label)
    if match:
        variants.add(" ".join(match.groups()))
    if label.upper().startswith("A/"):
        variants.add(label[2:])
    if label.isnumeric():
        variants.add(label.lstrip("0") or "0")
    found = sorted(
        {
            r[0]
            for a in variants
            for r in c.execute("select id from aliases where alias=?", (a,))
        }
    )
    if found:
        return found
    # "(136199) Eris" or "136199 Eris": a number and a name that must agree.
    match = re.fullmatch(r"(\d+)\)?\s+(\S.*)", label)
    if match:
        return sorted(set(resolve(c, match[1])) & set(resolve(c, match[2])))
    return []


def _has_table(c, name):
    return c.execute(
        "select 1 from sqlite_master where type='table' and name=?", (name,)
    ).fetchone() is not None


def duplicates_for(c, i):
    """Other records that may describe the same body (see duplicates.py)."""
    if not _has_table(c, "possible_duplicates"):
        return []
    return [
        dict(r)
        for r in c.execute(
            # dh_mag is this object's H minus the other's, from the objects themselves: the
            # stored v1.0.0 value has one sign for both directions of a pair.
            """select p.other_id as id, o.designation, o.name, p.evidence, p.tier,
            p.separation_arcsec, p.epoch_jd,
            case when s.h_mag is not null and o.h_mag is not null
                 then round(s.h_mag - o.h_mag, 2) end as dh_mag, p.note
            from possible_duplicates p join objects o on o.id=p.other_id join objects s on s.id=p.id
            where p.id=? order by p.tier, p.separation_arcsec nulls first, p.other_id""",
            (i,),
        )
    ]


def orbit_flags_for(c, i):
    if not _has_table(c, "orbit_flags"):
        return []
    flags = [
        dict(r)
        for r in c.execute(
            "select solution, flag, note from orbit_flags where id=? order by solution", (i,)
        )
    ]
    for flag in flags:
        flag["note"] = flag_note(flag["note"])
    return flags


def flag_note(text):
    """An orbit_flags note as shown to users. The v1.0.0 database ends these notes with a
    Sky Match remark that only fits TNOs."""
    return (text or "").replace(
        "Sky Match ignores this MPC orbit.",
        "Do not use this MPC solution. Sky Match skips it, and predictions use the JPL orbit.")


def record(c, i):
    r = c.execute("select * from catalog where id=?", (i,)).fetchone()
    if not r:
        return None
    out = dict(r)
    out["aliases"] = [
        x[0]
        for x in c.execute("select alias from aliases where id=? order by alias", (i,))
    ]
    m = c.execute("select * from mpc_orbits where id=?", (i,)).fetchone()
    if m:
        out["mpc_orbit"] = dict(m)
    extra = []
    for t in c.execute(
        "select * from other_orbits where id=? order by epoch_jd desc", (i,)
    ):
        v = dict(t)
        v["details"] = json.loads(v.pop("details_json"))
        extra.append(v)
    if extra:
        out["additional_orbits"] = extra
    duplicates = duplicates_for(c, i)
    if duplicates:
        out["possible_duplicates"] = duplicates
    flags = orbit_flags_for(c, i)
    if flags:
        out["orbit_flags"] = flags
    naif = [a.split(":", 1)[1] for a in out["aliases"] if a.lower().startswith("naif:")]
    if naif:
        out["naif_id"] = int(naif[0]) if naif[0].lstrip("-").isdigit() else naif[0]
    return _withhold_flagged(c, [out])[0]


_B62 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def unpack(label):
    """Unpack an MPC packed designation (K14M69U -> 2014 MU69, A0345 -> 100345,
    ~0000 -> 620000). Returns None for anything else."""
    s = str(label).strip()
    m = re.fullmatch(r"([IJK])(\d\d)([A-HJ-Y])([0-9A-Za-z])(\d)([A-HJ-Z])", s)
    if m:
        century = {"I": 18, "J": 19, "K": 20}[m[1]]
        cycle = _B62.index(m[4]) * 10 + int(m[5])
        return f"{century}{m[2]} {m[3]}{m[6]}{cycle or ''}"
    m = re.fullmatch(r"([A-Za-z])(\d{4})", s)
    if m:
        return str(_B62.index(m[1]) * 10000 + int(m[2]))
    m = re.fullmatch(r"~([0-9A-Za-z]{4})", s)
    if m:
        n = 0
        for ch in m[1]:
            n = n * 62 + _B62.index(ch)
        return str(620000 + n)
    return None


def snapshot_date():
    """UTC date the catalog's source files were downloaded."""
    with closing(connect()) as c:
        return c.execute("select date(max(downloaded_utc)) from provenance").fetchone()[0]


def lookup(name):
    with closing(connect()) as c:
        ids = resolve(c, name)
        unpacked = None if ids else unpack(name)
        if unpacked:
            ids = resolve(c, unpacked)
        out = {"matches": len(ids), "records": [record(c, i) for i in ids[:20]]}
        if unpacked and ids:
            out["unpacked_designation"] = unpacked
        return out


fields = "id designation name kind class source a_au e q_au aphelion_au i_deg h_mag diameter_km arc_days n_obs first_obs last_obs latest_obs condition_code period_days sigma_a_au sigma_q_au n_oppositions neo pha earth_moid_au".split()
numeric = set(
    "a_au e q_au aphelion_au i_deg h_mag diameter_km arc_days n_obs period_days sigma_a_au sigma_q_au n_oppositions earth_moid_au".split()
)
dates = {"first_obs", "last_obs", "latest_obs"}
DATE = re.compile(r"(-?\d{1,4})((?:-(?:\d\d|\?\?)){0,2})")


def _date_sql(column):
    """A text key that sorts dates in time order. Years before 1000 are stored
    unpadded ("962-04-02", "-43-07-23"), so the stored text does not sort."""
    cut = f"instr(substr({column},2)||'-','-')"
    return (f"(printf('%06d',cast(substr({column},1,{cut}) as integer)+100000)"
            f"||substr({column},{cut}+1))")


def _date_key(value):
    """The _date_sql key for a filter value: YYYY, YYYY-MM or YYYY-MM-DD."""
    match = DATE.fullmatch(str(value).strip())
    if not match:
        raise ValueError("Enter dates as YYYY-MM-DD")
    parts = [p for p in match[2].split("-") if p]
    if parts and parts[0].isdigit() and not 1 <= int(parts[0]) <= 12:
        raise ValueError(f"{value} has no month {parts[0]}. Enter dates as YYYY-MM-DD")
    if len(parts) == 2 and parts[1].isdigit():
        year, month, day = int(match[1]), int(parts[0]), int(parts[1])
        last = calendar.monthrange(year, month)[1] if 1 <= year <= 9999 else 31
        if not 1 <= day <= last:
            raise ValueError(f"{value} is not a calendar date. Enter dates as YYYY-MM-DD")
    return f"{int(match[1]) + 100000:06d}{match[2]}"


def _column(c, key):
    """SQL for a catalog column. For objects whose MPC fit is flagged, the MPC-derived
    columns fall back to JPL values, as records show them."""
    fallback = {"n_oppositions": "null", "mpc_last_obs": "null", "latest_obs": "last_obs"}
    if key not in fallback or not _has_table(c, "orbit_flags"):
        return key
    return (f"(case when id in (select id from orbit_flags where solution='mpc_alternate') "
            f"then {fallback[key]} else {key} end)")


def _where(c, filters, label=""):
    """SQL conditions and arguments for search filters; None when label matches nothing."""
    cond, args = [], []
    if label:
        ids = resolve(c, label)
        if not ids:
            return None
        cond += ["id in (" + ",".join("?" for i in ids) + ")"]
        args += ids
    for key, v in (filters or {}).items():
        if v is None or v == "":
            continue
        given, op = key, "="
        for prefix, o in [("min_", ">="), ("max_", "<="), ("gt_", ">"), ("lt_", "<")]:
            if key.startswith(prefix):
                op = o
                key = key[len(prefix):]
                break
        if key not in fields:
            raise ValueError(f"Unknown field {key}. Fields: {', '.join(fields)}")
        if key in numeric:
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{given} needs a number, not {v!r}") from None
            if not math.isfinite(v):
                raise ValueError(f"{given} needs a finite number")
        if key in dates:
            cond.append(_date_sql(_column(c, key)) + op + "?")
            args.append(_date_key(v))
            continue
        if key == "condition_code" and isinstance(v, (int, float)) and not isinstance(v, bool):
            v = str(int(v))  # stored as text: "5", so max_condition_code accepts 5 or "5"
        # Text fields compare without regard to case, as lookups do.
        cond.append(_column(c, key) + op + ("?" if key in numeric else "? collate nocase"))
        args.append(v)
    return cond, args


def _withhold_flagged(c, rows):
    """Opposition counts and last-observation dates from a flagged MPC fit (one built with
    another object's observations) do not describe the object: drop them."""
    if not _has_table(c, "orbit_flags"):
        return rows
    flagged = {r[0] for r in c.execute("select id from orbit_flags where solution='mpc_alternate'")}
    for row in rows:
        if row.get("id") in flagged:
            if "n_oppositions" in row:
                row["n_oppositions"] = None
            if "latest_obs" in row:
                row["latest_obs"] = row.get("last_obs")
            if "mpc_last_obs" in row:
                row["mpc_last_obs"] = None
            if isinstance(row.get("mpc_orbit"), dict):
                row["mpc_orbit"]["flagged"] = "fit_includes_other_object: do not use this solution"
            row["mpc_fields_withheld"] = (
                "This object's MPC solution was fitted with another object's observations (see "
                "orbit_flags). The top-level n_oppositions, mpc_last_obs and latest_obs therefore come "
                "from JPL only. mpc_orbit still shows the flagged MPC solution as published; do not use it, "
                "and search filters treat these fields the same way.")
    return rows


def search(filters=None, order="id", limit=30, offset=0, label=""):
    """Numeric comparisons support min_, max_, gt_, lt_. Bare keys require equality,
    which ignores letter case for text fields (class "tno" matches "TNO")."""
    try:
        limit, offset = int(limit), int(offset)
    except (TypeError, ValueError):
        raise ValueError("limit and offset must be whole numbers") from None
    if limit < 1:
        raise ValueError("limit must be at least 1")
    if offset < 0:
        raise ValueError("offset cannot be negative")
    column = (order or "id").removeprefix("-")
    if column not in fields:
        raise ValueError(f"Unknown sort field {column!r}. Sort by one of: {', '.join(fields)}")
    with closing(connect()) as c:
        where = _where(c, filters, label)
        if where is None:
            return []
        cond, args = where
        order_by = (
            (_date_sql(_column(c, column)) if column in dates else _column(c, column))
            + (" desc" if order.startswith("-") else " asc")
            + " nulls last,id"
        )
        sql = (
            "select " + ",".join(fields) + " from catalog "
            + ("where " + " and ".join(cond) if cond else "")
            + " order by " + order_by + " limit ? offset ?"
        )
        rows = [dict(r) for r in c.execute(sql, args + [min(500, limit), offset])]
        return _withhold_flagged(c, rows)


def coverage(filters=None, column="id", label=""):
    """(rows matching the filters with a value in column, rows matching the filters)."""
    if column not in fields:
        raise ValueError(f"Unknown field {column!r}")
    with closing(connect()) as c:
        where = _where(c, filters, label)
        if where is None:
            return 0, 0
        cond, args = where
        sql = (f"select count({column}), count(*) from catalog "
               + ("where " + " and ".join(cond) if cond else ""))
        return tuple(c.execute(sql, args).fetchone())


def text_values(column):
    """Distinct values of a short text column such as class or kind."""
    with closing(connect()) as c:
        return [r[0] for r in c.execute(f"select distinct {column} from objects where {column} is not null "
                                         f"order by 1")]


class RequestError(Exception):
    """A request the page should explain: an HTTP status and a message."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _need(q, *keys):
    missing = [k for k in keys if not q.get(k)]
    if missing:
        raise RequestError(400, "Supply " + " and ".join(missing) + ".")


def _api(path, q):
    """The JSON for one /path?query request of the local web app."""
    if path == "/search":
        return search(
            q, q.pop("order", "id"), q.pop("limit", 30), q.pop("offset", 0), q.pop("label", "")
        )
    if path == "/sky-match":
        from orbit_atlas.sky_match import sky_match

        # Check the fields first, so a TypeError raised inside sky_match is not
        # reported as a mistake in the form.
        try:
            inspect.signature(sky_match).bind(**q)
        except TypeError:
            raise RequestError(
                400, "Check the sky match fields and supply all required inputs."
            ) from None
        return sky_match(**q)
    if path == "/predict":
        from orbit_atlas.orbit_tools import predict_orbit

        _need(q, "orbit", "utc")
        return predict_orbit(q["orbit"], q["utc"], q.get("observatory", "500"))
    if path == "/itf-path":
        from orbit_atlas.orbit_tools import itf_path_search

        _need(q, "orbit", "start", "end")
        return itf_path_search(
            q["orbit"], q["start"], q["end"],
            q.get("radius_arcsec", 30), q.get("growth_arcsec_per_day", 0),
            q.get("max_radius_arcsec", 1800), q.get("limit", 50),
            q.get("include_inconsistent") in ("1", "true", "on"),
        )
    if path == "/object":
        _need(q, "id")
        records = lookup("id:" + str(int(q["id"])))["records"]
        if not records:
            raise RequestError(404, "No object has that id.")
        return records[0]
    if path == "/counts":
        return json.loads((DATA / "counts.json").read_text())
    raise RequestError(404, "Not found.")


def _api_reply(path, q):
    """(status, JSON bytes) for a request. Every failure becomes a JSON error,
    so the page can show it instead of a dropped connection."""
    try:
        return 200, json.dumps(_api(path, q), allow_nan=False).encode()
    except RequestError as exc:
        status, message = exc.status, str(exc)
    except ValueError as exc:
        status, message = 400, str(exc) or "Check the request."
    except ArithmeticError:
        status, message = 400, "The orbit could not be computed. Check the elements and time."
    except FileNotFoundError as exc:
        # connect() raises this, with no file name, while the database is missing.
        if exc.filename is None:
            status, message = 503, str(exc)
        else:
            status, message = 500, f"Could not read {Path(exc.filename).name}. Restore the file."
    except OSError as exc:
        name = Path(exc.filename).name if exc.filename else "a local data file"
        status, message = 500, f"Could not read {name}."
    except sqlite3.Error as exc:
        status, message = 500, f"The database could not be read: {exc}"
    except Exception as exc:
        traceback.print_exc()
        status, message = 500, f"Internal error ({type(exc).__name__}). See the server output."
    return status, json.dumps({"error": message}).encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") not in (
            f"127.0.0.1:{self.server.server_port}",
            f"localhost:{self.server.server_port}",
        ):
            self.send_error(403)
            return
        u = urlsplit(self.path)
        if u.path == "/":
            status, result, mime = 200, (WEB / "index.html").read_bytes(), "text/html"
        elif u.path == "/orbit.svg":
            status, result, mime = 200, (WEB / "orbit.svg").read_bytes(), "image/svg+xml"
        else:
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            status, result = _api_reply(u.path, q)
            mime = "application/json"
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(result)))
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(result)


def serve(open_browser=True):
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        url = "http://127.0.0.1:" + str(server.server_port) + "/"
        print(url, flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m orbit_atlas", description=__doc__
    )
    parser.add_argument("name", nargs="?")
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--filters", type=json.loads)
    parser.add_argument("--order", default="id")
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--offset", type=int, default=0)
    a = parser.parse_args(argv)
    from orbit_atlas.fetch import ensure_database, stderr_progress

    ensure_database(progress=stderr_progress)
    if a.web:
        serve()
    elif a.name and not a.filters:
        print(json.dumps(lookup(a.name), indent=2))
    else:
        print(
            json.dumps(search(a.filters, a.order, a.limit, a.offset, a.name), indent=2)
        )


if __name__ == "__main__":
    main()
