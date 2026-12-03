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
        # The identical CAS transaction may be sent to another endpoint: its
        # revision predicate prevents a second commit. A false result after an
        # ambiguous transport failure still requires receipt reconciliation.
        uncertain=False
        for endpoint in self.endpoints:
            req=urllib.request.Request(endpoint+path,data=json.dumps(data).encode(),
                    headers={"Content-Type":"application/json"})
            try:
                with urllib.request.urlopen(req,timeout=2) as res:
                    body=json.load(res)
                    if "error" in body:raise StoreUnavailable(body["error"])
                    if write and uncertain and not body.get("succeeded",False):
                        raise StoreUnavailable("Previous CAS outcome unknown")
                    return body
            except (OSError,ValueError,StoreUnavailable) as exc:
                if write:uncertain=True
        raise StoreUnavailable("etcd transaction outcome unknown" if write else "No reachable etcd quorum")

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
