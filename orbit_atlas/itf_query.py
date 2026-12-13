"""Local duplicate and archival lead searches for Sky Match."""
import csv
from contextlib import closing
from datetime import timedelta
import math
import sqlite3
from statistics import median

from orbit_atlas import itf_index as itf

DUP_SECONDS = 2
DUP_ARCSEC = 2
MAX_RESULTS = 24


def _cells(ra, dec, radius):
    # Bound the spherical cap, including RA wrap and polar cases.
    d = radius / 3600
    low = max(0, int((dec + 90 - d) // 2))
    high = min(89, int((dec + 90 + d) // 2))
    if abs(dec) + d >= 90:
        ra_bins = range(180)
    else:
        width = math.degrees(math.asin(min(1, math.sin(math.radians(d))
                                         / math.cos(math.radians(dec)))))
        ra_bins = range(math.floor((ra-width)/2), math.floor((ra+width)/2)+1)
    return sorted({i*180+j%180 for i in range(low, high+1) for j in ra_bins})


def _near(db, t, station, pos, radius, seconds):
    center = itf.utc_us(t)
    delta = round(seconds*1_000_000)
    cells = _cells(*pos, radius)
    if len(cells) > 800:
        # Rare polar/large cones. Chunk the indexed search, not a full table scan.
        size = 600
    else:
        size = 800
    for start in range(0,len(cells),size):
        k = cells[start:start+size]
        slots = ",".join("?" for _ in k)
        q = ("SELECT * FROM obs WHERE station=? AND cell IN ("+slots+") "
             "AND utc_us BETWEEN ? AND ?")
        yield from db.execute(q, [station,*k,center-delta,center+delta])


def _distance(a, b):
    from orbit_atlas.sky_match import _offset
    return math.hypot(*_offset(a, b))


def _raw(row):
    return {"id": row["line"], "tracklet": row["tracklet"] or None,
            "station": row["station"], "utc": itf.iso(row["utc_us"]),
            "ra_deg": row["ra"], "dec_deg": row["dec"],
            "mpc80": row["raw"].decode("ascii")}


def _family(db, row):
    if not row["tracklet"]:
        return [row]
    return db.execute(
        "SELECT * FROM obs WHERE station=? AND tracklet=? AND utc_us BETWEEN ? AND ? ORDER BY utc_us,line",
        (row["station"], row["tracklet"], row["utc_us"]-itf.MICRODAY//2,
         row["utc_us"]+itf.MICRODAY//2),
    ).fetchall()


def _advance(pos,east,north,hours):
    if not hours or not (east or north):
        return pos
    ra0, dec0 = map(math.radians,pos)
    theta = math.radians(hours * math.hypot(east,north) / 3600)
    bearing = math.atan2(east,north)
    dec = math.asin(max(-1,min(1,math.sin(dec0)*math.cos(theta)+
                              math.cos(dec0)*math.sin(theta)*math.cos(bearing))))
    ra = ra0 + math.atan2(math.sin(bearing)*math.sin(theta)*math.cos(dec0),
                          math.cos(theta)-math.sin(dec0)*math.sin(dec))
    return math.degrees(ra)%360, math.degrees(dec)


def _waypoints(value):
    from orbit_atlas.sky_match import _position, _time
    if not value:
        return []
    if not isinstance(value,str) or len(value)>10_000:
        raise ValueError("ITF waypoints must be CSV text, at most 20 lines.")
    rows = [r for r in csv.reader(value.splitlines()) if r and any(x.strip() for x in r)]
    if len(rows)>20:
        raise ValueError("Enter up to 20 ITF waypoints.")
    result=[]
    for row in rows:
        if len(row) not in (4,6):
            raise ValueError("Each ITF waypoint is UTC,station,RA,Dec[,east,north].")
        t, station, ra, dec, *motion = (s.strip() for s in row)
        station = station.upper()  # the index stores MPC codes in uppercase, as Sky Match does
        if not itf.MPC_CODE.fullmatch(station):
            raise ValueError("Enter a three-character MPC station code for each waypoint.")
        rates = tuple(map(float,motion)) if motion else None
        if rates and not all(math.isfinite(r) and abs(r)<=3600 for r in rates):
            raise ValueError("Waypoint rates must be finite and at most 3600 arcsec/hour per axis.")
        result.append((_position(ra,dec),_time(t),station,rates))
    return result


def _motion_agreement(family,rates,radius):
    from orbit_atlas.sky_match import _offset
    if not rates or len(family)<2:
        return None
    f,l=family[0],family[-1]
    hours=(l["utc_us"]-f["utc_us"])/3_600_000_000
    if hours<1/6:
        return None
    e,n=_offset((f["ra"],f["dec"]),(l["ra"],l["dec"]))
    error=math.hypot(e-hours*rates[0], n-hours*rates[1])
    return {"agrees":error<=max(1.0,min(radius,3.0)),
            "displacement_error_arcsec":error,"baseline_hours":hours}


def _systematic_offsets(near, matches):
    """Report a same-site timing-convention clue only with two positions/motion."""
    from orbit_atlas.sky_match import _offset
    groups = {}
    for row, pos, time_us, delay, sep in near:
        if row["line"] in matches or not row["tracklet"]:
            continue
        key = (row["station"], row["tracklet"], time_us//itf.MICRODAY)
        pairs = groups.setdefault(key, {})
        if time_us not in pairs or sep < pairs[time_us][-1]:
            pairs[time_us] = (row,pos,time_us,delay,sep)
    leads = []
    for (station, tracklet, _), pairs in groups.items():
        p = sorted(pairs.values(),key=lambda x:x[2])
        if len(p)<2 or p[-1][2]-p[0][2]<120_000_000 or len({x[0]["line"] for x in p})!=len(p):
            continue
        offsets=[x[3] for x in p]
        if max(offsets)-min(offsets)>2:
            continue
        raw1,raw2=p[0][0],p[-1][0]
        seen=_offset(p[0][1],p[-1][1])
        ref=_offset((raw1["ra"],raw1["dec"]),(raw2["ra"],raw2["dec"]))
        delta=math.dist(seen,ref)
        if delta>1.0:
            continue
        leads.append({"tracklet":tracklet,"station":station,"match_count":len(p),
                      "status":"consistent_timing_offset_review",
                      "median_time_offset_s":median(offsets),
                      "motion_displacement_error_arcsec":delta,
                      "measurements":[{**_raw(x[0]),"input_utc":itf.iso(x[2]),
                                       "time_offset_s":x[3],"separation_arcsec":x[4]}
                                      for x in p[:MAX_RESULTS]]})
    return sorted(leads,key=lambda r:(-r["match_count"],abs(r["median_time_offset_s"])))


def search_itf(anchors, waypoints=None, radius=60):
    waypoints = _waypoints(waypoints)
    try:
        path = itf.location()
        if not path.is_file():
            return {"status":"not_installed","message":"ITF not searched: local index is not installed.",
                    "matches":[],"archival_leads":[]}
        with closing(itf.connect(path)) as db:
            meta = itf.metadata(db)
            matches, near = {}, []
            for pos,t,station in anchors:
                when=itf.utc_us(t)
                for r in _near(db,t,station,pos,DUP_ARCSEC,30):
                    sep=_distance(pos,(r["ra"],r["dec"]))
                    signed=(r["utc_us"]-when)/1_000_000
                    if sep>DUP_ARCSEC:
                        continue
                    if abs(signed)<=DUP_SECONDS:
                        matches[r["line"]] = {**_raw(r), "status":"probable_same_reported_observation",
                                               "time_offset_s":abs(signed),"separation_arcsec":sep}
                    else:
                        near.append((r,pos,when,signed,sep))
            timing=_systematic_offsets(near,matches)
            families={y["id"] for x in timing for y in x["measurements"]}
            grouped=[]
            # Do not combine anonymous rows or identically named rows from other sites/nights.
            for item in sorted(matches.values(),key=lambda r:(r["time_offset_s"],r["separation_arcsec"]))[:MAX_RESULTS]:
                if item["id"] in families:
                    continue
                row=db.execute("SELECT * FROM obs WHERE line=?",(item["id"],)).fetchone()
                f=_family(db,row)
                families.update(x["line"] for x in f)
                grouped.append({"tracklet":item["tracklet"],"station":item["station"],
                    "matches_to_inputs":sum(x["line"] in matches for x in f),
                    "measurement_count":len(f),
                    "measurements":[{**_raw(x),"matches_input":x["line"] in matches}
                                    for x in f[:MAX_RESULTS]]})
            leads={}
            search_radius=min(radius,900)
            observed_dates={t.date().isoformat() for _,t,_ in anchors}
            for pos,t,station,rates in waypoints:
                width_s=1800 if rates else 120
                width=search_radius+(math.hypot(*rates)*width_s/3600 if rates else 0)
                for row in _near(db,t,station,pos,width,width_s):
                    elapsed=(row["utc_us"]-itf.utc_us(t))/3_600_000_000
                    forecast=_advance(pos,*rates,elapsed) if rates else pos
                    sep=_distance(forecast,(row["ra"],row["dec"]))
                    if sep>search_radius or row["line"] in families:
                        continue
                    group=_family(db,row)
                    key=group[0]["line"]
                    if key in leads and leads[key]["separation_arcsec"]<=sep:
                        continue
                    stamp=itf.iso(row["utc_us"])
                    different=stamp[:10] not in observed_dates
                    agreement=_motion_agreement(group,rates,search_radius)
                    if agreement and not agreement["agrees"]:
                        continue
                    kind=("possible_additional_night" if different and agreement
                          else "position_time_lead_motion_unverified" if not agreement
                          else "possible_additional_measurement")
                    leads[key]={**_raw(row),"status":kind,
                                "different_utc_date":different,"waypoint_utc":itf.iso(itf.utc_us(t)),
                                "separation_arcsec":sep,"motion_test":agreement,
                                "measurements":[_raw(x) for x in group[:MAX_RESULTS]]}
            ordered=sorted(leads.values(),key=lambda r:(r["motion_test"] is None,r["separation_arcsec"]))
            return {"status":"searched","snapshot":meta,
                    "message":"Probable repeats use the same station, within 2 seconds and 2 arcseconds. A lead is not an official linkage.",
                    "matches":list(matches.values())[:MAX_RESULTS],"match_count":len(matches),
                    "tracklets":grouped,"timing_offset_leads":timing[:MAX_RESULTS],
                    "timing_offset_lead_count":len(timing),"archival_leads":ordered[:MAX_RESULTS],
                    "archival_lead_count":len(ordered),"waypoints_searched":len(waypoints)}
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        return {"status":"unavailable","message":"ITF not searched: the local index could not be read. Refresh or check its configured location.",
                "matches":[],"archival_leads":[]}

