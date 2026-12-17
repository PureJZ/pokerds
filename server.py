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


#APi exceptions that carries HTTP status code and messages with extra other messages 
class APIError(Exception):
    def __init__(self, status, message, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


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


#one worker can hold many table - each worker can lock to protect concurrent writes 
class Worker:
    #elements of a worker 
    def __init__(self, shared_secret=None):
        self.tables = {}
        self.lock = threading.Lock()
        self.shared_secret = shared_secret
        self.epoch = 0      # highest gateway epoch seen; older gateways are fenced off

    #runs under one lock and the worker handles one request at a time 
    """
    creates - builds a new table and add bots 
    restore - rebuilds a table from a snapshot 
    view - returns the state seen by that token 
    join, start, action, control, tick - functions of the game 
    """

    #dispatch from the worker handles request the gateway throughs through the rpc and execute 
    
    def dispatch(self, method, path, query, data):
        #runs under self.lock 
        with self.lock:
            #gets health of the tables 
            if method == "GET" and path == "/health":
                return 200, {"tables": len(self.tables)}
            match = INTERNAL.fullmatch(path)

            #anything that's not a post just gives a 404 
            if method != "POST" or not match:
                raise APIError(404, "Unknown worker route")
            ident, action = match.groups()
            epoch = data.get("epoch", 0)

            if epoch < self.epoch:
                raise APIError(409, "Stale gateway epoch", stale=True)
            self.epoch = epoch
            payload = data.get("payload", {})
            token = payload.get("token")
            #creates a room! 

            #action is essentially reads into the browser post with a JOSn body, which goes throuhg the gateway, and then it parses what the client wants and does what it wants 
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

            #rebuilds teh table from the snapshot 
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


#each entry is the gateway's record of one table 
class Entry:
    def __init__(self, owner, reply):
        self.owner = owner
        self.lock = threading.RLock()
        self.lost = False
        self.needs_restore = False
        self.reconcile = False     
        self.rev = 0                # bumped on every replicated change
        self.stamp = (0, 0)      
        self.update(reply)

    #copied from the last commited reply 
    def update(self, reply):
        self.summary = reply["summary"]
        self.version = reply["version"]
        self.deadline = reply["deadline"]
        self.serial = reply["serial"]
        self.snapshot = reply.get("snapshot")


class Gateway:
    def __init__(self, workers, replicas=1, public_url=None, shared_secret=None,
                 peer=None, peer_public=None, standby=False, fail_after=3, monitor_every=.5):

        #if there are no workers, it will raise an error! 
        if not workers or replicas not in (0,1):
            raise ValueError("Need workers and either 0 or 1 gateway copy")
        if standby and not peer:
            raise ValueError("A standby gateway needs --peer")
        self.workers = workers                      #worker urls, a worker's id is its index here
        self.replicas = replicas                    #1 keeps a recovery copy of each table at the gateway
        self.public_url = public_origin(public_url) #this gateway's browser-facing origin, used for cors
        self.shared_secret = shared_secret          #key sent to workers and the peer
        self.entries = {}                           #the gateway's record of each table, by id
        self.lock = threading.Lock()                #mutex!
        self.next_worker = 0                        #round-robin pointer for placing new tables
        self.metrics = {"commits":0,"failovers":0,"replica_writes":0,"replica_bytes":0}
        self.stop = threading.Event()               #set on shutdown to end the background loops

        #the backup gateway - only the active gateway serve clients 
        self.peer = peer.rstrip("/") if peer else None  #the other gateway, server-to-server url
        self.peer_public = public_origin(peer_public or peer)   #the other gateway as the browser sees it, for failover
        self.active = not standby
        #the standby starts lower so the primary wins, and each promotion raises it so workers can reject a stale gateway
        self.epoch = 0 if standby else 1
        self.synced = not standby    # standby: has received the primary's state
        self.peer_ok = False         # peer holds everything we have committed
        self.misses = 0                         #missed heartbeats in a row
        self.fail_after = fail_after            #the standby promotes after this many misses
        self.monitor_every = monitor_every      #seconds between heartbeats
        self.metrics.update(promotions=0,standby_writes=0,standby_bytes=0)


    #locks and increments a metric! 
    def count(self, name, amount=1):
        with self.lock:
            self.metrics[name] = self.metrics.get(name,0)+amount

    #
    def rpc(self, worker, path, data=None):
        headers = {"Content-Type":"application/json"}
        if self.shared_secret:
            headers["X-PokerDS-Worker-Key"] = self.shared_secret
        return self.call(self.workers[worker]+path,data,headers,2)

    #creates an HTTP request 
    def call(self, url, data, headers, timeout):
        req = Request(url,data=None if data is None else json.dumps(data).encode(),headers=headers)
        try:
            with urlopen(req,timeout=timeout) as res:
                return res.status,json.load(res)        #gives a JSON payload 
        except HTTPError as e:
            if e.code>=500:
                raise Unreachable() from e
            try: body=json.load(e)
            except (ValueError,AttributeError): body={}
            if e.code==409 and body.get("stale"):
                # A newer gateway exists: stop serving and let it own the cluster.
                self.step_down()
                raise APIError(503,"Gateway superseded; use the active gateway",standby=True) from e
            raise APIError(e.code,body.get("error","Request rejected")) from e
        except (OSError,ValueError) as e:
            raise Unreachable() from e

    def execute(self, owner, ident, action, payload):
        return self.rpc(owner,"/internal/"+ident+"/"+action,
                        {"payload":payload,"mirror":bool(self.replicas),"epoch":self.epoch})

    # gateway pair 
    def peer_call(self, path, data=None):
        headers = {"Content-Type":"application/json"}
        if self.shared_secret:
            headers["X-PokerDS-Worker-Key"] = self.shared_secret
        return self.call(self.peer+path,data,headers,1)[1]

    def step_down(self):
        with self.lock:
            if self.active:
                self.active = False
                self.peer_ok = False
                self.misses = 0

    def promote(self):
        with self.lock:
            if self.active:
                return
            self.epoch += 1
            self.active = True
            self.peer_ok = False
            self.misses = 0
            self.metrics["promotions"] += 1
            for e in self.entries.values():
                e.reconcile = True

    def entry_state(self, e):
        return dict(owner=e.owner,summary=e.summary,version=e.version,deadline=e.deadline,
                    serial=e.serial,snapshot=e.snapshot,lost=e.lost,stamp=list(e.stamp))

    def push(self, entries):
        body = dict(epoch=self.epoch,next_worker=self.next_worker,entries=entries)
        try:
            self.peer_call("/internal/replicate",body)
        except (Unreachable,APIError):
            self.peer_ok = False
            return False
        self.count("standby_writes")
        self.count("standby_bytes",len(json.dumps(body).encode()))
        return True

    def replicate(self, ident, entry):
        """Called with entry.lock held, before the browser is answered."""
        if not self.peer or not self.active:
            return
        entry.rev += 1
        entry.stamp = (self.epoch,entry.rev)
        if self.peer_ok:
            self.push({ident:self.entry_state(entry)})
        # If the peer is down the sync loop sends everything once it is back.

    def full_sync(self):
        self.peer_ok = True      # incremental pushes may flow while we collect
        with self.lock:
            entries = list(self.entries.items())
        batch = {}
        for ident,entry in entries:
            with entry.lock:
                batch[ident] = self.entry_state(entry)
        self.push(batch)

    #standby takes the tables pushed by the active gateway
    def accept(self, data):
        epoch = data["epoch"]
        with self.lock:
            #reject an old gateway or a second active
            if epoch<self.epoch or (self.active and epoch==self.epoch):
                raise APIError(409,"Stale gateway epoch",stale=True)
            #higher epoch wins, so step down
            if self.active:
                self.active = False
            self.epoch = epoch
            self.next_worker = data.get("next_worker",0)
            for ident,s in data["entries"].items():
                stamp = tuple(s["stamp"])
                old = self.entries.get(ident)
                #skip pushes older than what we have
                if old and stamp<old.stamp:
                    continue
                reply = dict(summary=s["summary"],version=s["version"],deadline=s["deadline"],
                             serial=s["serial"],snapshot=s["snapshot"])
                entry = old or Entry(s["owner"],reply)
                entry.update(reply)
                entry.owner,entry.lost,entry.stamp = s["owner"],s["lost"],stamp
                entry.rev = stamp[1]
                entry.needs_restore = False
                self.entries[ident] = entry
            #we have the active's state, so we can promote safely
            self.synced = True
            self.misses = 0
        return {"ok":True}

    #Standby: promote once the active gateway has been silent too long
    def watch_peer(self):
        try:
            self.peer_call("/internal/gateway-status")
            self.misses = 0
        except (Unreachable,APIError):
            self.misses += 1
            if self.synced and self.misses>=self.fail_after:
                self.promote()

    #a heartbeat loop - monitor_every runs every 0.5 seconds 
    def peer_loop(self):
        while not self.stop.wait(self.monitor_every):
            if not self.peer:
                return
            if self.active:
                if not self.peer_ok:
                    self.full_sync()
            else:
                self.watch_peer()

    #add gateway level metadata such as worker and replication target 
    def decorate(self, result, entry):
        result = dict(result)
        target = result.get("state",result)
        target.update(worker=entry.owner,replica_count=int(entry.snapshot is not None),
                      replication_target=self.replicas,gateway_epoch=self.epoch,
                      standby_synced=self.peer_ok)
        return result

    #worker's committed reply to the gateway's entry 
    def record(self, entry, reply):
        entry.update(reply)
        self.count("commits")
        if entry.snapshot is not None:
            self.count("replica_writes")
            self.count("replica_bytes",len(json.dumps(entry.snapshot).encode()))

    #copise the entry list under the lock and then gets teh healht of each worker from them retunring id, online, and table 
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

    #creats a new table 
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
            with entry.lock:
                self.replicate(ident,entry)
            return code,self.decorate(reply["result"],entry)
        raise APIError(503,"No worker available")

    #moves a table off teh dead worker 
    def recover(self, ident, entry):
        # if no mirror exists, we cannot know the last committed state.
        if entry.snapshot is None:
            entry.lost=True
            self.replicate(ident,entry)
            raise APIError(503,"Table unavailable; no recovery copy")
        # restore the last state acknowledged by the gateway, not an uncertain update left on a failed worker. the old worker is no longer routed to.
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
            self.replicate(ident,entry)
            return
        raise APIError(503,"No replacement worker available")

    #sends one request for a table to the worker that owns it - fails over to another worker if that one is dead
    #the entry lock means only one request per table is in flight at a time
    def route(self, ident, entry, action, payload):
        with entry.lock:

            #recover already found no mirror, so there is nothing to serve
            if entry.lost:
                raise APIError(503,"Table unavailable; no recovery copy")
            if entry.reconcile:
                # new gateway: the old one may have committed to the worker without replicating. Put the acknowledged state back before serving.
                entry.reconcile=False
                if entry.snapshot is not None and not entry.needs_restore:
                    try:
                        self.execute(entry.owner,ident,"restore",{"snapshot":entry.snapshot})
                    except Unreachable:
                        entry.needs_restore=True
                        
            #an earlier failure left the table without a live owner, so move it first
            if entry.needs_restore:
                self.recover(ident,entry)
            try:
                code,reply=self.execute(entry.owner,ident,action,payload)
            except Unreachable:
                #the owner died, so restore from the mirror on another worker and retry once
                entry.needs_restore=True
                self.recover(ident,entry)
                try:
                    code,reply=self.execute(entry.owner,ident,action,payload)
                except Unreachable as e:
                    #the replacement is gone too, so the next request tries recovery again
                    entry.needs_restore=True
                    raise APIError(503,"Replacement worker unavailable") from e
            #a view changes nothing, so there is nothing to record or replicate
            if action=="view":
                return code,self.decorate(reply,entry)
            
            #only a new version is a commit, so record it and refresh the mirror (and the standby) before replying
            if reply["version"]!=entry.version:
                self.record(entry,reply)
                self.replicate(ident,entry)
            return code,self.decorate(reply["result"],entry)

    #dispatch for gateway - the public router - decides where the request goes
    def dispatch(self, method, path, query, data):
        #these routes answer even on the standby, so the browser and the peer can find the active gateway
        #config tells the browser its own url and which gateway to fail over to
        if method=="GET" and path=="/api/config":
            return 200,{"public_url":self.public_url,"retry_receipts":False,"active":self.active,
                        "failover":[self.peer_public] if self.peer_public else []}
        
        #the peer polls this to see who is active, the epoch and if the standby is synced
        if method=="GET" and path=="/internal/gateway-status":
            return 200,{"active":self.active,"epoch":self.epoch,"synced":self.synced}
        
        #the active gateway pushes table snapshots here so the standby can take over
        if method=="POST" and path=="/internal/replicate":
            return 200,self.accept(data)
       
       #everything below is for clients, and only the active gateway serves them
        if not self.active:
            raise APIError(503,"Standby gateway; not serving clients",standby=True)
        if method=="GET" and path=="/api/workers":
            return 200,{"workers":self.health(),"policy":"round-robin"}
       
        #copy under the lock so the routes below don't hold it while they work
        with self.lock:
            entries=list(self.entries.values())
            metrics=dict(self.metrics)
        if method=="GET" and path=="/api/metrics":
            return 200,dict(metrics=metrics,tables=len(entries),replicas=self.replicas,
                            role="active" if self.active else "standby",epoch=self.epoch,
                            standby_synced=self.peer_ok,
                            policy="round-robin",replication="snapshot" if self.replicas else "none")
       
        #the lobby list hides unlisted tables and tables whose worker is lost
        if method=="GET" and path=="/api/tables":
            return 200,{"tables":[self.decorate(e.summary,e) for e in entries
                                 if not e.summary["unlisted"] and not e.lost]}
       
        #creates a table, the gateway picks the worker
        if method=="POST" and path=="/api/tables":
            return self.create(data)
       
        #anything left must be /api/tables/<room> or /api/tables/<room>/<action>
        match=TABLE.fullmatch(path)
        if not match:
            raise APIError(404,"Unknown gateway route")
        ident,action=match.groups()
        with self.lock:
            entry=self.entries.get(ident)
        if not entry:
            raise APIError(404,"Table not found")
        #a GET with no action is the table view, the token (from the query) decides which seat's cards are shown
        if method=="GET" and action is None:
            return self.route(ident,entry,"view",{"token":query.get("token",[None])[0]})
        #a POST with an action (join, start, action, control) is forwarded to the worker that owns the table
        if method=="POST" and action:
            return self.route(ident,entry,action,data)
        raise APIError(405,"Method not allowed")

    #enforces turn deadlines to the server to make sure the player/bots moves, even if no browser is connected 
    def maintenance(self):
        # One periodic loop handles bots and human deadlines, not the browser.
        while not self.stop.wait(.25):
            if not self.active:
                continue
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


#HTTP front end 
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*_):
        pass  # Seat tokens appear in private view URLs.

    def do_GET(self):self.handle_request("GET")
    def do_POST(self):self.handle_request("POST")

    #will be used in main 
    def handle_request(self,method):
        app=self.server.app     #the Worker or Gateway this server runs
        parsed=urlsplit(self.path)
        #workers and /internal/ routes are server-to-server only
        guarded=isinstance(app,Worker) or (isinstance(app,Gateway) and parsed.path.startswith("/internal/"))
        #authentication
        if guarded and app.shared_secret:
            if not hmac.compare_digest(self.headers.get("X-PokerDS-Worker-Key",""),app.shared_secret):
                self.send_error(403)
                return

        #the gateway serves the browser page for the lobby and for table links
        if method=="GET" and isinstance(app,Gateway) and (parsed.path=="/" or re.fullmatch("/table/"+ROOM+"/?",parsed.path)):
            body=Path(__file__).with_name("index.html").read_bytes()
            return self.respond(200,body,"text/html; charset=utf-8")
        try:
            data={}
            if method=="POST":
                size=int(self.headers.get("Content-Length","0"))       #size must be between 1 byte and 2MB - so it doesn't get too big, if not, it will raise an error 
                if not 0<size<=2_000_000:
                    raise ValueError("Invalid body size")
                data=json.loads(self.rfile.read(size))
                if not isinstance(data,dict):
                    raise ValueError("Expected JSON object")
            #the app does the real work and returns (status, result)
            code,result=app.dispatch(method,parsed.path,parse_qs(parsed.query),data)
        #error mapping 
        except APIError as e:
            code,result=e.status,{"error":str(e),**e.extra}         #clients get teh status code and a JSON body 
        except (ValueError,TypeError,KeyError) as e:
            code,result=400,{"error":str(e)}
        self.respond(code,json.dumps(result).encode(),"application/json")

    #a quick permission check before executing the request 
    def do_OPTIONS(self):
        self.respond(204,b"","text/plain")

    #respond sends the response 
    def respond(self,code,body,kind):
        self.send_response(code)
        # Browsers fail over between the two gateway origins, so each allows the other.
        origin=self.headers.get("Origin")
        app=self.server.app
        if origin and isinstance(app,Gateway) and origin in (app.peer_public,app.public_url):
            self.send_header("Access-Control-Allow-Origin",origin)
            self.send_header("Access-Control-Allow-Headers","Content-Type")
            self.send_header("Access-Control-Allow-Methods","GET, POST, OPTIONS")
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
    p.add_argument("--peer",help="Other gateway of the primary/standby pair (server-to-server URL)")
    p.add_argument("--peer-public",help="Browser-reachable URL of the other gateway (default: --peer)")
    p.add_argument("--standby",action="store_true",help="Start as the backup gateway; promote if --peer stops responding")
    a=p.parse_args()
    secret=os.environ.get("POKERDS_WORKER_KEY")
    app=Worker(secret) if a.role=="worker" else Gateway(a.workers.split(","),a.replicas,a.public_url,secret,
                                                         a.peer,a.peer_public,a.standby)
    server=ThreadingHTTPServer((a.host,a.port or (9001 if a.role=="worker" else 8080)),Handler)
    server.app=app
    if isinstance(app,Gateway):
        threading.Thread(target=app.maintenance,daemon=True).start()
        if app.peer:threading.Thread(target=app.peer_loop,daemon=True).start()
    print(a.role,"listening on",server.server_address,flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        if isinstance(app,Gateway):app.stop.set()
        server.server_close()


if __name__=="__main__":main()
