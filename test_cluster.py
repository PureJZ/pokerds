"""Integration tests exercise actual HTTP worker processes (in threads)."""
import json
import threading
import tempfile
from pathlib import Path
import urllib.request
import unittest
from http.server import ThreadingHTTPServer
from server import Gateway, Worker, Handler


class ClusterTests(unittest.TestCase):
    def setUp(self):
        self.nodes = []
        urls = []
        for _ in range(2):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.app = Worker()
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.nodes.append((server, thread))
            urls.append("http://127.0.0.1:"+str(server.server_port))
        self.g = Gateway(urls)

    def stop(self, i):
        node = self.nodes[i]
        if node:
            server, thread = node
            server.shutdown()
            server.server_close()
            thread.join()
            self.nodes[i] = None

    def tearDown(self):
        for i in range(len(self.nodes)): self.stop(i)

    def request(self, method, path, data=None, query=None):
        code, body = self.g.dispatch(method, path, query or {}, data or {})
        self.assertLess(code, 300, body)
        return body

    def test_failover_preserves_committed_state(self):
        room = self.request("POST","/api/tables",{"name":"recover","variant":"holdem"})
        path = "/api/tables/"+room["id"]
        tokens = [self.request("POST",path+"/join",{"name":str(i)})["token"] for i in range(2)]
        state = self.request("POST",path+"/start",{"token":tokens[0]})
        owner = state["worker"]
        actor = state["turn"]
        payload = {"token":tokens[actor],"action":"call","request_id":"committed","hand":state["hand"]}
        committed = self.request("POST",path+"/action",payload)
        self.assertEqual(committed["replica_count"],1)
        entry = self.g.entries[room["id"]]
        snapshot = json.loads(json.dumps(entry.snapshot))
        self.stop(owner)
        after = self.request("GET",path,query={"token":[tokens[actor]]})
        self.assertNotEqual(after["worker"],owner)
        for field in ("board","players","pot","turn","hand","version"):
            self.assertEqual(committed[field],after[field])
        self.assertEqual(snapshot,entry.snapshot)
        self.assertEqual(self.nodes[after["worker"]][0].app.tables[room["id"]].snapshot(),snapshot)
        duplicate = self.request("POST",path+"/action",payload)
        self.assertEqual(duplicate["version"],after["version"])
        self.assertEqual(duplicate["pot"],after["pot"])
        self.assertEqual(self.g.metrics["failovers"],1)
        self.assertEqual(self.g.metrics["replica_reads"],1)
        self.assertGreater(self.g.metrics["degraded_commits"],0)

    def test_balanced_placement_and_no_snapshot_leak(self):
        a,b = [self.request("POST","/api/tables",{"name":str(i),"variant":"omaha"}) for i in range(2)]
        self.assertNotEqual(a["worker"],b["worker"])
        from server import APIError
        with self.assertRaises(APIError):
            self.g.dispatch("GET","/internal/replica/"+a["id"],{}, {})
        self.assertNotIn("snapshot", a)

    def test_migration_keeps_table_and_private_cards(self):
        self.g.admin_token = "test"
        room = self.request("POST","/api/tables",{"name":"migration","variant":"competition"})
        path = "/api/tables/"+room["id"]
        tokens = [self.request("POST",path+"/join",{"name":str(i)})["token"] for i in range(2)]
        self.request("POST",path+"/start",{"token":tokens[0]})
        before = self.request("GET",path,query={"token":[tokens[0]]})
        from server import APIError
        with self.assertRaises(APIError):
            self.g.dispatch("POST","/api/admin/migrate",{},{"table":room["id"],"worker":1-before["worker"]})
        self.request("POST","/api/admin/migrate",{"admin_token":"test","table":room["id"],"worker":1-before["worker"]})
        after = self.request("GET",path,query={"token":[tokens[0]]})
        self.assertNotEqual(before["worker"],after["worker"])
        for field in ("players","board","pot","turn","version","hand","id"):
            self.assertEqual(before[field],after[field])
        self.assertEqual(self.g.metrics["migrations"],1)

    def test_gateway_restart_with_journal(self):
        with tempfile.TemporaryDirectory() as temp:
            db = str(Path(temp)/"state.sqlite")
            self.g = Gateway(self.g.workers,journal=db)
            room = self.request("POST","/api/tables",{"name":"durable","variant":"holdem"})
            path = "/api/tables/"+room["id"]
            tokens = [self.request("POST",path+"/join",{"name":str(i)})["token"] for i in range(2)]
            self.request("POST",path+"/start",{"token":tokens[0]})
            before = self.request("GET",path,query={"token":[tokens[0]]})
            urls = self.g.workers[:]
            self.g.close()
            self.stop(before["worker"])
            self.g = Gateway(urls,journal=db)
            try:
                after = self.request("GET",path,query={"token":[tokens[0]]})
                for field in ("players","board","pot","turn","version","hand"):
                    self.assertEqual(before[field],after[field])
                self.assertNotEqual(before["worker"],after["worker"])
            finally: self.g.close()

    def test_sse_only_sends_seat_view(self):
        room = self.request("POST","/api/tables",{"name":"stream","variant":"holdem"})
        path = "/api/tables/"+room["id"]
        tokens = [self.request("POST",path+"/join",{"name":str(i)})["token"] for i in range(2)]
        self.request("POST",path+"/start",{"token":tokens[0]})
        gateway = ThreadingHTTPServer(("127.0.0.1",0),Handler)
        gateway.app = self.g
        th = threading.Thread(target=gateway.serve_forever,daemon=True)
        th.start()
        try:
            url = "http://127.0.0.1:"+str(gateway.server_port)+"/api/stream/"+room["id"]+"?token="+tokens[0]
            with urllib.request.urlopen(url,timeout=3) as response:
                self.assertEqual(response.headers.get("Content-Type"),"text/event-stream")
                event = json.loads(response.readline().decode().removeprefix("data: "))
                self.assertEqual(len(event["players"][0]["hole"]),2)
                self.assertEqual(event["players"][1]["hole"],[])
                self.assertNotIn("snapshot",event)
        finally:
            gateway.shutdown()
            gateway.server_close()
            th.join()

    def test_uncertain_mutation_rolls_back_before_retry(self):
        from server import APIError
        room = self.request("POST","/api/tables",{"name":"retry","variant":"holdem"})
        path = "/api/tables/"+room["id"]
        tokens = [self.request("POST",path+"/join",{"name":str(i)})["token"] for i in range(2)]
        state = self.request("POST",path+"/start",{"token":tokens[0]})
        original = self.g.rpc
        dropped = False
        def unreliable(i, method, route, query=None, data=None):
            nonlocal dropped
            result = original(i, method, route, query, data)
            if route.startswith("/internal/execute/") and data["action"]=="action" and not dropped:
                dropped = True
                raise APIError(503,"simulated lost worker response")
            return result
        self.g.rpc = unreliable
        after = self.request("POST",path+"/action",{"token":tokens[state["turn"]],
                            "action":"call","request_id":"retry","hand":state["hand"]})
        self.assertTrue(dropped)
        self.assertEqual(after["version"],state["version"]+1)
        self.assertEqual(after["pot"],20)
        self.assertEqual(self.g.metrics["failovers"],1)


if __name__ == "__main__":
    unittest.main()
