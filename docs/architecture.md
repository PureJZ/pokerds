# System design

The public gateway is the sole routing authority. Workers own mutable table state, while the gateway serializes mutations per table and receives a complete snapshot from the owner. It optionally commits that snapshot to local SQLite before updating its in-memory committed copy. It then attempts synchronous worker backup writes before responding. Backup failure is tolerated and counted; this is not quorum replication.

## Failure model
- Worker crash or lost RPC response: restore the last committed snapshot on a reachable worker and retry. A timed-out worker mutation that was never committed is discarded.
- Gateway process crash: recover with the optional local journal and identical ordered worker addresses. Without the journal the registry is lost.
- Gateway disk or machine loss: unsupported. Multiple active gateways are unsupported.
- Client response loss: action request IDs are deduplicated within a hand; create, join and start do not yet have client retry keys.
- Internal worker endpoints are trusted; do not publish them. No TLS or authenticated worker transport yet.

## Live migration
The gateway locks the table, restores the committed state on the destination, durably updates ownership if journaling is enabled, switches the route and refreshes backups. The former worker can retain stale state but is no longer routed to. This is coordinator-mediated routing, not independent fencing.

## Browser updates
SSE sends only the seat-specific projection of the committed snapshot. POST requests carry commands. A condition variable wakes streams after commits or owner changes; periodic probes detect failures during idle gameplay. This design supports server push without requiring a WebSocket dependency.

## Evaluation
The local process-kill experiment is repeatable:
```sh
python3 chaos_benchmark.py --trials 10 --csv chaos.csv
```
It records client-observed failover latency, coordinator recovery latency, state equality, and duplicate-action safety. It is a same-host process failure experiment, not a network-partition or multi-host experiment. Run separate physical-machine trials for scale-out claims.
