# Independent source preparation and peer metadata stages

SourceIndex now has two bounded task pools and a durable handoff table
`source_prepared(release,torrent,prepared)`. Preparation uses the existing start
path (including shared Jackett admission/backoff and solver gate). No new Jackett
client, admission database, or HTTP bypass is introduced. Two preparation tasks
can wait on different providers; shared gates still decide actual admission.

The peer stage has 1024 slots, one reserved for requested cards. It uses only a
prepared torrent identity, cached .torrent bytes or a stored magnet; it does not
call start/resolve/Jackett. Restart/eviction restores from those local sources.
Missing metadata backs off without discarding the prepared identity. Preparation
continues independently while peer tasks wait, with bounded ready backlog.
Source changes invalidate the handoff; success removes it. Both task pools are
cancelled on shutdown. Tracker pause remains respected.

Release JSON retains `release_url`, `download`, `magnet`, and `torrent_id`.
`download` is a retrieval URL, not proof of downloaded bytes. Torrent bytes are
persisted by the torrent manager in its resume directory as `<infohash>.torrent`;
the torrents table also retains a magnet. Inventories live in torrent_manifests.
Listing refresh now preserves download URLs and extracts magnets when present
in the listing row. A numeric topic ID is never treated as an infohash.

Deployment backfills canonical topic URLs and recovers missing release magnets
from known torrent records. It cannot reconstruct lost opaque Jackett download
URLs; those require a subsequent successful source lookup.

Jackett's public `rutracker-ru` definition targets rutracker.ru; its `rutracker`
definition targets rutracker.org (semi-private). These are distinct provider
identities, not interchangeable public/private configurations of the same catalog.
Neither an empty search nor an extra indexer proves a complete archive traversal.

Validation: 245 backend tests passed, including persistent handoff without a
tracker call, preparation while peers wait, cancellation, retry backoff, exact
listing magnet association and download preservation on sparse refresh.
