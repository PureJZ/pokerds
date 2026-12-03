"""Skewed workload evaluation against a running isolated gateway.

Hot rooms perform several times as many hands as cold rooms; new probe rooms
are created after the hot workload has warmed up. No synthetic data.
"""
import argparse
import csv
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from benchmark import request,prepare,play,percentile


def imbalance(workers):
    load=[w["tables"]+w["activity"] for w in workers if w["online"]]
    return max(load)/statistics.mean(load) if load and sum(load)>0 else 0


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--url",default="http://127.0.0.1:8080")
    p.add_argument("--tables",type=int,default=12)
    p.add_argument("--hot",type=int,default=3)
    p.add_argument("--hands",type=int,default=4)
    p.add_argument("--hot-multiplier",type=int,default=5)
    p.add_argument("--probe-tables",type=int,default=6)
    p.add_argument("--out",default="skew.csv")
    a=p.parse_args()
    if not 1<=a.hot<=a.tables or min(a.hands,a.hot_multiplier,a.probe_tables)<1:p.error("Invalid workload")
    base=a.url.rstrip("/")
    tables=[prepare(base,i,"holdem") for i in range(a.tables)]
    before=request(base,"/api/workers")
    assignments=[request(base,path)["worker"] for path,_ in tables]
    start=time.monotonic()
    with ThreadPoolExecutor(max_workers=min(32,a.tables)) as pool:
        jobs=[pool.submit(play,base,t,a.hands*(a.hot_multiplier if i<a.hot else 1)) for i,t in enumerate(tables)]
        outcomes=[j.result() for j in jobs]
    elapsed=time.monotonic()-start
    errors=[x[2] for x in outcomes if x[2]]
    loaded=request(base,"/api/workers")
    probes=[prepare(base,a.tables+i,"holdem") for i in range(a.probe_tables)]
    probe_workers=[request(base,path)["worker"] for path,_ in probes]
    final=request(base,"/api/workers")
    samples=[v for x in outcomes for v in x[0]]
    summary=dict(policy=final["policy"],tables=a.tables,hot=a.hot,hot_multiplier=a.hot_multiplier,
                 actions=len(samples),completed_hands=sum(x[1] for x in outcomes),
                 actions_per_second=round(len(samples)/elapsed,3),p95_ms=percentile(samples,.95),
                 initial_imbalance=imbalance(before["workers"]),loaded_imbalance=imbalance(loaded["workers"]),
                 final_imbalance=imbalance(final["workers"]),errors=len(errors))
    with open(a.out,"w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(summary));writer.writeheader();writer.writerow(summary)
    detail=dict(summary=summary,initial_assignments=assignments,probe_assignments=probe_workers,
                before=before,loaded=loaded,final=final,errors=errors)
    Path(a.out).with_suffix(".json").write_text(json.dumps(detail,indent=2))
    print(json.dumps(detail,indent=2))
    if errors:raise SystemExit(1)


if __name__=="__main__":main()
