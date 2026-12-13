import sys, json, subprocess, time, os
from pathlib import Path

fields = "spkid,pdes,full_name,name,kind,class,orbit_id,epoch,a,e,q,ad,i,om,w,ma,tp,per,H,diameter,albedo,n_obs_used,data_arc,first_obs,last_obs,condition_code,source,soln_date,sigma_a,sigma_e,sigma_i,sigma_q,moid,rms,neo,pha"
base = "https://ssd-api.jpl.nasa.gov/sbdb_query.api?"


def get(url, path):
    for attempt in range(4):
        try:
            tmp = str(path) + ".part"
            subprocess.run(
                ["curl", "--compressed", "-fsSL", "--max-time", "240", url, "-o", tmp],
                check=True,
            )
            if str(path).endswith(".json"):
                with open(tmp,encoding="utf-8") as f:
                    d = json.load(f)
                if "count" not in d:
                    raise ValueError(str(d)[:150])
            os.replace(tmp, path)
            print(path, os.stat(path).st_size, time.ctime(), flush=True)
            return
        except Exception as e:
            print(e, flush=True)
            if attempt == 3:
                raise
            time.sleep(3 + attempt * 5)


def run(folder, size=50000):
    folder = Path(folder)
    folder.mkdir(exist_ok=True, parents=True)
    if not (folder / "count.json").exists():
        get(base + "", folder / "count.json")
    n = int(json.loads((folder / "count.json").read_text())["count"])
    print(n, flush=True)
    for offset in range(0, n, size):
        dest = folder / f"page-{offset:08}.json"
        if not dest.exists():
            get(
                base
                + f"fields={fields}&full-prec=true&limit={size}&limit-from={offset}",
                dest,
            )
        if offset == 0:
            print(dest.read_text(encoding="utf-8")[:560], flush=True)


if __name__ == "__main__":
    run(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 50000)

urls = {
    "mpc.gz": "https://minorplanetcenter.net/Extended_Files/mpcorb_extended.json.gz",
    "sat.html": "https://ssd.jpl.nasa.gov/sats/elem/",
}
planets = [
    "Mercury",
    "Venus",
    "Earth",
    "Mars",
    "Jupiter",
    "Saturn",
    "Uranus",
    "Neptune",
    "Pluto",
]


def major_url(code):
    return (
        "https://ssd.jpl.nasa.gov/api/horizons.api?format=text&COMMAND=%27"
        + str(code)
        + "%27&OBJ_DATA=NO&MAKE_EPHEM=YES&EPHEM_TYPE=ELEMENTS&CENTER=%27500%4010%27&TLIST=2461200.5&OUT_UNITS=AU-D&CSV_FORMAT=YES&REF_PLANE=ECLIPTIC"
    )


def rest(folder):
    for file, url in urls.items():
        if not (folder / file).exists():
            get(url, folder / file)
    for i, name in enumerate(planets, 1):
        dest = folder / (name + ".txt")
        if not dest.exists():
            get(major_url(i * 100 + 99), dest)
        if "$$SOE" not in dest.read_text():
            raise ValueError(dest.read_text()[:500])
