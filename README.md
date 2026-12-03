# PokerDS

Play-money distributed poker for Williams CS 339. Milestone 1: browser lobby, authoritative table workers, multiple variants and a multi-worker gateway. No money, payments or accounts.

## Run (Python 3.10+; no dependencies)
In three terminals:
```sh
python3 server.py worker --port 9001
python3 server.py worker --port 9002
python3 server.py gateway --port 8080 --workers http://127.0.0.1:9001,http://127.0.0.1:9002
```
Open http://localhost:8080 in two separate browser tabs, create a room, join the same room under two names, then start a hand. Each tab has its own seat token; duplicated tabs may inherit it, so use a new tab or separate browser profile if necessary.

For separate machines, bind the worker to its lab network interface with `--host 0.0.0.0` and configure the gateway with the workers' reachable hostnames. Bind the gateway with the same flag for LAN access. Trusted lab network only: workers are not authenticated, tokens travel over HTTP, and there is no TLS. Do not expose workers to the public internet.

```sh
make test
make run
```
`make run` starts one worker and one gateway for local development; Ctrl-C stops them.

## Architecture
Browser -> HTTP gateway -> one authoritative worker per table.
The gateway checks worker health when creating tables, uses least table count for assignment, and routes all subsequent actions for a table to its owner. Workers serialize mutations with a lock; action IDs deduplicate retries within the current hand. Private hole cards and deck are never included in another player's view before showdown. Polling is used in v1 rather than WebSockets, making baseline measurement straightforward.

## Game rules
Hold'em, Omaha (exactly two hole cards), and Crazy Pineapple (discard after flop betting). 2–6 seats, fixed 5/10 blinds, 1,000 play chips, standard hand rankings. No-limit full raises, short all-in calls and side pots. Short all-in raises below the minimum are intentionally not supported in this milestone; no rebuys, timers, seating changes during a hand, or tournament rules. Players who bust sit out. No real money.

## Evaluation roadmap
1. Single vs multiple workers: sustainable actions/sec and p95 action latency.
2. Compare least-table-count with round robin under heterogeneous load.
3. Replicate table events and snapshots, fence failed owners, replay committed events and measure recovery downtime and lost committed actions.

## Limitations
This is an in-memory prototype: a crashed worker loses its tables; the gateway does not pretend to recover them. No consensus, migration, persistence, bot tournament or replicated state yet. Worker health checks are request-time probes, not a failure detector. Next milestones: workload generator, metrics, replication and failover.
