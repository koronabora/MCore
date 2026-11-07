# Adventure Time numbering/source diagnosis — 2026-11-07

## Evidence

RuTracker topic 3951909 declares seasons **1, 2, 3, 4, 5, 6**, 89 files in
the combined pack. An admitted guest detail request confirmed the original
title. Authenticated Jackett search returned `S1E1-89 of 89`, losing the season
list before MCore parsed it. The existing title parser handles the original list;
the retained indexer title was the source of the incorrect season-1 total.

The persisted manifest has 89 `.mpg` conversion candidates and no directly
playable source_files. The Android source selector appended all media conversion
candidates to every episode, producing 89 indistinguishable rows at the full
release size. Conversion candidates were also absent from season evidence.

Real filenames include `Season 6/S 06 ep 07 Ocarina - Thanks for the Crabapples,
Giuseppe!.mpg`, A/B story suffixes and paired stories in source-specific order.
There are **13 files in season 1**, each containing two stories. These are not
89 canonical episodes in season 1, and multiplying every file ordinal by two
would also be wrong because story order varies in this pack.

## Changes

- Parse spaced S/EP, folder seasons and episode labels; retain season evidence
  but do not invent a canonical episode for A/B suffixes, conflicting folder/file
  seasons, combined numeric episodes or paired story titles.
- Include remux candidates in work/season evidence, carrying stable disc IDs,
  physical torrent/file indices and existing media playback routes/history.
- Source-local unresolved remux numbering gets a season-scoped work instead of
  being silently mapped to another canonical episode. MApp exposes such files
  through one release row and a separate filename selector with an explanation.
- Bump source catalog/derived-total versions, so persisted erroneous derived
  totals cannot override recomputation. External totals remain intact.
- Android groups source choices by release, retaining distinct physical variants
  and explicit selection. This also deduplicates old locally cached snapshots.
  Correctly matched media is work-scoped; source-local files are season-scoped.
- Display total card releases versus sources for the selected episode.

## Live repair and verification

`tools/repair-adventure-numbering.py` applies fetched original-title evidence
without changing release/card identity. The transaction verifies unchanged
inventories/source jobs and all history tables. Backup:
`/var/backups/mcore/adventure-numbering-1794009062`.

Season 1 is now **26**. All **89** remux files remain, including the 13 paired
season-1 files. Other season totals still reflect tracker numbering variants;
this change does not claim to reconcile every alternate broadcast order.

The bounded authenticated title search returned **40 RuTracker results**; every
one was already persisted. The primary card contains **29 releases: 28 RuTracker,
1 Kinozal**. Search results also include other seasons, spinoffs, shorts, a mixed
compilation and an unrelated anime containing the query words. Sources for one
episode are therefore not the total number of search hits. Another 19 Kinozal
releases use the longer title “Adventure Time with Finn & Jake”; those remain
under a separate existing card pending an identity-evidence repair.

**299 backend tests passed**, including paired stories, filename boundaries,
conflicting season evidence, original comma-separated seasons, remux work scope,
stale-derived-total invalidation and manifest preservation. Code deployed with
backup `/var/backups/mcore/source-stages-1794009065`; worker readiness confirmed
at MCore PID 1379454. Android release and instrumentation APK builds and lint
passed; build cleanup confirmed no Gradle daemons remained.

Follow-up regression: reinterpret cached combined-story source_files rather than
retaining an obsolete canonical episode ID; physical history stays attached and
the original manifest is retained. All 65 targeted numbering/source tests passed
after this addition. Follow-up code backup:
`/var/backups/mcore/source-stages-1794009557`, worker PID 1386733.

MApp 0.6.8/code 39 installed on the connected physical phone. Instrumentation
`adventure068` passed against production twice (including after final server
deployment): season-1 total 26, one DVB release row, 13 season-1 file choices,
no season-6 leakage, legacy-cache deduplication, and explicit file choice retained
after rerender/reopen. Test restored the prior card selection; no playback or
history mutation was needed. No emulator was started.
