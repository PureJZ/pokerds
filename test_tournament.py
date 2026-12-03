import random
import threading
import unittest
from http.server import ThreadingHTTPServer
from server import Gateway,Worker,Handler,APIError
from tournament import groups


class TournamentTests(unittest.TestCase):
    def test_balanced_groups(self):
        for n in range(2,101):
            for size in range(3,10):
                g=groups(list(range(n)),size,random.Random(1))
                self.assertEqual(sorted(x for part in g for x in part),list(range(n)))
                self.assertTrue(all(2<=len(part)<=size for part in g))

    def test_admin_seed_only(self):
        worker=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        worker.app=Worker()
        th=threading.Thread(target=worker.serve_forever,daemon=True)
        th.start()
        try:
            g=Gateway(["http://127.0.0.1:"+str(worker.server_port)],admin_token="test")
            seed=[{"name":"a","chips":120},{"name":"b","chips":80}]
            with self.assertRaises(APIError):g.dispatch("POST","/api/tables",{},{"_tournament_seed":seed})
            with self.assertRaises(APIError):g.dispatch("POST","/api/admin/tournament-table",{},{"players":seed})
            code,room=g.dispatch("POST","/api/admin/tournament-table",{},{"admin_token":"test","name":"round","players":seed})
            self.assertEqual(code,201)
            self.assertEqual(len(room["tokens"]),2)
            self.assertEqual(g.dispatch("GET","/api/tables",{}, {})[1]["tables"],[])
            state=g.dispatch("GET","/api/tables/"+room["id"],{}, {})[1]
            self.assertEqual([p["chips"] for p in state["players"]],[120,80])
            self.assertNotIn("tokens",state)
        finally:
            worker.shutdown();worker.server_close();th.join()


if __name__=="__main__":unittest.main()
