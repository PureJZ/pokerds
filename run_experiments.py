"""Local reproducible scale/replication experiments and dependency-free SVG charts."""
import argparse
import csv
import json
import statistics
import platform
import random
import os
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape
from chaos_benchmark import port,ready

ROOT=Path(__file__).resolve().parent


def trial(workers, replicas, concurrency, tables, hands, replication='delta', lock_scope='table', warmup=0, samples=None, policy='least'):
    ports=set()
    while len(ports)<workers+1: ports.add(port())
    ports=list(ports)
    urls=["http://127.0.0.1:"+str(p) for p in ports]
    procs=[]
    def spawn(args):
        proc=subprocess.Popen([sys.executable,str(ROOT/"server.py"),*args],
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        procs.append(proc)
    try:
        for i in range(workers):
            spawn(["worker","--port",str(ports[i]),"--lock-scope",lock_scope])
            ready(urls[i],"/health")
        spawn(["gateway","--port",str(ports[-1]),"--workers",",".join(urls[:-1]),"--replicas",str(replicas),"--replication",replication,"--policy",policy])
        ready(urls[-1],"/api/workers")
        result=subprocess.run([sys.executable,str(ROOT/"benchmark.py"),"--url",urls[-1],
                               "--tables",str(tables),"--hands",str(hands),
                               "--concurrency",str(concurrency),"--warmup-hands",str(warmup),*(["--samples",str(samples)] if samples else [])],capture_output=True,text=True,timeout=600)
        if result.returncode: raise RuntimeError(result.stdout+" "+result.stderr)
        return dict(workers=workers,lock_scope=lock_scope,**json.loads(result.stdout)["summary"])
    finally:
        for proc in procs:
            if proc.poll() is None: proc.terminate()
        for proc in procs:
            try: proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def write_metadata(out,args):
    try:commit=subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True).strip()
    except (OSError,subprocess.CalledProcessError):commit="unknown"
    data=dict(commit=commit,python=sys.version,platform=platform.platform(),cpu_count=os.cpu_count(),
              topology="single host / separate processes",parameters=vars(args))
    (out/"metadata.json").write_text(json.dumps(data,indent=2))


def chart(path, rows, xkey, ykey, groupkey, title, xlabel, ylabel):
    groups=sorted({row[groupkey] for row in rows})
    xs=sorted({row[xkey] for row in rows})
    series={}
    for group in groups:
        series[group]=[(x,statistics.mean(v)) for x in xs
                       if (v:=[r[ykey] for r in rows if r[groupkey]==group and r[xkey]==x and r[ykey] is not None])]
    ymax=max([y for points in series.values() for _,y in points]+[1])*1.12
    width,height=720,440
    left,right,top,bottom=85,670,65,340
    colors=["#166534","#2563eb","#b45309","#9333ea","#be123c"]
    def sx(x): return (left+right)/2 if len(xs)==1 else left+(x-xs[0])/(xs[-1]-xs[0])*(right-left)
    def sy(y): return bottom-y/ymax*(bottom-top)
    parts=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">',
           '<rect width="720" height="440" fill="white"/>',
           '<g font-family="Arial,sans-serif" fill="#17251c" font-size="13">',
           f'<text x="360" y="28" text-anchor="middle" font-size="19" font-weight="bold">{escape(title)}</text>',
           f'<text x="360" y="47" text-anchor="middle" font-size="11">Local process experiment · means of repeated trials</text>']
    for i in range(5):
        val=ymax*i/4
        y=sy(val)
        parts.extend([f'<path d="M{left} {y}H{right}" stroke="#dce4df"/>',
                      f'<text x="{left-8}" y="{y+4}" text-anchor="end">{val:.2f}</text>'])
    parts.append(f'<path d="M{left} {top}V{bottom}H{right}" fill="none" stroke="#17251c"/>')
    for x in xs: parts.append(f'<text x="{sx(x)}" y="{bottom+19}" text-anchor="middle">{x}</text>')
    parts.extend([f'<text x="377" y="{bottom+42}" text-anchor="middle">{escape(xlabel)}</text>',
                  f'<text transform="translate(19 205) rotate(-90)" text-anchor="middle">{escape(ylabel)}</text>'])
    for i,(group,points) in enumerate(series.items()):
        color=colors[i%len(colors)]
        parts.append(f'<polyline fill="none" stroke="{color}" stroke-width="2" points="'+" ".join(f"{sx(x)},{sy(y)}" for x,y in points)+'"/>')
        for x,y in points: parts.append(f'<circle cx="{sx(x)}" cy="{sy(y)}" r="4" fill="{color}"/>')
        lx=90+(i%4)*150
        ly=408+(i//4)*17
        parts.append(f'<circle cx="{lx}" cy="{ly-4}" r="4" fill="{color}"/><text x="{lx+10}" y="{ly}">{escape(groupkey)}={group}</text>')
    parts.append('</g></svg>')
    path.write_text("\n".join(parts))


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--workers",default="1,2,3")
    p.add_argument("--concurrency",default="5,10,20")
    p.add_argument("--repeats",type=int,default=3)
    p.add_argument("--tables",type=int,default=24)
    p.add_argument("--hands",type=int,default=5)
    p.add_argument("--out",default="experiments")
    p.add_argument("--warmup",type=int,default=1)
    p.add_argument("--seed",type=int,default=339)
    p.add_argument("--raw-samples",action="store_true")
    a=p.parse_args()
    workers=sorted(set(map(int,a.workers.split(","))))
    conc=sorted(set(map(int,a.concurrency.split(","))))
    if min(workers+conc+[a.repeats,a.tables,a.hands])<1 or a.warmup<0:p.error("positive parameters required")
    out=Path(a.out)
    out.mkdir(parents=True,exist_ok=True)
    write_metadata(out,a)
    rows=[]
    rng=random.Random(a.seed)
    configurations=[(w,c,replicas) for w in workers for c in conc for replicas in ([0,1] if w>1 else [0])]
    for n in range(a.repeats):
        order=configurations[:]
        rng.shuffle(order)
        for w,c,replicas in order:
            sample_path=out/f"samples-r{n}-w{w}-c{c}-b{replicas}.csv" if a.raw_samples else None
            row=dict(repeat=n,**trial(w,replicas,c,a.tables,a.hands,warmup=a.warmup,samples=sample_path))
            rows.append(row)
            print(row,flush=True)
            with (out/"trials.csv").open("w",newline="") as f:
                writer=csv.DictWriter(f,fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
    base=[r for r in rows if r["replica_target"]==0]
    chart(out/"throughput.svg",base,"workers","actions_per_second","concurrency",
          "Scale-out throughput","Worker processes","Actions / second")
    chart(out/"latency.svg",base,"concurrency","p95_ms","workers",
          "Tail action latency","Concurrent table clients","p95 milliseconds")
    largest=max(workers)
    subset=[r for r in rows if r["workers"]==largest]
    chart(out/"replication.svg",subset,"concurrency","p95_ms","replica_target",
          "Replication latency overhead","Concurrent table clients","p95 milliseconds")
    print("Saved",out)


if __name__=="__main__":main()
