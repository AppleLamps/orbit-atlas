# Sky Match beyond TNOs: design note

Status: design for review, not built. Measured on the 2026-12-16 snapshot in December 2026.

Sky Match checks a measured position against the catalog's 8,483 TNOs (both JPL and MPC solutions). The other 1.59 million asteroids and comets are never checked, so a main-belt asteroid or comet never matches. This note proposes a precomputed sky index that extends the check to every elliptical small body, and it reports timings from a prototype built over the whole catalog for 60 days.

## Summary

| | Value |
|---|---|
| Proposal | A sky index per calendar year: for every 4-day bucket and every 2° sky cell, the bodies whose path crosses that cell, plus each body's osculating elements at the start of the year |
| Query flow | Cell lookup, two-body screen from the year's elements, perturbed refine of the survivors |
| Query time (prototype, all 1,602,258 elliptical small bodies, 60" radius) | Median 0.077 s, 90th percentile 0.27 s, worst 1.1 s; the true body passed the screen in 200 of 200 |
| Query time at a 600" radius (2-day buckets) | Median 0.54 s, 90th percentile 2.3 s, worst 5.7 s (the perturbed refine of about 13 matches dominates) |
| For comparison | Today's TNO-only Sky Match: 0.75 s. A brute-force two-body pass over every body: about 40 s |
| Size | About 0.5 GB per year (455 MB of cells, 38 MB of elements) |
| Build time | About 18 CPU-hours per year of span: about 1.8 hours on 10 processes |
| Storage | One optional GitHub Release asset per year, listed in `data/manifest.json` and downloaded on request |

## Why an index

**Brute force is too slow.** Predicting every body at query time took 22.6 s to load 1.6 million orbits from the database and 16.9 s for their two-body positions: about 40 s per query, before any perturbed refinement.

**It is also inaccurate away from the epoch.** 95% of catalog orbits share the epoch JD 2461200.5 (2026-06-09). Two-body positions from those elements drift by about 0.001 AU × years² for orbits within 7 AU of the Sun. That is arcminutes to degrees a few years out, so a screen from the catalog elements alone would need margins that admit thousands of bodies.

**Bodies move too fast for a single snapshot.** Measured on 40 bodies per class, the daily sky motion is:

| Class | Bodies | Median (°/day) | 90th percentile | Maximum |
|---|---|---|---|---|
| Near-Earth (APO, ATE, AMO, IEO) | 43,426 | 0.63 | 1.17 | 2.86 |
| Main belt (MBA, IMB, OMB, MCA) | 1,530,373 | 0.33 | 0.52 | 0.65 |
| Jupiter trojans | 16,886 | 0.09 | 0.14 | 0.18 |
| TNOs and Centaurs | 9,653 | 0.015 | 0.09 | 0.22 |
| Comets (elliptical) | 1,810 | 0.07 | 0.28 | 0.35 |

So the index has to be indexed by time as well as by sky position.

## The index

One SQLite file per calendar year, opened read-only.

| Table | Contents | Size per year |
|---|---|---|
| `meta` | Year, snapshot date, bucket length, cell grid, build model, margins | negligible |
| `bodies` | Dense number, catalog id, solution | about 20 MB |
| `elements` | For each body, osculating heliocentric elements (a, e, i, node, argument of perihelion, mean anomaly) at 1 January 0h TT, from the perturbed model, as six 32-bit floats | 38 MB |
| `cells` | (bucket, cell) → count and the sorted dense numbers of the bodies there, delta-encoded as varints and zlib-compressed | about 455 MB |

- **Buckets.** A bucket is 4 days, counted from 1 January.
- **Cells.** The cells are the 2° RA/Dec grid the ITF index already uses (`itf_index.cell`, 16,200 cells), so the cone search in `itf_query._cells` is reused.
- **Precision.** 32-bit floats hold the angles to about 0.1", far below the screen's margin.

**Which bodies.** The primary (JPL) solution of every elliptical small body. TNOs keep today's path, with both solutions and unchanged results; the index adds the other classes. Indexing MPC alternate solutions for every body would double the size, for little gain outside the TNOs, where the two solutions most often differ.

**Filing.** For each body:
1. Compute its geocentric two-body position from the year's elements every day, or every 6 hours when its perihelion is inside 1.3 AU.
2. File the body under the cell of each sample in each bucket.
3. A sample on a bucket boundary belongs to both buckets.

The prototype filed 1.73 cells per body per 4-day bucket.

**Margins.**
- **Lookup margin.** The lookup adds a margin to the search radius. It covers half a sample step of motion: at most 0.33° for the main belt (0.65°/day, daily samples) and 0.36° for near-Earth objects (2.9°/day, 6-hourly samples). It also covers topocentric parallax, at most 0.24° for bodies more than 0.01 AU from Earth. The prototype used 0.5°; the design should use 0.6° to cover both terms at once.
  - Bodies within 0.01 AU of Earth during a bucket are flagged and always passed to the screen. `reliability()` already rates such positions `unconstrained`.
- **Screen margin.** The two-body screen admits bodies within the radius plus 120".
  - Measured on 25 bodies per class against the perturbed model, two-body positions from elements osculating at most six months earlier were off by a median of 0.7" (TNOs) to 7" (near-Earth).
  - The largest offset was 41" (main belt), so 120" is about three times the worst case.
  - At a full year the near-Earth sample reached 1,375" after a close approach. Bodies that pass within 0.05 AU of Earth during a year should therefore get elements at the start of each month for that year; they are a few thousand rows.

## Size

Entries per year, from the prototype's full-catalog run (60 days, scaled by 365/60):

| Bucket | Cells per body per bucket | Entries per year | Packed cells per year |
|---|---|---|---|
| 1 day | 1.18 | 691 M | about 1.3 GB (estimated at 1.85 bytes per entry) |
| 2 days | 1.36 | 399 M | 746 MB (measured: 122.6 MB for 60 days, 1.87 bytes per entry) |
| **4 days** | 1.73 | 253 M | **455 MB** (measured: 74.8 MB for 60 days, 1.80 bytes per entry) |
| 8 days | 2.39 | 175 M | about 320 MB (estimated) |

**Bucket length.** 4 days is the proposal: it ran as fast as 2 days (median 0.077 s against 0.083 s) at 61% of the size. 8 days would save another 30% for about 1.4 times as many candidates; that was estimated from the entry counts, not measured.

**Span.**
- **Default:** a four-year span (the snapshot year, one year before and two after: 2025 to 2028 for this snapshot), about 2 GB.
- **Archive:** earlier years for ITF-era archives are optional, about 0.5 GB each. The ITF runs from 1858 to 2026, but its observations are dense only in recent decades.

## Build time

The build has two steps per year of span:
1. Integrate each body with the perturbed model from its catalog epoch across the span, writing its state on each 1 January.
2. File the two-body samples.

**Integration.** Measured on 25 bodies per class, integration cost grows linearly with the span:

| Class | Bodies | Seconds per body per year of span | CPU-seconds per year of span |
|---|---|---|---|
| Main belt | 1,530,373 | 0.026 | 39,200 |
| Near-Earth | 43,426 | 0.065 | 2,800 |
| Comets | 1,810 | about 0.12 | 200 |
| Jupiter trojans | 16,886 | 0.010 | 160 |
| TNOs and Centaurs | 9,653 | 0.0007 | 7 |
| Total | | | about 42,400 (11.8 CPU-hours) |

**Filing.** 32 to 36 µs per sample including filing (two runs), 642 million samples per year: about 20,500 to 23,000 CPU-seconds (5.7 to 6.4 CPU-hours).

**Total.** About 18 CPU-hours per year of span:
- **Default four years:** about 7 hours on 10 processes.
- **Ten years:** about 18 hours.

The integration rates come from small samples, and close approaches cost more (one main-belt body took 0.66 s for a year against a median of 0.05 s), so treat these as ±50%.

The index depends on the catalog elements, so it is rebuilt with each snapshot. That means one step, `pipeline/build_sky_index.py`, before `package_release.py`.

## Where it is stored

- **Release assets.** Each year is a release asset (`sky-index-2027.sqlite`, about 0.5 GB). That stays under GitHub's 2 GiB limit per asset, which a single multi-year file would pass. The file is already compressed internally, so gzip would gain little.
- **Manifest.** `data/manifest.json` lists each year with `"required": false`, its size and its SHA-256, as it does for `Solar-System.parquet`.
- **Download.** `python -m orbit_atlas.fetch --sky-index 2025-2028` downloads chosen years.
- **Location.** A location file like `data/itf-location.json` lets the files live on another drive.
- **Without it.** Without the index, Sky Match behaves as today and says that only TNOs were checked.

## Query flow

1. **Bucket.** From the exposure midpoint (UTC), pick the year file and the 4-day bucket. Compute the observatory's position, as today.
2. **Cell lookup.** List the cells within the radius plus the lookup margin around the measured position, using the cone logic of `itf_query._cells`. Read those rows and union their bodies. With a second exposure, use the union for both buckets.
   - Prototype: 2 cells median (4 at most), 1,960 candidates median (11,440 at most), 0.8 ms median.
3. **Two-body screen.** Load the candidates' elements for that year and compute two-body topocentric positions. Keep those within the radius plus 120". With two exposures, apply today's motion check.
   - Prototype: 0.013 s median to load the elements and 0.023 s median to screen; 2 survivors median, 8 at most, at a 60" radius.
4. **Perturbed refine.** Predict each survivor with the existing perturbed model from its catalog elements, so a match agrees exactly with `predict_orbit`. Keep those within the radius, and attach `reliability()` as today, including the Phase 3 short-arc estimate.
   - Prototype: 0.040 s median, 0.97 s worst at 60"; 0.52 s median, 5.6 s worst at 600".
   - Today's `REFINE_LIMIT` of 300 still applies to very wide radii.
   - Refining from the year's osculating state instead would bound each integration to one year, which would help for times far from the catalog epoch. It changes positions only at the model's own precision.
5. **Rank and report.** Rank by `score_arcsec` as today. Each match gets its `class`, and `catalog_status` names the classes checked and the index year. The ITF check is unchanged.

Times outside the installed years fall back to today's TNO-only path, with a note naming the missing year.

Prototype timings, all 1,602,258 elliptical small bodies, X05, synthetic detections:

| Configuration | Queries | Median | 90th percentile | Worst | True body passed the screen |
|---|---|---|---|---|---|
| 4-day buckets, 60" radius | 200 | 0.077 s | 0.27 s | 1.1 s | 200 |
| 2-day buckets, 60" radius | 200 | 0.083 s | 0.26 s | 1.3 s | 200 |
| 2-day buckets, 600" radius | 60 | 0.54 s | 2.3 s | 5.7 s | 60 |

## What changes for users and agents (when built)

- **Results.** Sky Match returns asteroids and comets as well as TNOs, each with `class` and `reliability`.
- **Wording.** The "TNOs only" statements in the MCP instructions, the `sky_match` description, AI-GUIDE.md and README become conditional on the index being installed.
- **Status.** `describe_catalog` reports the installed index years, as it reports the ITF.
- **Web page.** The page says which classes and years were checked.

## Alternatives considered

- **Brute force at query time:** about 40 s per query, and inaccurate far from the epoch (see above).
- **Per-body Chebyshev ephemerides,** as in JPL's SPK files. These would remove the screen and most refinement, but would cost more to store. A rough estimate at 30 coefficients per 32-day segment is about 2 GB per year; it was not prototyped.
- **HEALPix cells instead of the 2° RA/Dec grid:** these are more uniform near the poles. The RA/Dec grid reuses the ITF code, and the poles hold few bodies.
- **Topocentric filing per observatory:** this is unnecessary, because the parallax fits inside the lookup margin for all but the closest approaches, which are flagged.

## Risks and open questions

- **What the prototype measured.**
  - The 200 of 200 recall tests the index mechanics only. The prototype used synthetic detections made from the same two-body elements it indexed.
  - A real detection of a poorly known orbit can lie outside the radius, as today. The radius should cover `position_error_arcsec_estimate`.
  - The prototype's span (2027-01-01 to 2027-03-01) sits about seven months from the catalog epoch. It used catalog elements in place of yearly osculating elements and did not exercise the integration step of the build. The integration costs above come from separate measurements.
- **Build cost** is hours per snapshot, and the release grows by about 2 GB for the default span.
- **Comets** have non-gravitational forces the model omits. They would be included with the existing comet warning.
- **Speed.** Pure Python bounds the screen at about 10 µs per candidate. An optional NumPy path could vectorize it, but the runtime package must stay standard library only, so that path would only be an option.
- **Candidate counts** depend on the sky region. The worst prototype query loaded 11,440 candidates (about 0.15 s to screen). Dense opposition fields in the ecliptic at wide radii are the slow case.

## Prototype

[`sky-index-prototype.py`](sky-index-prototype.py) (standard library only, not part of the package) reproduces these measurements:

```sh
python docs/sky-index-prototype.py build --out sky-index-proto.sqlite3 --bucket-days 4
python docs/sky-index-prototype.py query --index sky-index-proto.sqlite3 --radius 60 --queries 200
```

`build` takes about 6 minutes on 10 processes and writes about 300 MB.
