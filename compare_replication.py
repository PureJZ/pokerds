"""Paired local trials of the original and improved lock/replication modes."""
import argparse
import csv
from pathlib import Path
from run_experiments import trial,chart


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--workers",type=int,default=2)
    p.add_argument("--concurrency",default="5,10,20")
    p.add_argument("--tables",type=int,default=24)
    p.add_argument("--hands",type=int,default=5)
    p.add_argument("--repeats",type=int,default=3)
    p.add_argument("--out",default="comparison")
    a=p.parse_args()
    conc=sorted(set(map(int,a.concurrency.split(","))))
    if a.workers<2 or min(conc+[a.tables,a.hands,a.repeats])<1:p.error("need at least two workers and positive workload")
    out=Path(a.out);out.mkdir(parents=True,exist_ok=True)
    rows=[]
    modes=[("snapshot","global"),("snapshot","table"),("delta","table")]
    for rep in range(a.repeats):
        for c in conc:
            for replication,locks in modes[rep%3:]+modes[:rep%3]:
                row=trial(a.workers,1,c,a.tables,a.hands,replication,locks)
                row.update(repeat=rep,mode=replication+"-"+locks,
                           bytes_per_action=row["replica_bytes"]/max(1,row["actions"]))
                rows.append(row)
                print(row,flush=True)
                with (out/"trials.csv").open("w",newline="") as f:
                    writer=csv.DictWriter(f,fieldnames=list(rows[0]))
                    writer.writeheader();writer.writerows(rows)
    chart(out/"throughput.svg",rows,"concurrency","actions_per_second","mode",
          "Table isolation and replication","Concurrent table clients","Actions / second")
    chart(out/"latency.svg",rows,"concurrency","p95_ms","mode",
          "Tail latency by mode","Concurrent table clients","p95 milliseconds")
    chart(out/"bytes.svg",rows,"concurrency","bytes_per_action","mode",
          "Replication traffic","Concurrent table clients","Backup payload bytes / action")


if __name__=="__main__":main()
