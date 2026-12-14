from collections import Counter
from copy import deepcopy
from itertools import combinations
from secrets import token_urlsafe, SystemRandom, token_hex, compare_digest
from hashlib import pbkdf2_hmac, sha256
import time

# Game types we support, with the number of hole cards each one deals.
VARIANTS = {"holdem": 2, "omaha": 4, "pineapple": 3, "early-pineapple": 3,
            "shortdeck": 2, "competition": 3, "doubleboard": 2, "custom": 2}

# What makes each variant different from plain hold'em.
PRESETS = {
    "pineapple": {"discard": "flop"},
    "early-pineapple": {"discard": "preflop"},
    "shortdeck": {"short_deck": True},
    "competition": {"discard": "flop", "reveal": True},
    "doubleboard": {"boards": 2},
    "omaha": {"exact_two": True},
}


# Build the full rule set for a room: defaults, then the variant's preset,
# then the user's options. Anything invalid raises ValueError.
def rules_for(variant, options=None):
    if variant not in VARIANTS: raise ValueError("Unknown variant")
    options = {} if options is None else options
    if not isinstance(options, dict): raise ValueError("Rules must be an object")
    rules = dict(hole_cards=VARIANTS[variant], discard=None, reveal=False,
                 short_deck=False, exact_two=False, boards=1, seats=6,
                 stack=1000, small_blind=5, big_blind=10, turn_seconds=0, bot_count=0, bot_style="balanced")
    rules.update(PRESETS.get(variant, {}))
    # Only custom games may change the game mechanics themselves.
    allowed = {"seats","stack","small_blind","big_blind","turn_seconds","bot_count","bot_style"}
    if variant == "custom": allowed |= {"hole_cards","discard","reveal","short_deck","exact_two","boards"}
    if set(options)-allowed: raise ValueError("Unsupported option for variant")
    rules.update(options)
    for key, low, high in [("hole_cards",2,5),("boards",1,2),("seats",2,9),
                           ("stack",20,1000000),("small_blind",1,100000),
                           ("big_blind",2,200000)]:
        if type(rules[key]) is not int or not low <= rules[key] <= high:
            raise ValueError("Invalid "+key)
    if type(rules["bot_count"]) is not int or not 0<=rules["bot_count"]<rules["seats"]:
        raise ValueError("Bots must leave at least one human seat")
    if rules["bot_style"] not in ("casual","balanced","aggressive"):
        raise ValueError("Unknown bot style")
    if type(rules["turn_seconds"]) is not int or not (rules["turn_seconds"]==0 or 5<=rules["turn_seconds"]<=180):
        raise ValueError("Turn timer must be off or 5–180 seconds")
    if not rules["small_blind"] < rules["big_blind"] <= rules["stack"]:
        raise ValueError("Require small blind < big blind <= stack")
    if rules["discard"] not in (None,"preflop","flop"):
        raise ValueError("Invalid discard phase")
    if rules["discard"] and rules["hole_cards"] < 3:
        raise ValueError("Discard requires at least three hole cards")
    for k in ("reveal","short_deck","exact_two"):
        if type(rules[k]) is not bool: raise ValueError("Invalid "+k)
    if rules["reveal"] and not rules["discard"]: raise ValueError("Reveal requires discard")
    # Make sure a full table can't run out of cards. The 8 per board covers
    # the five community cards plus three burns.
    deck_size = 36 if rules["short_deck"] else 52
    if rules["seats"]*rules["hole_cards"]+rules["boards"]*8 > deck_size:
        raise ValueError("Too many seats/cards for deck")
    return rules

RANKS = "23456789TJQKA"
SUITS = "cdhs"
STREETS = ("preflop", "flop", "turn", "river")


# Score a five-card hand as a tuple, so two hands compare with < and >.
# The first number is the category, the rest break ties.
def rank5(cards, short_deck=False):
    vals = sorted((RANKS.index(c[0]) + 2 for c in cards), reverse=True)
    counts = Counter(vals)
    groups = sorted(((n, v) for v, n in counts.items()), reverse=True)
    unique = sorted(counts)
    # A-2-3-4-5 is a straight where the ace counts low.
    straight = 5 if unique == [2, 3, 4, 5, 14] else (
        unique[-1] if len(unique) == 5 and unique[-1]-unique[0] == 4 else 0)
    # In short deck the low straight is A-6-7-8-9 instead.
    if short_deck and unique == [6,7,8,9,14]: straight = 9
    flush = len({c[1] for c in cards}) == 1
    if flush and straight: return (8, straight)
    if groups[0][0] == 4: return (7, groups[0][1], groups[1][1])
    # Short deck makes flushes harder, so a flush beats a full house.
    if groups[0][0] == 3 and groups[1][0] == 2: return (5 if short_deck else 6, groups[0][1], groups[1][1])
    if flush: return (6 if short_deck else 5, *vals)
    if straight: return (4, straight)
    if groups[0][0] == 3: return (3, groups[0][1], *sorted((v for v in counts if counts[v] == 1), reverse=True))
    if groups[0][0] == groups[1][0] == 2: return (2, groups[0][1], groups[1][1], groups[2][1])
    if groups[0][0] == 2: return (1, groups[0][1], *sorted((v for v in counts if counts[v] == 1), reverse=True))
    return (0, *vals)


# The best five-card hand a player can make.
def best_rank(hole, board, variant, rules=None):
    rules = rules or rules_for(variant)
    # Omaha rule: exactly two from your hand and three from the board.
    if rules["exact_two"]:
        return max(rank5(h+b,rules["short_deck"]) for h in combinations(hole,2) for b in combinations(board,3))
    return max(rank5(c,rules["short_deck"]) for c in combinations(hole+board,5))


def hand_label(hole, board, variant, rules):
    """Describe the best currently available hand, without predicting future cards."""
    if not hole:
        return None
    # Too few cards for a real hand yet, so just describe the hole cards.
    if (rules["exact_two"] and (len(hole)<2 or len(board)<3)) or len(hole)+len(board)<5:
        counts=Counter(c[0] for c in hole)
        pairs=sum(n>=2 for n in counts.values())
        if max(counts.values())>=3:
            preview="Three matching ranks" if max(counts.values())==3 else "Four matching ranks"
        elif pairs>=2:preview="Two pairs"
        elif pairs:preview="Pocket pair"
        else:preview="Unpaired"
        return preview+" (hole cards only)"
    rank=best_rank(hole,board,variant,rules)
    names=["High card","One pair","Two pair","Three of a kind","Straight",
           "Full house" if rules["short_deck"] else "Flush",
           "Flush" if rules["short_deck"] else "Full house","Four of a kind","Straight flush"]
    if rank==(8,14):return "Royal flush"
    return names[rank[0]]


# One poker room: the players, the cards and the state of the current hand.
# Streets go waiting -> preflop -> flop -> turn -> river -> finished,
# with discard/reveal steps in between for the variants that use them.
class Table:
    def __init__(self, table_id, name, variant, options=None, password=None, unlisted=False):
        if variant not in VARIANTS: raise ValueError("Unknown variant")
        self.id, self.name, self.variant = table_id, name, variant
        self.rules = rules_for(variant, options)
        if type(unlisted) is not bool: raise ValueError("Invalid room visibility")
        if password is not None and (not isinstance(password,str) or len(password)>100): raise ValueError("Invalid room password")
        self.unlisted = unlisted or bool(password)
        self.password_salt = token_hex(16) if password else None
        self.password_hash = self.hash_password(password) if password else None
        self.chat = []
        self.hand_archive = []
        self.command_receipts = []
        self.turn_deadline = None
        self.turn_serial = 0
        self.replay = []
        self.board2 = []
        self.resume_street = None
        self.history = []
        self.acted = set()
        self.players = []
        self.street = "waiting"
        self.board = []
        self.deck = []
        self.button = -1
        self.turn = None
        self.pending = set()
        self.bet = 0
        self.min_raise = self.rules["big_blind"]
        self.hand = 0
        self.version = 0
        self.result = []
        self.seen = set()

    # We only ever store the salted hash, never the password.
    def hash_password(self, password):
        return pbkdf2_hmac("sha256",password.encode(),bytes.fromhex(self.password_salt),120000).hex()

    # Seat a new player. The returned token is how they prove it's their seat.
    def join(self, name, password=None):
        if self.password_hash and (not isinstance(password,str) or len(password)>100 or not compare_digest(self.hash_password(password),self.password_hash)):
            raise ValueError("Incorrect room password")
        if self.street not in ("waiting", "finished"): raise ValueError("Hand in progress")
        if len(self.players) >= self.rules["seats"]: raise ValueError("Table full")
        token = token_urlsafe(24)
        self.players.append(dict(name=name[:32], token=token, chips=self.rules["stack"], hole=[], exposed=[], sitting_out=False,
                                 folded=True, paid=0, street_paid=0))
        self.version += 1
        return token

    def populate_bots(self):
        """Initial room creation only; restore never seeds additional bots."""
        if self.players: raise ValueError("Bots can only be seeded in an empty room")
        for i in range(self.rules["bot_count"]):
            self.players.append(dict(name=["River","Ace","Scout","Sage","Bluff","Nova","Chip","Echo"][i],
                token=token_urlsafe(24),chips=self.rules["stack"],hole=[],exposed=[],sitting_out=False,
                folded=True,paid=0,street_paid=0,bot=True))
            self.version+=1

    # Things a player can do that aren't poker moves: chat, sit out, rebuy, leave.
    def player_control(self, token, command, message=None):
        i = self.seat(token)
        if i is None: raise ValueError("Invalid seat")
        player = self.players[i]
        if command == "chat":
            if not isinstance(message,str) or not message.strip() or len(message)>250:
                raise ValueError("Message must contain 1–250 characters")
            self.chat.append({"name":player["name"],"text":message.strip()})
            self.chat = self.chat[-40:]
        elif command == "sitout":
            player["sitting_out"] = not player.get("sitting_out",False)
        elif command == "rebuy":
            if self.street not in ("waiting","finished") or player["chips"] != 0:
                raise ValueError("Rebuy only when busted between hands")
            player["chips"] = self.rules["stack"]
        elif command == "leave":
            if self.street not in ("waiting","finished"):
                raise ValueError("Leave after the current hand")
            # Removing a player shifts seat numbers, so shift the button to match
            # and clear anything from the last hand that refers to seats.
            self.players.pop(i)
            if i<=self.button: self.button-=1
            self.history = []
            self.seen.clear()
            self.board,self.board2,self.result=[],[],[]
            self.street="waiting"
            self.pending.clear()
            self.acted.clear()
            for p in self.players:
                p.update(hole=[],exposed=[],folded=True,paid=0,street_paid=0)
        else: raise ValueError("Unknown player command")
        self.version += 1

    def seat(self, token):
        return next((i for i,p in enumerate(self.players) if p["token"] == token), None)

    # The next seat clockwise from after that's in eligible.
    def next_in(self, after, eligible):
        for step in range(1, len(self.players)+1):
            i = (after+step) % len(self.players)
            if i in eligible: return i
        return None

    # Seats still in the hand (all-in players count).
    def live(self):
        return {i for i,p in enumerate(self.players) if not p["folded"]}

    # Seats that are in the hand and still have chips to bet.
    def can_bet(self):
        return {i for i in self.live() if self.players[i]["chips"] > 0}

    # Move chips into the pot. Paying more than you have just puts you all-in.
    def pay(self, i, amount):
        p = self.players[i]
        amount = min(amount, p["chips"])
        p["chips"] -= amount
        p["paid"] += amount
        p["street_paid"] += amount

    # Deal a new hand.
    def start(self, token):
        if self.seat(token) is None: raise ValueError("Join first")
        if self.street not in ("waiting", "finished"): raise ValueError("Hand in progress")
        active = {i for i,p in enumerate(self.players) if (p["chips"] > 0 or p.get("bot")) and not p.get("sitting_out",False)}
        if len(active) < 2: raise ValueError("Need two funded seats")
        for i in active:
            p=self.players[i]
            # Busted bots top themselves up.
            if p.get("bot") and p["chips"]==0:p["chips"]=self.rules["stack"]
        self.hand += 1
        self.version += 1
        self.seen.clear()
        self.deck = [r+s for r in (RANKS[4:] if self.rules["short_deck"] else RANKS) for s in SUITS]
        SystemRandom().shuffle(self.deck)
        self.board, self.board2, self.result, self.history = [], [], [], []
        self.resume_street = None
        self.acted.clear()
        self.street = "preflop"
        self.button = self.next_in(self.button, active)
        for i,p in enumerate(self.players):
            p.update(hole=[self.deck.pop() for _ in range(self.rules["hole_cards"])] if i in active else [],
                     folded=i not in active, paid=0, street_paid=0, exposed=[])
        # Heads-up is special: the button posts the small blind.
        sb = self.button if len(active) == 2 else self.next_in(self.button, active)
        bb = self.next_in(sb, active)
        self.pay(sb, self.rules["small_blind"])
        self.pay(bb, self.rules["big_blind"])
        self.bet = self.min_raise = self.rules["big_blind"]
        self.pending = self.can_bet()
        self.progress(bb)
        self.replay = []
        self.reset_clock()
        self.capture_frame("deal")
        self.archive_if_finished()

    # Apply one move from the player whose turn it is.
    def act(self, token, action, amount=None, request_id=None, hand=None, timed_out=False, turn_serial=None):
        i = self.seat(token)
        if i is None: raise ValueError("Invalid seat")
        if not isinstance(request_id, str) or not request_id or len(request_id)>100:
            raise ValueError("Request ID required")
        if request_id.startswith("timeout-") and not timed_out: raise ValueError("Reserved request ID")
        if hand != self.hand: raise ValueError("Stale hand")
        # A retried request is ignored, so a bet is never applied twice.
        key = (i, request_id)
        if key in self.seen: return
        if turn_serial is not None and turn_serial != self.turn_serial: raise ValueError("Stale turn")
        if i != self.turn or self.street in ("waiting", "finished"): raise ValueError("Not your turn")
        p = self.players[i]
        action_street = self.street
        paid_before, chips_before = p["paid"], p["chips"]
        if self.street == "discard":
            if action != "discard" or type(amount) is not int or not 0 <= amount < len(p["hole"]):
                raise ValueError("Choose a card index")
            p["hole"].pop(amount)
            self.pending.remove(i)
            if self.pending: self.turn = self.next_in(i, self.pending)
            elif self.rules["reveal"]:
                self.street = "reveal"
                self.pending = self.live()
                self.turn = self.next_in(self.button, self.pending)
            else: self.advance(self.resume_street)
        elif self.street == "reveal":
            if action != "reveal" or type(amount) is not int or not 0 <= amount < len(p["hole"]):
                raise ValueError("Choose a card to reveal")
            p["exposed"] = [p["hole"][amount]]
            self.pending.remove(i)
            if self.pending: self.turn = self.next_in(i, self.pending)
            else: self.advance(self.resume_street)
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
            # `amount` is the total to raise to, not the extra on top.
            elif action == "raise":
                if type(amount) is not int or amount <= self.bet:
                    raise ValueError("Raise must exceed current bet")
                if amount-p["street_paid"] > p["chips"]: raise ValueError("Insufficient chips")
                if not (self.can_bet()-{i}): raise ValueError("No opponent can respond")
                if i in self.acted: raise ValueError("Short all-in did not reopen betting")
                # An all-in for less than a full raise is allowed, but it doesn't
                # let players who already acted raise again.
                increment = amount-self.bet
                full = increment >= self.min_raise
                if not full and amount-p["street_paid"] != p["chips"]:
                    raise ValueError("Only an all-in may raise below minimum")
                self.pay(i, amount-p["street_paid"])
                self.bet = amount
                if full:
                    self.min_raise = increment
                    self.acted.clear()
                self.pending = {j for j in self.can_bet()-{i} if full or self.players[j]["street_paid"]<self.bet}
            else: raise ValueError("Unknown action")
            self.acted.add(i)
            self.progress(i)
        paid_now=p["paid"]-paid_before
        self.history.append(dict(seat=i, action=action, amount=amount if action=="raise" else None,
                                 paid=paid_now, all_in=paid_now>0 and paid_now==chips_before,
                                 street=action_street, timed_out=timed_out))
        self.seen.add(key)
        self.version += 1
        self.reset_clock()
        self.capture_frame(("timeout: " if timed_out else "")+action)
        self.archive_if_finished()

    # After a move, decide what's next: another turn, the next street,
    # or the end of the hand. `pending` is who still has to act.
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
        elif self.street == self.rules["discard"]:
            self.resume_street = self.street
            self.street = "discard"
            self.pending = self.live()
            self.turn = self.next_in(self.button, self.pending)
            if self.turn is None: self.advance(self.resume_street)
        else:
            self.advance(self.street)

    # Deal the next street and open a fresh betting round.
    def advance(self, street):
        if street == "river":
            self.finish()
            return
        self.street = STREETS[STREETS.index(street)+1]
        # Burn a card first.
        self.deck.pop()
        self.board.extend(self.deck.pop() for _ in range(3 if self.street == "flop" else 1))
        if self.rules["boards"] == 2:
            self.deck.pop()
            self.board2.extend(self.deck.pop() for _ in range(3 if self.street == "flop" else 1))
        for p in self.players: p["street_paid"] = 0
        self.acted.clear()
        self.bet, self.min_raise = 0, self.rules["big_blind"]
        self.pending = self.can_bet()
        self.progress(self.button)

    # End the hand and pay out.
    def finish(self):
        live = self.live()
        boards = [self.board,self.board2] if self.rules["boards"]==2 else [self.board]
        scores = [{i: best_rank(self.players[i]["hole"], board, self.variant, self.rules) for i in live}
                  for board in boards] if len(live)>1 else [{}]
        # Side pots: each distinct amount paid in marks a new layer of the pot,
        # and you can only win the layers you paid into.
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
            if len(eligible)==1:
                awards[next(iter(eligible))] += pot
                continue
            # With two boards each gets half. Odd chips go to the first board,
            # then to winners in order starting left of the button.
            base, odd = divmod(pot,len(scores))
            for board_index, ranking in enumerate(scores):
                winners = {i for i in eligible if ranking[i]==max(ranking[j] for j in eligible)}
                share, extra = divmod(base+(board_index<odd),len(winners))
                ordered = sorted(winners,key=lambda i:(i-self.button-1)%len(self.players))
                for n,i in enumerate(ordered): awards[i] += share+(n<extra)
        for i,amount in awards.items(): self.players[i]["chips"] += amount
        self.result = [{"name":self.players[i]["name"],"amount":v} for i,v in awards.items()]
        self.street, self.turn = "finished", None
        self.pending.clear()

    # Start the timer for the new turn. Bots get a short pause so they feel less instant.
    def reset_clock(self):
        self.turn_serial += 1
        seconds = self.rules.get("turn_seconds",0)
        if self.turn is not None and self.players[self.turn].get("bot"):
            seconds=.85
        self.turn_deadline = time.time()+seconds if seconds and self.turn is not None else None

    # Called when a timer runs out: bots make their move, humans check or fold.
    # The serial stops an old timer from acting on a newer turn.
    def expire(self, serial):
        if self.turn_deadline is None or time.time()<self.turn_deadline or serial!=self.turn_serial:
            return False
        i=self.turn
        if i is None: return False
        p=self.players[i]
        if p.get("bot"):
            action,amount=self.bot_choice(i)
            self.act(p["token"],action,amount,"bot-"+str(serial),self.hand)
        else:
            action=self.street if self.street in ("discard","reveal") else ("check" if p["street_paid"]>=self.bet else "fold")
            self.act(p["token"],action,0,"timeout-"+str(serial),self.hand,timed_out=True)
        return True

    def bot_choice(self,i):
        """Heuristic practice opponent; no access to opponents' hidden cards or deck."""
        p=self.players[i]
        hole=p["hole"]
        values=[RANKS.index(c[0])+2 for c in hole]
        if self.street=="discard":return "discard",min(range(len(hole)),key=lambda j:values[j])
        if self.street=="reveal":return "reveal",min(range(len(hole)),key=lambda j:values[j])
        # Stable draw for a given turn, including when re-executed on another worker.
        seed=f'{p["token"]}:{self.hand}:{self.turn_serial}'
        chance=int.from_bytes(sha256(seed.encode()).digest()[:4],"big")/2**32
        style=self.rules.get("bot_style","balanced")
        strength=(sum(values)/len(values)-2)/12
        if len(set(values))<len(values):strength=max(strength,.72)
        if len(self.board)>=3 and len(hole)+len(self.board)>=5:
            category=best_rank(hole,self.board,self.variant,self.rules)[0]
            strength=max(strength*.7,min(1,.30+.14*category))
        owed=max(0,self.bet-p["street_paid"])
        target=self.bet+self.min_raise
        max_raise=p["chips"]+p["street_paid"]
        risk=owed/max(1,p["chips"])
        aggression={"casual":.06,"balanced":.20,"aggressive":.39}[style]
        if owed and strength<.48 and risk>.12 and chance<(.45 if style!="casual" else .20):
            return "fold",None
        if (i not in self.acted and self.can_bet()-{i} and max_raise>=target
                and chance<aggression*(.35+strength)):
            return "raise",min(max_raise,target+(self.rules["big_blind"] if strength>.8 else 0))
        return ("call" if owed else "check"),None

    def capture_frame(self, label):
        # Public frames never contain private cards or seat credentials.
        self.replay.append(dict(label=label,street=self.street,board=self.board[:],board2=self.board2[:],
            pot=sum(p["paid"] for p in self.players) if self.street!="finished" else 0,
            turn=self.turn,players=[dict(name=p["name"],chips=p["chips"],folded=p["folded"],
            exposed=p.get("exposed",[])[:]) for p in self.players]))
        self.replay=self.replay[-24:]

    # Keep the last five finished hands for replay.
    def archive_if_finished(self):
        if self.street != "finished": return
        self.hand_archive.append(dict(hand=self.hand,board=self.board[:],board2=self.board2[:],
            awards=deepcopy(self.result),frames=deepcopy(self.replay),actions=[dict(name=self.players[a["seat"]]["name"],action=a["action"],amount=a["amount"]) for a in self.history]))
        self.hand_archive=self.hand_archive[-5:]

    def snapshot(self):
        """Internal only: includes secret cards, seat tokens and retry history."""
        data = deepcopy(self.__dict__)
        data["pending"] = sorted(self.pending)
        data["acted"] = sorted(self.acted)
        data["seen"] = sorted([list(key) for key in self.seen])
        return data

    # The reverse of snapshot(). The setdefault calls let older snapshots load.
    @classmethod
    def restore(cls, snapshot):
        data = deepcopy(snapshot)
        table = cls(data["id"], data["name"], data["variant"])
        data["pending"] = set(data["pending"])
        data["acted"] = set(data.get("acted",[]))
        data["seen"] = {tuple(key) for key in data["seen"]}
        table.__dict__.update(data)
        table.rules.setdefault("turn_seconds",0)
        table.rules.setdefault("bot_count",0)
        table.rules.setdefault("bot_style","balanced")
        for player in table.players: player.setdefault("sitting_out",False)
        return table

    # Public room info, safe to show in the lobby.
    def summary(self):
        return dict(id=self.id, name=self.name, variant=self.variant, seats=len(self.players), street=self.street, rules=deepcopy(self.rules),unlisted=self.unlisted,locked=bool(self.password_hash))

    # The table as one particular person is allowed to see it.
    def view(self, token=None):
        seat = self.seat(token) if token else None
        showdown = self.street == "finished" and len(self.live())>1
        players = []
        latest={a["seat"]:a for a in self.history}
        for i,p in enumerate(self.players):
            # You see your own cards, plus everyone still in at showdown.
            visible = i==seat or (showdown and not p["folded"])
            players.append(dict(name=p["name"],chips=p["chips"],paid=p["paid"],
                                folded=p["folded"],bot=bool(p.get("bot")),sitting_out=p.get("sitting_out",False),hole=p["hole"][:] if visible else [],
                                card_count=len(p["hole"]),street_paid=p["street_paid"],exposed=p.get("exposed",[])[:],
                                last_action=deepcopy(latest.get(i))))
        # Only the authenticated player receives a hand description. No inference
        # about hidden opponent cards is added to public/spectator views.
        your_hand=[]
        if seat is not None and self.players[seat]["hole"]:
            hole=self.players[seat]["hole"]
            boards=[self.board,self.board2] if self.rules["boards"]==2 else [self.board]
            your_hand=[hand_label(hole,b,self.variant,self.rules) for b in boards]
        return dict(**self.summary(),players=players,seat=seat,your_hand=your_hand,board=self.board[:],board2=self.board2[:],button=self.button,
                    turn=self.turn,turn_deadline=self.turn_deadline,turn_serial=self.turn_serial,server_time=time.time(),hand=self.hand,version=self.version,bet=self.bet,min_raise=self.min_raise,
                    pot=sum(p["paid"] for p in self.players) if self.street!="finished" else 0,
                    result=self.result[:],history=self.history[-20:],chat=deepcopy(self.chat),hand_archive=deepcopy(self.hand_archive),can_raise=seat is not None and seat not in self.acted and len(self.can_bet()-{seat})>0)
