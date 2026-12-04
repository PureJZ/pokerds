import copy
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from server import Worker,Handler,APIError
from quorum_server import QuorumGateway
from etcd_store import StoreUnavailable


class FakeStore:
    """In-memory linearizable CAS test double, not a Raft implementation."""
    def __init__(self):
        self.values={}
        self.lock=threading.Lock()
        self.revision=0
        self.available=True
    def get(self,key):
        with self.lock:
            if not self.available:raise StoreUnavailable("partition")
            return copy.deepcopy(self.values.get(key,(None,0)))
    def list(self):
        with self.lock:
            if not self.available:raise StoreUnavailable("partition")
            return copy.deepcopy(list(self.values.values()))
    def cas(self,key,revision,value):
        with self.lock:
            if not self.available:raise StoreUnavailable("partition")
            if self.values.get(key,(None,0))[1]!=revision:return False
            self.revision+=1
            self.values[key]=(copy.deepcopy(value),self.revision)
            return True


class QuorumTests(unittest.TestCase):
    def setUp(self):
        self.worker=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        self.worker.app=Worker()
        self.thread=threading.Thread(target=self.worker.serve_forever,daemon=True)
        self.thread.start()
        self.store=FakeStore()
        urls=["http://127.0.0.1:"+str(self.worker.server_port)]
        self.a=QuorumGateway(urls,self.store)
        self.b=QuorumGateway(urls,self.store)
    def tearDown(self):
        self.worker.shutdown();self.worker.server_close();self.thread.join()
    def call(self,g,method,path,data=None,query=None):
        code,body=g.dispatch(method,path,query or {},data or {})
        self.assertLess(code,300,body)
        return body
    def test_multiple_gateways_and_quorum_loss(self):
        room=self.call(self.a,"POST","/api/tables",{"name":"quorum","variant":"holdem"})
        path="/api/tables/"+room["id"]
        a=self.call(self.a,"POST",path+"/join",{"name":"a"})["token"]
        b=self.call(self.b,"POST",path+"/join",{"name":"b"})["token"]
        state=self.call(self.b,"POST",path+"/start",{"token":a})
        payload={"token":[a,b][state["turn"]],"action":"call","request_id":"once",
                 "hand":state["hand"],"turn_serial":state["turn_serial"]}
        result=self.call(self.a,"POST",path+"/action",payload)
        duplicate=self.call(self.b,"POST",path+"/action",payload)
        self.assertEqual(duplicate["version"],result["version"])
        self.assertEqual(duplicate["pot"],20)
        self.assertEqual(self.worker.app.tables,{})
        self.store.available=False
        with self.assertRaises(APIError) as e:self.call(self.b,"GET",path)
        self.assertEqual(e.exception.status,503)
        self.store.available=True
        self.assertEqual(self.call(self.b,"GET",path)["version"],result["version"])

    def test_receipts_cross_gateway(self):
        payload={"name":"stable","variant":"holdem","request_id":"create-unique"}
        first=self.call(self.a,"POST","/api/tables",payload)
        second=self.call(self.b,"POST","/api/tables",payload)
        self.assertEqual(first["id"],second["id"])
        path="/api/tables/"+first["id"]
        join={"name":"alice","request_id":"join-unique"}
        a=self.call(self.a,"POST",path+"/join",join)
        b=self.call(self.b,"POST",path+"/join",join)
        self.assertEqual(a["token"],b["token"])
        self.assertEqual(len(b["state"]["players"]),1)
        with self.assertRaises(APIError):
            self.b.dispatch("POST",path+"/join",{},dict(join,name="changed"))

    def test_uncertain_commit_receipt(self):
        room=self.call(self.a,"POST","/api/tables",{"name":"ambiguous","variant":"holdem"})
        path="/api/tables/"+room["id"]
        cas=self.store.cas
        def lost_reply(*args):
            cas(*args)
            raise StoreUnavailable("response lost")
        self.store.cas=lost_reply
        result=self.call(self.a,"POST",path+"/join",{"name":"a","request_id":"lost-join"})
        self.store.cas=cas
        again=self.call(self.b,"POST",path+"/join",{"name":"a","request_id":"lost-join"})
        self.assertEqual(result["token"],again["token"])
        self.assertEqual(len(again["state"]["players"]),1)

    def test_read_only_admin(self):
        self.a.admin_token="admin-test"
        with self.assertRaises(APIError) as e:
            self.a.dispatch("POST","/api/admin/status",{},{"admin_token":"wrong"})
        self.assertEqual(e.exception.status,403)
        room=self.call(self.a,"POST","/api/tables",{"name":"private","variant":"holdem","unlisted":True})
        data=self.call(self.a,"POST","/api/admin/status",{"admin_token":"admin-test"})
        self.assertTrue(data["read_only"])
        self.assertEqual(data["tables"][0]["id"],room["id"])
        self.assertNotIn("snapshot",data["tables"][0])
        self.assertNotIn("password_hash",data["tables"][0])
        with self.assertRaises(APIError) as e:
            self.a.dispatch("POST","/api/admin/migrate",{},{"admin_token":"admin-test","table":room["id"],"worker":0})
        self.assertEqual(e.exception.status,405)

    def test_bot_turn_committed_by_either_gateway(self):
        import time
        room=self.call(self.a,"POST","/api/tables",{"name":"practice","variant":"holdem",
            "rules":{"seats":2,"bot_count":1,"turn_seconds":0}})
        path="/api/tables/"+room["id"]
        human=self.call(self.b,"POST",path+"/join",{"name":"Human"})["token"]
        state=self.call(self.a,"POST",path+"/start",{"token":human})
        self.assertTrue(state["players"][state["turn"]]["bot"])
        self.assertEqual(state["players"][state["turn"]]["hole"],[])
        time.sleep(1)
        after=self.call(self.b,"GET",path)
        self.assertEqual(after["version"],state["version"]+1)
        self.assertEqual(after["turn"],1)
        self.assertEqual(self.call(self.a,"GET",path)["version"],after["version"])
        self.assertEqual(sum(p["chips"] for p in after["players"])+after["pot"],2000)

    def test_concurrent_cas_one_commit(self):
        room=self.call(self.a,"POST","/api/tables",{"name":"race","variant":"holdem"})
        ident=room["id"]
        record,rev=self.store.get(ident)
        barrier=threading.Barrier(2)
        def race(g,name):
            barrier.wait()
            try:return g.apply(ident,"join",{"name":name},record,rev)[0]
            except APIError as e:return e.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            x=pool.submit(race,self.a,"alice");y=pool.submit(race,self.b,"bob")
            self.assertEqual(sorted([x.result(),y.result()]),[201,409])
        self.assertEqual(len(self.store.get(ident)[0]["snapshot"]["players"]),1)


if __name__=="__main__":unittest.main()
