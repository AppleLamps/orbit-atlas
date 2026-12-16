# Notes for AI agents

## Answering questions with the catalog

Read [AI-GUIDE.md](AI-GUIDE.md) first. Its "Start here" section maps each kind of question to a tool, and its workflows say how to call the tools and report what they return. Use the MCP server (`orbit_atlas/ai_server.py`) when it is connected and call `describe_catalog` first. Without MCP, the same functions are importable from the repository root (`orbit_atlas.atlas`, `orbit_atlas.orbit_tools`, `orbit_atlas.sky_match`), and the guide lists command-line equivalents; read-only SQL on `data/solar_system.sqlite` answers aggregate questions.

When you change a tool, update its MCP description in `ai_server.py` (agents connected over MCP see only that and the server instructions, never this repository) and the guide together.

## Working on the code

- `orbit_atlas/` is the runtime package. It must run on the Python 3.10+ standard library alone; only `ai_server.py` imports a third-party package (`mcp`), and `duplicates.py` uses NumPy only when recomputing its tables.
- Modules import each other absolutely (`from orbit_atlas.sky_match import ...`). Run commands from the repository root with `python -m orbit_atlas...`.
- Data files live in `data/`. `solar_system.sqlite` and `Solar-System.parquet` are GitHub Release assets, ignored by Git; `python -m orbit_atlas.fetch` downloads them using `data/manifest.json`. Open the database read-only. A new snapshot is published with `pipeline/package_release.py` and a new release tag.
- `pipeline/` rebuilds the catalog from JPL and MPC downloads and has its own requirements (`pipeline/requirements-build.txt`).
- Run `python -m orbit_atlas.fetch`, then `python -m unittest discover tests` and `python -m orbit_atlas.check` before committing.
- Local research folders (`cerati-crosscheck/`, `rl00js0-check/`, `skydex-audit/`, `_backup_*/`) are ignored by Git and stay out of the repository.
