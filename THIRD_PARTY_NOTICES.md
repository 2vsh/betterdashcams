# Third-party notices

Betterdashcams uses the software, models and data below. Each keeps its own
licence; this file says what they are and where each one is used.

## Shipped inside the packaged app (Releases page)

| Component | Licence | Notes |
| --- | --- | --- |
| [FFmpeg](https://ffmpeg.org) (`ffmpeg`, `ffprobe`) | GPL-3.0-or-later (static GPL builds) | Separate programs that the app runs; not linked into Betterdashcams. Builds: [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) (Windows), [Martin Riedl](https://ffmpeg.martin-riedl.de) (macOS). The build's own licence note is in the bundle's `ffmpeg/FFMPEG-LICENSE.txt`. FFmpeg source code: <https://ffmpeg.org/download.html#get-sources> and <https://git.ffmpeg.org/ffmpeg.git>. |
| [Qt](https://www.qt.io) / [PySide6](https://pypi.org/project/PySide6/) | LGPL-3.0 | Shipped as separate shared libraries, so they can be swapped for another build. Source: <https://code.qt.io>. |
| [Python](https://www.python.org) | PSF License | |
| [ReportLab](https://www.reportlab.com/opensource/) | BSD-3-Clause | Incident report PDF. |
| [Pillow](https://python-pillow.org) | MIT-CMU (HPND) | |
| [pip](https://pip.pypa.io) | MIT | Installs the optional extras from inside the app. |
| [PyInstaller](https://pyinstaller.org) bootloader | GPL-2.0 with the bootloader exception | The exception allows bundling apps under any licence. |

## Optional extras (downloaded when you turn them on)

| Component | Licence |
| --- | --- |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [CTranslate2](https://github.com/OpenNMT/CTranslate2) | MIT |
| Whisper model weights ([OpenAI](https://github.com/openai/whisper), converted by Systran) | MIT |
| [PyTorch](https://pytorch.org), torchvision | BSD-3-Clause |
| [Transformers](https://github.com/huggingface/transformers), huggingface_hub | Apache-2.0 |
| [SigLIP 2](https://huggingface.co/google/siglip2-base-patch16-384) model weights (Google) | Apache-2.0 |
| [Qwen3-VL](https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct) model weights (Alibaba Qwen) | Apache-2.0 |
| [SmolVLM2](https://huggingface.co/HuggingFaceTB/SmolVLM2-2.2B-Instruct) model weights (Hugging Face) | Apache-2.0 |
| NVIDIA cuBLAS / cuDNN runtime (`gpu` extra) | NVIDIA proprietary licence, downloaded from PyPI by the user |

Model weights are downloaded from Hugging Face on first use and are not part of
this repository or the app.

## Map data

The Map page, Trip Viewer links and incident report maps use tiles from
[OpenStreetMap](https://www.openstreetmap.org/copyright). Map data ©
OpenStreetMap contributors, available under the Open Database License (ODbL).
The app follows the [tile usage policy](https://operations.osmfoundation.org/policies/tiles/):
it sends its own User-Agent, caches tiles, only fetches what is on screen and
shows the attribution.
