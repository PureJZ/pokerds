"""PokerDS HTTP gateway and game workers, using only the Python standard library."""
import argparse
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_hex
from poker import Table, VARIANTS

MAX_BODY = 16384
TABLE_PATH = re.compile(r"^/api/tables/([0-9]+-[0-9a-f]{16})(?:/(join|start|action))?$")


class APIError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


class Worker:
    def __init__(self):
        self.tables = {}
        self.lock = threading.RLock()

    def dispatch(self, method, path, query, data):
        with self.lock:
            if path == "/health" and method == "GET":
                return 200, {"tables": len(self.tables)}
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
                    self.tables[ident] = Table(ident, name.strip(), data.get("variant"))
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


class Gateway:
    def __init__(self, workers):
        self.workers = [w.rstrip("/") for w in workers]
        self.schedule_lock = threading.Lock()

    def rpc(self, i, method, path, query=None, data=None):
        url = self.workers[i]+path
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        body = json.dumps(data).encode() if method == "POST" else None
        req = urllib.request.Request(url, data=body, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=2) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as err:
            try: payload = json.load(err)
            except (ValueError, OSError): payload = {"error": "Worker returned an error"}
            return err.code, payload
        except (OSError, ValueError):
            raise APIError(503, "Table worker unavailable; recovery is not implemented yet")

    def health(self):
        result = []
        for i in range(len(self.workers)):
            try:
                code, body = self.rpc(i, "GET", "/health")
                if code == 200:
                    result.append({"id": i, "online": True, "tables": body["tables"]})
                    continue
            except APIError:
                pass
            result.append({"id": i, "online": False, "tables": None})
        return result

    def dispatch(self, method, path, query, data):
        if method == "GET" and path == "/api/workers":
            return 200, {"workers": self.health()}
        if method == "GET" and path == "/api/tables":
            tables, unavailable = [], []
            for i in range(len(self.workers)):
                try:
                    code, body = self.rpc(i, "GET", path)
                    if code != 200: raise APIError(503, "Worker unavailable")
                    tables.extend(body["tables"])
                except APIError:
                    unavailable.append(i)
            return 200, {"tables": tables, "unavailable": unavailable}
        if method == "POST" and path == "/api/tables":
            # Serialize placement so concurrent creates do not all see identical counts.
            with self.schedule_lock:
                available = [w for w in self.health() if w["online"]]
                if not available:
                    raise APIError(503, "No game workers available")
                i = min(available, key=lambda w: (w["tables"], w["id"]))["id"]
                data = dict(data, id=f"{i}-{token_hex(8)}")
                return self.rpc(i, method, path, data=data)
        match = TABLE_PATH.fullmatch(path)
        if not match:
            raise APIError(404, "Unknown route")
        i = int(match.group(1).split("-")[0])
        if i >= len(self.workers):
            raise APIError(404, "Unknown worker")
        return self.rpc(i, method, path, query, data)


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
    args = parser.parse_args()
    app = Worker() if args.role == "worker" else Gateway(args.workers.split(","))
    port = args.port or (9001 if args.role == "worker" else 8080)
    server = ThreadingHTTPServer((args.host, port), Handler)
    server.app = app
    print(f"{args.role} listening on http://{args.host}:{port}", flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()


if __name__ == "__main__":
    main()
