# Fair background provider admission

## Scheduling

Catalog `Synchronizer.step` and `SourceIndex.prepare` mark their request context
as `catalog` and `source`. `Gate.run` queues these background operations in the
shared SQLite admission database. When both lanes wait, the lane different from
the last admitted background lane goes next; within a lane, tickets are FIFO.
If only one lane waits, it can use every available slot. The turn is per tracker,
shared between guest metadata and authenticated Jackett, not per solver process.

Foreground tickets always take precedence, after the active request finishes.
Neither background registration nor waiting holds a provider lease. Existing
authentication/unavailability backoff and rate limits remain authoritative.
Untagged background callers retain immediate deferral but cannot jump queued work.
An operation's own Deferred is propagated without replaying that operation.

Waiters poll local admission at most once per second, without invoking the tracker
or cycling through source jobs. After 60s of unsuccessful admission they return
Deferred for normal durable retry scheduling. The source worker retains its
existing 90s whole-preparation budget. Cancellation removes tickets in finally;
expired tickets from terminated processes cannot reserve a lane indefinitely.
`background_admissions` records actual admitted operations per provider/lane;
`background_turn` and `background_waiters` provide scheduling state. These additive
tables do not change persisted catalog or source-selection data.

## Verification and deployment

- Full backend suite: 274 passed. After adding admission counters, the ten
  background/user admission tests passed again, including cross-instance lane
  alternation, user precedence, independent providers, cancellation, expired
  tickets, backoff and no replay after an admitted operation defers.
- Deployed files: priority.py, jackett_gate.py, source_index.py, sync.py.
- Backup: `/var/backups/mcore/source-stages-1793915985`.
- Live check after API startup: cached search 82ms, refresh/tickets cleared by
  5.18s, cached card 84ms with 58 releases and search sources retained.
  The first check ran before the HTTPS listener was ready and failed to connect;
  retry after startup succeeded. Supervisors alone are not API readiness.

## Ten-minute observation

2026-11-06 01:00:53–01:10:53 MSK (2026-11-05 22:00:53–22:10:53 UTC).
Raw: `/var/lib/mcore/queue-observation-1793916053.jsonl`.
61 samples, 11 minute snapshots; 602.168s including final collection. The SSH
wrapper timed out later, but the observer's persisted end record confirms normal
completion and no observer process remained. No settings changed during the run.

| Metric | RuTracker | Kinozal |
|---|---:|---:|
| Admitted catalog operations | 42 | 32 |
| Admitted background source operations | 43 | 31 |
| Discovered releases added | 852 | 59 |
| Persisted inventories added | 35 | 4 |
| Newly visited archive pages | 21 | 0 |

RuTracker source-stage deferrals: 176 search + 48 download = 224 versus 3220
in the earlier observation (about 93% fewer). Completed source search/download
stages: 17/25. Counters are stage outcomes, not necessarily fresh network calls.
Both supervisors reported zero failures, no PID changes or stale worker samples.
RuTracker had approximately 60s of unavailable backoff; guest solver indicated
failure/backoff in seven samples. Kinozal solver indicated backoff in 18 samples;
its source stages recorded 50 download errors and 11 completed detail lookups.
Persisted bad-link checkpoints increased 266 → 292; snapshots do not identify
every download error cause. Metadata handles with peers averaged only 1.26.

The prior RuTracker run added 876 releases/31 inventories/22 pages; this run
added 852/35/21. This is modest observed improvement in inventory production,
not a controlled speedup claim: user waiters appeared in 29/61 samples (previously
zero), queue/peer state changed, and the old Kinozal quota hold had elapsed.
The primary confirmed result is fair admission with substantially less deferred
source-job churn. Peer availability and source acquisition still limit inventory
coverage; increasing the 1024 peer-worker limit is not justified (max active 18).
