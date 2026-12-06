"""Re-check top search results with a small local vision-language model.

The search model scores single frames, so it is good at *what is in view*
("a red truck", "snow") and weak at *what happens* ("a car cuts in front of
me"). Here a vision-language model (Qwen3-VL 2B by default) is shown several
frames around each top moment, in order, and asked whether they show the
description. Its yes/no confidence re-ranks the results and its one-line
answer is kept as the reason.

Speed (guess): about 1-2 s per moment on an RTX 4070 Ti with the 2B model,
several seconds on an Apple Silicon Mac, much slower on a CPU.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

from . import frames as fr
from .models import DEFAULT_VLM, load_pretrained, pick_device, require_deps

QUESTION = (
    "These {n} images are frames from a car's dashcam video, in time order, about "
    "{gap:.1f} seconds apart, looking out of the windshield. Do they show: \"{query}\"? "
    "Answer Yes or No first, then give one short sentence about what you see."
)


@dataclass
class Rechecker:
    model_id: str = DEFAULT_VLM
    device: str = "auto"
    frames: int = 6          # frames shown per moment
    span: float = 6.0        # seconds around the moment they cover
    width: int = 640         # frame size sent to the model (bigger = slower, more detail)

    def __post_init__(self):
        require_deps()
        import torch
        from transformers import AutoProcessor
        try:
            from transformers import AutoModelForImageTextToText as Auto
        except ImportError:  # older transformers
            from transformers import AutoModelForVision2Seq as Auto
        self.torch = torch
        self.device = pick_device(self.device)
        self.processor = AutoProcessor.from_pretrained(self.model_id)
        self.model = load_pretrained(Auto, self.model_id, torch, self.device)
        tok = getattr(self.processor, "tokenizer", self.processor)
        self.yes_ids = self._ids(tok, ["Yes", " Yes", "yes", " yes", "YES"])
        self.no_ids = self._ids(tok, ["No", " No", "no", " no", "NO"])

    @staticmethod
    def _ids(tok, words) -> list[int]:
        ids = set()
        for w in words:
            enc = tok.encode(w, add_special_tokens=False)
            if enc:
                ids.add(enc[0])
        return sorted(ids)

    def ask(self, images, query: str, gap: float) -> tuple[float, str]:
        """(probability the answer is yes, the model's short answer)."""
        from PIL import Image
        torch = self.torch
        pil = [Image.fromarray(im) for im in images]
        content = [{"type": "image", "image": im} for im in pil]
        content.append({"type": "text", "text": QUESTION.format(n=len(pil), gap=gap, query=query)})
        messages = [{"role": "user", "content": content}]
        inputs = self.processor.apply_chat_template(
            messages, add_generation_prompt=True, tokenize=True, return_dict=True,
            return_tensors="pt")
        dtype = next(self.model.parameters()).dtype
        inputs = {k: (v.to(self.device, dtype) if v.is_floating_point() else v.to(self.device))
                  for k, v in inputs.items()}
        with torch.inference_mode():
            out = self.model.generate(**inputs, max_new_tokens=48, do_sample=False,
                                      output_scores=True, return_dict_in_generate=True)
        first = out.scores[0][0].float()
        yes = torch.logsumexp(first[self.yes_ids], 0) if self.yes_ids else torch.tensor(-1e9)
        no = torch.logsumexp(first[self.no_ids], 0) if self.no_ids else torch.tensor(-1e9)
        p_yes = float(torch.sigmoid(yes - no))
        n_in = inputs["input_ids"].shape[1]
        text = self.processor.batch_decode(out.sequences[:, n_in:], skip_special_tokens=True)[0]
        return p_yes, " ".join(text.split())

    def check(self, moments, log: Callable[[str], None] = print) -> list:
        """Ask about each moment (updates ``moment.recheck``) and re-rank them:
        vision-model 'yes' first, search score breaking ties."""
        import time
        t0 = time.monotonic()
        for i, mo in enumerate(moments, 1):
            centre = (mo.start + mo.end) / 2
            half = max(self.span, mo.end - mo.start) / 2
            try:
                h = round(self.width * 9 / 16 / 2) * 2
                f = fr.window(mo.source, centre - half, centre + half, self.frames,
                              width=self.width, height=h, view=getattr(mo, "view", None))
                if not f.images:
                    raise RuntimeError("no frames decoded")
                gap = (f.times[-1] - f.times[0]) / max(len(f.times) - 1, 1)
                p, answer = self.ask(f.images, mo.query, gap)
                mo.recheck = {"yes": round(p, 4), "answer": answer, "model": self.model_id,
                              "frames": len(f.images)}
            except Exception as e:  # keep the rest going
                mo.recheck = {"yes": float("nan"), "answer": f"error: {e}", "model": self.model_id}
            eta = (time.monotonic() - t0) / i * (len(moments) - i)
            r = mo.recheck
            print_p = "?" if math.isnan(r["yes"]) else f"{r['yes']:.0%}"
            log(f"[{i}/{len(moments)}] {mo.time or mo.stem}  yes {print_p}  {r['answer'][:80]}  "
                f"(eta {eta:.0f} s)")
        def key(m):
            y = m.recheck.get("yes") if m.recheck else None
            return (-(y if y is not None and not math.isnan(y) else -1), -m.score)
        moments = sorted(moments, key=key)
        for r, m in enumerate(moments, 1):
            m.rank = r
        return moments
