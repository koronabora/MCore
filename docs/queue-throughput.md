# Queue throughput tuning, 2026-11-05

Baseline 60.26-second observation: RuTracker discovered releases 124186 ->
124210, stored manifests 26119 -> 26121; Kinozal releases 20349 and manifests
366 unchanged. Source jobs completed are not a monotonic throughput counter:
refresh can invalidate completion while retaining the prior inventory. There
were only 33-34 prepared pending sources, far below the 1024 peer-stage limit.
RuTracker discovered archive pages: 2549, ever visited: 1683. Kinozal: 86 / 54.
These are discovered-page counts, not full tracker coverage.

Changes:
- Independent serial Synchronizer workers per configured provider; one provider's
  browser latency no longer blocks the other provider's discovery. Cancellation
  awaits both workers. Shared Jackett/solver admission remains authoritative.
- Remove the unconditional >=10s sleep after every synchronization job. Worker
  housekeeping yields 0.1s after work and sleeps 1s if idle. Progress aggregation
  is limited to once per 10s instead of scanning the catalog after every job.
- Fair cycle favors archive discovery: archive/archive/detail/archive/screenshots/
  search. Detail and screenshot enrichment remain scheduled for unopened releases.
- Production Jackett post-request interval 3 -> 1s; each solver post-request
  cooldown 5 -> 1s, matching local metadata cooldown and sync page enqueue delay.
- Solver busy/cooldown responses with Retry-After defer work without falsely
  incrementing release failure attempts or imposing a five-minute job penalty.
- SourceIndex fills its durable handoff directly from existing release magnets,
  at most 32 per pass and within the existing peer backlog limit. This path never
  calls Jackett; website preparation retains its separate two-task budget.

The peer-stage limit remains 1024, with a reserved foreground slot. Metadata wait
budget stays 60s: reducing it would reject slow but valid peers. Genuine failure,
authentication and repeated browser-failure backoffs remain in force. Completed
inventory caching and regular refresh horizons are preserved.

Validation: 250 backend tests passed before rollout, including concurrent provider
workers, cancellation, saved-magnet handoff, independent gateway backoff, and
per-provider credentials/download-origin restrictions.

Live verification exposed an OS-level bottleneck: the service's soft open-file
limit was 1024, despite its much higher hard limit. At approximately 405 active
metadata jobs, SQLite failed to open the database and the worker exited. Set
LimitNOFILE=65536 for MCore; the BitTorrent connection cap remains unchanged.
SourceIndex now exports source-index-stats.json with active/preparing counts,
ready handoff count, limit and timestamp, and logs fatal worker exceptions.
Saved-magnet candidate selection uses a partial SQLite index and a small batch;
website-preparation candidates remain bounded to 128 rather than inheriting the
1024 peer frontier. This avoids repeatedly parsing the full release JSON catalog
while filling peer slots and keeps foreground API work responsive.

Initial post-tuning 120.33s sample: stored inventories increased by 12 (11
RuTracker, one Kinozal), versus two in the 60.26s baseline. This sample was
interrupted by the descriptor exhaustion and browser challenge timeouts, so it
does not establish sustained throughput. The solver backoff correctly remained
enabled after challenge failures rather than immediately repeating requests.

After raising the descriptor budget, a 120.32s observation found 377 additional
releases (280 RuTracker, 97 Kinozal), 12 additional visited archive pages (7/5),
and 14 additional stored manifests (12/2). Approximate observed rates: 188 new
releases/min, six archive pages/min, seven new inventories/min. Source job
completion rose by 40, including reprocessing cached inventories; this is not
40 newly discovered inventories. These short samples are workload-dependent.
The worker reached 553 active tasks; later most available magnets entered retry
after peer metadata timeouts (542 pending releases report that error). Capacity
1024 does not guarantee enough prepared, responsive swarms to occupy every slot.
