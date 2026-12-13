"""Identity reconciliation. Shared names or similar orbits never create links."""

import duckdb, json

# MPC dual-status objects, checked 2026-12-12.
dual = {
    2060: "95P",
    4015: "107P",
    7968: "133P",
    60558: "174P",
    118401: "176P",
    323137: "282P",
    300163: "288P",
    457175: "362P",
    248370: "433P",
}


def connect():
    d = duckdb.connect()
    d.execute(
        "set threads=4; set memory_limit='4GB'; set preserve_insertion_order=false"
    )
    d.execute("""create view j as select * from 'page-*.parquet';
    create view m as select *, trim(num,'()') as number,coalesce(trim(num,'()'),pd) as des from 'm.parquet'""")
    return d


def match():
    d = connect()
    n = int(json.load(open("count.json"))["count"])
    stats = d.execute(
        "select count(*), count(distinct spkid), count(distinct (left(kind,1),pdes)) from j"
    ).fetchone()
    print("JPL total, distinct IDs, designations", stats, flush=True)
    if stats != (n, n, n):
        raise ValueError("Check page boundaries or duplicate designations.")
    d.execute("""create table keys_m as select pd,des,unnest(list_prepend(pd,alt)) as alias from m;
    create table ambig as select alias from keys_m group by alias having count(distinct pd)>1;
    create table clean as select * from keys_m anti join ambig using(alias);
    create table crossid as
    select j.spkid,j.pdes,j.kind,coalesce(m.des,c.des) as mdes from j
    left join m on m.des=j.pdes and j.kind like 'a%'
    left join clean c on c.alias=j.pdes and j.kind='au' and m.des is null;
    """)
    print(
        "Ambiguous",
        d.execute(
            "select alias,list(pd) from keys_m semi join ambig using(alias) group by alias"
        ).fetchall(),
        flush=True,
    )
    for k, v in dual.items():
        d.execute(
            "update crossid set mdes=? where pdes=? and kind like 'c%'", [str(k), v]
        )
    print(
        "Multiple JPL to one MPC",
        d.execute(
            "select mdes,list(pdes) from crossid where mdes is not null group by mdes having count(*)>1 limit 25"
        ).fetchall(),
        flush=True,
    )
    print(
        "Unpaired JPL",
        d.execute(
            "select kind,count(*),min(pdes),max(pdes) from crossid where mdes is null group by 1"
        ).fetchall(),
        flush=True,
    )
    print(
        "Unpaired MPC",
        d.execute(
            "select count(*),min(des),max(des) from m anti join crossid on des=mdes"
        ).fetchall(),
        flush=True,
    )
    d.execute("""create table mapping as
    select m.des,coalesce(p.spkid,-row_number() over(order by m.des)) as oid from m
    left join (select *,row_number() over(partition by mdes order by kind like 'a%' desc,pdes=mdes desc,spkid) as rn
    from crossid where mdes is not null) p on m.des=p.mdes and p.rn=1;
    copy mapping to 'map.parquet';
    copy (select coalesce(oid,spkid) as oid,spkid from crossid left join mapping on mdes=des) to 'jmap.parquet';
    copy (select distinct oid,alias,alias=pd as main from keys_m join mapping using(des)) to 'aliases.parquet';""")


if __name__ == "__main__":
    match()
