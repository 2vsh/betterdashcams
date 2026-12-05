"""Natural-language event search over dashcam footage.

How it works:

1. ``bdc index`` samples about one frame per second from every clip
   (``frames.py``), embeds each frame with a local image-text model such as
   SigLIP 2 (``models.py``) and caches the result per clip next to small JPEG
   thumbnails and the GPS speed (``index.py``).
2. ``bdc search`` embeds the typed description and compares it with every
   cached frame, which takes well under a second. Neighbouring frames merge
   into "moments"; GPS speed, braking, lock state and transcripts can filter
   or boost them (``query.py``).
3. Optionally a small local vision-language model (Qwen3-VL by default)
   looks at a few frames around each top moment and answers yes or no
   (``recheck.py``). That catches actions over time that a single-frame
   model misses, such as "a car cutting in front of me".

Heavy dependencies (torch, transformers) are optional: install them with
``bdc search-setup`` (picks the CUDA build of torch on NVIDIA machines).
Everything that does not need a model works without them.
"""
