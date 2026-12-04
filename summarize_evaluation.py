"""Summarize measured trial CSVs; no third-party dependencies."""
import argparse
import csv
import json
import statistics
from pathlib import Path
from xml.sax.saxutils import escape


def summarize(path,groups,metrics):
    with path.open() as f:rows=list(csv.DictReader(f))
    if not rows:raise ValueError("Empty trials")
    keys=sorted({tuple(r[k] for k in groups) for r in rows})
    result=[]
    for key in keys:
        trials=[r for r in rows if tuple(r[k] for k in groups)==key]
        if any(r.get("errors","0")!="0" for r in trials):raise ValueError("Failed benchmark trials")
        summary=dict(zip(groups,key),n=len(trials))
        for metric in metrics:
            vals=[float(r[metric]) for r in trials]
            summary[metric+"_mean"]=round(statistics.mean(vals),4)
            summary[metric+"_sd"]=round(statistics.stdev(vals),4) if len(vals)>1 else None
            summary[metric+"_min"]=round(min(vals),4)
            summary[metric+"_max"]=round(max(vals),4)
        result.append(summary)
    return result


def recovery_graph(path,rows):
    # Each dot is an actual trial, horizontal marks show median.
    ymax=max(float(r["client_recovery_ms"]) for r in rows)*1.15
    ymax=max(ymax,1)
    parts=['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 680 420">','<rect width="680" height="420" fill="white"/>',
           '<g font-family="Arial,sans-serif" fill="#17251c" font-size="14">',
           '<text x="340" y="32" text-anchor="middle" font-size="20" font-weight="bold">Worker failure recovery</text>',
           '<text x="340" y="53" text-anchor="middle" font-size="12">Single-host process-kill trials; dot = observed recovery, line = median</text>']
    def y(v):return 340-v/ymax*260
    for i in range(5):
        value=ymax*i/4;yy=y(value)
        parts.append(f'<path d="M85 {yy}H630" stroke="#dce4df"/><text x="75" y="{yy+5}" text-anchor="end">{value:.2f}</text>')
    parts.append('<path d="M85 80V340H630" stroke="#17251c" fill="none"/><text transform="translate(22 210) rotate(-90)" text-anchor="middle">Client recovery (ms)</text>')
    for idx,replicas in enumerate(("0","1")):
        vals=[float(r["client_recovery_ms"]) for r in rows if r["replicas"]==replicas]
        if not vals:raise ValueError("Missing recovery group")
        x=245+idx*240
        for j,v in enumerate(vals):
            xx=x+((j*17)%51-25)
            parts.append(f'<circle cx="{xx}" cy="{y(v)}" r="4" fill="#2563eb" fill-opacity=".65"/>')
        med=y(statistics.median(vals))
        parts.append(f'<path d="M{x-45} {med}H{x+45}" stroke="#17251c" stroke-width="3"/><text x="{x}" y="368" text-anchor="middle">{replicas} backup(s)</text>')
    parts.append('</g></svg>')
    path.write_text("\n".join(parts))


def main():
    p=argparse.ArgumentParser()
    p.add_argument("experiment",choices=["scale","replication","recovery"])
    p.add_argument("csv",type=Path)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    if a.experiment=="scale":
        rows=summarize(a.csv,["workers","concurrency","replica_target"],["actions_per_second","p95_ms"])
    elif a.experiment=="replication":
        rows=summarize(a.csv,["mode","concurrency"],["actions_per_second","p95_ms","bytes_per_action"])
    else:
        with a.csv.open() as f:raw=list(csv.DictReader(f))
        if not all(r["state_consistent"]=="True" and r["duplicate_safe"]=="True" and r["failovers"]=="1" for r in raw):
            raise ValueError("Recovery invariant failed")
        rows=summarize(a.csv,["replicas"],["client_recovery_ms"])
        recovery_graph(a.out/"recovery.svg",raw)
    (a.out/"summary.json").write_text(json.dumps(rows,indent=2))
    for row in rows:print("RESULT "+json.dumps(row),flush=True)


if __name__=="__main__":main()
