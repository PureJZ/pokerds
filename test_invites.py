import threading
import unittest
import urllib.request
import json
from http.server import ThreadingHTTPServer
from server import Gateway, Handler, public_origin


class InviteTests(unittest.TestCase):
    def test_origin_validation(self):
        self.assertEqual(public_origin("https://poker.example.org/"),"https://poker.example.org")
        self.assertEqual(public_origin("http://localhost:8888"),"http://localhost:8888")
        for url in ["ftp://example.org","https://example.org/path","https://example.org/?seat=x",
                    "https://user:pw@example.org","https://example.org/#secret","https://example.org:abc"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                public_origin(url)

    def test_direct_room_page_and_config(self):
        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        server.app=Gateway(["http://127.0.0.1:1"],public_url="https://poker.example.org")
        th=threading.Thread(target=server.serve_forever,daemon=True)
        th.start()
        try:
            base="http://127.0.0.1:"+str(server.server_port)
            with urllib.request.urlopen(base+"/table/0-0123456789abcdef",timeout=2) as response:
                self.assertIn(b"PokerDS",response.read())
                self.assertEqual(response.headers["Referrer-Policy"],"no-referrer")
            with urllib.request.urlopen(base+"/api/config",timeout=2) as response:
                self.assertEqual(json.load(response),{"public_url":"https://poker.example.org","retry_receipts":True})
        finally:
            server.shutdown()
            server.server_close()
            th.join()


if __name__=="__main__":unittest.main()
