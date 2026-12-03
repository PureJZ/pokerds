"""Minimal etcd v3 JSON gateway client: linearizable reads and atomic CAS."""
import base64
import json
import urllib.request
import urllib.error


class StoreUnavailable(Exception):pass


def b64(value):return base64.b64encode(value.encode()).decode()


def un64(value):return base64.b64decode(value).decode()


class EtcdStore:
    def __init__(self,endpoints,prefix="/pokerds/v1/"):
        self.endpoints=[x.rstrip("/") for x in endpoints]
        if not self.endpoints:raise ValueError("etcd endpoints required")
        self.prefix=prefix.rstrip("/")+"/"

    def call(self,path,data,write=False):
        # Reads may fail over safely. A failed write response is ambiguous:
        # never blindly resend a transaction or assume that it did not commit.
        for endpoint in self.endpoints:
            req=urllib.request.Request(endpoint+path,data=json.dumps(data).encode(),
                    headers={"Content-Type":"application/json"})
            try:
                with urllib.request.urlopen(req,timeout=2) as res:
                    body=json.load(res)
                    if "error" in body:raise StoreUnavailable(body["error"])
                    return body
            except (OSError,ValueError,StoreUnavailable) as exc:
                if write:raise StoreUnavailable("etcd transaction outcome unknown") from exc
        raise StoreUnavailable("No reachable etcd quorum")

    def decode(self,item):
        return json.loads(un64(item["value"])),int(item["mod_revision"])

    def get(self,ident):
        data=self.call("/v3/kv/range",{"key":b64(self.prefix+ident)})
        return self.decode(data["kvs"][0]) if data.get("kvs") else (None,0)

    def list(self):
        # Prefix ends in '/', so its exclusive successor is '0'.
        end=self.prefix[:-1]+"0"
        data=self.call("/v3/kv/range",{"key":b64(self.prefix),"range_end":b64(end)})
        return [self.decode(item) for item in data.get("kvs",[])]

    def cas(self,ident,revision,value):
        key=b64(self.prefix+ident)
        compare={"key":key,"target":"MOD","result":"EQUAL","mod_revision":str(revision)} if revision else {
            "key":key,"target":"VERSION","result":"EQUAL","version":"0"}
        put={"request_put":{"key":key,"value":b64(json.dumps(value,separators=(",",":")))}}
        response=self.call("/v3/kv/txn",{"compare":[compare],"success":[put],"failure":[]},write=True)
        return bool(response.get("succeeded",False))
