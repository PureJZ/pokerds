"""Alternative stateless gateway using etcd as the replicated commit authority.

Workers compute speculative transitions from supplied snapshots. No worker can
commit independently. An etcd revision CAS selects exactly one transition.
"""
import argparse
import hashlib
import hmac
from copy import deepcopy
import json
import os
import re
import time
import threading
import urllib.parse
from http.server import ThreadingHTTPServer
from secrets import token_hex
from server import Gateway,Handler,APIError,TABLE_PATH
from poker import Table
from etcd_store import EtcdStore,StoreUnavailable


class QuorumGateway(Gateway):
    def __init__(self,workers,store,public_url=None,shared_secret=None,admin_token=None):
        super().__init__(workers,replicas=0,public_url=public_url,shared_secret=shared_secret,admin_token=admin_token)
        if not self.workers: raise ValueError("At least one worker required")
        self.store=store

    def record_view(self,record,token=None):
        result=Table.restore(record["snapshot"]).view(token)
        return self.decorate_record(result,record)

    def decorate_record(self,result,record):
        target=result.get("state",result)
        target.update(worker=record["worker"],replica_count=0,replication_target=0,
                      consensus="etcd")
        return result

    def compute(self,ident,action,payload,record=None):
        preferred=record["worker"] if record else 0
        # Rotate new table placement; existing tables prefer last successful executor.
        if not record:preferred=int(ident.split("-")[0])
        for i in sorted(range(len(self.workers)),key=lambda n:(n!=preferred,n)):
            try:
                code,body=self.rpc(i,"POST","/internal/compute/"+ident,data={
                    "snapshot":record["snapshot"] if record else None,
                    "action":action,"payload":payload})
                if code>=500:continue
                if code>=300:return code,body,None
                return code,body["result"],{"snapshot":body["snapshot"],"worker":i}
            except APIError:pass
        raise APIError(503,"No compute worker reachable")

    def fingerprint(self,action,payload):
        return hashlib.sha256(json.dumps([action,payload],sort_keys=True,separators=(",",":")).encode()).hexdigest()

    def receipt(self,record,action,payload):
        rid=payload.get("request_id")
        if rid is None:return None
        if not isinstance(rid,str) or not 1<=len(rid)<=100:
            raise APIError(400,"Invalid request ID")
        if not record:return None
        saved=next((x for x in record.get("receipts",[]) if x["id"]==rid),None)
        if saved is None:return None
        if saved["fingerprint"]!=self.fingerprint(action,payload):
            raise APIError(409,"Request ID already used for a different command")
        if action=="create":
            result=Table.restore(record["snapshot"]).summary()
        elif action=="join":
            result={"token":saved["token"],"state":Table.restore(record["snapshot"]).view(saved["token"])}
        else:
            result=Table.restore(record["snapshot"]).view(payload.get("token"))
        self.count("deduplicated")
        return saved["code"],self.decorate_record(result,record)

    def apply(self,ident,action,payload,record,revision):
        existing=self.receipt(record,action,payload)
        if existing:return existing
        code,result,new=self.compute(ident,action,payload,record)
        if code>=300:return code,result
        if record and new["snapshot"]==record["snapshot"]:
            return code,self.decorate_record(result,record)
        # Receipts and game state commit in the same CAS. Never return a token
        # from a speculative join that lost the race.
        receipts=deepcopy(record.get("receipts",[])) if record else []
        if payload.get("request_id") is not None:
            saved=dict(id=payload["request_id"],fingerprint=self.fingerprint(action,payload),code=code)
            if action=="join":saved["token"]=result["token"]
            receipts.append(saved)
        new["receipts"]=receipts[-128:]
        new["commit_id"]=token_hex(16)
        uncertain=False
        try:committed=self.store.cas(ident,revision,new)
        except StoreUnavailable:
            committed=False
            uncertain=True
        if not committed:
            latest,_=self.store.get(ident)
            if latest and latest.get("commit_id")==new["commit_id"]:
                committed=True
            else:
                existing=self.receipt(latest,action,payload)
                if existing:return existing
                if uncertain:raise APIError(503,"Commit outcome uncertain; retry with the same request ID")
                self.count("cas_conflicts")
                raise APIError(409,"Concurrent update; refresh and retry")
        self.count("commits")
        return code,self.decorate_record(result,new)

    def expire(self,ident,record,revision):
        deadline=record["snapshot"].get("turn_deadline")
        if deadline is None or deadline>time.time():return record,revision
        try:
            code,_=self.apply(ident,"timeout",{"serial":record["snapshot"]["turn_serial"]},record,revision)
            if code==200:
                actor=record["snapshot"]["turn"]
                self.count("bot_tick_responses" if actor is not None and record["snapshot"]["players"][actor].get("bot") else "timeout_tick_responses")
        except APIError as e:
            if e.status!=409:raise
        return self.store.get(ident)

    def dispatch(self,method,path,query,data):
        try:return self.quorum_dispatch(method,path,query,data)
        except StoreUnavailable as e:raise APIError(503,str(e)) from e

    def quorum_dispatch(self,method,path,query,data):
        if method=="GET" and path=="/api/config":return 200,{"public_url":self.public_url,"mode":"quorum"}
        if method=="POST" and path=="/api/admin/status":
            supplied=data.get("admin_token")
            if not self.admin_token or not isinstance(supplied,str) or not hmac.compare_digest(supplied,self.admin_token):
                raise APIError(403,"Admin access denied")
            records=[r for r,_ in self.store.list()]
            workers=self.health()
            for w in workers:
                if w["online"]:w["tables"]=sum(r["worker"]==w["id"] for r in records)
            tables=[self.decorate_record(Table.restore(r["snapshot"]).summary(),r) for r in records]
            with self.metrics_lock:metrics=dict(self.metrics)
            return 200,dict(workers=workers,tables=tables,events=[],metrics=metrics,
                            policy="quorum",replication="etcd",read_only=True,
                            metrics_scope="Responding gateway only")
        if method=="POST" and path.startswith("/api/admin/"):
            raise APIError(405,"Administrative mutations are disabled in quorum mode")
        if method=="GET" and path=="/api/events":return 200,{"events":[]}
        if method=="GET" and path in ("/api/workers","/api/metrics","/api/tables"):
            records=[r for r,_ in self.store.list()]
            if path=="/api/tables":
                tables=[self.decorate_record(Table.restore(r["snapshot"]).summary(),r) for r in records
                        if not r["snapshot"].get("unlisted",False)]
                return 200,{"tables":tables}
            if path=="/api/metrics":
                with self.metrics_lock:metrics=dict(self.metrics)
                return 200,dict(metrics=metrics,tables=len(records),replicas=0,policy="quorum",replication="etcd")
            workers=self.health()
            for w in workers:
                if w["online"]:w["tables"]=sum(r["worker"]==w["id"] for r in records)
            return 200,{"workers":workers,"policy":"quorum"}
        if method=="POST" and path=="/api/tables":
            if "_tournament_seed" in data:raise APIError(403,"Unsupported seed")
            rid=data.get("request_id")
            if rid is not None:
                if not isinstance(rid,str) or not 1<=len(rid)<=100:raise APIError(400,"Invalid request ID")
                key=hashlib.sha256(("create:"+rid).encode()).hexdigest()
                i=int(key[:4],16)%len(self.workers)
                ident=f"{i}-{key[4:20]}"
                record,revision=self.store.get(ident)
                if record:
                    result=self.receipt(record,"create",data)
                    if result:return result
                    raise APIError(409,"Room creation request already used or expired")
            else:
                i=int(token_hex(2),16)%len(self.workers)
                ident=f"{i}-{token_hex(8)}"
                record,revision=None,0
            return self.apply(ident,"create",data,record,revision)
        match=TABLE_PATH.fullmatch(path)
        if not match:raise APIError(404,"Unsupported quorum-mode route")
        ident,action=match.groups()
        record,revision=self.store.get(ident)
        if record is None:raise APIError(404,"Table not found")
        if method=="POST" and action:
            existing=self.receipt(record,action,data)
            if existing:return existing
        record,revision=self.expire(ident,record,revision)
        if method=="GET" and action is None:return 200,self.record_view(record,query.get("token",[None])[0])
        if method=="POST" and action:return self.apply(ident,action,data,record,revision)
        raise APIError(405,"Method not allowed")

    def maintain(self):
        while not self.stop_event.wait(.5):
            try:
                for record,revision in self.store.list():
                    self.expire(record["snapshot"]["id"],record,revision)
            except (StoreUnavailable,APIError):pass


class QuorumHandler(Handler):
    def stream(self,ident,query):
        app=self.server.app
        try:record,revision=app.store.get(ident)
        except StoreUnavailable:self.send_error(503);return
        if record is None:self.send_error(404);return
        self.send_response(200)
        self.send_header("Content-Type","text/event-stream")
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        last=None
        deadline=time.monotonic()+60
        try:
            while time.monotonic()<deadline:
                record,revision=app.store.get(ident)
                if record is None:return
                if revision!=last:
                    state=app.record_view(record,query.get("token",[None])[0])
                    msg="data: "+json.dumps(state)+"\n\n"
                    last=revision
                else:msg=": heartbeat\n\n"
                self.wfile.write(msg.encode());self.wfile.flush()
                time.sleep(.5)
        except (OSError,StoreUnavailable):pass


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--port",type=int,default=8080)
    p.add_argument("--host",default="127.0.0.1")
    p.add_argument("--workers",required=True)
    p.add_argument("--etcd",required=True,help="Comma-separated HTTP etcd v3 endpoints")
    p.add_argument("--prefix",default="/pokerds/v1/")
    p.add_argument("--public-url",default=os.environ.get("POKERDS_PUBLIC_URL"))
    a=p.parse_args()
    app=QuorumGateway(a.workers.split(","),EtcdStore(a.etcd.split(","),a.prefix),
                       a.public_url,os.environ.get("POKERDS_WORKER_KEY"),os.environ.get("POKERDS_ADMIN_TOKEN"))
    app.maintenance_thread=threading.Thread(target=app.maintain,daemon=True)
    app.maintenance_thread.start()
    server=ThreadingHTTPServer((a.host,a.port),QuorumHandler);server.app=app
    print(f"quorum gateway on {a.host}:{a.port}",flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close();app.close()


if __name__=="__main__":main()
