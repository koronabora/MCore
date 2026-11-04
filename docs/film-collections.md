# Film-pack identification (MApp 0.6.5)

Reported card: `39f1682b3bb4eaff8a77eb0e`, Harry Potter 1–6.
`rutracker:1797637` has six AVI films plus fourteen SRT subtitles;
`rutracker:2308613` has six MKV films. Twelve physical video files were
incorrectly presented as twelve unnamed works. No bonus videos were found.

`film_collections.annotate` maps a pack only when its title explicitly lists
consecutive film numbers, the release lists the same number of distinct years,
and every primary filename supplies exactly one of those years. A conflicting
ordinal, missing year or duplicate year leaves physical identities intact.
Explicit sample/trailer/bonus paths are marked supplemental, not silently
removed from inventories. Both old cached and newly indexed source lists are
interpreted through the same rule. Source catalog version is now 5.

Canonical collection identities are scoped to the movie and year. Physical
torrent/file indices remain intact; historic episode checkpoints are mapped
through those physical identities. Registration updates the history validation
mapping. Older clients may still send the original `file:torrent:index` ID for
the same source. No download/cache/history rows are deleted.

MApp shows film names/years; ambiguous works retain their filename instead of
"Без номера · вариант N". Film-pack sources explicitly label the whole-release
size and show the selected filename/size separately. Buffer progress reports
remaining MiB as well as an estimated time.

Playback diagnosis: MKV file 4 (Philosopher's Stone) is H.264/AAC with known
duration. A live 10%-buffer check returned 83%, with 16 MiB still missing; file 0
(Order of the Phoenix) already had a complete startup buffer and served verified
HTTPS ranges. The historic screenshot's network failure was not reproduced by
these requests. This is separate from the confirmed collection identity defect.
The first emulator run reproduced the startup stall: the 10% window remained
at 83%, missing 16 MiB, with no connected peers. Do not call this a decoder
failure or lower the user's buffer setting to conceal missing torrent pieces.
The final emulator test decoded the actual Philosopher's Stone MKV with video
and audio using a 1%/30-second test-only startup setting. The original 10%
window was still missing 16 MiB with zero connected peers. Test preferences
were restored. Six named films/two sources each, independent film checkpoints,
cache057 (59 ms with stalled TLS) and card060 passed. Emulator and Gradle exited.

Backend checks cover two packs merging into six works, preserved physical
resume, and conservative handling of ambiguous years and supplemental files.
Backup: `/var/backups/mcore/collection065-1793827721`.
