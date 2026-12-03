"""Concurrent play-money table workload. Outputs observed metrics as JSON and optional CSV."""
import argparse
import csv
import json
import math
import statistics
import time
import uuid
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed


def request(base, path, data=None):
    body = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(base+path,data=body,headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=15) as res:
        return json.load(res)


def prepare(base, i, variant, stack=1000):
    room = request(base,"/api/tables",{"name":f"bench-{i}","variant":variant,"rules":{"stack":stack},"request_id":uuid.uuid4().hex})
    path = "/api/tables/"+room["id"]
    tokens = [request(base,path+"/join",{"name":f"bot-{n}","request_id":uuid.uuid4().hex})["token"] for n in range(2)]
    return path,tokens


def play(base, table, hands, raw=None):
    path,tokens = table
    samples = []
    completed = 0
    error = None
    try:
        state=request(base,path)
        for _ in range(hands):
            # Rebuy only between hands, so a fixed workload does not stop
            # early when a bot busts. Rebuys are excluded from action latency.
            for i,p in enumerate(state["players"]):
                if p["chips"]==0:
                    state=request(base,path+"/control",{"token":tokens[i],"command":"rebuy","request_id":uuid.uuid4().hex})
            state = request(base,path+"/start",{"token":tokens[0],"request_id":uuid.uuid4().hex})
            while state["street"]!="finished":
                actor = state["turn"]
                player = state["players"][actor]
                action = (state["street"] if state["street"] in ("discard","reveal") else
                          "call" if state["bet"]>player["street_paid"] else "check")
                data = {"token":tokens[actor],"action":action,"amount":0,
                        "hand":state["hand"],"turn_serial":state["turn_serial"],"request_id":uuid.uuid4().hex}
                start = time.perf_counter()
                state = request(base,path+"/action",data)
                elapsed=(time.perf_counter()-start)*1000
                samples.append(elapsed)
                if raw is not None:raw.append(dict(table=path.rsplit("/",1)[-1],hand=state["hand"],version=state["version"],action=action,latency_ms=round(elapsed,6)))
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
    p.add_argument("--samples",help="Optional CSV of individual successful action latencies")
    p.add_argument("--stack",type=int,default=1000)
    p.add_argument("--warmup-hands",type=int,default=0)
    args=p.parse_args()
    if min(args.tables,args.hands,args.concurrency)<1 or args.warmup_hands<0 or not 20<=args.stack<=1000000: p.error("invalid workload")
    base=args.url.rstrip("/")
    tables=[prepare(base,i,args.variant,args.stack) for i in range(args.tables)]
    if args.warmup_hands:
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            warmed=list(pool.map(lambda t:play(base,t,args.warmup_hands),tables))
        if any(x[2] for x in warmed):
            raise RuntimeError("Warmup failed: "+str([x[2] for x in warmed if x[2]]))
    raw=[] if args.samples else None
    before=request(base,"/api/metrics")
    samples,errors=[],[]
    hands=0
    start=time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        tasks=[pool.submit(play,base,t,args.hands,raw) for t in tables]
        for future in as_completed(tasks):
            result,count,error=future.result()
            samples.extend(result)
            hands+=count
            if error: errors.append(error)
    seconds=time.perf_counter()-start
    after=request(base,"/api/metrics")
    delta={k:v-before["metrics"].get(k,0) for k,v in after["metrics"].items()}
    summary=dict(tables=args.tables, concurrency=args.concurrency, variant=args.variant, stack=args.stack,warmup_hands=args.warmup_hands,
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
    if args.samples:
        with open(args.samples,"w",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=["table","hand","version","action","latency_ms"])
            writer.writeheader();writer.writerows(raw)
    if errors: raise SystemExit(1)


if __name__=="__main__":
    main()
