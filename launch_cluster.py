import argparse
import os
import secrets
import subprocess
import sys
import time
from urllib.request import Request,urlopen
from pathlib import Path


def main():

    p=argparse.ArgumentParser()
    p.add_argument("--workers",type=int,default=3)              #adds 3 workers 
    p.add_argument("--replicas",type=int,choices=[0,1],default=1)
    p.add_argument("--port",type=int,default=8080)
    p.add_argument("--worker-port",type=int,default=9001)
    p.add_argument("--no-backup",action="store_true",help="Do not start a standby gateway")
    a=p.parse_args()

    #checking within boundaries 
    if not 1<=a.workers<=16:p.error("Choose 1–16 workers")
    env=dict(os.environ)
    env.setdefault("POKERDS_WORKER_KEY",secrets.token_hex(24))      #creates a unique key to every process so the gateway caN call the workers internal routes  
    children=[]
    server=str(Path(__file__).with_name("server.py"))

    #child process? 
    def spawn(args):
        proc=subprocess.Popen([sys.executable,server,*args],env=env)
        children.append(proc)
        return proc
    
    def ready(url,proc):
        for _ in range(100):
            if proc.poll() is not None:raise RuntimeError("Process exited")
            try:
                req=Request(url,headers={"X-PokerDS-Worker-Key":env["POKERDS_WORKER_KEY"]})
                with urlopen(req,timeout=.5):return
            except OSError:time.sleep(.05)
        raise RuntimeError("Startup failed")

    #
    try:
        urls=[]
        #for each worker, it picks a port from 9001 onward, and spawns server.py worker 
        for i in range(a.workers):
            port=a.worker_port+i
            url=f"http://127.0.0.1:{port}"
            proc=spawn(["worker","--port",str(port)])
            ready(url+"/health",proc)
            urls.append(url)
            print(f"Worker {i}: PID {proc.pid}",flush=True)
        gw=["--workers",",".join(urls),"--replicas",str(a.replicas)]        #list of worker urls and the replica setting 
        primary=f"http://127.0.0.1:{a.port}"
        if a.no_backup:
            proc=spawn(["gateway","--port",str(a.port),*gw])
        else:
            # Backup gateway on the next port; the pair replicate to each other.
            backup=f"http://127.0.0.1:{a.port+1}"
            bproc=spawn(["gateway","--port",str(a.port+1),"--standby","--peer",primary,"--peer-public",f"http://localhost:{a.port}",*gw])
            ready(backup+"/api/config",bproc)
            print(f"Backup gateway: PID {bproc.pid}",flush=True)
            proc=spawn(["gateway","--port",str(a.port),"--peer",backup,"--peer-public",f"http://localhost:{a.port+1}",*gw])
        ready(primary+"/api/config",proc)
        print(f"Gateway: PID {proc.pid}",flush=True)
        print(f"Open http://localhost:{a.port}"+("" if a.no_backup else f" (backup gateway: http://localhost:{a.port+1})"),flush=True)
        proc.wait()          #blocks until the primary exits 
        # Keep the cluster up for the backup gateway if the primary dies.
        while not a.no_backup and bproc.poll() is None:time.sleep(.5)

    #just kills the processes 
    except KeyboardInterrupt:pass

    finally:
        for proc in children:
            if proc.poll() is None:proc.terminate()
        for proc in children:
            try:proc.wait(timeout=3)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()       


if __name__=="__main__":
    main()
