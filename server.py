"""PokerDS HTTP gateway and game workers, using only the Python standard library."""
import argparse
import json
import re
import threading
import time
import os
import sqlite3
import hmac
import hashlib
import random
from collections import Counter
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_hex
from poker import Table, VARIANTS
from replication import Replica, event, digest

MAX_BODY = 1024 * 1024
def public_origin(value):
    if not value: return None
    try:
        parsed = urllib.parse.urlsplit(value.strip())
        if (parsed.scheme not in ("http","https") or not parsed.hostname or
                parsed.username is not None or parsed.password is not None or
                parsed.path not in ("","/") or parsed.query or parsed.fragment or
                any(c.isspace() for c in parsed.netloc)):
            raise ValueError
        _ = parsed.port
    except (ValueError,AttributeError):
        raise ValueError("Public URL must be an HTTP(S) origin, e.g. https://poker.example.org") from None
    return parsed.scheme+"://"+parsed.netloc


TABLE_PATH = re.compile(r"^/api/tables/([0-9]+-[0-9a-f]{16})(?:/(join|start|action|control))?$")


class APIError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def command_fingerprint(action,payload):
    return hashlib.sha256(json.dumps([action,payload],sort_keys=True,separators=(",",":")).encode()).hexdigest()


def request_id(payload):
    rid=payload.get("request_id")
    if rid is not None and (not isinstance(rid,str) or not 1<=len(rid)<=100):
        raise APIError(400,"Invalid request ID")
    return rid


def committed_receipt(table,action,payload):
    rid=request_id(payload)
    if rid is None:return None
    receipt=next((x for x in table.command_receipts if x["id"]==rid),None)
    if receipt is None:return None
    if receipt["fingerprint"]!=command_fingerprint(action,payload):
        raise APIError(409,"Request ID already used for a different command")
    if action=="create":result=table.summary()
    elif action=="join":
        token=receipt["token"]
        result={"token":token,"state":table.view(token)}
    else:result=table.view(payload.get("token"))
    return receipt["code"],result


def remember_receipt(table,action,payload,code,result):
    rid=request_id(payload)
    if rid is None:return
    receipt=dict(id=rid,fingerprint=command_fingerprint(action,payload),code=code)
    if action=="join":receipt["token"]=result["token"]
    table.command_receipts.append(receipt)
    table.command_receipts=table.command_receipts[-128:]


class Worker:
    def __init__(self, lock_scope="table", shared_secret=None):
        self.tables = {}
        self.replicas = {}
        self.lock = threading.RLock()
        self.table_locks = {}
        self.lock_scope = lock_scope
        self.shared_secret = shared_secret

    def dispatch(self, method, path, query, data):
        match = TABLE_PATH.fullmatch(path)
        parts = path.split("/")
        ident = match.group(1) if match else (
            parts[3] if len(parts)==4 and parts[1]=="internal" else
            data.get("id") if path=="/api/tables" and method=="POST" else None)
        if not isinstance(ident,str) or not re.fullmatch(r"[0-9]+-[0-9a-f]{16}",ident):
            ident = None
        with self.lock:
            guard = self.lock if self.lock_scope=="global" or ident is None else self.table_locks.setdefault(ident,threading.RLock())
        with guard:
            if path == "/health" and method == "GET":
                return 200, {"tables": len(self.tables), "replicas": len(self.replicas)}
            # Internal RPC endpoints must never be reachable through the public gateway.
            parts = path.split("/")
            if len(parts) == 4 and parts[1] == "internal":
                op, ident = parts[2:]
                if not re.fullmatch(r"[0-9]+-[0-9a-f]{16}", ident):
                    raise APIError(400, "Invalid internal table ID")
                if op == "compute" and method == "POST":
                    # Quorum mode: speculative transition; authoritative state lives in etcd.
                    temp=Worker()
                    if data.get("snapshot") is not None:
                        snap=data["snapshot"]
                        if snap["id"]!=ident: raise APIError(400,"Snapshot ID mismatch")
                        temp.tables[ident]=Table.restore(snap)
                    return temp.dispatch("POST","/internal/execute/"+ident,{},{
                        "action":data.get("action"),"payload":data.get("payload",{})})
                if op == "replica" and method == "GET":
                    if ident not in self.replicas: raise APIError(404, "Replica missing")
                    return 200, self.replicas[ident].replay()
                if op == "delta" and method == "POST":
                    if ident not in self.replicas: raise APIError(409,"Checkpoint required")
                    try: self.replicas[ident].append(data["record"])
                    except (ValueError,KeyError): raise APIError(409,"Checkpoint required")
                    return 200, {"version":self.replicas[ident].current["version"],
                                 "digest":digest(self.replicas[ident].current)}
                if op in ("restore", "replica") and method == "POST":
                    snap = data["snapshot"]
                    if snap["id"] != ident: raise APIError(400, "Snapshot ID mismatch")
                    if op == "restore":
                        with self.lock: self.tables[ident] = Table.restore(snap)
                    else:
                        with self.lock: self.replicas[ident] = Replica(snap)
                    return 200, {"version": snap["version"], "digest":digest(snap)}
                if op == "execute" and method == "POST":
                    action = data.get("action")
                    if action not in ("create", "join", "start", "action", "control", "timeout"):
                        raise APIError(400, "Invalid mutation")
                    payload = data["payload"]
                    route = "/api/tables" if action == "create" else "/api/tables/"+ident+"/"+action
                    if action == "timeout":
                        if ident not in self.tables: raise APIError(404,"Table missing")
                        t=self.tables[ident]
                        t.expire(payload.get("serial"))
                        return 200, {"result":t.view(), "snapshot":t.snapshot()}
                    request_id(payload)
                    table=self.tables.get(ident)
                    if table:
                        replay=committed_receipt(table,action,payload)
                        if replay:
                            code,result=replay
                            return code,{"result":result,"snapshot":table.snapshot()}
                    before=table.version if table else -1
                    route_payload=dict(payload,id=ident) if action=="create" else payload
                    code,result=self.dispatch("POST",route,{},route_payload)
                    table=self.tables[ident]
                    if table.version!=before:
                        remember_receipt(table,action,payload,code,result)
                    return code,{"result":result,"snapshot":table.snapshot()}
                raise APIError(404, "Unknown internal operation")
            if path == "/api/tables":
                if method == "GET":
                    return 200, {"tables": [t.summary() for t in self.tables.values()]}
                if method == "POST":
                    ident = data.get("id", "")
                    if not isinstance(ident, str) or not re.fullmatch(r"[0-9]+-[0-9a-f]{16}", ident):
                        raise APIError(400, "Invalid table ID")
                    name = data.get("name", "")
                    if not isinstance(name, str) or not name.strip() or len(name)>64:
                        raise APIError(400, "Table name must contain 1–64 characters")
                    if ident in self.tables:
                        raise APIError(409, "Table ID exists")
                    table=Table(ident,name.strip(),data.get("variant"),data.get("rules"),data.get("password"),data.get("unlisted",False))
                    seed=data.get("_tournament_seed")
                    if seed is not None and table.rules["bot_count"]:raise APIError(400,"Tournament seed cannot include practice bots")
                    table.populate_bots()
                    tokens=[]
                    if seed is not None:
                        if not isinstance(seed,list) or not 2<=len(seed)<=table.rules["seats"]:
                            raise APIError(400,"Invalid tournament roster")
                        names=set()
                        for player in seed:
                            if not isinstance(player,dict) or not isinstance(player.get("name"),str) or not 1<=len(player["name"])<=32 or player["name"] in names or type(player.get("chips")) is not int or not 1<=player["chips"]<=100000000:
                                raise APIError(400,"Invalid tournament player")
                            names.add(player["name"])
                            tokens.append(table.join(player["name"],data.get("password")))
                            table.players[-1]["chips"]=player["chips"]
                    with self.lock: self.tables[ident]=table
                    summary=table.summary()
                    if seed is not None: summary["tokens"]=tokens
                    return 201,summary
            match = TABLE_PATH.fullmatch(path)
            if not match:
                raise APIError(404, "Unknown route")
            ident, action = match.groups()
            table = self.tables.get(ident)
            if table is None:
                raise APIError(404, "Table not found")
            if method == "GET" and action is None:
                return 200, table.view(query.get("token", [None])[0])
            if method != "POST":
                raise APIError(405, "Method not allowed")
            if action == "join":
                name = data.get("name")
                if not isinstance(name, str) or not name.strip() or len(name)>32:
                    raise APIError(400, "Player name must contain 1–32 characters")
                token = table.join(name.strip(),data.get("password"))
                return 201, {"token": token, "state": table.view(token)}
            token = data.get("token")
            if action == "start":
                table.start(token)
            elif action == "control":
                table.player_control(token,data.get("command"),data.get("message"))
            elif action == "action":
                table.act(token, data.get("action"), data.get("amount"),
                          data.get("request_id"), data.get("hand"), turn_serial=data.get("turn_serial"))
            else:
                raise APIError(404, "Unknown action")
            return 200, table.view(token)


class Journal:
    """Optional single-gateway SQLite commit store, not a distributed consensus log."""
    def __init__(self, path, workers):
        # The database contains secret cards and seat credentials.
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        os.chmod(path, 0o600)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY, workers TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS tables (id TEXT PRIMARY KEY, owner INTEGER, snapshot TEXT)")
        with self.db:
            row = self.db.execute("SELECT workers FROM config WHERE id=1").fetchone()
            if row and json.loads(row[0]) != workers:
                raise ValueError("Journal requires the same ordered worker configuration")
            self.db.execute("INSERT OR IGNORE INTO config VALUES (1,?)",(json.dumps(workers),))

    def load(self):
        return [(ident, owner, json.loads(snap)) for ident,owner,snap in
                self.db.execute("SELECT id,owner,snapshot FROM tables")]

    def put(self, ident, owner, snapshot):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO tables VALUES (?,?,?)",
                            (ident,owner,json.dumps(snapshot)))

    def close(self):
        self.db.close()


class Entry:
    def __init__(self, owner, snapshot):
        self.owner, self.snapshot = owner, snapshot
        self.backups = set()
        self.backup_versions = {}
        self.lock = threading.RLock()
        self.needs_restore = False
        self.changed = threading.Condition(self.lock)
        self.activity = 0.0
        self.last_activity = time.monotonic()
        self.last_migration = float("-inf")


class Gateway:
    """Single live coordinator; serializes each table and commits complete snapshots."""
    def __init__(self, workers, replicas=1, policy="least", journal=None, admin_token=None, replication="delta", checkpoint_every=16, public_url=None, shared_secret=None):
        self.workers = [w.rstrip("/") for w in workers]
        self.replicas = max(0, min(replicas, len(workers)-1))
        self.policy = policy
        if replication not in ("snapshot","delta"): raise ValueError("Unknown replication mode")
        if checkpoint_every<1: raise ValueError("Invalid checkpoint interval")
        self.replication = replication
        self.checkpoint_every = checkpoint_every
        self.public_url = public_origin(public_url)
        self.shared_secret = shared_secret
        self.next_worker = 0
        self.schedule_lock = threading.Lock()
        self.entries = {}
        self.metrics_lock = threading.Lock()
        self.metrics = Counter()
        self.admin_token = admin_token
        self.events = []
        self.events_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.maintenance_thread = None
        self.journal = Journal(journal,self.workers) if journal else None
        if self.journal:
            for ident,owner,snap in self.journal.load():
                entry = Entry(owner,snap)
                entry.needs_restore = True
                self.entries[ident] = entry

    def record_event(self, kind, ident, **details):
        with self.events_lock:
            self.events.append(dict(time=time.time(),kind=kind,table=ident,**details))
            self.events = self.events[-200:]

    def load_of(self, entry, now):
        return entry.activity * (0.5 ** (max(0,now-entry.last_activity)/30))

    def note_activity(self, entry):
        now = time.monotonic()
        entry.activity = self.load_of(entry,now)+1
        entry.last_activity = now

    def persist(self, ident, owner, snap):
        if self.journal:
            try: self.journal.put(ident,owner,snap)
            except sqlite3.Error as exc: raise APIError(503,"Journal write failed") from exc

    def close(self):
        self.stop_event.set()
        if self.maintenance_thread: self.maintenance_thread.join()
        if self.journal: self.journal.close()

    def expire_turn(self, ident, entry):
        with entry.lock:
            deadline=entry.snapshot.get("turn_deadline")
            if deadline is None or deadline>time.time(): return False
            if entry.needs_restore: self.recover(ident,entry)
            try:
                code,body=self.rpc(entry.owner,"POST","/internal/execute/"+ident,
                    data={"action":"timeout","payload":{"serial":entry.snapshot["turn_serial"]}})
                if code!=200: raise APIError(503,"Timeout mutation failed")
                previous=entry.snapshot
                if body["snapshot"]==previous: return False
                self.persist(ident,entry.owner,body["snapshot"])
                entry.snapshot=body["snapshot"]
                self.replicate(ident,entry,previous)
                actor=previous.get("turn")
                self.count("bot_actions" if actor is not None and previous["players"][actor].get("bot") else "timeouts")
                self.note_activity(entry)
                self.count("commits")
                entry.changed.notify_all()
                return True
            except APIError:
                entry.needs_restore=True
                raise

    def maintenance(self, rebalance_interval=0):
        next_balance=time.monotonic()+rebalance_interval
        while not self.stop_event.wait(.5):
            for ident,entry in list(self.entries.items()):
                if self.stop_event.is_set(): return
                if entry.snapshot.get("turn_deadline") is not None and entry.snapshot["turn_deadline"]<=time.time():
                    if not entry.lock.acquire(blocking=False): continue
                    try: self.expire_turn(ident,entry)
                    except APIError: self.count("timeout_errors")
                    finally: entry.lock.release()
            if rebalance_interval and time.monotonic()>=next_balance:
                try: self.rebalance()
                except APIError: self.count("rebalance_errors")
                next_balance=time.monotonic()+rebalance_interval

    def start_maintenance(self, interval=0):
        self.maintenance_thread=threading.Thread(target=self.maintenance,args=(interval,),daemon=True)
        self.maintenance_thread.start()

    def count(self, name, amount=1):
        with self.metrics_lock: self.metrics[name] += amount

    def rpc(self, i, method, path, query=None, data=None):
        url = self.workers[i]+path
        if query: url += "?" + urllib.parse.urlencode(query, doseq=True)
        body = json.dumps(data).encode() if method == "POST" else None
        headers={"Content-Type":"application/json"}
        if self.shared_secret: headers["X-PokerDS-Worker-Key"]=self.shared_secret
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=1) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as err:
            try: payload = json.load(err)
            except (ValueError, OSError): payload = {"error": "Worker returned an error"}
            return err.code, payload
        except (OSError, ValueError):
            raise APIError(503, "Worker unavailable")

    def health(self):
        result = []
        entries = list(self.entries.values())
        now = time.monotonic()
        for i in range(len(self.workers)):
            try:
                code, body = self.rpc(i, "GET", "/health")
                if code == 200:
                    result.append({"id": i, "online": True,
                        "tables": sum(e.owner == i for e in entries),
                        "activity": round(sum(self.load_of(e,now) for e in entries if e.owner==i),3),
                        "replicas": body.get("replicas", 0)})
                    continue
            except APIError: pass
            result.append({"id": i, "online": False, "tables": None, "replicas": None})
        return result

    def place(self, available):
        if self.policy == "round-robin":
            ids = {w["id"] for w in available}
            for _ in self.workers:
                i = self.next_worker
                self.next_worker = (i+1) % len(self.workers)
                if i in ids: return i
        if self.policy == "random": return random.choice(available)["id"]
        if self.policy == "weighted": return min(available,key=lambda w:(w["activity"]+w["tables"],w["id"]))["id"]
        if self.policy == "two-choice":
            choices=random.sample(available,min(2,len(available)))
            return min(choices,key=lambda w:(w["activity"]+w["tables"],w["id"]))["id"]
        return min(available, key=lambda w: (w["tables"], w["id"]))["id"]

    def replicate(self, ident, entry, previous=None):
        """Send consecutive deltas, or a checkpoint after a gap or interval."""
        backups = set()
        versions = {}
        state = entry.snapshot
        version = state["version"]
        record = (event(previous,state) if previous is not None and
                  version==previous["version"]+1 else None)
        if self.replicas:
            order = sorted((i for i in range(len(self.workers)) if i != entry.owner),
                           key=lambda i: (i not in entry.backups, i))
            for i in order:
                try:
                    use_delta = (self.replication=="delta" and record is not None and
                                 version%self.checkpoint_every!=0 and
                                 entry.backup_versions.get(i)==record["base"])
                    code,result = 409,{}
                    if use_delta:
                        payload={"record":record}
                        self.count("replica_bytes",len(json.dumps(payload).encode()))
                        code,result=self.rpc(i,"POST","/internal/delta/"+ident,data=payload)
                        if code==200: self.count("delta_writes")
                        else: self.count("delta_fallbacks")
                    if code!=200 or result.get("digest")!=digest(state):
                        payload={"snapshot":state}
                        self.count("replica_bytes",len(json.dumps(payload).encode()))
                        code,result=self.rpc(i,"POST","/internal/replica/"+ident,data=payload)
                        if code==200: self.count("checkpoint_writes")
                    if code==200 and result.get("version")==version and result.get("digest")==digest(state):
                        backups.add(i)
                        versions[i]=version
                        self.count("replica_writes")
                        if len(backups)>=self.replicas: break
                except APIError: pass
        entry.backups=backups
        entry.backup_versions=versions
        if len(backups)<self.replicas: self.count("degraded_commits")

    def recover(self, ident, entry):
        start = time.monotonic()
        old = entry.owner
        # Prefer a current backup; the coordinator cache is the fallback.
        candidates = sorted(range(len(self.workers)), key=lambda i: (i == old, i not in entry.backups, i))
        for i in candidates:
            try:
                snap = entry.snapshot
                if i in entry.backups:
                    code, copy = self.rpc(i, "GET", "/internal/replica/"+ident)
                    if code == 200 and copy == snap:
                        snap = copy
                        self.count("replica_reads")
                code, _ = self.rpc(i, "POST", "/internal/restore/"+ident, data={"snapshot": snap})
                if code != 200: continue
                self.persist(ident,i,snap)
                entry.owner = i
                entry.needs_restore = False
                self.count("recoveries")
                self.count("recovery_ms_total", round((time.monotonic()-start)*1000))
                if i != old:
                    self.count("failovers")
                    entry.last_migration = time.monotonic()
                    self.record_event("failover",ident,source=old,destination=i)
                self.replicate(ident, entry)
                entry.changed.notify_all()
                return
            except APIError: pass
        raise APIError(503, "No available worker to recover table")

    def migrate(self, ident, target):
        entry = self.entries.get(ident)
        if entry is None: raise APIError(404,"Table not found")
        if type(target) is not int or not 0 <= target < len(self.workers):
            raise APIError(400,"Invalid destination worker")
        with entry.lock:
            if entry.needs_restore: self.recover(ident,entry)
            if target == entry.owner: return self.decorate(Table.restore(entry.snapshot).summary(),entry)
            start = time.monotonic()
            code,_ = self.rpc(target,"POST","/internal/restore/"+ident,data={"snapshot":entry.snapshot})
            if code != 200: raise APIError(503,"Destination rejected snapshot")
            self.persist(ident,target,entry.snapshot)
            old = entry.owner
            entry.owner = target
            entry.last_migration = time.monotonic()
            self.record_event("migration",ident,source=old,destination=target)
            self.replicate(ident,entry)
            self.count("migrations")
            self.count("migration_ms_total",round((time.monotonic()-start)*1000))
            entry.changed.notify_all()
            return self.decorate(Table.restore(entry.snapshot).summary(),entry)

    def rebalance(self, min_gap=5.0, cooldown=30.0):
        """One improvement-only migration per invocation; no background scheduler."""
        online = [w for w in self.health() if w["online"]]
        if len(online)<2: return {"migrated":False,"reason":"too few workers"}
        score = lambda w:w["tables"]+w["activity"]
        high=max(online,key=score)
        low=min(online,key=score)
        gap=score(high)-score(low)
        if gap<min_gap: return {"migrated":False,"reason":"load gap below threshold"}
        now=time.monotonic()
        candidates=[]
        for ident,entry in list(self.entries.items()):
            with entry.lock:
                if entry.owner!=high["id"] or now-entry.last_migration<cooldown: continue
                weight=1+self.load_of(entry,now)
                gain=gap-abs(gap-2*weight)
                if gain>0: candidates.append((gain,ident))
        for _,ident in sorted(candidates,reverse=True):
            entry=self.entries[ident]
            with entry.lock:
                if entry.owner!=high["id"] or time.monotonic()-entry.last_migration<cooldown: continue
                state=self.migrate(ident,low["id"])
                return {"migrated":True,"table":state["id"],"worker":state["worker"]}
        return {"migrated":False,"reason":"no improving eligible table"}

    def decorate(self, result, entry):
        target = result.get("state", result)
        target.update(worker=entry.owner, replica_count=len(entry.backups),
                      replication_target=self.replicas)
        return result

    def create_table(self,data):
        with self.schedule_lock:
            rid=request_id(data)
            if rid is not None:
                key=hashlib.sha256(("create:"+rid).encode()).hexdigest()
                ident=f"{int(key[:4],16)%len(self.workers)}-{key[4:20]}"
                existing=self.entries.get(ident)
                if existing:
                    with existing.lock:
                        result=committed_receipt(Table.restore(existing.snapshot),"create",data)
                        if result:
                            self.count("deduplicated")
                            return result[0],self.decorate(result[1],existing)
                    raise APIError(409,"Room creation request already used or expired")
            available = [w for w in self.health() if w["online"]]
            if not available: raise APIError(503, "No game workers available")
            i = self.place(available)
            if rid is None:ident = f"{i}-{token_hex(8)}"
            code, body = self.rpc(i, "POST", "/internal/execute/"+ident,
                                 data={"action":"create", "payload": data})
            if code >= 300: return code, body
            entry = Entry(i, body["snapshot"])
            self.persist(ident,i,entry.snapshot)
            self.replicate(ident, entry)
            self.entries[ident] = entry
            self.count("commits")
            return code, self.decorate(body["result"], entry)

    def dispatch(self, method, path, query, data):
        if method == "POST" and path in ("/api/admin/migrate","/api/admin/rebalance","/api/admin/status","/api/admin/tournament-table"):
            supplied = data.get("admin_token","")
            if not self.admin_token or not isinstance(supplied,str) or not hmac.compare_digest(supplied,self.admin_token):
                raise APIError(403,"Admin migration disabled or unauthorized")
            if path.endswith("/tournament-table"):
                seed=data.get("players")
                if not isinstance(seed,list): raise APIError(400,"Tournament roster required")
                config={"name":data.get("name"),"variant":"holdem","rules":data.get("rules"),"unlisted":True,"password":token_hex(24),"_tournament_seed":seed}
                return self.create_table(config)
            if path.endswith("/status"):
                tables=[]
                for ident,entry in list(self.entries.items()):
                    with entry.lock:
                        summary=Table.restore(entry.snapshot).summary()
                        tables.append(self.decorate(summary,entry))
                with self.events_lock: events=list(self.events)
                with self.metrics_lock: metrics=dict(self.metrics)
                return 200,dict(workers=self.health(),tables=tables,events=events,metrics=metrics,policy=self.policy,replication=self.replication)
            if path.endswith("/rebalance"): return 200,self.rebalance()
            return 200,self.migrate(data.get("table"),data.get("worker"))
        if method == "GET" and path == "/api/config":
            return 200, {"public_url": self.public_url,"retry_receipts":True}
        if method == "GET" and path == "/api/events":
            with self.events_lock:
                return 200,{"events":[e for e in self.events if not self.entries.get(e["table"]) or not self.entries[e["table"]].snapshot.get("unlisted",False)]}
        if method == "GET" and path == "/api/workers":
            return 200, {"workers": self.health(), "policy": self.policy}
        if method == "GET" and path == "/api/metrics":
            with self.metrics_lock: metrics = dict(self.metrics)
            return 200, {"metrics": metrics, "tables": len(self.entries),
                         "replicas": self.replicas, "policy": self.policy, "replication": self.replication,
                         "checkpoint_every": self.checkpoint_every}
        if method == "GET" and path == "/api/tables":
            tables = []
            for entry in list(self.entries.values()):
                with entry.lock:
                    summary=Table.restore(entry.snapshot).summary()
                    if not summary["unlisted"]: tables.append(self.decorate(summary,entry))
            return 200, {"tables": tables}
        if method == "POST" and path == "/api/tables":
            if "_tournament_seed" in data: raise APIError(403,"Tournament seeding requires admin access")
            return self.create_table(data)
        match = TABLE_PATH.fullmatch(path)
        if not match: raise APIError(404, "Unknown route")
        ident, action = match.groups()
        entry = self.entries.get(ident)
        if entry is None: raise APIError(404, "Table not found")
        if not ((method == "GET" and action is None) or (method == "POST" and action)):
            raise APIError(405, "Method not allowed")
        with entry.lock:
            if method=="POST":
                replay=committed_receipt(Table.restore(entry.snapshot),action,data)
                if replay:
                    self.count("deduplicated")
                    return replay[0],self.decorate(replay[1],entry)
            if entry.needs_restore: self.recover(ident, entry)
            self.expire_turn(ident,entry)
            for attempt in range(2):
                try:
                    if method == "GET":
                        code, body = self.rpc(entry.owner, method, path, query)
                        if code == 404: raise APIError(503, "Primary lost table")
                        if code >= 300: return code, body
                        # Detect a restarted or stale primary.
                        if body["version"] != entry.snapshot["version"]:
                            raise APIError(503, "Primary version mismatch")
                        return code, self.decorate(body, entry)
                    code, body = self.rpc(entry.owner, "POST", "/internal/execute/"+ident,
                                         data={"action":action, "payload":data})
                    if code == 404 or code >= 500: raise APIError(503, "Mutation outcome uncertain")
                    if code >= 300: return code, body
                    # No response is exposed until the gateway has accepted the new snapshot
                    # and attempted backup writes. A timed-out mutation is rolled back on restore.
                    previous = entry.snapshot
                    self.persist(ident,entry.owner,body["snapshot"])
                    entry.snapshot = body["snapshot"]
                    if entry.snapshot != previous:
                        self.note_activity(entry)
                        self.replicate(ident, entry, previous)
                    self.count("commits")
                    entry.changed.notify_all()
                    return code, self.decorate(body["result"], entry)
                except APIError:
                    entry.needs_restore = True
                    if attempt: raise
                    self.recover(ident, entry)
        raise APIError(503, "Worker unavailable")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        # Avoid leaking seat tokens in URLs to access logs.
        pass

    def stream(self, ident, query):
        app = self.server.app
        entry = app.entries.get(ident)
        if entry is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type","text/event-stream")
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Accel-Buffering","no")
        self.end_headers()
        last = None
        try:
            # Bound each connection; EventSource reconnects automatically.
            deadline = time.monotonic()+60
            while time.monotonic()<deadline:
                with entry.lock:
                    state = app.decorate(Table.restore(entry.snapshot).view(query.get("token",[None])[0]),entry)
                    stamp = (state["version"],state["worker"],state["replica_count"])
                    if stamp != last:
                        message = "data: "+json.dumps(state)+"\n\n"
                        last = stamp
                    else:
                        message = ": heartbeat\n\n"
                self.wfile.write(message.encode())
                self.wfile.flush()
                with entry.changed:
                    # The version is checked again on wake; a lost notification costs at most one second.
                    entry.changed.wait(timeout=1)
        except (OSError,ConnectionError): pass

    def do_GET(self): self.handle_request("GET")
    def do_POST(self): self.handle_request("POST")

    def handle_request(self, method):
        parsed = urllib.parse.urlsplit(self.path)
        if isinstance(self.server.app,Worker) and self.server.app.shared_secret:
            if not hmac.compare_digest(self.headers.get("X-PokerDS-Worker-Key",""),self.server.app.shared_secret):
                self.send_error(403,"Worker authentication required")
                return
        if method == "GET" and isinstance(self.server.app, Gateway):
            stream = re.fullmatch(r"/api/stream/([0-9]+-[0-9a-f]{16})",parsed.path)
            if stream:
                self.stream(stream.group(1),urllib.parse.parse_qs(parsed.query))
                return
        if method == "GET" and isinstance(self.server.app, Gateway) and (parsed.path in ("/","/admin") or re.fullmatch(r"/table/[0-9]+-[0-9a-f]{16}/?", parsed.path)):
            body = Path(__file__).with_name("admin.html" if parsed.path=="/admin" else "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        try:
            data = {}
            if method == "POST":
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY: raise APIError(400, "Invalid request body size")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict): raise APIError(400, "Expected JSON object")
            code, payload = self.server.app.dispatch(method, parsed.path,
                urllib.parse.parse_qs(parsed.query), data)
        except APIError as err:
            code, payload = err.status, {"error": err.message}
        except (ValueError, TypeError, UnicodeError) as err:
            code, payload = 400, {"error": str(err)}
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try: self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError): pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=["gateway", "worker"])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int)
    parser.add_argument("--workers", default="http://127.0.0.1:9001")
    parser.add_argument("--replicas", type=int, default=1)
    parser.add_argument("--policy", choices=["least", "round-robin", "random", "weighted", "two-choice"], default="least")
    parser.add_argument("--journal", help="Optional gateway SQLite path (private)")
    parser.add_argument("--lock-scope", choices=["global","table"], default="table")
    parser.add_argument("--replication", choices=["snapshot","delta"], default="delta")
    parser.add_argument("--checkpoint-every", type=int, default=16)
    parser.add_argument("--public-url", default=os.environ.get("POKERDS_PUBLIC_URL"), help="Canonical browser-facing origin for invitations")
    parser.add_argument("--rebalance-interval", type=float, default=0, help="Automatic load balancing interval in seconds; 0 disables")
    args = parser.parse_args()
    if args.rebalance_interval<0: parser.error("nonnegative rebalance interval required")
    app = Worker(args.lock_scope,os.environ.get("POKERDS_WORKER_KEY")) if args.role == "worker" else Gateway(args.workers.split(","), args.replicas, args.policy, args.journal, os.environ.get("POKERDS_ADMIN_TOKEN"), args.replication, args.checkpoint_every, args.public_url, os.environ.get("POKERDS_WORKER_KEY"))
    if isinstance(app,Gateway): app.start_maintenance(args.rebalance_interval)
    port = args.port or (9001 if args.role == "worker" else 8080)
    server = ThreadingHTTPServer((args.host, port), Handler)
    server.app = app
    print(f"{args.role} listening on http://{args.host}:{port}", flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally:
        server.server_close()
        if isinstance(app,Gateway): app.close()


if __name__ == "__main__":
    main()
