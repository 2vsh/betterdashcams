"""Text of the in-app Help page, one topic per feature.

Kept as Python strings (not data files) so the packaged app needs nothing
extra. ``page`` ties a topic to a sidebar page by its ``title``: pressing F1 or
a page's "?" button opens that topic. ``tests/test_help.py`` fails when a page
has no topic, so a new feature page needs a few lines here too.

The full guide with screenshots is README.md (``GUIDE_URL``).
"""

from __future__ import annotations

from dataclasses import dataclass

GUIDE_URL = "https://github.com/2vsh/betterdashcams#readme"


@dataclass(frozen=True)
class Topic:
    title: str
    markdown: str
    page: str = ""  # sidebar page title this topic explains ("" = general)


TOPICS: list[Topic] = [
    Topic("Getting started", """
# Getting started

1. **Pick the card.** Type or browse to the SD card root at the top of the
   window (`E:\\` on Windows, `/Volumes/Untitled` on a Mac). The app scans it
   and every page fills in. The card is only ever read.
2. **Look around.** *Card* shows everything on it, *Trips & Combine* groups
   clips into drives, *Trip Viewer* plays a whole drive with events on the
   timeline, *Map* shows where you went.
3. **Run the slow things once.** *Transcribe*, *Find highlights* and
   *Index card* (Event Search) run in the **Jobs** panel at the bottom and save
   their results, so the next time is instant.
4. **Keep your footage.** The card loops and overwrites old clips. The
   *Import* page copies it into a library on your computer, automatically
   when the card is plugged in.

**Sidebar:** under each page's name is what it has right now: clips on the
card, trips left to combine, clips transcribed or indexed, a new update.

**Anything you double-click** (a clip, trip, transcript line, search result,
route or brake) plays in the Trip Viewer at that moment. Right-click a row
for the system player, its folder, or to copy rows.

**Keys:** `Ctrl+1` … `Ctrl+9` switch pages, `F1` opens help for the page
you are on, `Ctrl+J` hides or shows the Jobs panel. Hover over a button,
table or page name to see what it does. The window remembers its size and
where you dragged the dividers.

The full guide, with screenshots and every command, is on
[GitHub](https://github.com/2vsh/betterdashcams#readme).
"""),
    Topic("Card", """
# Card

Everything the app found on the card: totals, a breakdown per day, and a
table of every clip and photo.

* **Filter** the clip table by typing in the box above it.
* **Double-click** a clip to play it in the **Trip Viewer**, inside its trip.
  Right-click it to play the file in your system's video player or show its
  folder.
* **Copy** rows with `Ctrl+C` (pastes into a spreadsheet).

Where the files come from: `DCIM/Movie` (normal loop recording),
`DCIM/Movie/RO` (clips the camera *locked* after a bump or a press of the lock
button) and `DCIM/Movie/Parking` (parking mode). Names like
`2026_1204_165445_034264F.MP4` hold the start time and the camera
(`F` front, `R` rear, `I` interior).

Other cameras work too: BlackVue (`BlackVue/Record`), Tesla (`TeslaCam`),
Garmin, Nextbase, 70mai, Thinkware, Insta360, GoPro, and any camera that puts
the date and time in its file names. Locked/event and parking clips are read
from each brand's folders and names. A card with names the app doesn't know
still works: clips are timed by their file dates (no GPS unless ExifTool is
installed). Tesla uses more cameras: `LR`/`RR` left/right repeater, `LP`/`RP`
pillars.

360 clips (Insta360 `.insv`) are played as a flat view: pick **front**,
**rear**, **left** or **right** in the Trip Viewer's **360 view** box (each
view is prepared once per clip, then cached). Export has the same choice, and
Event Search looks in all four directions.

The card is found on its own when you plug it in (any supported camera,
the same detection the Import page uses). If the page is empty, press
**Detect** at the top, or pick the card's root with **Browse…** (the folder
that contains `DCIM`, `BlackVue` or `TeslaCam`) and press **Rescan**.
""", page="Card"),
    Topic("Trips & Combine", """
# Trips & Combine

The camera records 1-minute clips. Clips with less than the **gap**
(default 120 s) between them belong to the same trip.

The table lists each trip with its length, size, locked clips, recording gaps
and whether it is already combined.

* **Double-click** a trip to play it in the Trip Viewer, or a clip in the
  lower table to start there. Right-click a combined trip to open its video.
* **Combine selected / Combine all listed** joins each trip into one video
  per camera, e.g. `trip_2026-12-04_125413_F.mp4`. Joining copies the video
  stream, so it is fast and loses no quality.
* **Dry run** shows what would be written without writing anything.
* **Overwrite existing outputs** redoes trips that already have a file.

Each video gets a `.json` sidecar that lists its source clips and where each
starts, which the Trip Viewer and Event Search use. The camera's GPS stays in
the source clips; it is not copied into the joined file.

Command line: `bdc trips <card>` and `bdc combine <card> -o <folder>`.
""", page="Trips & Combine"),
    Topic("Transcribe", """
# Transcribe

Turns what was said in the car into text with timestamps, offline, with
Whisper. Clips that already have a transcript are skipped.

* **Model**: `small` is a good default. `large-v3` is the most accurate and
  quick on an NVIDIA GPU (use compute type `float16`). Macs run on the CPU.
* **Include parking / Locked only** choose which clips to do.
* **Redo done clips** transcribes again (e.g. with a better model).
* **Keep low-confidence** keeps lines Whisper may have imagined over road noise.

The lower half searches everything that was said. Tick **Regex** for patterns;
double-click a line to play that moment in the Trip Viewer (right-click for
the system player). Transcripts also feed keyword
highlights, speech lines in the Trip Viewer, and the "Boost if said" option
in Event Search.

Output per clip: `<clip>.json` and `<clip>.srt`, plus `transcript.txt` for
the whole card. Command line: `bdc transcribe <card> -o transcripts`.
""", page="Transcribe"),
    Topic("Trip Viewer", """
# Trip Viewer

Plays a whole trip as one video you can scrub, either straight from the card's
1-minute clips (no combining needed) or from a combined `trip_….mp4`.

**The timeline** under the video shows a speed curve and one lane per kind of
event: highlight moments, hard brakes (found from GPS automatically), loud
spikes, keywords and spoken lines (from transcripts), locked clips, recording
gaps, and markers other pages added (Event Search hits). Tick lanes on or off.

**Keys**

| Key | Does |
| --- | --- |
| `Space` or `K` | play / pause |
| `←` `→` | back / forward 5 s (`Shift` for 1 s) |
| `J` `L` | back / forward 10 s |
| `[` `]` | previous / next event |
| `+` `-` `F` | zoom in / out / whole trip |
| wheel, `Shift`+wheel | zoom, pan |

The side panel shows clock time, clip, speed, GPS position (with map links),
heading, distance, a small route map and every event; double-click an event to
jump there.

* **Find highlights for this trip** runs highlight detection on just this
  trip, which adds loud spikes (they need audio analysis).
* **Incident report** makes a PDF, video and stills of the moment on screen
  for insurance (see *Incident report*).
* **Find moments** searches this trip by description (needs Event Search
  set up and the trip indexed).
* **Open combined video…** opens a `trip_….mp4`; its `.json` sidecar maps it
  back to the clips and their GPS.
""", page="Trip Viewer"),
    Topic("Event Search", """
# Event Search

Find moments by describing them: *a cyclist at night*, *stopped at a red
light*, *police car*.

**Set up once.** Press **Install event search** (PyTorch and a few GB of
models, downloaded on first use). With an NVIDIA card the CUDA build is used.

**Index once.** **Index card** samples about one frame a second from every
drive clip and stores a small embedding and thumbnail per frame (about 25 MB
per hour of footage). Already-indexed clips are skipped, so run it again after
each import. **Index combined videos…** does the same for `trip_….mp4` files.
While it runs, the page shows the model download (first run only), clips
done / total, the clip being worked on, failures and the time left; **Stop
indexing** ends it. Stopping or quitting is safe: finished clips are kept and
the next **Index card** carries on with the rest. Search stays off until at
least one clip is indexed.

**Search.** Type a description and press **Search**. Each hit shows the time,
speed, nearby speech and a film strip. Narrow results with:

* The **not like…** box pushes down frames that look like something else (e.g. *parked car*).
* **Max speed** (2 km/h means stopped), **Near hard brake**, **Locked only**.
* **Boost if said** ranks moments higher when a word was also said nearby.
* **Scope**: *All clips*, *Parking only* (clips recorded in parking mode, and
  combined parking trips) or *Driving only*. Parking clips are only in the index
  if **Parking too** was ticked when you pressed **Index card**.
* **Combined video…** limits the search to one trip video.

**Double-click** a result (or press **Play in Trip Viewer**) to watch it in
its trip, a few seconds before the moment, with the trip's timeline. When the
clip is no longer on the card, its combined trip video opens instead.
**Open file in system player** plays the file itself.

**Re-check top N with vision model** shows the frames around each of the top
hits to a local vision model, which answers yes or no. Use it for actions
over time (*a car cutting in front of me*), which single frames miss.

**Add to Timeline** puts hits on the Trip Viewer's timeline and the Map.
""", page="Event Search"),
    Topic("Map", """
# Map

Every trip's GPS route on one map: all imported trips from the library plus
whatever is on the card.

* **Filter** by date (or the last 7/30/90 days), drive or parking, only trips
  with pins, a named place (*trips that pass near Home*), or an area you draw
  with `Shift`+drag (**Clear area** removes it).
* **Pins** mark highlight moments (◆), hard brakes, locked clips (■) and
  Event Search hits. Tick the kinds you want.
* **Colour** routes by trip or by speed.
* **Hover** for details. **Double-click** a route, a pin, or a row in the
  Trips / Pins tables to open the Trip Viewer at that moment.

**Places:** right-click the map → *Add a place here* to name it (Home,
Work). The *Frequent stops* table lists where trips most often start and end.

**GPS glitches** (a corrupt second that claims a fix at 0° longitude, a
position out of range, or a jump no car could drive) are dropped before
anything is drawn or measured; the trip details say how many.

The street map comes from OpenStreetMap; only what is on screen is downloaded
and it is cached for 30 days. Untick **Map tiles** to stay fully offline.
""", page="Map"),
    Topic("Stats", """
# Stats

Totals of your driving from the footage library: distance, driving and moving
time, average and top speed, hard brakes and locked clips.

* **Group by** day, week, month or trip, and pick the date range.
* The **bar chart** shows any of those per period; click a bar to list its
  trips. Below it: minutes at each speed and moving time by hour of day.
* The tables list periods, every trip and every hard brake. **Double-click** a
  hard brake to watch it in the Trip Viewer.
* Switch **km / miles** and the **hard-brake threshold** (default 0.45 g).

Only imported footage counts (see *Import*), only drive clips, and one camera
per trip. GPS glitches are filtered out and short gaps (tunnels) are bridged.

Command line: `bdc stats --by week`, `--csv`, `--json`.
""", page="Stats"),
    Topic("Updates", """
# Updates

Keeps the app in step with the **main** branch on GitHub. It checks when it
starts and every 6 hours.

* **This version / Latest on main:** the commit you run and the newest one.
  The table lists every new commit; double-click one to open it on GitHub.
* **When there's an update:** *Install updates automatically* (never while a
  job runs), *Tell me, I'll click Update*, or *Don't check*.
* **Update now** runs `bdc update` in the Jobs panel. The new version starts
  the next time you open the app; **Restart now** does that for you.

How it updates depends on how you installed it:

* **git clone:** `git pull` (fast-forward only). It holds back if you edited
  files, made your own commits or are on another branch, and says which.
* **Downloaded ZIP:** downloads the newest code and copies it over the folder.
* **Ready-made app:** downloads the newest nightly build (made from main
  each night it changed) and swaps it in when you close the app. The
  *In build* column shows which commits are in it yet.

When `pyproject.toml` changed, the Python packages are reinstalled too.
Command line: `bdc update`, `bdc update --check`.
""", page="Updates"),
    Topic("Export", """
# Export

Make a **highlight reel** or export **one stretch of footage**, with speed,
date/time, a mini-map and a label burned into the video.

* **Highlight reel** tab: pick the folder holding `highlights.json` (from
  *Find highlights* / `bdc highlights`), select moments (or use *top N*) and
  press **Export reel of selected**. Each moment gets the seconds before and
  after you set (at most *max*), a label such as "Hard braking: 0.45 g", and a
  short fade.
* **Single clip** tab: pick the start and length (or **Use selected moment**).
  The table shows which clips it joins and the stats show GPS coverage and
  top speed before you start.
* **Preview frame** renders one frame with the overlay, in a few seconds.
* **Overlay** row: turn parts on or off, mph or km/h, output height (never
  upscaled; *source* keeps 4K), encoder (*h264_nvenc* on NVIDIA,
  *h264_videotoolbox* on a Mac are much faster) and quality (CRF, lower is
  better). **Stream copy** skips encoding: instant, but no overlay and cuts land
  on keyframes.

Exports go to the output folder (default `Exports` in the library) with a
`.json` file listing every segment and its source clips; the list on the right
shows them, double-click to play.

Command line: `bdc export reel <card or library> --top 8`,
`bdc export clip <card> --at 2026-12-04T16:54:50 --before 10 --after 20`.
""", page="Export"),
    Topic("Incident report", """
# Incident report

For insurance or the police. In the **Trip Viewer**, move to the moment and
press **Incident report**. A folder `Reports/Incident_<date>_<time>/` is made
in the library (else `~/dashcam/reports`) with:

* **a PDF**: time, GPS position, speed and heading, hard braking, a route map,
  a speed graph, six stills from 10 s before to 5 s after, what was said, and
  the original clips' names and SHA-256 hashes;
* **the video** from 30 s before to 30 s after, cut without re-encoding;
* full-size stills, the map, `gps.csv` and `SHA256SUMS.txt` so anyone can check
  nothing was altered.

Command line: `bdc report <clip> --at <seconds>` or
`bdc report --time 2026-12-04T12:55:30 --title "Rear-ended on Main St"`.
"""),
    Topic("Highlights", """
# Highlights

Finds moments worth a look and cuts a 20 second clip around each one
(10 s before, 10 s after, lossless). Signals and their scores:

| Signal | From | Score |
| --- | --- | --- |
| Hard braking (0.45 g over 2 s) | GPS speed in each clip | 3 |
| Keyword (e.g. *watch out*) | transcripts | 2 |
| Locked clip | the camera's `RO` folder | 2 |
| Loud spike (honk, shout, bang) | audio | 1 to 2.5 |

Scores add up when several happen together. In the app, use
**Find highlights for this trip** in the Trip Viewer; for a whole card run
`bdc highlights <card> -o highlights` (`--top 20` for the best 20,
`--no-cut` to only list them). Results are in `highlights.json`, which the
Trip Viewer and Map read.
"""),
    Topic("Import", """
# Import

The card loops: once it is full, the oldest clips are overwritten. **Import**
copies new clips and photos into a **library** folder on your computer or an
external drive, so you keep them.

1. Pick the **Library** folder once (a big drive; never the card).
2. Tick **Watch for the card** and **Import automatically when it's plugged
   in**. The card is recognised by its dashcam files (`DCIM/Movie`,
   `BlackVue/Record`, `TeslaCam` and other brands) on macOS, Windows and Linux. Or press **Import now**.
3. **Then** runs the next steps on the new clips: **Combine trips**,
   **Transcribe** (with the model you pick) and **Find highlights**.

* Every copy is read back and hash-checked before it counts. Files already in
  the library are skipped; a different file with the same name goes to
  `Conflicts/` instead of overwriting anything.
* **Plugging the same card in again** imports only what's new since last
  time. A clip the camera locked meanwhile (moved to `RO`) is moved inside the
  library too, not copied again. Combine re-joins only trips that got new
  clips, highlights are found for the new days (earlier ones are kept), and
  the Map and Stats pick up the new clips by themselves.
* Copying stops before the library drive has less than **Keep free** left.
* **Check: safe to wipe?** re-reads the whole card and says *safe to wipe*
  only when every file is in the library byte for byte. Then format the card
  in the camera's menu. Nothing is ever deleted from the card.
* **Browse library** shows everything you have imported on the other pages
  (Card, Trips, Trip Viewer, Map); **Browse card** goes back to the card.
* **History** lists every import; double-click one for details.

Command line: `bdc import auto -l <library> --then all`,
`bdc import-check auto -l <library>`, `bdc import-watch -l <library>`.
""", page="Import"),
    Topic("Jobs panel", """
# Jobs panel

Long work (combining, transcribing, highlights, indexing) runs in the panel at
the bottom as a separate `bdc …` process, so the window never freezes.

* Jobs queue up and run one after another. Select one and press **Cancel job** any time;
  **Clear finished** tidies the list.
* Each job shows progress, elapsed time and an ETA, and its full log,
  starting with the exact command so you can rerun it in a terminal.
* Closing the window while jobs run asks before cancelling them.
* When a job ends, the status bar says so: `✓ … done in 0:39`, or `✗ … failed`
  with its last output line. A failed job is selected so its log is on screen.
  The state column is green for done, red for failed.
* `Ctrl+J`, or **Jobs** at the bottom right of the window, hides and shows the
  panel. While it is hidden that button shows the running job and its progress.

The window title shows the running job and its progress.

**Reads inside the app** show here too once they take more than a moment:
scanning the card, reading GPS for the Map, library stats, checking a card
before import, loading a search. They keep going while you use other pages,
and **Cancel job** stops them. Only one of each runs at a time: changing what
you asked for (another card, a new hard-brake threshold) replaces the running
one. On the Map, trips appear as their GPS is read; the ones matching the
dates and Drive/Parking boxes on screen are read first, and changing those
mid-read changes what's read next without starting over. GPS already read is
saved every 50 clips, so cancelling or quitting keeps it. **Cancel job** ends a
read at once, even one stuck on a failing card.
"""),
    Topic("Troubleshooting", """
# Troubleshooting

**"ffmpeg missing" in the status bar.** Run the installer again
(`install.bat`, `install.command` or `install.sh`); it installs FFmpeg.

**The card shows no clips.** Press **Detect** at the top. If the card still
isn't found, pick its root with **Browse…** (the folder that contains `DCIM`,
`BlackVue` or `TeslaCam`) and press **Rescan**.

**No video in the Trip Viewer.** Playback needs Qt Multimedia; re-run the
installer or `pip install -e '.[gui]'`.

**Transcription is slow.** Use a smaller model (`base`, `small`) or, with an
NVIDIA card, the installer's GPU option and compute type `float16`.

**Event Search or transcription says it is not installed.** Press the
**Install** button on that page (or `bdc extras install search` /
`bdc extras install transcribe` in the downloaded app, `bdc search-setup`
from source). If it fails, `bdc extras reset` and try again.

**macOS won't open the downloaded app.** System Settings → Privacy &
Security → **Open Anyway** (it is not notarized). The first search downloads the model (~1.5 GB).

**No map behind the routes.** The tiles need internet; untick *Map tiles* to
work offline. Routes still show on a grid.

**A job failed.** Select it in the Jobs panel to read its log. The first line
is the command; run it in a terminal to see the same error.
"""),
]


def topic_for_page(page_title: str) -> Topic | None:
    for t in TOPICS:
        if t.page == page_title:
            return t
    return None
