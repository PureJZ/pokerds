"""Distributed play-money bot league: independent heads-up matches across workers.

Scores are chip deltas, not a multi-table elimination tournament.
No untrusted code execution: strategies are built-in functions.
"""
import argparse
import csv
import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from benchmark import request

STRATEGIES=("passive","random","aggressive","tight")


def choose(strategy,state,actor,rng):
    p=state["players"][actor]
    if state["street"] in ("discard","reveal"):
        return state["street"],0
    owed=state["bet"]-p["street_paid"]
    minimum=state["bet"]+state["min_raise"]
    maximum=p["chips"]+p["street_paid"]
    legal_raise=minimum<=maximum and state["can_raise"]
    if strategy=="tight" and owed>state["rules"]["big_blind"]*3: return "fold",None
    if strategy=="random" and owed>0 and rng.random()<.15: return "fold",None
    if legal_raise and rng.random()<{"passive":0,"random":.15,"aggressive":.45,"tight":.08}[strategy]:
        return "raise",min(maximum,minimum+state["rules"]["big_blind"])
    return ("call" if owed>0 else "check"),None


def match(base, pair, rounds, ident, variant):
    rng=random.Random(ident)
    room=request(base,"/api/tables",{"name":f"league-{ident}","variant":variant,
                                  "rules":{"seats":2,"stack":1000}})
    path="/api/tables/"+room["id"]
    tokens=[request(base,path+"/join",{"name":s})["token"] for s in pair]
    state=None
    completed=0
    for _ in range(rounds):
        if state and min(p["chips"] for p in state["players"])==0: break
        state=request(base,path+"/start",{"token":tokens[0]})
        while state["street"]!="finished":
            actor=state["turn"]
            # Fetch the acting seat's private view, just as a human client would.
            state=request(base,path+"?token="+tokens[actor])
            action,amount=choose(pair[actor],state,actor,rng)
            state=request(base,path+"/action",{"token":tokens[actor],"action":action,
                "amount":amount,"hand":state["hand"],"request_id":str(state["version"])})
        completed+=1
    return dict(match=ident,first=pair[0],second=pair[1],hands=completed,
                first_chips=state["players"][0]["chips"],second_chips=state["players"][1]["chips"],
                worker=state["worker"])


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--url",default="http://127.0.0.1:8080")
    p.add_argument("--hands",type=int,default=20)
    p.add_argument("--repeats",type=int,default=2)
    p.add_argument("--concurrency",type=int,default=6)
    p.add_argument("--variant",default="holdem")
    p.add_argument("--csv",default="league.csv")
    a=p.parse_args()
    if min(a.hands,a.repeats,a.concurrency)<1: p.error("positive parameters required")
    pairs=[order for x,y in combinations(STRATEGIES,2) for order in ((x,y),(y,x)) for _ in range(a.repeats)]
    with ThreadPoolExecutor(max_workers=a.concurrency) as pool:
        jobs=[pool.submit(match,a.url.rstrip("/"),pair,a.hands,i,a.variant) for i,pair in enumerate(pairs)]
        results=[j.result() for j in jobs]
    points=Counter()
    for row in results:
        points[row["first"]]+=row["first_chips"]-1000
        points[row["second"]]+=row["second_chips"]-1000
    with open(a.csv,"w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(results[0]))
        writer.writeheader()
        writer.writerows(results)
    print(json.dumps({"matches":len(results),"hands":sum(r["hands"] for r in results),
                      "leaderboard":points.most_common(),"csv":a.csv},indent=2))


if __name__=="__main__":
    main()
