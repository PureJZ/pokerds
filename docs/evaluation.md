# Evaluation plan

Use separate lab hosts for gateway, workers and workload generator when possible. Record CPU, network, Python version and configuration. Run the same commit and workload for every comparison. Restart the cluster between trials (tables and metrics are in memory). Repeat at least five times, randomize trial order and report variability. Never use synthetic results as measured values.

## 1. Scale-out
Run 1, 2, 3, 4 workers with gateway flag --replicas 0. For each, vary --tables and --concurrency at fixed hands and variant. Plot achieved actions/sec vs worker count and p95 latency vs concurrency. Report completed hands, errors and gateway bottlenecks. The benchmark excludes setup but includes hand-start requests in elapsed time. It is closed-loop, not a fixed arrival-rate generator.

## 2. Replication cost
Use two or more workers; compare --replicas 0 and --replicas 1. Plot p95 action latency and replica bytes per action. The zero-replica condition still keeps committed snapshots at the gateway.

## 3. Fault recovery
Start a hand from two browsers. Record the table ID, state version, turn, pot and hole cards. Stop the active worker. Refresh or act; record client-visible interruption and verify unchanged committed state and one new failover. Repeat with and without worker copies and report gateway recovery_ms_total delta plus client elapsed time (which includes failed RPC timeout). Do not claim gateway crash recovery or quorum safety.

## Example
```sh
python3 benchmark.py --tables 40 --hands 10 --concurrency 20 --csv trial.csv
curl http://localhost:8080/api/metrics
make test
```
The benchmark creates persistent in-memory rooms, so restart between runs. Bots always call/check/discard; they test transport and state handling, not poker strength.
