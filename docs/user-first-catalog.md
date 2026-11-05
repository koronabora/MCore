# User-first catalog scheduling

User search, opened-card enrichment and selected-release startup take precedence
over background requests for the same provider. A running request is allowed to
finish. Waiting user operations get subsequent slots in FIFO order; background
scanning and source acquisition resume when the user queue clears. The independent
provider can continue using its own resources. Local cached reads and peer-only
metadata retrieval do not need to stop while a tracker is serving a user.

## Admission

`priority.user_work` carries server-assigned intent across async child tasks.
The API applies it to search, movie-card routes and torrent startup. Requested
source preparation inherits user intent from the opened-card schedule.

`Gate.run` registers foreground waiters in `jackett-admission.db`. Gate.request
defers background admission while a live user ticket is waiting. Jackett searches,
downloads, metadata page requests and the independent monitor all consult the
same provider gate. Previously metadata used only solver admission, so its
background requests could compete with an interactive Jackett operation.

Foreground tickets are removed on success, failure or cancellation and expire
after a process crash. Operations have a 180-second outer bound; authentication
and long provider backoffs are surfaced rather than bypassed. Tracker quotas
are not increased by priority. Search refresh is asynchronous and now has a
180-second budget so a user can wait behind an existing request without blocking
the initial cache response.

## One card model, progressive enrichment

Search results are persisted before being exposed as cards. A release without a
file inventory can already belong to a movie card. Additional compatible releases
attach to that same card; file inventories remain per-release, and cards may mix
indexed and unindexed sources. Release IDs remain stable across enrichment.
Existing identity compatibility checks and alias/history handling remain in use.

Regression coverage creates an unindexed single-release card, saves its first
inventory, adds a second release, then indexes the second. It verifies the same
movie ID, both release IDs, the first source's files and stored playback position.
MApp code inspection confirms local MovieCache rendering precedes the background
fetch, MovieCard.merge enriches the existing view, and source selection is retained
by release ID when that source remains available. No Android build was needed
for this backend change; device-level interaction was not re-tested here.

## Verification, 2026-11-05

263 backend tests passed. The strengthened mixed-inventory card test also passed
in a subsequent targeted run (7 persistent-card tests).

Production verification after deployment:
- Cached search returned 3 movies in 0.715s with refresh pending.
- Both provider foreground tickets were visible in the shared admission database.
- Search refresh finished and tickets disappeared within the 15.6s observation.
- Cached card returned in 0.941s with 58 releases, retaining every release from
  its search result.
- Both queue supervisors reported running with zero failures.
- After the interactive check, no user tickets remained. A subsequent 60-second
  sample added 12 releases and 5 stored file inventories, confirming background
  work continued. This was a recovery/progress check, not a throughput benchmark.

Application files and admission database backup:
`/var/backups/mcore/source-stages-1793877559`.
