# PokerDS

Play-money distributed poker for Williams CS 339. Milestone 2: browser lobby, authoritative table workers, multiple variants, replication and request-triggered worker recovery. No money, payments or accounts.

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
The gateway checks worker health when creating tables, assigns tables by least table count or round robin, and tracks the current owner independently of the table ID. Each successful mutation produces a complete private snapshot. The single gateway serializes requests per table, retains the committed snapshot in memory, and synchronously attempts to copy it to another worker before replying. If the primary fails, the gateway restores the last committed snapshot on a healthy worker (preferring a matching backup), then retries the request. Workers serialize mutations with a lock; action IDs deduplicate retries within the current hand. Private hole cards and deck are never included in another player's view before showdown. Browsers receive committed state via server-sent events (SSE); HTTP POST carries actions. Polling fallback and a low-rate owner health probe remain.

## Game rules
Hold'em, Omaha (exactly two hole cards), Crazy Pineapple, Pineapple (discard after preflop betting), Short Deck (flush beats full house; A-6-7-8-9 straight), Double Board (split each contested pot), and Discard & Reveal (three hole cards; discard then expose one after flop betting). Custom rules allow 2–5 hole cards, 1–2 boards, optional discard/reveal, short deck, and exactly-two evaluation. Configurable seats, play-chip stack and blinds, subject to deck capacity. No-limit full raises and short all-in raises; a short raise does not reopen betting for players who already acted (cumulative short-raise reopening not yet modeled). No rebuys, turn timers or tournament rules yet. No real money.

## Evaluation roadmap
1. Single vs multiple workers: sustainable actions/sec and p95 action latency.
2. Compare least-table-count with round robin under heterogeneous load.
3. Compare zero versus one worker backup; measure replication bytes, action latency and request-triggered recovery.

## Limitations
Worker failures can be recovered while the gateway remains alive. By default state is in memory; optional --journal enables local SQLite recovery after a gateway restart. No consensus, distributed durable log, independent leader election, or network-partition safety if clients bypass the sole gateway. Backup writes are best effort: when no backup is reachable, play continues with the gateway copy and a degraded-commit counter. Worker RPC is trusted and exposes private snapshots; isolate worker ports. Joins and starts do not have cross-request idempotency keys. Health checks and failover are request-triggered. A failed primary may retain stale in-memory tables; only the gateway routes actions. No proactive rebalancing. Manual live migration is supported through the admin endpoint.

## Replication demo
Run the three processes above, create and join a table, start a hand, and stop the worker listed in Table info. The next poll or action restores the committed snapshot to an available worker, including deck order and retry history. The table ID stays unchanged. Inspect `curl http://localhost:8080/api/metrics` for recovery counts and replica writes. Use gateway flags `--replicas 0` to disable worker copies (the gateway still retains snapshots), or `--policy round-robin` to change placement.

## Optional persistence and live migration

Start the gateway with `--journal state.sqlite` to durably retain committed snapshots on the gateway's disk. Restart with the same ordered worker list and journal; each table is restored on demand. Run only one gateway per journal. The file contains private cards and credentials; never commit it. Gateway machine/disk loss is not covered.

Set `POKERDS_ADMIN_TOKEN` in the gateway environment to enable manual migration. Use the table ID and destination worker index:

```sh
curl -X POST http://localhost:8080/api/admin/migrate -H 'Content-Type: application/json' -d '{"admin_token":"YOUR_TOKEN","table":"TABLE_ID","worker":1}'
```

Migration serializes against table mutations, restores the committed snapshot on the destination and changes the sole gateway's route. The old worker may retain a stale copy. Browser updates use SSE, not WebSockets. For evaluation, keep journal mode constant unless measuring its cost.

## Automated evaluation

```sh
python3 benchmark.py --tables 40 --hands 10 --concurrency 20 --csv trial.csv
python3 bot_tournament.py --hands 20 --repeats 2 --csv league.csv
python3 chaos_benchmark.py --trials 5 --csv chaos.csv
python3 run_experiments.py --workers 1,2,3 --concurrency 5,10,20 --repeats 3 --out experiments
```

The experiment runner starts fresh local processes for each trial, writes raw observations to CSV, and generates three SVG graphs. These are **same-host** measurements, useful for development and replication comparisons, not evidence of physical-machine scale-out. See docs/evaluation.md for lab-machine methodology.

## Incremental replication and table isolation

The baseline is preserved at branch baseline/full-snapshot. Workers now default to independent table locks; start workers with --lock-scope global for the original lock design. Gateway flag --replication snapshot sends a complete checkpoint on each changed state; --replication delta (default) sends versioned, hashed state-field changes and checkpoints every --checkpoint-every updates (default 16). Missing or divergent replicas request a fresh checkpoint. Recovery replays the retained checkpoint and records. These are state-change records, not deterministic command events; the primary still returns a full snapshot to the gateway. The metric replica_bytes counts attempted serialized gateway-to-backup payload bytes, excluding HTTP framing; it is not total network bandwidth.

## Activity-aware placement and rebalancing

Gateway policies now include random, weighted, and two-choice. Weighted load = table count + exponentially decayed recent mutations (30-second half-life); this is an application-level load proxy, not CPU utilization. The admin endpoint POST /api/admin/rebalance performs at most one improving migration per invocation, with a minimum load gap of 5 and per-table cooldown of 30 seconds. It is not an automatic background scheduler. GET /api/events exposes the last 200 migration/failover records without private card data. All ownership remains centralized at one gateway.

## Clean invite links and remote access

Rooms have stable browser URLs such as `http://localhost:8080/table/0-0123456789abcdef`. Old hash links still work. The lobby accepts a full invite link or room code. The invite never includes the player's seat token. Set the canonical browser-facing origin using `--public-url https://poker.example.org` or the environment variable `POKERDS_PUBLIC_URL` (also works with make run). It must be an origin with no path, query or fragment. This is a configuration setting, not a hosting service or DNS registration. Without it, invitations use the current browser origin, except known ChatGPT preview hosts, which offer room-code sharing instead.

For SSH forwarding, every player can independently run `ssh -N -L 8080:localhost:8080 USER@GATEWAY_HOST` from their computer, then open the same localhost link (same local port, same remote gateway). If players forward different local ports, use the room code from their own PokerDS lobby. For a shared network address, obtain authorization and use a properly configured HTTPS reverse proxy and canonical domain; do not expose the private worker ports or treat this teaching prototype as public-production ready.

## Player experience

Rooms may be unlisted and optionally password-protected for seating. Passwords are salted PBKDF2 hashes in private snapshots; passwords and hashes are not returned by public views. Anyone who knows the room ID can still spectate public game state, including chat; this is **not** confidential spectator access. Share passwords separately. Seated players can chat, sit out the next hand, rebuy when busted between hands, and leave between hands. Recent public hand history excludes unrevealed cards. The controls are replicated like poker actions; chat, sit-out and rebuy requests are not independently retry-deduplicated. No real money.

## Turn clocks, replay and automatic rebalancing

Select a turn clock when creating a room (0/off or 5–180 seconds through API). A gateway maintenance thread commits timeout actions, including check if free, fold facing a bet, or first-card discard/reveal. Deadlines and turn serials replicate with the table. Server clocks must be synchronized when using multiple hosts. The gateway can also run adaptive balancing with --rebalance-interval 15 (seconds); default 0 is off. Recent public replay stores at most 24 frames for each of the last 5 hands; it excludes hidden cards and is not a full permanent audit log.

## Cluster administration and worker authentication

Set POKERDS_ADMIN_TOKEN to a strong secret on the gateway and visit /admin. The console reports live worker load, ownership, replication, migration/failover events and timeout counts, and allows controlled migration/rebalancing. Set the same POKERDS_WORKER_KEY on every worker and gateway to require a shared HTTP header for all worker RPCs. This is optional for local tests; use it on trusted remote deployments and never expose worker ports. It is not encryption. Use an authorized HTTPS reverse proxy for browser access, keep secrets out of Git, and do not expose this prototype publicly without rate limits and further review. Admin tokens are held in console memory and sent in POST bodies, not URL query strings.

## Network fault injection

`python3 -m unittest test_network -v` runs actual HTTP worker traffic through controllable proxies. It injects a gateway-to-primary partition, duplicated action RPC, dropped post-execution response, and delayed backup update. Tests check chip conservation, monotonic version, duplicate suppression and stable ownership after a healed old worker. This does **not** establish split-brain safety across multiple gateways, which are not supported yet.

## Distributed bot elimination tournament (experimental)

Start a gateway with POKERDS_ADMIN_TOKEN set. Run the workload client with the same token in its environment:

```sh
python3 tournament.py --players 24 --table-size 6 --stack 200 --rounds 30
```

The runner schedules concurrent tables, waits for all hands at a round barrier, verifies total chip conservation, removes busted players, redistributes surviving players and increases blinds every three rounds. It writes actual results to tournament_results.json. Each round uses fresh unlisted seeded tables; old tables remain historical game objects and are not part of the active tournament roster. This is a bot-only, single-process coordinator experiment, not a durable tournament service or atomic cross-table transfer protocol. If the round limit is reached before elimination completes, no winner is declared. Restart the cluster between experiments.

## Experimental quorum-backed multi-gateway mode

The default server remains the tested single-coordinator implementation. An alternative gateway in quorum_server.py uses an externally provisioned etcd v3 cluster as the replicated state authority. Each worker computes a speculative transition without storing authoritative state; a linearizable etcd read plus atomic revision compare-and-swap commits exactly one candidate. Multiple gateways share the same namespace and ordered worker list. See docs/quorum.md. The gateway fails closed on coordination loss rather than accepting conflicting writes. Unit tests use a linearizable CAS test double; a real three-node etcd deployment and network-partition evaluation are still required. Admin console/migration and seeded tournaments are not available in this mode. No separate worker replicas are used; etcd replicates full state.

### Quorum-mode retry safety

Create, join, start, action and player controls accept optional request IDs. The quorum gateway stores up to 128 recent request receipts per table atomically with state. A repeated identical request returns the original seat token for join or the current state projection for other operations; a conflicting payload with the same ID is rejected. IDs must be unique, unpredictable and treated as private for join. Room creation derives a stable room identifier from its request ID. This is bounded deduplication, not perpetual exactly-once delivery. The browser automatically retries transient failures with the same ID only in quorum mode.

## One-command quorum cluster (Docker Compose)

Docker with Compose v2 is optional; the ordinary `make run` still needs only Python. For a disposable local lab cluster:

```sh
export POKERDS_WORKER_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
make quorum-up
```

Open http://localhost:8080. This runs 3 etcd members, 2 speculative game workers, 2 independent gateways, and an Nginx front door. Only the loopback proxy port is published. If 8080 is taken, export POKERDS_PORT=8088 before launch. All containers are on a private Compose network; this is a single-host lab topology, not public production deployment. The etcd data volumes survive normal shutdown (`make quorum-down`); use a new Compose project or deliberately remove its volumes only for disposable experiments. The Nginx front door is itself a single point of failure. The separate real-quorum GitHub Actions workflow starts a disposable cluster, stops a gateway and one etcd member, verifies operation, then removes a second member and verifies failed-closed behavior and recovery. `make quorum-test` is destructive to running services; run it only on a disposable test cluster. Do not run against active games.

### Default-mode retry receipts

The ordinary single-coordinator gateway also stores up to 128 command receipts in the replicated table snapshot. Requests with a stable ID can be deduplicated across worker migration or gateway journal restart. A duplicate join returns the same seat credential; repeated create returns the same room. Browser retries use the same ID within a single request attempt sequence. Old IDs may be evicted and are not a permanent exactly-once guarantee. Keep join request IDs private. The quorum mode also retains its own atomic receipt ledger.

### Reproducible benchmark trials

The load generator supports `--warmup-hands`, `--stack` and `--samples raw.csv`. Busted bots rebuy between hands; action latency excludes rebuy and hand-start requests, while wall-clock throughput includes their cost. Trial order is randomized with a recorded seed in the scale runner; game decks still use secure random shuffling, so the seed controls experiment order, not dealt cards. `run_experiments.py --raw-samples` retains per-action observations and writes metadata.json with commit, platform, CPU count and workload parameters. CI executes small end-to-end benchmark, graph-generation and chaos smoke tests. Local process trials must not be represented as multi-host results.

## Launch a multi-worker cluster without Docker

```sh
make cluster
# or configure worker count, policy, and durable recovery:
python3 launch_cluster.py --workers 4 --policy weighted --journal cluster.sqlite
```

The launcher creates separate loopback processes, sets an ephemeral worker RPC key unless provided, displays process IDs for failure testing, and cleans up children when stopped. It does not respawn killed workers, so deliberate failures remain visible. It enables automatic rebalancing every 15 seconds by default; use --rebalance-interval 0 for fixed-placement experiments. Existing SSH port forwarding works unchanged.

For heterogeneous-load experiments on fresh clusters, use `python3 skew_benchmark.py --tables 12 --hot 3 --hands 4 --hot-multiplier 5 --out skew.csv`. Compare fixed `--policy least`, `weighted`, `two-choice` and `round-robin` configurations, keeping the rebalance interval constant. The script records application activity imbalance (max worker score / mean), before/after assignments and new-room placement. This is not CPU utilization; completed hot workloads can decay while subsequent rooms are created.

## Deploy a password-gated HTTPS demo

See [the hosted deployment guide](docs/deployment.md#hosted-class-demo-recommended). Provision your own authorized Docker VPS and DNS hostname, then run `python3 deploy/setup_hosted.py YOUR_HOSTNAME` and `make hosted-up`. The hosted Compose overlay adds Caddy-managed HTTPS, shared demo credentials, global Nginx resource limits and automatic container restarts without changing the local development defaults. No hosting account or domain is automatically created.

### Lobby and mobile play

The lobby now supports live room search, variant filters and available-seat filtering, plus three browser-local table themes. The game includes a synchronized bet slider, mobile-sized controls, spectator/seat status and guarded reconnect handling. Lobby polling is throttled to reduce repeated full-cluster scans. Browser-level tests are separate from the server unit tests.

### Hosted administration

The quorum deployment supports a read-only authenticated /admin console. The hosted setup generates a separate admin secret in .env.hosted. Existing deployments can append POKERDS_ADMIN_TOKEN with a freshly generated secret. Table ownership and workers are visible; migration/rebalancing controls are disabled in quorum mode. Commit and conflict counters are local to the responding gateway and can vary when requests are load-balanced. This is not aggregated monitoring.

## Practice bot tables

Select a number of bots (at least one seat remains for a human), then join and start a hand. The Practice button prefills a private six-seat room with five bots and no human timer. Bots act after a short replicated deadline, even with the human timer off. They use only their own cards and public betting information, with casual, balanced or aggressive heuristics; they are not GTO solvers. Busted bots rebuy between hands, and human players still rebuy explicitly. Automated actions use the existing serialized worker mutation or quorum CAS path, rather than a browser-side game engine. The browser keeps card elements stable across updates and disables card animations to eliminate turn flicker. Public game views mark bots without revealing their seat tokens. The ordinary benchmark remains a separate controlled workload for reproducible performance measurements.

## CS 339 evaluation and demo

See [the final-project evaluation plan](docs/evaluation-plan.md) for controlled workloads, three core graphs, a seven-minute demo outline and submission requirements. Use `make cluster` to launch the default worker architecture; the built-in practice bots make a one-human demo possible. The separate benchmark bots intentionally omit human-style delays.

### Automated evaluation

Run the CS339 evaluation workflow from GitHub Actions to collect three independent single-host benchmark suites. Each suite runs on its own runner; compare configurations within a suite, not raw times across runners. Each artifact includes CSV measurements, environment information, summaries and SVG charts. The scale and replication suites use three repeats, and recovery uses ten trials per backup count. These are not Williams multi-host measurements.
