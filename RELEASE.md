# Snapshot checks

Read the epoch_jd field for each orbit. The snapshot date describes the download.

## Object accounting

| Input | Rows | Treatment |
|---|---:|---|
| JPL SBDB | 1,603,248 | All source SPK IDs distinct |
| MPC extended minor planets | 1,599,111 | All matched to SBDB, separate solutions preserved |
| JPL satellite table | 461 | 460 moons, two entries for Puck |
| Horizons | 9 | Eight planets and one additional Pluto orbit |
| Solar reference | 1 | Sun |
| **Total catalog** | **1,603,717** | **One master row per resolved object** |

There are 3,024,961 lookup entries. These include primary identifiers, aliases and names. A spelling can point to multiple objects. For example, Halley returns both 1P/Halley and asteroid 2688. The database contains 330 shared spellings among entries labeled as names.

## Conflicting designations

The MPC extended file listed five primary designations as secondaries of other objects. On December 12, 2026 US Eastern, the MPC identifier service returned each of the five as its own primary, with an empty list of secondary designations. Each remains attached only to its primary record. See conflicts for the internal IDs.

| Retained primary | Excluded secondary link to |
|---|---|
| 2001 FO223 | 2003 QN125 |
| 2014 EH173 | 2015 KC289 |
| 2018 BU65 | 2021 RS242 |
| 2024 WR106 | 2014 OW12 |
| 2025 MH352 | 2016 LB89 |

## Possible duplicates

The duplicate scan stores 173 candidate pairs: 168 position matches (29 in tier A), the five MPC extended-file links above, and 2025 MW109 with 139P from the MPC identifier service. Two MPC extended-file orbits, 2016 LB89 and 2003 QN125, were fitted with the observations of 2025 MH352 and 2001 FO223. MPC's live records on December 13, 2026 UTC list 4 and 3 observations for them. Sky Match ignores both MPC solutions. The records remain separate, as JPL and MPC list them.

## Reproducible checks

The release passed SQLite quick_check, table counts, orphan checks, multiple-identifier tests and filtered query tests. The SBDB TNO class contains 8,483 objects, including 45 with q above 50 AU and 1,444 with reported arcs of at most 30 days. An additional 366 have missing arc lengths. The class is a catalog label. No inference about novelty or the need for follow-up is implied.
