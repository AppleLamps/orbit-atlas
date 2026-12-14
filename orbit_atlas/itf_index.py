"""Offline index for the public Minor Planet Center Isolated Tracklet File."""
import argparse
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
CONFIG = DATA / "itf-location.json"
LEGACY_CONFIG = ROOT / "itf-location.json"
URL = "https://data.minorplanetcenter.net/iau/ITF/itf.txt.gz"
FALLBACK_URL = "https://minorplanetcenter.net/iau/ITF/itf.txt.gz"
EPOCH = date(1970, 1, 1).toordinal()
MICRODAY = 86_400_000_000
VERSION = 1
MPC_CODE = re.compile(r"[A-Za-z0-9]{3}\Z")
SCHEMA = """
CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE obs(line INTEGER PRIMARY KEY, tracklet TEXT NOT NULL,
    station TEXT NOT NULL, utc_us INTEGER NOT NULL,
    ra REAL NOT NULL, dec REAL NOT NULL, cell INTEGER NOT NULL, raw BLOB NOT NULL);
CREATE TABLE raw_other(line INTEGER PRIMARY KEY, raw BLOB NOT NULL);
"""
INDEXES = """
CREATE INDEX IF NOT EXISTS obs_spacetime ON obs(station, cell, utc_us);
CREATE INDEX IF NOT EXISTS obs_tracklet ON obs(station, tracklet, utc_us);
CREATE INDEX IF NOT EXISTS obs_cell_time ON obs(cell, utc_us);
"""
# Added after the first release: the orbit path search filters on cell and time
# across all stations. Older indexes still work, more slowly; --upgrade adds it.
PATH_INDEX = "obs_cell_time"


def location():
    override = os.environ.get("ORBIT_ATLAS_ITF")
    if override:
        return Path(override).expanduser().resolve()
    config = CONFIG if CONFIG.exists() else LEGACY_CONFIG
    if config.exists():
        cfg = json.loads(config.read_text(encoding="utf-8"))
        return Path(cfg["sqlite"]).expanduser().resolve()
    return DATA / "itf.sqlite3"


def utc_us(t):
    t = t.astimezone(timezone.utc)
    return (t.date().toordinal() - EPOCH) * MICRODAY + (
        (t.hour * 60 + t.minute) * 60 + t.second
    ) * 1_000_000 + t.microsecond


def iso(value):
    return (datetime(1970, 1, 1, tzinfo=timezone.utc) +
            timedelta(microseconds=value)).isoformat().replace("+00:00", "Z")


def cell(ra, dec):
    return min(89, int((dec + 90) // 2)) * 180 + int((ra % 360) // 2)


def parse(line, raw):
    """MPC1992 optical positions; retain other formats separately, unchanged."""
    if len(raw) != 80 or raw[14:15] in (b"s", b"v", b"r", b"R"):
        return None
    try:
        text = raw.decode("ascii")
        station = text[77:80].strip()
        if not MPC_CODE.fullmatch(station):
            return None
        y, mo, day = text[15:32].split()
        h, mi, s = map(float, text[32:44].split())
        dd, dm, ds = map(float, text[45:56].split())
        if text[44] not in "+-" or not (
            0 <= h < 24 and 0 <= mi < 60 and 0 <= s < 60
            and 0 <= dd <= 90 and 0 <= dm < 60 and 0 <= ds < 60
        ):
            return None
        day = float(day)
        if not math.isfinite(day):
            return None
        dt = (date(int(y), int(mo), int(day)).toordinal()-EPOCH) * MICRODAY
        dt += round((day % 1) * MICRODAY)
        ra = 15 * (h + mi/60 + s/3600)
        dec = (dd + dm/60 + ds/3600) * (-1 if text[44] == "-" else 1)
        if not -90 <= dec <= 90:
            return None
        return line, text[:12].strip(), station, dt, ra, dec, cell(ra, dec), raw
    except (UnicodeError, ValueError, OverflowError):
        return None


def _temp(parent, suffix):
    with NamedTemporaryFile(dir=parent, prefix=".atlas-itf-", suffix=suffix, delete=False) as f:
        return Path(f.name)


def _hash(path):
    # Chunked read: hashlib.file_digest needs Python 3.11, and the package supports 3.10.
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(8 * 1024 * 1024):
            h.update(block)
    return h.hexdigest()


def build(source, target, *, refreshed_utc=None, source_time=None, origin=URL, minimum=1_000_000):
    """Build and validate a new snapshot on the destination volume, then publish it."""
    source, target = Path(source).resolve(), Path(target).resolve()
    if source == target:
        raise ValueError("Source and database paths must differ.")
    if target.name.lower() == "solar_system.sqlite":
        raise ValueError("The ITF index must not overwrite the main orbit catalog.")
    if target.exists():
        with closing(connect(target)) as old:
            tables = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not {"metadata", "obs", "raw_other"} <= tables:
                raise ValueError("Refusing to replace a file that is not an Orbit Atlas ITF index.")
    target.parent.mkdir(parents=True, exist_ok=True)
    if minimum >= 1_000_000 and shutil.disk_usage(target.parent).free < 4 * 1024**3:
        raise OSError("Allow at least 4 GB free on the ITF database drive.")
    digest = _hash(source)
    tmp = _temp(target.parent, ".sqlite3")
    count = other = 0
    first = last = None
    try:
        with closing(sqlite3.connect(tmp)) as db:
            db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;"
                             "PRAGMA temp_store=MEMORY; PRAGMA cache_size=-98304;" + SCHEMA)
            obs, raw_other = [], []
            def flush():
                db.executemany("INSERT INTO obs VALUES(?,?,?,?,?,?,?,?)", obs)
                db.executemany("INSERT INTO raw_other VALUES(?,?)", raw_other)
                obs.clear()
                raw_other.clear()
            with gzip.open(source, "rb") as stream:
                for line, block in enumerate(stream, 1):
                    raw = block.rstrip(b"\r\n")
                    row = parse(line, raw)
                    if row is None:
                        raw_other.append((line, raw))
                        other += 1
                    else:
                        obs.append(row)
                        count += 1
                        when = row[3]
                        first = when if first is None else min(first, when)
                        last = when if last is None else max(last, when)
                    if line % 20_000 == 0:
                        flush()
                    if line % 1_000_000 == 0:
                        print("Read {:,} ITF records".format(line), flush=True)
            flush()
            if count < minimum:
                raise ValueError(f"Parsed only {count:,} positions; expected at least {minimum:,}. Previous ITF index left in place.")
            print(f"Indexing {count:,} searchable observations...", flush=True)
            db.executescript(INDEXES)
            meta = {"schema_version": VERSION, "source_url": origin,
                    "sha256": digest, "source_modified": source_time,
                    "indexed_utc": refreshed_utc or datetime.now(timezone.utc).isoformat(),
                    "observations": count, "unindexed_lines": other,
                    "first_utc": iso(first), "last_utc": iso(last)}
            db.executemany("INSERT INTO metadata VALUES(?,?)",
                           ((k,json.dumps(v)) for k,v in meta.items()))
            db.commit()
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("The new ITF index failed the integrity check.")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return meta


def connect(path):
    c = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA query_only=ON")
    c.execute("PRAGMA trusted_schema=OFF")
    return c


def metadata(db):
    meta = {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM metadata")}
    if meta["schema_version"] != VERSION:
        raise ValueError("Refresh the ITF index with the current Orbit Atlas importer.")
    if meta.get("unindexed_lines"):
        meta["unindexed_lines_note"] = (
            "ITF lines that are not single-line optical positions: second lines of satellite and "
            "roving-observer records, radar data, and rows without a valid position or time. They are "
            "kept in the raw_other table and are not searched.")
    return meta


def has_path_index(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?",
                      (PATH_INDEX,)).fetchone() is not None


def upgrade(target):
    """Add indexes that a snapshot built by an older Orbit Atlas lacks. Returns True if any were added."""
    with closing(connect(target)) as db:
        metadata(db)
        if has_path_index(db):
            return False
    with closing(sqlite3.connect(target)) as db:
        print(f"Adding the path-search index to {target}...", flush=True)
        db.executescript(INDEXES)
        db.commit()
    return True


def activate(target):
    tmp = _temp(CONFIG.parent, ".json")
    try:
        tmp.write_text(json.dumps({"sqlite": str(target.resolve())}, indent=2)+"\n", encoding="utf-8")
        os.replace(tmp, CONFIG)
    finally:
        tmp.unlink(missing_ok=True)


class TransportError(OSError):
    """The network failed while talking to one mirror, so the other mirror may still work."""


def _download(url, cache):
    """Stream url into cache. Only network failures become TransportError; a full disk,
    an unwritable cache, or a size check that fails is raised as is and never retried."""
    req = Request(url, headers={"User-Agent": "Orbit Atlas/1.0 (public ITF snapshot)"})
    try:
        response = urlopen(req, timeout=50)
    except OSError as exc:  # URLError, HTTPError, TLS failures and timeouts
        raise TransportError(f"{url}: {exc}") from exc
    with response, cache.open("wb") as out:
        source_time = response.headers.get("Last-Modified")
        expected = response.headers.get("Content-Length")
        count = 0
        while True:
            try:
                block = response.read(1 << 20)
            except OSError as exc:  # connection reset or read timeout mid-transfer
                raise TransportError(f"{url}: {exc}") from exc
            if not block:
                break
            count += len(block)
            if count > 2 * 1024**3:
                raise OSError("ITF source exceeded the 2 GiB download cap.")
            out.write(block)
        if expected and count != int(expected):
            raise OSError("Incomplete ITF download.")
    return source_time


def _attempt(parent, url):
    cache = _temp(parent, ".txt.gz")
    try:
        return cache, _download(url, cache), url
    except BaseException:
        cache.unlink(missing_ok=True)
        raise


def fetch(parent):
    """Download gzip into a temporary file; don't create or touch the live index.

    Tries the primary mirror, then the legacy host after a network failure only."""
    try:
        return _attempt(parent, URL)
    except TransportError as primary:
        try:
            return _attempt(parent, FALLBACK_URL)
        except TransportError as fallback:
            raise TransportError(f"ITF download failed from both mirrors. {primary}; {fallback}") from fallback


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", type=Path, help="Put the index on this drive/path.")
    p.add_argument("--source", type=Path, help="Reuse a previously downloaded official .gz.")
    p.add_argument("--last-modified", help="HTTP Last-Modified of a local official .gz.")
    p.add_argument("--activate", action="store_true", help="Use this index from Orbit Atlas.")
    p.add_argument("--status", action="store_true", help="Show snapshot metadata without downloading.")
    p.add_argument("--upgrade", action="store_true",
                   help="Add indexes missing from an index built by an older version, without downloading.")
    args = p.parse_args()
    target = (args.db or location()).resolve()
    if args.status or args.upgrade:
        if not target.is_file():
            p.exit(1, f"No ITF index at {target}. Build one with python -m orbit_atlas.itf_index"
                      " (add --db PATH --activate to put it elsewhere).\n")
        try:
            if args.upgrade:
                print("Added the path-search index." if upgrade(target) else "The index is up to date.")
            else:
                with closing(connect(target)) as db:
                    print(json.dumps({**metadata(db), "path_index": has_path_index(db)}, indent=2))
        except (sqlite3.Error, ValueError, KeyError) as exc:
            p.exit(1, f"{target} is not a readable ITF index ({exc}). Rebuild it.\n")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(target.parent).free < 4 * 1024**3:
        p.exit(1, "Allow at least 4 GB free on the ITF drive; use --db on a larger drive.\n")
    downloaded = None
    try:
        if args.source:
            source, stamp, origin = args.source, args.last_modified, URL
        else:
            source, stamp, origin = fetch(target.parent)
            downloaded = source
        result = build(source, target, source_time=stamp, origin=origin)
        if args.activate:
            activate(target)
        print(json.dumps(result, indent=2), flush=True)
    finally:
        if downloaded:
            downloaded.unlink(missing_ok=True)


if __name__ == "__main__":
    main()

