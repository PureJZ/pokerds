"""Destructive test of a fresh disposable Compose cluster.

Requires docker compose and an isolated project with no important games.
Starts and stops service containers; does not delete volumes itself.
"""
import argparse
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor


def request(base,path,data=None):
    req=urllib.request.Request(base+path,data=None if data is None else json.dumps(data).encode(),
                               headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=25) as res:
        return json.load(res)


def retry(fn,seconds=75):
    deadline=time.monotonic()+seconds
    while True:
        try:return fn()
        except (OSError,ValueError,AssertionError):
            if time.monotonic()>=deadline:raise
            time.sleep(.5)


def compose(*args):
    subprocess.run(["docker","compose",*args],check=True,timeout=90)


def require_unavailable(base,path,payload=None):
    try:request(base,path,payload)
    except urllib.error.HTTPError as e:
        if e.code in (502,503,504):return
        raise
    raise AssertionError("Write/read unexpectedly succeeded without quorum")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--url",default="http://127.0.0.1:8080")
    parser.add_argument("--disposable-cluster",action="store_true",required=True)
    a=parser.parse_args()
    base=a.url.rstrip("/")
    suffix=uuid.uuid4().hex
    def cmd(kind,**kw):return dict(request_id=kind+"-"+suffix,**kw)
    def post(path,data):return retry(lambda:request(base,path,data))
    retry(lambda:request(base,"/api/metrics"))
    room=post("/api/tables",cmd("create",name="quorum integration",variant="holdem"))
    assert post("/api/tables",cmd("create",name="quorum integration",variant="holdem"))["id"]==room["id"]
    path="/api/tables/"+room["id"]
    join=cmd("join-a",name="Alice")
    alice=post(path+"/join",join)["token"]
    assert post(path+"/join",join)["token"]==alice
    bob=post(path+"/join",cmd("join-b",name="Bob"))["token"]
    tokens=[alice,bob]
    state=post(path+"/start",cmd("start",token=alice))
    print("Created room and started hand",flush=True)
    try:
        compose("stop","gateway1")
        after=retry(lambda:request(base,path))
        assert after["version"]==state["version"]
        print("Gateway failure: shared room remains accessible",flush=True)
        compose("stop","etcd1")
        # One of three coordination nodes is down. Two should still commit.
        actor=state["turn"]
        action=cmd("action",token=tokens[actor],action="call",hand=state["hand"],turn_serial=state["turn_serial"])
        after=post(path+"/action",action)
        assert after["pot"]==20 and after["version"]==state["version"]+1
        duplicate=post(path+"/action",action)
        assert duplicate["version"]==after["version"] and duplicate["pot"]==20
        print("One etcd member lost: writes and deduplication continue",flush=True)
        compose("stop","etcd2")
        next_actor=after["turn"]
        pending=cmd("no-majority",token=tokens[next_actor],action="check",
                    hand=after["hand"],turn_serial=after["turn_serial"])
        require_unavailable(base,path+"/action",pending)
        require_unavailable(base,path)
        print("Majority lost: reads and writes fail closed",flush=True)
        compose("start","etcd2")
        recovered=retry(lambda:request(base,path))
        assert recovered["version"]==after["version"]
        final=post(path+"/action",pending)
        assert final["version"]==after["version"]+1
        assert sum(p["chips"] for p in final["players"])+final["pot"]==2000
        print("Quorum restored: committed state recovered; new action accepted",flush=True)
    finally:
        compose("start","etcd1","etcd2","gateway1")


if __name__=="__main__":main()
