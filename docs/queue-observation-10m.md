# Ten-minute queue observation

Read-only observation started at Unix timestamp 1793835398.410556, runs for 600
seconds, and saves minute-level database snapshots plus ten-second runtime
samples to `/var/lib/mcore/queue-observation-1793835398.jsonl`.

Distinguish newly stored inventories from source-job completions: cached
inventories can be reprocessed without adding a new inventory. Distinguish
discovered pagination URLs from the page counts implied by the largest linked
offsets. Neither is proof of complete tracker traversal.

During observation, inspection found that the global 128-entry source preparation
frontier contained 126 RuTracker and only two Kinozal entries, despite more than
20,000 eligible Kinozal jobs. Separate provider frontiers and a one-per-provider
share of the two preparation slots prevent a large older queue from monopolizing
source acquisition. Shared Jackett and solver admission are retained. A regression
test blocks 200 older RuTracker jobs and verifies Kinozal still starts immediately.
Deployment start/end markers are appended to the observation file; analysis
separates intervals before and after the restart.

Pagination census during the run: 549 RuTracker sections have linked offsets
implying about 14,334 pages at 50 topics/page; ten Kinozal categories imply 935
pages. Only about 2,685 page URLs had been inserted into the queue at that moment.
These estimates exclude undiscovered sections and future changes to the trackers.

## Results

The 600-second sampling window completed (601.22s including final reads), with
61 runtime samples and 11 database snapshots. Local test releases are excluded:

| Provider | New releases | New inventories | Newly visited archive pages |
| --- | ---: | ---: | ---: |
| RuTracker | 820 | 77 | 20 |
| Kinozal | 778 | 4 | 32 |
| Total | 1598 | 81 | 52 |

Final discovered releases: 147575; stored inventories: 26662; inventory backlog:
120913. Mean observed rates: 159.8 releases/min, 8.1 inventories/min and 5.2
archive pages/min. Inventory gain varied from zero to 36 per minute. The seven
complete minutes after the fairness deployment yielded 1290 releases, 73
inventories and 40 archive pages; this is not a controlled causal comparison.

Peer worker occupancy: median 2, mean 23.13, maximum 152 against capacity 1024.
Actual metadata handles: median 4, mean 23.88, maximum 149. On average only 3.02
handles had peers (maximum 25). No stale-worker samples occurred. The final
pending queue had only 451 stored magnets (339 RuTracker, 112 Kinozal); none was
due at that instant. The 470 prepared records mostly awaited retry deadlines.
471 releases reported peer metadata timeouts. Missing prepared sources, not the
1024-slot cap, were the primary throughput constraint.

Gateway busy samples: RuTracker 47/61, Kinozal 52/61. RuTracker had failure
backoff in eight samples (maximum consecutive failures one); Kinozal had none.
Open descriptors remained 343–989, well below the new 65536 process limit.

## Conditional time estimates

Largest already-linked page offsets imply about 14334 RuTracker pages and 935
Kinozal pages, but do not include undiscovered sections. Subtracting the final
1720/105 visited pages and using the individual observed page rates gives about
105h RuTracker and 4.3h Kinozal. Using post-change rates gives about 82h and 4.4h.
Thus roughly 80–110h is an initial-discovery planning estimate for the currently
identified sections, not a guarantee of complete tracker coverage.

For inventories of already discovered releases only, 99702 RuTracker pending at
7.7/min implies about 216h; 21211 Kinozal pending at 0.4/min implies about 884h.
Post-change rates imply about 166h/825h respectively. Dividing the total backlog
by the aggregate 8.1/min gives 249h but hides the Kinozal bottleneck and is not a
valid completion promise for both independent queues. New discoveries grow the
backlog, and peerless/blocked releases prevent a guaranteed all-complete deadline.

## Memory follow-up (outside the measured window)

After the fairness restart, RSS increased from approximately 0.8 to 2.4 GiB over
seven minutes, warranting follow-up. Store.connect returned ordinary sqlite3
connections: context exit committed/rolled back but did not close the connection.
Changed the connection subclass to close deterministically after transaction
exit, releasing SQLite caches/descriptors even while an async task retains its
local variable. Full backend suite: 252 tests passed, including commit, rollback
and closed-connection behavior. Do not attribute all observed RSS growth to this
resource-lifetime issue without the post-deployment memory check.

The first post-fix check confirmed fewer open descriptors (40–198 in its steady
samples), but RSS still rose from 844104 to 1242636 KiB over 150 seconds. SQLite
lifetime cleanup did not resolve all memory growth. A bounded in-process
allocation probe is being used to distinguish retained Python allocations from
native allocator growth; it must be removed after diagnosis.

### Allocation diagnosis and correction of the RSS interpretation

The bounded probe measured only about 22–26 MB of traced live Python allocations
while RSS rose by roughly 500 MB. glibc reported approximately 60–66 MB in use
and 704–707 MB free inside its arenas. A diagnostic malloc_trim reduced RSS from
888300 to 218104 KiB, demonstrating retained free startup heap, but not explaining
all subsequent RSS growth. Changing arena/mmap/trim tunables did not stabilize
total RSS and that experiment was reverted.

Detailed smaps inspection subsequently identified approximately 895 MiB of
resident mapped MKV/AVI pages, versus a roughly 678 MiB process heap. Thus much
of the rising RSS was file-backed libtorrent payload cache, reclaimable by the
OS; aggregate RSS alone had been too broad a signal to call this a leak. No
payload cache was purged and no user downloads were removed.

The allocation profile also exposed avoidable repeated Python materialization
of roughly 28,000 historical torrent rows in the five-second maintenance loop.
Cache accounting now computes the full reserved-byte total in SQLite and loads
only id/size rows for live handles, preserving dormant payload quota and eviction
order. It avoids loading historical magnet strings and repeated linear lookups.
Full backend suite: 253 tests passed, including dormant quota accounting.

Temporary allocation instrumentation was removed and original telemetry code
restored. Final verification records Pss_Anon and Pss_File separately rather than
interpreting all RSS growth as retained application objects.

Final uninstrumented check (same PID, 150s after initial startup sample): anonymous
PSS 796696 -> 826116 KiB (+28.7 MiB); file-backed PSS 38121 -> 554312 KiB
(+504.1 MiB). Thus approximately 95% of this measured PSS increase was file-backed
cache. Anonymous memory remained around 778–807 MiB, without the previously
suspected hundreds-of-MiB-per-minute application heap growth. This short check
does not prove absence of a slow leak. Worker snapshots stayed fresh; metadata
tasks continued, and descriptor counts stayed within 36–311 in steady samples.
