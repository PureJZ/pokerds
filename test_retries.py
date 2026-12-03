import unittest
import threading
import tempfile
from pathlib import Path
from http.server import ThreadingHTTPServer
from server import Gateway,Worker,Handler,APIError


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.nodes=[]
        for _ in range(2):
            n=ThreadingHTTPServer(("127.0.0.1",0),Handler)
            n.app=Worker()
            t=threading.Thread(target=n.serve_forever,daemon=True);t.start()
            self.nodes.append((n,t))
        self.urls=["http://127.0.0.1:"+str(n.server_port) for n,_ in self.nodes]
    def tearDown(self):
        for n,t in self.nodes:n.shutdown();n.server_close();t.join()
    def call(self,g,path,data):
        code,body=g.dispatch("POST",path,{},data)
        self.assertLess(code,300,body)
        return body

    def test_create_join_and_control_after_migration_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal=str(Path(tmp)/"state.sqlite")
            g=Gateway(self.urls,journal=journal)
            create={"name":"retry","variant":"holdem","request_id":"create-1"}
            room=self.call(g,"/api/tables",create)
            path="/api/tables/"+room["id"]
            self.assertEqual(self.call(g,"/api/tables",create)["id"],room["id"])
            join={"name":"Alice","request_id":"join-1"}
            a=self.call(g,path+"/join",join)
            self.assertEqual(self.call(g,path+"/join",join)["token"],a["token"])
            g.migrate(room["id"],1-room["worker"])
            self.assertEqual(self.call(g,path+"/join",join)["token"],a["token"])
            command={"token":a["token"],"command":"chat","message":"once","request_id":"chat-1"}
            self.call(g,path+"/control",command)
            g.close()
            g=Gateway(self.urls,journal=journal)
            try:
                self.assertEqual(self.call(g,"/api/tables",create)["id"],room["id"])
                self.assertEqual(self.call(g,path+"/join",join)["token"],a["token"])
                replay=self.call(g,path+"/control",command)
                self.assertEqual(len(replay["chat"]),1)
                self.assertEqual(len(replay["players"]),1)
                with self.assertRaises(APIError):
                    self.call(g,path+"/control",dict(command,message="changed"))
            finally:g.close()


if __name__=="__main__":unittest.main()
