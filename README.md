# Orbit Atlas

**An offline catalog of 1.6 million solar system bodies, built for AI agents.**

Orbit Atlas packages the JPL Small-Body Database, the Minor Planet Center's orbit catalog, the planets and their moons into one local SQLite database. An AI agent connects to it through a read-only [Model Context Protocol](https://modelcontextprotocol.io/) (MCP) server and can look up any object, filter the catalog, predict sky positions and match telescope detections to known bodies, all without network access. People can use the same data through a local search page and a command line.

| | |
|---|---|
| **Objects** | 1,605,083 (1,600,511 minor planets, 4,095 comets, 460 moons, 8 planets, 5 dwarf planets, 3 interstellar objects, the Sun) |
| **Lookup names** | 3,026,333 names, designations and aliases |
| **Orbit solutions** | JPL SBDB primary orbits plus 1,600,469 independent MPC solutions |
| **Snapshot** | Source files downloaded December 16, 2026 (21:32 to 21:36 UTC) |
| **Runtime** | Python 3.10+, standard library only; the MCP server adds one package |

## Contents

- [Quick start](#quick-start)
- [Connect an AI agent](#connect-an-ai-agent)
- [Search page and command line](#search-page-and-command-line)
- [Features](#features)
- [Repository layout](#repository-layout)
- [Data coverage and limits](#data-coverage-and-limits)
- [Rebuild the catalog](#rebuild-the-catalog)
- [Development](#development)
- [Sources, license and citation](#sources-license-and-citation)

## Quick start

Clone the repository (a few megabytes of code and docs), then download the database from the [latest release](https://github.com/AppleLamps/orbit-atlas/releases/latest):

```sh
git clone https://github.com/AppleLamps/orbit-atlas
cd orbit-atlas
python -m orbit_atlas.fetch
```

The fetch downloads a 496 MB compressed file once, checks its SHA-256 against `data/manifest.json`, and unpacks the 1.08 GB database into `data/`. It resumes if interrupted. The search page, command line and MCP server also start this download automatically the first time they run. GitHub's **Download ZIP** works too; run the same fetch inside the unzipped folder.

Then choose how to use it:

- **AI agent:** follow [Connect an AI agent](#connect-an-ai-agent).
- **Search page:** on Windows, double-click `Open-Atlas.cmd`. Elsewhere, run `python3 -m orbit_atlas --web`.
- **Command line:** `python -m orbit_atlas Sedna`

## Connect an AI agent

Orbit Atlas gives agents three ways in. Use the MCP server when your agent supports MCP; use the Python package or SQLite when the agent runs its own code.

### 1. MCP server (recommended)

Install the MCP package into the Python interpreter that will run the server:

```sh
python -m pip install -r requirements.txt
```

Then register the server with your MCP client, using absolute paths for your machine.

**Claude Desktop** (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "orbit-atlas": {
      "command": "C:\\Python312\\python.exe",
      "args": ["C:\\Users\\you\\orbit-atlas\\orbit_atlas\\ai_server.py"]
    }
  }
}
```

**Claude Code:**

```sh
claude mcp add orbit-atlas -- python C:\Users\you\orbit-atlas\orbit_atlas\ai_server.py
```

Any other MCP client that launches stdio servers works the same way: run `orbit_atlas/ai_server.py` with a Python that has the `mcp` package installed. From the repository root, `python -m orbit_atlas.ai_server` starts the same server.

The server exposes seven read-only tools:

| Tool | What it does |
|---|---|
| `describe_catalog` | Returns coverage counts, field names, units and filter syntax. Agents should call it first. |
| `get_object` | Resolves a name, designation, alias, `spk:` or `naif:` ID to full records, including alternate orbit solutions, aliases and possible duplicates. |
| `search_catalog` | Filters the catalog by any numeric field, date or class (for example TNOs with perihelion beyond 50 AU), sorted and paged up to 100 rows per call. Marks each row's orbit quality and notes placeholder orbits and sparse sort fields. |
| `sky_match` | Matches one or two telescope detections (RA, Dec, UTC and the MPC observatory code, such as X05 for Rubin or T09 for Subaru) against every known TNO orbit, rates each match's reliability, and checks the local MPC unlinked-tracklet index when installed. |
| `predict_orbit` | Predicts where any catalog object, or any orbit you supply as JSON elements, appears in the sky at a given time and site, and estimates the position error and rates how far to trust it (good, weak, unconstrained or unknown), including close approaches to Earth. Uses the MPC solution when its epoch is much closer to the requested time. |
| `itf_path_search` | Searches the MPC Isolated Tracklet File along an orbit's path between two dates for unlinked observations that fit its motion, optionally with shifted control paths that measure how many leads chance alone produces. |
| `fit_orbit` | Fits an object's or orbit's elements to MPC 80-column observations and unlinked tracklets (such as `itf_path_search` leads) by differential correction, and says whether they fit: residuals per observation, RMS, rejected outliers, and a fitted orbit with its covariance that the other tools accept. |

The server exposes no raw SQL or file access. Its only network use is the one-time database download: if the database is missing when the server starts, it fetches it in the background, and tool calls report the download's progress until it finishes.

**Example requests an agent can answer with these tools:**

- "Which trans-Neptunian objects have perihelia beyond 50 AU, and how well constrained are their orbits?"
- "Is 2014 MU69 the same object as Arrokoth? Show both MPC and JPL orbits."
- "I detected a moving source at RA 298.36475, Dec -19.14028 on 2026-06-01 03:00 UTC from Rubin. What known object could it be?"
- "Where will 2025 NQ549 be on 2027-08-01 from Rubin, and are there unlinked MPC tracklets along its past path?"
- "Does Subaru tracklet t830011 fit 2025 NQ549's orbit, and what orbit do they give together?"
- "List short-arc TNOs that have not been observed since 2024."

### 2. Python package

Agents with code execution can import the same functions the MCP tools use. Run Python from the repository root:

```python
from orbit_atlas.atlas import lookup, search
from orbit_atlas.sky_match import sky_match
from orbit_atlas.orbit_tools import predict_orbit, itf_path_search
from orbit_atlas.orbit_fit import fit_orbit

lookup("Ultima Thule")["records"][0]["designation"]              # '486958'
search({"class": "TNO", "gt_q_au": 50}, order="-q_au", limit=5)
predict_orbit("Sedna", "2027-01-01T00:00:00Z", observatory="X05")
```

### 3. SQLite and Parquet files

For aggregate questions, an agent can query `data/solar_system.sqlite` directly with read-only SQL. Give it [AI-GUIDE.md](AI-GUIDE.md) as context: it documents every table, the units, the identifier rules and tested example queries.

For hosted assistants that accept file uploads, upload `data/Solar-System.parquet` (all 1,605,083 objects, 41 columns with aliases; download it with `python -m orbit_atlas.fetch --all`) or the smaller `data/TNO.parquet` and `data/TNO.jsonl` (8,497 trans-Neptunian objects, included in the repository). The SQLite database also holds the alternate MPC solutions, moon reference frames, provenance and duplicate tables.

### Guidance for agents

[AI-GUIDE.md](AI-GUIDE.md) is the reference for interpreting results correctly. The essentials:

- The JPL SBDB orbit is the primary solution for each small body. MPC solutions sit alongside it and may include newer observations.
- Lengths are in AU, angles in degrees, epochs in Julian dates (TDB).
- Names can be shared. Resolve ambiguous lookups before using an orbit.
- Sky Match, path searches and possible duplicates return candidates. Report them as leads and state the snapshot date.
- The data is a snapshot. For current orbits and precise ephemerides, confirm with [JPL Horizons](https://ssd.jpl.nasa.gov/horizons/).

[AGENTS.md](AGENTS.md) gives coding agents working on this repository its layout, conventions and test commands.

## Search page and command line

The search page runs on your own computer at a `127.0.0.1` address. Search **2014 MU69** or **Ultima Thule** to find Arrokoth, open a record to see its orbital elements and copy it as JSON, or try **Distant TNOs** to browse by perihelion. Keep the terminal open while you use it and press Ctrl+C to stop.

Run the command line from the repository root:

```sh
python -m orbit_atlas Sedna
python -m orbit_atlas "2014 MU69"
python -m orbit_atlas --filters '{"class":"TNO","gt_q_au":50}' --order=-q_au --limit 15
python -m orbit_atlas.orbit_tools predict "2025 NQ549" --utc 2027-08-01T04:00:00Z --observatory X05
python -m orbit_atlas.orbit_tools itf-path "2025 NQ549" --start 2019-01-01 --end 2026-12-13 --radius 30 --growth 1 --control-paths 8
python -m orbit_atlas.orbit_fit "2025 NQ549" T09:t830011
python -m orbit_atlas.duplicates --list --tier A
python -m orbit_atlas.check
python -m orbit_atlas.export TNO-sample.jsonl --class TNO
```

The `--filters` JSON quoting works in PowerShell 7.3+ and Unix shells. Export writes JSON Lines, or Parquet after `python -m pip install pyarrow`, and never overwrites an existing file.

## Features

### Sky Match

Sky Match identifies which known TNO a telescope detection could be. Enter astrometric J2000 RA and Dec in decimal degrees, the UTC exposure midpoint, the telescope's MPC observatory code (X05 for Rubin, W84 for DECam, T09 for Subaru, or any other ground-based site), and a search radius in arcseconds. A second exposure adds a motion check. On the search page, **Load example** fills in two simulated Arrokoth exposures.

Each TNO is propagated from both its JPL orbit and its MPC orbit, so an object can match on either solution. With two exposures, objects inside the radius at both times rank first, then by a score combining position and motion mismatch. Motion is reported in arcseconds per hour, positive east and north.

The model integrates each orbit under the Sun and the eight planets (Earth and the Moon as one body), with the Sun's first-order relativistic term, using an adaptive Dormand-Prince 5(4) integrator in the solar-system barycentric frame, then applies light time and the observatory's position on the rotating Earth. Against JPL Horizons for 110 objects of every class at 0.5 to 25 years from the epoch, the median difference was 0.005 to 0.04 arcseconds in every class; 90% were within 0.15 arcseconds, except near-Earth objects and comets 7 to 25 years out (about 1 and 3 arcseconds). Sedna, Eris and Hektor stay within 0.02 arcseconds at 65 years. The model omits comet outgassing, asteroid masses and the Moon as a separate body, so comets and objects deep in an Earth encounter drift further. More than 100 years from the orbit epoch, predictions fall back to the two-body model (Sun and object only), which drifts by arcminutes within a few years. Every result reports an estimated position error, and orbits with arcs of 30 days or less are flagged. Confirm important matches with JPL Horizons for the same site and time. Supported years are 1972 through 2099.

Earth's position comes from `data/earth.bin`, heliocentric vectors every three days generated with [ERFA epv00](https://github.com/liberfa/erfa/blob/master/src/epv00.c) (`pipeline/build_earth.py` regenerates it). Jupiter, Saturn, Uranus and Neptune come from `data/planets.bin`, JPL DE441 barycenter vectors every 20 days from 1900 to 2100 fetched from Horizons (`pipeline/build_planets.py` regenerates it); Mercury, Venus and Mars, and every planet outside that span, use Standish's approximate elements. Site positions come from the [MPC's list of observatory codes](https://minorplanetcenter.net/iau/lists/ObsCodes.html), saved with its retrieval date in `data/observatories.tsv` (`pipeline/build_observatories.py` regenerates it). Every tool accepts any of its 2,711 ground-based codes, and `predict_orbit` also accepts 500, the geocenter. A code missing from the list, or a spacecraft or roving observer with no fixed place on Earth, is refused with an error naming it. Against JPL Horizons, near-Earth asteroids 0.05 to 0.17 AU away seen from Subaru (T09), Pan-STARRS 1 (F51) and Spacewatch (691) agreed to 0.03 to 0.16 arcseconds, while their parallax moved them 28 to 147 arcseconds from the geocentric position.

### MPC unlinked tracklets

The [MPC Isolated Tracklet File](https://docs.minorplanetcenter.net/mpc-ops-docs/identifications/#the-isolated-tracklet-file-itf) (ITF) lists observations that have not been linked to any known object. Orbit Atlas can index it into a separate local database and search it from Sky Match and the path search. It never adds these observations to the catalog.

```powershell
python -m orbit_atlas.itf_index --db 'D:\OrbitAtlasData\itf.sqlite3' --activate
python -m orbit_atlas.itf_index --status
python -m orbit_atlas.itf_index
```

The first command builds the index (about 4 GB of free space needed) and saves its location in `data/itf-location.json`. The second reports its status, and the third refreshes it. An index built by an earlier version lacks the index that the path search needs and reads the whole file on every search; `python -m orbit_atlas.itf_index --upgrade` adds it in place without downloading. `--source path/to/itf.txt.gz` reuses a downloaded copy, and the `ORBIT_ATLAS_ITF` environment variable overrides the location for one session. A refresh builds and validates a new file before replacing the old one.

Sky Match sorts ITF hits into a **probable same observation** (same station within 2 seconds and 2 arcseconds), a **timestamp-offset lead** (two or more matching positions with agreeing motion), and a **possible archival night** (a different date with consistent tracklet motion). A single coincidence stays an unverified lead. When the index is missing, results say **ITF not searched**.

To search other nights from Sky Match, expand **Search other nights in the MPC Unlinked File** and enter one `UTC,station,RA,Dec[,east_arcsec_h,north_arcsec_h]` row per predicted position.

### Any orbit

`predict_orbit` and `itf_path_search` accept any catalog object or an orbit you supply as JSON: heliocentric J2000 ecliptic `epoch_jd`, `a_au` (or `q_au`), `e` below 1, `i_deg`, `node_deg`, `peri_deg` and `ma_deg` (or `tp_jd`). An optional `"arc": ["first date", "last date"]` marks where the orbit is well constrained. Convert barycentric elements to heliocentric first.

- **Compare your orbit in Sky Match.** Open **Compare with your own orbit** and enter a designation or JSON. The result adds that orbit's predicted position, separation and motion beside the catalog matches.
- **Search unlinked tracklets along an orbit.** Give an orbit, a date range, a radius and how fast the radius grows per day outside the observed arc. Every tracklet on the path is tested against the predicted motion, and tracklets moving the wrong way are dropped. Test any lead with `fit_orbit`.
- **Know how far to trust a prediction.** Every prediction carries a `reliability` rating and an estimated position error. The estimate combines how well the orbit is known (from the catalog's uncertainties and the time since the object was last observed) with the model's own error, calibrated against JPL Horizons. For the 66,632 orbits from arcs of 60 days or less without a sigma, the orbit part comes from a model fitted to the catalog's own short-arc JPL orbits against their later, longer-arc MPC orbits (`pipeline/calibrate_short_arc.py`): the actual offset stays inside its 3-sigma estimate about 90% of the time. `good` means an estimated error under 60 arcseconds. An orbit you supply yourself without a covariance has no uncertainty on record, so it is rated `unknown` and gets no combined estimate, only the model's own error as a lower bound. An orbit seen on one night, or a time inside a close pass of Earth (within 0.01 AU), is rated `unconstrained` and comes with a warning.
- **Fit an orbit to observations.** `fit_orbit` takes an object or orbit and observations (MPC 80-column lines, ITF tracklet ids or path-search leads) and fits the six elements by differential correction, each observation predicted from its own station. A catalog object keeps what its catalog orbit knows through pseudo-observations across its observed arc, weighted by its uncertainty. Observations beyond 3 sigma for the whole set are rejected, and the result says in one sentence whether the observations fit. The fitted orbit carries its covariance, so `predict_orbit` and the path search rate its predictions from that covariance instead of `unknown`.

For example, starting from its one-opposition catalog orbit with a growth of 1 arcsecond per day, the `itf-path` command above finds an unlinked Subaru (T09) tracklet of 2025 NQ549 from 2023-08-13 as its single motion-consistent lead.

**How often does chance produce a lead?** With `--control-paths 8` (`control_paths=8`), the search is repeated along copies of the path shifted a degree or more in ecliptic longitude, where the object cannot be, using the same radius and motion cuts. Every lead those copies find is a coincidence, so `chance_control.expected_chance_leads` measures the false-lead rate for that part of the sky, and each real lead gets `chance_leads_as_close`, the number of equally close chance leads expected per path. For the 2025 NQ549 search above, the shifted paths average about 28 motion-inconsistent leads each and no motion-consistent ones, so a coincidence is an unlikely explanation for the Subaru lead. With a growth of 2, a second Subaru tracklet from the same night, t830012, also falls inside the radius; `fit_orbit` fits t830011 to the catalog orbit at 0.03 arcseconds RMS and rejects t830012, about 700 arcseconds off the fitted orbit. Against 250 searches along fake orbits, the estimate ran about 25% below the chance motion-consistent leads actually found. The control does not rule out a different real object on a similar path.

### Possible duplicates

When JPL and MPC have not yet linked a new designation to an older one, the same body appears as two records. `orbit_atlas/duplicates.py` finds these pairs and stores them in the `possible_duplicates` table without merging anything. The search page and Sky Match show a note such as **May be the same object as 706 Hirundo**.

- **Position match:** a short-arc object (30 days or less, one opposition) has an orbit similar to another record, the two orbits place the body within 60 arcseconds of each other at the short arc's observation midpoint, and the absolute magnitudes agree within 1. Tier A (under 10 arcseconds, 29 pairs) rarely occurs by chance. Tier B (10 to 60 arcseconds, 139 pairs) includes some chance alignments. Comet fragments are skipped.
- **MPC link:** the MPC extended file lists one designation as a secondary of another (5 pairs), or the MPC identifier service links them (1 hand-checked pair).

The `orbit_flags` table marks two MPC solutions fitted with another object's observations under a link MPC later dropped. Sky Match skips them and lists them under `excluded_solutions`. The tables ship with the database. To recompute them, install NumPy and run `python -m orbit_atlas.duplicates` (about two minutes). Check MPC or JPL before treating any pair as one body.

## Repository layout

```text
orbit-atlas/
├── orbit_atlas/            Python package (standard library only)
│   ├── ai_server.py        MCP server for AI agents
│   ├── atlas.py            Lookup, search, web server and CLI
│   ├── ephemeris.py        Shared geometry and orbit integration: UTC, Earth, planets, sites, light time
│   ├── sky_match.py        Detection matching against TNO orbits
│   ├── orbit_tools.py      Predictions and path searches for any orbit
│   ├── orbit_fit.py        Orbit fits to observations (differential correction)
│   ├── itf_index.py        Builds the MPC unlinked-tracklet index
│   ├── itf_query.py        Searches that index
│   ├── fetch.py            Downloads the database from the GitHub Release
│   ├── duplicates.py       Possible-duplicate detection
│   ├── export.py           JSON Lines and Parquet export
│   ├── check.py            Release acceptance checks
│   └── web/                Search page
├── data/
│   ├── manifest.json       Release download URLs and SHA-256 hashes
│   ├── solar_system.sqlite Catalog database (downloaded by fetch)
│   ├── Solar-System.parquet Full catalog export (optional download)
│   ├── TNO.parquet, TNO.jsonl  TNO exports
│   ├── counts.json         Snapshot counts
│   ├── earth.bin           Earth positions for sky predictions
│   ├── planets.bin         Outer-planet positions (DE441) for the integrator
│   └── observatories.tsv   MPC observatory codes and site coordinates
├── pipeline/               Scripts that rebuild the catalog from JPL and MPC
├── tests/                  Unit tests
├── docs/RELEASE.md         Snapshot accounting and checks
├── AI-GUIDE.md             Query guide for AI assistants
├── AGENTS.md               Notes for coding agents working on this repository
├── Open-Atlas.cmd          Windows launcher for the search page
└── Refresh.cmd             Windows launcher for a full rebuild
```

## Data coverage and limits

- **Sources.** JPL SBDB supplies the primary orbits and physical parameters, including all comet records. The MPC extended file supplies primary and secondary designations and a second set of elements. JPL Horizons supplies one epoch of elements for the eight planets and an alternate Pluto orbit, plus the DE441 outer-planet positions in `data/planets.bin`, and the JPL satellite tables supply mean elements for the moons of the planets and Pluto. The Sun is the reference body.
- **Identity.** Records are joined by official identifiers only. A secondary designation that conflicts with another object's primary is excluded and logged in the `conflicts` table. Shared display names stay searchable under each object. Pluto has NAIF ID 999 and minor-planet number 134340. The nine dual-status asteroid and comet aliases come from the MPC list.
- **Outside the database.** The full MPC historical comet archive, satellites of minor planets other than Pluto, and individual observations of cataloged objects. Unlinked observations are available through the optional ITF index.
- **Snapshot.** Orbits and coverage reflect the download date and are never updated automatically. A missing match does not establish a discovery. For current orbits and precise positions, use JPL Horizons with the correct observing site and time.

See [docs/RELEASE.md](docs/RELEASE.md) for the row-by-row accounting of this snapshot.

## Rebuild the catalog

On Windows, `Refresh.cmd` creates a separate virtual environment, installs the build dependencies and builds a fresh snapshot in a new folder. Elsewhere, with Python 3.12 and curl on PATH:

```sh
python -m pip install -r pipeline/requirements-build.txt
python pipeline/build.py fresh-snapshot
```

A rebuild needs about 6 GB of free space. A retry in the same work folder reuses completed downloads; if the upstream counts change mid-run, start in a new folder. Review `pipeline/identity.py` and `pipeline/enrich.py` for changes to dual-status and interstellar aliases before a refresh. To adopt a rebuild, close the search page, back up `data/solar_system.sqlite` and `data/counts.json`, copy the new pair into `data/`, and run `python -m orbit_atlas.check`.

To publish a rebuilt snapshot, package it and attach the files to a new release, then commit the updated `data/manifest.json` and `data/counts.json`:

```sh
python pipeline/package_release.py v1.1.0
gh release create v1.1.0 release-assets/* --title "v1.1.0: <snapshot date>"
```

Each snapshot stays available under its own release tag, so earlier results remain reproducible.

The ephemeris files are separate from the catalog and rarely need rebuilding. `python pipeline/build_planets.py` refetches `data/planets.bin` from Horizons with the standard library alone; `pipeline/build_earth.py` regenerates `data/earth.bin` with pyerfa. Commit either file after a rebuild, then run the tests.

The short-arc uncertainty model can be refitted after a catalog rebuild: `python pipeline/calibrate_short_arc.py sample --out samples.jsonl` measures short-arc JPL orbits against their longer-arc MPC orbits (about 8 minutes on 10 processes), and `python pipeline/calibrate_short_arc.py fit --samples samples.jsonl` prints the new `SHORT_ARC_*` constants for `orbit_atlas/orbit_tools.py` and the before-and-after comparison.

## Development

Run the tests and release checks from the repository root after fetching the database:

```sh
python -m orbit_atlas.fetch
python -m unittest discover tests
python -m orbit_atlas.check
```

One test uses a real ITF index and skips when none is installed.

## Sources, license and citation

**Sources:** [JPL SBDB Query API](https://ssd-api.jpl.nasa.gov/doc/sbdb_query.html), [MPC extended minor planet elements](https://minorplanetcenter.net/Extended_Files/mpcorb_extended.json.gz), [MPC dual-status objects](https://docs.minorplanetcenter.net/mpc-ops-docs/designations/dual-status-objects/), [MPC identifier service](https://docs.minorplanetcenter.net/mpc-ops-docs/apis/query-identifier/), [JPL Horizons](https://ssd.jpl.nasa.gov/horizons/) and [JPL satellite elements](https://ssd.jpl.nasa.gov/sats/elem/). The `provenance` table records each file's download time, SHA-256 and source URL.

**License:** The code is released under the [MIT License](LICENSE). The catalog data in `data/` derives from NASA JPL and Minor Planet Center products and remains subject to their terms; the MIT License covers the code only.

**Citation:** For research use, cite the underlying JPL and Minor Planet Center data products. Orbit Atlas is an independent compilation and is unaffiliated with either organization.
