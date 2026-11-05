# Source-stage profiling and throughput follow-up, 2026-11-05

## Measured bottleneck

A three-minute production baseline with source-stage counters (including startup)
grew the tracker catalog by 107 releases and RuTracker inventories by 36. Kinozal
inventories did not grow. Cumulative source-stage observations near the end:

| Provider/stage | Calls | Completed | Deferred | Errors | Total seconds |
| --- | ---: | ---: | ---: | ---: | ---: |
| RuTracker download | 158 | 33 | 125 | 0 | 38.39 |
| Kinozal download | 182 | 0 | 133 | 49 | 19.16 |
| Kinozal search | 48 | 35 | 13 | 0 | 16.41 |

Counters describe adapter stages, not raw HTTP request counts: early migrated-link
rejections and admission deferrals may make no HTTP request. Completed searches
do not necessarily supply a source for the requested release. In-flight calls
are included in calls before their duration/outcome becomes available. Counters
reset on process restart and are published in source-index-stats.json.

Jackett Kinozal logs showed `InfoHash selectors didn't match hash`, followed by
fallback torrent downloads and `BencodeParser failed`. The returned HTML explicitly
reported the account's daily torrent allowance exhausted: 10 available, 10 used.
A bounded authenticated diagnostic, through the same admission and solver gateway,
confirmed the infohash endpoint was also refusing access: the account may view
only 150 releases per day. The unauthenticated endpoint required login; direct
HTTP encountered Cloudflare and was not used as a production workaround.

The failing source path repeatedly searched for replacement links although the
actual problem was account quota, not a missing release. More concurrency cannot
remove this limit. No login settings or Jackett indexer definitions were changed.

## Changes

- Source preparation reads durable provider holds from sync_state key
  `source-provider-backoff`. An operator-set Kinozal hold ends at 2026-11-06
  00:10 MSK; that is a scheduled retry, not verification of the tracker's reset
  timezone. It only blocks background acquisition of new sources. Cached magnets,
  peer metadata work, catalog discovery and user downloads remain available.
- The hold is based on the explicit authenticated quota response, not automatic
  interpretation of arbitrary 404s. Automatic quota diagnosis is not implemented;
  the account can exhaust its allowance again after the hold expires.
- Source recovery no longer downloads the same unchanged broken URL twice within
  a single attempt. Failed provider searches are counted as failures, not success.
- First-pass archive discovery receives five of eight scheduling positions while
  unvisited due pages remain; afterwards archive refresh receives one of four.
  Description/screenshot/search work continues to receive positions.
- A provider/kind/first-pass/due index removes temporary sorting from scanner
  frontier selection. Prepared counts start with the small prepared table rather
  than scanning the entire pending release queue.

Read-only five-repetition query benchmark on production (median, warm-cache
microbenchmark, not an end-to-end speedup promise): prepared count 61.074 ->
1.103 ms; RuTracker detail frontier 55.475 -> 0.0043 ms. Query plans confirmed the
new index removed the temporary B-tree.

258 backend tests passed, including quota expiry, continued peer work during a
provider hold, unchanged-link recovery, and indexed first-pass selection.
Deployment backup including online SQLite snapshot:
`/var/backups/mcore/source-stages-1793868775`.

## Verification

A fresh ten-minute production observation completed after worker startup, without
deployment/restarts inside the window. Raw data:
`/var/lib/mcore/queue-observation-1793868813.jsonl` (601.60 seconds including final
reads, 61 runtime samples and 11 database snapshots).

| Provider | New releases | New inventories | Newly visited pages |
| --- | ---: | ---: | ---: |
| RuTracker | 1900 | 282 | 41 |
| Kinozal | 0 | 1 | 0 |

RuTracker rates were 190 releases/min, 28.2 inventories/min and 4.1 new pages/min.
The earlier ten-minute study recorded 82, 7.7 and 2.0 respectively: observed ratios
2.32x, 3.66x and 2.05x. Against the immediate three-minute startup baseline,
inventory throughput increased from approximately 12 to 28.2/min (2.35x). These
are different windows with different source availability and catalog frontiers,
not controlled causal measurements or guaranteed sustained multipliers.

306 successful RuTracker source downloads, zero errors, approximately 147.7s
aggregate download-stage time. There were also 2133 local download admission
deferrals and 352 search deferrals; those are not tracker HTTP requests. No new
Kinozal sources were acquired during the hold; its one new inventory came from
already prepared sources. Peer tasks: median 18, mean 21.21, maximum 49 of 1024.
No stale source-worker samples; descriptors 32–275. RuTracker solver had no
failure samples. Kinozal had a transient HTTPStatusError/backoff visible in eight
samples and recovered during the same observation; catalog refresh/search work
continued. Full tracker totals remain unknown.

Final tracker catalog: 167528 RuTracker and 52144 Kinozal releases; stored
inventories 29089 and 402. Full discovery and full inventories remain separate
metrics. Kinozal's 935 discovered pages have all been visited at least once, but
that is not proof that every video section/release is known. Zero newly visited
pages here does not mean its scanner stopped: it was refreshing known pages and
performing search/detail work.
