"""Versioned state-change records with checkpoint and digest validation.

Records contain changed state fields, not deterministic poker commands. The deck
and seat credentials are captured once when changed; replica replay is pure.
"""
import hashlib
import json
from copy import deepcopy


def digest(state):
    return hashlib.sha256(json.dumps(state,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def event(old,new):
    if old["id"]!=new["id"] or new["version"]!=old["version"]+1:
        raise ValueError("Nonconsecutive state change")
    return dict(base=old["version"],version=new["version"],before=digest(old),
                after=digest(new),changes={k:deepcopy(v) for k,v in new.items() if old.get(k)!=v})


def apply(old,record):
    if record["base"]!=old["version"] or record["version"]!=old["version"]+1 or record["before"]!=digest(old):
        raise ValueError("Replica gap or divergent base")
    new=deepcopy(old)
    new.update(deepcopy(record["changes"]))
    if new["id"]!=old["id"] or new["version"]!=record["version"] or digest(new)!=record["after"]:
        raise ValueError("Invalid state-change record")
    return new


class Replica:
    def __init__(self,state):
        self.checkpoint=deepcopy(state)
        self.current=deepcopy(state)
        self.records=[]

    def append(self,record):
        if record["version"]==self.current["version"] and record["after"]==digest(self.current):
            return
        new=apply(self.current,record)
        self.records.append(deepcopy(record))
        self.current=new

    def replay(self):
        result=deepcopy(self.checkpoint)
        for record in self.records: result=apply(result,record)
        return result
