import json
import threading
import unittest
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
from server import Gateway,Worker,Handler,APIError
from poker import Table


class AdminTests(unittest.TestCase):
    def test_worker_authentication(self):
        worker=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        worker.app=Worker(shared_secret="test-secret")
        th=threading.Thread(target=worker.serve_forever,daemon=True)
        th.start()
        try:
            url="http://127.0.0.1:"+str(worker.server_port)
            with self.assertRaises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(url+"/health")
            self.assertEqual(err.exception.code,403)
            g=Gateway([url],shared_secret="test-secret")
            self.assertTrue(g.health()[0]["online"])
            self.assertEqual(g.dispatch("POST","/api/tables",{},{"name":"secure","variant":"holdem"})[0],201)
        finally:
            worker.shutdown();worker.server_close();th.join()

    def test_admin_requires_secret(self):
        g=Gateway([],admin_token="test")
        with self.assertRaises(APIError):
            g.dispatch("POST","/api/admin/status",{}, {})
        code,data=g.dispatch("POST","/api/admin/status",{}, {"admin_token":"test"})
        self.assertEqual(code,200)
        self.assertEqual(data["tables"],[])

    def test_stale_turn_and_reserved_ids(self):
        t=Table("x","test","holdem")
        a,b=t.join("a"),t.join("b")
        t.start(a)
        with self.assertRaises(ValueError):
            t.act([a,b][t.turn],"call",request_id="timeout-1",hand=t.hand)
        with self.assertRaises(ValueError):
            t.act([a,b][t.turn],"call",request_id="client",hand=t.hand,turn_serial=t.turn_serial-1)

if __name__=="__main__":unittest.main()
