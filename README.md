# Orbit Atlas

A local, searchable solar system catalog for research and AI assistants. The December 12, 2026 (US Eastern) download is a snapshot. The source files were fetched December 13 UTC. Orbital epochs and last observation dates vary by body.

## Getting started

1. Install [Git LFS](https://git-lfs.com/) once (`git lfs install`), then clone the repository: `git clone https://github.com/AppleLamps/orbit-atlas`. The prebuilt database (`solar_system.sqlite`, about 1.1 GB) and `Solar-System.parquet` (about 280 MB) arrive through Git LFS; no account is needed. If they are small text files after cloning, run `git lfs pull` in the folder. GitHub's **Download ZIP** button does not include the LFS files.
2. On Windows with Python 3.10 or newer, double-click **Open-Atlas.cmd**. On macOS or Linux, run `python3 atlas.py --web` in this directory. The search page opens on your own computer. Keep the terminal open during use. Press Ctrl+C to stop.
3. Search **2014 MU69** or **Ultima Thule**. Both return Arrokoth. Click its name to inspect the orbital elements and copy a JSON record. Try **Distant TNOs** to explore by perihelion.

The SQLite file also opens directly in SQLite tools. The browser, command line and JSON export use the Python standard library only. Search is exact for names and aliases. Numeric searches use minor-planet numbers. Names are not unique.

## Sky Match

Open **Sky Match** and choose **Load example** then **Find matches** for two simulated Arrokoth exposures. For your own search, enter astrometric J2000 RA and Dec in decimal degrees, a UTC exposure midpoint, Rubin (X05) or DECam (W84), and a radius in arcseconds. The supported years are 1972 through 2099. Select a candidate to inspect its catalog record.

Sky Match searches both the catalog's primary orbit and each available alternate MPC orbit for its TNOs. Each solution keeps its original epoch and elements. An object can match on the alternate even if the primary misses. Results show one row per object; expand **Compare solutions** for both positions, separations and epochs. For a pair, solutions within the radius at both exposures rank before first-exposure-only hits; then ranking combines the first separation and observed-versus-predicted displacement. Motion components are positive east and north in arcseconds per hour.

These are approximate candidates. The two-body model propagates each orbit from its own epoch, iterates light time and accounts for the rotating observatory. It omits planetary perturbations. Predictions can drift substantially over years. Arcs of 30 days or less are flagged and unknown arcs remain unknown. Check important matches with [JPL Horizons](https://ssd.jpl.nasa.gov/horizons/) using the same site and time.

Keep `earth.bin` beside `sky_match.py`. It contains heliocentric Earth vectors every three days, generated with [ERFA epv00](https://github.com/liberfa/erfa/blob/master/src/epv00.c). The optional `build_earth.py` generator uses NumPy and pyerfa 2.0.1.5. It pads both ends for interpolation, so ERFA can warn about samples just past 2099. The search uses [MPC site constants](https://ssp.imcce.fr/webservices/data/displayIAUObsCodes.php), UTC for Earth rotation and TT for orbital time, with the last known leap-second offset carried forward. Matching runs locally without fetching data.

## MPC Unlinked File

The public [MPC Isolated Tracklet File](https://docs.minorplanetcenter.net/mpc-ops-docs/identifications/#the-isolated-tracklet-file-itf) is a separate read-only SQLite data source at search time. Unlinked reports are never added to the catalog of known objects. Build or refresh locally:

```powershell
python itf_index.py --db 'D:\OrbitAtlasData\itf.sqlite3' --activate
python itf_index.py --status
python itf_index.py
```

Use any drive with at least 4 GB free. The first command saves the location in `itf-location.json`; the last refreshes the configured index. Use `--source path/to/itf.txt.gz` to reuse a downloaded copy. The importer builds a separate database, validates it, and replaces the active file only after success. It retains original observation lines, preserves unindexed formats separately, and records the source timestamp, SHA-256 and record counts. If Windows reports a sharing violation during refresh, close open Atlas requests and retry; the previous index is not replaced. Set `ORBIT_ATLAS_ITF` to override the location for one session.

Sky Match distinguishes **probable same reported observation** (same station, within 2 seconds and 2 arcseconds), a **consistent timestamp-offset lead** (at least two matching positions with agreeing motion), and a **possible archival night** (a distinct predicted UTC date and consistent measured tracklet motion). A single position/time coincidence stays an unverified lead. The raw MPC lines are visible in the result details. An absent or unreadable local index is reported as **ITF not searched**. A blank result does not mean a tracklet was never reported or has not been linked since the snapshot.

For an older-night search, expand **Search other nights in the MPC Unlinked File** and enter one `UTC,station,RA,Dec[,east_arcsec_h,north_arcsec_h]` row per predicted epoch. Sky Match checks the same station within 30 minutes if rates are supplied and 2 minutes otherwise, using the requested radius up to 900 arcseconds. Use a suitable external orbit or measured track to supply predictions. Atlas does not invent an orbit from a short tracklet, infer that a vanished tracklet was linked, or submit anything.

## Any orbit: predictions and path searches

`orbit_tools.py` works with any catalog object, not only TNOs, and with orbits you supply as JSON: heliocentric J2000 ecliptic `epoch_jd`, `a_au` (or `q_au`), `e` below 1, `i_deg`, `node_deg`, `peri_deg`, and `ma_deg` (or `tp_jd`). Add `"arc": ["first date", "last date"]` to tell the path search where the orbit is well constrained. Barycentric elements give slightly different positions; convert them to heliocentric first.

- **Sky Match with your orbit.** Open **Compare with your own orbit** on the Sky Match page and enter a designation or JSON. The result shows that orbit's predicted position, separation and motion at your exposures, alongside the catalog matches.
- **Search the MPC Unlinked File along an orbit.** Enter an orbit, a date range, a radius, and how fast the radius grows per day outside the orbit's observed arc. Each tracklet found on the path is tested against the predicted motion; tracklets moving the wrong way are left out. A lead is not a linkage; confirm it with a full orbit fit.

```sh
python orbit_tools.py predict "2025 NQ549" --utc 2027-08-01T04:00:00Z --observatory X05
python orbit_tools.py itf-path "2025 NQ549" --start 2019-01-01 --end 2026-12-13 --radius 30 --growth 1
```

With only its one-opposition catalog orbit and a growth of 1 arcsec per day, the second command finds an unlinked Subaru (T09) tracklet of 2025 NQ549 from 2023-08-13 as its single motion-consistent lead. Predictions are two-body with light time, geocentric except at X05 and W84, so a single-opposition orbit drifts over years; the growth setting allows for that.

## Possible duplicates

JPL SBDB is the master list, so a body that JPL and MPC have not yet linked to an older designation appears as two records. `duplicates.py` looks for these and stores them in the `possible_duplicates` table. Nothing is merged or deleted. The object view and Sky Match show a note such as **May be the same object as 706 Hirundo**.

- **Position match.** A short-arc object (30 days or less, one opposition) has a similar orbit to another record, and at its own observation midpoint the two orbits place the body within 60 arcseconds of each other (heliocentric) at nearly the same distance. Brightness must agree within 1 magnitude. Tier A is under 10 arcseconds, where chance alignments are rare. Tier B is 10 to 60 arcseconds and includes some chance alignments. Fragments of one comet are skipped.
- **MPC link.** The MPC extended file listed one designation as a secondary of another (the five rows in `conflicts`), or the MPC identifier service links them (a short hand-checked list in `duplicates.py`).

The `orbit_flags` table marks MPC extended-file orbits fitted with another object's observations under a link MPC later dropped. Sky Match ignores those solutions and lists them under `excluded_solutions`.

The tables come with the database. To recompute them, close the search app and run `python -m pip install numpy` then `python duplicates.py` (about two minutes). `python duplicates.py --list --tier A` prints the closest pairs. Treat every pair as a candidate; check MPC or JPL before treating two records as one body.

## Ask an AI assistant

Give a code-capable assistant the SQLite database with AI-GUIDE.md or provide just the Parquet export. Ask it to run queries, include the object designations, and explain which orbit and date it used. The Parquet and JSON Lines formats include aliases and summary columns. The full SQLite edition adds the second set of orbital solutions, per-moon reference frames, provenance and conflicts.

For a local MCP client with stdio support, install `python -m pip install "mcp>=1.12,<2"`. Point the client to that Python interpreter and the absolute path of ai_server.py. A typical configuration is below. Change both example paths for your installation.

```json
{
  "mcpServers": {
    "orbit-atlas": {
      "command": "C:/Python312/python.exe",
      "args": ["C:/OrbitAtlas/ai_server.py"]
    }
  }
}
```

The tools describe_catalog, get_object, search_catalog and sky_match expose read-only data. No raw SQL or arbitrary file access is exposed. A hosted assistant needs its own connection or an uploaded export. This package does not configure a remote account.

## Command line

Run these commands from the extracted folder. The JSON example uses PowerShell 7.3+ or a Unix shell.

```sh
python atlas.py Sedna
python atlas.py "2014 MU69"
python atlas.py --filters '{"class":"TNO","gt_q_au":50}' --order=-q_au --limit 15
python check.py
python export.py TNO-sample.jsonl --class TNO
python export.py solar_system.jsonl
python -m pip install pyarrow
python export.py solar_system.parquet
```

The full JSON Lines export is large. Select a class for smaller files. Each line is a single object. Export refuses to overwrite an existing file.

## Contents and boundaries

- JPL SBDB supplies the primary orbits and available physical parameters. The MPC extended minor-planet file supplies primary and secondary designations and a separate set of elements. SBDB covers the comet records. The full MPC historical comet archive, satellites of minor planets other than Pluto, individual measurements associated with cataloged objects are outside the main database. Unlinked observations are available in the optional separate ITF index described above.
- The Sun provides the reference body. Horizons supplies one epoch of orbital elements for eight planets and an alternate for Pluto. JPL satellite tables supply mean elements for natural satellites of planets and Pluto. The Pluto entry is shared across sources. Positions over time are not precomputed.
- The catalog joins official identifiers, never similarity of orbital elements or names. A secondary designation conflicting with another object's primary is excluded and logged. Display names that happen to coincide remain searchable under each object. Pluto has NAIF ID 999 and minor-planet number 134340. The nine dual-status asteroid/comet aliases come from the MPC list. Some common names are curated. Individual comet fragments may have separate records.
- JPL table and MPC file coverage change over time. This snapshot has no automatic updater. A catalog nonmatch is not evidence of a discovery. For predicted positions and current orbit solutions, use Horizons and confirm the observing location and time.

## Rebuild or refresh

On Windows, Refresh.cmd creates a separate virtual environment, installs build dependencies, and downloads a fresh copy into a separate working folder. Alternatively, use Python 3.12 and curl on PATH.

```sh
python -m pip install -r requirements-build.txt
python build.py fresh-snapshot
```

Allow 6 GB of free space for downloads, temporary tables and the completed database. Use a new empty directory for new downloads. A retry in an existing work directory reuses complete files. If the upstream count changes mid-run, restart with a new directory. The builder checks pagination, counts and IDs. It keeps the fixed Horizons comparison epoch at JD 2461200.5. Review identity.py and enrich.py before a refresh for changes to dual status and interstellar aliases. Inspect the output before replacing a snapshot. To use a refresh, close the search app, back up the old pair, copy the new solar_system.sqlite and counts.json into this folder and rerun check.py.

## Sources

- [NASA JPL SBDB Query API](https://ssd-api.jpl.nasa.gov/doc/sbdb_query.html)
- [MPC extended minor planet elements and aliases](https://minorplanetcenter.net/Extended_Files/mpcorb_extended.json.gz)
- [MPC dual-status objects](https://docs.minorplanetcenter.net/mpc-ops-docs/designations/dual-status-objects/)
- [MPC identifier service](https://docs.minorplanetcenter.net/mpc-ops-docs/apis/query-identifier/)
- [NASA JPL Horizons](https://ssd.jpl.nasa.gov/horizons/)
- [JPL satellite elements](https://ssd.jpl.nasa.gov/sats/elem/)

## License

The code is released under the MIT License (see `LICENSE`). The catalog data in `solar_system.sqlite`, the Parquet and JSON Lines exports and `earth.bin` are derived from NASA JPL and Minor Planet Center products and remain subject to their sources' terms; the MIT License does not cover them.

Cite the underlying JPL and Minor Planet Center data products for research. The provenance table stores the download timestamps and file hashes. This independent compilation is unaffiliated with those organizations.
