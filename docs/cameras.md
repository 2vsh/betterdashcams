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
`profiles.CARD_FOLDERS` and only counts brands with `detect=True`; GoPro and
date-only names are left out so phones and action cams aren't auto-imported.

## ExifTool

If `exiftool` is on `PATH` (or `BDC_EXIFTOOL` points at it), clips whose GPS
we can't parse ourselves are run through `exiftool -ee -n -j -G3`, which
knows dozens of dashcam formats (Garmin, Thinkware, Nextbase, 70mai, Kenwood,
Azdome, DDPAI ...). `BDC_EXIFTOOL=0` turns it off. It is not bundled.

## Not done yet / follow-ups

* Not checked against real files from any brand except Viofo. Names marked
  "community reports" are the least certain; a file list from a real card
  of each brand would confirm them.
* 360 footage (Insta360 `.insv`) is recognised and its GPS read, but the
  Trip Viewer, Event Search frames and Export show the raw dual-fisheye
  picture. Next step: reframe with FFmpeg's `v360` filter
  (`v360=dfisheye:flat:yaw=0:h_fov=110:v_fov=70` for forward, `yaw=180`
  rear, `±90` sides), offered as a "view" choice in the viewer and export,
  and used for search frames so the AI sees a normal picture. Newer
  Insta360 models keep both lenses as two video streams in one `.insv`; that
  needs the second stream picked out.
* Tesla: the six cameras are listed separately; a multi-camera grid view
  would suit them. `event.json` (saved/sentry reason and location) is not
  read yet.
* BlackVue `.3gf` (accelerometer) and Tesla SEI acceleration could feed
  hard-braking detection directly instead of GPS speed.
* Insta360 GPS times are relative to the first fix, so a clip whose GPS
  starts late is shifted to its start.
