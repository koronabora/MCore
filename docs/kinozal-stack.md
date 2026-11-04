# Dedicated Kinozal stack: staged migration

The operator configured `kinozal-magnet` on the second Jackett. Provider routes
are activated through `[jackett.endpoints.kinozal]`: URL, API key file and solver
gateway URL. MCore search and independent tracker monitoring use these settings.
Direct metadata requests use independent admission/cooldowns for each gateway.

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

Old opaque Kinozal download links are treated as expired locally, triggering the
existing bounded same-release lookup on the new indexer. They are not forwarded
with old credentials to the new instance. Existing magnets, torrent files and
catalog inventories remain usable. Downloads and redirects are restricted to the
configured provider's origin.

The second watchdog timer controls only mcore-flaresolverr-kinozal and has a
separate restart timestamp. Both gateways retain one-worker admission and backoff.
Backend validation: 248 tests passed, including independent solver failure
backoff, per-provider credentials, old-link recovery signaling and origin checks.
