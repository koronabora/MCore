# Duplicate Disenchantment search cards

The reported three series cards were persisted MCore groups, not duplicated
MApp rendering: canonical `33e11fbbeb5966e9f3e6d7c4` had 50 releases, while
`09681d651b791a975667c97b` and `80fbbe6be20229736d30eb7c` each had one.
One lacked the original title; the other was fully compatible but frozen in its
existing identity by the version-3 candidate restriction.

Catalog updates now retain the current group as a candidate without excluding
other compatible groups. Every member and cross-group pair is still checked.
A missing original title is distinguished from conflicting original titles;
matching translated series names can join chronological seasons within the
existing bounded season/year checks. Same-season remakes and conflicting known
originals remain separate, and ambiguous title-only bridges cannot merge them.

Whole current-card merges restore their former URL alias when no outside group
claims it. This handles IDs retired during an earlier split but subsequently
used as a live card again. Ambiguous outside aliases remain retired.

Verification: 276 backend tests passed, including reproducing all three groups,
repeated updates, original-title conflicts, remakes and old-card alias access.
Production reconciliation retained all 52 releases and 770 source_files rows.
All three old IDs resolve to the full 52-release card. API search returned exactly
one series named Разочарование with 52 releases; unrelated films remain separate.
Both supervisors were running with zero failures after deployment.

Code backups: `/var/backups/mcore/source-stages-1793925997` and
`/var/backups/mcore/source-stages-1793926169`. Pre-reconciliation database:
`/var/backups/mcore/duplicate-series-1793926026/mcore.db`.
The first reconciliation exposed the previously retired third card URL; the
follow-up restored validated aliases from that backup and passed all assertions.
Latest backup: `/var/backups/mcore/duplicate-series-1793926199/mcore.db`.

No application update or cache clearing is required; repeat the search online to
replace its cached results. Physical-phone rendering was not verified in this task.
