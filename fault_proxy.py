"""Controlled HTTP fault proxy for isolated lab tests, never a public service."""
import http.client
import json
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit


class FaultProxy:
    def __init__(self,target):
        self.target=urlsplit(target)
        self.lock=threading.Lock()
        self.rules=[]
        self.log=[]
        proxy=self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_): pass
            def do_GET(self): self.forward()
            def do_POST(self): self.forward()

            def forward(self):
                body=self.rfile.read(int(self.headers.get("Content-Length","0")))
                action=proxy.take(self.command,self.path,body)
                mode=action.get("mode","pass")
                if mode=="partition":
                    self.send_error(503,"Injected partition")
                    return
                if mode=="delay":time.sleep(action.get("seconds",.1))
                try:
                    code,headers,data=self.request_target(body)
                    if mode=="duplicate":
                        code,headers,data=self.request_target(body)
                    if mode=="drop_response":
                        self.close_connection=True
                        return
                    self.send_response(code)
                    self.send_header("Content-Type",headers.get("Content-Type","application/json"))
                    self.send_header("Content-Length",str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    self.close_connection=True

            def request_target(self,body):
                conn=http.client.HTTPConnection(proxy.target.hostname,proxy.target.port,timeout=4)
                try:
                    headers={"Content-Type":"application/json"}
                    if self.headers.get("X-PokerDS-Worker-Key"):
                        headers["X-PokerDS-Worker-Key"]=self.headers["X-PokerDS-Worker-Key"]
                    conn.request(self.command,self.path,body=body,headers=headers)
                    res=conn.getresponse()
                    return res.status,dict(res.getheaders()),res.read()
                finally:conn.close()

        self.server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        self.url="http://127.0.0.1:"+str(self.server.server_port)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()

    def inject(self,mode,path="",action=None,count=1,seconds=.1):
        if mode not in ("partition","delay","duplicate","drop_response"):raise ValueError("Unknown fault")
        with self.lock:self.rules.append(dict(mode=mode,path=path,action=action,count=count,seconds=seconds))

    def take(self,method,path,body):
        try: action=json.loads(body).get("action")
        except (ValueError,AttributeError):action=None
        with self.lock:
            for rule in self.rules:
                if rule["count"]==0 or not path.startswith(rule["path"]) or (rule["action"] and rule["action"]!=action):continue
                if rule["count"]>0:rule["count"]-=1
                self.log.append(dict(method=method,path=path,mode=rule["mode"]))
                return dict(rule)
        return {}

    def heal(self):
        with self.lock:self.rules.clear()

    def close(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
