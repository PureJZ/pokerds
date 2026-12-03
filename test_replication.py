import copy
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from poker import Table
from replication import Replica,event,digest
from server import Worker,APIError


class ReplicationTests(unittest.TestCase):
    def setUp(self):
        self.table=Table("0-0123456789abcdef","test","competition")
        self.before=self.table.snapshot()
        self.token=self.table.join("alice")
        self.after=self.table.snapshot()

    def test_exact_replay_and_duplicates(self):
        replica=Replica(self.before)
        record=event(self.before,self.after)
        replica.append(record)
        replica.append(record)
        self.assertEqual(len(replica.records),1)
        self.assertEqual(replica.replay(),self.after)
        old=self.table.snapshot()
        self.table.join("bob")
        replica.append(event(old,self.table.snapshot()))
        self.assertEqual(replica.replay(),self.table.snapshot())

    def test_reject_corruption_or_gap(self):
        replica=Replica(self.before)
        record=event(self.before,self.after)
        bad=copy.deepcopy(record)
        bad["changes"]["players"][0]["chips"]=999999
        with self.assertRaises(ValueError): replica.append(bad)
        old=self.table.snapshot()
        self.table.join("bob")
        with self.assertRaises(ValueError): replica.append(event(old,self.table.snapshot()))
        self.assertEqual(replica.current,self.before)
        replica.append(record)
        self.assertEqual(digest(replica.replay()),digest(self.after))

    def test_worker_requires_checkpoint(self):
        w=Worker()
        ident=self.table.id
        route="/internal/delta/"+ident
        record=event(self.before,self.after)
        with self.assertRaises(APIError): w.dispatch("POST",route,{},{"record":record})
        w.dispatch("POST","/internal/replica/"+ident,{},{"snapshot":self.before})
        w.dispatch("POST",route,{},{"record":record})
        result=w.dispatch("GET","/internal/replica/"+ident,{}, {})[1]
        self.assertEqual(result,self.after)

    def test_independent_tables_can_overlap(self):
        worker=Worker("table")
        ids=["0-0000000000000001","0-0000000000000002"]
        for ident in ids:
            worker.dispatch("POST","/api/tables",{},{"id":ident,"name":ident,"variant":"holdem"})
        # Hold table A's lock while checking that table B is still responsive.
        with worker.table_locks[ids[0]]:
            with ThreadPoolExecutor(max_workers=1) as pool:
                result=pool.submit(worker.dispatch,"GET","/api/tables/"+ids[1],{},{}).result(timeout=2)
                self.assertEqual(result[0],200)


if __name__=="__main__":unittest.main()
