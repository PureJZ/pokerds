# CS 339 final project evaluation plan

## Research question

Can independent game workers and incremental state replication reduce action latency and backup traffic while preserving a consistent poker hand through failures? How does a quorum-backed commit path trade performance for coordinator fault tolerance?

Primary metrics: successful poker actions per second, p95 end-to-end action latency, and backup payload bytes per action. Secondary metrics: recovery time, completed hands, failures, duplicate suppression and chip conservation.

## Experimental controls

Use a fresh cluster per trial, the same number of tables, hands, clients, poker variant, rules, and hardware. Record the git commit, host configuration, Python version, network topology, trial order and observed failures. Run at least five repeats per configuration where practical. Keep the human timer off and use benchmark.py's controlled call/check bots, not the interactive practice bots: the latter intentionally wait between turns and introduce strategy-dependent variability. Report raw measurements, not predictions.

## Three core graphs

1. **Scale-out throughput.** Plot actions/second against worker count at fixed concurrency, with separate lines for concurrency levels. Hold replication off and use identical workloads. Explain whether the gateway or single-host CPU limits scaling.
2. **Tail latency and replication cost.** Plot p95 action latency against concurrent clients, comparing snapshot/global lock, snapshot/per-table lock and delta/per-table lock. Also report backup payload bytes/action in a compact table (or a fourth graph if space permits). Distinguish attempted JSON payload bytes from total network bandwidth.
3. **Recovery latency.** Compare worker failure recovery with zero and one backup. Report distribution of client-observed recovery time and verify unchanged committed hand state and duplicate safety. Both baseline modes retain the coordinator cache; a no-backup trial is not a disk-loss test.

Optional experiment: compare a quorum-backed setup with the single-coordinator baseline under the same workload, noting that quorum mode uses full-state CAS and a different deployment topology. Demonstrate gateway/member failure and fail-closed behavior without claiming whole-host fault tolerance.

## Commands

Small smoke workload first:
```sh
python3 run_experiments.py --workers 1,2 --concurrency 2 --tables 4 --hands 2 --repeats 1 --out smoke
python3 compare_replication.py --workers 2 --concurrency 2 --tables 4 --hands 2 --repeats 1 --out smoke_compare
python3 chaos_benchmark.py --trials 1 --csv smoke_chaos.csv
```

Final local runs (adjust to available time and resources):
```sh
python3 run_experiments.py --workers 1,2,3 --concurrency 5,10,20 --tables 24 --hands 5 --repeats 5 --warmup 1 --raw-samples --out final_scale
python3 compare_replication.py --workers 3 --concurrency 5,10,20 --tables 24 --hands 5 --repeats 5 --out final_replication
python3 chaos_benchmark.py --trials 10 --csv final_chaos.csv
```

If multiple Williams lab hosts are authorized, put workers on separate machines and run the benchmark from another machine. Keep worker RPCs on the private network, set a shared worker key, and record hostnames/topology privately in experiment notes. The local automated runner starts processes on one host; it does not orchestrate remote hosts. Do not label its graphs multi-machine results.

## Seven-minute presentation

- 0:00–0:45 motivation and research question
- 0:45–2:00 architecture: authoritative per-table state, gateway routing, worker replication and recovery
- 2:00–2:45 implementation and optimization: state deltas, checkpoints, locks
- 2:45–4:45 three measured graphs and interpretation
- 4:45–6:15 live bot-table demo, identify worker, kill that worker, observe recovery and continue the same hand
- 6:15–7:00 limitations, lessons, future work (quorum mode as extension)

Keep a screenshot or recording of a completed demo in case the live environment fails. Do not substitute that for the required live demo without permission.

## Paper and submission

Use a 5–7 page two-column LaTeX paper: introduction, background/related work, design and implementation (architecture figure), evaluation (roughly three graphs plus analysis), tool use/reflection, future work, conclusion. Clearly disclose AI assistance and external libraries/tools in accordance with course policy. Submit source only using the assignment's submit script, and the paper and slides as PDFs on Glow per the assignment summary; confirm the paper destination with the instructor because the detailed text also mentions GitLab. Do not include credentials, journals, generated data, binaries, dependencies or result archives in the source tarball.
