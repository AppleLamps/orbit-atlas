# Orbit Atlas • Query guide for AI assistants

Use this snapshot to answer questions about cataloged bodies. For a named object, call get_object or resolve the alias before using orbital data. For aggregate questions, use read-only SQLite on solar_system.sqlite. Return the designations, source, dates and units so the user can check the answer. Keep numeric results at sensible precision.

## What counts as an object

Count rows in objects or catalog. The primary key id is local to the snapshot. It follows JPL SPK IDs for SBDB records and NAIF codes for planets and moons, except Pluto which is keyed by its SBDB ID. Some future builds may assign negative internal IDs for MPC-only objects. Never join bare numeric NAIF codes to asteroid numbers. Plain 399 means asteroid 399. Use naif:399 for Earth or spk:20000399 for the asteroid. Names may be shared. If a search is ambiguous, identify the possible objects before choosing one. The exact alias index is case-insensitive for ASCII. Packed designations require conversion first.

The catalog view is one row per body with the fields of objects and extra MPC metadata. aliases is many-to-one, and a spelling can match multiple bodies. mpc_orbits provides independent MPC data for minor planets. other_orbits carries the Horizons and satellite source records, including repeated records already summarized in objects. Do not count the same orbit twice. conflicts lists excluded secondary associations. provenance gives per-file retrieval time, SHA-256 and source URL.

## Interpretation

- The primary solution for a small body is the JPL SBDB entry, even when the MPC has later observations. orbit_origin records whether SBDB used its own or an external orbit. Use one coherent solution at a time. SBDB and MPC can share observations.
- Orbital lengths are AU, angles degrees, periods and arcs days, diameter km. epoch_jd and tp_jd are Julian dates TDB. a_au is semimajor axis, q_au perihelion for heliocentric orbits, e eccentricity, i_deg inclination, node_deg longitude of ascending node, peri_deg argument of perihelion, ma_deg mean anomaly. Earth MOID is an orbital distance, not a predicted encounter. h_mag is absolute magnitude where supplied. It does not measure diameter.
- The small-body and planet elements are heliocentric with J2000 ecliptic reference. Moon elements are mean, parent-centered and use different frames. For moons use other_orbits.center, frame and details_json. For the two Puck rows the summary uses the later table entry. The Sun is the reference body and has no orbit here.
- class is the SBDB class code for small bodies, the parent for planets and moons. TNO means trans-Neptunian object. The five recognized dwarf planets share the same catalog as other bodies. Restrict heliocentric searches to relevant classes or exclude moons and the Sun.
- first_obs, last_obs, n_obs and arc_days refer to the primary orbit. latest_obs is the later available last-observation date across the two catalogs. It does not change the primary arc length. sigma fields are marginal uncertainties. condition_code is an orbit quality indicator. Never infer a positional error ellipse from it. Values can be null. Never substitute 0 for missing data.
- Searches return catalog matches only. An unmatched observation cannot establish discovery. Use a time-specific ephemeris and observatory for sky positions. High eccentricity alone does not establish an interstellar origin.

## Sky Match

Call `sky_match` via MCP or import it with `from sky_match import sky_match`. The local web server accepts the same named fields as query parameters on `GET /sky-match`. This simulated example uses two exposures of Arrokoth.

```json
{
  "ra_deg": 298.36475, "dec_deg": -19.14028, "utc": "2026-06-01T03:00:00Z",
  "observatory": "X05", "radius_arcsec": 60,
  "ra2_deg": 298.36422, "dec2_deg": -19.14036, "utc2": "2026-06-01T04:00:00Z"
}
```

Use astrometric J2000 degrees, UTC midpoints in 1972 through 2099 and X05 (Rubin) or W84 (DECam). Omit all three second fields for one exposure. The radius applies at the first midpoint. `total` counts candidates before `limit` (default 30, maximum 100). Report `snapshot_utc`, the primary solution and its epoch, separation, motion and arc flags. `short_arc` is true through 30 days and null for unknown arcs.

The offline search covers TNOs only. With two exposures at one site, `score_arcsec` combines first separation and displacement mismatch in quadrature. Lower scores rank first. Motion is east and north in arcseconds per hour over the exposure interval or a centered hour for one position. Treat results as candidates. Two-body propagation omits perturbations, and a small score gives no formal confidence level.

## Example queries

Search by alternate designation and compare independent orbit fits.

```sql
SELECT c.id, c.name, c.designation, c.epoch_jd, c.a_au, c.last_obs,
       m.epoch_jd AS mpc_epoch, m.a_au AS mpc_a, m.last_obs AS mpc_latest
FROM aliases a JOIN catalog c USING(id) LEFT JOIN mpc_orbits m USING(id)
WHERE a.alias = '2014 MU69';
```

Find TNOs that could benefit from more astrometry.

```sql
SELECT designation, name, arc_days, n_obs, n_oppositions, latest_obs,
       q_au, sigma_q_au, condition_code
FROM catalog WHERE class='TNO' AND arc_days<=30
ORDER BY latest_obs ASC NULLS LAST, id LIMIT 30;
```

Count distant TNOs and list the largest perihelia.

```sql
SELECT count(*) FROM objects WHERE class='TNO' AND q_au>50;
SELECT designation,name,q_au,sigma_q_au,a_au,e,i_deg,epoch_jd
FROM objects WHERE class='TNO' AND q_au>50 ORDER BY q_au DESC LIMIT 10;
```

Example AI tool arguments for search_catalog

```json
{"filters":{"class":"TNO","gt_q_au":50},"order":"-q_au","limit":10}
```

A tool page is a subset. To obtain an exact total use COUNT(*) or page until exhausted. If a question requires the current orbit, confirm it with the source instead of describing this snapshot as live.

## Sky Match and unlinked reports

Use the `sky_match` tool with `ra_deg`, `dec_deg`, `utc` (UTC midpoint), `observatory` (X05 or W84), and `radius_arcsec`. Provide `ra2_deg`, `dec2_deg`, and `utc2` together to rank by measured motion. `matches` is deduplicated by object; `orbit_predictions` shows primary and MPC solutions separately. A `first_exposure_only` result missed the requested radius at the second epoch.

The separate `itf` result distinguishes `not_installed`, `unavailable`, and `searched`. State the snapshot date and whether it was searched. Keep same-observation candidates (2 s and 2″ at the same station), timing-offset leads, and possible archival nights separate. Only call an archival night a motion-consistent lead when the API returns `possible_additional_night`; never present any result as an official linkage. Supply `itf_waypoints` as newline-separated `UTC,station,RA,Dec[,east_arcsec_h,north_arcsec_h]` using genuine predictions to search other dates. No network requests are made by Sky Match.
