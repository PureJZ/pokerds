# Experimental quorum deployment

Provision a three-member etcd v3 cluster on authorized private hosts with durable storage, peer/client TLS and appropriate access controls. etcd uses Raft; do not expose its client ports publicly. The Python prototype uses its v3 JSON HTTP API and currently supports endpoint URLs but not client certificate configuration, so run it only on an isolated network or use a local authenticated TLS proxy. This is not an Internet-ready deployment.

Start the usual game workers. Then start two independent gateways using identical worker order and etcd namespace:

```sh
python3 quorum_server.py --port 8080 --workers http://127.0.0.1:9001,http://127.0.0.1:9002 --etcd http://ETCD1:2379,http://ETCD2:2379,http://ETCD3:2379
python3 quorum_server.py --port 8081 --workers http://127.0.0.1:9001,http://127.0.0.1:9002 --etcd http://ETCD1:2379,http://ETCD2:2379,http://ETCD3:2379
```

Replace placeholders with real authorized endpoints. Both gateways expose the same lobby and room IDs. To simulate gateway failure, stop one and access the same room on the other; independent seat credentials may need to be transferred privately or a reverse proxy should keep the browser origin stable. No automatic browser gateway failover is bundled. Use a separate namespace per experiment.

## Safety argument and limits

Every successful mutation CASes the etcd modification revision it read. A racing gateway may compute a conflicting transition, but only one can commit at that revision. A failed CAS returns 409; clients refresh. If etcd returns an ambiguous write error, the gateway returns 503 rather than retrying blindly. Action IDs support deduplication on refresh/retry within a hand; create/join/start/control do not guarantee retry idempotence. Lost quorum prevents authoritative reads/writes. This depends on etcd's guarantees, not a new consensus implementation.

Worker selection is opportunistic; workers only compute speculative state, so old workers cannot independently commit. Timer expiry uses CAS and requires synchronized clocks. Full state is stored in etcd per mutation, so this mode is a consistency comparison rather than a delta replication optimization. The default worker-replication baseline remains independently runnable. Admin migration and tournament APIs are not yet implemented in quorum mode.

Test against the in-memory CAS test double with make test. A real etcd integration test, majority-loss partition test and measured multi-machine experiment are still required.
