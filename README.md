# betterdashcams

All in one toolkit for dashcam footage. First feature: join the camera's
1-minute loop clips into one video per trip, without re-encoding.

## Download the app (no Python needed)

Ready-made builds are on the [Releases page](https://github.com/2vsh/betterdashcams/releases):
`nightly` is rebuilt from `main` each night it changes, and `v*` tags are stable releases.
FFmpeg is included.

| System | File | First open |
| --- | --- | --- |
| **macOS** (Apple Silicon) | `Betterdashcams-<version>-macOS-arm64.zip` | Unzip, drag `Betterdashcams.app` to Applications. It is not notarized, so macOS blocks the first open: System Settings > Privacy & Security > **Open Anyway** (or `xattr -dr com.apple.quarantine /Applications/Betterdashcams.app`). |
| **Windows** (x64) | `Betterdashcams-<version>-Windows-x64.zip` | Unzip anywhere, run `Betterdashcams.exe`. On a SmartScreen warning: More info > Run anyway. |

Transcription and event search are too big to ship (PyTorch alone is 1-4 GB),
so the app downloads them the first time you need them: the **Install
transcription** / **Install event search** buttons on those pages, or
`bdc extras install transcribe` / `bdc extras install search`. They go into a
per-user folder (`%LOCALAPPDATA%\betterdashcams\extras` on Windows,
`~/Library/Application Support/betterdashcams/extras` on macOS);
`bdc extras` lists what is installed and `bdc extras reset` deletes it all.

The app also contains the command line: `bdc.exe` next to `Betterdashcams.exe`,
or `Betterdashcams.app/Contents/MacOS/bdc` on a Mac.

## Install from source

Download the repo (Code > Download ZIP, or `git clone`) and unzip it somewhere
permanent. Then run the installer for your system:

| System | How |
| --- | --- |
| **Windows** | Double-click `install.bat` |
| **macOS** | Double-click `install.command` (the first time: right-click > Open), or run `bash install.sh` in Terminal |
| **Linux** | Run `bash install.sh` in a terminal |

`install.sh` checks whether it is on macOS or Linux (and hands over to
`install.bat` if run from Git Bash on Windows). Every installer:

1. installs Python 3.10+ and FFmpeg if they are missing (winget on Windows,
   Homebrew on macOS, apt / dnf / pacman / zypper on Linux, asking first),
2. creates a private environment in `.venv` and installs `bdc` with
   transcription and the desktop app,
3. with an NVIDIA GPU (Windows and Linux), also installs the CUDA 12 / cuDNN 9
   libraries (the `[gpu]` extra, about 1 GB) and runs a quick GPU test,
4. puts `bdc` on your PATH and adds a "Betterdashcams" launcher (desktop and
   Start menu on Windows, `~/Applications` on macOS, the applications menu on Linux).

Only an up-to-date NVIDIA driver is needed for the GPU, no CUDA Toolkit. On a
fast card, `bdc transcribe <card> -o out --model large-v3 --compute-type float16`
is quick and the most accurate. Macs transcribe on the CPU. Re-run the
installer after updating the code; it is safe to run more than once.

Manual install: Python 3.10+, FFmpeg on PATH, then
`pip install -e '.[transcribe,gui]'` (add `,gpu` for NVIDIA).

```sh
pip install -e .
bdc trips /Volumes/Untitled                  # list trips found on the card
bdc combine /Volumes/Untitled -o ~/Movies/dashcam            # join every trip
bdc combine /Volumes/Untitled -o out --date 2026-12-04       # one day
bdc combine /Volumes/Untitled -o out --trip 2026-12-04_125413 --dry-run  # preview one trip (ID from `bdc trips`)
```

## Import (plug in the card)

```sh
bdc import auto -l D:\Dashcam --then all     # copy new footage, then combine + transcribe + highlights
bdc import /Volumes/Untitled -l ~/Dashcam -n  # preview what would be copied
bdc import-check auto -l ~/Dashcam            # is every file on the card in the library? (safe to wipe)
bdc import-watch -l ~/Dashcam --then all      # leave running: imports each time the card is inserted
bdc cards                                     # which mounted volumes look like the dashcam card
```

The **Import** page in the app does the same: it watches for the card (a
volume with `DCIM/Movie` holding camera-named files) on macOS, Windows and
Linux and imports it as soon as it's plugged in.

* **Library.** A folder on your computer or an external drive. `DCIM/` inside it
  mirrors the card, so every command and page can use the library like a card
  ("Browse library"). Outputs go to `Combined/`, `Transcripts/`, `Highlights/`.
* **Verified.** Each file is copied to a `.part` file, read back and compared
  (BLAKE2b) with the bytes read from the card before it counts as imported.
* **Deduplicated.** Files already in the library are skipped. A clip the camera
  locked later (moved into `RO`) is moved to `RO` in the library too. A different
  file with the same name is kept under `Conflicts/`, never overwritten.
* **Disk space.** Import stops before the library drive drops below *Keep free*
  (default 5 GB). Combined videos take about as much space again as the clips.
* **Never deletes from the card.** `bdc import-check` re-reads the whole card and
  says "safe to wipe" only when every clip and photo is in the library byte for
  byte. Then format the card in the camera's menu.
* **Shared library store** (`<library>/.bdc/library.db`, `betterdashcams/library.py`):
  every clip by a stable ID (the camera's file stem), its duration and per-second
  GPS, per-clip results of other features, and the import history. New features
  should read from here rather than re-scanning the card.

## Desktop app

```sh
pip install -e '.[gui,transcribe]'
bdc gui            # or: bdc-gui
```

On Windows, `install.bat` sets everything up and puts a **Betterdashcams**
shortcut on the desktop. The app uses Qt (PySide6), so it looks native on macOS
and Windows. It has a page per feature:

* **Card**: totals, a per-day breakdown and every clip on the card (filterable,
  double-click to play).
* **Trips & Combine**: trips with length, size, locked clips, gaps and whether
  they are already combined; pick some (or all) and combine.
* **Transcribe**: run Whisper with any model/device, see coverage of the card,
  and search everything that was said.
* **Trip Viewer**: play a whole trip as one scrubbable video, either the raw
  1-minute clips straight off the card (played back to back, no combining
  needed) or a combined `trip_….mp4` (its `.json` sidecar maps it back to the
  clips). The timeline under the video has a speed curve and a lane per event
  type: highlight moments, hard brakes (from GPS, found automatically), loud
  spikes, keywords and every spoken line (from transcripts), locked clips and
  recording gaps. Click or drag to scrub, wheel to zoom, `[` `]` to jump between
  events. The side panel shows clock time, clip, speed, GPS position (with map
  links), heading, distance, a small route map and a table of every event.
  Loud spikes need audio analysis, so **Find highlights for this trip** runs
  `bdc highlights` on just that trip in the Jobs panel. Video playback needs Qt
  Multimedia (`PySide6-Addons`, part of the `gui` extra).
* **Map**: every trip's GPS route on one map, from the footage library (all
  imported trips) plus whatever is on the card. Filter by date (or last 7/30/90
  days), drive/parking, a named place ("trips that pass near Home") or an area
  you draw with Shift+drag. Pins mark highlight moments (◆, from
  `highlights.json`), hard brakes, locked clips (■) and Event Search hits.
  Colour routes by trip or by speed. Hover for details; double-click a route or
  pin (or a row in the Trips / Pins tables) to open the Trip Viewer at that
  moment. The Places tab names places (right-click the map → *Add a place
  here*) and lists frequent stops, i.e. where trips most often start and end.
  The street map comes from OpenStreetMap tiles: only what's on screen is
  downloaded, two at a time, cached on disk for 30 days. Untick *Map tiles* to
  stay fully offline (routes on a plain grid). GPS read from card clips is
  cached too, so only new clips are parsed.
* **Export**: make a highlight reel from `highlights.json` (pick moments or take
  the top N) or export one stretch of footage, with speed, date/time, a mini-map
  and a label burned in. Shows which clips each export uses, GPS coverage and top
  speed before you start, renders a **Preview frame** with the overlay, and lists
  past exports. See [Export](#export-reels-and-clips).
* **Stats**: distance, driving and moving time, average and top speed, hard
  brakes and locked clips per day, week, month or trip, from the footage
  library. A bar chart of any of those per period (click a bar to list its
  trips), minutes at each speed and moving time by hour of day, a table of
  periods, every trip and every hard brake (double-click to watch it in the
  Trip Viewer). km or miles; hard-brake threshold adjustable.

Long work runs in the **Jobs** panel at the bottom as a `bdc ...` subprocess, so
the window never freezes, jobs queue up and can be cancelled, and each job shows
progress, elapsed time, ETA and its full log (including the exact command, so
you can rerun it in a terminal).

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

* The camera's per-second GPS track is not part of the joined video, so it is
  saved next to it: per clip in the `.json` sidecar (the Trip Viewer uses it
  after the card has looped over the originals) and as a `.gpx` track for
  maps and other apps.
* `--faststart` puts the MP4 index at the front for web streaming. It is off by
  default because it writes each (multi-GB) file a second time.

## Highlights

```sh
bdc highlights /Volumes/Untitled --date 2026-12-04 -o highlights        # one day
bdc highlights /Volumes/Untitled --top 20 --no-cut                       # just list the best 20
bdc highlights /Volumes/Untitled --transcripts transcripts --keywords "watch out,whoa,holy"
```

Finds moments worth a look and cuts a 20 second clip around each one (10 s
before, 10 s after; stream copy, so it is fast and lossless). Signals:

* **Hard braking** from the GPS speed the camera embeds in every clip (one fix a
  second, `highlights/gps.py`). Default 0.35 g over 2 s. Single-second GPS
  dropouts to 0 km/h are filtered out.
* **Loud spikes** (honks, shouts, bangs): 15 dB above the clip's own road noise
  and at least -18 dBFS.
* **Keywords** in `bdc transcribe` output (`./transcripts` is used if present).
* **Locked clips**: this camera saves no raw G-sensor data, but it moves clips it
  locked (G-sensor bump or the lock button) to `RO/`. Those score extra.

Each moment gets a score (braking 3, keyword 2, locked 2, loud 1 to 2.5, summed
when several happen together); `--min-score` (default 2) and `--top` choose
which get cut. Everything found is in `highlights.json`. GPS and loudness are
cached in `<out>/.cache`, so re-running with other thresholds is instant. All
thresholds are first guesses from one day of footage; see `bdc highlights -h`.

## Export (reels and clips)

```sh
bdc export reel ~/Dashcam                                   # library: every moment in Highlights/highlights.json
bdc export reel /Volumes/Untitled --highlights highlights/highlights.json --top 8
bdc export reel ~/Dashcam --pick 1,4,5 --pre 4 --post 8 -o reel.mp4
bdc export clip ~/Dashcam --at 2026-12-04T16:54:50 --before 10 --after 20
bdc export clip ~/Dashcam --from 2026-12-04T16:54:00 --to 2026-12-04T16:58:00 --overlay speed,map
bdc export clip /Volumes/Untitled --at 2026-12-04T16:54:50 --copy -o ~/Desktop   # instant, no overlay
bdc export clip ~/Dashcam --at 2026-12-04T16:54:50 --still preview.png         # one frame, to check the look
```

* **Overlay** (`--overlay`, default all): speed (bottom left, `--units mph|kmh`,
  default mph), camera date and time under it, a north-up mini-map of the
  segment's route with the part already driven, a dot that glides between GPS
  fixes, a scale bar and coordinates (bottom right), and for reels a label such
  as "Hard braking: 0.45 g, 72 -> 40 km/h" (top left). Drawn by FFmpeg's libass
  (`ass` filter) as vector shapes, so no map tiles are needed. FFmpeg builds
  without libass (Homebrew's, for one) get the same overlay drawn with Pillow
  instead (`--renderer auto|libass|pillow`, default auto).
  Single-second GPS dropouts are smoothed; a missing fix shows `--`.
* **Speed of export**: overlays mean a re-encode. The default is 1080p
  (`--height`, never upscales; `source` keeps 4K) with libx264. `--encoder
  h264_nvenc` (NVIDIA), `h264_videotoolbox` (Mac) or `h264_qsv` (Intel) are much
  faster. `--copy` skips encoding entirely: no overlay, cuts on keyframes.
* **Reels**: each moment gets `--pre`/`--post` seconds (default 6/6, at most
  `--max-length` 25 s), crosses clip boundaries but never a recording gap, and
  fades in and out (`--no-fade` for hard cuts). Segments are encoded with the
  same settings and joined without re-encoding.
* **Output**: `<library>/Exports` for a library, else `./exports`, or `-o` (a
  folder or an `.mp4`). Each video gets a `.json` sidecar with every segment's
  place in the video, its source clips and in/out points, GPS coverage and top
  speed. The card is never written to.
* GPS comes from the footage library when the clips are imported, otherwise
  straight from each clip (cached).

## Event search (natural language)

```sh
bdc search-setup                                   # once: PyTorch (CUDA build on NVIDIA), transformers
bdc index /Volumes/Untitled                        # ~1 frame/s of every drive clip -> ~/dashcam/search-index
bdc search "a cyclist at night"
bdc search "stopped at a red light" --max-speed 2
bdc search "car cutting in front of me" --recheck 15     # a vision model re-checks the top 15
bdc search "police car" --combined ~/Videos/dashcam/trip_2026-12-04_1654_F.mp4
```

Or use the **Event Search** page in the app: type a description, get a gallery of
matching moments with times, speed, nearby speech and a film strip around each
hit, then **Add to Timeline** to mark them in the Trip Viewer. The Trip Viewer
also has a "Find moments" box that searches just the open trip.

How it works:

* **Index once.** `bdc index` decodes only keyframes (about one a second on this
  camera, so much faster than a full decode) and embeds each frame with
  SigLIP 2 (`google/siglip2-base-patch16-384` by default) on CUDA, Apple GPU
  (MPS) or CPU. Per clip it stores the embeddings, a small JPEG thumbnail per
  frame, GPS speed and hard-brake times, about 25 MB per hour of footage.
  Already-indexed clips are skipped. Combined trip videos can be indexed too.
* **Search instantly.** The description is embedded and compared with every
  frame. Neighbouring matching frames merge into one moment. Filters: speed,
  near a hard brake, locked only, time range, near speech matching a regex, one
  combined video. Words that were also said nearby (from `bdc transcribe`) give
  a small boost.
* **Re-check with a vision model.** Single-frame models are good at what is in
  view (a red truck, rain, a tunnel) and weak at actions over time (someone
  cutting you off). `--recheck N` shows six frames around each of the top N to
  a local vision-language model (Qwen3-VL 2B by default; 4B/8B and SmolVLM2 also
  work) and re-ranks by its yes/no confidence, keeping its one-line answer.
* **Combined videos.** Hits on card clips are mapped into a combined trip video
  through its `.json` sidecar, so nothing is re-indexed.

Disk: PyTorch 1-4 GB, search model ~1.5 GB, vision model ~4.5 GB (2B), the last
two downloaded on first use into `~/.cache/huggingface`. Scores and prompt
templates are first guesses; tune them on real footage.

## Incident report (for insurance)

In the **Trip Viewer**, move to the moment and click **Incident report**. Or:

```sh
bdc report 2026_1204_125413_034200F --at 42        # clip ID from the library, seconds into it
bdc report /Volumes/Untitled/DCIM/Movie/RO/2026_1204_125613_034202F.MP4 --at 12
bdc report --time 2026-12-04T12:55:30 --title "Rear-ended on Main St"
```

It writes `Reports/Incident_<date>_<time>/` (in the library, else
`~/dashcam/reports`) holding:

* **the PDF**: local (camera clock) and UTC time, GPS position with map links,
  speed and heading, top speed, hard braking worked out from GPS speed, a hero
  still; a route map (OpenStreetMap tiles from the Map page's cache, a few
  fetched if missing, or a coordinate grid offline) and a speed-over-time graph;
  six stills from -10 s to +5 s; what was said (from `bdc transcribe`); the
  original clip names, sizes and SHA-256 hashes (and the import-time BLAKE2b);
  and every GPS reading in the window;
* **the clip**: 30 s before to 30 s after, cut from the originals by stream
  copy (no re-encoding), across clip boundaries;
* full-size stills, `map.png`, `gps.csv`, and `SHA256SUMS.txt` covering the
  originals and every file in the folder (`--zip` also packs it).

`--before/--after`, `--stills -5,0,5`, `--paper a4`, `--offline`, `--no-clip`.

## Driving stats

```
bdc stats                       # per day: distance, time, avg/top speed, hard brakes, locked clips
bdc stats --by week --mph       # per week, in miles
bdc stats --by trip --since 30d # every trip in the last 30 days
bdc stats --by month --chart brakes
bdc stats --json                # totals, periods and trips (with each hard brake) as JSON
bdc stats --csv > stats.csv
```

Reads the footage library only (`bdc import` first; `bdc library-index` reads
GPS for clips imported without it). Only drive clips count, one camera per trip
(front preferred) so front and rear aren't counted twice. GPS glitches are
filtered before measuring: (0, 0) fixes, single-fix spikes, jumps faster than
250 km/h, speed blips (3-sample median), and drift while standing still. Gaps
of up to 2 minutes (tunnels) are bridged with a straight line. Hard brakes are
the same GPS-speed detector as highlights (default 0.35 g over 2 s from 20 km/h).

## Layout

```
betterdashcams/
  clips.py        shared card scanner (Clip, scan_card)
  library.py      shared footage library: clip IDs, GPS, per-clip results (SQLite)
  importer/       card detection + verified import (`bdc import`, `import-check`, `cards`)
  ffmpeg.py       ffprobe/ffmpeg helpers
  cli.py          `bdc` entry point; each feature registers its subcommands
  combine/        trips + lossless join (`bdc trips`, `bdc combine`)
  transcribe/     offline speech-to-text (`bdc transcribe`, `bdc transcribe-search`)
  highlights/     hard braking, loud moments, keywords -> short clips (`bdc highlights`)
  search/         natural-language event search (`bdc index`, `bdc search`, `bdc search-setup`)
  mapview/        trip routes, pins, places and filters for the Map page
  export/         reels and clips with burned-in overlays (`bdc export reel|clip`)
  report/         incident report PDF (`bdc report`): data, static map, layout
  stats/          driving stats per trip/day/week/month (`bdc stats`, Stats page)
  gui/            desktop app (`bdc gui`)
    app.py        window: card bar, page list, jobs panel
    jobs.py       runs `bdc` subcommands in the background
    pages/        one module per feature, listed in pages/__init__.py
```

### Adding a feature to the app

1. Give it a `bdc` subcommand. Print lines starting with `[i/n]` and the GUI
   shows a progress bar and ETA for free.
2. Add `betterdashcams/gui/pages/<feature>.py` with a `Page` subclass (see
   `pages/base.py`; `pages/combine.py` is a full example). Read the card from
   `self.ctx.scan`, start work with `self.ctx.jobs.submit(title, [args...])`.
3. Add the class to `PAGES` in `pages/__init__.py`.

## Building the app

`packaging/` holds the PyInstaller build. `python packaging/build.py` downloads
a static FFmpeg (`fetch_ffmpeg.py`), builds the app with both executables
(window + `bdc`), smoke-tests it and zips it into `dist/`. The
[Build app](.github/workflows/build-app.yml) workflow runs this on macOS and
Windows for tags, nightly, and pull requests that touch packaging; run it by
hand from the Actions tab to publish a fresh nightly. Inside the app,
`betterdashcams/runtime.py` puts the bundled FFmpeg on PATH, points GUI jobs at
the bundled `bdc`, and adds the extras folder to `sys.path`.

## Tests

```sh
pip install -e '.[dev]' && pytest
```

Most feature tests run end to end on a generated card
(`tests/test_synthetic_card.py`): real MP4 clips with embedded GPS (one hard
brake), a locked clip, a horn, a muted mic, a parking clip and a photo, made by
`betterdashcams/synthetic.py` in a few seconds. New features should add a test
there. To try the app without the camera:

```sh
bdc demo-card ~/demo-card   # then open ~/demo-card in the app, or run any bdc command on it
```
