"""Two people talking at once: find it, and recover both lines where possible.

A transcript made from the mix has one word stream. Where two voices overlap
it holds the louder one, a garble of both, or nothing. Three steps deal with
that, each usable on its own:

* ``detect``: where a second voice is active. This reads a speech
  segmentation model that already ships with WhisperX (the one its voice
  detection uses). The model follows up to three voices per frame; the second
  strongest being active *is* overlap. No gated download.

* ``separate`` and ``identify``: split a short stretch into two voices
  (SepFormer), then ask which person each voice is by comparing it with the
  voice prints from ``clipper.voices``.

* ``refine``: transcribe each separated voice and hand back words per person.

Separation is not reliable enough to trust blind. On the first episode this was
built against, two overlaps in four came apart cleanly and two stayed blended
(both outputs sounding like the same person, or like a mix). So ``refine``
keeps a separated voice only when it clearly matches one person and the two
voices match different people; otherwise the range is reported as overlap and
the original words stand. A wrong line confidently attributed is worse than an
honest "two people spoke here".

Short overlaps are skipped by default. "Ha", "mm", a laugh under someone's
sentence: the main line is already transcribed correctly and the interjection
is not worth a separation pass.
"""
import json
import os
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

SR = 16000
ONSET = 0.5                # second-voice activation that starts an overlap
OFFSET = 0.4               # and the level it must fall below to end one
JOIN_GAP = 0.3             # overlaps closer than this are one
MIN_OVERLAP = 0.25         # shorter than this is a click, not speech
MIN_REFINE = 0.8           # shorter overlaps are left as they are
PAD = 1.0                  # context either side given to the separator
SEPARATOR = "speechbrain/sepformer-whamr16k"
MIN_MATCH = 0.42           # a separated voice must be this close to a person
MIN_LEAD = 0.10            # and this much closer than to anyone else


def detect(wav: str, device: Optional[str] = None) -> List[List[float]]:
    """``[[start, end], ...]`` in seconds where two or more people speak."""
    import torch
    import whisperx
    from pyannote.audio import Inference, Model

    from caption_engine.transcriber.audio import load_audio

    model = Model.from_pretrained(os.path.join(
        os.path.dirname(whisperx.__file__), "assets", "pytorch_model.bin"))
    # Windows of the model overlap and number their voices independently, so
    # "voice 2" in one is not "voice 2" in the next. The second-largest value
    # per frame is the same quantity in every window and can be averaged.
    second = lambda s: np.partition(s, -2, axis=-1)[:, :, -2, np.newaxis]
    inference = Inference(model, pre_aggregation_hook=second, device=torch.device(
        device or ("cuda" if torch.cuda.is_available() else "cpu")))
    audio = load_audio(wav)
    out = inference({"waveform": torch.from_numpy(audio)[None], "sample_rate": SR})
    return ranges(out.data[:, 0], out.sliding_window.start, out.sliding_window.step)


def ranges(activation: np.ndarray, start: float, step: float,
           onset: float = ONSET, offset: float = OFFSET) -> List[List[float]]:
    """Threshold a per-frame activation into time ranges, with hysteresis."""
    out: List[List[float]] = []
    begin = None
    for i, a in enumerate(activation):
        if begin is None and a >= onset:
            begin = i
        elif begin is not None and a < offset:
            out.append([start + begin * step, start + i * step])
            begin = None
    if begin is not None:
        out.append([start + begin * step, start + len(activation) * step])
    merged: List[List[float]] = []
    for r in out:
        if merged and r[0] - merged[-1][1] < JOIN_GAP:
            merged[-1][1] = r[1]
        else:
            merged.append(r)
    return [[round(a, 3), round(b, 3)] for a, b in merged if b - a >= MIN_OVERLAP]


_SEPARATOR = None
_EMBEDDER = None


def separate(audio: np.ndarray, device: Optional[str] = None) -> np.ndarray:
    """Split mono 16 kHz ``audio`` into two voices; returns shape (2, samples)."""
    global _SEPARATOR
    import torch
    if _SEPARATOR is None:
        from speechbrain.inference.separation import SepformerSeparation
        from speechbrain.utils.fetching import LocalStrategy

        from .semantic import models_dir
        device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        _SEPARATOR = SepformerSeparation.from_hparams(
            source=SEPARATOR,
            savedir=str(models_dir() / "speechbrain" / SEPARATOR.split("/")[-1]),
            run_opts={"device": device},
            # Windows refuses symlinks without admin rights; copy instead.
            local_strategy=LocalStrategy.COPY)
    with torch.no_grad():
        est = _SEPARATOR.separate_batch(torch.from_numpy(audio.astype(np.float32))[None])
    return est[0].detach().cpu().numpy().T


def identify(voice: np.ndarray, prints: Dict[str, np.ndarray]) -> Tuple[str, float, float]:
    """``(person, similarity, lead over the next person)`` for one voice."""
    global _EMBEDDER
    import torch
    if _EMBEDDER is None:
        from pyannote.audio import Inference, Model

        from .voices import EMBEDDER
        _EMBEDDER = Inference(Model.from_pretrained(EMBEDDER), window="whole",
                              device=torch.device("cuda" if torch.cuda.is_available() else "cpu"))
    vec = np.asarray(_EMBEDDER({"waveform": torch.from_numpy(voice.astype(np.float32))[None],
                                "sample_rate": SR})).ravel().astype(np.float64)
    vec /= max(np.linalg.norm(vec), 1e-9)
    return best_match({p: float(vec @ v) for p, v in prints.items()})


def best_match(sims: Dict[str, float]) -> Tuple[str, float, float]:
    order = sorted(sims.items(), key=lambda kv: -kv[1])
    lead = order[0][1] - (order[1][1] if len(order) > 1 else 0.0)
    return order[0][0], order[0][1], lead


def accept(matches: List[Tuple[str, float, float]]) -> bool:
    """Whether a separation can be trusted: each voice clearly one person, and
    not the same person twice."""
    people = [m[0] for m in matches]
    return (len(set(people)) == len(people)
            and all(m[1] >= MIN_MATCH and m[2] >= MIN_LEAD for m in matches))


def refine(wav: str, overlap_list: List[List[float]], prints: Dict[str, np.ndarray],
           transcribe: Callable[[str], list], min_len: float = MIN_REFINE,
           pad: float = PAD, progress=None) -> List[dict]:
    """Separate and re-transcribe each overlap of at least ``min_len`` seconds.

    ``transcribe`` takes a wav path and returns words with ``text``, ``start``
    and ``end`` (seconds from the start of that file); the engine's own
    transcriber is the usual choice. Returns one entry per overlap tried::

        {"start", "end", "accepted", "voices": [{"speaker", "match", "lead",
                                                 "words": [{text, start, end}]}]}

    Word times are on the episode's clock. Only words that start inside the
    padded range's core (the overlap itself, plus a quarter second) are kept:
    the padding is context for the separator, and its words already exist in
    the main transcript.
    """
    import soundfile as sf

    from caption_engine.transcriber.audio import load_audio

    audio = load_audio(wav)
    todo = [r for r in overlap_list if r[1] - r[0] >= min_len]
    out: List[dict] = []
    for n, (a, b) in enumerate(todo):
        lo = max(0.0, a - pad)
        piece = audio[int(lo * SR):int((b + pad) * SR)]
        voices = separate(piece)
        matches = [identify(v, prints) for v in voices]
        entry = {"start": a, "end": b, "accepted": accept(matches),
                 "voices": [{"speaker": m[0], "match": round(m[1], 3),
                             "lead": round(m[2], 3), "words": []} for m in matches]}
        if entry["accepted"]:
            for voice, slot in zip(voices, entry["voices"]):
                peak = float(np.abs(voice).max())
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                    tmp = f.name
                try:
                    sf.write(tmp, voice / peak * 0.7 if peak > 1e-6 else voice, SR)
                    for w in transcribe(tmp):
                        start = float(w.start) + lo
                        if a - 0.25 <= start <= b + 0.25:
                            slot["words"].append({"text": w.text,
                                                  "start": round(start, 3),
                                                  "end": round(float(w.end) + lo, 3)})
                finally:
                    os.unlink(tmp)
        out.append(entry)
        if progress:
            progress(f"overlap {n + 1} of {len(todo)}")
    return out


def merge_words(words: list, speakers: List[str], refined: List[dict]):
    """Replace the mix's words inside accepted overlaps with the separated ones.

    Returns ``(words, speakers)`` as plain dicts and ids, time-ordered. A word
    of the main transcript is dropped when its midpoint falls inside an
    accepted overlap; the separated voices' words take its place, each with
    the speaker the voice was matched to. Overlaps that were not accepted, or
    that produced no words at all, leave the transcript untouched.
    """
    spans = [(r["start"], r["end"]) for r in refined
             if r["accepted"] and any(v["words"] for v in r["voices"])]
    kept = []
    for w, spk in zip(words, speakers):
        mid = (float(w.start) + float(w.end)) / 2
        if not any(a <= mid <= b for a, b in spans):
            kept.append(({"text": w.text, "start": float(w.start), "end": float(w.end)}, spk))
    for r in refined:
        if (r["start"], r["end"]) in spans:
            for v in r["voices"]:
                kept.extend((dict(w), v["speaker"]) for w in v["words"])
    kept.sort(key=lambda p: (p[0]["start"], p[0]["end"]))
    return [w for w, _ in kept], [s for _, s in kept]


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(description="find overlapping speech in a mix")
    ap.add_argument("audio")
    ap.add_argument("--out", default="")
    ap.add_argument("--device", default="")
    args = ap.parse_args(argv)
    found = detect(args.audio, args.device or None)
    out = Path(args.out or Path(args.audio).with_suffix(".overlaps.json"))
    out.write_text(json.dumps(found), encoding="utf-8")
    total = sum(b - a for a, b in found)
    long = [r for r in found if r[1] - r[0] >= MIN_REFINE]
    print(f"{len(found)} overlaps, {total:.0f}s in all; {len(long)} are "
          f"{MIN_REFINE}s or longer -> {out}")


if __name__ == "__main__":
    main()
