# Supported cameras

Everything brand-specific lives in `betterdashcams/cameras/`:

* `profiles.py`: file names and folders per brand, card detection folders.
* `gpsread.py`: GPS formats other than Novatek's `gps ` atom.
* `mp4.py`: the small MP4 reader both use.

The Viofo / Novatek profile is tried first and its GPS atom is read by
`highlights/gps.py` exactly as before, so the original camera is unaffected.
Every GPS reader's output goes through the shared glitch filter
(`gps.drop_glitches`) and comes back as one fix per second of video.

## What each brand does

| Brand | Verified how | Folders | File name | Locked / parking | GPS |
|---|---|---|---|---|---|
| Viofo (Novatek) | real card | `DCIM/Movie`, `RO`, `Parking`, `DCIM/Photo` | `2026_1204_165445_034264[P]F.MP4` | `RO` folder / `P` | `gps ` atom + `freeGPS ` blocks |
| Other Novatek (Vantrue, Rexing, Redtiger, Azdome ...) | names from forums | `DCIM/Movie`, `EMR`, `Event` ... | `2023_0115_143022_001.MOV`, `2023_0115_143022_F.MP4` | folder names | `gps ` atom, else `freeGPS ` blocks found by scanning the first 20 MB |
| BlackVue | BlackVue support "Video File Naming" | `BlackVue/Record` | `20230115_143022_NF.mp4` (type N/P/M/E/I/..., camera F/R/I/O, `S`/`L` copies skipped) | type letter | `.gps` NMEA file with `[unix ms]` timecodes, or the same NMEA in a `gps ` box |
| Tesla | teslamotors/dashcam (GitHub) | `TeslaCam/RecentClips`, `SavedClips/<event>`, `SentryClips/<event>` | `2023-01-15_14-30-22-front.mp4` (front, back, left/right repeater, left/right pillar) | Saved/Sentry folders (Sentry = parking) | protobuf `SeiMetadata` in H.264 SEI NAL units (lat, lon, speed m/s, heading), firmware 2025.44.25+ and HW3+ only |
| Nextbase | Nextbase support "File Names" | `DCIM/Movie`, `Protected` | `240915_143027_001_FH.MP4` (`L` low-quality copies skipped) | `Protected` | ExifTool (several proprietary formats) |
| Garmin | Garmin manual | `DCIM/100EVENT`, `102SAVED`, `103PARKM`, `104TLPSE`, `105UNSVD` | `GRMN0001.MP4`, time from the file | folder | ExifTool |
| 70mai | community reports | `Normal`, `Event`, `Parking` (+ `Front`/`Back`) | `NO20230115-143022-000123F.mp4` (NO/EV/PA) | prefix / folder | ExifTool |
| Thinkware | community reports | `cont_rec`, `evt_rec`, `parking_rec`, `manual_rec` | `REC_2023_01_15_14_30_22_F.MP4` (REC/EVT/MAN/PAR/MOT/SOS) | prefix / folder | ExifTool |
| Insta360 | ExifTool source (ProcessInsta360) | `DCIM/Camera01` | `VID_20230115_143022_00_001.insv` (`00` main lens, `10` back lens; `.mp4` on flat models; `LRV_` proxies skipped) | folder | trailer record 0x700 (53-byte fixes) |
| GoPro | GoPro GPMF spec | `DCIM/100GOPRO` | `GX010123.MP4`, time from the file | - | GPMF `gpmd` track, GPS5 / GPS9 |
| Anything else | - | any | any name with a date + time (`20230115_143022`, `2023-01-15_14-30-22`, `230115_143022` ...) | folder names (`Event`, `Locked`, `Protected`, `Parking` ...) | `.gpx` / `.nmea` next to the clip, NMEA in a subtitle track, ExifTool |

"Time from the file" means the file's modification time (the camera's clock
when it closed the clip) minus the MP4 duration. If no file on a card has a
known name, every video is used that way (`scan_card(fallback=True)`).

Card detection (`importer/volumes.py`) only looks in the folders listed in
`profiles.CARD_FOLDERS` and counts every brand with `detect=True` (all of
them, GoPro and Insta360 included). Files with only a date in the name count
only inside folders just dashcams use (`volumes.DASHCAM_DIRS`: Movie, Normal,
Event, cont_rec ...), so a phone's DCIM/Camera is not taken for a card.
`volumes.detect()` is the one detector: the card bar at the top of the app
(which every page reads) and the Import page both use it, and
`volumes.choose_card()` decides when the app switches to a card on its own.

## ExifTool

If `exiftool` is on `PATH` (or `BDC_EXIFTOOL` points at it), clips whose GPS
we can't parse ourselves are run through `exiftool -ee -n -j -G3`, which
knows dozens of dashcam formats (Garmin, Thinkware, Nextbase, 70mai, Kenwood,
Azdome, DDPAI ...). `BDC_EXIFTOOL=0` turns it off. It is not bundled.

## 360 footage (Insta360)

`cameras/spherical.py` turns 360 video into an ordinary 16:9 picture looking
front, rear, left or right with FFmpeg's `v360` filter:

* **Trip Viewer**: a "360 view" picker appears for 360 trips. Qt can't reframe
  while playing, so each clip is made into 720p flat pieces of 30 s per view
  (`make_chunk`), kept in the cache folder (`.../betterdashcams/flat360`,
  trimmed to 20 GB). The trip opens at once; pieces are made as a visible job
  (progress, speed, time left, Cancel), the one at the playhead first, and
  playback waits on a piece that isn't ready yet. FFmpeg decodes with the
  hardware where it can (VideoToolbox on Macs; `BDC_HWACCEL=0` turns it off)
  and gives up after 120 s without progress. Timings are unchanged, so GPS,
  events and transcripts line up. Only one encoder makes a given piece at a
  time, each into a temp file of its own (two used to share one, and the
  first to stop deleted the other's output: "Error writing trailer: No such
  file or directory"); temp files left by a crash are removed after an hour.
* **Event Search**: every 360 clip is indexed in all four views (`<stem>@front`,
  `@rear` ...), so "a car passing on my left" can be found. Results say which
  view matched (`Moment.view`) and the vision re-check looks at that view.
* **Export**: `bdc export ... --view rear` (GUI: "360 view"), 16:9 output at the
  chosen height. `--copy` can't reframe, so 360 footage is re-encoded anyway.
* **Highlights and incident reports**: highlight videos, the report's clip and
  its stills show the flat front view (`--view` picks another; the Trip
  Viewer's report button passes the view on screen). Stream copy would have
  given the first video stream, which on an X5 is the raw back lens.
* **Combine**: joining `.insv` clips keeps both lens streams and tags the output
  (`comment=bdc:360 tilt=43.2`) so the joined trip is still treated as 360 and
  levelled like its clips (the trailer with the motion record isn't copied).

Layouts handled: one 2:1 dual-fisheye stream, two square per-lens streams
(hstacked first), a single fisheye, or equirectangular exports (spherical
metadata).

Checked on a real Insta360 X5 card (Dec 2026):

* Each `.insv` holds two 1920x1920 HEVC streams plus AAC; the **second
  stream is the front lens** (`DUAL_FRONT_STREAM`; the camera's own
  `LRV_..._01_` preview, 1664x832 H.264 dual fisheye, puts it on the left).
  "Front" is whichever lens faced forward when mounted: if yours faced back,
  pick "rear".
* Long recordings are split into ~8 GB files (`_002`, `_003` ...) that all keep
  the recording's start time in the name; `scan_card` reads each clip's real
  length from the MP4 and starts each later piece where the one before ends
  (`chain_split_recordings`; the footage library does the same for clips
  imported before this, so Stats/Map/reports agree).
* The trailer's record chain stops after a few records; record 0x000 is a
  directory of 10-byte entries (type, format, length, offset from the trailer
  start; id = type << 8 | format). `insta360_records` reads it.
* Record 0x300 (motion) is 20-byte samples at ~1 kHz: uint64 timestamp and six
  offset-binary uint16 (accel x y z, gyro x y z, ~1019 counts per g). The
  front lens looks along -y. The mean accelerometer reading is gravity, which
  gives how far the camera is tilted (`Layout.tilt`, e.g. 43 degrees on a
  roof mount); `v360` levels it (`pitch` with `rorder=pyr`). Combined trips
  lose the trailer and keep the clips' median tilt in their `comment` tag.
* No GPS record (0x700) unless the camera was paired with Insta360's GPS
  Preview Remote or the phone app while recording (the X5 has no GPS itself).
  The Map page says so instead of "pick the card".
* In the app: the Card page counts each file's real length (hours, Recorded
  per day, a Length column); dashcam clips, which are not probed on scan, still
  count a minute each and the page says how many. Event Search counts a 360 clip
  once (not once per view), calls a card clip indexed only when all four views
  are, and names the view each hit was seen in.

Lens field of view (`LENS_FOV` = 200) and older one-stream `.insv` files are
still from the format descriptions.

## Not done yet / follow-ups

* Event Search indexes each 360 view in its own pass over the file (four
  reads of an 8 GB X5 clip); one pass with four v360 outputs would be faster.
* Not checked against real files from any brand except Viofo. Names marked
  "community reports" are the least certain; a file list from a real card
  of each brand would confirm them.
* Tesla: the six cameras are listed separately; a multi-camera grid view
  would suit them. `event.json` (saved/sentry reason and location) is not
  read yet.
* BlackVue `.3gf` (accelerometer) and Tesla SEI acceleration could feed
  hard-braking detection directly instead of GPS speed.
* Insta360 GPS times are relative to the first fix, so a clip whose GPS
  starts late is shifted to its start.
