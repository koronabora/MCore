# Jackett / FlareSolverr throughput measurement

Measured 2026-11-04 22:56 UTC (2026-11-05 Moscow time).
Jackett container: `mcore/jackett:0.24.2985-auth2`; FlareSolverr reports 3.5.2.

Method: serial Torznab searches with `cache=false`, four different queries per
stage, application admission intervals 3/1/0 seconds. Existing shared admission
and single-browser solver gateway remain in use. Background tracker work is
temporarily paused and restored in finally. No persistent rate configuration is
changed. Short samples measure burst throughput, not a sustained tracker limit.

RuTracker: all 12 searches returned results. Median request durations at 3/1/0s
intervals were 0.664/0.681/0.596 seconds. Four-request window throughput was
20.44/27.24/67.73 successful requests per minute. Windows include admission waits
inherited from the preceding stage but no trailing cooldown; do not treat these
as steady-state rates. No concurrent request series was performed.

Solver: three distinct verified topic pages per provider. RuTracker median
12.026s (range 11.810–12.284); Kinozal median 12.084s (11.806–12.518). All six
returned useful page data and upstream HTTP 200. With the shared 5s cooldown,
steady serial capacity is approximately 60/(12+5) = 3.5 pages/minute TOTAL.
Even removing that pause would yield only about 5/minute at these service times.
Search requests and full-topic loads are different workloads.

The first Kinozal Jackett probe used `kinozal` rather than the adapter's default
`kinozal-magnet`, producing an immediate API error. It is excluded from performance
conclusions; rerun uses the same default indexer mapping as production.

Corrected Kinozal rerun at 22:59 UTC: all 12 searches returned results. Median
request durations at 3/1/0s intervals were 0.123/0.138/0.135 seconds; corresponding
four-request window rates were 24.35/36.12/129.58 successful requests/minute.
The zero-interval window lasted 1.852s, with request durations
0.262/0.133/0.119/0.136s. The same short-window limitations apply. Both benchmark
runs restored the crawler pause; production rate settings remain unchanged.

Another independent limit: Synchronizer.run sleeps max(10, sync_request_delay)
seconds after each job, despite configured sync_request_delay=3. Metadata.html
also sets a 5s local cooldown. These affect crawl throughput independently of
Jackett API speed.

Official documentation specifies no universal requests/minute maximum:
- https://github.com/Jackett/Jackett#search-cache
- https://github.com/Jackett/Jackett#torznab-cache
- https://github.com/FlareSolverr/FlareSolverr#how-it-works
- https://github.com/FlareSolverr/FlareSolverr#commands

FlareSolverr launches temporary Chrome instances without sessions; persistent
sessions avoid repeated startup, and clearance cookies plus matching User-Agent
can be reused by HTTP clients. The current gateway only accepts request.get/post,
so introducing persistent sessions needs lifecycle support in the same gateway.
Do not introduce a second independent browser producer to achieve this.
