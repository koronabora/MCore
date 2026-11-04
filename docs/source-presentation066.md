# Source presentation revision 6

Reported Force Awakens movie: `925b8f4dae5c5d357d02c307`.
The selected `rutracker:5213643` is a single AVI BDRip. Independent client blocks
showed DVD and Blu-ray releases of the same movie, not files belonging to that
AVI release. Bonus-only releases also supplied ordinary video works.

`source_presentation` separates complete stored inventories from film selection.
DVD size is the union of cell sector ranges, not the largest VOB segment. Titles
at least 70% of the largest are retained; duration is the fallback when sector
sizes are absent. Identical DVD cell sequences within a VTS are hidden duplicates.
Blu-ray excludes heavy short-clip loops, exact playlist duplicates, smaller
titles and strict partial playlists. Language-specific 800/801/802 playlists
remain when their underlying clip sequences differ. Presentation is heuristic.

Full raw title lists stay in dvd_catalog/media_catalog with hidden reasons.
Snapshots expose visible titles. Explicit bonus release/path classification
also hides ordinary supplemental works without deleting source_files or manifests.
New ingestion and snapshots use the same classification. Stable title IDs and
physical/history mappings are unchanged.

Production backfill updated 29 DVD catalogs, 50 media catalogs and 119900 source
file rows in bounded transactions. A second pass changed zero rows. Source
revisions were incremented and the application restarted. Backup:
`/var/backups/mcore/disc066-1793831225`.

Verified reported movie: one ordinary film work with 20 file sources; no bonus
disc in media sources; both main Blu-rays expose playlists 800/801/802 instead
of hundreds of menus/loops. Four DVD releases still await navigation metadata;
their inventories exist but this is not complete DVD-title coverage.
