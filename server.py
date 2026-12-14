import argparse
import hmac
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_hex
from urllib.parse import urlsplit, parse_qs, urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from poker import Table

ROOM = r"[0-9]+-[0-9a-f]{16}"
TABLE = re.compile(r"/api/tables/("+ROOM+r")(?:/(join|start|action|control))?")
INTERNAL = re.compile(r"/internal/("+ROOM+r")/(create|restore|view|join|start|action|control|tick)")


class APIError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Unreachable(Exception):
    pass


def public_origin(value):
    if not value:
        return None
    u = urlsplit(value)
    if (u.scheme not in ("http", "https") or not u.hostname or u.username is not None
            or u.password is not None or u.path not in ("", "/") or u.query or u.fragment
            or any(c.isspace() for c in u.netloc)):
        raise ValueError("Public URL must be an HTTP(S) origin")
    _ = u.port
    return u.scheme+"://"+u.netloc


class Worker:
    """One worker holds many tables; one lock protects its in-memory state."""
    def __init__(self, shared_secret=None):
        self.tables = {}
        self.lock = threading.Lock()
        self.shared_secret = shared_secret          

    #runs under one lock and the worker handles one request at a time 
    """
    creates - builds a new table and add bots 
    restore - rebuilds a table from a snapshot 
    view - returns the state seen by that token 
    join, start, action, control, tick - functions of the game 
    """
    def dispatch(self, method, path, query, data):
        with self.lock:
            if method == "GET" and path == "/health":
                return 200, {"tables": len(self.tables)}
            match = INTERNAL.fullmatch(path)
            if method != "POST" or not match:
                raise APIError(404, "Unknown worker route")
            ident, action = match.groups()
            payload = data.get("payload", {})
            token = payload.get("token")
            if action == "create":
                name = payload.get("name")
                if not isinstance(name, str) or not name.strip() or len(name)>64:
                    raise APIError(400, "Invalid room name")
                if ident in self.tables:
                    raise APIError(409, "Table already exists")
                table = Table(ident, name.strip(), payload.get("variant"),
                              payload.get("rules"), payload.get("password"),
                              payload.get("unlisted", False))
                table.populate_bots()
                result = table.summary()
            elif action == "restore":
                table = Table.restore(payload["snapshot"])
                if table.id != ident:
                    raise APIError(400, "Snapshot ID mismatch")
                result = table.summary()
            else:
                if ident not in self.tables:
                    # The worker may have restarted and lost its memory.
                    raise APIError(503, "Worker lost table")
                table = self.tables[ident]
                if action == "view":
                    return 200, table.view(token)
                # Work on a copy so a rejected mutation cannot change live state.
                table = Table.restore(table.snapshot())
                if action == "join":
                    name = payload.get("name")
                    if not isinstance(name,str) or not name.strip() or len(name)>32:
                        raise APIError(400, "Invalid player name")
                    token = table.join(name.strip(), payload.get("password"))
                elif action == "start":
                    table.start(token)
                elif action == "action":
                    table.act(token, payload.get("action"), payload.get("amount"),
                              payload.get("request_id"), payload.get("hand"),
                              turn_serial=payload.get("turn_serial"))
                elif action == "control":
                    table.player_control(token, payload.get("command"), payload.get("message"))
                elif action == "tick":
                    table.expire(payload.get("serial"))
                result = table.view(token)
                if action == "join":
                    result = {"token": token, "state": result}
            self.tables[ident] = table
            reply = dict(result=result, summary=table.summary(), version=table.version,
                         deadline=table.turn_deadline, serial=table.turn_serial)
            if data.get("mirror"):
                reply["snapshot"] = table.snapshot()
            return (201 if action in ("create","join") else 200), reply


class Entry:
    def __init__(self, owner, reply):
        self.owner = owner
        self.lock = threading.RLock()
        self.lost = False
        self.needs_restore = False
        self.update(reply)

    def update(self, reply):
        self.summary = reply["summary"]
        self.version = reply["version"]
        self.deadline = reply["deadline"]
        self.serial = reply["serial"]
        self.snapshot = reply.get("snapshot")


class Gateway:
    """Directory plus optional full-state mirror; a single commit coordinator."""
    def __init__(self, workers, replicas=1, public_url=None, shared_secret=None):
        if not workers or replicas not in (0,1):
            raise ValueError("Need workers and either 0 or 1 gateway copy")
        self.workers = workers
        self.replicas = replicas
        self.public_url = public_origin(public_url)
        self.shared_secret = shared_secret
        self.entries = {}
        self.lock = threading.Lock()
        self.next_worker = 0
        self.metrics = {"commits":0,"failovers":0,"replica_writes":0,"replica_bytes":0}
        self.stop = threading.Event()

    def count(self, name, amount=1):
        with self.lock:
            self.metrics[name] = self.metrics.get(name,0)+amount

    def rpc(self, worker, path, data=None):
        headers = {"Content-Type":"application/json"}
        if self.shared_secret:
            headers["X-PokerDS-Worker-Key"] = self.shared_secret
        req = Request(self.workers[worker]+path,
                      data=None if data is None else json.dumps(data).encode(),headers=headers)
        try:
            with urlopen(req,timeout=2) as res:
                return res.status,json.load(res)
        except HTTPError as e:
            if e.code>=500:
                raise Unreachable() from e
            try: message=json.load(e).get("error","Request rejected")
            except (ValueError,AttributeError): message="Request rejected"
            raise APIError(e.code,message) from e
        except (OSError,ValueError) as e:
            raise Unreachable() from e

    def execute(self, owner, ident, action, payload):
        return self.rpc(owner,"/internal/"+ident+"/"+action,
                        {"payload":payload,"mirror":bool(self.replicas)})

    def decorate(self, result, entry):
        result = dict(result)
        target = result.get("state",result)
        target.update(worker=entry.owner,replica_count=int(entry.snapshot is not None),
                      replication_target=self.replicas)
        return result

    def record(self, entry, reply):
        entry.update(reply)
        self.count("commits")
        if entry.snapshot is not None:
            self.count("replica_writes")
            self.count("replica_bytes",len(json.dumps(entry.snapshot).encode()))

    def health(self):
        rows=[]
        with self.lock:
            entries=list(self.entries.values())
        for i in range(len(self.workers)):
            try:
                self.rpc(i,"/health")
                online=True
            except (Unreachable,APIError):
                online=False
            rows.append(dict(id=i,online=online,tables=sum(e.owner==i and not e.lost for e in entries),replicas=0))
        return rows

    def create(self, data):
        # The small directory lock is not held during network I/O.
        with self.lock:
            start=self.next_worker
            self.next_worker=(start+1)%len(self.workers)
        for offset in range(len(self.workers)):
            owner=(start+offset)%len(self.workers)
            ident=f"{owner}-{token_hex(8)}"
            try:
                code,reply=self.execute(owner,ident,"create",data)
            except Unreachable:
                continue
            entry=Entry(owner,reply)
            self.record(entry,reply)
            with self.lock:
                self.entries[ident]=entry
            return code,self.decorate(reply["result"],entry)
        raise APIError(503,"No worker available")

    def recover(self, ident, entry):
        # If no mirror exists, we cannot know the last committed state.
        if entry.snapshot is None:
            entry.lost=True
            raise APIError(503,"Table unavailable; no recovery copy")
        # Restore the last state acknowledged by the gateway, not an uncertain
        # update left on a failed worker. The old worker is no longer routed to.
        for owner in range(len(self.workers)):
            if owner==entry.owner:
                continue
            try:
                self.execute(owner,ident,"restore",{"snapshot":entry.snapshot})
            except Unreachable:
                continue
            entry.owner=owner
            entry.needs_restore=False
            self.count("failovers")
            return
        raise APIError(503,"No replacement worker available")

    def route(self, ident, entry, action, payload):
        with entry.lock:
            if entry.lost:
                raise APIError(503,"Table unavailable; no recovery copy")
            if entry.needs_restore:
                self.recover(ident,entry)
            try:
                code,reply=self.execute(entry.owner,ident,action,payload)
            except Unreachable:
                entry.needs_restore=True
                self.recover(ident,entry)
                try:
                    code,reply=self.execute(entry.owner,ident,action,payload)
                except Unreachable as e:
                    entry.needs_restore=True
                    raise APIError(503,"Replacement worker unavailable") from e
            if action=="view":
                return code,self.decorate(reply,entry)
            if reply["version"]!=entry.version:
                self.record(entry,reply)
            return code,self.decorate(reply["result"],entry)

    #dispatch for gateway - the public router - decides where the request goes
    def dispatch(self, method, path, query, data):
        if method=="GET" and path=="/api/config":
            return 200,{"public_url":self.public_url,"retry_receipts":False}
        if method=="GET" and path=="/api/workers":
            return 200,{"workers":self.health(),"policy":"round-robin"}
        with self.lock:
            entries=list(self.entries.values())
            metrics=dict(self.metrics)
        if method=="GET" and path=="/api/metrics":
            return 200,dict(metrics=metrics,tables=len(entries),replicas=self.replicas,
                            policy="round-robin",replication="snapshot" if self.replicas else "none")
        if method=="GET" and path=="/api/tables":
            return 200,{"tables":[self.decorate(e.summary,e) for e in entries
                                 if not e.summary["unlisted"] and not e.lost]}
        if method=="POST" and path=="/api/tables":
            return self.create(data)
        match=TABLE.fullmatch(path)
        if not match:
            raise APIError(404,"Unknown gateway route")
        ident,action=match.groups()
        with self.lock:
            entry=self.entries.get(ident)
        if not entry:
            raise APIError(404,"Table not found")
        if method=="GET" and action is None:
            return self.route(ident,entry,"view",{"token":query.get("token",[None])[0]})
        if method=="POST" and action:
            return self.route(ident,entry,action,data)
        raise APIError(405,"Method not allowed")

    def maintenance(self):
        # One periodic loop handles bots and human deadlines, not the browser.
        while not self.stop.wait(.25):
            with self.lock:
                entries=list(self.entries.items())
            for ident,entry in entries:
                if not entry.lock.acquire(blocking=False):
                    continue
                try:
                    if not entry.lost and entry.deadline is not None and entry.deadline<=time.time():
                        self.route(ident,entry,"tick",{"serial":entry.serial})
                except APIError:
                    pass
                finally:
                    entry.lock.release()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_):
        pass  # Seat tokens appear in private view URLs.

    def do_GET(self):self.handle_request("GET")
    def do_POST(self):self.handle_request("POST")

    def handle_request(self,method):
        app=self.server.app
        parsed=urlsplit(self.path)
        if isinstance(app,Worker) and app.shared_secret:
            if not hmac.compare_digest(self.headers.get("X-PokerDS-Worker-Key",""),app.shared_secret):
                self.send_error(403)
                return
        if method=="GET" and isinstance(app,Gateway) and (parsed.path=="/" or re.fullmatch("/table/"+ROOM+"/?",parsed.path)):
            body=Path(__file__).with_name("index.html").read_bytes()
            return self.respond(200,body,"text/html; charset=utf-8")
        try:
            data={}
            if method=="POST":
                size=int(self.headers.get("Content-Length","0"))
                if not 0<size<=2_000_000:
                    raise ValueError("Invalid body size")
                data=json.loads(self.rfile.read(size))
                if not isinstance(data,dict):
                    raise ValueError("Expected JSON object")
            code,result=app.dispatch(method,parsed.path,parse_qs(parsed.query),data)
        except APIError as e:
            code,result=e.status,{"error":str(e)}
        except (ValueError,TypeError,KeyError) as e:
            code,result=400,{"error":str(e)}
        self.respond(code,json.dumps(result).encode(),"application/json")

    def respond(self,code,body,kind):
        self.send_response(code)
        self.send_header("Content-Type",kind)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("Referrer-Policy","no-referrer")
        self.end_headers()
        try:self.wfile.write(body)
        except OSError:pass


def main():
    p=argparse.ArgumentParser()
    p.add_argument("role",choices=["gateway","worker"])
    p.add_argument("--host",default="127.0.0.1")
    p.add_argument("--port",type=int)
    p.add_argument("--workers",default="http://127.0.0.1:9001")
    p.add_argument("--replicas",type=int,choices=[0,1],default=1,help="Keep one full recovery copy at gateway")
    p.add_argument("--public-url",default=os.environ.get("POKERDS_PUBLIC_URL"))
    a=p.parse_args()
    secret=os.environ.get("POKERDS_WORKER_KEY")
    app=Worker(secret) if a.role=="worker" else Gateway(a.workers.split(","),a.replicas,a.public_url,secret)
    server=ThreadingHTTPServer((a.host,a.port or (9001 if a.role=="worker" else 8080)),Handler)
    server.app=app
    if isinstance(app,Gateway):
        threading.Thread(target=app.maintenance,daemon=True).start()
    print(a.role,"listening on",server.server_address,flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        if isinstance(app,Gateway):app.stop.set()
        server.server_close()


if __name__=="__main__":main()
