"""Camera profiles: how different dashcam brands lay out their cards, name
their files and store GPS.

Everything brand-specific lives here so the rest of the program can work with
``clips.Clip`` and ``highlights.gps.GpsFix`` only.

* ``profiles``  file names and folders per brand (``parse``), card detection.
* ``mp4``       small pure-Python MP4 box / sample-table reader.
* ``gpsread``   GPS readers for formats other than Novatek's ``gps `` atom
                (which stays in ``highlights/gps.py``, the user's camera).
* ``exiftool``  optional fallback: if ExifTool is installed it reads GPS from
                many more cameras than we parse ourselves.

Adding a camera: add a ``Profile`` to ``profiles.PROFILES`` (and a GPS reader
to ``gpsread.READERS`` if it uses a new format), plus a test with a synthetic
file in ``tests/test_cameras.py``.
"""
