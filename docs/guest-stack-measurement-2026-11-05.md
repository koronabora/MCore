# Guest/authenticated stack: ten-minute observation

Production revision: `a6b7be0`. Window: 2026-11-05 17:03:16–17:13:16 UTC
(20:03–20:13 MSK). Configuration unchanged. 61 ten-second samples and 11
minute snapshots; observer duration 602.003s including final collection.
Raw evidence: `/var/lib/mcore/queue-observation-1793898196.jsonl`.

## Throughput and coverage

| Metric | RuTracker start → end | Delta |
|---|---|---|
| Discovered release jobs | 217971 → 218847 | +876 (87.6/min) |
| Persisted inventories | 32123 → 32154 | +31 (3.1/min) |
| First-visited known archive pages | 3963 → 3985 | +22 |
| Known archive pages | 4323 → 4342 | +19 |
| First-completed detail jobs | 618 → 623 | +5 |
| First-completed screenshot jobs | 6416 → 6555 | +139 |
| Releases with source_files rows | 28666 → 28696 | +30 |
| Stored source_files rows | 158155 → 158342 | +187 |

Inventories added per minute: `0,4,5,3,4,3,5,7,0,0`.
Releases added per minute: `89,149,44,140,109,90,92,66,14,83`.
Inventory coverage at end: 32154/218847 (14.7%). Remaining known archive
frontier: 357 pages. Neither figure establishes complete tracker coverage.
Completed source jobs rose by only 22; use persisted inventory totals for coverage,
since job completion state can change independently of retained inventory data.

Kinozal remained at 52303 releases and 413 inventories. All 935 currently known
archive pages had already been visited. Detail and screenshot coverage each grew
by eight; archive refreshes continued. Acquisition remained under its existing
quota hold until 2026-11-06 00:10 MSK (not a confirmed tracker reset time).
Minute lookback snapshots sum to 15 Kinozal archive successes, but these are
refreshes, not newly visited pages; lookback sums are not exact request counters.

## Channels and recovery stages

- Guest RuTracker solver busy in 40/61 samples; authenticated solver in 0/61.
  These are sampled states, not exact time utilization. Authenticated Jackett
  can serve requests without invoking its solver, so this does not mean no
  authenticated requests occurred.
- Shared RuTracker admission busy in 46/61 samples. One `unavailable` backoff
  appeared at ticks 47–52, approximately 60 seconds, then recovered. Its initiating
  error is not identified by these snapshots. Guest gateway reported no failures.
- Source-stage deltas: search 2014 attempts, 45 successful stages, 1969 deferred;
  download 1262 attempts, 33 successful stages, 1229 deferred; detail 22 attempts,
  all deferred. No errors recorded in these stage counters. Successful stages
  are not necessarily unique network requests, nonempty results, or inventories.
  In particular, deferred attempts must not be counted as tracker traffic.
- Checkpoints grew 64 → 109, all recording completed recovery searches. No
  bad-link records appeared; this window does not demonstrate avoided expired-link
  retries. Background catalog title-search coverage stayed unchanged as intended;
  source-recovery searches still use authenticated access.
- Kinozal solver busy in 46/61 samples, with failure/backoff indicated in eight
  samples (maximum failure count one), despite healthy worker supervisors.

## Health and limiting factors

No PID changes, stale worker samples or supervisor failures. No foreground waiters
were observed; this passive batch does not test interactive latency under load.
Active source work: mean 5.97, maximum 34 against limit 1024. Metadata handles:
mean 7.49, maximum 14; handles with peers mean 2.1, maximum five. At the end there
were four metadata handles, none with peers, and no active RuTracker source task.
Pending RuTracker jobs with saved magnets: 236 → 238; due magnets at end: zero.
The persisted prepared count (760) is therefore not immediately runnable supply.
Peer-unavailable job records rose 840 → 843; these are retained job states, not
an error-event counter. FDs ranged 80–142; RSS 1796796–2029808 KiB. This short
window does not establish a memory leak.

The guest discovery route works, but inventory acquisition remains the bottleneck:
the discovered-release backlog without inventory grew by 845. Raising the peer
worker limit is not justified by observed activity. The next optimization to test
is fair background scheduling between archive discovery and source preparation
inside shared provider admission, plus retries scheduled for admission readiness
instead of repeated deferred attempts. Guest topic/magnet enrichment should get
bounded turns so runnable source supply is replenished. Preserve foreground
priority and shared authentication/quota backoff. Validate with another fixed
measurement; avoid assuming that a second solver creates independent provider slots.

An older ten-minute run reported +1900 releases/+282 inventories/+41 pages.
This run is lower, but differing queue state, peer availability and backoff prevent
a causal comparison. There is no demonstrated speedup from the guest split yet.
