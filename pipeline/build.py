"""Rebuild in a new work directory. Run from the repository root: python pipeline/build.py WORKDIR."""

import datetime as dt, sqlite3 as sq, sys, os, json, hashlib, re, csv, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import download, prepare, identity
from bs4 import BeautifulSoup

here = Path(__file__).resolve().parent


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def stream(d, c, table, query):
    q = d.execute(query)
    sql = (
        "insert into "
        + table
        + " values ("
        + ",".join("?" for _ in q.description)
        + ")"
    )
    while rows := q.fetchmany(10000):
        c.executemany(sql, rows)
    log(table, "loaded")


def assemble():
    d = identity.connect()
    d.execute("""create view jx as select * from j join 'jmap.parquet' using(spkid);
    create view mx as select * from m join 'map.parquet' using(des);
    create view ax as select * from 'aliases.parquet'""")
    p = Path("catalog.tmp")
    p.unlink(missing_ok=True)
    c = sq.connect(p)
    c.executescript("""pragma journal_mode=off;pragma synchronous=off;pragma cache_size=-320000;pragma temp_store=memory;
    CREATE TABLE objects(
    id integer primary key, designation text not null, name text, kind text, class text,
    source text, solution text, epoch_jd real, a_au real, e real, q_au real, aphelion_au real,
    i_deg real,node_deg real,peri_deg real,ma_deg real,tp_jd real,period_days real,
    h_mag real,diameter_km real,albedo real,n_obs integer,arc_days real,first_obs text,last_obs text,
    condition_code text,orbit_origin text,solution_date text,sigma_a_au real,sigma_e real,sigma_i_deg real,sigma_q_au real,
    earth_moid_au real,rms real,neo text,pha text);
    CREATE TABLE mpc_orbits(id integer primary key,primary_des text,ref text,epoch_jd real,a_au real,e real,q_au real,aphelion_au real,i_deg real,node_deg real,peri_deg real,ma_deg real,tp_jd real,n_deg_day real,h_mag real,n_obs integer,n_oppositions integer,last_obs text,arc_years text,uncertainty text,rms_arcsec real,mpc_class text);
    CREATE TABLE aliases(alias text collate nocase,id integer,role text,primary key(alias,id)) without rowid;
    CREATE TABLE other_orbits(id integer,source text,solution text,center text,frame text,epoch_jd real,a_au real,e real,q_au real,aphelion_au real,i_deg real,node_deg real,peri_deg real,ma_deg real,tp_jd real,period_days real,details_json text);
    CREATE TABLE conflicts(alias text,retained_id integer,excluded_id integer,reason text);
    CREATE TABLE provenance(file text primary key,url text,downloaded_utc text,sha256 text);
    """)
    log("Starting SQLite")
    stream(
        d,
        c,
        "objects",
        """select oid,pdes,name,case when pdes in ('1','134340','136108','136199','136472') then 'dwarf planet'
        when kind like 'a%' then 'minor planet' when pdes in ('1I','2I','3I') then 'interstellar' else 'comet' end,
        class,'SBDB',orbit_id,epoch,a,e,q,case when e<1 then ad end,i,om,w,ma,tp,case when e<1 then per end,H,diameter,albedo,n_obs_used,data_arc,first_obs,last_obs,condition_code,source,soln_date,sigma_a,sigma_e,sigma_i,sigma_q,moid,rms,neo,pha from jx where oid=spkid order by oid""",
    )
    stream(
        d,
        c,
        "objects",
        """select oid,des,name,'minor planet',Orbit_type,'MPC',Ref,Epoch,a,e,Perihelion_dist,Aphelion_dist,i,Node,Peri,M,Tp,360/nullif(n,0),H,null,null,Num_obs,null,null,Last_obs,U,'MPC',null,null,null,null,null,null,null,null,null from mx where oid<0""",
    )
    stream(
        d,
        c,
        "mpc_orbits",
        """select oid,pd,ref,Epoch,a,e,Perihelion_dist,Aphelion_dist,i,Node,Peri,M,Tp,n,H,Num_obs,Num_opps,Last_obs,Arc_years,U,rms,Orbit_type from mx order by oid""",
    )
    stream(
        d,
        c,
        "conflicts",
        """select a.alias,b.oid,a.oid,'secondary conflicts with primary' from ax a join ax b using(alias) where not a.main and b.main and a.oid<>b.oid""",
    )
    # Retain primary designation for conflicting aliases. Repeated keys for the same ID collapse.
    stream(
        d,
        c,
        "aliases",
        """select alias,oid,if(bool_or(main),'primary','secondary') from ax
        where main or alias not in (select alias from ax group by alias having count(distinct oid)>1)
        group by alias,oid order by alias,oid""",
    )
    c.execute(
        "insert or ignore into aliases select designation,id,'designation' from objects"
    )
    c.execute(
        "insert or ignore into aliases select name,id,'name' from objects where name is not null"
    )
    for oid, des, fullname, spkid in d.execute(
        "select oid,pdes,full_name,spkid from jx where kind like 'c%' or oid<>spkid"
    ).fetchall():
        for label in (des, fullname):
            c.execute("insert or ignore into aliases values(?,?,'SBDB')", (label, oid))
        if oid != spkid:
            c.execute(
                "insert or ignore into aliases values(?,?,'alternate SPK')",
                ("spk:" + str(spkid), oid),
            )
    for r in d.execute("select * from jx where oid<>spkid").fetchall():
        j = dict(zip([desc[0] for desc in d.description], r))
        c.execute(
            "insert into other_orbits values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                j["oid"],
                "SBDB",
                j["orbit_id"],
                "Sun",
                "J2000 ecliptic",
                j["epoch"],
                j["a"],
                j["e"],
                j["q"],
                j["ad"],
                j["i"],
                j["om"],
                j["w"],
                j["ma"],
                j["tp"],
                j["per"],
                json.dumps(j),
            ),
        )
    for num, des in identity.dual.items():
        c.execute(
            "insert or ignore into aliases select ?,id,'dual status' from aliases where alias=?",
            (des, str(num)),
        )
    for des, label in [
        ("486958", "Ultima Thule"),
        ("1I", "Oumuamua"),
        ("2I", "Borisov"),
        ("3I", "3I/ATLAS"),
    ]:
        c.execute(
            "insert or ignore into aliases select ?,id,'common' from aliases where alias=?",
            (label, des),
        )
    c.commit()
    for oid, label in d.execute(
        "select oid,full_name from jx where full_name like '%(A/%'"
    ).fetchall():
        c.execute(
            "insert or ignore into aliases values(?,?,'SBDB')",
            (label.split("(")[-1].rstrip(")"), oid),
        )
    major(c)
    import enrich

    enrich.apply(c)
    from orbit_atlas import duplicates

    log("Checking for possible duplicates")
    duplicate_counts = duplicates.apply(c, log)
    for name, url in (
        list(download.urls.items())
        + [
            (x + ".txt", download.major_url(i * 100 + 99))
            for i, x in enumerate(download.planets, 1)
        ]
        + [
            (
                p.name,
                download.base
                + "fields="
                + download.fields
                + "&full-prec=true&limit=100000&limit-from="
                + str(int(p.stem[5:])),
            )
            for p in sorted(Path(".").glob("page-*.json"))
        ]
    ):
        p = Path(name)
        c.execute(
            "insert into provenance values(?,?,?,?)",
            (
                name,
                url,
                dt.datetime.fromtimestamp(
                    p.stat().st_mtime, dt.timezone.utc
                ).isoformat(),
                hashlib.sha256(p.read_bytes()).hexdigest(),
            ),
        )
    log("Indexing")
    c.executescript("""create index by_object on aliases(id);
    create index by_class on objects(class,q_au);
    create index by_q on objects(q_au);
    create index by_kind on objects(kind);
    create index by_a on objects(a_au);
    create index by_arc on objects(arc_days);
    create index by_last on objects(last_obs);
    create index by_name on objects(name collate nocase);
    create view catalog as select o.*,m.primary_des,m.n_oppositions,m.last_obs as mpc_last_obs,
    case when o.last_obs is null or m.last_obs>o.last_obs then m.last_obs else o.last_obs end as latest_obs
    from objects o left join mpc_orbits m on m.id=o.id;
    analyze;""")
    counts = {
        t: c.execute("select count(*) from " + t).fetchone()[0]
        for t in ["objects", "aliases", "mpc_orbits", "other_orbits", "conflicts"]
    }
    counts["by_kind"] = dict(
        c.execute("select kind,count(*) from objects group by kind")
    )
    counts["by_source"] = dict(
        c.execute("select source,count(*) from objects group by source")
    )
    counts["matched"] = c.execute(
        "select count(*) from mpc_orbits where id>0"
    ).fetchone()[0]
    counts["sbdb_rows"] = d.execute("select count(*) from j").fetchone()[0]
    counts.update(duplicate_counts)
    log(counts)
    if c.execute("pragma quick_check").fetchone()[0] != "ok":
        raise ValueError("SQLite check failed")
    c.close()
    Path("catalog.tmp").replace("solar_system.sqlite")
    Path("counts.json").write_text(json.dumps(counts, indent=2))


def major(c):
    def add(oid, name, kind, src, sol, center, frame, vals, extra):
        when, a, e, q, ad, inc, node, peri, ma, tp, period = vals
        c.execute(
            "insert into other_orbits values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                oid,
                src,
                sol,
                center,
                frame,
                *vals,
                json.dumps(extra, ensure_ascii=False),
            ),
        )
        if name != "Pluto":
            c.execute(
                """insert or replace into objects(id,designation,name,kind,class,source,solution,epoch_jd,a_au,e,q_au,aphelion_au,i_deg,node_deg,peri_deg,ma_deg,tp_jd,period_days)
            values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (oid, name, name, kind, center, src, sol, *vals),
            )
            c.execute("insert or ignore into aliases values(?,?,'name')", (name, oid))
        c.execute(
            "insert or ignore into aliases values(?,?,'NAIF')",
            ("naif:" + str(extra["code"]), oid),
        )

    c.execute(
        "insert into objects(id,designation,name,kind,source) values(10,'Sun','Sun','star','Horizons')"
    )
    c.execute("insert into aliases values('Sun',10,'name'),('naif:10',10,'NAIF')")
    for i, name in enumerate(download.planets, 1):
        code = 100 * i + 99
        txt = Path(name + ".txt").read_text()
        if not re.search(
            "Target body name: +" + name + r"\s+\(" + str(code) + r"\)", txt, re.I
        ):
            raise ValueError(txt[:700])
        row = next(csv.reader([txt.split("$$SOE")[1].split("$$EOE")[0].strip()]))
        e, q, inc, node, peri, tp, n, ma, ta, a, ad, period = map(float, row[2:14])
        oid = (
            code
            if name != "Pluto"
            else c.execute("select id from aliases where alias='134340'").fetchone()[0]
        )
        add(
            oid,
            name,
            "planet",
            "Horizons",
            "2461200.5",
            "Sun",
            "J2000 ecliptic",
            (float(row[0]), a, e, q, ad, inc, node, peri, ma, tp, period),
            {"code": code, "name": name},
        )
    html = BeautifulSoup(Path("sat.html").read_bytes(), "html.parser")
    for r in html.select("#sat_elem tbody tr"):
        x = [t.get_text(strip=True) for t in r.select("td")]
        _, center, name, code, sol, frame, epoch = x[:7]
        a, e, peri, ma, inc, node, period = map(float, x[7:14])
        a /= 149597870.7
        jd = (
            (dt.date.fromisoformat(epoch[:10]) - dt.date(2000, 1, 1)).days
            + 2451544.5
            + float(epoch[10:])
        )
        add(
            int(code),
            name,
            "moon",
            "JPL satellites",
            sol,
            center,
            frame,
            (jd, a, e, a * (1 - e), a * (1 + e), inc, node, peri, ma, None, period),
            {
                "code": code,
                "a_km": x[7],
                "pole_ra": x[16],
                "pole_dec": x[17],
                "tilt": x[18],
            },
        )
    log("Planets and moons loaded")


if __name__ == "__main__":
    folder = Path(sys.argv[1]).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    os.chdir(folder)
    if "--assemble" not in sys.argv:
        download.run(Path("."), 100000)
        download.rest(Path("."))
        prepare.prepare_jpl(Path("."))
        prepare.prepare_mpc(Path("."))
        identity.match()
    assemble()
