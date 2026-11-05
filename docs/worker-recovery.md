# Queue worker recovery, 2026-11-05

The source-index runner exited after SQLite reported `unable to open database
file` at 03:30 MSK. Catalog scanning last progressed at 06:36 MSK. Lifespan kept
references to tasks but never retrieved failures or restarted them until shutdown;
an active API therefore hid dead queue runners. No scanner traceback was available
before restart, so its original exception is not established.

Read-only `PRAGMA quick_check` returned `ok`. Under UID mcore in the production
mount namespace, the exact failed prepared-count query, grouped catalog queries
(including a temporary B-tree), a write transaction followed by rollback, and
temporary-file creation in /tmp, /var/tmp and /var/lib/mcore all succeeded.
There were 81 descriptors against a 65536 limit and 3.6 TB free. The original
transient file-access failure could not be reproduced; these checks do not prove
its historical cause or guarantee it cannot recur.

Catalog and source-index runners now have independent supervisors. Failures are
retrieved and logged immediately (including SQLite extended error names), child
tasks are drained by the runners, and retries back off from 2 to 60 seconds.
State is published every five seconds outside SQLite, including PID, failure
count, retry deadline and status. The independent health collector flags missing,
stopped, retrying or >90-second-old worker state even if API is responding.
This detects exited runners, not every possible network hang within a live task.

Deployment preserved the database and all download/history state. Online SQLite
backup and previous application files: `/var/backups/mcore/worker-recovery-1793863604`.
255 backend tests passed, including injected SQLite failure/recovery, cancellation
cleanup and dead-worker health reporting.

Two-minute production check: releases 203134 -> 203233 (+99), stored inventories
27441 -> 27489 (+48), visited archive pages 3395 -> 3397 (+2). Both worker
heartbeats stayed fresh with zero failures, and peer tasks peaked at 525. These
are recovery checks, not sustained throughput or complete coverage claims.
