# Shared tracker browser admission control

MCore and Jackett must both use the private `mcore-solver-gate` endpoint, port
8193 on the Docker bridge gateway. The gateway forwards to localhost:8191.
It must run with **one uvicorn worker**; never bind it to a public interface.
UFW must allow TCP 8193 from the indexers subnet **on its Docker bridge only**
to the bridge gateway address. Verify `/health` from inside the Jackett container;
a successful host request alone does not test the container's firewall path.

- One in-flight browser request across both producers; no unbounded queue.
- Excess requests get HTTP 503 and Retry-After instead of starting more Chrome
  processes. Callers use their existing durable retry jobs.
- Five seconds between successful requests; failures open a global cooldown of
  60, 120, 240, 480, then 900 seconds. Successful requests reset the failure count.
- Upstream challenge budget is 60 seconds; total gateway upstream deadline 75s.
  A disconnected caller does not release the occupied slot early.
- MCore detail requests are serialized and honor Retry-After. Synchronization
  sleeps at least 10 seconds; failed durable jobs retry after 5 minutes,
  exponentially increasing to 24 hours.
- Persistent FlareSolverr sessions are disabled so browsers cannot outlive the
  request slot. Current MCore and Jackett requests do not use sessions.

The watchdog checks `/health` every 30 seconds. After three consecutive Chrome
startup or transport failures, it restarts **only `mcore-flaresolverr`**, and only
when idle with at least 30 seconds of cooldown remaining. Restarts are limited
to one per 15 minutes, persisted across watchdog invocations. Challenge rejection
alone never triggers a container restart. MCore and Jackett are not restarted by
this watchdog. The unprivileged gateway has no Docker socket access.

Diagnosis on 2026-11-03 found a backlog of up to 47 requests, 60-second challenge
timeouts and a Chrome startup failure. Subsequent requests succeeded in 12–23s.
There was no observed OOM kill; the single Chrome startup failure does not prove
memory exhaustion or an IP ban. Global admission control removes overlapping
browser pressure, while the watchdog handles recurring startup failure.

Checks: `systemctl status mcore-solver-gate mcore-solver-watchdog.timer`,
`journalctl -u mcore-solver-gate -u mcore-solver-watchdog`, and the private `/health`
endpoint. Existing FlareSolverr logs should no longer accumulate a request queue.
Direct diagnostic calls to port 8191 bypass admission control: use the configured
gateway for live checks.

Deployment verification (2026-11-03): 18 targeted tests passed, including
50 simultaneous callers, cancelled callers, escalating cooldown, Chrome recovery
conditions, HTTP request bounds and MCore Retry-After handling. The reported
RuTracker topic 1016742 returned a parsed description and magnet through the
gateway in 13.09s; three concurrent excess requests were rejected in under 2s.
Jackett container connectivity and a successful subsequent Kinozal solver request
were verified. Chrome's startup self-test passed. No new solver queue warnings or
Chrome failures appeared during the observed post-deployment interval.
