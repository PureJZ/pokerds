# PokerDS — simple distributed poker

A real multiplayer play-chip poker application for CS 339. The UI and poker rules are unchanged; the distributed backend has been deliberately reset to a small teaching baseline. The previous advanced system, deployment configurations, benchmarks and tests are preserved on [advanced/full-system](https://github.com/PureJZ/pokerds/tree/advanced/full-system).

## Run

Requires Python 3.10+; no external libraries, Docker or etcd.

```sh
make test
make cluster
```

Open http://localhost:8080. For the one-worker baseline run `make run`. On a remote lab host, forward port 8080 using SSH. The launcher prints worker PIDs. Use `python3 launch_cluster.py --workers 3 --replicas 0` to disable the gateway recovery copy. Use a fresh cluster for each trial. `make cluster` also starts a backup gateway on the next port (8081); pass `--no-backup` to skip it.

## Design in three steps

1. One worker executes all poker rules. The gateway forwards HTTP requests and the browser polls for public views.
2. Add workers. The gateway assigns new tables round-robin and remembers table ID → worker. Different tables can execute in parallel. A worker serializes its operations with a single lock.
3. Optionally retain one complete snapshot of each committed table at the gateway. If a worker stops responding, the gateway restores the latest acknowledged snapshot on a surviving worker and changes the route. A table without a mirror becomes unavailable on uncertain failure. The old worker is not routed to again for that table.

Each table has a gateway lock. The worker returns its updated view and, when mirroring is enabled, a full snapshot. The gateway updates its mirror before responding to the browser. Lost worker responses are handled by restoring the last acknowledged state before retrying on a replacement. The gateway is paired with a standby (see below). No consensus, permanent request receipts, delta replication or live rebalancing in this version. The mirror is held in gateway RAM, not on another independent backup worker. Poker action IDs suppress repeat betting actions within a hand; create/join/control are not generally retry-idempotent. Worker RPCs use an optional shared key (the launcher creates one automatically). This is an authorized, trusted-network teaching demo, not public production hosting.

### Backup gateway

The primary gateway pushes each table's directory entry and snapshot to a standby gateway (`--standby --peer PRIMARY_URL`; the primary is started with `--peer STANDBY_URL`) before it answers the browser, so anything a player was told is committed is also on the standby. The standby polls the primary; after 3 missed checks (about 1.5 s) it promotes itself, bumps its epoch and serves. Because the primary may have committed to a worker without replicating, the new gateway first reinstalls its last acknowledged snapshot on the table's worker. Workers remember the highest gateway epoch and reject older ones, so a partitioned or revived primary is fenced off and steps down; restart it with `--standby --peer NEW_ACTIVE` and it resyncs. If the standby is down the primary keeps serving and does a full resync when it returns. A standby never promotes before it has received state once. The browser learns the other gateway's URL from `/api/config` and falls back to it (GETs and retry-safe actions automatically; create/join only if the first gateway said it was a standby). Passing `--peer-public` sets the browser-facing URL (CORS allows the pair). Limits: two nodes, no quorum — a network split that isolates the standby from the primary but not from workers promotes it, and the epoch fence resolves the overlap; switching clients to the new origin keeps seat tokens only because the page keeps using its original origin for storage.

## File map

- `poker.py`: game rules, private/public views, bot decisions. Independent of networking.
- `server.py`: worker, gateway, HTTP adapter and timeout/bot loop.
- `index.html`: retained interface with stable cards, bots, variants, invites and polling.
- `launch_cluster.py`: starts separate local processes.
- `benchmark.py`: controlled load generator (no interactive bot delay).

## Evaluation

For each worker count and mirror setting, start a fresh cluster and run:

```sh
python3 benchmark.py --tables 12 --hands 4 --concurrency 4 --warmup-hands 1 --csv results.csv
```

Measure actions/s, p95 latency and the size of snapshot payloads. Mirror byte count is serialized JSON size, not wire bytes. Kill the owning worker in a disposable cluster with a surviving worker, then refresh and continue the hand. Without a mirror the table becomes unavailable; with a mirror the state is restored. Run separate machines with authorized private network addresses using `server.py worker --host PRIVATE_IP --port 9001` and `server.py gateway --workers http://WORKER1:9001,http://WORKER2:9001`; set the same POKERDS_WORKER_KEY on all processes. The prior advanced-system results cannot be used as measurements of this simplified design.

## Next steps (one change at a time)

Measure one vs multiple workers, then snapshot-copy overhead and recovery. Only add per-table worker locks or delta replication if an observed bottleneck motivates it. Preserve the baseline for comparison.

### Player feedback

The game displays the authenticated player's current hand category (a hole-card preview before a five-card hand is possible; separate labels for double-board games), using the existing authoritative evaluator. Each seat shows its latest public action, including called chips, raise-to amounts and all-in or timeout indicators. The recent-action feed identifies bots and betting streets. No hidden opponent hand strengths are sent to clients. Card nodes remain stable across updates.
