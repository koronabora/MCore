# Two-level cache-first catalog

Goal: provide as much information as possible immediately. MCore proactively
indexes all discovered movie releases; MApp renders its local card before asking
MCore for background updates. Neither tracker requests nor a failed server request
should erase information that was already available.

## Persistent server data

- Descriptions, release metadata, torrent manifests and seed/peer observations
  are stored in SQLite. Availability has a last-successful-check timestamp.
  An observed zero remains known; a missing count is unknown. Staleness (30 min)
  never hides the last observation. Positive legacy counters retain their original
  observation time; legacy default zeros cannot be assumed verified.
- Discovery/archive/search rows persist counters immediately. Opening a card
  returns its snapshot and schedules a coalesced background detail/availability
  refresh (at most once per five minutes per movie, also during polling).
  Background refreshes have enough time for Jackett/FlareSolverr to finish;
  their deadlines do not affect rendering cached data.
- `/sources` returns updated counts without rebuilding episode/source selectors;
  changed card metadata includes the description/director as well as source lists.
- Empty metadata responses preserve descriptions and images; empty torrent
  manifests do not replace an existing file list. Requested source retries can
  advance long backoffs, at most once per five minutes and only after the previous
  attempt is at least five minutes old. A worker slot is reserved for requests.
- Synchronization allocates two turns to details, alongside archive, screenshot
  discovery and search turns. All tracker access keeps the shared solver limit.

## Posters and screenshots

Validated bytes live under `<state_dir>/images`, independently of the video cache.
SQLite `image_jobs` persists prefetch work and retries across restarts. Existing
stored URLs are backfilled; newly discovered URLs are queued in the same
transaction as the release. Prefetch does not require anyone to open a card.

Two downloads at most, bounded payloads/timeouts, the existing public-IP/redirect
validation, off-thread image validation/disk I/O, atomic file replacement and
coalesced requests. Failures retry exponentially from five minutes to a day.
Endpoints prefer cached bytes; screenshots with stored URLs never wait for a
tracker detail refresh. Generated frames keep the existing inspection cache.
RuTracker lazy `<var class="postImg" title="…">` URLs are now recognized.
Old verified image-less details are queued for a one-time recheck.

`/v1/index-status` includes image cache totals/completed/retrying alongside catalog
and manifest coverage. These are counts for discovered releases, not a claim of
complete tracker coverage. Dead historical image hosts may remain unavailable.

## MApp 0.5.7

Local card reads precede the server request; cached counters and timestamps survive
disk reload. Availability-only updates are persisted without resetting source or
episode selection. Card retention allows 256 snapshots within 128 MiB. Missing
artwork is retried in the background; full-screen screenshots reuse local image
bytes. Incomplete descriptions do not clear existing text.

Verification: 120 backend tests passed. On production after deployment, a stored
card with known availability returned in 70 ms; a poster returned in 4 ms and
matched the validated file on disk. Background image prefetch started without
card visits. At verification the discovered catalog contained 94,424 releases
and 11,555 persisted manifests; full tracker coverage is still in progress.
