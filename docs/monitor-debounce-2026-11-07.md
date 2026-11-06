# Notification debounce — 2026-11-07

Repeated minute-scale collection failures produced paired incident/recovery
messages. A journal sample at 02:18–02:21 MSK also showed an expected admission
`Deferred: Jackett unavailable; retry in 8s` logged as a catalog exception.

Implemented persisted incident/recovery timers, category-specific delays and
stable recovery as documented in `telegram.md`. Delivery still requires explicit
acknowledgement; unsuccessful sends remain pending. Critical service/API checks
retain two-sample confirmation. Queue read failures retain their recent valid
snapshot and duplicate stale-queue/database findings are collapsed. SQL budgets
are bounded at five seconds for queues and two for user activity. The expensive
due-detail ID set is skipped when there are no pending identity rechecks.

Expected background refresh admission/pause outcomes now log at debug; unexpected
exceptions still produce error tracebacks. Complete collector failures require
15 continuous minutes before their fallback notification.

Verification: **290 tests passed**, including incident/recovery flapping,
restart/legacy state, failed delivery retries, prompt critical alerts, collector
failure reset, snapshot retention/deduplication and expected deferral logging.

Deployed health.py, notifications.py, catalog.py and mcore-top.py. Backup of prior
code and Telegram delivery state:
`/var/backups/mcore/monitor-debounce-1794007825`.
MCore and monitor restarted; both supervisors running with zero failures,
MCore PID 1336227. All deployed files matched tested repository copies.

Passive live checks returned healthy HTTPS API and fresh queue snapshots without
collection errors. A transient `unable to open database file` observation in the
actual monitor was not delivered and cleared; a subsequent RuTracker error had
a persisted `since` timer with `notified=false`. This verifies suppression in the
running monitor, not a claim that transient tracker/SQLite failures have ceased.
No synthetic Telegram notification, tracker probe, Android build or emulator
was used for verification.
