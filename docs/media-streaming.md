# Standalone video and Blu-ray (MApp 0.6.4)

`media_jobs` proactively inspects existing and newly discovered inventories;
`media_catalog` persists playable title/playlist snapshots. `media_history`
stores positions per account and physical source, separately from DVD and
ordinary file/episode history. Failed refreshes retain previous metadata.
Partial Blu-ray analysis reports unavailable playlists explicitly and retries.
Discovery and torrent metadata ingestion remain independent, higher-priority work.

## Standalone files

VOB, MPG/MPEG, M2TS/MTS, WMV/ASF, FLV/F4V, RM/RMVB, OGV, 3GP, MXF and DIVX
are candidates for stream-copy Matroska. ffprobe persists duration and stream
metadata; actual codec support depends on Matroska and the client's decoder.
An incompatible stream is an error, never implicit transcoding or silent
discarding of audio/subtitles. MPEG-TS/PS may require end-of-file ranges to
determine duration. Unknown duration is retained as unknown, not zero-length.
RealVideo 1/2 (`rv10`/`rv20`) is explicitly rejected during probing: this FFmpeg
cannot stream-copy those codecs into Matroska. An RM/RMVB extension alone is
therefore not a promise of playback.

Probes have a 32-MiB read budget, reserve up to 64 MiB and run under a 120-second
job timeout. Playback uses selective torrent piece priorities and reserves the
torrent's size in the existing disk budget; this does not download the whole
torrent. Existing ordinary downloads keep their mode. Remux outputs are streamed,
not retained as completed MKV files. No GPU or video encoder is required.

## Blu-ray folders

Discovery finds `BDMV/PLAYLIST/nnnnn.mpls`. The bounded parser preserves primary
play-item order, repeated clips, IN/OUT ranges, chapters and multi-angle flags.
All discovered playlists are presented; longest is only a hint, not an assertion
that it is the feature film. Missing M2TS/CLPI references are reported explicitly.
Images and archives are not opened or scheduled for playback.

Playback selects the explicit playlist through **libbluray**, using its first
angle. MCore's read-only FUSE view exposes only the disc's BDMV files, backed by
verified libtorrent range reads. Native navigation handles clip boundaries and
play-item ranges. Menus/BD-J are not executed.

The stock FFmpeg bluray protocol rejects discs whose playlists are all shorter
than 180 seconds. `mcore.bluray_input` therefore provides a private, tokenized
loopback HTTP source backed by `bd_select_playlist`, `bd_seek_time`, `bd_seek`
and `bd_read`. Each HTTP request has an independent native reader so overlapping
FFmpeg probes cannot block each other's socket writes or corrupt seek state.
The bridge runs in a disposable subprocess; cancellation reaps it before
removing the FUSE view. FFmpeg copies streams from that input to Matroska.
Time seeking is native and is not inferred from a physical M2TS file offset.

## APIs and client

- Movie/source snapshots: `media_sources` alongside `dvd_sources`.
- `GET /v1/releases/{rid}/media`: cached snapshot, request background priority.
- `GET /v1/releases/{rid}/media/{disc}/{title}/stream.mkv?position=SECONDS`.
- `PUT /v1/releases/{rid}/media/{disc}/{title}/history` (milliseconds).

All routes require authentication; byte ranges on the output are rejected.
There is one remux session at a time (429 if busy), plus one metadata worker
for these formats. Native inputs and FFmpeg are closed on disconnect/failure.
MApp renders persisted selectors immediately, then merges source updates;
the stream bridge, temporal seek and resume path are shared with DVD.
Positions saved while reopening a stream use the target time, not stale player
timestamps. An early EOF does not mark a known-longer film as completed.

Dependencies: existing FFmpeg, `libbluray.so.2` and the FUSE service. tsMuxer 2.7.0
is used only to author synthetic test fixtures, not for production playback.

## Verification

Native authored Blu-ray over FUSE: control-only MPLS inspection, H.264/AC-3 copy,
two-item repeated-clip playlist, complete timeline and seeking into the second
item. Standalone probe persistence, user-isolated history and stale torrent
rejection. Live HTTPS streams tested for Blu-ray, MPEG and ASF from 20 seconds.
Deployment backup: `/var/backups/mcore/media064-1793826020`.

Expanded stream-copy tests cover FLV, F4V, OGV, 3GP, DIVX and MXF as well as
VOB/MPEG/M2TS/WMV/ASF: decoded frames and audio/video codecs are preserved.
Incompatible RV20 is rejected and its session is reaped. MApp emulator tests
passed selection, rendered frames/audio, time seek, local/server history and
resumed playback for authored Blu-ray, MPEG and ASF fixtures. Cache057 rendered
a persisted Blu-ray selector while TLS was stalled (255 ms); card060 selection
and navigation regressions passed. Signed build and lint passed. Test emulators
and Gradle daemons were reaped.
