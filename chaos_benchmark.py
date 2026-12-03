"""Repeatable local process-kill experiment, using fresh clusters per trial."""
import argparse
import csv
import socket
import subprocess
import sys
import time
from pathlib import Path
from benchmark import request


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        return s.getsockname()[1]


def ready(base,path):
    for _ in range(100):
        try: return request(base,path)
        except Exception: time.sleep(.05)
    raise RuntimeError("Process did not become ready")


def trial(replicas, index):
    ports=[]
    while len(ports)<3:
        p=port()
        if p not in ports: ports.append(p)
    urls=["http://127.0.0.1:"+str(p) for p in ports]
    processes=[]
    server=str(Path(__file__).with_name("server.py"))
    def spawn(args):
        p=subprocess.Popen([sys.executable,server,*args],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        processes.append(p)
        return p
    try:
        for i in range(2):
            spawn(["worker","--port",str(ports[i])])
            ready(urls[i],"/health")
        spawn(["gateway","--port",str(ports[2]),"--workers",",".join(urls[:2]),"--replicas",str(replicas)])
        base=urls[2]
        ready(base,"/api/workers")
        room=request(base,"/api/tables",{"name":"chaos","variant":"holdem"})
        path="/api/tables/"+room["id"]
        tokens=[request(base,path+"/join",{"name":str(i)})["token"] for i in range(2)]
        state=request(base,path+"/start",{"token":tokens[0]})
        actor=state["turn"]
        payload={"token":tokens[actor],"action":"call","request_id":"once","hand":state["hand"]}
        before=request(base,path+"/action",payload)
        owner=before["worker"]
        processes[owner].kill()
        processes[owner].wait()
        start=time.perf_counter()
        after=request(base,path+"?token="+tokens[actor])
        client_ms=(time.perf_counter()-start)*1000
        duplicate=request(base,path+"/action",payload)
        metrics=request(base,"/api/metrics")["metrics"]
        consistent=all(before[k]==after[k] for k in ("board","players","pot","turn","version","hand"))
        no_duplicate=duplicate["version"]==after["version"] and duplicate["pot"]==after["pot"]
        return dict(trial=index,replicas=replicas,old_worker=owner,new_worker=after["worker"],
                    client_recovery_ms=round(client_ms,3),gateway_recovery_ms=metrics.get("recovery_ms_total",0),
                    replica_reads=metrics.get("replica_reads",0),state_consistent=consistent,
                    duplicate_safe=no_duplicate,failovers=metrics.get("failovers",0))
    finally:
        for p in processes:
            if p.poll() is None: p.terminate()
        for p in processes:
            try: p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--trials",type=int,default=5)
    p.add_argument("--csv",default="chaos.csv")
    a=p.parse_args()
    if a.trials<1: p.error("positive trial count required")
    rows=[]
    for n in range(a.trials):
        for replicas in (n%2,1-n%2):
            row=trial(replicas,n)
            print(row,flush=True)
            rows.append(row)
    with open(a.csv,"w",newline="") as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    if not all(r["state_consistent"] and r["duplicate_safe"] and r["failovers"]==1 for r in rows):
        raise SystemExit(1)


if __name__=="__main__":
    main()
