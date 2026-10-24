"""English forced alignment with torchaudio's English wav2vec2 (``WAV2VEC2_ASR_BASE_960H``).

Same job and same interface as ``mms_align.align_words``, for English only. MMS
is one acoustic model for 1100 languages, and on English it can simply not hear
some speech: on OTG EP25 its frame-by-frame decode of a host saying "twenty
twenty-six" and "twenty twenty-seven" was blank from end to end, so the aligner
had nothing to pin those words to and squeezed them into the next sound it
did hear — "twenty twenty seven" landed 1.5 s late, on the words after it.
This model, trained on English only (and the one WhisperX aligns English
with), spelled the same stretch out letter by letter.

Re-timing EP25's three mics with each, the gaps between words held 24 s of
speech sound with this model against 50 s with MMS (and 67 s in the transcript
as shipped). Its one weakness is fillers: trained on read audiobooks, it
hears a drawn-out "aaam" as nothing and pins only the "m", which
``verbatim_backend.refine_extents`` makes up for by letting a filler's onset
walk back to the word before it. Averaging the two models' letter
probabilities was tried and did worse than this model alone.

Each word is given as its *spoken* spelling (see ``spoken``): lower-case letters,
with spaces where one token is said as several words ("twenty twenty six",
"pee aitch pee"). The model's dictionary has a word separator ``|``, which it
is trained to emit between words, so one goes between every pair of spoken
words — inside a token as well as between tokens.
"""
from typing import Dict, List, Tuple, Union

import numpy as np
import torch

from .audio import SAMPLE_RATE
from .mms_align import _interpolate, _to_waveform

_MODEL = None
_LABELS = None
_INDEX: Dict[str, int] = {}


def _ensure_loaded(device: str):
    global _MODEL, _LABELS, _INDEX
    from torchaudio.pipelines import WAV2VEC2_ASR_BASE_960H as bundle
    if _LABELS is None:
        _LABELS = bundle.get_labels()            # ('-', '|', 'E', 'T', ...)
        _INDEX = {c: i for i, c in enumerate(_LABELS)}
    if _MODEL is None or getattr(_MODEL, "_ce_device", None) != device:
        _MODEL = bundle.get_model().to(device).eval()
        _MODEL._ce_device = device
    return _MODEL


def _parts(word: str) -> List[str]:
    """A spoken spelling as the model's letters, one string per spoken word."""
    out = []
    for part in word.upper().split():
        letters = "".join(c for c in part if c in _INDEX and c not in "-|")
        if letters:
            out.append(letters)
    return out


def align_words(
    audio: Union[str, np.ndarray, torch.Tensor],
    words: List[str],
    device: str = "cpu",
    last_char: bool = False,
) -> List[Tuple[float, ...]]:
    """Force-align `words` to `audio`; return (start_s, end_s, score) per word.

    Exactly ``mms_align.align_words``'s contract: 1:1 with `words`, letterless
    words interpolated between their neighbours, and with `last_char` a fourth
    value, where the word's final letter starts.
    """
    import torchaudio.functional as F

    if not words:
        return []
    model = _ensure_loaded(device)
    waveform = _to_waveform(audio).to(device)
    total_dur = waveform.size(1) / SAMPLE_RATE

    parts = [_parts(w) for w in words]
    keep = [i for i, p in enumerate(parts) if p]
    if not keep:
        step = total_dur / len(words)
        return [(i * step, (i + 1) * step, 0.0) for i in range(len(words))]

    with torch.inference_mode():
        emission, _ = model(waveform)
        emission = torch.log_softmax(emission, dim=-1)
    sec_per_frame = waveform.size(1) / emission.size(1) / SAMPLE_RATE

    sep = _INDEX["|"]
    targets: List[int] = []
    for k, i in enumerate(keep):
        for j, part in enumerate(parts[i]):
            if k or j:
                targets.append(sep)
            targets.extend(_INDEX[c] for c in part)
    aligned, scores = F.forced_align(
        emission, torch.tensor([targets], dtype=torch.int32, device=device), blank=0)
    spans = [s for s in F.merge_tokens(aligned[0], scores[0].exp()) if s.token != sep]

    timed: Dict[int, Tuple[float, float, float]] = {}
    last: Dict[int, float] = {}
    pos = 0
    for i in keep:
        n = sum(len(p) for p in parts[i])
        mine = spans[pos:pos + n]
        pos += n
        timed[i] = (mine[0].start * sec_per_frame, mine[-1].end * sec_per_frame,
                    float(sum(float(s.score) for s in mine) / len(mine)))
        last[i] = mine[-1].start * sec_per_frame

    out = _interpolate(len(words), timed, total_dur)
    if not last_char:
        return out
    return [(s, e, p, last.get(i, s)) for i, (s, e, p) in enumerate(out)]
