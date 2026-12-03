import threading
import unittest
from http.server import ThreadingHTTPServer
from server import Gateway,Worker,Handler,APIError
from fault_proxy import FaultProxy


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.nodes=[]
        self.proxies=[]
        for _ in range(2):
            node=ThreadingHTTPServer(("127.0.0.1",0),Handler)
            node.app=Worker()
            th=threading.Thread(target=node.serve_forever,daemon=True)
            th.start()
            self.nodes.append((node,th))
            self.proxies.append(FaultProxy("http://127.0.0.1:"+str(node.server_port)))
        self.g=Gateway([p.url for p in self.proxies])
        room=self.call("POST","/api/tables",{"name":"fault","variant":"holdem"})
        self.path="/api/tables/"+room["id"]
        self.tokens=[self.call("POST",self.path+"/join",{"name":str(i)})["token"] for i in range(2)]
        self.state=self.call("POST",self.path+"/start",{"token":self.tokens[0]})
        self.owner=self.state["worker"]
        self.payload={"token":self.tokens[self.state["turn"]],"action":"call","request_id":"once",
                      "hand":self.state["hand"],"turn_serial":self.state["turn_serial"]}

    def call(self,method,path,data=None,query=None):
        code,body=self.g.dispatch(method,path,query or {},data or {})
        self.assertLess(code,300,body)
        return body

    def tearDown(self):
        for p in self.proxies:p.close()
        for node,th in self.nodes:node.shutdown();node.server_close();th.join()

    def assert_once(self,after):
        self.assertEqual(after["pot"],20)
        self.assertEqual(after["version"],self.state["version"]+1)
        self.assertEqual(sum(p["chips"] for p in after["players"])+after["pot"],2000)

    def test_duplicate_network_command(self):
        self.proxies[self.owner].inject("duplicate","/internal/execute/",action="action")
        after=self.call("POST",self.path+"/action",self.payload)
        self.assert_once(after)
        self.assertEqual(len(self.proxies[self.owner].log),1)

    def test_lost_response_and_healed_old_worker(self):
        self.proxies[self.owner].inject("drop_response","/internal/execute/",action="action")
        after=self.call("POST",self.path+"/action",self.payload)
        self.assert_once(after)
        self.assertNotEqual(after["worker"],self.owner)
        self.proxies[self.owner].heal()
        again=self.call("POST",self.path+"/action",self.payload)
        self.assertEqual(again["version"],after["version"])
        self.assertEqual(again["worker"],after["worker"])

    def test_primary_partition(self):
        self.proxies[self.owner].inject("partition",count=-1)
        after=self.call("POST",self.path+"/action",self.payload)
        self.assert_once(after)
        self.assertNotEqual(after["worker"],self.owner)
        self.assertEqual(self.g.metrics["failovers"],1)

    def test_delayed_replica(self):
        self.proxies[1-self.owner].inject("delay","/internal/delta/",seconds=.15)
        after=self.call("POST",self.path+"/action",self.payload)
        self.assert_once(after)
        self.assertEqual(after["replica_count"],1)

if __name__=="__main__":unittest.main()
