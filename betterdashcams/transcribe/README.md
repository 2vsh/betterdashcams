# bdc transcribe

Offline speech-to-text for dashcam clips using [faster-whisper](https://github.com/SYSTRAN/faster-whisper).
Nothing leaves your machine; the SD card is only read, never written.

```
pip install 'betterdashcams[transcribe]'      # pulls faster-whisper; ffmpeg must be on PATH
bdc transcribe /Volumes/Untitled -o ~/Dashcam/transcripts
bdc transcribe-search "watch out" -o ~/Dashcam/transcripts
```

Until the shared `bdc` CLI is wired up: `python -m betterdashcams.transcribe transcribe ...`

Output folder:

| file | what |
| --- | --- |
| `<clip>.json` | Whisper-shaped: `clip`, `source`, `clip_start`, `language`, `model`, `segments[{start,end,text,words[]}]` (seconds from clip start) |
| `<clip>.srt` | subtitles you can load next to the video in VLC/QuickTime |
| `transcript.txt` | everything said, by day and wall-clock time |
| `index.jsonl` | one line per segment with absolute `time`, used by search and other tools |

Behaviour worth knowing:
- Re-running skips clips that already have a `.json`, so you can stop and resume; `--force` redoes them.
- Parking clips are skipped unless `--parking`; `--locked-only`, `--since`, `--until`, `--limit` narrow the set.
- Near-silent clips (peak under -45 dB) are recorded as `"silent": true` without running Whisper.
- Common Whisper hallucinations over road noise ("thank you", "thanks for watching") are dropped when they are a
  whole low-confidence segment; `--keep-noise` keeps everything.
- Default model is `small` with English; `--model medium` or `large-v3` is more accurate but slower,
  `--language auto` detects the language per clip.
