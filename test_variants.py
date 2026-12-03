import json
import unittest
from poker import Table, rank5, rules_for


class VariantTests(unittest.TestCase):
    def make(self, variant, rules=None):
        t=Table("test","test",variant,rules)
        tokens=[t.join("a"),t.join("b")]
        t.start(tokens[0])
        return t,tokens

    def act(self,t,tokens,action,amount=None):
        t.act(tokens[t.turn],action,amount,str(t.version),t.hand)

    def play(self,t,tokens):
        while t.street!="finished":
            actor=t.players[t.turn]
            action=t.street if t.street in ("discard","reveal") else ("call" if t.bet>actor["street_paid"] else "check")
            self.act(t,tokens,action,0)

    def test_all_variants(self):
        for variant in ("holdem","omaha","pineapple","early-pineapple","shortdeck","competition","doubleboard","custom"):
            with self.subTest(variant=variant):
                t,tokens=self.make(variant)
                self.play(t,tokens)
                self.assertEqual(sum(p["chips"] for p in t.players),2000)
                self.assertEqual(len(t.board),5)
                self.assertEqual(len(t.board2),5 if variant=="doubleboard" else 0)
                self.assertEqual(t.snapshot(),Table.restore(json.loads(json.dumps(t.snapshot()))).snapshot())

    def test_short_deck(self):
        t,_=self.make("shortdeck")
        self.assertTrue(all(c[0] in "6789TJQKA" for c in t.deck))
        self.assertEqual(rank5(["As","6h","7d","8c","9s"],True),(4,9))
        self.assertGreater(rank5(["As","Ks","Qs","9s","6s"],True),rank5(["Ah","Ad","Ac","Ks","Kh"],True))

    def test_reveal_privacy(self):
        t,tokens=self.make("competition")
        for a in ("call","check","check","check"): self.act(t,tokens,a)
        self.assertEqual(t.street,"discard")
        for _ in range(2): self.act(t,tokens,"discard",0)
        self.assertEqual(t.street,"reveal")
        actor=t.turn
        card=t.players[actor]["hole"][0]
        self.act(t,tokens,"reveal",0)
        view=t.view(tokens[1-actor])["players"][actor]
        self.assertEqual(view["hole"],[])
        self.assertEqual(view["exposed"],[card])
        self.act(t,tokens,"reveal",0)
        self.play(t,tokens)

    def test_custom_configuration(self):
        t,tokens=self.make("custom",{"hole_cards":4,"discard":"preflop","reveal":True,"boards":2,
                                      "exact_two":True,"stack":250,"small_blind":2,"big_blind":4})
        self.assertEqual(t.bet,4)
        self.assertEqual(len(t.players[0]["hole"]),4)
        self.play(t,tokens)
        self.assertEqual(sum(p["chips"] for p in t.players),500)
        with self.assertRaises(ValueError): rules_for("custom",{"seats":9,"hole_cards":5,"boards":2})
        with self.assertRaises(ValueError): rules_for("holdem",{"hole_cards":5})

    def test_short_raise_no_reopen(self):
        t=Table("x","x","holdem")
        tokens=[t.join(str(i)) for i in range(3)]
        t.players[1]["chips"]=25
        t.start(tokens[0])
        self.act(t,tokens,"raise",20)
        self.act(t,tokens,"raise",25)
        self.act(t,tokens,"call")
        with self.assertRaises(ValueError): self.act(t,tokens,"raise",40)
        self.act(t,tokens,"call")
        self.assertEqual(t.street,"flop")
        self.play(t,tokens)
        self.assertEqual(sum(p["chips"] for p in t.players),2025)


if __name__=="__main__":
    unittest.main()
