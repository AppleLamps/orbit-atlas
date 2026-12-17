# Orbit Atlas • Guide for AI agents

Orbit Atlas is an offline snapshot of about 1.6 million solar-system bodies from JPL SBDB and the Minor Planet Center, an orbit integrator for sky positions, and an optional local index of the MPC Isolated Tracklet File (ITF), the observations not yet linked to any known object. Nothing is live and nothing goes to the internet. The MCP server carries a short version of this guide in its instructions and tool descriptions; this file adds the detail.

## Start here

1. Call `describe_catalog` once. Note `snapshot_date` (state it in every answer) and `itf.status` (`installed` or `not_installed`; `itf_path_search` and Sky Match's ITF check need it).
2. Pick the tool from the table below. If a question names an object, resolve it with `get_object` first and use its designation or `id:N` from then on: names can be shared (Io is a moon and asteroid 85).
3. Read every `summary`, `note`, `notes`, `message` and `warning` field before answering, and pass warnings on.
4. Report the snapshot date, the identifiers, units, and for positions the `reliability.level` and `position_error_arcsec_estimate`.

| The question | Tool | Key arguments | Read first in the result |
|---|---|---|---|
| What is X? Its orbit, size, observation dates, other names | `get_object` | `identifier` | `matches`, `note`, `records[]` |
| Which objects, or how many, meet conditions? | `search_catalog` | `filters`, `order`, `limit` | `total_matching`, `notes`, `rows[].orbit_quality` |
| Where is X, or an orbit I have, in the sky at a time? | `predict_orbit` | `orbit`, `utc`, `observatory` | `ra_deg`, `dec_deg`, `reliability`, `warning` |
| I measured a moving source from a ground-based telescope; is it a known TNO? | `sky_match` | `ra_deg`, `dec_deg`, `utc`, `observatory`, `radius_arcsec` (+ second exposure) | `catalog_status`, `matches[]`, `note`, `itf` |
| Was X, or a candidate orbit, observed on other nights in unlinked data? | `itf_path_search` | `orbit`, `start`, `end`, `radius_arcsec`, `growth_arcsec_per_day`, `control_paths: 8` | `summary`, `leads[]`, `chance_control` |
| Does this lead, tracklet or set of observations belong to X or an orbit? | `fit_orbit` | `orbit`, `observations` (MPC 80-column lines, ITF tracklet ids, leads), `sigma_arcsec` | `verdict`, `summary`, `tracklets[]`, `rms_arcsec`, `observations[]`, `rejected`, `notes` |
| Field names, units, counts, ITF status | `describe_catalog` | none | `snapshot_date`, `itf`, `fields`, `filters` |

What the tools cannot do: give live or current orbits; search the sky for all object classes at once (Sky Match covers TNOs only, so a main-belt asteroid or comet never matches there); predict positions as seen from a spacecraft or roving observer (only ground-based MPC observatory codes and 500, the geocenter, are accepted); or make official identifications. Say so, and point to JPL Horizons, MPChecker, SkyBoT or the MPC.

## Workflows

**Facts about an object.** `get_object` with the name or designation. One match: answer from `records[0]`, giving the snapshot date. Several matches: name the candidates by designation and choose by context or ask. No match: say so; there is no fuzzy matching, so try another designation form.

**Counting or ranking.** `search_catalog` with filters and `limit: 1` returns the exact count in `total_matching`. For a ranking, read `notes` first: extreme values of `q_au` or `a_au` are often placeholder orbits, so add `{"max_condition_code": 5}` or report each row's `orbit_quality`. Sparse fields such as `diameter_km` rank only the few objects that have them; the notes say how few.

**Sky position.** `predict_orbit` with the designation, a UTC time ending in Z and the site. Quote RA and Dec no more precisely than `position_error_arcsec_estimate`. For `weak`, say the position is approximate; for `unconstrained` or `unknown`, give it only as the centre of a search, never as where the object is.

**Is my detection a known TNO?** `sky_match` with the measured astrometric J2000 position, the exposure midpoint in UTC, the site and a radius (60 arcsec suits most TNOs). Add the second exposure (`ra2_deg`, `dec2_deg`, `utc2`) whenever there is one: matching motion is much stronger evidence than position. A match is a candidate identification. No match means no cataloged TNO is near; the object may still be a known asteroid or comet, so the user should check MPChecker or SkyBoT. It never establishes a discovery.

**Precovery and recovery in the ITF.** Check `describe_catalog.itf.status` is `installed`. Then call `itf_path_search` with the object or orbit, the date window and `control_paths: 8`:

1. Start with `radius_arcsec: 30`. For a well-observed object, `growth_arcsec_per_day: 0` is enough inside a few years of its arc. For a short arc (weeks, one opposition), start with `growth_arcsec_per_day: 1` and `max_radius_arcsec: 1800`.
2. Read `summary`, then `chance_control.expected_chance_leads.motion_consistent`. If there is no convincing lead, widen in steps (growth 2, then 5, raising `max_radius_arcsec` to 3600 or 7200) and stop when the expected motion-consistent chance leads approach 1: beyond that, coincidences swamp real detections.
3. Size the radius from `predict_orbit`'s `uncertainty_3sigma_arcsec_estimate` at the near and far ends of the window, choosing `radius_arcsec` and `growth_arcsec_per_day` so the radius covers twice the estimate at both. When `uncertainty_source` is `short_arc` (an orbit from 60 days or less with no sigma), the estimate is calibrated against the catalog's own short-arc orbits: the actual offset stayed inside it about 90% of the time and inside twice it about 96% (for TNOs and Centaurs, 84% and 92%). 2025 NQ549, with a 22-day arc, has an 889 arcsec estimate on 2023-08-13, and its Subaru tracklet from that night sits 550 arcsec from the prediction. For `sigma_a_au` the estimate leans high on short arcs (a median of 13 times the actual offset), and `condition_code` (arcs over 60 days without a sigma) was not calibrated this way, so with those sources widen in steps as in step 2 instead.
4. Report each lead with `station`, `utc`, `separation_arcsec` against `search_radius_arcsec`, `status` and `chance_leads_as_close`, plus the ITF snapshot date. Several motion-consistent leads on one night are alternatives: at most one can be the object, and `summary` says so. A lead is unconfirmed until an orbit fit that includes it succeeds; say so.
5. Test each promising lead with `fit_orbit`: pass the same object or orbit and the lead itself (or its tracklet id, `T09:t830011`). Pass same-night alternatives together: the one that is not the object is rejected, and the verdict is then `partly fits`, with `tracklets[]` saying which one fits. Report `verdict`, each tracklet's `result`, `rms_arcsec`, the residuals and anything in `rejected`. A lead that fits is a stronger candidate, still not an official linkage; one that does not fit is not the object on this orbit.

**Does a lead or a set of observations fit?** `fit_orbit` with the object or orbit and the observations: MPC 80-column lines, ITF tracklet ids or `itf_path_search` leads, mixed freely. Set `sigma_arcsec` to the astrometric accuracy (0.5 by default; 0.1 to 0.2 for Rubin or Subaru). Report the one-sentence `summary`, `rms_arcsec` and the rejected observations, and for a catalog object how far the fit moved the catalog orbit (`anchor.largest_shift_arcsec`). The fitted `orbit` can be passed to `predict_orbit` or `itf_path_search` to look for more nights; its predictions carry an uncertainty from its own covariance.

## Connecting

- **MCP:** run `orbit_atlas/ai_server.py` with a Python that has `mcp>=1.12,<2` installed. Tools: `describe_catalog`, `get_object`, `search_catalog`, `sky_match`, `predict_orbit`, `itf_path_search`, `fit_orbit`. Every argument has a description in its schema. This guide is also the `orbit-atlas://guide` resource.
- **Python:** from the repository root, `from orbit_atlas.atlas import lookup, search`, `from orbit_atlas.sky_match import sky_match`, `from orbit_atlas.orbit_tools import predict_orbit, itf_path_search`, `from orbit_atlas.orbit_fit import fit_orbit`. The functions take the same arguments as the MCP tools; `search` returns a list of rows, and `atlas.coverage(filters)[1]` counts matches.
- **Command line:** from the repository root, `python -m orbit_atlas Sedna` looks up an object, `python -m orbit_atlas.orbit_tools predict "2025 NQ549" --utc 2027-08-01T04:00:00Z --observatory X05` predicts a position, and `python -m orbit_atlas.orbit_tools itf-path "2025 NQ549" --start 2019-01-01 --end 2026-12-13 --radius 30 --growth 1 --control-paths 8` searches the ITF, and `python -m orbit_atlas.orbit_fit "2025 NQ549" T09:t830011` fits an orbit to tracklets (`--mpc80 FILE` adds 80-column lines, `--sigma` sets the accuracy). Each prints JSON.
- **SQL:** open `data/solar_system.sqlite` read-only. The tables and views are described below. If the file is missing, run `python -m orbit_atlas.fetch` from the repository root.
- **Files only:** `data/Solar-System.parquet` (all objects; `python -m orbit_atlas.fetch --all` downloads it) and `data/TNO.parquet` (TNOs) carry the catalog view with aliases.

## What counts as an object

Count rows in objects or catalog. The primary key id is local to the snapshot. It follows JPL SPK IDs for SBDB records and NAIF codes for planets and moons, except Pluto which is keyed by its SBDB ID. Some future builds may assign negative internal IDs for MPC-only objects. Never join bare numeric NAIF codes to asteroid numbers. Plain 399 means asteroid 399. Use naif:399 for Earth or spk:20000399 for the asteroid. Names may be shared. If a search is ambiguous, identify the possible objects before choosing one. The exact alias index is case-insensitive for ASCII. Packed designations require conversion first.

The catalog view is one row per body with the fields of objects and extra MPC metadata. aliases is many-to-one, and a spelling can match multiple bodies. mpc_orbits provides independent MPC data for minor planets. other_orbits carries the Horizons and satellite source records, including repeated records already summarized in objects. Do not count the same orbit twice. conflicts lists excluded secondary associations. provenance gives per-file retrieval time, SHA-256 and source URL.

## Interpretation

- The primary solution for a small body is the JPL SBDB entry, even when the MPC has later observations. orbit_origin records whether SBDB used its own or an external orbit. Use one coherent solution at a time. SBDB and MPC can share observations.
- Pluto's `additional_orbits` entry from Horizons is for body 999, Pluto itself, while the SBDB and MPC orbits follow the Pluto–Charon system. Its elements differ (inclination 16.95 against 17.15 to 17.18 degrees) and in testing its positions differed from Horizons' Pluto by about 14 arcseconds. For Pluto's position, use the MPC solution.
- When an object's MPC solution is flagged in `orbit_flags`, that fit includes another object's observations. Its opposition count and MPC dates are withheld everywhere (`mpc_fields_withheld`): records show `n_oppositions` and `mpc_last_obs` as null and `latest_obs` equal to the JPL `last_obs`, and search filters and sorting use those same values. `mpc_orbit` still shows the flagged solution as published, marked `flagged`; do not use it.
- Packed MPC designations (K14M69U) are unpacked automatically; `get_object` reports `unpacked_designation`.
- `naif_id` gives the NAIF ID for planets, moons and Pluto (from the `naif:` alias).
- Sky Match reports both `snapshot_utc` and `snapshot_date`; both hold the snapshot's UTC date (`snapshot_utc` stays for compatibility).
- Orbital lengths are AU, angles degrees, periods and arcs days, diameter km. epoch_jd and tp_jd are Julian dates TDB. a_au is semimajor axis, q_au perihelion for heliocentric orbits, e eccentricity, i_deg inclination, node_deg longitude of ascending node, peri_deg argument of perihelion, ma_deg mean anomaly. Earth MOID is an orbital distance, not a predicted encounter. h_mag is absolute magnitude where supplied. It does not measure diameter.
- The small-body and planet elements are heliocentric with J2000 ecliptic reference. Moon elements are mean, parent-centered and use different frames. For moons use other_orbits.center, frame and details_json. For the two Puck rows the summary uses the later table entry. The Sun is the reference body and has no orbit here.
- class is the SBDB class code for small bodies, the parent for planets and moons. TNO means trans-Neptunian object. The five recognized dwarf planets share the same catalog as other bodies. Restrict heliocentric searches to relevant classes or exclude moons and the Sun.
- first_obs, last_obs, n_obs and arc_days refer to the primary orbit: they describe the observations JPL's current fit uses, so first_obs can be much later than the discovery (Ceres shows 1995). latest_obs is the later available last-observation date across the two catalogs. It does not change the primary arc length. sigma fields are marginal uncertainties. condition_code is an orbit quality indicator. Never infer a positional error ellipse from it. Values can be null. Never substitute 0 for missing data.
- Dates are YYYY-MM-DD text, but years before 1000 are not zero-padded (962-04-02, -43-07-23), so plain text comparison in raw SQL puts them in the wrong place. search_catalog compares and sorts dates in time order.
- Searches return catalog matches only. An unmatched observation cannot establish discovery. Use a time-specific ephemeris and observatory for sky positions. High eccentricity alone does not establish an interstellar origin.

## Any orbit

`predict_orbit(orbit, utc, observatory)` and `itf_path_search(orbit, start, end, radius_arcsec, growth_arcsec_per_day, max_radius_arcsec, limit, include_inconsistent, control_paths)` accept a catalog designation or JSON heliocentric J2000 ecliptic elements, sent as an object or as text (`epoch_jd`, `a_au` or `q_au`, `e` < 1, `i_deg`, `node_deg`, `peri_deg`, `ma_deg` or `tp_jd`, optional `arc`, `label` and `covariance`). The `orbit` of a `fit_orbit` result can be passed as it is; its `covariance` (a 6x6 matrix of the heliocentric J2000 equatorial position and velocity at `epoch_jd`) sets the position uncertainty. `sky_match` takes the same `orbit` argument and returns `supplied_orbit`. Elements that put the whole orbit inside the Sun (aphelion under 0.00465 AU) or the perihelion under 0.001 AU are rejected; a perihelion between 0.001 and 0.00465 AU is accepted, as for sungrazing comets, with an `orbit_note`. `growth_arcsec_per_day` defaults to 0, so the radius stays fixed outside the observed arc unless you set it; the result notes this, and the precovery workflow above says how to choose it. Every searched result has a one-sentence `summary` of the leads, the chance rate when measured, and same-night alternatives. A window outside the ITF snapshot's dates returns `status: outside_coverage` with no search, and a partly covered window gets a note. In path-search results, `motion_consistent` means the tracklet's measured rate agrees with the prediction, `motion_unverified` means the tracklet is too short to test. A lead's `utc` is the observation nearest the prediction; `tracklet_first_utc` and `tracklet_last_utc` bound the tracklet. An `index_note` in the result means the local ITF index is an older build: searches still work but read the whole file until `python -m orbit_atlas.itf_index --upgrade` is run. `motion_consistent` says nothing about position: a lead can sit far from the prediction, so report `separation_arcsec` and `search_radius_arcsec` with it. Tracklets with the wrong motion are excluded unless requested. State the ITF snapshot date, the radius model and that any lead is unconfirmed.

Set `control_paths` (an even number from 2 to 24; 8 is a good start) to measure how many leads chance alone gives along a path. The search is repeated along copies of the path rotated in ecliptic longitude by at least a degree and always clear of the object, with the same radius and motion cuts, so every control lead is a coincidence with an unrelated tracklet. `chance_control.expected_chance_leads` is the mean per control path for each status, and each lead gets `chance_leads_as_close`: the mean number per control path of leads with its status at least as close relative to the search radius. Report a lead's `chance_leads_as_close` with it. Near 0, chance rarely produces such a lead; near or above 1, a coincidence explains it as easily, and it should not be called a recovery. A zero only means less than `zero_means_below`. Checked against 250 searches along fake orbits, the estimate ran about 25% below the chance `motion_consistent` leads actually found, so treat it as a slight underestimate. It counts chance alignments only: another real object moving along a similar path is not covered, and only a full orbit fit or independent images settle that. `skipped_offsets_deg` lists control paths dropped because they would pass within twice the search radius of the real path or lie beyond 60 degrees; with none left, a note says the chance rate was not measured. Barycentric elements must be converted to heliocentric before use: a `frame` or `center` key naming a barycentric, geocentric or equatorial frame is rejected, and any other unrecognized key is listed in `input_note`. A missing-elements error lists every missing element at once.

## Fitting an orbit

`fit_orbit(orbit, observations, sigma_arcsec=0.5, anchor=True)` says whether observations belong to an orbit. The six unknowns are the heliocentric position and velocity at the orbit epoch. Each observation is predicted from its own station with the same Sun-and-planets model as `predict_orbit`; the partial derivatives are numerical, and the corrections weighted least squares, iterated to convergence (`converged`, `iterations`).

- **Observations.** MPC 80-column optical lines from any ground-based observatory (spacecraft, roving and radar records are refused), ITF tracklet ids (`t830011`, or `T09:t830011` when an id is used at several stations) and `itf_path_search` lead objects. Tracklet ids need the local ITF index; the result then carries `itf_snapshot`. Every observation gets `sigma_arcsec` in each coordinate.
- **Catalog objects keep their catalog orbit.** The catalog does not store the observations behind a known orbit, so the fit adds 30 pseudo-observations: positions the catalog orbit gives across its observed arc, seen from the geocenter, weighted so that they alone determine the semimajor axis as well as the catalog says it is known (`sigma_a_au`, or the condition code's equivalent). `anchor` reports the weight (`sigma_arcsec`), what it was calibrated to, and `largest_shift_arcsec`, how far the fit moved the catalog orbit. An orbit with a `covariance` (an earlier `fit_orbit` result) is held by that covariance instead. Supplied elements without one, and `anchor=False`, fit the observations alone; the elements then only seed the fit.
- **Outliers.** An observation is rejected when its residual lies beyond 3 sigma for the whole set: each of n observations is tested at probability 0.0027/n, so a good observation is rejected about 0.3% of the time however many there are. Each round tries removing each tracklet-night that holds an outlier, and the single worst observation, and keeps whichever leaves the more probable fit; a rejected observation returns if it later falls back inside. `rejected` lists them and `observations[].rejected` marks them.
- **Verdict.** `fits` when the fit converged, nothing was rejected and the chi-square test passes at 3 sigma (`chi_square.probability` at least 0.0027). `partly fits` when some observations were rejected and the rest pass that test: the usual result when same-night alternatives are passed together and one of them is the object. Otherwise `does not fit`: the fit did not converge, every observation was rejected, or the kept ones still fail the test. `summary` says why in one sentence.
- **Tracklets.** `tracklets[]` has one entry per tracklet (MPC 80-column lines without a tracklet name are grouped by station and `night`), in input order, with `observations`, `rejected` (how many), `largest_residual_sigma` and `result`: `rejected` (all its observations), `partly rejected` (some of them), or else `fits` or `does not fit`, following the kept observations. With an anchor the degrees of freedom are twice the observations; without one, six fewer. Fewer than four observations without an anchor cannot test six unknowns, and the summary says any orbit through them would fit.
- **Output.** `rms_arcsec` (per coordinate, over the kept observations), `observations[]` with `residual_ra_arcsec` and `residual_dec_arcsec` (observed minus computed; RA scaled by cos Dec) and `residual_sigma`, `orbit` (the fitted elements, `arc` and `covariance`), `element_sigmas` (1-sigma), and `starting_orbit`. When the residuals exceed `sigma_arcsec`, the covariance is scaled up by the reduced chi-square and a note says so. `orbit` is null when the best fit is unbound, which happens for short arcs that cannot fix the distance (RL00js0's 29 days of Rubin data alone); add older observations or anchor to a catalog orbit.

Checked on synthetic data (20 noise draws each of Arrokoth, Ceres and Anteros, 16 to 18 observations from three stations, 0.2 arcsec noise, a perturbed start): every fit converged and returned `fits`, and the truth lay inside the 99.7% covariance ellipsoid every time. 2025 NQ549's two Subaru tracklets from 2023-08-13 are told apart: t830011 fits at 0.03 arcsec RMS and t830012 does not; passed together, the verdict is `partly fits`, with t830012 rejected. A fit is evidence for a linkage, and only the MPC makes official ones; a fit also cannot rule out another real object on a similar path.

## How far to trust a position

Positions here come from integrating the orbit under the Sun and the eight planets (Earth and the Moon as one body), up to 100 years from the orbit epoch; beyond that they fall back to a two-body model (the Sun and the object only), and the `model` field of a `predict_orbit` result says which applied. Comet outgassing, asteroid masses and the Moon as a separate body are not modelled. Two things limit them, and every `predict_orbit`, `itf_path_search` and Sky Match result (each catalog match, and a supplied orbit) reports both under `reliability`:

- `uncertainty_3sigma_arcsec_estimate`: how well the orbit itself is known. It is the drift along the orbit implied by `sigma_a_au` over the time since the object was last observed (`years_outside_observed_arc`), projected onto the sky. SBDB moves most epochs to 2026, so the time since the last observation matters far more than the epoch. `uncertainty_source` says where it came from: `covariance` for an orbit from `fit_orbit` (the fitted covariance carried to the requested time through the same model, its 1-sigma major axis tripled), `sigma_a_au`, `short_arc` for the 66,632 orbits from an arc of 60 days or less that have a condition code and no sigma, or `condition_code` for the other 12,540 orbits with a condition code and no sigma (longer arcs). `short_arc` is a model of the actual error fitted to the catalog's own short-arc orbits, described below. For `condition_code`, the condition code is defined by how fast the position runs off along the orbit, so the middle of its class stands in for the 3-sigma drift; that version is coarser and leans high (median 1.8 times Horizons across 398 predictions, within a factor of 10 for 87%). It is `null` when there is none: a supplied orbit without a covariance, or a catalog orbit with no condition code and no sigma.
- `model_error_arcsec_estimate`: the model's own error, which grows with the time from the orbit epoch (`years_from_epoch`). For the integrated model it is at least 0.01 arcseconds and grows as about 5e-10 AU x years^2 for orbits beyond 7 AU, 5e-9 AU x years^2 for orbits that come within 7 AU of the Sun, and 2e-8 AU x years^2 for comets: hundredths of an arcsecond for a TNO even 65 years out, and under an arcsecond for a main-belt asteroid 15 years out. For the two-body fallback it is about 0.002 AU per year for distant orbits and 0.012 AU per year for closer ones: arcminutes to degrees.
- `position_error_arcsec_estimate` combines the two. It is `null` whenever the orbit uncertainty is `null`, because the model error alone would look far more precise than the orbit deserves; `model_error_arcsec_estimate` is then a lower bound and the warning says the true error cannot be estimated. Values are capped at 648,000 arcseconds (180 degrees), which means the object could be anywhere on the sky.

These estimates were calibrated against JPL Horizons (December 2026). Against Horizons' 3-sigma values for 396 predictions of 132 objects, the orbit estimate was within a factor of 3 for two-thirds and within a factor of 10 for 92%. The integrated model was checked on 660 positions of 110 objects at 0.5 to 25 years from the epoch: the median difference from Horizons was 0.005 to 0.04 arcseconds in every class and 90% were within 0.15 arcseconds, except near-Earth objects and comets 7 to 25 years out (about 1 and 3 arcseconds at the 90th percentile; the worst were 11 and 9 arcseconds). The model-error estimate is a typical value; single objects differ by a factor of about 5, and comets and objects after close Earth encounters by more. Use the estimates to size a search radius and to decide how precisely to quote a position. They are never a formal error.

The `short_arc` estimate was calibrated against the catalog itself (`pipeline/calibrate_short_arc.py`, December 2026). 22,957 objects have a JPL orbit from an arc of 60 days or less and an MPC orbit observed at least 180 days longer; at dates inside the MPC arc but outside the JPL arc, the MPC orbit stands in for the truth, so the JPL orbit's offset from it is the actual error. A sample of 3,741 of them, stratified by class, arc length, condition code, time outside the arc and orbit origin, gave 17,141 positions up to 24 years after the arc and 2,177 before it. A median regression of the actual offset on the time outside the arc, the arc length, the heliocentric and geocentric distances and the condition code (with its own distance term beyond 6 AU) was fitted to half the objects, then multiplied by 4.45 to give 3 sigma, because the median of a one-dimensional Gaussian error is 0.674 sigma. On the other half, for orbits without a sigma, after the arc and before it:

| Ratio of 3-sigma estimate to actual offset | Condition-code estimate (old) | `short_arc` estimate (new) | A Gaussian 3 sigma |
|---|---|---|---|
| Median | 28 and 67 | 6.3 and 8.5 | 4.45 |
| Within a factor of 3 | 15% and 16% | 28% and 25% | 32% |
| Within a factor of 10 | 32% and 28% | 61% and 60% | 76% |
| Actual offset inside the estimate | 94% and 94% | 91% and 90% | 99.7% |
| Actual offset inside twice the estimate | 97% and 99% | 97% and 96% | 100% |

The errors are not Gaussian: a third of positions lie more than a factor of 4 from the model's median, so 3 sigma covers about 90% of cases. TNOs and Centaurs (97 objects in the sample) were covered 84% of the time, and 92% at twice the estimate. Arcs under 2 days, which stay `unconstrained`, are overestimated by a median of 25 times. Beyond 9.4 years from the arc, where the sample runs out, the estimate grows in proportion to the time and is untested. The sample holds only objects that were later observed again, which may favour easier orbits.

`level` summarizes them:

- `good`: an estimated position error under 60 arcseconds, a well-determined orbit, and no Earth encounter.
- `weak`: an estimated error from 1 arcminute to 1 degree, or a weakly determined orbit: an arc of 30 days or less, a single opposition, condition code 6 to 8, a sigma above 5% of the value, an object within 0.05 AU of Earth at that time or whose predicted path passes within 0.05 AU of Earth since the epoch, or a comet more than 3 years from its epoch.
- `unconstrained`: an estimated error above 1 degree, condition code 9 (unless `uncertainty_source` is `short_arc`, whose estimate already accounts for the code; the orbit is then at least `weak`), a sigma larger than half the value, a single night of observations, an object within 0.01 AU of Earth at that time, or a predicted path that passes within 0.01 AU of Earth between the epoch and that time (Earth's pull in such an encounter magnifies any error in the orbit). Use the position only as the centre of a wide search, such as `itf_path_search` with a growing radius.
- `unknown`: no uncertainty information: a supplied orbit without a covariance, or a catalog orbit with no condition code and no sigma (about 1,850 bodies, almost all comets, plus Pluto's JPL orbit). The model-error estimate still applies as a lower bound, and `position_error_arcsec_estimate` is `null`.

Whenever a result has a `warning`, pass it on. Never quote an `unconstrained` or `unknown` position as where an object is, and quote positions only to the precision `position_error_arcsec_estimate` supports. When it is `null`, the precision is unknown. In Sky Match, a separation smaller than a match's estimate shows agreement with the catalog orbit; it does not show the orbit is that precise. For a precise position with a formal uncertainty, use JPL Horizons.

For a designation, `predict_orbit` uses the JPL orbit unless the MPC solution's epoch is at least a year closer to the requested time; then it uses the MPC solution and says so in `orbit.solution_note`. This matters for stale JPL orbits: Pluto's JPL orbit has a 2016 epoch, and its 2026 MPC solution lands far closer to Horizons. A flagged MPC solution is never used, and `solution_note` says when one was skipped. Pass `solution="primary"` or `"mpc"` to force one. When the object has possible duplicates, the result lists them with a `duplicate_note`.

`observability.solar_elongation_deg` gives the angle from the Sun. Below 30 degrees the result notes that the object cannot be observed from the ground at night.

The same caution applies to rankings. Sorting by `q_au`, `a_au` or other elements surfaces placeholder orbits first: many of the most extreme values belong to condition-code-9 orbits with sigma_q_au in the thousands of AU. `search_catalog` marks each row's `orbit_quality` and adds a note when placeholders are present. Filter on `condition_code` (for example `{"max_condition_code": 5}`) or report the quality beside each result. Sparse fields mislead rankings too: only 13 of 8,497 TNOs have `diameter_km`, so sorting TNOs by diameter misses Pluto, Eris and every other large TNO. `search_catalog` notes how many matching objects have the sort field.

`search_catalog` returns `rows`, `returned`, `has_more` (page with `offset` while it is true), `snapshot_date` and any `notes`. A limit above 100 is capped, with a note. Bounds that cannot both hold (`gt_q_au` 50 with `lt_q_au` 40) return no rows and a note. `condition_code` is stored as text, but `max_condition_code` accepts 5 or "5".

Times are UTC. `predict_orbit` and `itf_path_search` accept a full time ending in Z or a bare date (read as 00:00 UTC, or the end of the day for a path search's `end`). Sky Match needs the full exposure midpoint.

## Observatories

Every tool takes the MPC observatory code of the site, in any case: X05 (Vera C. Rubin Observatory), W84 (DECam on the Blanco telescope), T09 (Subaru), F51 (Pan-STARRS 1), G96 (Mt. Lemmon Survey), 691 (Spacewatch) or any other of the 2,711 codes with a fixed place on Earth. The coordinates come from the MPC's list (`data/observatories.tsv`, retrieved 2026-12-16 from minorplanetcenter.net/iau/lists/ObsCodes.html; `python pipeline/build_observatories.py` refreshes it), and `describe_catalog.observatories` gives the source and date. `predict_orbit` also accepts 500, the geocenter, which differs from a real site by under 0.3 arcseconds for a TNO and by far more for a nearby object: 28 to 147 arcseconds for near-Earth asteroids 0.05 to 0.17 AU away. Sky Match is topocentric and needs the telescope's own code, so it refuses 500. A code that is not in the MPC list raises an error naming it, and so does a spacecraft or roving observer (C51 WISE, 250 Hubble, 274 JWST, 247): they report their own position with each observation, which these tools do not read. Nothing falls back to the geocenter silently.

Checked against JPL Horizons on 2026-12-16 for the same orbits, the topocentric positions from T09, F51 and 691 for near-Earth asteroids 0.05 to 0.17 AU away agreed to 0.03 to 0.16 arcseconds, the same as from the geocenter, so the site adds no measurable error.

`itf_path_search` predicts each tracklet from its own station, so a lead's `search_radius_arcsec` is the radius model alone. Tracklets from spacecraft and roving observers (0.4% of the ITF, almost all WISE) are still searched, from the geocenter with the radius widened by the parallax of one Earth radius; those leads have `topocentric: false` and the result's `notes` say so. That allowance is too small for a spacecraft far from Earth (JWST, Gaia, SOHO), so check such leads against the observer position the MPC reports with the observation.

## Possible duplicates

A body that JPL has not yet linked to an older designation appears as two records. `possible_duplicates` stores candidate pairs in both directions with `evidence` (`position`, `mpc_extended_link` or `curated`), `tier` (A under 10 arcsec, B 10 to 60 arcsec, MPC for MPC links), `separation_arcsec` (heliocentric, at `epoch_jd`, the short-arc object's observation midpoint) and `dh_mag`. get_object returns these under `possible_duplicates`, and sky_match adds them to each match. `dh_mag` is this object's absolute magnitude minus the other's; a small value supports the link. The note says whether the short-arc object's dates fall inside the other object's observed span. No overlap is what a true duplicate looks like. Overlap means both records were observed in the same period, so check whether those were the same detections; if they were different detections, the two records are probably different bodies. Before counting bodies, decide whether to treat a pair as one object and say which choice you made. These are candidates, never official identifications. `orbit_flags` lists MPC solutions built from another object's observations; sky_match skips them. The snapshot reports `possible_duplicate_pairs` as pairs and `possible_duplicates_by_evidence` as evidence rows; one pair (2016 LB89 and 2025 MH352) carries both position and MPC-link evidence, so the evidence counts sum to one more than the pair count, and the SQL below returns one row per pair and evidence type.

```sql
SELECT x.designation, y.designation, p.tier, p.separation_arcsec, p.note
FROM possible_duplicates p JOIN objects x ON x.id=p.id JOIN objects y ON y.id=p.other_id
WHERE p.id < p.other_id ORDER BY p.tier, p.separation_arcsec;
```

## Sky Match

Call `sky_match` via MCP or import it with `from orbit_atlas.sky_match import sky_match`. The local web server accepts the same named fields as query parameters on `GET /sky-match`. This simulated example uses two exposures of Arrokoth.

```json
{
  "ra_deg": 298.36475, "dec_deg": -19.14028, "utc": "2026-06-01T03:00:00Z",
  "observatory": "X05", "radius_arcsec": 60,
  "ra2_deg": 298.36422, "dec2_deg": -19.14036, "utc2": "2026-06-01T04:00:00Z"
}
```

Use astrometric J2000 degrees, UTC midpoints in 1972 through 2099 and the ground-based MPC code of the telescope (X05 for Rubin, W84 for DECam, T09 for Subaru, and so on). Omit all three second fields for one exposure. The radius applies at the first midpoint. `total` counts candidates before `limit` (default 30, maximum 100). Report `snapshot_utc`, the primary solution and its epoch, separation, motion and arc flags. `short_arc` is true through 30 days and null for unknown arcs.

The offline search covers TNOs only. With two exposures at one site, `score_arcsec` combines first separation and displacement mismatch in quadrature. Lower scores rank first. Motion is east and north in arcseconds per hour over the exposure interval or a centered hour for one position. Treat results as candidates. Positions come from the integrated model (two-body screening, then the Sun and planets for the candidates near the field), and a small score gives no formal confidence level.

`matches` is deduplicated by object; `orbit_predictions` shows the primary and MPC solutions separately. A `first_exposure_only` result missed the radius at the second epoch. A result with no matches carries a `note`: an unmatched detection does not establish a discovery, because Sky Match covers cataloged TNOs only, as of the snapshot.

The separate `itf` result is `not_installed`, `unavailable` or `searched`; state which, and the ITF snapshot date. Keep same-observation candidates (same station within 2 s and 2″), timing-offset leads and possible archival nights separate. Only call an archival night a motion-consistent lead when the result says `possible_additional_night`, and never present any result as an official linkage. To search other dates, supply `itf_waypoints` as newline-separated `UTC,station,RA,Dec[,east_arcsec_h,north_arcsec_h]` rows built from genuine predictions. Sky Match makes no network requests.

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
