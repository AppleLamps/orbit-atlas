"""Release acceptance checks, including duplicate and source reconciliation."""

import json
from contextlib import closing
from orbit_atlas.atlas import DATA, connect, search, record, resolve


def expect(ok, detail=None):
    """Like assert, but still checked under python -O."""
    if not ok:
        raise AssertionError(detail)


def test():
    summary = json.loads((DATA / "counts.json").read_text())
    with closing(connect()) as c:

        def scalar(q):
            return c.execute(q).fetchone()[0]

        for t in ["objects", "aliases", "mpc_orbits", "other_orbits", "conflicts"]:
            expect(scalar("select count(*) from " + t) == summary[t])
        expect(scalar("pragma quick_check") == "ok")
        for t in ["mpc_orbits", "aliases", "other_orbits"]:
            expect(
                scalar(
                    "select count(*) from "
                    + t
                    + " a left join objects o on a.id=o.id where o.id is null"
                )
                == 0
            )
        expect(
            scalar(
                "select count(*) from objects where source='SBDB'"
            )
            + scalar("select count(*) from other_orbits where source='SBDB'")
            == summary["sbdb_rows"]
        )
        expect(
            scalar(
                "select count(*) from conflicts f join aliases a on f.alias=a.alias and f.excluded_id=a.id"
            )
            == 0
        )
        for labels in [
            (
                "Arrokoth",
                "2014 MU69",
                "2014mu69",
                "Ultima Thule",
                "486958",
                "spk:20486958",
            ),
            ("Pluto", "134340", "naif:999"),
            ("Eris", "136199", "(136199) Eris", "136199 Eris"),
            ("Ceres", "1", "1943 XB"),
            ("95P", "Chiron", "2060"),
            ("1I", "2017 U1"),
            ("3I", "3I/ATLAS", "2025 N1"),
            ("1P/Halley", "1P"),
        ]:
            ids = [resolve(c, l) for l in labels]
            expect(len(ids[0]) == 1 and all(x == ids[0] for x in ids), (labels, ids))
        expect(len(resolve(c, "ATLAS")) > 1)
        expect(len(record(c, 715)["additional_orbits"]) == 2)
        expect(resolve(c, "naif:399") != resolve(c, "399"))
        expect(0.98 < record(c, 399)["a_au"] < 1.02)
        expect(scalar("select count(*) from objects where kind='planet'") == 8)
        expect(scalar("select count(*) from objects where kind='interstellar'") == 3)
        expect(not resolve(c, "' OR 1=1 --"))
        # Possible duplicates: symmetric, valid IDs, no self pairs, known cases present.
        expect(
            scalar(
                "select count(distinct min(id,other_id)||':'||max(id,other_id)) from possible_duplicates"
            )
            == summary["possible_duplicate_pairs"]
        )
        expect(scalar("select count(*) from orbit_flags") == summary["orbit_flags"])
        expect(scalar("select count(*) from possible_duplicates where id=other_id") == 0)
        expect(
            scalar(
                "select count(*) from possible_duplicates p left join possible_duplicates q"
                " on q.id=p.other_id and q.other_id=p.id and q.evidence=p.evidence where q.id is null"
            )
            == 0
        )
        for t, col in [("possible_duplicates", "id"), ("possible_duplicates", "other_id"), ("orbit_flags", "id")]:
            expect(
                scalar(f"select count(*) from {t} a left join objects o on a.{col}=o.id where o.id is null")
                == 0
            )
        hf26 = resolve(c, "2026 HF26")[0]
        expect(resolve(c, "706")[0] in {d["id"] for d in record(c, hf26)["possible_duplicates"]})
        expect([f["solution"] for f in record(c, resolve(c, "2016 LB89")[0])["orbit_flags"]] == ["mpc_alternate"])
        print("possible duplicate pairs", summary["possible_duplicate_pairs"])
        for kind in [
            "dwarf planet",
            "moon",
            "planet",
            "comet",
            "minor planet",
            "interstellar",
        ]:
            print(kind, summary["by_kind"][kind])
        print("TNOs", scalar("select count(*) from objects where class='TNO'"))
        print(
            "TNOs with q > 50 AU",
            scalar("select count(*) from objects where class='TNO' and q_au>50"),
        )
        print(
            "TNOs with arcs <=30 d",
            scalar("select count(*) from objects where class='TNO' and arc_days<=30"),
        )
        print(
            "name collisions",
            scalar(
                "select count(*) from (select alias from aliases where role='name' group by alias having count(*)>1)"
            ),
        )
    expect(search({"class": "TNO", "gt_q_au": 50}, "-q_au")[0]["q_au"] > 50)
    try:
        search({"1=1;": "" + "test"})
    except ValueError:
        pass
    else:
        raise AssertionError("unexpected SQL field accepted")
    print("PASS")


if __name__ == "__main__":
    test()
