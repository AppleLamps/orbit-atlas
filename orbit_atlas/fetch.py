"""Download the catalog database from the GitHub Release named in data/manifest.json.

    python -m orbit_atlas.fetch            download the database (about 500 MB, 1.1 GB unpacked)
    python -m orbit_atlas.fetch --all      also download Solar-System.parquet (280 MB)
    python -m orbit_atlas.fetch --verify   check the SHA-256 of files already downloaded
    python -m orbit_atlas.fetch --status   report what is present

Downloads resume after an interruption and are verified against the manifest's
SHA-256 before they replace anything. Standard library only. While the repository
is private, set GITHUB_TOKEN (or GH_TOKEN) to a token that can read it.
"""

import argparse
import gzip
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

DATA = Path(__file__).resolve().parent.parent / "data"
MANIFEST = DATA / "manifest.json"
DB = DATA / "solar_system.sqlite"
CHUNK = 1024 * 1024

# Shared with the MCP server, which downloads in a background thread.
STATUS = {"state": "idle", "file": None, "done": 0, "total": 0, "error": None}
_LOCK = threading.Lock()


def manifest():
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def _token():
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")


class _DropAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """Release downloads redirect to a signed storage URL that rejects GitHub tokens."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urlsplit(newurl).netloc != urlsplit(req.full_url).netloc:
            new.remove_header("Authorization")
        return new


_OPENER = urllib.request.build_opener(_DropAuthOnRedirect)


def _open(url, headers, timeout=60):
    return _OPENER.open(urllib.request.Request(url, headers=headers), timeout=timeout)


def _source(info, man):
    """The URL and headers for one asset: the public URL, or the API with a token."""
    token = _token()
    if not token or urlsplit(info["url"]).netloc != "github.com":
        return info["url"], {"User-Agent": "orbit-atlas-fetch"}
    api = "https://api.github.com/repos/{}/releases/tags/{}".format(man["repository"], man["release"])
    auth = {"Authorization": "Bearer " + token, "User-Agent": "orbit-atlas-fetch"}
    try:
        with _open(api, {**auth, "Accept": "application/vnd.github+json"}) as r:
            release = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403, 404):
            raise  # a server error: _download retries it
        raise RuntimeError(
            f"GitHub returned HTTP {e.code} for release {man['release']} of {man['repository']}. "
            "Check that the release exists and that the token can read the repository."
        ) from e
    for asset in release.get("assets", []):
        if asset["name"] == info["asset"]:
            return asset["url"], {**auth, "Accept": "application/octet-stream"}
    raise FileNotFoundError(f"Release {man['release']} has no asset {info['asset']}")


def _sha256(path, h=None):
    h = h or hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(8 * CHUNK):
            h.update(block)
    return h


def _report(progress, name, done, total, started):
    with _LOCK:
        STATUS.update(file=name, done=done, total=total)
    if progress:
        rate = done / max(time.monotonic() - started, 1e-6) / 1e6
        pct = 100 * done / total if total else 0
        progress(f"\r{name}: {done / 1e6:,.0f} of {total / 1e6:,.0f} MB ({pct:.0f}%, {rate:.1f} MB/s)  ")


def _download(info, man, progress):
    """Fetch one asset into data/<asset>.part, resuming, and return the verified path."""
    part = DATA / (info["asset"] + ".part")
    total = info["download_bytes"]
    have = part.stat().st_size if part.exists() else 0
    if have > total:
        part.unlink()
        have = 0
    h = _sha256(part) if have else hashlib.sha256()
    started = time.monotonic()
    source = None
    for attempt in range(5):
        if have == total:
            break
        try:
            # Inside the retry: the token path asks the GitHub API for the asset URL first.
            if source is None:
                source = _source(info, man)
            url, headers = source
            if have:
                headers = {**headers, "Range": f"bytes={have}-"}
            with _open(url, headers) as r:
                if have and r.status != 206:
                    have, h = 0, hashlib.sha256()  # server ignored the range: start over
                with part.open("ab" if have else "wb") as f:
                    while block := r.read(CHUNK):
                        f.write(block)
                        h.update(block)
                        have += len(block)
                        _report(progress, info["asset"], have, total, started)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404):
                hint = "" if _token() else " If the repository is private, set GITHUB_TOKEN."
                raise RuntimeError(f"Could not download {info['asset']}: HTTP {e.code}.{hint}") from e
            if attempt == 4:
                raise
            time.sleep(2 * (attempt + 1))
    if progress:
        progress("\n")
    if have != total or h.hexdigest() != info["download_sha256"]:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{info['asset']} failed its checksum. Run the fetch again.")
    return part


def _install(name, info, part, progress):
    """Unpack (if needed) and verify, then move the file into place."""
    dest = DATA / name
    if info.get("compression") == "gzip":
        tmp = DATA / (name + ".unpacking")
        if progress:
            progress(f"unpacking {name}\n")
        h = hashlib.sha256()
        with gzip.open(part, "rb") as src, tmp.open("wb") as dst:
            while block := src.read(8 * CHUNK):
                dst.write(block)
                h.update(block)
        if h.hexdigest() != info["sha256"]:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"{name} failed its checksum after unpacking.")
        os.replace(tmp, dest)
        part.unlink()
    else:
        os.replace(part, dest)


def present(name, info):
    dest = DATA / name
    return dest.exists() and dest.stat().st_size == info["bytes"]


def fetch(include_optional=False, force=False, progress=None):
    """Download every required file (and optional ones if asked) that is missing."""
    man = manifest()
    with _LOCK:
        STATUS.update(state="downloading", error=None)
    try:
        for name, info in man["files"].items():
            if not (info["required"] or include_optional):
                continue
            if present(name, info) and not force:
                continue
            free = shutil.disk_usage(DATA).free
            need = info["download_bytes"] + (info["bytes"] if info.get("compression") else 0)
            if free < need:
                raise RuntimeError(f"{name} needs {need / 1e9:.1f} GB free in {DATA}; {free / 1e9:.1f} GB available.")
            part = _download(info, man, progress)
            _install(name, info, part, progress)
    except Exception as e:
        with _LOCK:
            STATUS.update(state="failed", error=str(e))
        raise
    with _LOCK:
        STATUS.update(state="ready")


def ensure_database(progress=None):
    """Download the database if it is missing. Returns True if a download happened."""
    if DB.exists():
        return False
    if progress:
        progress(f"The catalog database is not downloaded yet. Fetching release {manifest()['release']}.\n")
    fetch(progress=progress)
    return True


def start_background_fetch():
    """Begin the download in a daemon thread (used by the MCP server)."""
    if DB.exists():
        return None
    thread = threading.Thread(target=lambda: _quiet(fetch), name="orbit-atlas-fetch", daemon=True)
    thread.start()
    return thread


def _quiet(fn):
    try:
        fn()
    except Exception:
        pass  # recorded in STATUS


def missing_message():
    with _LOCK:
        s = dict(STATUS)
    if s["state"] == "downloading" and s["total"]:
        return (f"The catalog database is downloading ({100 * s['done'] / s['total']:.0f}% of "
                f"{s['total'] / 1e6:,.0f} MB). Try again in a few minutes.")
    if s["state"] == "failed":
        return f"The catalog database download failed: {s['error']} Run python -m orbit_atlas.fetch to retry."
    return "The catalog database is not downloaded. Run python -m orbit_atlas.fetch from the repository root."


def stderr_progress(text):
    sys.stderr.write(text)
    sys.stderr.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m orbit_atlas.fetch", description=__doc__.splitlines()[0])
    parser.add_argument("--all", action="store_true", help="also download optional files")
    parser.add_argument("--force", action="store_true", help="download again even if present")
    parser.add_argument("--verify", action="store_true", help="check SHA-256 of present files")
    parser.add_argument("--status", action="store_true", help="report which files are present")
    a = parser.parse_args(argv)
    man = manifest()
    if a.status or a.verify:
        ok = True
        for name, info in man["files"].items():
            here = present(name, info)
            state = "present" if here else ("missing" if info["required"] else "not downloaded (optional)")
            if here and a.verify:
                good = _sha256(DATA / name).hexdigest() == info["sha256"]
                state = "verified" if good else "CHECKSUM MISMATCH"
                ok &= good
            ok &= here or not info["required"]
            print(f"{name}: {state}")
        print(f"release {man['release']}")
        return 0 if ok else 1
    fetch(include_optional=a.all, force=a.force, progress=stderr_progress)
    print("Done. Files are in", DATA)
    return 0


if __name__ == "__main__":
    sys.exit(main())
