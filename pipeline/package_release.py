"""Package a snapshot's large files as GitHub Release assets and write data/manifest.json.

Run from the repository root after a rebuild has been copied into data/:

    python pipeline/package_release.py v1.0.0
    gh release create v1.0.0 release-assets/* --title "..." --notes-file ...

The database is gzip-compressed; the Parquet export is already compressed and ships as is.
data/manifest.json records each asset's URL, size and SHA-256 so that
python -m orbit_atlas.fetch can download and verify the files.
"""

import argparse
import gzip
import hashlib
import json
import shutil
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
REPO = "AppleLamps/orbit-atlas"
CHUNK = 8 * 1024 * 1024


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tag", help="release tag the assets will be uploaded to, e.g. v1.0.0")
    parser.add_argument("--out", type=Path, default=ROOT / "release-assets")
    parser.add_argument("--repo", default=REPO)
    args = parser.parse_args()

    counts = json.loads((DATA / "counts.json").read_text())
    out = args.out
    out.mkdir(exist_ok=True)
    base = f"https://github.com/{args.repo}/releases/download/{args.tag}/"
    files = {}

    db = DATA / "solar_system.sqlite"
    packed = out / "solar_system.sqlite.gz"
    print("compressing", db.name, flush=True)
    with db.open("rb") as src, packed.open("wb") as raw:
        # mtime=0 and no stored name keep the archive identical for identical input.
        with gzip.GzipFile(filename="", mode="wb", compresslevel=6, fileobj=raw, mtime=0) as dst:
            shutil.copyfileobj(src, dst, CHUNK)
    files["solar_system.sqlite"] = {
        "asset": packed.name,
        "url": base + packed.name,
        "compression": "gzip",
        "download_bytes": packed.stat().st_size,
        "download_sha256": sha256(packed),
        "bytes": db.stat().st_size,
        "sha256": sha256(db),
        "required": True,
    }

    parquet = DATA / "Solar-System.parquet"
    shutil.copyfile(parquet, out / parquet.name)
    digest = sha256(parquet)
    files["Solar-System.parquet"] = {
        "asset": parquet.name,
        "url": base + parquet.name,
        "compression": None,
        "download_bytes": parquet.stat().st_size,
        "download_sha256": digest,
        "bytes": parquet.stat().st_size,
        "sha256": digest,
        "required": False,
    }

    manifest = {
        "release": args.tag,
        "repository": args.repo,
        "packaged": date.today().isoformat(),
        "objects": counts["objects"],
        "files": files,
    }
    (DATA / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
