# betterdashcams

All in one toolkit for dashcam footage. First feature: join the camera's
1-minute loop clips into one video per trip, without re-encoding.

Requires Python 3.10+ and FFmpeg (`brew install ffmpeg` on macOS).

```sh
pip install -e .
bdc trips /Volumes/Untitled                  # list trips found on the card
bdc combine /Volumes/Untitled -o ~/Movies/dashcam            # join every trip
bdc combine /Volumes/Untitled -o out --date 2026-12-04       # one day
bdc combine /Volumes/Untitled -o out --trip 57 --dry-run     # preview one trip
```

The card is only read. `bdc combine` refuses to write inside it.

## How clips become trips

* Clips are read from `DCIM/Movie`, `DCIM/Movie/RO` (locked event clips, which
  the camera moves out of the loop folder, so they are put back in place) and
  `DCIM/Movie/Parking`. macOS `._*` files are ignored.
* Names look like `2026_1204_165445_034264F.MP4`: start time, sequence number,
  `P` for parking mode, then the camera (`F` front; `R` rear and `I` interior
  are assumed for multi-camera models).
* A gap of more than `--gap` seconds (default 120) between clips starts a new
  trip. Parking footage is left out unless `--kind parking` or `--kind all`.
* Each camera gets its own file: `trip_2026-12-04_125413_F.mp4`, plus a
  `.json` sidecar listing each source clip and its offset in the joined video.
* Clips are joined with stream copy (no quality loss). Unreadable clips are
  skipped and listed in the sidecar. If codec settings change mid-trip the
  output is split into `_part1`, `_part2`, ...

Note: the camera's per-second GPS data lives inside each source clip and is not
carried into the joined file. Use the sidecar offsets to map back to it.

## Layout

```
betterdashcams/
  clips.py        shared card scanner (Clip, scan_card)
  ffmpeg.py       ffprobe/ffmpeg helpers
  cli.py          `bdc` entry point; each feature registers its subcommands
  combine/        trips + lossless join (`bdc trips`, `bdc combine`)
```

## Tests

```sh
pip install -e '.[dev]' && pytest
```
