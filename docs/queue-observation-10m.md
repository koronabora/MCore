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
