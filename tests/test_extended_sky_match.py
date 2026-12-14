import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch
from contextlib import closing

from orbit_atlas import sky_match as sky
from orbit_atlas import itf_index as itf
from orbit_atlas.itf_query import search_itf


def mpc(track, when, ra, dec, station="W84"):
    return f"{track:>12}  C{when:17}{ra:12}{dec:12}{'':21}{station:3}".encode("ascii")


class ExtendedSkyMatchTests(unittest.TestCase):
    def test_alternate_only_passes_and_no_duplicate(self):
        c=sqlite3.connect(":memory:")
        c.row_factory=sqlite3.Row
        with closing(sky.connect()) as live:
            for name in ('objects','mpc_orbits','provenance'):
                c.execute(live.execute("SELECT sql FROM sqlite_master WHERE name=?",(name,)).fetchone()[0])
            row=dict(live.execute("SELECT * FROM objects WHERE designation='486958'").fetchone())
        ident=row['id']
        c.execute("""INSERT INTO mpc_orbits (id,ref,epoch_jd,a_au,e,i_deg,node_deg,peri_deg,ma_deg,tp_jd,n_deg_day)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (ident,'test alternate',*(row[k] for k in
              ('epoch_jd','a_au','e','i_deg','node_deg','peri_deg','ma_deg','tp_jd')),360/row['period_days']))
        row["ma_deg"]=(row["ma_deg"]+30)%360
        c.execute("INSERT INTO objects VALUES("+",".join("?" for _ in row)+")",list(row.values()))
        c.execute("INSERT INTO provenance (file,downloaded_utc) VALUES('fixture','2026-12-13')")
        with patch('orbit_atlas.sky_match.connect',return_value=c), patch('orbit_atlas.itf_index.location',return_value=Path('__atlas_test_missing__')):
            result=sky.sky_match(298.3647480121,-19.1402808003,'2026-06-01T03:00:00Z','X05',1)
        self.assertEqual(result['total'],1)
        self.assertEqual(result['scanned'],1)
        self.assertEqual(result['solutions_scanned'],2)
        hit,=result['matches']
        self.assertEqual(hit['source'],'MPC')
        self.assertEqual(hit['solution_kind'],'mpc_alternate')
        self.assertEqual(len(hit['orbit_predictions']),2)
        self.assertFalse(hit['orbit_predictions'][1]['within_first_radius'])
        self.assertEqual(result['itf']['status'],'not_installed')

    def test_itf_strict_duplicates_clock_offset_and_archive(self):
        rows = [
            mpc("AiiU1Si","2014 04 25.15176","14 09 42.53","-12 22 30.2"),
            mpc("AiiU1Si","2014 04 25.15500","14 09 42.48","-12 22 29.9"),
            mpc("N063537","2014 04 23.13269","14 10 21.92","-12 26 00.4"),
            mpc("opposite","2014 04 26.13269","14 10 21.92","-12 26 00.4"),
            mpc("opposite","2014 04 26.14936","14 10 31.92","-12 26 00.4"),
            mpc("N063537","2014 04 23.13269","14 10 21.92","-12 26 00.4","X05"),
            mpc("lead","2014 04 27.13269","14 10 21.92","-12 26 00.4"),
            mpc("lead","2014 04 27.14936","14 10 22.40","-12 26 00.4"),
        ]
        with TemporaryDirectory() as root:
            gz,db=Path(root)/'fixture.gz',Path(root)/'itf.sqlite3'
            with gzip.open(gz,'wb') as f:f.write(b'\n'.join(rows+[b'not searchable']))
            meta=itf.build(gz,db,minimum=1,source_time='fixture')
            self.assertEqual(meta['observations'],8)
            self.assertEqual(meta['unindexed_lines'],1)
            self.assertEqual(len(meta['sha256']),64)
            a=([212.591333333,-12.43344444],sky._time('2014-04-23T03:11:04.416Z'),'W84')
            b=([212.427208333,-12.37505556],sky._time('2014-04-25T03:38:52.068Z'),'W84')
            d=([212.427,-12.374972222],sky._time('2014-04-25T03:43:32.014Z'),'W84')
            w='2014-04-27T03:11:04.416Z,W84,212.591333333,-12.43344444,18,0\n2014-04-26T03:11:04.416Z,W84,212.591333333,-12.43344444,-18,0'
            with patch('orbit_atlas.itf_index.location',return_value=db):
                result=search_itf([a,b,d],w,radius=4)
                self.assertEqual(result['status'],'searched')
                self.assertEqual([x['tracklet'] for x in result['matches']],['N063537'])
                self.assertEqual([x['tracklet'] for x in result['timing_offset_leads']],['AiiU1Si'])
                self.assertAlmostEqual(result['timing_offset_leads'][0]['median_time_offset_s'],-20.009,places=2)
                self.assertEqual(len(result['archival_leads']),1)
                self.assertEqual(result['archival_leads'][0]['status'],'possible_additional_night')
                self.assertEqual(result['archival_leads'][0]['tracklet'],'lead')
                self.assertEqual(search_itf([b])['timing_offset_lead_count'],0)
                self.assertEqual(search_itf([a],w.splitlines()[0].rsplit(',',2)[0],radius=4)
                                 ['archival_leads'][0]['status'],'position_time_lead_motion_unverified')
            try:
                itf.build(gz,db,minimum=9)
            except ValueError:
                pass
            else:
                self.fail('Truncated new snapshot should not replace previous database')
            with closing(itf.connect(db)) as c:
                self.assertEqual(itf.metadata(c)['observations'],8)
            unrelated=Path(root)/'other.sqlite3'
            with closing(sqlite3.connect(unrelated)) as c:
                c.execute('create table keep_this(value text)')
            with self.assertRaises(ValueError):
                itf.build(gz,unrelated,minimum=1)
            with closing(sqlite3.connect(unrelated)) as c:
                self.assertEqual(c.execute("select name from sqlite_master").fetchone()[0],'keep_this')


class ItfPortabilityTests(unittest.TestCase):
    def test_hash_matches_sha256_without_file_digest(self):
        # Python 3.10 has no hashlib.file_digest; _hash must work there too.
        import hashlib
        with TemporaryDirectory() as root:
            path = Path(root) / "blob"
            data = bytes(range(256)) * 50_000  # spans several read chunks
            path.write_bytes(data)
            self.assertEqual(itf._hash(path), hashlib.sha256(data).hexdigest())

    def test_waypoint_station_codes_are_case_insensitive(self):
        rows = [mpc("lead", "2014 04 27.13269", "14 10 21.92", "-12 26 00.4"),
                mpc("lead", "2014 04 27.14936", "14 10 22.40", "-12 26 00.4")]
        anchor = ([212.591333333, -12.43344444], sky._time("2014-04-23T03:11:04.416Z"), "W84")
        with TemporaryDirectory() as root:
            gz, db = Path(root) / "fixture.gz", Path(root) / "itf.sqlite3"
            with gzip.open(gz, "wb") as f:
                f.write(b"\n".join(rows))
            itf.build(gz, db, minimum=1, source_time="fixture")
            with patch("orbit_atlas.itf_index.location", return_value=db):
                leads = {}
                for code in ("W84", "w84", " w84 "):
                    w = f"2014-04-27T03:11:04.416Z,{code},212.591333333,-12.43344444,18,0"
                    leads[code] = [x["tracklet"] for x in search_itf([anchor], w, radius=4)["archival_leads"]]
        self.assertEqual(leads["W84"], ["lead"])
        self.assertEqual(leads["w84"], leads["W84"])
        self.assertEqual(leads[" w84 "], leads["W84"])


class WaypointInputTests(unittest.TestCase):
    def test_rejected_waypoints(self):
        from orbit_atlas.itf_query import _waypoints
        row = "2026-06-01T03:00:00Z,W84,10,20"
        for value in [["not", "text"], "x" * 10001, "\n".join([row] * 21), "2026-06-01T03:00:00Z,W84,10",
                      row + ",1", row.replace("W84", "W8"), row.replace("W84", "W8!"),
                      row + ",1,nan", row + ",3601,0", row.replace(",10,", ",360,"),
                      row.replace("2026-06-01T03:00:00Z", "2026-06-01")]:
            with self.subTest(value=str(value)[:60]), self.assertRaises(ValueError):
                _waypoints(value)

    def test_accepted_waypoints(self):
        from orbit_atlas.itf_query import _waypoints
        rows = _waypoints("\n\n 2026-06-01T03:00:00Z , w84 , 10 , 20 \n2026-06-02T03:00:00Z,X05,11,21,1.5,-2\n,,,\n")
        self.assertEqual([(r[2], r[3]) for r in rows], [("W84", None), ("X05", (1.5, -2.0))])
        self.assertEqual(rows[0][0], (10.0, 20.0))
        self.assertEqual(_waypoints(None), [])
        self.assertEqual(_waypoints(""), [])


if __name__ == "__main__":
    unittest.main()

