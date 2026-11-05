# Guest catalog and resumable source resolution

Deployed 2026-11-05. Authenticated RuTracker and Kinozal stacks are retained.

## Routing

- RuTracker archive pages and release metadata: credential-free FlareSolverr
  through `172.18.0.1:8197/v1`, upstream `127.0.0.1:8196`.
- User/title searches and torrent-file download links: existing authenticated
  Jackett at `127.0.0.1:9117`. Kinozal keeps its independent 9118/8194/8195 stack.
- `public_catalog_providers = ["rutracker"]` suppresses background title-search
  jobs for catalog discovery. Those jobs remain stored, not falsely completed.
  User searches and source-link recovery searches still use the account.
- `jackett.public_metadata_endpoints.rutracker.flaresolverr_url` selects the
  guest metadata route without changing the Jackett search/download endpoint.
- Archive/detail parsing talks directly to the guest solver gateway, avoiding an
  unnecessary Jackett hop. All calls retain shared `rutracker` admission and
  foreground priority; guest access does not bypass provider backoff.

The additional Jackett instance is loopback-only at 9119, using its own API key
and guest solver. No account/indexer cookies or browser profiles were copied.
Its custom `rutracker-guest-topic` definition supports **exact numeric topic IDs**,
not title search. Install the definition under
`/var/lib/mcore-indexers/jackett-rutracker-public/cardigann/definitions/`.
It is available for guest topic lookup; the catalog's production route uses the
existing richer metadata/archive parser, rather than issuing both requests.

Observed guest topic response: HTTP 200, magnet, 692 description characters and
three parsed screenshots. Cookies were `cf_clearance` and `bb_guid`, with no
account session. A login form exists on guest pages and does not by itself mean
the topic is inaccessible. Guest forum page parsed 50 releases and 5 navigation
links. These checks establish useful guest access, not access to every section.
File inventories still come from persisted metadata, peers or authenticated
torrent acquisition; a guest topic page is not a complete file inventory.

## Source resolution checkpoints

`source_resolution` stores a per-release checkpoint separate from release data:
hashes of known 404/410 download links, the last successfully completed recovery
query and successful empty metadata lookup. Checkpoints last six hours; changed
links and already saved magnets can be used immediately. Deferred, failed and
cancelled requests are not marked successful. A transient download error remains
retryable, while successful preceding stages do not repeat after admission
deferral or service restart. Download URLs and their API tokens are not copied
into the checkpoint table.

Resolved magnets are persisted before returning. A weakly held per-release lock
coalesces concurrent magnet resolution without retaining a lock for every release
ever encountered. Torrent bytes continue through the existing torrent cache.

## Verification

- 269 backend tests passed, including restart/deferral recovery, negative-result
  expiry, changed-link handling, concurrent magnet persistence, guest routing
  with shared admission, and suppression of background account searches.
- Production guest archive: 50 parsed releases, 5 links.
- Guest Jackett exact-topic lookup: one matching topic with magnet.
- Production checkpoint table populated (40 records at verification).
- Both worker supervisors running with zero failures.
- Interactive check: cached search 1.043s, refresh/tickets cleared by 7.9s;
  cached card 0.066s, 58 releases, search sources retained.
- Post-deployment minute: RuTracker +4 discovered releases, +5 persisted
  inventories. This short recovery sample is not a controlled speed comparison.

Backups: `/var/backups/mcore/source-stages-1793897238` (including database) and
`/var/backups/mcore/guest-catalog-config-1793897238` (configuration).
No Android build or emulator was needed. Guest services are persistent deployed
services, not temporary test emulators.
