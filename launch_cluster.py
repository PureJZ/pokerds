"""Run a local cluster without Docker; all worker ports stay on loopback."""
import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from chaos_benchmark import ready


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--workers",type=int,default=3)
    p.add_argument("--port",type=int,default=8080)
    p.add_argument("--worker-port",type=int,default=9001)
    p.add_argument("--replicas",type=int,default=1)
    p.add_argument("--policy",choices=["least","round-robin","weighted","two-choice","random"],default="weighted")
    p.add_argument("--replication",choices=["snapshot","delta"],default="delta")
    p.add_argument("--journal")
    p.add_argument("--rebalance-interval",type=float,default=15)
    a=p.parse_args()
    ports=list(range(a.worker_port,a.worker_port+a.workers))
    if not 1<=a.workers<=32 or a.port in ports or not all(1<=x<=65535 for x in [a.port,*ports]) or a.replicas<0 or a.rebalance_interval<0:p.error("Invalid cluster settings")
    server=str(Path(__file__).with_name("server.py"))
    children=[]
    env=dict(os.environ)
    if not env.get("POKERDS_WORKER_KEY"):
        from secrets import token_hex
        env["POKERDS_WORKER_KEY"]=token_hex(24)
    # Readiness check requires the key for protected workers.
    import urllib.request,json
    def check_worker(url,proc):
        for _ in range(100):
            if proc.poll() is not None:raise RuntimeError("Worker exited during startup")
            try:
                req=urllib.request.Request(url+"/health",headers={"X-PokerDS-Worker-Key":env["POKERDS_WORKER_KEY"]})
                with urllib.request.urlopen(req,timeout=.5) as res:return json.load(res)
            except OSError:time.sleep(.05)
        raise RuntimeError("Worker did not become ready")
    def spawn(args):
        proc=subprocess.Popen([sys.executable,server,*args],env=env,start_new_session=True)
        children.append(proc);return proc
    def stop(*_):raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    try:
        urls=[]
        for port in ports:
            url="http://127.0.0.1:"+str(port)
            proc=spawn(["worker","--port",str(port)])
            check_worker(url,proc);urls.append(url)
        args=["gateway","--port",str(a.port),"--workers",",".join(urls),"--replicas",str(a.replicas),
              "--policy",a.policy,"--replication",a.replication,"--rebalance-interval",str(a.rebalance_interval)]
        if a.journal:args.extend(["--journal",a.journal])
        gateway=spawn(args)
        ready("http://127.0.0.1:"+str(a.port),"/api/config")
        if gateway.poll() is not None:raise RuntimeError("Gateway exited during startup")
        print("Cluster ready at http://localhost:"+str(a.port),flush=True)
        for i,proc in enumerate(children[:-1]):print("Worker",i,"PID",proc.pid,"port",ports[i],flush=True)
        print("Gateway PID",gateway.pid,flush=True)
        print("Stop individual worker PIDs to test failover; Ctrl+C stops the cluster.",flush=True)
        return gateway.wait()
    except KeyboardInterrupt:return 0
    finally:
        for proc in reversed(children):
            if proc.poll() is None:proc.terminate()
        for proc in children:
            try:proc.wait(timeout=5)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()


if __name__=="__main__":raise SystemExit(main())
