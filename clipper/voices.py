"""Who is speaking, from one mixed track, taught by the picture.

A multicam project knows who is speaking from the mics (``clipper.diarize``).
A finished episode has one mix. The usual answer is a diarization model that
groups voices blind; this module uses something a blind model does not have:
the shot map. An editor mostly shows whoever is talking, so the sound under
every close-up of ``p1`` is, mostly, ``p1``'s voice. That is a labelled sample
of each voice for free, with the label already tied to a face.

So:

1. Cut the audio into short overlapping windows and turn each into a voice
   vector (a speaker-embedding model; no transcription involved).
2. For each person, average the vectors under their solo shots: a first voice
   print. It is contaminated by reaction shots (the camera on ``p1`` while
   ``p2`` talks), so re-assign every window to its closest print and average
   again, twice. Reaction shots defect to the right person and the prints
   sharpen.
3. Label every window of speech with the closest print, smooth, and merge runs
   into turns.

What this does not do is hear two people at once: a window has one label. Where
the best and second-best prints are nearly tied the window is marked ``mixed``,
which is where overlaps (and laughter, and very short interjections) live. A
dedicated overlap model can refine exactly those ranges later.

Turns are in seconds on the video's clock, to the window step (0.25 s).
"""
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

EMBEDDER = "pyannote/wespeaker-voxceleb-resnet34-LM"
WINDOW = 1.5               # seconds of audio per voice vector
STEP = 0.25
SPEECH_BELOW_PEAK = 30.0   # a window quieter than (loud level - this) dB is not speech
SHOT_MARGIN = 0.4          # keep enrolment windows this far inside a shot
MIXED_MARGIN = 0.08        # top two prints closer than this: not sure who
OTHER_BELOW = 0.25         # closest print weaker than this: not one of the people
MIN_TURN = 0.6             # shorter runs are folded into their neighbours


def window_vectors(wav: str, cache: Optional[str] = None,
                   device: Optional[str] = None) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``(centres, vectors, level_db)``: one row per window of the audio.

    ``centres`` are window mid-points in seconds; ``vectors`` are unit length;
    ``level_db`` is the window's loudness, used to tell speech from room tone.
    Cached beside the audio when ``cache`` is given: this is the slow step.
    """
    if cache and Path(cache).exists():
        d = np.load(cache)
        return d["centres"], d["vectors"], d["level_db"]

    import torch
    from pyannote.audio import Inference, Model

    from caption_engine.transcriber.audio import load_audio

    model = Model.from_pretrained(EMBEDDER)
    inference = Inference(model, window="sliding", duration=WINDOW, step=STEP)
    inference.to(torch.device(device or ("cuda" if torch.cuda.is_available() else "cpu")))
    audio = load_audio(wav)                                  # 16 kHz mono float32
    out = inference({"waveform": torch.from_numpy(audio)[None], "sample_rate": 16000})
    vectors = np.asarray(out.data, dtype=np.float64)
    sw = out.sliding_window
    centres = np.array([sw[i].middle for i in range(len(vectors))])
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    vectors = vectors / np.maximum(norms, 1e-9)

    half = int(WINDOW * 16000 / 2)
    level = np.empty(len(centres))
    for i, c in enumerate(centres):
        m = int(c * 16000)
        seg = audio[max(0, m - half):m + half]
        level[i] = 20 * np.log10(max(float(np.sqrt(np.mean(seg ** 2))) if seg.size else 0.0, 1e-7))
    if cache:
        np.savez_compressed(cache, centres=centres, vectors=vectors, level_db=level)
    return centres, vectors, level


def speech_mask(level_db: np.ndarray) -> np.ndarray:
    """Windows loud enough to be someone talking, relative to the episode."""
    loud = np.percentile(level_db, 90)
    return level_db >= loud - SPEECH_BELOW_PEAK


def _solo_owner(shot_list: List[dict], centres: np.ndarray) -> np.ndarray:
    """For each window, the person whose solo shot it sits well inside, or ''."""
    owner = np.full(len(centres), "", dtype=object)
    for s in shot_list:
        if s.get("shows") != "single" or s.get("zone", "body") != "body":
            continue
        a, b = s["start"] + SHOT_MARGIN, s["end"] - SHOT_MARGIN
        if b <= a:
            continue
        i, j = np.searchsorted(centres, [a, b])
        owner[i:j] = s["people"][0]["id"]
    return owner


def voice_prints(shot_list: List[dict], centres: np.ndarray, vectors: np.ndarray,
                 speech: np.ndarray, rounds: int = 3) -> Tuple[Dict[str, np.ndarray], dict]:
    """One voice vector per person, plus a report of how the picture agreed.

    The report's ``shown_while_speaking`` is, per person, the share of their
    solo screen time during which the voice was judged to be theirs. Around
    0.7 to 0.9 is an editor who follows the speaker; a person far below that
    is mostly shown listening, and their print rests on thin evidence.
    """
    owner = _solo_owner(shot_list, centres)
    people = sorted({o for o in owner if o})
    if len(people) < 2:
        raise ValueError("need solo shots of at least two people to tell voices apart")

    def centre_of(mask):
        v = vectors[mask].sum(axis=0)
        n = np.linalg.norm(v)
        return v / n if n > 1e-9 else v

    prints = {p: centre_of((owner == p) & speech) for p in people}
    assigned = owner.copy()
    for _ in range(rounds):
        sims = np.stack([vectors @ prints[p] for p in people], axis=1)
        best = np.array(people, dtype=object)[sims.argmax(axis=1)]
        # Only windows under a solo shot vote; a window keeps voting for the
        # voice it sounds like, whoever was on screen.
        assigned = np.where((owner != "") & speech, best, "")
        prints = {p: centre_of(assigned == p) if (assigned == p).sum() >= 20 else prints[p]
                  for p in people}

    report = {"people": {}}
    for p in people:
        shown = (owner == p) & speech
        report["people"][p] = {
            "solo_speech_windows": int(shown.sum()),
            "shown_while_speaking": round(float((assigned[shown] == p).mean()), 3)
                                    if shown.any() else 0.0,
        }
    report["print_similarity"] = {
        f"{a}~{b}": round(float(prints[a] @ prints[b]), 3)
        for i, a in enumerate(people) for b in people[i + 1:]}
    return prints, report


def _smooth(labels: np.ndarray, width: int = 5) -> np.ndarray:
    """Majority vote over ``width`` windows: one stray window is not a turn."""
    out = labels.copy()
    h = width // 2
    for i in range(len(labels)):
        seg = labels[max(0, i - h):i + h + 1]
        vals, counts = np.unique(seg, return_counts=True)
        if counts.max() * 2 > len(seg):
            out[i] = vals[counts.argmax()]
    return out


def label_windows(vectors: np.ndarray, speech: np.ndarray,
                  prints: Dict[str, np.ndarray]) -> Tuple[np.ndarray, np.ndarray]:
    """``(labels, mixed)`` per window: a person id, "other" or "" (no speech)."""
    people = sorted(prints)
    sims = np.stack([vectors @ prints[p] for p in people], axis=1)
    order = np.sort(sims, axis=1)
    top, second = order[:, -1], (order[:, -2] if len(people) > 1 else order[:, -1] * 0)
    labels = np.array(people, dtype=object)[sims.argmax(axis=1)]
    labels = np.where(top < OTHER_BELOW, "other", labels)
    labels = np.where(speech, labels, "")
    mixed = speech & (top - second < MIXED_MARGIN) & (top >= OTHER_BELOW)
    return _smooth(labels), mixed


def turns(centres: np.ndarray, labels: np.ndarray, mixed: np.ndarray) -> List[dict]:
    """Merge runs of one label into turns; fold in runs shorter than ``MIN_TURN``.

    A turn's ``mixed`` is the share of its windows where a second voice was
    nearly as close as the first: high means crosstalk, or a speaker the
    prints do not separate well.
    """
    if len(centres) == 0:
        return []
    step = float(np.median(np.diff(centres))) if len(centres) > 1 else STEP
    runs = []
    start = 0
    for i in range(1, len(labels) + 1):
        if i == len(labels) or labels[i] != labels[start]:
            runs.append([start, i, labels[start]])
            start = i
    # Short runs join the longer neighbour, so "p1, 0.25 s of p2, p1" is one turn.
    changed = True
    while changed and len(runs) > 1:
        changed = False
        for k, (a, b, who) in enumerate(runs):
            if (b - a) * step < MIN_TURN and who != "":
                left = runs[k - 1] if k > 0 else None
                right = runs[k + 1] if k + 1 < len(runs) else None
                into = max([r for r in (left, right) if r is not None and r[2] != ""],
                           key=lambda r: r[1] - r[0], default=None)
                if into is None:
                    continue
                if into is left:
                    left[1] = b
                else:
                    right[0] = a
                del runs[k]
                changed = True
                break
        merged = []
        for r in runs:
            if merged and merged[-1][2] == r[2]:
                merged[-1][1] = r[1]
            else:
                merged.append(r)
        runs = merged
    out = []
    for a, b, who in runs:
        if who == "":
            continue
        out.append({"start": round(float(centres[a] - step / 2), 3),
                    "end": round(float(centres[b - 1] + step / 2), 3),
                    "speaker": who,
                    "mixed": round(float(mixed[a:b].mean()), 3)})
    return out


def assign_words(words: list, turn_list: List[dict]) -> List[str]:
    """The speaker of each word: the turn it overlaps most.

    The transcript is made in one pass over the mix and knows nothing about
    speakers; the turns know nothing about words. A word that straddles a turn
    boundary goes to the side holding more of it. A word in no turn at all (a
    quiet aside the speech test skipped) takes the nearest turn within half a
    second, since a word that was transcribed was said by someone.
    """
    starts = np.array([t["start"] for t in turn_list])
    ends = np.array([t["end"] for t in turn_list])
    out: List[str] = []
    for w in words:
        a = float(w.start if w.start is not None else 0.0)
        b = float(w.end if w.end is not None else a)
        if not len(turn_list):
            out.append("")
            continue
        i = int(np.searchsorted(ends, a, side="right"))
        best, best_overlap = "", 0.0
        for k in range(i, min(i + 4, len(turn_list))):
            if starts[k] >= max(b, a + 1e-3):
                break
            overlap = min(b, ends[k]) - max(a, starts[k])
            if overlap > best_overlap:
                best, best_overlap = turn_list[k]["speaker"], overlap
        if not best:
            mid = (a + b) / 2
            gaps = np.minimum(np.abs(starts - mid), np.abs(ends - mid))
            k = int(gaps.argmin())
            if gaps[k] <= 0.5:
                best = turn_list[k]["speaker"]
        out.append(best)
    return out


def speaker_utterances(words: list, speakers: List[str]) -> list:
    """Utterances that never mix two speakers.

    ``build_utterances`` splits on pauses; a handover with no pause would leave
    one utterance holding two people's words. Split by speaker first, then on
    pauses within each run.
    """
    from .transcript import build_utterances

    out = []
    run: list = []
    who = None
    for w, spk in list(zip(words, speakers)) + [(None, None)]:
        if w is None or (run and spk != who):
            for u in build_utterances(run):
                u.speaker = who or ""
                u.speaker_confidence = 1.0 if who else 0.0
                out.append(u)
            run = []
        if w is not None:
            run.append(w)
            who = spk
    for i, u in enumerate(out):
        u.index = i
    return out


def apply_to_project(project, turn_list: List[dict]) -> dict:
    """Label a single-source project's transcript with the turns' speakers.

    Rewrites the project's utterances, split at speaker changes and carrying a
    speaker each, and writes ``speakers.words.json``: the speaker of every
    master word, in order, for anything that needs it per word (the review
    page, captions that colour by speaker). The word file itself is untouched.
    """
    from . import paths, transcript

    words = transcript.master_words(project)
    speakers = assign_words(words, turn_list)
    utterances = speaker_utterances(words, speakers)
    transcript.save_utterances(utterances, project)
    paths.write_json_atomic(project.dir / "speakers.words.json", speakers)
    counts: Dict[str, int] = {}
    for s in speakers:
        counts[s or "(none)"] = counts.get(s or "(none)", 0) + 1
    return {"words": len(words), "utterances": len(utterances), "words_by_speaker": counts}


def analyze(wav: str, shot_map: dict, cache: Optional[str] = None) -> dict:
    centres, vectors, level = window_vectors(wav, cache)
    speech = speech_mask(level)
    prints, report = voice_prints(shot_map["shots"], centres, vectors, speech)
    labels, mixed = label_windows(vectors, speech, prints)
    result = turns(centres, labels, mixed)
    seconds: Dict[str, float] = {}
    for t in result:
        seconds[t["speaker"]] = seconds.get(t["speaker"], 0.0) + t["end"] - t["start"]
    report["speaking_seconds"] = {k: round(v, 1) for k, v in sorted(seconds.items())}
    report["turns"] = len(result)
    report["mixed_seconds"] = round(float(mixed.sum()) * STEP, 1)
    return {"audio": str(wav), "window": WINDOW, "step": STEP,
            "report": report, "turns": result}


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(description="speaker turns from one mixed track, "
                                             "taught by the shot map's faces")
    ap.add_argument("audio")
    ap.add_argument("shots", help="shot map with people (clipper.shots, then clipper.faces)")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    shot_map = json.loads(Path(args.shots).read_text(encoding="utf-8"))
    cache = str(Path(args.audio).with_suffix(".voices.npz"))
    result = analyze(args.audio, shot_map, cache)
    out = Path(args.out or Path(args.shots).with_name("turns.json"))
    out.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result["report"], indent=1))
    print("->", out)


if __name__ == "__main__":
    main()
