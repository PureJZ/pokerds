import unittest
from poker import Table, rank5, best_rank, hand_label, rules_for


class PokerTests(unittest.TestCase):
    def setUp(self):
        self.t = Table("0-0000000000000000", "test", "holdem")
        self.tokens = [self.t.join("Alice"), self.t.join("Bob")]
        self.t.start(self.tokens[0])

    def action(self, action, amount=None):
        t = self.t
        t.act(self.tokens[t.turn], action, amount, str(t.version), t.hand)

    def test_rankings(self):
        self.assertGreater(rank5(["As","Ks","Qs","Js","Ts"]), rank5(["Ah","Ad","Ac","As","Ks"]))
        self.assertEqual(rank5(["As","2h","3d","4c","5s"]), (4,5))
        self.assertNotEqual(best_rank(["2d","3c","4d","5c"],["As","Ks","Qs","Js","Ts"],"omaha"), (8,14))

    def test_cards_private(self):
        self.assertEqual(len(self.t.view(self.tokens[0])["players"][0]["hole"]),2)
        self.assertEqual(self.t.view(self.tokens[0])["players"][1]["hole"],[])
        self.assertEqual(self.t.view()["players"][0]["hole"],[])
        self.assertNotIn("deck",self.t.view())
        self.assertNotIn("token",self.t.view()["players"][0])

    def test_private_hand_labels(self):
        t=self.t
        t.players[0]["hole"]=["As","Ad"]
        t.players[1]["hole"]=["Ks","Kd"]
        self.assertEqual(t.view(self.tokens[0])["your_hand"],["Pocket pair (hole cards only)"])
        self.assertEqual(t.view()["your_hand"],[])
        self.assertNotIn("hand_label",t.view(self.tokens[0])["players"][1])
        t.board=["Ah","7c","2d"]
        self.assertEqual(t.view(self.tokens[0])["your_hand"],["Three of a kind"])
        self.assertEqual(t.view(self.tokens[1])["your_hand"],["One pair"])
        self.assertEqual(hand_label(["As","Ks"],["Qs","Js","Ts"],"holdem",rules_for("holdem")),"Royal flush")
        self.assertEqual(hand_label(["2d","3c","4d","5c"],["As","Ks","Qs","Js","Ts"],"omaha",rules_for("omaha")),"High card")
        self.assertEqual(hand_label(["Ah","Kh"],["Qh","Jh","9h"],"shortdeck",rules_for("shortdeck")),"Flush")
        d=Table("d","double","doubleboard")
        token=d.join("a")
        d.players[0]["hole"]=["As","Ad"]
        d.board=["Ah","7c","2d"];d.board2=["7h","7s","9c"]
        self.assertEqual(d.view(token)["your_hand"],["Three of a kind","Two pair"])

    def test_action_details_and_restore(self):
        i=self.t.turn
        self.action("call")
        record=self.t.view()["players"][i]["last_action"]
        self.assertEqual(record["action"],"call")
        self.assertEqual(record["paid"],5)
        self.assertEqual(record["street"],"preflop")
        self.assertEqual(Table.restore(self.t.snapshot()).view()["players"][i]["last_action"],record)
        self.assertNotIn("hole",record)
        self.action("check")
        self.assertEqual(self.t.view()["players"][i]["last_action"],record)

    def test_call_check_showdown(self):
        self.action("call")
        self.action("check")
        for _ in range(6): self.action("check")
        self.assertEqual(self.t.street,"finished")
        self.assertEqual(sum(p["chips"] for p in self.t.players),2000)

    def test_fold(self):
        i=self.t.turn
        self.action("fold")
        self.assertEqual(self.t.street,"finished")
        self.assertEqual(self.t.players[i]["chips"],995)
        self.assertEqual(sum(p["chips"] for p in self.t.players),2000)

    def test_idempotency(self):
        t=self.t
        token=self.tokens[t.turn]
        t.act(token,"call",request_id="a",hand=t.hand)
        version=t.version
        t.act(token,"call",request_id="a",hand=t.hand)
        self.assertEqual(t.version,version)

    def test_pineapple(self):
        t=Table("x","p","pineapple")
        tokens=[t.join("a"),t.join("b")]
        t.start(tokens[0])
        for a in ["call","check","check","check"]:
            t.act(tokens[t.turn],a,request_id=str(t.version),hand=t.hand)
        self.assertEqual(t.street,"discard")
        for _ in range(2):
            t.act(tokens[t.turn],"discard",0,str(t.version),t.hand)
        self.assertEqual(t.street,"turn")
        self.assertTrue(all(len(p["hole"])==2 for p in t.players))

    def test_short_all_in_side_pot(self):
        t=Table("x","three","holdem")
        tokens=[t.join(str(i)) for i in range(3)]
        t.players[0]["chips"]=50
        t.start(tokens[0])
        t.act(tokens[t.turn],"raise",50,"a",t.hand)
        t.act(tokens[t.turn],"raise",100,"b",t.hand)
        t.act(tokens[t.turn],"call",request_id="c",hand=t.hand)
        while t.street!="finished":
            t.act(tokens[t.turn],"check",request_id=str(t.version),hand=t.hand)
        self.assertEqual(sum(p["chips"] for p in t.players),2050)
        self.assertEqual(sum(x["amount"] for x in t.result),250)


if __name__ == "__main__":
    unittest.main()
