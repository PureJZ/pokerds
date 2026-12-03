import unittest
from server import Gateway, Entry
from poker import Table

class PlacementTests(unittest.TestCase):
    def test_weighted_prefers_lower_activity(self):
        g=Gateway(["a","b"],policy="weighted")
        self.assertEqual(g.place([{"id":0,"tables":1,"activity":100},{"id":1,"tables":4,"activity":0}]),1)

    def test_two_choice(self):
        g=Gateway(["a","b"],policy="two-choice")
        self.assertEqual(g.place([{"id":0,"tables":1,"activity":100},{"id":1,"tables":4,"activity":0}]),1)

    def test_rebalance_chooses_improving_migration(self):
        g=Gateway(["a","b"])
        for i in range(8):
            ident="0-"+str(i).zfill(16)
            g.entries[ident]=Entry(0,Table(ident,"test","holdem").snapshot())
        g.health=lambda:[{"id":0,"tables":8,"activity":0,"online":True},{"id":1,"tables":0,"activity":0,"online":True}]
        def migrate(ident,target):
            g.entries[ident].owner=target
            return {"id":ident,"worker":target}
        g.migrate=migrate
        self.assertTrue(g.rebalance()["migrated"])
        self.assertEqual(sum(e.owner==1 for e in g.entries.values()),1)

if __name__=="__main__":unittest.main()
