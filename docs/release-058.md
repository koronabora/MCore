# Identity repair / MApp 0.5.8

Deployed 2026-11-03 with approval. The confirmed mixed Spider-Man card (12
releases) was split into six works. Seasons of Marvel's Spider-Man stay together.
Identity checks now reject translated-title-only bridges between distinct works,
ambiguous legacy aliases and mismatched source manifests. MApp invalidates legacy
card/image caches and binds downloads to the selected source's release and file.

Hybrid v1/v2 torrents accept either hash when checking cached metadata. Piece
alerts resolve pending requests by both hashes; resume alerts retain the tracked
handle's key. The two initially suspected corrupt torrents were valid hybrids,
not damaged metadata.

Verification: 124 backend tests; build/lint; emulator cache, selection/download
binding and responsiveness checks. Local card under stalled TLS: 434 ms;
blocked-storage rendering: 31 ms; navigation: 20 ms. Emulator and Gradle exited.
Private-copy repair checked integrity, history migration and idempotence.
Production pre-repair audit: 48,811 files, zero mismatches. Live cards return
separate releases; the 2017 release has 26 matching Marvel.Spider-Man.2017 files.
Existing production watch-history rows match the backup exactly.

Backups:
- `/var/backups/mcore/rollout058-1793719192` (code, database, previous publication)
- `/var/backups/mcore/identity058-1793719195921988339` (database and repair plan)

APK: version 0.5.8 / code 29, 122856450 bytes.
SHA-256: `028d4f6cd2947a74fb4a8d1b1a35775ea40ca1942f620655d6099906be282f8e`.
Existing signing identity verified; public and authenticated downloads verified.

The reported historical download of the 1990s cartoon still requires the device
or downloaded filename to establish its exact cause; no byte-level substitution
was demonstrated by the server audit.
