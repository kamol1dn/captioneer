"""Who is in each shot of an edited video.

``clipper.shots`` says where the cuts are. This says what each shot shows, in
the terms an edit is planned in: one person, several people side by side, the
whole table, or no one (a title, a logo, b-roll).

A face detector (YuNet) finds the faces in a few frames of every shot, and a
face recogniser (SFace) turns each into a vector; faces whose vectors agree are
the same person, wherever the camera was. People are named ``p1``, ``p2``, ...
by screen time, most first. They get real names later, from whoever knows them
or from matching each to a voice.

Recognition is seeded from close-ups. A face that fills a fifth of the frame
gives a clean vector; the same face forty pixels tall in the wide shot does
not, so small faces are only ever *matched* to people already found, never
allowed to found a person of their own.

Boxes are fractions of the frame (x, y, w, h from the top-left), so they hold
for the 4K file the reels are cut from as well as the proxy analysed here.
"""
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from . import shots as shots_mod

DETECTOR = "face_detection_yunet_2023mar.onnx"
RECOGNISER = "face_recognition_sface_2021dec.onnx"
_ZOO = "https://github.com/opencv/opencv_zoo/raw/main/models"
_URLS = {
    DETECTOR: f"{_ZOO}/face_detection_yunet/{DETECTOR}",
    RECOGNISER: f"{_ZOO}/face_recognition_sface/{RECOGNISER}",
}

ANALYSIS_W, ANALYSIS_H = 1280, 720
SAMPLES_PER_SHOT = 5        # frames looked at per shot, at most
MIN_SCORE = 0.7
MIN_FACE_H = 0.035          # of frame height; below this it is a poster, not a guest
SEED_FACE_H = 0.18          # a face this tall may found a person
SAME_PERSON = 0.42          # cosine between a face and a person's centre
MATCH_SMALL = 0.30          # looser, for a small face matched to a known person
MIN_PERSON_SHOTS = 3        # fewer close-up shots than this is a face in a clip, not a guest
# A group shot is "wide" when its largest face is under this share of the
# show's usual close-up face. Measured against the show, not the frame, because
# one show's close-up is a third of the frame and another's is a sixth. Here a
# split screen came out at 1.0 and the table shot at 0.35.
WIDE_VS_CLOSEUP = 0.6
WIDE_FACE_H = 0.2           # used instead when there are no close-ups to measure


def model_path(name: str) -> Path:
    """The model file in ``data/models/opencv``, fetched once if missing."""
    from .semantic import models_dir
    path = models_dir() / "opencv" / name
    if not path.exists():
        import urllib.request
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        urllib.request.urlretrieve(_URLS[name], tmp)
        tmp.replace(path)
    return path


def _sample_plan(shot_list: List[dict]) -> Dict[int, int]:
    """{source frame number: shot index} for the frames to read.

    Up to ``SAMPLES_PER_SHOT`` per shot, spread across it and kept two frames
    off each end, where a frame may still belong to the neighbour.
    """
    plan: Dict[int, int] = {}
    for s in shot_list:
        if s["kind"] != "shot":
            continue
        a, b = s["start_frame"] + 2, s["end_frame"] - 3
        if b < a:
            a = b = (s["start_frame"] + s["end_frame"]) // 2
        for k in np.unique(np.linspace(a, b, SAMPLES_PER_SHOT).round().astype(int)):
            plan[int(k)] = s["i"]
    return plan


def _frames_at(video: str, wanted: List[int]):
    """Yield ``(frame number, BGR frame)`` for each wanted frame, in order.

    Seeks rather than decoding the whole file: a two-hour episode needs a
    couple of thousand frames out of a hundred and fifty thousand. A target a
    short way ahead is reached by stepping, which is both faster than a seek
    and exact.
    """
    import cv2

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise RuntimeError(f"could not open {video!r} for reading frames")
    pos = 0
    try:
        for n in sorted(wanted):
            if not 0 <= n - pos <= 60:
                cap.set(cv2.CAP_PROP_POS_FRAMES, n)
                pos = n
            while pos < n:
                if not cap.grab():
                    break
                pos += 1
            ok, frame = cap.read()
            pos += 1
            if not ok:
                continue
            if frame.shape[1] != ANALYSIS_W or frame.shape[0] != ANALYSIS_H:
                frame = cv2.resize(frame, (ANALYSIS_W, ANALYSIS_H),
                                   interpolation=cv2.INTER_AREA)
            yield n, frame
    finally:
        cap.release()


def observe(video: str, shot_list: List[dict], fps: float, progress=None) -> List[dict]:
    """Every face in the sampled frames: shot, box, size, score, vector."""
    import cv2

    det = cv2.FaceDetectorYN.create(str(model_path(DETECTOR)), "",
                                    (ANALYSIS_W, ANALYSIS_H), 0.6, 0.3, 50)
    rec = cv2.FaceRecognizerSF.create(str(model_path(RECOGNISER)), "")
    plan = _sample_plan(shot_list)
    seen: List[dict] = []
    for done, (k, frame) in enumerate(_frames_at(video, list(plan))):
        _, found = det.detect(frame)
        faces = []
        for row in (found if found is not None else []):
            x, y, w, h = (float(v) for v in row[:4])
            score = float(row[14])
            if score < MIN_SCORE or h / ANALYSIS_H < MIN_FACE_H:
                continue
            vec = rec.feature(rec.alignCrop(frame, row)).ravel().astype(np.float64)
            norm = np.linalg.norm(vec)
            faces.append({
                "shot": plan[k], "sample": k,
                "box": [x / ANALYSIS_W, y / ANALYSIS_H, w / ANALYSIS_W, h / ANALYSIS_H],
                "score": score, "vec": vec / norm if norm > 1e-9 else vec,
            })
        if not faces:
            # Recorded so "no face in this frame" counts as a vote for "no one".
            seen.append({"shot": plan[k], "sample": k, "box": None})
        seen.extend(faces)
        if progress and done % 250 == 0:
            progress(f"faces: frame {done} of {len(plan)}")
    return seen


def find_people(seen: List[dict]) -> List[np.ndarray]:
    """Group face vectors into people; return each person's centre vector.

    Largest faces first: they are the cleanest, so they should define the
    people. A group seen in fewer than ``MIN_PERSON_SHOTS`` shots is dropped;
    that is a face in a b-roll clip or a photo, not someone at the table.
    """
    seeds = [f for f in seen if f.get("box") and f["box"][3] >= SEED_FACE_H]
    groups: List[dict] = []
    for f in sorted(seeds, key=lambda f: -f["box"][3]):
        best, best_c = None, SAME_PERSON
        for g in groups:
            c = float(f["vec"] @ g["centre"])
            if c >= best_c:
                best, best_c = g, c
        if best is None:
            groups.append({"centre": f["vec"], "sum": f["vec"].copy(),
                           "shots": {f["shot"]}, "n": 1})
        else:
            best["sum"] += f["vec"]
            best["centre"] = best["sum"] / np.linalg.norm(best["sum"])
            best["shots"].add(f["shot"])
            best["n"] += 1
    return [g["centre"] for g in groups if len(g["shots"]) >= MIN_PERSON_SHOTS]


def _who(vec: np.ndarray, centres: List[np.ndarray], small: bool) -> int:
    if not centres:
        return -1
    sims = np.array([float(vec @ c) for c in centres])
    i = int(sims.argmax())
    return i if sims[i] >= (MATCH_SMALL if small else SAME_PERSON) else -1


def label_shots(shot_list: List[dict], seen: List[dict],
                centres: List[np.ndarray]) -> List[dict]:
    """Write ``people`` and ``shows`` onto every shot; return the people summary.

    A person is in a shot when they are in more than half of its sampled
    frames. ``shows`` is:

    * ``"single"``: one person
    * ``"multi"``: several people, large (a two-shot, or a split screen the
      editor built)
    * ``"wide"``: several people, all small (the whole table)
    * ``"none"``: no one (title, logo, b-roll, screen recording)
    """
    by_shot: Dict[int, Dict[int, List[dict]]] = defaultdict(lambda: defaultdict(list))
    for f in seen:
        frame = by_shot[f["shot"]][f["sample"]]
        if f.get("box"):
            small = f["box"][3] < SEED_FACE_H
            frame.append({"who": _who(f["vec"], centres, small), "box": f["box"]})

    screen = Counter()
    for s in shot_list:
        s["people"], s["shows"] = [], "none"
        frames = by_shot.get(s["i"])
        if s["kind"] != "shot" or not frames:
            continue
        n = len(frames)
        boxes: Dict[int, List[list]] = defaultdict(list)
        strangers = 0
        for faces in frames.values():
            # One box per person per frame: the largest, if recognition put the
            # same name on two faces.
            best: Dict[int, list] = {}
            for f in faces:
                if f["who"] < 0:
                    continue
                if f["who"] not in best or f["box"][3] > best[f["who"]][3]:
                    best[f["who"]] = f["box"]
            strangers += any(f["who"] < 0 for f in faces)
            for who, box in best.items():
                boxes[who].append(box)
        people = []
        for who, bs in boxes.items():
            if len(bs) * 2 > n:
                box = [round(float(v), 4) for v in np.median(np.array(bs), axis=0)]
                people.append({"id": who, "box": box})
        people.sort(key=lambda p: p["box"][0])          # left to right
        s["people"] = people
        if not people:
            # Faces, but nobody we know: a clip of someone else. Still "none"
            # for cutting purposes, and said so.
            s["shows"] = "other" if strangers * 2 > n else "none"
        elif len(people) == 1:
            s["shows"] = "single"
        else:
            s["shows"] = "multi"                         # settled below
        if s["shows"] == "single":
            screen[people[0]["id"]] += s["end"] - s["start"]

    solo = [s["people"][0]["box"][3] for s in shot_list if s["shows"] == "single"]
    limit = WIDE_VS_CLOSEUP * float(np.median(solo)) if solo else WIDE_FACE_H
    for s in shot_list:
        if s["shows"] == "multi" and max(p["box"][3] for p in s["people"]) < limit:
            s["shows"] = "wide"

    # Name people by solo screen time, most first, and rewrite the ids.
    order = [who for who, _ in screen.most_common()]
    order += [i for i in range(len(centres)) if i not in order]
    name = {who: f"p{n + 1}" for n, who in enumerate(order)}
    summary = {name[w]: {"id": name[w], "solo_seconds": round(screen.get(w, 0.0), 1),
                         "shots": 0} for w in order}
    for s in shot_list:
        for p in s["people"]:
            p["id"] = name[p["id"]]
            summary[p["id"]]["shots"] += 1
        s["label"] = (s["shows"] if not s["people"] else
                      s["shows"] + ":" + "+".join(p["id"] for p in s["people"]))
    # A good portrait of each person: their longest single shot.
    for s in sorted(shot_list, key=lambda s: -(s["end"] - s["start"])):
        if s["shows"] == "single":
            entry = summary[s["people"][0]["id"]]
            entry.setdefault("example_time", round((s["start"] + s["end"]) / 2, 3))
            entry.setdefault("example_box", s["people"][0]["box"])
    return list(summary.values())


def mark_body(result: dict, head: float = 300.0, tail: float = 240.0,
              min_sting: float = 3.0) -> List[float]:
    """Where the episode proper starts and ends, and mark what is outside it.

    Shows open on a teaser: fast cuts of the best lines, burned-in titles, then
    a logo animation. The logo is the one thing in that stretch with no one on
    screen, so the body starts when the last such shot in the first ``head``
    seconds ends. The same from the other end finds the outro. A guess, written
    into the shot map as ``body`` for a person to correct.
    """
    shot_list = result["shots"]
    total = shot_list[-1]["end"] if shot_list else 0.0
    start, end = 0.0, total
    for s in shot_list:
        long_enough = s["end"] - s["start"] >= min_sting
        if s.get("shows") == "none" and long_enough:
            if s["end"] <= head:
                start = s["end"]
            elif s["start"] >= total - tail and end == total:
                end = s["start"]
    return set_body(result, start, end)


def set_body(result: dict, start: float, end: float) -> List[float]:
    """Record the body range and zone every shot by it.

    A shot belongs to the body when its middle is inside the range, so a range
    a person sets by eye, a little off the cut, still zones the shot they meant.
    """
    result["body"] = [round(start, 3), round(end, 3)]
    for s in result["shots"]:
        mid = (s["start"] + s["end"]) / 2
        s["zone"] = "teaser" if mid < start else "outro" if mid > end else "body"
    return result["body"]


def analyze(video: str, result: dict, progress=None) -> dict:
    """Add people, per-shot labels and the body range to a shot map."""
    fps = result["fps"][0] / result["fps"][1]
    seen = observe(video, result["shots"], fps, progress)
    centres = find_people(seen)
    result["people"] = label_shots(result["shots"], seen, centres)
    result["faces_from"] = str(video)
    mark_body(result)
    return result


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(description="label the shots of a shot map by who is in them")
    ap.add_argument("video", help="the video to read faces from (720p is enough)")
    ap.add_argument("shots", help="shot map written by clipper.shots")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)
    result = json.loads(Path(args.shots).read_text(encoding="utf-8"))
    analyze(args.video, result, progress=lambda m: print(m, flush=True))
    out = Path(args.out or args.shots)
    out.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print("people:", [(p["id"], p["solo_seconds"], p["shots"]) for p in result["people"]])
    print("body:", result["body"])
    tally = Counter()
    for s in result["shots"]:
        if s.get("zone") == "body" and s["kind"] == "shot":
            tally[s["label"]] += s["end"] - s["start"]
    for label, secs in tally.most_common(25):
        print(f"  {label:<22} {secs:>8.1f}s")


if __name__ == "__main__":
    main()
