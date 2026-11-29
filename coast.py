"""Forecast the open-coast minus bay daily mean tide residual (cm, UTC days)."""
import calendar
import datetime as dt
import json
import math
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean, median
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent
FILE = ROOT / "coast.json"
API = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter?"
NOW = dt.datetime.now(dt.timezone.utc)
TODAY = NOW.date()
STATIONS = ["9410230", "9410170"]
WINDOWS = [1, 3, 7, 14, 28]

def fetch(task):
    station, product, start, end = task
    q = dict(product=product, station=station, begin_date=start.strftime("%Y%m%d"), end_date=end.strftime("%Y%m%d"), datum="MLLW", units="metric", time_zone="gmt", format="json", application="ShorelineObservatory")
    if product == "predictions":
        q["interval"] = "h"
    result = json.loads(subprocess.check_output(["curl","-fsSL","--retry","2","--max-time","90", API + urlencode(q)]))
    rows = result.get("data", result.get("predictions"))
    if rows is None:
        raise RuntimeError(str(result.get("error")))
    values = {}
    for r in rows:
        if not r["t"].endswith(":00") or not r["v"].strip() or any(x=="1" for x in r.get("f","").split(",")[1:]):
            continue
        v = float(r["v"])
        if math.isfinite(v):
            values[r["t"]] = v
    return station, product, values

def predict(obs, day, w):
    # The previous complete UTC day at issue time is target minus two days.
    points = [r["gap"] for d,r in obs.items() if day-dt.timedelta(days=w+1)<=dt.date.fromisoformat(d)<=day-dt.timedelta(days=2)]
    return median(points) if len(points)>=(w+1)//2 else None

def run():
    state = json.loads(FILE.read_text()) if FILE.exists() else dict(obs={},forecasts=[], fits={})
    obs=state["obs"]
    start=TODAY-dt.timedelta(days=135 if not obs else max(7,(TODAY-dt.date.fromisoformat(max(obs))).days+2))
    end=TODAY-dt.timedelta(days=1)
    tasks=[]
    while start<=end:
        last=min(end,start.replace(day=calendar.monthrange(start.year,start.month)[1]))
        tasks.extend((s,p,start,last) for s in STATIONS for p in ["water_level","predictions"])
        start=last+dt.timedelta(days=1)
    series={(s,p):{} for s,p,*_ in tasks}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for s,p,values in pool.map(fetch,tasks):
            series[s,p].update(values)
    days={}
    for t in sorted(set.intersection(*(set(v) for v in series.values()))):
        days.setdefault(t[:10],[]).append([(series[s,"water_level"][t]-series[s,"predictions"][t])*100 for s in STATIONS])
    for d,rows in days.items():
        if len(rows)>=20:
            a,b=map(mean,zip(*rows))
            obs.setdefault(d,dict(pier=round(a,3),bay=round(b,3),gap=round(a-b,3),hours=len(rows)))
    latest=max(obs)
    month=TODAY.strftime("%Y-%m")
    if month not in state["fits"]:
        errors={w:[] for w in WINDOWS}
        for d,r in sorted(obs.items())[-90:]:
            dd=dt.date.fromisoformat(d)
            candidates=[predict(obs,dd,w) for w in WINDOWS]
            if all(v is not None for v in candidates):
                for w,v in zip(WINDOWS,candidates):
                    errors[w].append(abs(r["gap"]-v))
        if min(map(len,errors.values()))<25: raise RuntimeError("Too few common historical test days")
        state["fits"][month]=dict(window=min(WINDOWS,key=lambda w:mean(errors[w])),days=len(errors[1]),fitted=TODAY.isoformat())
    target=TODAY+dt.timedelta(days=1)
    w=state["fits"][month]["window"]
    p=predict(obs,target,w)
    if p is not None and latest==end.isoformat() and not any(f["target"]==target.isoformat() for f in state["forecasts"]):
        state["forecasts"].append(dict(target=target.isoformat(),issued=NOW.isoformat(),p=round(p,2),last=obs[latest]["gap"],window=w))
    weekly = {}
    for f in state["forecasts"]:
        actual = obs.get(f["target"])
        if actual is None:
            continue
        week = dt.date.fromisoformat(f["target"]).strftime("%G-W%V")
        if week >= TODAY.strftime("%G-W%V"):
            continue
        weekly.setdefault(week, []).append((f,actual["gap"]))
    state["weekly"] = {week: dict(days=len(rows), model_mae=mean(abs(f["p"]-v) for f,v in rows),
                                 persistence_mae=mean(abs(f["last"]-v) for f,v in rows),
                                 zero_mae=mean(abs(v) for _,v in rows)) for week,rows in weekly.items()}
    state.update(checked=NOW.isoformat(),latest=latest)
    temp=FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(state,indent=2)+"\n")
    os.replace(temp,FILE)
if __name__=="__main__":
    run()
