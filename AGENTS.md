# Notes for AI agents

## Answering questions with the catalog

Use the MCP server (`orbit_atlas/ai_server.py`) when it is connected; call `describe_catalog` first. Without MCP, import the package from the repository root (`from orbit_atlas.atlas import lookup, search`) or run read-only SQL on `data/solar_system.sqlite`. Read [AI-GUIDE.md](AI-GUIDE.md) before interpreting results: it covers identifiers, units, primary and alternate orbit solutions, and how to report candidates.

## Working on the code

- `orbit_atlas/` is the runtime package. It must run on the Python 3.10+ standard library alone; only `ai_server.py` imports a third-party package (`mcp`), and `duplicates.py` uses NumPy only when recomputing its tables.
- Modules import each other absolutely (`from orbit_atlas.sky_match import ...`). Run commands from the repository root with `python -m orbit_atlas...`.
- Data files live in `data/`. `solar_system.sqlite` and `Solar-System.parquet` are GitHub Release assets, ignored by Git; `python -m orbit_atlas.fetch` downloads them using `data/manifest.json`. Open the database read-only. A new snapshot is published with `pipeline/package_release.py` and a new release tag.
- `pipeline/` rebuilds the catalog from JPL and MPC downloads and has its own requirements (`pipeline/requirements-build.txt`).
- Run `python -m orbit_atlas.fetch`, then `python -m unittest discover tests` and `python -m orbit_atlas.check` before committing.
- Local research folders (`cerati-crosscheck/`, `rl00js0-check/`, `skydex-audit/`, `_backup_*/`) are ignored by Git and stay out of the repository.
