import threading
import unittest
from http.server import ThreadingHTTPServer
from server import Gateway,Worker,Handler,APIError,Unreachable


class ClusterBase(unittest.TestCase):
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


class ClusterTests(ClusterBase):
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


class BackupGatewayTests(ClusterBase):
    """Primary + standby gateway pair talking over real HTTP."""
    def setUp(self):
        super().setUp()
        self.gateways=[]

    def tearDown(self):
        for node,thread in self.gateways:
            if thread.is_alive():node.shutdown()
            node.server_close()
            thread.join()
        super().tearDown()

    def serve(self,gateway):
        node=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        node.app=gateway
        thread=threading.Thread(target=node.serve_forever,daemon=True)
        thread.start()
        self.gateways.append((node,thread))
        return node

    def pair(self,replicas=1):
        # Ports are only known after binding, so create the servers first.
        standby=Gateway(self.urls,replicas,standby=True,peer="http://127.0.0.1:1",fail_after=2)
        sn=self.serve(standby)
        standby.peer=None
        primary=Gateway(self.urls,replicas,peer=f"http://127.0.0.1:{sn.server_port}")
        pn=self.serve(primary)
        standby.peer=f"http://127.0.0.1:{pn.server_port}"
        primary.full_sync()
        return primary,standby,pn

    def kill(self,node):
        node.shutdown()
        node.server_close()

    def test_standby_takes_over_hand(self):
        primary,standby,pn=self.pair()
        path,tokens,before=self.make_hand(primary)
        self.assertTrue(standby.synced)
        with self.assertRaises(APIError) as e:self.call(standby,"GET",path)
        self.assertEqual(e.exception.status,503)
        self.kill(pn)
        standby.watch_peer();self.assertFalse(standby.active)
        standby.watch_peer();self.assertTrue(standby.active)
        self.assertEqual(standby.epoch,2)
        after=self.call(standby,"GET",path,query={"token":[tokens[0]]})
        for key in ("version","board","players","pot","turn"):
            self.assertEqual(before[key],after[key])
        data=dict(token=tokens[after["turn"]],action="call",request_id="x",hand=after["hand"])
        result=self.call(standby,"POST",path+"/action",data)
        self.assertEqual(sum(p["chips"] for p in result["players"])+result["pot"],2000)

    def test_standby_takes_over_without_mirror(self):
        # Directory alone survives; the worker still has the table.
        primary,standby,pn=self.pair(replicas=0)
        path,tokens,before=self.make_hand(primary)
        self.kill(pn)
        standby.watch_peer();standby.watch_peer()
        after=self.call(standby,"GET",path,query={"token":[tokens[0]]})
        self.assertEqual(before["version"],after["version"])
        self.assertEqual(before["worker"],after["worker"])

    def test_unreplicated_commit_is_rolled_back(self):
        # Primary commits on the worker but dies before replicating: the standby must
        # serve the acknowledged state, not the worker's uncertain one.
        primary,standby,pn=self.pair()
        path,tokens,state=self.make_hand(primary)
        primary.peer_ok=False
        data=dict(token=tokens[state["turn"]],action="call",request_id="u",hand=state["hand"])
        self.call(primary,"POST",path+"/action",data)
        self.kill(pn)
        standby.watch_peer();standby.watch_peer()
        after=self.call(standby,"GET",path,query={"token":[tokens[0]]})
        self.assertEqual(after["version"],state["version"])
        self.assertEqual(after["pot"],state["pot"])

    def test_old_primary_is_fenced(self):
        primary,standby,pn=self.pair()
        path,tokens,state=self.make_hand(primary)
        standby.promote()                     # partition: both think they are active
        self.call(standby,"GET",path,query={"token":[tokens[0]]})
        with self.assertRaises(APIError) as e:self.call(primary,"GET",path)
        self.assertEqual(e.exception.status,503)
        self.assertFalse(primary.active)

    def test_standby_does_not_promote_before_sync(self):
        standby=Gateway(self.urls,1,standby=True,peer="http://127.0.0.1:1",fail_after=1)
        standby.watch_peer();standby.watch_peer()
        self.assertFalse(standby.active)

    def test_revived_primary_resyncs_as_standby(self):
        primary,standby,pn=self.pair()
        path,tokens,_=self.make_hand(primary)
        self.kill(pn)
        standby.watch_peer();standby.watch_peer()
        # old primary comes back empty, as a standby of the new active gateway
        sn=self.gateways[0][0]
        revived=Gateway(self.urls,1,standby=True,peer=f"http://127.0.0.1:{sn.server_port}")
        rn=self.serve(revived)
        standby.peer=f"http://127.0.0.1:{rn.server_port}"
        standby.full_sync()
        self.assertTrue(revived.synced)
        self.assertIn(path.rsplit("/",1)[1],revived.entries)
        self.assertEqual(revived.epoch,standby.epoch)


if __name__=="__main__":unittest.main()
