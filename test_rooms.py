import unittest
from poker import Table
from server import Gateway,Entry

class RoomTests(unittest.TestCase):
    def test_password_and_visibility(self):
        t=Table("x","private","holdem",password="secret")
        with self.assertRaises(ValueError): t.join("bad","wrong")
        token=t.join("good","secret")
        self.assertTrue(t.summary()["unlisted"])
        self.assertTrue(t.summary()["locked"])
        self.assertNotIn("password_hash",t.view(token))
        restored=Table.restore(t.snapshot())
        self.assertEqual(restored.seat(token),0)
        self.assertIsNotNone(restored.join("second","secret"))
        g=Gateway(["x"])
        g.entries[t.id]=Entry(0,t.snapshot())
        self.assertEqual(g.dispatch("GET","/api/tables",{}, {})[1]["tables"],[])

    def test_controls_and_history(self):
        t=Table("x","test","holdem")
        a,b=t.join("a"),t.join("b")
        t.player_control(a,"chat","hi")
        self.assertEqual(t.view()["chat"],[{"name":"a","text":"hi"}])
        t.player_control(a,"sitout")
        with self.assertRaises(ValueError):t.start(b)
        t.player_control(a,"sitout")
        t.start(a)
        with self.assertRaises(ValueError):t.player_control(a,"leave")
        t.act([a,b][t.turn],"fold",request_id="fold",hand=t.hand)
        self.assertEqual(t.hand_archive[-1]["actions"][-1]["action"],"fold")
        t.player_control(a,"leave")
        self.assertEqual(t.view(a)["seat"],None)
        self.assertEqual(len(t.players),1)
        t.players[0]["chips"]=0
        t.player_control(b,"rebuy")
        self.assertEqual(t.players[0]["chips"],1000)
        self.assertEqual(Table.restore(t.snapshot()).snapshot(),t.snapshot())

if __name__=="__main__":unittest.main()
