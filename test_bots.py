import time
import unittest
from poker import Table


class BotTests(unittest.TestCase):
    def test_bots_timer_off_and_privacy(self):
        for variant in ("holdem","omaha","competition","doubleboard","shortdeck"):
            with self.subTest(variant=variant):
                t=Table("x","practice",variant,{"seats":3,"bot_count":2,"turn_seconds":0})
                t.populate_bots()
                human=t.join("human")
                t.start(human)
                for _ in range(100):
                    if t.street=="finished":break
                    i=t.turn
                    before=t.version
                    if t.players[i].get("bot"):
                        self.assertIsNotNone(t.turn_deadline)
                        self.assertEqual(t.view(human)["players"][i]["hole"],[])
                        t.turn_deadline=time.time()-1
                        serial=t.turn_serial
                        t=Table.restore(t.snapshot())
                        self.assertTrue(t.expire(serial))
                        self.assertFalse(t.expire(serial))
                    else:
                        self.assertIsNone(t.turn_deadline)
                        action=t.street if t.street in ("discard","reveal") else "call" if t.bet>t.players[i]["street_paid"] else "check"
                        t.act(human,action,0,"human-"+str(t.version),t.hand)
                    self.assertEqual(t.version,before+1)
                    self.assertEqual(sum(p["chips"] for p in t.players)+(sum(p["paid"] for p in t.players) if t.street!="finished" else 0),3000)
                self.assertEqual(t.street,"finished")
                self.assertEqual(sum(p["chips"] for p in t.players),3000)
                self.assertEqual(sum(p["bot"] for p in t.view()["players"]),2)

    def test_invalid_bot_count(self):
        for value in (-1,3,True):
            with self.assertRaises(ValueError):Table("x","bad","holdem",{"seats":3,"bot_count":value})


if __name__=="__main__":unittest.main()
