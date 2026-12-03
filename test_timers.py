import time
import unittest
from poker import Table

class TimerTests(unittest.TestCase):
    def test_expired_turn_survives_restore_and_is_once(self):
        t=Table("x","clock","holdem",{"turn_seconds":10})
        a,b=t.join("a"),t.join("b")
        t.start(a)
        serial=t.turn_serial
        self.assertFalse(t.expire(serial))
        t.turn_deadline=time.time()-1
        t=Table.restore(t.snapshot())
        self.assertTrue(t.expire(serial))
        self.assertEqual(t.street,"finished")
        self.assertFalse(t.expire(serial))
        self.assertTrue(t.history[-1]["timed_out"])
        frames=t.hand_archive[-1]["frames"]
        self.assertEqual(frames[0]["label"],"deal")
        self.assertEqual(frames[-1]["label"],"timeout: fold")
        self.assertNotIn("hole",frames[0]["players"][0])

    def test_clock_resets_only_on_game_action(self):
        t=Table("x","clock","holdem",{"turn_seconds":10})
        a,b=t.join("a"),t.join("b")
        t.start(a)
        serial=t.turn_serial
        t.player_control(a,"chat","hi")
        self.assertEqual(t.turn_serial,serial)
        t.act([a,b][t.turn],"call",request_id="a",hand=t.hand)
        self.assertGreater(t.turn_serial,serial)
        self.assertFalse(t.expire(serial))

if __name__=="__main__":unittest.main()
