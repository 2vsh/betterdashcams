import json
import shutil
import subprocess
from argparse import Namespace
from datetime import datetime
from types import SimpleNamespace as NS

import numpy as np
import pytest

from betterdashcams.transcribe import store
from betterdashcams.transcribe.audio import load_audio
from betterdashcams.transcribe.cli import select_clips
from betterdashcams.transcribe.engine import Settings, transcribe_audio


class FakeModel:
    def __init__(self, segs):
        self.segs = segs

    def transcribe(self, audio, **kw):
        return iter(self.segs), NS(language="en", duration=60.0)


def seg(start, end, text, logprob=-0.2, nsp=0.1):
    words = [NS(start=start, end=end, word=" " + text, probability=0.9)]
    return NS(start=start, end=end, text=" " + text, avg_logprob=logprob, no_speech_prob=nsp, words=words)


def test_filters_hallucinations_but_keeps_speech():
    model = FakeModel([
        seg(1.0, 2.5, "Watch out!"),
        seg(30, 31, "Thank you.", logprob=-0.9),
        seg(40, 41, "mumble", logprob=-1.5, nsp=0.9),
    ])
    speech = np.full(16000, 0.1, np.float32)
    out = transcribe_audio(model, speech, Settings())
    assert [s["text"] for s in out["segments"]] == ["Watch out!"]
    assert out["segments"][0]["words"][0]["word"] == " Watch out!"
    keep = transcribe_audio(model, speech, Settings(keep_noise=True))
    assert len(keep["segments"]) == 3


def test_sidecars_index_and_search(tmp_path):
    for stem, segs in [
        ("2026_1204_165545_034265F", [{"start": 7.0, "end": 9.0, "text": "Holy cow, did you see that?"}]),
        ("2026_1204_165445_034264F", [{"start": 59.5, "end": 60.0, "text": "Turn left here."}]),
        ("2026_1204_165645_034266F", []),
    ]:
        store.write_sidecars(tmp_path, {"clip": stem, "source": f"/x/{stem}.MP4",
                                        "clip_start": store.start_from_stem(stem).isoformat(), "segments": segs})
    assert (tmp_path / "2026_1204_165545_034265F.srt").read_text().startswith("1\n00:00:07,000 --> 00:00:09,000")
    assert store.rebuild_index(tmp_path) == 2
    rows = [json.loads(l) for l in (tmp_path / "index.jsonl").read_text().splitlines()]
    assert [r["time"] for r in rows] == ["2026-12-04T16:55:44", "2026-12-04T16:55:52"]  # wall-clock order
    assert "16:55:52  2026_1204_165545_034265F @0:07  Holy cow" in (tmp_path / "transcript.txt").read_text()
    assert [h["clip"] for h in store.search(tmp_path, "HOLY")] == ["2026_1204_165545_034265F"]
    assert store.search(tmp_path, "hol") == []  # whole words only
    assert len(store.search(tmp_path, r"turn (left|right)", regex=True)) == 1


def test_select_clips():
    mk = lambda name, kind="drive", locked=False: NS(path=f"/c/{name}.MP4", kind=kind, locked=locked,
                                                     start=store.start_from_stem(name))
    clips = [mk("2026_1203_100000_1F"), mk("2026_1204_100000_2F", locked=True),
             mk("2026_1204_120000_3PF", kind="parking")]
    a = Namespace(parking=False, locked_only=False, since=None, until=None, limit=None)
    assert len(select_clips(clips, a)) == 2
    a.parking = True
    assert len(select_clips(clips, a)) == 3
    a.since = "2026-12-04"
    assert len(select_clips(clips, a)) == 2
    a.locked_only = True
    assert [c.path for c in select_clips(clips, a)] == ["/c/2026_1204_100000_2F.MP4"]


def test_until_a_date_includes_that_day():
    mk = lambda name: NS(path=f"/c/{name}.MP4", kind="drive", locked=False,
                         start=store.start_from_stem(name))
    clips = [mk("2026_1203_235900_1F"), mk("2026_1204_100000_2F"), mk("2026_1205_000000_3F")]
    a = Namespace(parking=False, locked_only=False, since=None, until="2026-12-04", limit=None)
    assert [c.path for c in select_clips(clips, a)] == ["/c/2026_1203_235900_1F.MP4",
                                                         "/c/2026_1204_100000_2F.MP4"]
    a.until = "2026-12-04T10:00"  # an explicit time is still exclusive
    assert [c.path for c in select_clips(clips, a)] == ["/c/2026_1203_235900_1F.MP4"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_load_audio_from_mp4(tmp_path):
    clip = tmp_path / "clip.MP4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=2:r=16000",
                    "-f", "lavfi", "-i", "color=s=64x64:d=2", "-c:a", "aac", "-shortest", str(clip)], check=True)
    audio = load_audio(clip)
    assert audio.dtype == np.float32 and 1.8 * 16000 < len(audio) < 2.2 * 16000
    assert 0.1 < np.abs(audio).max() <= 1.0


def test_silent_clip_skips_whisper():
    class Boom:
        def transcribe(self, *a, **k):
            raise AssertionError("whisper should not run on silence")
    out = transcribe_audio(Boom(), np.full(16000, 0.0004, np.float32), Settings())
    assert out["silent"] and out["segments"] == []
