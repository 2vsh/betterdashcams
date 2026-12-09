"""Plays a ``viewer.Timeline`` as one seamless video.

Two QMediaPlayers take turns: while one plays a clip, the other has the next
clip loaded and paused on its first frame, so moving to the next 1-minute clip
is a swap of two widgets instead of a fresh file open. A combined trip video is
just a timeline whose segments all point at the same file.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QStackedWidget

from ..viewer.timeline import Timeline


@dataclass
class _Slot:
    player: QMediaPlayer
    audio: QAudioOutput
    widget: QVideoWidget
    media: Path | None = None
    ready: bool = False
    pending: float | None = None  # seconds to seek to once loaded
    waiting: bool = False  # a 360 piece that isn't made yet (media_ready loads it)


class TripPlayer(QObject):
    position = Signal(float)  # trip time, about 25 times a second while playing
    playing_changed = Signal(bool)
    error = Signal(str)
    waiting = Signal(object)  # Path of a 360 piece playback is waiting for (None: not waiting)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.view = QStackedWidget()
        self.view.setMinimumSize(240, 135)  # small: the window must fit a 13" laptop
        self.view.setStyleSheet("background: black;")
        self.slots: list[_Slot] = []
        for _ in range(2):
            p, a, w = QMediaPlayer(self), QAudioOutput(self), QVideoWidget()
            p.setAudioOutput(a)
            p.setVideoOutput(w)
            slot = _Slot(p, a, w)
            p.mediaStatusChanged.connect(lambda st, s=slot: self._status(s, st))
            p.errorOccurred.connect(lambda _e, msg, s=slot: self._error(s, msg))
            self.view.addWidget(w)
            self.slots.append(slot)
        self.active = self.slots[0]
        self.tl: Timeline | None = None
        # 360 pieces still being made: kept off the players until media_ready.
        # Filled by the owner (no file checks here: this is the UI thread).
        self.not_ready: set[Path] = set()
        self.playing = False
        self.rate = 1.0
        self._last_t = 0.0
        self._timer = QTimer(self, interval=40)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    # ------------------------------------------------------------- public
    def set_timeline(self, tl: Timeline | None, not_ready=()) -> None:
        """``not_ready``: 360 pieces of ``tl`` still being made."""
        self.pause()
        for s in self.slots:
            s.player.stop()
            s.player.setSource(QUrl())
            s.media, s.ready, s.pending, s.waiting = None, False, None, False
        self.tl = tl
        self.not_ready = set(not_ready)
        self._last_t = 0.0
        if tl and tl.segments:
            self.seek(0.0)

    def seek(self, t: float) -> None:
        if not self.tl or not self.tl.segments:
            return
        t = min(max(t, 0.0), max(self.tl.duration - 0.05, 0.0))
        media, pos = self.tl.media_at(t)
        self._last_t = t
        slot = next((s for s in self.slots if s.media == media), None)
        if slot is None:
            slot = self.active
            self._load(slot, media, pos)
        else:
            self._set_pos(slot, pos)
        if slot is not self.active:
            self._activate(slot)
        elif self.playing and slot.ready:
            slot.player.play()
        self._preload_next()
        self.position.emit(t)

    def play(self) -> None:
        if not self.tl or not self.tl.segments:
            return
        if self.tl.duration - self._last_t < 0.2:
            self.seek(0.0)
        self.playing = True
        if self.active.ready:
            self.active.player.play()
        self.playing_changed.emit(True)

    def pause(self) -> None:
        self.playing = False
        for s in self.slots:
            if s.player.playbackState() == QMediaPlayer.PlayingState:
                s.player.pause()
        self.playing_changed.emit(False)

    def toggle(self) -> None:
        self.pause() if self.playing else self.play()

    def set_rate(self, rate: float) -> None:
        self.rate = rate
        for s in self.slots:
            s.player.setPlaybackRate(rate)

    def set_volume(self, volume: float, muted: bool) -> None:
        for s in self.slots:
            s.audio.setVolume(volume)
            s.audio.setMuted(muted)

    def current_time(self) -> float:
        s = self.active
        if not self.tl or s.media is None:
            return 0.0
        if s.pending is not None or not s.ready:
            return self._last_t
        return self.tl.time_in_media(s.media, s.player.position() / 1000.0)

    def media_ready(self, media: Path) -> None:
        """A 360 piece has been made: load it where playback waits for it."""
        self.not_ready.discard(media)
        for s in self.slots:
            if s.waiting and s.media == media:
                self._load(s, media, s.pending or 0.0)
        if self.active.media == media:
            self.waiting.emit(None)

    def waiting_for(self) -> Path | None:
        return self.active.media if self.active.waiting else None

    # ------------------------------------------------------------ internals
    def _load(self, slot: _Slot, media: Path, pos: float) -> None:
        # stop() and setSource() report status changes of the *old* file right
        # away; mark the slot as loading only after them, or the old file's
        # "loaded" would swallow the pending seek.
        slot.player.stop()
        slot.player.setPlaybackRate(self.rate)
        if media in self.not_ready:
            slot.player.setSource(QUrl())
            slot.media, slot.ready, slot.pending, slot.waiting = media, False, pos, True
            if slot is self.active:
                self.waiting.emit(media)
            return
        slot.player.setSource(QUrl.fromLocalFile(str(media)))
        slot.media, slot.ready, slot.pending, slot.waiting = media, False, pos, False

    def _set_pos(self, slot: _Slot, pos: float) -> None:
        if slot.ready:
            slot.player.setPosition(int(pos * 1000))
            slot.pending = None
        else:
            slot.pending = pos

    def _activate(self, slot: _Slot) -> None:
        old = self.active
        self.active = slot
        self.view.setCurrentWidget(slot.widget)
        self.waiting.emit(slot.media if slot.waiting else None)
        if old.player.playbackState() == QMediaPlayer.PlayingState:
            old.player.pause()
        if self.playing and slot.ready:
            slot.player.play()

    def _next_media(self) -> Path | None:
        if not self.tl or self.active.media is None:
            return None
        files = self.tl.media_files
        try:
            i = files.index(self.active.media)
        except ValueError:
            return None
        return files[i + 1] if i + 1 < len(files) else None

    def _preload_next(self) -> None:
        nxt = self._next_media()
        other = self.slots[1] if self.active is self.slots[0] else self.slots[0]
        if nxt is not None and other.media != nxt:
            self._load(other, nxt, 0.0)
        elif nxt is not None and other.ready and other.player.position() > 0:
            self._set_pos(other, 0.0)

    def _status(self, slot: _Slot, status) -> None:
        S = QMediaPlayer.MediaStatus
        if status in (S.LoadedMedia, S.BufferedMedia) and not slot.ready:
            slot.ready = True
            if slot is self.active and self.playing:
                slot.player.play()
            else:
                slot.player.pause()  # decode and show the frame at this position
            if slot.pending is not None:
                slot.player.setPosition(int(slot.pending * 1000))
                slot.pending = None
        elif status == S.EndOfMedia and slot is self.active:
            nxt = self._next_media()
            if nxt is None or not self.tl:
                self._last_t = self.tl.duration if self.tl else 0.0
                self.pause()
                self.position.emit(self._last_t)
                return
            self.seek(self.tl.time_in_media(nxt, 0.0))
        elif status == S.InvalidMedia:
            self.error.emit(f"Can't play {slot.media}")

    def _error(self, slot: _Slot, msg: str) -> None:
        if msg:
            self.error.emit(f"{slot.media.name if slot.media else 'video'}: {msg}")

    def _tick(self) -> None:
        if self.playing and self.active.ready:
            t = self.current_time()
            self._last_t = t
            self.position.emit(t)
