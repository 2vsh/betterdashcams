# betterdashcams

One program for everything you do with dashcam footage: join the camera's
1-minute clips into one video per drive, play a whole trip with every event
marked on the timeline, see all your drives on a map, transcribe what was said,
find the moments worth keeping, and search your footage by describing what
happened ("a cyclist at night").

Everything runs on your own computer. The SD card is only ever read.

![The Trip Viewer: a whole trip with speed, hard brakes, speech and highlights on the timeline](docs/screenshots/trip-viewer.png)

**Contents:**
[Install](#install) ·
[Quickstart](#quickstart) ·
[The desktop app](#the-desktop-app) ·
[Card](#card) ·
[Trips and combine](#trips-and-combine) ·
[Trip Viewer](#trip-viewer) ·
[Map](#map) ·
[Transcribe](#transcribe) ·
[Highlights](#highlights) ·
[Event Search](#event-search) ·
[Importing footage](#importing-footage) ·
[Troubleshooting](#troubleshooting) ·
[For developers](#for-developers)

## Install

Download the repo (**Code → Download ZIP**, or `git clone`) and unzip it
somewhere permanent. Then run the installer for your system:

| System | How |
| --- | --- |
| **Windows** | Double-click `install.bat` |
| **macOS** | Double-click `install.command` (the first time: right-click → Open), or run `bash install.sh` in Terminal |
| **Linux** | Run `bash install.sh` in a terminal |

Every installer:

1. installs Python 3.10+ and FFmpeg if they are missing (winget on Windows,
   Homebrew on macOS, apt / dnf / pacman / zypper on Linux), asking first,
2. creates a private environment in `.venv` and installs the `bdc` command with
   transcription and the desktop app,
3. with an NVIDIA GPU (Windows and Linux), also installs the CUDA libraries
   for fast transcription (about 1 GB) and runs a quick GPU test,
4. asks whether to install Event Search (PyTorch, a few GB),
5. puts `bdc` on your PATH and adds a **Betterdashcams** launcher (desktop and
   Start menu on Windows, `~/Applications` on macOS, the applications menu on
   Linux).

Only an up-to-date NVIDIA driver is needed for the GPU, not the CUDA Toolkit.
Macs transcribe on the CPU. Re-run the installer after updating the code; it is
safe to run more than once.

**Manual install:** Python 3.10+, FFmpeg on your PATH, then
`pip install -e '.[transcribe,gui]'` (add `,gpu` for an NVIDIA card).

## Quickstart

1. Put the dashcam's SD card in your computer.
2. Open **Betterdashcams** from the desktop / Start menu / Applications (or run
   `bdc gui`).
3. Type or browse to the card at the top of the window: `E:\` on Windows,
   `/Volumes/Untitled` on a Mac, `/media/<you>/<card>` on Linux.
4. Open **Trip Viewer**, pick a trip and press Play. Speed, hard brakes and
   locked clips are on the timeline straight away.
5. Copy the footage off the card before it loops over it:
   `bdc import auto -l D:\Dashcam` (see [Importing footage](#importing-footage)).

From the command line, the same card works with every command:

```sh
bdc trips /Volumes/Untitled                            # list the drives on the card
bdc combine /Volumes/Untitled -o ~/Movies/dashcam      # one video per drive
bdc highlights /Volumes/Untitled -o highlights         # cut the best moments
bdc transcribe /Volumes/Untitled -o transcripts        # what was said, with times
bdc search "a cyclist at night"                        # after `bdc index`
```

Every command has `-h` with all its options.

## The desktop app

![The app window: page list on the left, the card at the top, jobs at the bottom](docs/screenshots/card.png)

* **The card** goes in the box at the top. Every page reads from it. **Rescan**
  after you re-insert the card.
* **Pages** are listed on the left (`Ctrl+1` … `Ctrl+9` switch between them).
* **Jobs** at the bottom: slow work (combining, transcribing, highlights,
  indexing) runs there as a background `bdc …` process, so the window never
  freezes. Jobs queue up, can be cancelled, and show progress, elapsed time, an
  ETA and their full log, starting with the exact command so you can rerun it
  in a terminal.
* **Help:** press `F1`, or the **?** next to a page's title, for help on that
  page. The **Help** page has every topic and a search box. Most buttons and
  tables explain themselves when you hover over them.
* The status bar shows whether FFmpeg was found.

## Card

Everything on the card: totals, a breakdown per day, and a table of every clip
and photo. Type in the filter box to narrow it (`locked`, `12-04 16:`,
`parking`), double-click a clip to play it, `Ctrl+C` copies selected rows.

How the camera stores footage:

* `DCIM/Movie` holds the loop recording, `DCIM/Movie/RO` the clips the camera
  *locked* (after a bump or the lock button), `DCIM/Movie/Parking` parking
  mode, and `DCIM/Photo` photos. macOS `._*` files are ignored.
* Names look like `2026_1204_165445_034264F.MP4`: the start time, a sequence
  number, `P` for parking, then the camera (`F` front; `R` rear and `I`
  interior on multi-camera models).
* Each clip also holds one GPS fix a second (position, speed, heading), which
  the Trip Viewer, Map, Highlights and Event Search read.

## Trips and combine

![Trips & Combine: every drive with its length, gaps and locked clips](docs/screenshots/combine.png)

The camera records 1-minute clips. Clips with less than the **gap** (default
120 s) between them form one trip. The **Trips & Combine** page lists every trip
with its length, size, locked clips, recording gaps and whether it is already
combined. Pick some (or all) and press **Combine selected**; **Dry run** shows
what would be written first.

* Each camera gets its own file, e.g. `trip_2026-12-04_125413_F.mp4`, plus a
  `.json` sidecar listing each source clip and where it starts in the video.
* Clips are joined with stream copy: fast, and no quality loss. Unreadable
  clips are skipped and listed in the sidecar. If the camera's settings changed
  mid-trip the output is split into `_part1`, `_part2`, …
* Locked clips are put back in their place in the trip. Parking footage is left
  out unless you choose `--kind parking` or `all`.
* The GPS stays in the source clips; the sidecar maps the video back to them,
  so the Trip Viewer and Event Search still know the speed and position.

```sh
bdc trips /Volumes/Untitled
bdc combine /Volumes/Untitled -o out --date 2026-12-04     # one day
bdc combine /Volumes/Untitled -o out --trip 57 --dry-run   # preview one trip
bdc combine <library> -o out --update     # re-join trips that gained clips since
```

`bdc combine` refuses to write inside the card.

## Trip Viewer

![Trip Viewer](docs/screenshots/trip-viewer.png)

Plays a whole trip as one video you can scrub: either the raw 1-minute clips
straight off the card (played back to back, no combining needed) or a combined
`trip_….mp4` (**Open combined video…**).

**The timeline** under the video has a speed curve and a lane per kind of event,
each of which you can switch off:

* **Highlights** from `bdc highlights`,
* **Hard brakes**, found from the GPS speed automatically,
* **Loud** spikes (honks, shouts, bangs),
* **Keywords** and every **spoken line**, from transcripts,
* **Locked** clips and recording **gaps**,
* markers other pages added, such as **Event Search** hits.

| Key | Does |
| --- | --- |
| `Space` or `K` | play / pause |
| `←` `→` | back / forward 5 s (`Shift` for 1 s) |
| `J` `L` | back / forward 10 s |
| `[` `]` | previous / next event |
| `+` `-` `F` | zoom in / out / whole trip |
| wheel, `Shift`+wheel | zoom, pan |

The side panel shows the clock time, clip, speed, GPS position (with map
links), heading, distance, a small route map and a table of every event
(double-click to jump there). **Find highlights for this trip** runs highlight
detection on just this trip, which adds the loud spikes. **Find moments**
searches the open trip by description (see [Event Search](#event-search)).

Video playback needs Qt Multimedia (`PySide6-Addons`, part of the `gui` extra,
which the installers include).

## Map

![Map: every trip's route, with pins for hard brakes and highlights](docs/screenshots/map.png)

Every trip's GPS route on one map, from the footage library (everything you
have imported) plus whatever is on the card.

* **Filter** by date (or the last 7/30/90 days), drive or parking, only trips
  with pins, a named place ("trips that pass near Home"), or an area you draw
  with `Shift`+drag.
* **Pins** mark highlight moments (◆), hard brakes, locked clips (■) and Event
  Search hits.
* **Colour** routes by trip or by speed. Hover for details.
* **Double-click** a route or pin (or a row in the Trips / Pins tables) to open
  the Trip Viewer at that moment.
* **Places:** right-click the map → *Add a place here* to name it. The
  *Frequent stops* table lists where trips most often start and end.

The street map comes from OpenStreetMap: only what's on screen is downloaded,
two tiles at a time, and cached for 30 days. Untick **Map tiles** to stay fully
offline (routes on a plain grid). GPS read from card clips is cached, so only
new clips are parsed.

## Transcribe

![Transcribe: run Whisper and search everything that was said](docs/screenshots/transcribe.png)

Turns what was said in the car into text with timestamps, offline, with
[Whisper](https://github.com/SYSTRAN/faster-whisper). On the **Transcribe**
page choose a model and press **Transcribe card**; the lower half searches
everything that was said (double-click a line to open its clip).

* `small` is the default. On an NVIDIA card, `large-v3` with compute type
  `float16` is quick and the most accurate.
* Clips that already have a transcript are skipped, so re-running only does
  new ones. **Redo done clips** (`--force`) redoes them.
* Low-confidence lines (Whisper inventing words over road noise) are dropped
  unless you tick **Keep low-confidence**.
* Output per clip: `<clip>.json` and `<clip>.srt`, plus `index.jsonl` and
  `transcript.txt` for the whole card with clock times.

```sh
bdc transcribe /Volumes/Untitled -o transcripts --since 2026-12-04
bdc transcribe /Volumes/Untitled -o out --model large-v3 --compute-type float16
bdc transcribe-search "watch out" -o transcripts
```

Transcripts feed keyword highlights, the speech lane in the Trip Viewer and
the "Boost if said" option in Event Search.

## Highlights

Finds moments worth a look and cuts a 20 second clip around each one (10 s
before, 10 s after; stream copy, so fast and lossless).

| Signal | How it is found | Score |
| --- | --- | --- |
| Hard braking | GPS speed drops 0.35 g over 2 s (single-second GPS dropouts ignored) | 3 |
| Keyword | a word like "watch out" in the transcripts | 2 |
| Locked clip | the camera moved it to `RO/` after a bump or the lock button | 2 |
| Loud spike | honk, shout or bang: 15 dB over the clip's road noise and at least -18 dBFS | 1 to 2.5 |

Scores add up when several happen together. `--min-score` (default 2) and
`--top` choose which get cut. Everything found is in `highlights.json`, which
the Trip Viewer and Map read. GPS and loudness are cached in `<out>/.cache`, so
re-running with other thresholds is instant.

```sh
bdc highlights /Volumes/Untitled --date 2026-12-04 -o highlights
bdc highlights /Volumes/Untitled --top 20 --no-cut      # just list the best 20
bdc highlights /Volumes/Untitled --keywords "watch out,whoa,holy"
```

In the app, **Find highlights for this trip** in the Trip Viewer runs it for
one trip. The thresholds are first guesses from one day of footage; see
`bdc highlights -h` to tune them.

## Event Search

![Event Search: matching moments with a film strip around each hit](docs/screenshots/search.png)

Find moments by describing them: "a cyclist at night", "stopped at a red
light", "police car".

1. **Set up once:** **Install event search** on the page, or `bdc search-setup`.
   It installs PyTorch (the CUDA build on NVIDIA cards) and transformers. The
   models download on first use (search model ~1.5 GB, vision model ~4.5 GB).
2. **Index once:** **Index card** (`bdc index <card>`) samples about one frame a
   second from every drive clip, using only keyframes so it is much faster than
   decoding everything, and stores an embedding, a small thumbnail, the GPS
   speed and hard brakes per frame (about 25 MB per hour of footage) in
   `~/dashcam/search-index`. Already-indexed clips are skipped.
3. **Search:** type a description. Each hit shows the time, speed, nearby speech
   and a film strip around it. Narrow it down with the *not like…* box (e.g.
   "parked car"), maximum speed (2 km/h ≈ stopped), near a hard brake, locked
   only, or one combined video. **Boost if said** ranks a moment higher when a
   word of your description was also said nearby.
4. **Re-check:** single frames are good at *what* is in view (a red truck,
   rain, a tunnel) and weak at actions over time (someone cutting you off).
   **Re-check top N with vision model** shows six frames around each of the top
   hits to a local vision model (Qwen3-VL 2B by default) and re-ranks them by
   its yes/no answer, keeping its one-line reason.
5. **Add to Timeline** marks hits in the Trip Viewer and on the Map.

```sh
bdc search-setup
bdc index /Volumes/Untitled
bdc search "a cyclist at night"
bdc search "stopped at a red light" --max-speed 2
bdc search "car cutting in front of me" --recheck 15
bdc search "police car" --combined ~/Videos/dashcam/trip_2026-12-04_1654_F.mp4
```

Hits on card clips are mapped into combined trip videos through their `.json`
sidecar, so nothing needs re-indexing. Scores and prompt wording are first
guesses; tune them on real footage.

## Importing footage

The card loops: once it is full, the oldest clips are overwritten. Importing
copies new clips and photos into a **library** folder on your computer or an
external drive, so you keep them.

```sh
bdc cards                                    # which mounted drive is the dashcam card?
bdc import auto -l D:\Dashcam                # copy everything new ('auto' = the mounted card)
bdc import auto -l D:\Dashcam --then all     # ...then combine, transcribe and find highlights
bdc import-check auto -l D:\Dashcam          # is everything safely copied? (safe to format?)
bdc import-watch -l D:\Dashcam --then all    # import every time the card is inserted
```

* Every copy is read back and hash-checked. Files already in the library are
  skipped. The card is never changed, and nothing is ever deleted.
* A file with the same name but different content goes to `Conflicts/`
  instead of overwriting anything.
* It stops before the library drive gets below 5 GB free (`--reserve-gb`).
* The library mirrors the card (`DCIM/…`) plus `Combined/`, `Transcripts/` and
  `Highlights/`, and a database of every clip's GPS and results that the Map
  reads. Every command and the app's card box also accept the library folder,
  so you can browse everything you have imported.
* `bdc library-index` reads GPS and durations of library clips that are not
  indexed yet.

Set the library once with `-l`, or the `BDC_LIBRARY` environment variable.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| "ffmpeg missing" in the status bar | Re-run the installer, or install FFmpeg and make sure it is on your PATH. |
| The card shows no clips | The path must be the card's root, the folder that contains `DCIM`. Press **Rescan** after re-inserting it. |
| No video in the Trip Viewer | Playback needs Qt Multimedia: re-run the installer or `pip install -e '.[gui]'`. |
| Transcription is slow | Use a smaller model (`base`, `small`), or with an NVIDIA card the GPU option and `--compute-type float16`. |
| Event Search says it is not installed | **Install event search** on the page, or `bdc search-setup`. |
| No street map behind the routes | The tiles need internet. Untick **Map tiles** to work offline. |
| A job failed | Select it in the Jobs panel to read its log. The first line is the command; run it in a terminal for the same error. |
| macOS won't open `install.command` | Right-click it → Open the first time (it is not signed). |

## For developers

```
betterdashcams/
  clips.py        shared card scanner (Clip, scan_card)
  library.py      footage library: imported clips, GPS and results in SQLite
  ffmpeg.py       ffprobe/ffmpeg helpers
  cli.py          `bdc` entry point; each feature registers its subcommands
  combine/        trips + lossless join (`bdc trips`, `bdc combine`)
  transcribe/     offline speech-to-text (`bdc transcribe`, `bdc transcribe-search`)
  highlights/     hard braking, loud moments, keywords -> short clips (`bdc highlights`)
  importer/       verified card import (`bdc import`, `import-check`, `import-watch`, `cards`)
  search/         natural-language event search (`bdc index`, `bdc search`, `bdc search-setup`)
  mapview/        trip routes, pins, places and filters for the Map page
  viewer/         timeline model for the Trip Viewer
  gui/            desktop app (`bdc gui`)
    app.py        window: card bar, page list, jobs panel, F1 help
    jobs.py       runs `bdc` subcommands in the background
    help_topics.py  text of the in-app Help page, one topic per page
    pages/        one module per feature, listed in pages/__init__.py
docs/screenshots/ README images, made by tools/screenshots.py
```

### Adding a feature to the app

1. Give it a `bdc` subcommand. Print lines starting with `[i/n]` and the app
   shows a progress bar and ETA for free.
2. Add `betterdashcams/gui/pages/<feature>.py` with a `Page` subclass (see
   `pages/base.py`; `pages/combine.py` is a full example). Read the card from
   `self.ctx.scan`, start work with `self.ctx.jobs.submit(title, [args...])`.
3. Add the class to `PAGES` in `pages/__init__.py`.
4. Add a `Topic(..., page="<your page title>")` to `gui/help_topics.py` (a
   test fails until you do) and a section to this README.

### Screenshots

`python tools/screenshots.py` renders the app offscreen on a generated demo
card and writes `docs/screenshots/*.png`. On a headless Linux box it needs
`libegl1 libgl1 libxkbcommon0 libfontconfig1`.

### Tests

```sh
pip install -e '.[dev,gui]' && pytest
```

GUI tests run offscreen (`QT_QPA_PLATFORM=offscreen`) and are skipped when
PySide6 is not installed.
