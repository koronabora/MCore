# Bulk identity repair — 2026-11-06

## Procedure

`tools/repair-catalog-identities.py prepare DIRECTORY --snapshot SNAPSHOT --report AUDIT`
copies a consistent snapshot and plans splits of internally incompatible cards.
Complete-link clustering checks every member; a bilingual bridge cannot join
incompatible works. New child IDs are deterministic. It then audits the repaired
copy and plans whole-card merges only for mutually compatible components with
shared original-title/external-ID evidence and no conflicting external IDs.
An external-ID conflict alone is not a reason to split a series into episodes.

The sandbox is audited again. Protected tables and release payload fields are
hashed before/after; the plan is emitted only if those hashes agree.

`tools/repair-catalog-identities.py apply DIRECTORY --live-directory /var/lib/mcore`
takes a fresh live backup, then applies the same operations in separate IMMEDIATE
transactions. Each operation checks exact release membership and identity
fingerprints. Changed identities/new members are skipped. Current availability,
images and download metadata are read from the live row rather than overwritten
from the snapshot. Between transactions the tool yields for at least twice the
preceding transaction duration, with a 50ms minimum. No service pause is required.

`identity_repairs` journals completed operations for idempotent replay.
`identity_repair_archive` retains original release records and affected metadata
and history. Each transaction verifies that file inventories, manifests, prepared
sources, source-index state and disc catalogs are unchanged.

## Identity and history handling

- Release IDs, torrent/file identities and source data are retained.
- Merges retain old whole-card aliases and choose the largest existing card as
  canonical (stable ID tie-break). Latest progress wins a history-key collision;
  both original records remain archived.
- Splits retire the ambiguous parent and aliases shared by multiple children.
  Episode/file links move by release. History with an unambiguous torrent owner
  moves to that child; DVD/media progress moves by its exact source ID.
- History lacking sufficient source identity is retained under the old ID and
  archived; it is not assigned to an arbitrary child. Old mixed-card URLs cannot
  uniquely identify a child. A fresh search opens the corrected cards; cached
  release/file selections still refer to the same physical sources.
- Search and title-link indexes are rebuilt for affected releases. The existing
  parser fix prevents technical format/episode fields becoming title aliases.
- Pure merges carry external episode and season metadata to the canonical card.
  Metadata from a split remains preserved with the old parent because its child
  ownership may be ambiguous.

## Verification

283 backend tests passed, including split file/inventory preservation, torrent-
bound history relocation, unassigned history retention, disc-source history,
merge collisions and aliases, external metadata, idempotency, stale-plan rejection
and preservation of newer availability updates.

An additional alias regression passed with the four repair tests after final
verification exposed one historical outside alias shadowing a merged card URL.
Current-card ownership is authoritative over historical aliases when doing a
complete-card merge. The two stale outside references were archived and removed;
their releases/inventories were retained. Retired ambiguous IDs still require
separate handling rather than being arbitrarily revived.

## Applied results

Fresh baseline: `/var/backups/mcore/identity-audit-1793960571/mcore.db`,
373481 releases / 238656 cards, 277 internally incompatible cards plus four
external-ID-only conflicts. Catalog ingestion remained active throughout.

First sandbox: `/var/backups/mcore/identity-repair-20261106`.
All 277 splits applied; 1244 merges applied, one ambiguous alias skipped.
Protected hashes agreed for every release payload (excluding identity fields),
source_files, manifests, source jobs/preparation, DVD/media catalogs, torrents,
users and sessions. First live pass applied 273 splits and 1195 merges;
54 identity-changed operations were skipped for fresh revalidation.
Live backup: `identity-repair-20261106/live-before-1793961054.db`.

Second sandbox: `/var/backups/mcore/identity-repair-20261106-pass2`, based on
`/var/backups/mcore/identity-audit-1793961754/mcore.db`.
Three splits and 45 merges passed snapshot validation and all applied live.
Second live backup: `identity-repair-20261106-pass2/live-before-1793962074.db`.

Totals from the durable live journal:
- 1516 applied operations: **276 splits, 1240 merges**.
- Splits added 846 child cards; merges removed **1430 excess cards**.
- **7265 affected release IDs** retained, zero missing.
- Final merge-alias verification: zero unresolved/incorrect merged-card URLs.
- No pre-existing history rows belonged to the affected cards in the first live
  backup; history relocation/collision behaviour was exercised by the tests.
- Source inventory equality was asserted inside every live transaction.

Final full audit: `/var/lib/mcore/identity-repair-final-report.json`, snapshot
`/var/backups/mcore/identity-audit-1793962092/mcore.db`:
376072 releases / 239946 cards; SQLite quick_check OK, no JSON/column ID
mismatches, **zero internally incompatible cards**, four external-ID conflicts.
514 candidate components remain, **zero strong fully compatible components**.
Those weaker/non-transitive candidates require more identity evidence; they are
not all established duplicates. The ID-only conflicts remain The Irishman,
Breaking Bad, The X-Files and Da Ali G Show (episode/season IDs may be involved).

Live cached API checks: 15–110ms for the four sample searches. Disenchantment
remains one series card with 52 releases; main Supernatural card has 108 releases,
main Sopranos card 61, Jujutsu Kaisen 39. Some other search cards legitimately
refer to films/adaptations, while weak candidate duplicates remain in the report.
Both worker supervisors stayed running with zero failures, PID 4081853;
no MCore restart, tracker pause, Android build or emulator was needed.

`tools/verify-identity-repair-state.py` verifies affected release retention,
merged-card aliases and retention/archive of affected prior history. The final
live check counted 186990 source_files rows and 35369 manifests; these are live
totals, not migration throughput. The extra alias-only correction changed two
historical alias lists after the final audit without changing card membership.
