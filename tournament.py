"""Distributed bot tournament with round barriers and escalating blinds.

This is an experimental single-coordinator workload, not a durable human
tournament service. Completed tables are historical; only the current roster
is authoritative to this runner.
"""
import argparse
import concurrent.futures
import json
import os
import random
import time
from collections import Counter
from benchmark import request


def groups(roster,size,rng):
    items=list(roster)
    rng.shuffle(items)
    n=(len(items)+size-1)//size
    return [items[i::n] for i in range(n)]


def play_table(base,admin,round_no,table_no,roster,blind,rng_seed):
    rules={"seats":len(roster),"stack":max(20,blind),"small_blind":max(1,blind//2),"big_blind":blind}
    room=request(base,"/api/admin/tournament-table",{"admin_token":admin,"name":f"Tournament R{round_no} T{table_no}",
            "rules":rules,"players":[{"name":name,"chips":chips} for name,chips in roster]})
    path="/api/tables/"+room["id"]
    tokens=room["tokens"]
    state=request(base,path+"/start",{"token":tokens[0]})
    rng=random.Random(rng_seed)
    while state["street"]!="finished":
        i=state["turn"]
        actor=state["players"][i]
        owed=max(0,state["bet"]-actor["street_paid"])
        max_raise=actor["chips"]+actor["street_paid"]
        min_raise=state["bet"]+state["min_raise"]
        others=[p for j,p in enumerate(state["players"]) if j!=i and not p["folded"] and p["chips"]>0]
        # Vary aggression; if raising is not reopened, fall back to call/check.
        action="call" if owed else "check"
        amount=None
        if others and max_raise>=min_raise and rng.random()<.28:
            action="raise";amount=min(max_raise,min_raise+blind)
        elif owed and rng.random()<.12:action="fold"
        payload={"token":tokens[i],"action":action,"amount":amount,"request_id":f"r{round_no}-{state['version']}",
                 "hand":state["hand"],"turn_serial":state["turn_serial"]}
        try:state=request(base,path+"/action",payload)
        except Exception as e:
            # Only an HTTP 400 is a rejected legal-choice attempt; do not mask
            # transport errors or retry with a different effect after an uncertain commit.
            import urllib.error
            if not isinstance(e,urllib.error.HTTPError) or e.code!=400 or action!="raise":raise
            payload.update(action="call" if owed else "check",amount=None)
            state=request(base,path+"/action",payload)
    balances={p["name"]:p["chips"] for p in state["players"]}
    if sum(balances.values())!=sum(chips for _,chips in roster):raise RuntimeError("Table chips not conserved")
    return balances,room["id"],state["worker"]


def run(base,admin,players,stack,table_size,max_rounds,seed):
    rng=random.Random(seed)
    roster={f"Bot{i+1:03d}":stack for i in range(players)}
    total=players*stack
    history=[]
    start=time.monotonic()
    for round_no in range(1,max_rounds+1):
        if len(roster)<2:break
        blind=min(200000,10*2**min(14,(round_no-1)//3))
        partitions=groups(roster.items(),table_size,rng)
        if any(len(part)<2 for part in partitions):raise RuntimeError("Unbalanced partitions")
        seeds=[rng.randrange(2**32) for _ in partitions]
        new={}
        owners=Counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(16,len(partitions))) as pool:
            futures=[pool.submit(play_table,base,admin,round_no,i,part,blind,seeds[i]) for i,part in enumerate(partitions)]
            for future in concurrent.futures.as_completed(futures):
                balances,ident,owner=future.result()
                if set(new)&set(balances):raise RuntimeError("Duplicate tournament player")
                new.update(balances);owners[owner]+=1
        if set(new)!=set(roster) or sum(new.values())!=total:raise RuntimeError("Tournament roster or chip invariant failed")
        roster={name:chips for name,chips in new.items() if chips>0}
        report=dict(round=round_no,players=len(roster),tables=len(partitions),blind=blind,
                    eliminated=len(new)-len(roster),chips=sum(roster.values()),workers=dict(owners))
        history.append(report);print(json.dumps(report),flush=True)
    standings=sorted(roster.items(),key=lambda x:(-x[1],x[0]))
    return {"initial_players":players,"initial_chips":total,"winner":standings[0][0] if len(standings)==1 else None,
            "standings":standings,"rounds":history,"elapsed_seconds":round(time.monotonic()-start,3)}


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--url",default="http://localhost:8080")
    p.add_argument("--players",type=int,default=24)
    p.add_argument("--stack",type=int,default=200)
    p.add_argument("--table-size",type=int,default=6)
    p.add_argument("--rounds",type=int,default=30)
    p.add_argument("--seed",type=int,default=1)
    p.add_argument("--out",default="tournament_results.json")
    a=p.parse_args()
    admin=os.environ.get("POKERDS_ADMIN_TOKEN")
    if not admin:p.error("Set POKERDS_ADMIN_TOKEN to the running gateway's admin token")
    if not 2<=a.players<=1000 or not 3<=a.table_size<=9 or not 20<=a.stack<=100000 or a.rounds<1:p.error("Invalid tournament settings")
    result=run(a.url.rstrip("/"),admin,a.players,a.stack,a.table_size,a.rounds,a.seed)
    with open(a.out,"w") as f:json.dump(result,f,indent=2)
    print(json.dumps({k:v for k,v in result.items() if k!="rounds"},indent=2))


if __name__=="__main__":main()
