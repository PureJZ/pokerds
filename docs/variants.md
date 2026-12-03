# Variant rules and protocol

All games are play-money and use a server-authoritative deck. A custom room can be created with POST /api/tables and JSON:

```json
{"name":"Custom game","variant":"custom","rules":{"hole_cards":3,"discard":"flop","reveal":true,"boards":1,"seats":6,"stack":1000,"small_blind":5,"big_blind":10}}
```

The server validates all rule combinations including deck capacity. A discard happens after the selected betting round, before advancing the street. Reveal follows discard and shows one chosen retained card to everyone. Discard and reveal actions use the index in the acting player's current private hole array. No hidden card index is included in the public action history.

Short Deck uses 36 cards, flush above full house and the A-6-7-8-9 wheel. Double Board deals independent boards and splits each contested side pot (odd chip to board one, then seat order). The competition rules are an explicit project-defined interpretation, not a claim about an external tournament's official rules.

Bots may use the same HTTP endpoints as humans. The built-in bot league is a parallel round-robin heads-up competition, not a full elimination tournament. Example:

```sh
python3 bot_tournament.py --hands 20 --repeats 3 --concurrency 8
```

The random seed controls bot actions, not the cryptographically shuffled deck. Results are genuine observations; do not compare bot strength without many repeated matches.
