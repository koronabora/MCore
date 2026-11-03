# Catalog identity repair and verification

The full November 2026 audit covered 102,050 stored release records and 51,846
cards. The original title/year audit flagged 898 cards; event-aware checks also
separate sports events that previously shared a championship title.

## Fixes

- Complete-link merging checks every cross-group member, not only a representative.
- A scraped series ID cannot override unrelated original names.
- Sports identity retains the event header and date instead of generic category aliases.
- Original titles following season annotations are retained for identity checks.
- Later-season hiatuses and tracker episode-level IDs do not alone split a series.
- Re-indexing an established compatible release retains its repaired card ID.
- Ambiguous old aliases are retired persistently, including in snapshot/history lookup.
- Moving releases updates episode links and source revisions transactionally.
- Torrent-bound history follows unambiguous source ownership; displaced history and
  unassignable season metadata are archived rather than discarded.
- Incomplete index rows preserve stored size, description, artwork and torrent bindings.

## Verification procedure

`deploy/repair-cards059.py --state PRIVATE_COPY --replay` repairs a private copy,
checks complete-link identity invariants and episode ownership, and replays every
indexable stored title through normal `normalize`/`Catalog.put` in forward and
reverse order. Non-video records rejected by the real parser are counted separately.
The pass asserts stable card IDs and preservation of stored metadata. This is
stored-input re-indexing, not a claim that every tracker page was fetched again.

Fresh tracker responses are obtained through the existing shared solver gateway.
All affected non-local releases are also entered in the persistent
`identity_rechecks` queue for actual tracker refresh. `/v1/index-status` exposes
total/completed/retrying counts. Failed/cooling-down requests remain pending;
completion is recorded only after a verified detail response newer than the request.

The migration preserves release IDs, torrent/payload identity, accounts and file
bindings. MApp 0.5.9 uses card/image identity namespace 3 so that pre-repair mixed
cards do not survive in the client cache. Normal version-3 cards remain cache-first.

Never interpret "no invariant violations" as proof of the semantics of missing
descriptions or unwatched video payloads. Saved tracker metadata can be incomplete
or inaccurate independently of grouping code.

## Rollout results (2026-11-03)

- Full backend suite: 129 passed; additional durable recheck test passed (130 unique tests total).
- Final private snapshot: 102,050 records, 101,990 indexable videos replayed twice
  in opposite orders; 60 non-video rows rejected by the parser. Both passes retained
  every repaired identity and checked episode links and persistent metadata.
- Five actual tracker responses replayed successfully: 2017/1978/1994 Spider-Man,
  Engineering Connections, Breaking Bad. MobLand/Snatch requests received gateway
  503 and were not counted as freshly verified.
- Production repair: 102,066 releases; 2,113 old cards split, 15,060 releases moved,
  3,332 ambiguous aliases retired. Account/torrent/file bindings preserved;
  all 20 history and 17 episode-history records retained or archived on relocation.
- Post-start full scan (after new indexing): 102,116 releases, 65,159 cards,
  zero complete-link violations and zero stale episode links. Live API checks
  distinguish Futurama, Simpsons, One Piece, MobLand, Game of Thrones and its documentary.
- Real-tracker follow-up queue: 22,522 releases. Initial checkpoint: 0 completed,
  2 retrying; this is explicitly pending, not a completed all-tracker verification.
- MApp build/lint and emulator cache/selection/download/responsiveness checks passed.
  Local card during stalled TLS: 273 ms; blocked storage: 52 ms; navigation: 40 ms.
  Emulator exited and no Gradle daemons remained.

Rollback and before/after database snapshots:
`/var/backups/mcore/rollout059-1793726678`.

Published MApp 0.5.9/code 30: 122856454 bytes,
SHA-256 `8024e15e8f57bc98025f58bd2eff7c8e5358a7eb6ae3060513441fe3b68197c5`.
Original signing certificate, authenticated APK and public APK download verified.
