# Dedicated Kinozal stack: staged migration

The second stack is running, awaiting operator indexer setup. Production MCore
and monitor routing still use the original Jackett and solver. Do not remove
Kinozal from the original Jackett until routing is migrated and verified.

| Component | Existing stack | Kinozal stack |
| --- | --- | --- |
| Jackett container | mcore-jackett | mcore-jackett-kinozal |
| Jackett localhost port | 9117 | 9118 |
| Solver container | mcore-flaresolverr | mcore-flaresolverr-kinozal |
| Solver localhost port | 8191 | 8194 |
| Private host gateway port | 8193 | 8195 |
| Gateway service | mcore-solver-gate | mcore-solver-gate-kinozal |

Each gateway owns one browser slot and its own cooldown/backoff. The new service
sets SOLVER_UPSTREAM_URL=http://127.0.0.1:8194/v1; the default stays unchanged.
Containers use the same installed image identities as the original pair,
automatic restarts, bounded logs, and 1 GiB Jackett / 2 GiB solver memory limits.
New Jackett has separate persistent storage under
/var/lib/mcore-indexers/jackett-kinozal, a fresh API key, and the existing UI
authentication settings. No indexer configuration was copied.

Operator access:
`ssh -p 64832 -N -L 9118:127.0.0.1:9118 kot@navint.space`
then http://127.0.0.1:9118/UI/Dashboard . Add Kinozal (`kinozal-magnet`) and use
the UI Test action. Solver URL is already set to http://172.18.0.1:8195.

Next stage after operator setup: provider-specific Jackett URL/key routing in
MCore and monitor, provider-specific direct metadata solver routing and cooldowns,
download URL compatibility for persisted old links, and second-stack watchdog.
Verify both providers before asking the operator to remove the old Kinozal entry.
