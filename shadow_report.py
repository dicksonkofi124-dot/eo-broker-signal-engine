"""Offline JSON report. No web server or broker connection."""
import argparse
import json
from model_artifact import load
from shadow_journal import Journal
from paired_uncertainty import uncertainty

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("journal","asset","champion","champion-id","challenger","challenger-id"):
        p.add_argument("--"+name,required=True)
    a=p.parse_args()
    champion=load(a.champion,expected_id=a.champion_id)
    challenger=load(a.challenger,expected_id=a.challenger_id)
    horizon=champion["manifest"]["horizon_seconds"]
    if horizon!=challenger["manifest"]["horizon_seconds"]: p.error("Different horizons")
    j=Journal(a.journal)
    try:
        data=j.paired(a.asset,horizon,a.champion_id,a.challenger_id)
    finally: j.close()
    rows=data.pop("rows")
    result={"asset":a.asset,"horizon":horizon,**data,"n":len(rows),"deployment_authorized":False}
    result["evaluation"]=uncertainty(champion,challenger,rows) if rows else None
    print(json.dumps(result,indent=2,allow_nan=False))

if __name__=="__main__": main()
