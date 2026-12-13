# betterdashcams

One program for everything you do with dashcam footage: join the camera's
1-minute clips into one video per drive, play a whole trip with every event
marked on the timeline, see all your drives on a map, transcribe what was said,
find the moments worth keeping, and search your footage by describing what
happened ("a cyclist at night").

Everything runs on your own computer. The SD card is only ever read.

![The Trip Viewer: a whole trip with speed, hard brakes, speech and highlights on the timeline](docs/screenshots/trip-viewer.png)

**Contents:**
[Install with an AI agent](#install-with-an-ai-agent) ·
[Download the app](#download-the-app) ·
[Install from source](#install-from-source) ·
[Quickstart](#quickstart) ·
[The desktop app](#the-desktop-app) ·
[Card](#card) ·
[Trips and combine](#trips-and-combine) ·
[Trip Viewer](#trip-viewer) ·
[Map](#map) ·
[Transcribe](#transcribe) ·
[Highlights](#highlights) ·
[Event Search](#event-search) ·
[Export reels and clips](#export-reels-and-clips) ·
[Incident report](#incident-report) ·
[Driving stats](#driving-stats) ·
[Importing footage](#importing-footage) ·
[Troubleshooting](#troubleshooting) ·
[For developers](#for-developers) ·
[License](#license)

## Install with an AI agent

Give this prompt to your agent to easily install. It works with any coding
agent that can run commands on your computer (Claude Code, Codex, Cursor and
others) on Windows, macOS or Linux:

```text
Install betterdashcams (https://github.com/2vsh/betterdashcams), a dashcam
footage app, on this computer from source.

1. Ask me two things before starting: where to put it (default: a
   "betterdashcams" folder in my home folder), and whether I want Event Search
   (natural-language search of footage; downloads PyTorch, 1-4 GB, plus about
   6 GB of models on first use). Transcription and the desktop app are always
   installed.
2. Clone the repo there with git (if git is missing, download and unzip
   https://github.com/2vsh/betterdashcams/archive/refs/heads/main.zip instead).
   Keep the folder: the installed app runs from it.
3. Run the repo's installer from inside that folder, unattended. Set
   BDC_INSTALL_SEARCH=1 if I want Event Search, otherwise BDC_INSTALL_SEARCH=0.
   - Windows: run install.bat --yes through cmd.exe
     (PowerShell: $env:BDC_INSTALL_SEARCH="0"; cmd /c install.bat --yes).
   - macOS / Linux: BDC_INSTALL_SEARCH=0 bash install.sh --yes
   It installs Python 3.10+ and FFmpeg if missing (winget, Homebrew, or
   apt/dnf/pacman/zypper), makes a .venv, installs everything with GPU
   support when an NVIDIA card is found, puts bdc on my PATH and adds a
   "Betterdashcams" launcher. It can take 5-15 minutes; give it a long
   timeout. If it needs sudo or an admin prompt you can't answer, tell me
   the exact command to run myself. Don't install anything by hand instead.
4. Check it worked: run .venv/bin/bdc --version (Windows:
   .venv\Scripts\bdc.exe --version) and bdc --help. bdc is only on PATH in
   new terminals.
5. Tell me what was installed, and that I open the app from the
   "Betterdashcams" launcher or with `bdc gui` in a new terminal. To try it
   without a dashcam card: bdc demo-card ~/demo-card.
If the install fails, show me the error from the installer's output.
(On Windows or macOS, if I'd rather not have Python and a source folder, the
alternative is a ready-made .exe / .app from
https://github.com/2vsh/betterdashcams/releases; mention it in step 1.)
```

Prefer to do it yourself? [Download the app](#download-the-app) or
[install from source](#install-from-source).

## Download the app

No Python needed. Ready-made builds are on the
[Releases page](https://github.com/2vsh/betterdashcams/releases): `nightly` is
rebuilt from `main` each night it changes, and `v*` tags are stable releases.
FFmpeg is included.

| System | File | First open |
| --- | --- | --- |
| **macOS** (Apple Silicon) | `Betterdashcams-<version>-macOS-arm64.zip` | Unzip, drag `Betterdashcams.app` to Applications. It is not notarized, so macOS blocks the first open: System Settings → Privacy & Security → **Open Anyway** (or `xattr -dr com.apple.quarantine /Applications/Betterdashcams.app`). |
| **Windows** (x64) | `Betterdashcams-<version>-Windows-x64.zip` | Unzip anywhere and run `Betterdashcams.exe`. On a SmartScreen warning: More info → Run anyway. |

Transcription and Event Search are too big to ship (PyTorch alone is 1-4 GB),
so the app downloads them the first time you need them: the **Install
transcription** / **Install event search** buttons on those pages, or
`bdc extras install transcribe` / `bdc extras install search`. They go into a
per-user folder (`%LOCALAPPDATA%\betterdashcams\extras` on Windows,
`~/Library/Application Support/betterdashcams/extras` on macOS); `bdc extras`
lists what is installed and `bdc extras reset` deletes it all.

The app also contains the command line: `bdc.exe` next to `Betterdashcams.exe`,
or `Betterdashcams.app/Contents/MacOS/bdc` on a Mac.

**No dashcam card handy?** `bdc demo-card ~/demo-card` writes a small made-up
card (real clips with GPS, a hard brake, a locked clip, a horn) to try every
page on.

## Install from source

For Linux, or to run the latest code. Download the repo (**Code → Download ZIP**, or `git clone`) and unzip it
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
   transcription and the desktop app, using [uv](https://docs.astral.sh/uv/)
   for parallel downloads (several times faster than pip; it falls back to pip
   if uv can't be installed or fails),
3. with an NVIDIA GPU (Windows and Linux), also installs the CUDA libraries
   for fast transcription (about 1 GB) and runs a quick GPU test,
4. asks whether to install Event Search (PyTorch, a few GB),
5. puts `bdc` on your PATH and adds a **Betterdashcams** launcher (desktop and
   Start menu on Windows, `~/Applications` on macOS, the applications menu on
   Linux).

Only an up-to-date NVIDIA driver is needed for the GPU, not the CUDA Toolkit.
Macs transcribe on the CPU. The installer is safe to run more than once.
Updates install themselves (see [Updates](#updates)).

**Unattended install** (scripts, AI agents): `install.bat --yes` or
`bash install.sh --yes` asks nothing and doesn't wait for a key press. Set
`BDC_INSTALL_SEARCH=1` or `0` to answer the Event Search question up front
(with `--yes` alone it is installed).

**Manual install:** Python 3.10+, FFmpeg on your PATH, then
`pip install -e '.[transcribe,gui]'` (add `,gpu` for an NVIDIA card).

## Quickstart

1. Put the dashcam's SD card in your computer.
2. Open **Betterdashcams** (the downloaded app, the launcher the installer
   made, or `bdc gui`).
3. Type or browse to the card at the top of the window: `E:\` on Windows,
   `/Volumes/Untitled` on a Mac, `/media/<you>/<card>` on Linux.
4. Open **Trip Viewer**, pick a trip and press Play. Speed, hard brakes and
   locked clips are on the timeline straight away.
5. Keep the footage before the card loops over it: on the **Import** page pick
   a library folder and tick *Import automatically*. From then on, plugging in
   the card copies everything new (see [Importing footage](#importing-footage)).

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

* **The card** goes in the box at the top. Every page reads from it. Plug the
  card in (or connect the camera by USB) and the app finds it on its own, for
  every supported camera: Viofo and other Novatek cams, BlackVue, Tesla,
  Nextbase, 70mai, Thinkware, Garmin, Insta360 and GoPro. **Detect** looks
  again now; **Browse…** picks any folder; **Rescan** re-reads the card.
* **Pages** are listed on the left (`Ctrl+1` … `Ctrl+9` switch between them).
* **Jobs** at the bottom: slow work (combining, transcribing, highlights,
  indexing) runs there as a background `bdc …` process, so the window never
  freezes. Jobs queue up, can be cancelled, and show progress, elapsed time, an
  ETA and their full log, starting with the exact command so you can rerun it
  in a terminal. When a job ends the status bar says so (with the error if it
  failed). `Ctrl+J`, or **Jobs** at the bottom right, hides the panel; that
  button keeps showing the running job's progress and time left.
* Reads that take more than a moment (scanning the card, reading GPS for the
  Map, library stats, checking a card before import, loading a search) show in
  the Jobs panel too, whatever page you're on, and can be cancelled there.
  They keep going when you switch pages. Only one of each runs at a time:
  changing what you asked for (another card, a new hard-brake threshold)
  replaces the running one. GPS that was already read is saved every 50 clips,
  so cancelling or quitting doesn't lose it. Cancel ends a read at once, even
  one stuck on a failing card or a dead network share, and picking a card
  never freezes the window while the card is slow to answer.

![Jobs panel: a finished Combine job and the Map's GPS read still running while Trips & Combine is open](docs/screenshots/jobs.png)
* The window remembers its size, the Jobs panel and where you dragged the
  dividers on each page.
* **Help:** press `F1`, or the **?** next to a page's title, for help on that
  page. The **Help** page has every topic and a search box. Most buttons and
  tables explain themselves when you hover over them.
* The status bar shows whether FFmpeg was found.
* The sidebar shows, under each page's name, what it has right now: clips on
  the card, trips left to combine, clips transcribed or indexed, a new update.
* Double-clicking a clip, trip, transcript line, search result, route or brake
  anywhere plays it in the Trip Viewer at that moment; right-click a row for
  the system player or its folder.

## Card

Everything on the card: totals, a breakdown per day, and a table of every clip
and photo. Type in the filter box to narrow it (`locked`, `12-04 16:`,
`parking`), double-click a clip to play it in the Trip Viewer (right-click for
the system player or its folder), `Ctrl+C` copies selected rows.

How the camera stores footage:

* `DCIM/Movie` holds the loop recording, `DCIM/Movie/RO` the clips the camera
  *locked* (after a bump or the lock button), `DCIM/Movie/Parking` parking
  mode, and `DCIM/Photo` photos. macOS `._*` files are ignored.
* Names look like `2026_1204_165445_034264F.MP4`: the start time, a sequence
  number, `P` for parking, then the camera (`F` front; `R` rear and `I`
  interior on multi-camera models).
* Each clip also holds one GPS fix a second (position, speed, heading), which
  the Trip Viewer, Map, Highlights and Event Search read.

### Other cameras

The layout above is the Viofo / Novatek one. Other brands are recognised by
their folders and file names, and their GPS is read where the format is
known; see [docs/cameras.md](docs/cameras.md) for the full table.

| Camera | Folders / names | GPS |
|---|---|---|
| Viofo, Vantrue, Rexing, Redtiger, other Novatek | `DCIM/Movie`, `2026_1204_165445_034264F.MP4` | built in (`freeGPS`) |
| BlackVue | `BlackVue/Record/20230115_143022_NF.mp4` | `.gps` file or built-in NMEA |
| Tesla | `TeslaCam/RecentClips`, `SavedClips`, `SentryClips` | built in on firmware 2025.44.25+ (HW3+) |
| Nextbase | `240915_143027_001_FH.MP4`, `Protected` | via ExifTool |
| Garmin | `DCIM/105UNSVD/GRMN0001.MP4` (time from the file) | via ExifTool |
| 70mai, Thinkware | `NO20230115-143022-000123F.mp4`, `cont_rec/REC_2023_01_15_14_30_22_F.MP4` | via ExifTool |
| Insta360 | `DCIM/Camera01/VID_20230115_143022_00_001.insv` | built in (trailer) |
| GoPro | `DCIM/100GOPRO/GX010001.MP4` (time from the file) | built in (GPMF) |
| Anything with a date + time in the name | folder names decide locked/parking | `.gpx` / `.nmea` next to the clip, or ExifTool |

360 clips (Insta360) are shown as a flat front, rear, left or right view: pick
it in the Trip Viewer, with `bdc export --view`, and Event Search indexes all
four directions. See [docs/cameras.md](docs/cameras.md#360-footage-insta360).

If nothing on a card has a known name, every video is used anyway, timed by its
file date. Install [ExifTool](https://exiftool.org) to read GPS from many more
cameras (set `BDC_EXIFTOOL` to its path if it isn't on `PATH`, or to `0` to
turn it off).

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
* The camera's per-second GPS is not part of the joined video, so it is saved
  next to it: per clip in the `.json` sidecar (the Trip Viewer still shows
  speed and position after the card has looped over the originals) and as a
  `.gpx` track for maps and other apps.
* `--faststart` puts the MP4 index at the front for web streaming. It is off by
  default because it writes each (multi-GB) file a second time.

```sh
bdc trips /Volumes/Untitled                                # every trip with its ID
bdc combine /Volumes/Untitled -o out --date 2026-12-04     # one day
bdc combine /Volumes/Untitled -o out --trip 2026-12-04_125413 --dry-run   # one trip, by its ID
bdc combine <library> -o out --update     # re-join trips that gained clips since
```

A trip's ID is its start time, so it stays the same when the card loops
(row numbers shift). `bdc combine` refuses to write inside the card.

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
**Incident report** makes a PDF of the moment on screen (see
[Incident report](#incident-report)).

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
everything that was said (double-click a line to play that moment in the Trip
Viewer).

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
| Hard braking | GPS speed drops 0.45 g or more over 2 s (single-second GPS dropouts ignored); labelled hard, or emergency from 0.6 g | 3 |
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
   `~/dashcam/search-index`. Already-indexed clips are skipped, so stopping
   (or quitting the app) mid-index is safe: the next run carries on. The page
   shows the first-run model download, clips done / total, failures and the
   time left while it runs.
3. **Search:** type a description. Each hit shows the time, speed, nearby speech
   and a film strip around it. Narrow it down with the *not like…* box (e.g.
   "parked car"), maximum speed (2 km/h ≈ stopped), near a hard brake, locked
   only, parking or driving clips only (**Scope**; index parking clips with
   **Parking too** / `bdc index --parking`), or one combined video. **Boost if said** ranks a moment higher when a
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
bdc search "person walking by" --parking-only     # needs `bdc index --parking`
bdc search "police car" --combined ~/Videos/dashcam/trip_2026-12-04_1654_F.mp4
```

Hits on card clips are mapped into combined trip videos through their `.json`
sidecar, so nothing needs re-indexing. Scores and prompt wording are first
guesses; tune them on real footage.

## Export reels and clips

![The Export page: highlight moments, overlay options and a preview frame with speed, time and mini-map](docs/screenshots/export.png)

Share a drive: the **Export** page (or `bdc export`) makes a highlight reel or
exports any stretch of footage, with the speed, the camera's date and time, a
mini-map and a label burned into the video.

* **Highlight reel**: pick moments from `highlights.json` (see
  [Highlights](#highlights)) or take the top N. Each gets a few seconds before
  and after (default 6 and 6, at most 25 s), a label like "Hard braking:
  0.45 g, 72 -> 40 km/h", and a short fade. Segments join without a second
  encode.
* **Single clip**: any start and length; it joins clips across file boundaries
  but stops at a gap in recording. The page shows which clips it uses, GPS
  coverage and top speed first.
* **Preview frame** renders one frame with the overlay in a few seconds.
* **Overlay**: speed (mph or km/h) and date/time bottom left, a north-up
  mini-map of the route with a moving dot, scale bar and coordinates bottom
  right, the label top left. Each part can be turned off. No map download is
  needed: the map is drawn from GPS alone.
* **Speed of export**: overlays mean re-encoding. The default is 1080p
  (never upscaled; *source* keeps 4K) with libx264; `h264_nvenc` (NVIDIA),
  `h264_videotoolbox` (Mac) and `h264_qsv` (Intel) are much faster.
  **Stream copy** is instant but has no overlay, and cuts land on keyframes.
* Output goes to `Exports` in the library (else `./exports`), each video with a
  `.json` file listing its segments, source clips and in/out points, GPS
  coverage and top speed. The card is never written to.

```sh
bdc export reel ~/Dashcam                                  # every moment in Highlights/highlights.json
bdc export reel /Volumes/Untitled --highlights highlights/highlights.json --top 8
bdc export reel ~/Dashcam --pick 1,4,5 --pre 4 --post 8 -o reel.mp4
bdc export clip ~/Dashcam --at 2026-12-04T16:54:50 --before 10 --after 20
bdc export clip ~/Dashcam --from 2026-12-04T16:54 --to 2026-12-04T16:58 --overlay speed,map --units kmh
bdc export clip /Volumes/Untitled --at 2026-12-04T16:54:50 --copy -o ~/Desktop   # instant, no overlay
bdc export clip ~/Dashcam --at 2026-12-04T16:54:50 --still preview.png         # one frame, to check the look
```

The overlay is drawn by FFmpeg's libass when it has it, and with Pillow
otherwise (Homebrew's FFmpeg has no libass): `--renderer auto|libass|pillow`.

## Incident report

![The first two pages of an incident report: the facts and a still, then the route and speed around the moment](docs/screenshots/report.png)

For insurance or the police: one click gathers everything about a moment. In
the **Trip Viewer**, move to the moment and press **Incident report**. It
writes a folder `Reports/Incident_<date>_<time>/` (in the library, else
`~/dashcam/reports`) holding:

* **a PDF** with the local and UTC time, GPS position with map links, speed and
  heading, top speed, hard braking worked out from GPS speed, a hero still, a
  route map and a speed-over-time graph, six stills from 10 s before to 5 s
  after, what was said (from transcripts), the original clip names, sizes and
  SHA-256 hashes, and every GPS reading in the window;
* **the video**, 30 s before to 30 s after, cut from the original clips without
  re-encoding (across clip boundaries);
* full-size stills, `map.png`, `gps.csv`, and `SHA256SUMS.txt` covering the
  originals and every file in the folder, so anyone can check nothing was
  altered.

```sh
bdc report 2026_1204_125413_034200F --at 42        # clip ID from the library, seconds into it
bdc report /Volumes/Untitled/DCIM/Movie/RO/2026_1204_125613_034202F.MP4 --at 12
bdc report --time 2026-12-04T12:55:30 --title "Rear-ended on Main St" --zip
```

Options: `--before/--after`, `--stills -5,0,5`, `--paper a4`, `--offline` (no
map download), `--no-clip`.

## Driving stats

![Stats: distance, time and hard brakes per day, with charts](docs/screenshots/stats.png)

The **Stats** page totals your driving from the footage library: distance,
driving and moving time, average and top speed, hard brakes and locked clips,
per day, week, month or trip.

* A bar chart of any of those per period; click a bar to list its trips.
* Minutes spent at each speed, and moving time by hour of day.
* Tables of periods, every trip and every hard brake; double-click a brake to
  watch it in the Trip Viewer.
* km or miles; the hard-brake threshold is adjustable.

It reads the library only, so import first (`bdc library-index` reads GPS for
clips imported without it). Only drive clips count, and one camera per trip,
so front and rear aren't counted twice. GPS glitches are filtered before
measuring (zero fixes, single-fix spikes, jumps over 250 km/h, speed blips,
drift while parked), and gaps of up to 2 minutes (tunnels) are bridged.

```sh
bdc stats                         # per day
bdc stats --by week --mph         # per week, in miles
bdc stats --by trip --since 30d   # every trip in the last 30 days
bdc stats --by month --chart brakes
bdc stats --json                  # or --csv > stats.csv
```

## Importing footage

![Import: cards plugged in, what's new on them, and every past import](docs/screenshots/import.png)

The card loops: once it is full, the oldest clips are overwritten. The
**Import** page copies new clips and photos into a **library** folder on your
computer or an external drive, so you keep them.

1. Pick the **Library** folder once (a big drive; never the card).
2. Tick **Watch for the card** and **Import automatically when it's plugged
   in**. The card is recognised by its camera-named files (`DCIM/Movie`,
   `BlackVue/Record`, `TeslaCam` and the other brands under
   [Other cameras](#other-cameras)), on macOS, Windows and Linux. GPS side
   files (`.gps`, `.nmea`, `.gpx`) are copied with their clips. Or press **Import now**.
3. Under **Then**, choose what happens to the new clips: **Combine trips**,
   **Transcribe** and **Find highlights**.

How it keeps your footage safe:

* **Verified.** Each file is copied to a `.part` file, read back and compared
  (BLAKE2b) with the bytes read from the card before it counts as imported.
* **Deduplicated.** Files already in the library are skipped. A clip the camera
  locked later (moved into `RO`) is moved to `RO` in the library too. A
  different file with the same name is kept under `Conflicts/`, never
  overwritten.
* **Disk space.** Import stops before the library drive drops below *Keep free*
  (default 5 GB). Combined videos take about as much space again as the clips.
* **Never deletes from the card.** **Check: safe to wipe?**
  (`bdc import-check`) re-reads the whole card and says "safe to wipe" only when
  every clip and photo is in the library byte for byte. Then format the card in
  the camera's menu.

The library mirrors the card (`DCIM/…`) plus `Combined/`, `Transcripts/` and
`Highlights/`, and keeps a database of every clip's GPS and results that the
Map reads. **Browse library** shows everything you have imported on the other
pages; every `bdc` command accepts the library folder like a card.

```sh
bdc cards                                     # which mounted volumes look like the dashcam card
bdc import auto -l D:\Dashcam --then all      # copy new footage, then combine + transcribe + highlights
bdc import /Volumes/Untitled -l ~/Dashcam -n  # preview what would be copied
bdc import-check auto -l ~/Dashcam            # is every file on the card in the library?
bdc import-watch -l ~/Dashcam --then all      # leave running: imports each time the card is inserted
bdc library-index -l ~/Dashcam                # read GPS of library clips not indexed yet
```

The library can also be set with the `BDC_LIBRARY` environment variable.

### Using several cores

Per-clip work runs a few clips at a time, with results in the same order as
one at a time:

| Work | At once | Setting (`1` = one at a time) |
|---|---|---|
| Reading GPS for the Map and `bdc library-index` | up to 6 clips | `BDC_GPS_READERS` |
| Highlights (audio decode + detectors) | up to 4 clips | `BDC_HIGHLIGHT_WORKERS` |
| Import | the card is read as one stream while the previous file's copy is checked | `BDC_IMPORT_PIPELINE=0` turns the overlap off |
| Audio-track check | reads the MP4 header, no `ffprobe` per clip | |

The card is never read by more than one import thread, so an SD card sees one
sequential read. Transcription and Event Search are limited by the GPU, not
the number of threads.

## Updates

The app keeps itself in step with the `main` branch on GitHub. It checks at
start and every 6 hours; the **Updates** page shows the version you run, the
newest commit on `main`, and every new commit (date, author, message). An
orange **⬆ Update available** button appears in the status bar when there is
one.

![Updates: the version you run, the newest on main, and every new commit](docs/screenshots/updates.png)

| Installed with | How it updates |
| --- | --- |
| `git clone` + installer | `git fetch` and a fast-forward of `main`. Never while you have local edits, other commits, or another branch checked out: the page says why it held back. |
| **Code → Download ZIP** + installer | Downloads the ZIP of the newest commit and copies it over the folder (your `.venv` and own files stay). The first update can't know which version you had, so it also reinstalls the dependencies. |
| The ready-made app | Downloads the newest `nightly` build (made from `main` each night it changed) and swaps it in when you close the app. Commits not built yet are marked *not yet*. |

For source installs the Python packages are reinstalled (with uv, keeping the
extras you have) whenever `pyproject.toml` changed. The new version starts the
next time you open the app, or click **Restart now**.

**When there's an update:** *Install updates automatically* (default; never
while a job is running), *Tell me, I'll click Update*, or *Don't check*.

```sh
bdc update           # install what's new
bdc update --check   # only list it (exit code 10 = an update is available)
bdc update --json
```

`BDC_NO_UPDATE_CHECK=1` turns the automatic check off. Checks use GitHub's
public API (60 per hour per network without a token; `BDC_GITHUB_TOKEN` raises
that).

## Troubleshooting

| Problem | Fix |
| --- | --- |
| "ffmpeg missing" in the status bar | Re-run the installer, or install FFmpeg and make sure it is on your PATH. |
| The card shows no clips | Press **Detect** at the top. If it isn't found, pick the card's root with **Browse…** (the folder that contains `DCIM`, `BlackVue` or `TeslaCam`) and press **Rescan**. |
| No video in the Trip Viewer | Playback needs Qt Multimedia: re-run the installer or `pip install -e '.[gui]'`. |
| Transcription is slow | Use a smaller model (`base`, `small`), or with an NVIDIA card the GPU option and `--compute-type float16`. |
| Event Search says it is not installed | **Install event search** on the page, or `bdc search-setup`. |
| No street map behind the routes | The tiles need internet. Untick **Map tiles** to work offline. |
| A job failed | Select it in the Jobs panel to read its log. The first line is the command; run it in a terminal for the same error. |
| macOS won't open `install.command` | Right-click it → Open the first time (it is not signed). |
| macOS says the app "can't be opened" | System Settings → Privacy & Security → **Open Anyway** (the app is not notarized). |
| Install transcription / event search fails in the app | Run `bdc extras reset`, then press the Install button again. |
| Updates page: "can't install by itself" | A git checkout with local edits, extra commits or another branch. Commit/stash and switch to `main`, or update by hand with `git pull`. |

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
  export/         reels and clips with burned-in overlays (`bdc export reel|clip`)
  viewer/         timeline model for the Trip Viewer
  report/         incident report PDF (`bdc report`): data, static map, layout
  stats/          driving stats per trip/day/week/month (`bdc stats`, Stats page)
  synthetic.py    generated test cards (`bdc demo-card`)
  gui/            desktop app (`bdc gui`)
    app.py        window: card bar, page list, jobs panel, F1 help
    jobs.py       runs `bdc` subcommands in the background
    help_topics.py  text of the in-app Help page, one topic per page
    pages/        one module per feature, listed in pages/__init__.py
docs/screenshots/ README images, made by tools/screenshots.py
packaging/        PyInstaller build of the Mac .app and Windows .exe
```

### Adding a feature to the app

1. Give it a `bdc` subcommand. Print lines starting with `[i/n]` and the app
   shows a progress bar and ETA for free.
2. Add `betterdashcams/gui/pages/<feature>.py` with a `Page` subclass (see
   `pages/base.py`; `pages/combine.py` is a full example). Read the card from
   `self.ctx.scan`, start work with `self.ctx.jobs.submit(title, [args...])`.
   An in-process read that can take more than a second or two goes through
   `self.ctx.jobs.run_task(title, fn, on_done, key=...)` (`fn(task)` calls
   `task.progress(i, n, msg)`), so it shows in the Jobs panel with Cancel.
3. Add the class to `PAGES` in `pages/__init__.py`.
4. Add a `Topic(..., page="<your page title>")` to `gui/help_topics.py` (a
   test fails until you do) and a section to this README.

### Screenshots

`python tools/screenshots.py` renders the app offscreen on a generated demo
card and writes `docs/screenshots/*.png`. All footage in them is generated.
The Event Search shot uses placeholder embeddings and hand-made results
(PyTorch isn't needed to render it), and the Map has tiles off. On a headless Linux box it needs
`libegl1 libgl1 libxkbcommon0 libfontconfig1`.

### Building the app

`packaging/` holds the PyInstaller build. `python packaging/build.py` downloads
a static FFmpeg (`fetch_ffmpeg.py`), builds the app with both executables
(window + `bdc`), smoke-tests it and zips it into `dist/`. The
[Build app](.github/workflows/build-app.yml) workflow runs this on macOS and
Windows for tags, nightly, and pull requests that touch packaging; run it by
hand from the Actions tab to publish a fresh nightly. Inside the app,
`betterdashcams/runtime.py` puts the bundled FFmpeg on PATH, points GUI jobs at
the bundled `bdc`, and adds the extras folder to `sys.path`.

### Tests

```sh
pip install -e '.[dev,gui]' && pytest
```

Most feature tests run end to end on a generated card
(`tests/test_synthetic_card.py`): real MP4 clips with embedded GPS (one hard
brake), a locked clip, a horn, a muted mic, a parking clip and a photo, made by
`betterdashcams/synthetic.py` in a few seconds. New features should add a test
there. CI runs the suite on Linux, macOS and Windows for every pull request.
GUI tests run offscreen (`QT_QPA_PLATFORM=offscreen`) and are skipped when
PySide6 is not installed.

## License

Betterdashcams itself has no open-source license yet: the code is public to
read, but all rights are reserved, so please ask before reusing it.

The packaged app bundles FFmpeg (GPL), Qt/PySide6 (LGPL) and other
open-source pieces; the optional extras download open model weights. See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for each one's licence.
