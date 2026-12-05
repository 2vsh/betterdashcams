"""Export: highlight reels and single clips, optionally with burned-in speed,
time and mini-map overlays.

* ``telemetry``: per-second speed / position for the stretch being exported.
* ``overlay``: writes the overlay as an ASS subtitle file (text + vector
  mini-map), which FFmpeg's libass ``ass`` filter burns into the video. No
  image library and no map tiles needed, so it works offline.
* ``render``: builds and runs the FFmpeg commands (one encode per segment,
  then a lossless concat into the reel).
* ``command``: ``bdc export clip`` / ``bdc export reel``.
"""
