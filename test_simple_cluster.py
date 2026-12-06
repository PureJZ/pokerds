import threading
import unittest
from http.server import ThreadingHTTPServer
from server import Gateway,Worker,Handler,APIError,Unreachable


class ClusterTests(unittest.TestCase):
    def setUp(self):
        self.nodes=[]
        for _ in range(2):
            node=ThreadingHTTPServer(("127.0.0.1",0),Handler)
            node.app=Worker()
            thread=threading.Thread(target=node.serve_forever,daemon=True)
            thread.start()
            self.nodes.append((node,thread))
        self.urls=[f"http://127.0.0.1:{n.server_port}" for n,_ in self.nodes]

    def tearDown(self):
        for node,thread in self.nodes:
            if thread.is_alive():node.shutdown()
            node.server_close()
            thread.join()

    def call(self,g,method,path,data=None,query=None):
        return g.dispatch(method,path,query or {},data or {})[1]

    def make_hand(self,g):
        room=self.call(g,"POST","/api/tables",{"name":"test","variant":"holdem"})
        path="/api/tables/"+room["id"]
        tokens=[self.call(g,"POST",path+"/join",{"name":str(i)})["token"] for i in range(2)]
        state=self.call(g,"POST",path+"/start",{"token":tokens[0]})
        return path,tokens,state

    def test_round_robin(self):
        g=Gateway(self.urls)
        rooms=[self.call(g,"POST","/api/tables",{"name":str(i),"variant":"holdem"}) for i in range(4)]
        self.assertEqual([r["worker"] for r in rooms],[0,1,0,1])
        self.assertEqual([len(n.app.tables) for n,_ in self.nodes],[2,2])

    def test_mirror_recovers_hand(self):
        g=Gateway(self.urls,1)
        path,tokens,before=self.make_hand(g)
        owner=before["worker"]
        self.nodes[owner][0].shutdown()
        self.nodes[owner][0].server_close()
        after=self.call(g,"GET",path,query={"token":[tokens[0]]})
        self.assertNotEqual(after["worker"],owner)
        for key in ("version","board","players","pot","turn"):
            self.assertEqual(before[key],after[key])
        data=dict(token=tokens[after["turn"]],action="call",request_id="once",hand=after["hand"])
        result=self.call(g,"POST",path+"/action",data)
        duplicate=self.call(g,"POST",path+"/action",data)
        self.assertEqual(result["version"],duplicate["version"])
        self.assertEqual(sum(p["chips"] for p in result["players"])+result["pot"],2000)

    def test_no_mirror_no_recovery(self):
        g=Gateway(self.urls,0)
        path,_,state=self.make_hand(g)
        self.assertIsNone(g.entries[path.rsplit("/",1)[1]].snapshot)
        owner=state["worker"]
        self.nodes[owner][0].shutdown()
        self.nodes[owner][0].server_close()
        with self.assertRaises(APIError) as e:self.call(g,"GET",path)
        self.assertEqual(e.exception.status,503)

    def test_lost_response_rolls_back_before_retry(self):
        g=Gateway(self.urls,1)
        path,tokens,state=self.make_hand(g)
        owner=state["worker"]
        rpc=g.rpc
        def lose_reply(worker,route,data=None):
            reply=rpc(worker,route,data)
            if worker==owner and route.endswith("/action"):
                raise Unreachable()
            return reply
        g.rpc=lose_reply
        data=dict(token=tokens[state["turn"]],action="call",request_id="uncertain",hand=state["hand"])
        after=self.call(g,"POST",path+"/action",data)
        self.assertNotEqual(after["worker"],owner)
        self.assertEqual(after["version"],state["version"]+1)
        self.assertEqual(after["pot"],20)
        self.assertEqual(sum(p["chips"] for p in after["players"])+after["pot"],2000)

    def test_unlisted(self):
        g=Gateway(self.urls)
        self.call(g,"POST","/api/tables",{"name":"private","variant":"holdem","unlisted":True})
        self.assertEqual(self.call(g,"GET","/api/tables")["tables"],[])


if __name__=="__main__":unittest.main()
