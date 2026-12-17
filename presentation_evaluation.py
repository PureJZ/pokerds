import json, subprocess, sys, time, os, signal, statistics
from contextlib import contextmanager
from benchmark import request, prepare
from urllib.request import urlopen

#evalution for the poker clusters

#starts n worker processes with server.py worker from 19001 onward 
#checks whether all workers are online, and if it doens't happen within 5 secs, it raises an error
@contextmanager
def cluster(n, mirror):
    env=dict(os.environ,POKERDS_WORKER_KEY="evaluation-private-test-key")
    procs=[]
    try:
        for i in range(n):
            procs.append(subprocess.Popen([sys.executable,"server.py","worker","--port",str(19001+i)],env=env,stdout=subprocess.DEVNULL))
        base="http://127.0.0.1:18080"
        procs.append(subprocess.Popen([sys.executable,"server.py","gateway","--port","18080","--workers",",".join(f"http://127.0.0.1:{19001+i}" for i in range(n)),"--replicas",str(mirror)],env=env,stdout=subprocess.DEVNULL))
        for _ in range(100):
            try:
                workers=request(base,"/api/workers")["workers"]
                if len(workers)==n and all(w["online"] for w in workers):break
            except OSError:pass
            time.sleep(.05)
        else:raise RuntimeError("Cluster unavailable")
        yield base,procs
    finally:
        for p in procs:
            if p.poll() is None:p.terminate()
        for p in procs:p.wait(timeout=5)

#runs benchmark.py against the cluster with 12 tables, 4 hands each and concurrency 8 
#there are no errors if completing exactly 48 hands 
def trial(n,mirror,rep):
    with cluster(n,mirror) as (base,procs):
        out=subprocess.check_output([sys.executable,"benchmark.py","--url",base,"--tables","12","--hands","4","--concurrency","8","--warmup-hands","1"],text=True)
        row=json.loads(out)["summary"]
        assert row["errors"]==0 and row["completed_hands"]==48
        print("RESULT "+json.dumps(dict(kind="performance",workers=n,mirror=mirror,repeat=rep,**{k:row[k] for k in ("actions","actions_per_second","p95_ms","replica_bytes")})),flush=True)

#starts with 2 workers and table, starts a hand, and then kill the worker that owns the table 
#tries to fetch the table again and checks the results against the mirror settings - if mirror =1, then table comes with a different worker, and if not, the fetch fails 
#runs exactly 5 times 
def recovery(mirror,rep):
    with cluster(2,mirror) as (base,procs):
        path,tokens=prepare(base,0,"holdem")
        before=request(base,path+"/start",{"token":tokens[0]})
        survivor,_=prepare(base,1,"holdem")
        procs[before["worker"]].kill();procs[before["worker"]].wait()
        start=time.perf_counter()
        success=False
        preserved=False
        try:
            after=request(base,path+"?token="+tokens[0])
            success=True
            preserved=all(before[k]==after[k] for k in ("version","players","board","pot","turn"))
        except OSError:pass
        elapsed=(time.perf_counter()-start)*1000
        other=request(base,survivor)
        assert other["worker"]!=before["worker"]
        assert success==bool(mirror)
        if success:assert preserved and after["worker"]!=before["worker"]
        print("RESULT "+json.dumps(dict(kind="recovery",mirror=mirror,repeat=rep,recovered=success,preserved=preserved,other_table_available=True,elapsed_ms=elapsed)),flush=True)

if __name__=="__main__":
    import random
    configs=[(n,m,r) for r in range(3) for n,m in [(1,0),(2,0),(3,0),(2,1)]]
    random.Random(339).shuffle(configs)
    for n,m,r in configs:trial(n,m,r)
    for r in range(5):
        for m in (0,1):recovery(m,r)
