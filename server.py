"""PokerDS HTTP gateway and game workers, using only the Python standard library."""
import argparse
import json
import re
import threading
import time
from collections import Counter
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_hex
from poker import Table, VARIANTS

MAX_BODY = 1024 * 1024
TABLE_PATH = re.compile(r"^/api/tables/([0-9]+-[0-9a-f]{16})(?:/(join|start|action))?$")


class APIError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


class Worker:
    def __init__(self):
        self.tables = {}
        self.replicas = {}
        self.lock = threading.RLock()

    def dispatch(self, method, path, query, data):
        with self.lock:
            if path == "/health" and method == "GET":
                return 200, {"tables": len(self.tables), "replicas": len(self.replicas)}
            # Internal RPC endpoints must never be reachable through the public gateway.
            parts = path.split("/")
            if len(parts) == 4 and parts[1] == "internal":
                op, ident = parts[2:]
                if not re.fullmatch(r"[0-9]+-[0-9a-f]{16}", ident):
                    raise APIError(400, "Invalid internal table ID")
                if op == "replica" and method == "GET":
                    if ident not in self.replicas: raise APIError(404, "Replica missing")
                    return 200, self.replicas[ident]
                if op in ("restore", "replica") and method == "POST":
                    snap = data["snapshot"]
                    if snap["id"] != ident: raise APIError(400, "Snapshot ID mismatch")
                    if op == "restore":
                        self.tables[ident] = Table.restore(snap)
                    else:
                        self.replicas[ident] = snap
                    return 200, {"version": snap["version"]}
                if op == "execute" and method == "POST":
                    action = data.get("action")
                    if action not in ("create", "join", "start", "action"):
                        raise APIError(400, "Invalid mutation")
                    payload = data["payload"]
                    route = "/api/tables" if action == "create" else "/api/tables/"+ident+"/"+action
                    if action == "create": payload = dict(payload, id=ident)
                    code, result = self.dispatch("POST", route, {}, payload)
                    return code, {"result": result, "snapshot": self.tables[ident].snapshot()}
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
                    self.tables[ident] = Table(ident, name.strip(), data.get("variant"), data.get("rules"))
                    return 201, self.tables[ident].summary()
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
                token = table.join(name.strip())
                return 201, {"token": token, "state": table.view(token)}
            token = data.get("token")
            if action == "start":
                table.start(token)
            elif action == "action":
                table.act(token, data.get("action"), data.get("amount"),
                          data.get("request_id"), data.get("hand"))
            else:
                raise APIError(404, "Unknown action")
            return 200, table.view(token)


class Entry:
    def __init__(self, owner, snapshot):
        self.owner, self.snapshot = owner, snapshot
        self.backups = set()
        self.lock = threading.RLock()
        self.needs_restore = False


class Gateway:
    """Single live coordinator; serializes each table and commits complete snapshots."""
    def __init__(self, workers, replicas=1, policy="least"):
        self.workers = [w.rstrip("/") for w in workers]
        self.replicas = max(0, min(replicas, len(workers)-1))
        self.policy = policy
        self.next_worker = 0
        self.schedule_lock = threading.Lock()
        self.entries = {}
        self.metrics_lock = threading.Lock()
        self.metrics = Counter()

    def count(self, name, amount=1):
        with self.metrics_lock: self.metrics[name] += amount

    def rpc(self, i, method, path, query=None, data=None):
        url = self.workers[i]+path
        if query: url += "?" + urllib.parse.urlencode(query, doseq=True)
        body = json.dumps(data).encode() if method == "POST" else None
        req = urllib.request.Request(url, data=body, method=method,
                                     headers={"Content-Type": "application/json"})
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
        for i in range(len(self.workers)):
            try:
                code, body = self.rpc(i, "GET", "/health")
                if code == 200:
                    result.append({"id": i, "online": True,
                        "tables": sum(e.owner == i for e in entries),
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
        return min(available, key=lambda w: (w["tables"], w["id"]))["id"]

    def replicate(self, ident, entry):
        """Best effort synchronous replication; commit can proceed in degraded mode."""
        backups = set()
        if self.replicas:
            order = sorted((i for i in range(len(self.workers)) if i != entry.owner),
                           key=lambda i: (i not in entry.backups, i))
            for i in order:
                try:
                    code, result = self.rpc(i, "POST", "/internal/replica/"+ident,
                                            data={"snapshot": entry.snapshot})
                    if code == 200 and result["version"] == entry.snapshot["version"]:
                        backups.add(i)
                        self.count("replica_writes")
                        self.count("replica_bytes", len(json.dumps(entry.snapshot).encode()))
                        if len(backups) >= self.replicas: break
                except APIError: pass
        entry.backups = backups
        if len(backups) < self.replicas: self.count("degraded_commits")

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
                entry.owner = i
                entry.needs_restore = False
                self.count("recoveries")
                self.count("recovery_ms_total", round((time.monotonic()-start)*1000))
                if i != old: self.count("failovers")
                self.replicate(ident, entry)
                return
            except APIError: pass
        raise APIError(503, "No available worker to recover table")

    def decorate(self, result, entry):
        target = result.get("state", result)
        target.update(worker=entry.owner, replica_count=len(entry.backups),
                      replication_target=self.replicas)
        return result

    def dispatch(self, method, path, query, data):
        if method == "GET" and path == "/api/workers":
            return 200, {"workers": self.health(), "policy": self.policy}
        if method == "GET" and path == "/api/metrics":
            with self.metrics_lock: metrics = dict(self.metrics)
            return 200, {"metrics": metrics, "tables": len(self.entries),
                         "replicas": self.replicas, "policy": self.policy}
        if method == "GET" and path == "/api/tables":
            tables = []
            for entry in list(self.entries.values()):
                with entry.lock:
                    tables.append(self.decorate(Table.restore(entry.snapshot).summary(), entry))
            return 200, {"tables": tables}
        if method == "POST" and path == "/api/tables":
            with self.schedule_lock:
                available = [w for w in self.health() if w["online"]]
                if not available: raise APIError(503, "No game workers available")
                i = self.place(available)
                ident = f"{i}-{token_hex(8)}"
                code, body = self.rpc(i, "POST", "/internal/execute/"+ident,
                                     data={"action":"create", "payload": data})
                if code >= 300: return code, body
                entry = Entry(i, body["snapshot"])
                self.replicate(ident, entry)
                self.entries[ident] = entry
                self.count("commits")
                return code, self.decorate(body["result"], entry)
        match = TABLE_PATH.fullmatch(path)
        if not match: raise APIError(404, "Unknown route")
        ident, action = match.groups()
        entry = self.entries.get(ident)
        if entry is None: raise APIError(404, "Table not found")
        if not ((method == "GET" and action is None) or (method == "POST" and action)):
            raise APIError(405, "Method not allowed")
        with entry.lock:
            if entry.needs_restore: self.recover(ident, entry)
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
                    entry.snapshot = body["snapshot"]
                    self.replicate(ident, entry)
                    self.count("commits")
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

    def do_GET(self): self.handle_request("GET")
    def do_POST(self): self.handle_request("POST")

    def handle_request(self, method):
        parsed = urllib.parse.urlsplit(self.path)
        if method == "GET" and parsed.path == "/" and isinstance(self.server.app, Gateway):
            body = Path(__file__).with_name("index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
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
    parser.add_argument("--policy", choices=["least", "round-robin"], default="least")
    args = parser.parse_args()
    app = Worker() if args.role == "worker" else Gateway(args.workers.split(","), args.replicas, args.policy)
    port = args.port or (9001 if args.role == "worker" else 8080)
    server = ThreadingHTTPServer((args.host, port), Handler)
    server.app = app
    print(f"{args.role} listening on http://{args.host}:{port}", flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()


if __name__ == "__main__":
    main()
