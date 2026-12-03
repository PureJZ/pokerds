"""Concurrent play-money table workload. Outputs observed metrics as JSON and optional CSV."""
import argparse
import csv
import json
import math
import statistics
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed


def request(base, path, data=None):
    body = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(base+path,data=body,headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=15) as res:
        return json.load(res)


def prepare(base, i, variant):
    room = request(base,"/api/tables",{"name":f"bench-{i}","variant":variant})
    path = "/api/tables/"+room["id"]
    tokens = [request(base,path+"/join",{"name":f"bot-{n}"})["token"] for n in range(2)]
    return path,tokens


def play(base, table, hands):
    path,tokens = table
    samples = []
    completed = 0
    error = None
    try:
        for _ in range(hands):
            state = request(base,path+"/start",{"token":tokens[0]})
            while state["street"]!="finished":
                actor = state["turn"]
                player = state["players"][actor]
                action = (state["street"] if state["street"] in ("discard","reveal") else
                          "call" if state["bet"]>player["street_paid"] else "check")
                data = {"token":tokens[actor],"action":action,"amount":0,
                        "hand":state["hand"],"request_id":str(state["version"])}
                start = time.perf_counter()
                state = request(base,path+"/action",data)
                samples.append((time.perf_counter()-start)*1000)
            completed += 1
    except Exception as exc:
        error = f"{path}: {exc}"
    return samples,completed,error


def percentile(values, q):
    return sorted(values)[max(0,math.ceil(q*len(values))-1)] if values else None


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--url",default="http://127.0.0.1:8080")
    p.add_argument("--tables",type=int,default=20)
    p.add_argument("--hands",type=int,default=5)
    p.add_argument("--concurrency",type=int,default=10)
    p.add_argument("--variant",choices=["holdem","omaha","pineapple","early-pineapple","shortdeck","competition","doubleboard"],default="holdem")
    p.add_argument("--csv")
    args=p.parse_args()
    if min(args.tables,args.hands,args.concurrency)<1: p.error("positive workload required")
    base=args.url.rstrip("/")
    tables=[prepare(base,i,args.variant) for i in range(args.tables)]
    before=request(base,"/api/metrics")
    samples,errors=[],[]
    hands=0
    start=time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        tasks=[pool.submit(play,base,t,args.hands) for t in tables]
        for future in as_completed(tasks):
            result,count,error=future.result()
            samples.extend(result)
            hands+=count
            if error: errors.append(error)
    seconds=time.perf_counter()-start
    after=request(base,"/api/metrics")
    delta={k:v-before["metrics"].get(k,0) for k,v in after["metrics"].items()}
    summary=dict(tables=args.tables, concurrency=args.concurrency, variant=args.variant,
                 requested_hands=args.tables*args.hands, completed_hands=hands,
                 actions=len(samples),seconds=round(seconds,3),
                 actions_per_second=round(len(samples)/seconds,2),
                 mean_ms=round(statistics.mean(samples),3) if samples else None,
                 p50_ms=percentile(samples,.50),p95_ms=percentile(samples,.95),
                 p99_ms=percentile(samples,.99),errors=len(errors),policy=after["policy"],
                 replica_target=after["replicas"],replication=after.get("replication","snapshot"),
                 delta_writes=delta.get("delta_writes",0),checkpoint_writes=delta.get("checkpoint_writes",0),
                 replica_bytes=delta.get("replica_bytes",0),
                 failovers=delta.get("failovers",0),degraded_commits=delta.get("degraded_commits",0))
    print(json.dumps(dict(summary=summary,error_details=errors,metric_delta=delta),indent=2))
    if args.csv:
        with open(args.csv,"w",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=list(summary))
            writer.writeheader()
            writer.writerow(summary)
    if errors: raise SystemExit(1)


if __name__=="__main__":
    main()
