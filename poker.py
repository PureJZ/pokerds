"""Authoritative, transport-independent poker state machine."""
from collections import Counter
from copy import deepcopy
from itertools import combinations
from secrets import token_urlsafe, SystemRandom

VARIANTS = {"holdem": 2, "omaha": 4, "pineapple": 3}
RANKS = "23456789TJQKA"
SUITS = "cdhs"
STREETS = ("preflop", "flop", "turn", "river")


def rank5(cards):
    vals = sorted((RANKS.index(c[0]) + 2 for c in cards), reverse=True)
    counts = Counter(vals)
    groups = sorted(((n, v) for v, n in counts.items()), reverse=True)
    unique = sorted(counts)
    straight = 5 if unique == [2, 3, 4, 5, 14] else (
        unique[-1] if len(unique) == 5 and unique[-1]-unique[0] == 4 else 0)
    flush = len({c[1] for c in cards}) == 1
    if flush and straight: return (8, straight)
    if groups[0][0] == 4: return (7, groups[0][1], groups[1][1])
    if groups[0][0] == 3 and groups[1][0] == 2: return (6, groups[0][1], groups[1][1])
    if flush: return (5, *vals)
    if straight: return (4, straight)
    if groups[0][0] == 3: return (3, groups[0][1], *sorted((v for v in counts if counts[v] == 1), reverse=True))
    if groups[0][0] == groups[1][0] == 2: return (2, groups[0][1], groups[1][1], groups[2][1])
    if groups[0][0] == 2: return (1, groups[0][1], *sorted((v for v in counts if counts[v] == 1), reverse=True))
    return (0, *vals)


def best_rank(hole, board, variant):
    if variant == "omaha":
        return max(rank5(h+b) for h in combinations(hole, 2) for b in combinations(board, 3))
    return max(rank5(c) for c in combinations(hole+board, 5))


class Table:
    def __init__(self, table_id, name, variant):
        if variant not in VARIANTS: raise ValueError("Unknown variant")
        self.id, self.name, self.variant = table_id, name, variant
        self.players = []
        self.street = "waiting"
        self.board = []
        self.deck = []
        self.button = -1
        self.turn = None
        self.pending = set()
        self.bet = 0
        self.min_raise = 10
        self.hand = 0
        self.version = 0
        self.result = []
        self.seen = set()

    def join(self, name):
        if self.street not in ("waiting", "finished"): raise ValueError("Hand in progress")
        if len(self.players) >= 6: raise ValueError("Table full")
        token = token_urlsafe(24)
        self.players.append(dict(name=name[:32], token=token, chips=1000, hole=[],
                                 folded=True, paid=0, street_paid=0))
        self.version += 1
        return token

    def seat(self, token):
        return next((i for i,p in enumerate(self.players) if p["token"] == token), None)

    def next_in(self, after, eligible):
        for step in range(1, len(self.players)+1):
            i = (after+step) % len(self.players)
            if i in eligible: return i
        return None

    def live(self):
        return {i for i,p in enumerate(self.players) if not p["folded"]}

    def can_bet(self):
        return {i for i in self.live() if self.players[i]["chips"] > 0}

    def pay(self, i, amount):
        p = self.players[i]
        amount = min(amount, p["chips"])
        p["chips"] -= amount
        p["paid"] += amount
        p["street_paid"] += amount

    def start(self, token):
        if self.seat(token) is None: raise ValueError("Join first")
        if self.street not in ("waiting", "finished"): raise ValueError("Hand in progress")
        active = {i for i,p in enumerate(self.players) if p["chips"] > 0}
        if len(active) < 2: raise ValueError("Need two funded seats")
        self.hand += 1
        self.version += 1
        self.seen.clear()
        self.deck = [r+s for r in RANKS for s in SUITS]
        SystemRandom().shuffle(self.deck)
        self.board, self.result = [], []
        self.street = "preflop"
        self.button = self.next_in(self.button, active)
        for i,p in enumerate(self.players):
            p.update(hole=[self.deck.pop() for _ in range(VARIANTS[self.variant])] if i in active else [],
                     folded=i not in active, paid=0, street_paid=0)
        sb = self.button if len(active) == 2 else self.next_in(self.button, active)
        bb = self.next_in(sb, active)
        self.pay(sb, 5)
        self.pay(bb, 10)
        self.bet, self.min_raise = 10, 10
        self.pending = self.can_bet()
        self.progress(bb)

    def act(self, token, action, amount=None, request_id=None, hand=None):
        i = self.seat(token)
        if i is None: raise ValueError("Invalid seat")
        if not isinstance(request_id, str) or not request_id or len(request_id)>100:
            raise ValueError("Request ID required")
        if hand != self.hand: raise ValueError("Stale hand")
        key = (i, request_id)
        if key in self.seen: return
        if i != self.turn or self.street in ("waiting", "finished"): raise ValueError("Not your turn")
        p = self.players[i]
        if self.street == "discard":
            if action != "discard" or type(amount) is not int or not 0 <= amount < len(p["hole"]):
                raise ValueError("Choose a card index")
            p["hole"].pop(amount)
            self.pending.remove(i)
            if self.pending: self.turn = self.next_in(i, self.pending)
            else: self.advance("flop")
        else:
            owed = max(0, self.bet-p["street_paid"])
            if action == "fold":
                p["folded"] = True
                self.pending.discard(i)
            elif action == "check":
                if owed: raise ValueError("Cannot check facing a bet")
                self.pending.remove(i)
            elif action == "call":
                self.pay(i, owed)
                self.pending.remove(i)
            elif action == "raise":
                if type(amount) is not int or amount < self.bet+self.min_raise:
                    raise ValueError("Raise below minimum")
                if amount-p["street_paid"] > p["chips"]: raise ValueError("Insufficient chips")
                if not (self.can_bet()-{i}): raise ValueError("No opponent can respond")
                old = self.bet
                self.pay(i, amount-p["street_paid"])
                self.bet, self.min_raise = amount, amount-old
                self.pending = self.can_bet()-{i}
            else: raise ValueError("Unknown action")
            self.progress(i)
        self.seen.add(key)
        self.version += 1

    def progress(self, after):
        if len(self.live()) == 1:
            self.finish()
            return
        self.pending &= self.can_bet()
        # With only one stack left, it may call an outstanding bet but cannot bet into an empty side pot.
        if len(self.can_bet()) <= 1:
            self.pending = {i for i in self.pending if self.players[i]["street_paid"] < self.bet}
        if self.pending:
            self.turn = self.next_in(after, self.pending)
        elif self.street == "flop" and self.variant == "pineapple":
            self.street = "discard"
            self.pending = {i for i in self.live() if len(self.players[i]["hole"]) == 3}
            self.turn = self.next_in(self.button, self.pending)
            if self.turn is None: self.advance("flop")
        else:
            self.advance(self.street)

    def advance(self, street):
        if street == "river":
            self.finish()
            return
        self.street = STREETS[STREETS.index(street)+1]
        self.deck.pop()
        self.board.extend(self.deck.pop() for _ in range(3 if self.street == "flop" else 1))
        for p in self.players: p["street_paid"] = 0
        self.bet, self.min_raise = 0, 10
        self.pending = self.can_bet()
        self.progress(self.button)

    def finish(self):
        live = self.live()
        scores = {i: best_rank(self.players[i]["hole"], self.board, self.variant) for i in live} if len(live)>1 else {}
        levels = sorted({p["paid"] for p in self.players if p["paid"]})
        last = 0
        awards = Counter()
        for level in levels:
            contributors = {i for i,p in enumerate(self.players) if p["paid"] >= level}
            pot = (level-last)*len(contributors)
            last = level
            eligible = contributors & live
            if not eligible: # Unmatched contribution is returned rather than destroyed.
                for i in contributors: awards[i] += pot//len(contributors)
                continue
            winners = eligible if len(eligible)==1 else {i for i in eligible if scores[i]==max(scores[j] for j in eligible)}
            share, extra = divmod(pot, len(winners))
            ordered = sorted(winners, key=lambda i: (i-self.button-1)%len(self.players))
            for n,i in enumerate(ordered): awards[i] += share + (n<extra)
        for i,amount in awards.items(): self.players[i]["chips"] += amount
        self.result = [{"name":self.players[i]["name"],"amount":v} for i,v in awards.items()]
        self.street, self.turn = "finished", None
        self.pending.clear()

    def snapshot(self):
        """Internal only: includes secret cards, seat tokens and retry history."""
        data = deepcopy(self.__dict__)
        data["pending"] = sorted(self.pending)
        data["seen"] = sorted([list(key) for key in self.seen])
        return data

    @classmethod
    def restore(cls, snapshot):
        data = deepcopy(snapshot)
        table = cls(data["id"], data["name"], data["variant"])
        data["pending"] = set(data["pending"])
        data["seen"] = {tuple(key) for key in data["seen"]}
        table.__dict__.update(data)
        return table

    def summary(self):
        return dict(id=self.id, name=self.name, variant=self.variant, seats=len(self.players), street=self.street)

    def view(self, token=None):
        seat = self.seat(token) if token else None
        showdown = self.street == "finished" and len(self.live())>1
        players = []
        for i,p in enumerate(self.players):
            visible = i==seat or (showdown and not p["folded"])
            players.append(dict(name=p["name"],chips=p["chips"],paid=p["paid"],
                                folded=p["folded"],hole=p["hole"][:] if visible else [],
                                card_count=len(p["hole"]),street_paid=p["street_paid"]))
        return dict(**self.summary(),players=players,seat=seat,board=self.board[:],button=self.button,
                    turn=self.turn,hand=self.hand,version=self.version,bet=self.bet,min_raise=self.min_raise,
                    pot=sum(p["paid"] for p in self.players) if self.street!="finished" else 0,
                    result=self.result[:])
