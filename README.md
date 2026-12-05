# betterdashcams

All in one toolkit for dashcam footage. First feature: join the camera's
1-minute loop clips into one video per trip, without re-encoding.

Requires Python 3.10+ and FFmpeg (`brew install ffmpeg` on macOS).

### Windows: one double-click install

Download the repo (Code > Download ZIP, or `git clone`), unzip it somewhere
permanent, and double-click **`install.bat`**. It:

1. installs Python 3.12 and FFmpeg with `winget` if they are missing,
2. creates a private environment in `.venv` and installs `bdc` with transcription,
3. if an NVIDIA card is found, also installs the CUDA 12 / cuDNN 9 libraries
   (`pip install -e .[transcribe,gpu]`, about 1 GB) and runs a quick GPU test,
4. adds `bdc` to your PATH and writes `bdc-terminal.bat`, a double-clickable
   terminal with `bdc` ready.

Then, in a new terminal: `bdc trips E:\` (your SD card's drive letter). Only an
up-to-date NVIDIA driver is needed for the GPU; no separate CUDA Toolkit. On a
fast card, `bdc transcribe E:\ -o out --model large-v3 --compute-type float16`
is both quick and the most accurate. Re-run `install.bat` after updating the
code; it is safe to run more than once.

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
