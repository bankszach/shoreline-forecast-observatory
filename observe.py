"""Read NOAA's public survey data and maintain the prospective forecast ledger."""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess
from collections import defaultdict
from statistics import mean

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "ledger.json"
API = "https://portal.diver.orr.noaa.gov/pentaho/mdmap/"
SITES = {1450: "Sea Isle City · 40th Street", 1451: "Ocean City · 22nd Street", 252: "South Beach State Park · South Jetty"}
NOW = dt.datetime.now(dt.timezone.utc)
DAY = NOW.date().isoformat()

def fetch(path):
    data = subprocess.check_output(["curl", "-fsSL", "--retry", "3", "--max-time", "90", API + path])
    return json.loads(data)

def samples(site, surveys):
    cells = defaultdict(dict)
    for row in fetch(f"search/debris?site={site}"):
        if (row["site"] == site and row["material_type"] == "plastic" and
            row["item_type"] == "bottle-or-container-caps" and not row["custom"] and
            row["back_barrier"] is False and isinstance(row["count"], int) and row["count"] >= 0):
            cells[row["survey"]][row["transect"]] = row["count"]
    result = []
    for row in surveys:
        strips = row["transects"] or []
        if row["site"] != site or not row["verified"] or row["incomplete"] or len(set(strips)) != 4 or not ("2022" < row["date"] < DAY):
            continue
        counts = cells[row["id"]]
        if all(s in counts for s in strips):
            result.append(dict(id=row["id"], date=row["date"], hits=sum(counts[s]>0 for s in strips)))
    return sorted(result, key=lambda r:(r["date"],r["id"]))

def prediction(history, window):
    recent = history[-window:]
    return (sum(r["hits"]>=2 for r in recent) + 1)/(len(recent)+2)

def fit(history):
    # Expanding-window validation. At least six visits must precede each test.
    windows = [3, 6, 12]
    return min(windows, key=lambda w: mean((prediction(history[:i], w)-(history[i]["hits"]>=2))**2
                                           for i in range(6,len(history)))) if len(history)>=10 else 6

def run():
    state = json.loads(STATE.read_text()) if STATE.exists() else dict(forecasts=[], scores=[], fits={}, reviews={})
    surveys = fetch("search/surveys")
    histories = {str(s):samples(s,surveys) for s in SITES}
    if any(len(h)<3 for h in histories.values()):
        raise RuntimeError("Insufficient verified four-transect history; retained last ledger")
    week = NOW.strftime("%G-W%V")
    for site,h in histories.items():
        model_key = DAY[:7] + "/" + site
        state["fits"].setdefault(model_key,dict(window=fit(h), fitted=DAY, surveys=len(h)))
        w = state["fits"][model_key]["window"]
        if state["reviews"].get(site)!=week:
            resolved = {r["survey"] for r in state["scores"]}
            for obs in h:
                eligible=[r for r in state["forecasts"] if r["site"]==site and r["day"]<obs["date"] and r["target_after"]<obs["date"]]
                # Only a forecast for which this is the first qualifying observation.
                eligible=[r for r in eligible if not any(r["day"]<x["date"]<obs["date"] for x in h)]
                if eligible and obs["id"] not in resolved:
                    f=max(eligible,key=lambda r:r["day"])
                    state["scores"].append(dict(site=site,survey=obs["id"],date=obs["date"],hits=obs["hits"],forecast_day=f["day"],p=f["p"],baseline=f["baseline"],scored=DAY))
            state["reviews"][site]=week
        if not any(r["site"]==site and r["day"]==DAY for r in state["forecasts"]):
            state["forecasts"].append(dict(site=site,name=SITES[int(site)],day=DAY,issued=NOW.isoformat(),target_after=h[-1]["date"],n=len(h),p=prediction(h,w),baseline=prediction(h,len(h)),window=w))
    state.update(checked=NOW.isoformat(), source="NOAA MDMAP",latest={k:v[-1]["date"] for k,v in histories.items()})
    temp=STATE.with_suffix(".tmp")
    temp.write_text(json.dumps(state,indent=2,ensure_ascii=False)+"\n")
    os.replace(temp,STATE)
if __name__=="__main__":
    run()
