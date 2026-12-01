"""One edited video -> the shots it is made of, and which angle each one is.

A multicam project hands the engine one file per angle. A finished episode (a
YouTube upload, an export) hands it one file in which the editor has already
chosen the angle for every moment. To cut reels out of it the engine needs the
same thing a master timeline gives it: for each angle, the ranges where that
angle is on screen. This module recovers that from the picture.

Three steps, each a plain function so a test can feed it synthetic frames:

* ``frame_signal``: decode the video small and grey, and keep one number per
  frame (how much it differs from the one before) plus a thumbnail.
* ``find_cuts``: a hard cut is a frame whose difference towers over its
  neighbours. Podcast edits are almost all hard cuts between fixed cameras, so
  a ratio against the local level finds them without a model; a dissolve shows
  up as a ramp and is reported as its own short shot of kind "transition".
* ``group_angles``: a podcast camera does not move, so every shot from one
  camera looks like every other shot from it. Shots are grouped by how alike
  their thumbnails are. A punch-in on the same camera is a different framing
  and lands in its own group, which is what a reel wants: it is a different
  crop to cut to.

Who is *in* each angle is a separate question (``clipper.faces``).

Times are seconds on the video's own clock, frame-exact: ``start`` is the first
frame of the shot and ``end`` the first frame of the next.
"""
import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

import numpy as np

from caption_engine.media import ffmpeg_bin

# Analysis frame: small enough to pipe an hour in a couple of minutes, large
# enough that two different camera framings never look alike.
SIGNAL_W, SIGNAL_H = 64, 36
THUMB_W, THUMB_H = 32, 18

# A cut is a difference at least this many times the local level, and at least
# this big in absolute terms (0-255 grey levels, mean over the frame).
CUT_RATIO = 4.0
CUT_FLOOR = 6.0
LOCAL_WINDOW = 12          # frames either side used for "the local level"
MIN_SHOT_FRAMES = 3        # anything shorter is a flash, folded into a neighbour
# Two shots are the same angle when their thumbnails correlate at least this
# well. Same camera, same framing: 0.97+. Different camera: usually below 0.6.
SAME_ANGLE = 0.90


@dataclass
class Shot:
    index: int
    start_frame: int
    end_frame: int               # exclusive
    angle: str = ""              # "a1", "a2", ... by screen time, most first
    kind: str = "shot"           # "shot" | "transition"
    thumb: Optional[np.ndarray] = field(default=None, repr=False)

    @property
    def frames(self) -> int:
        return self.end_frame - self.start_frame


def probe(path: str) -> dict:
    """Frame rate (exact, as a fraction), size and duration of the picture."""
    out = subprocess.run(
        [ffmpeg_bin("ffprobe"), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=r_frame_rate,width,height,nb_frames:format=duration",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout
    d = json.loads(out)
    s = d["streams"][0]
    num, den = (int(x) for x in s["r_frame_rate"].split("/"))
    return {"fps_num": num, "fps_den": den, "fps": num / den,
            "width": int(s["width"]), "height": int(s["height"]),
            "duration": float(d.get("format", {}).get("duration") or 0.0)}


def read_frames(path: str, width: int, height: int, pix_fmt: str = "gray",
                fps: Optional[str] = None, start: float = 0.0,
                duration: Optional[float] = None) -> Iterator[np.ndarray]:
    """Decode ``path`` scaled to ``width`` x ``height`` and yield every frame.

    ``fps`` resamples (e.g. "2" for two frames a second); without it every
    source frame comes through exactly once, which is what cut detection needs
    to stay frame-exact.
    """
    channels = 1 if pix_fmt == "gray" else 3
    vf = f"scale={width}:{height}:flags=area"
    if fps:
        vf = f"fps={fps}," + vf
    cmd = [ffmpeg_bin("ffmpeg"), "-nostdin", "-v", "error"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path)]
    if duration:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-an", "-vf", vf, "-fps_mode", "passthrough" if not fps else "cfr",
            "-f", "rawvideo", "-pix_fmt", pix_fmt, "-"]
    size = width * height * channels
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            bufsize=size * 64)
    ran_out = False
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                ran_out = True
                break
            frame = np.frombuffer(buf, dtype=np.uint8)
            yield (frame.reshape(height, width) if channels == 1
                   else frame.reshape(height, width, 3))
    finally:
        if not ran_out:
            # The caller stopped early (it wanted one frame). ffmpeg is still
            # writing; its complaint about the closed pipe is not an error.
            proc.kill()
        proc.stdout.close()
        err = proc.stderr.read().decode("utf-8", "ignore")
        proc.stderr.close()
        code = proc.wait()
    if ran_out and code != 0 and err.strip():
        raise RuntimeError(f"ffmpeg failed reading {path!r}:\n{err[-1500:]}")


def frame_signal(frames: Iterator[np.ndarray]) -> Tuple[np.ndarray, np.ndarray]:
    """``(diffs, thumbs)`` for a run of grey ``SIGNAL_W`` x ``SIGNAL_H`` frames.

    ``diffs[i]`` is the mean absolute change from frame ``i-1`` to ``i``
    (``diffs[0]`` is 0). ``thumbs[i]`` is frame ``i`` at half size.
    """
    diffs: List[float] = []
    thumbs: List[np.ndarray] = []
    prev = None
    for f in frames:
        cur = f.astype(np.int16)
        diffs.append(0.0 if prev is None else float(np.abs(cur - prev).mean()))
        prev = cur
        thumbs.append(f.reshape(THUMB_H, 2, THUMB_W, 2).mean(axis=(1, 3))
                      .astype(np.uint8))
    return (np.asarray(diffs, dtype=np.float32),
            np.asarray(thumbs, dtype=np.uint8).reshape(-1, THUMB_H, THUMB_W))


def find_cuts(diffs: np.ndarray, ratio: float = CUT_RATIO,
              floor: float = CUT_FLOOR, window: int = LOCAL_WINDOW) -> List[int]:
    """Frame indices that start a new shot.

    A frame is a cut when its difference clears ``floor`` and is ``ratio``
    times the median of its neighbours. The median, not the mean, so that a
    second cut a few frames away does not hide this one.
    """
    n = diffs.size
    cuts: List[int] = []
    for i in np.flatnonzero(diffs >= floor):
        a, b = max(1, i - window), min(n, i + window + 1)
        around = np.concatenate([diffs[a:i], diffs[i + 1:b]])
        level = float(np.median(around)) if around.size else 0.0
        if diffs[i] >= ratio * max(level, 0.25):
            cuts.append(int(i))
    return cuts


def build_shots(cuts: List[int], n_frames: int, thumbs: np.ndarray,
                min_frames: int = MIN_SHOT_FRAMES) -> List[Shot]:
    """Cut list -> shots, each with a thumbnail that stands for the whole shot.

    A shot shorter than ``min_frames`` is a flash frame or the middle of a
    dissolve; it is kept, marked "transition", so the time is accounted for and
    nothing downstream mistakes it for an angle.
    """
    edges = [0] + [c for c in cuts if 0 < c < n_frames] + [n_frames]
    shots: List[Shot] = []
    for a, b in zip(edges, edges[1:]):
        if b <= a:
            continue
        # Median over time: a hand moving through frame does not change what
        # the camera is pointed at. Subsampled; a long shot needs no more.
        step = max(1, (b - a) // 24)
        thumb = np.median(thumbs[a:b:step], axis=0)
        shots.append(Shot(index=len(shots), start_frame=a, end_frame=b,
                          kind="shot" if b - a >= min_frames else "transition",
                          thumb=thumb))
    return shots


def _unit(thumb: np.ndarray) -> np.ndarray:
    v = thumb.astype(np.float64).ravel()
    v = v - v.mean()
    norm = np.linalg.norm(v)
    return v / norm if norm > 1e-9 else v


def group_angles(shots: List[Shot], same: float = SAME_ANGLE) -> List[dict]:
    """Label every real shot with an angle id; return one summary per angle.

    Longest shots first, so each group is seeded by a clean, settled example of
    its framing rather than by a two-frame sliver. Angles are then named by
    total screen time: ``a1`` is the angle the editor used most.
    """
    real = [s for s in shots if s.kind == "shot" and s.thumb is not None]
    groups: List[dict] = []          # {"centre": unit vec, "sum": vec, "shots": [..]}
    for s in sorted(real, key=lambda s: -s.frames):
        v = _unit(s.thumb)
        best, best_c = None, same
        for g in groups:
            c = float(v @ g["centre"])
            if c >= best_c:
                best, best_c = g, c
        if best is None:
            groups.append({"centre": v, "sum": v * s.frames, "shots": [s]})
        else:
            best["shots"].append(s)
            best["sum"] = best["sum"] + v * s.frames
            norm = np.linalg.norm(best["sum"])
            best["centre"] = best["sum"] / norm if norm > 1e-9 else best["centre"]

    groups.sort(key=lambda g: -sum(s.frames for s in g["shots"]))
    out = []
    for i, g in enumerate(groups):
        aid = f"a{i + 1}"
        for s in g["shots"]:
            s.angle = aid
        longest = max(g["shots"], key=lambda s: s.frames)
        out.append({"id": aid, "shots": len(g["shots"]),
                    "frames": sum(s.frames for s in g["shots"]),
                    "example_frame": longest.start_frame + longest.frames // 2})
    return out


def analyze(path: str, progress=None) -> dict:
    """Run the three steps on a video file; return the shot map as plain data."""
    info = probe(path)
    diffs, thumbs = frame_signal(read_frames(path, SIGNAL_W, SIGNAL_H))
    if progress:
        progress(f"{diffs.size} frames read")
    shots = build_shots(find_cuts(diffs), int(diffs.size), thumbs)
    angles = group_angles(shots)
    fps = info["fps"]
    for a in angles:
        a["seconds"] = round(a.pop("frames") / fps, 2)
        a["example_time"] = round(a.pop("example_frame") / fps, 3)
    return {
        "source": str(path),
        "fps": [info["fps_num"], info["fps_den"]],
        "frame_size": [info["width"], info["height"]],
        "frames": int(diffs.size),
        "angles": angles,
        "shots": [{"i": s.index, "start_frame": s.start_frame,
                   "end_frame": s.end_frame,
                   "start": round(s.start_frame / fps, 4),
                   "end": round(s.end_frame / fps, 4),
                   "angle": s.angle, "kind": s.kind} for s in shots],
    }


def grab_frame(path: str, t: float, width: int = 480) -> Optional[np.ndarray]:
    """One BGR frame at ``t`` seconds, scaled to ``width`` (height follows)."""
    info = probe(path)
    height = int(round(width * info["height"] / info["width"] / 2)) * 2
    for frame in read_frames(path, width, height, pix_fmt="bgr24",
                             start=max(0.0, t), duration=0.5):
        return frame.copy()
    return None


def contact_sheet(result: dict, out_path: str, video: str = "",
                  columns: int = 4, width: int = 480,
                  labels: Optional[dict] = None) -> str:
    """One labelled frame per angle, most-used first: the page a person reads
    to say "a1 is the host, a3 is the wide, a9 is an ad".

    ``labels`` maps angle id to extra text (who is in it), drawn under the id.
    """
    import cv2

    video = video or result["source"]
    tiles = []
    for a in result["angles"]:
        img = grab_frame(video, a["example_time"], width)
        if img is None:
            continue
        m, s = divmod(int(a["example_time"]), 60)
        text = f"{a['id']}  {a['shots']} shots  {a['seconds']:.0f}s  @{m // 60}:{m % 60:02d}:{s:02d}"
        bar = np.zeros((56 if labels else 30, img.shape[1], 3), dtype=np.uint8)
        cv2.putText(bar, text, (8, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                    (255, 255, 255), 1, cv2.LINE_AA)
        if labels:
            cv2.putText(bar, str(labels.get(a["id"], "")), (8, 46),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (120, 220, 255), 1,
                        cv2.LINE_AA)
        tiles.append(np.vstack([img, bar]))
    if not tiles:
        raise ValueError("no frames could be read for the contact sheet")
    blank = np.zeros_like(tiles[0])
    rows = []
    for i in range(0, len(tiles), columns):
        row = tiles[i:i + columns]
        rows.append(np.hstack(row + [blank] * (columns - len(row))))
    cv2.imwrite(str(out_path), np.vstack(rows))
    return str(out_path)


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(description="shot map of one edited video")
    ap.add_argument("video")
    ap.add_argument("--out", default="")
    ap.add_argument("--sheet", default="", help="also write a contact sheet "
                    "(one frame per angle) to this image path")
    args = ap.parse_args(argv)
    result = analyze(args.video, progress=lambda m: print(m, flush=True))
    out = Path(args.out) if args.out else Path(args.video).with_suffix(".shots.json")
    out.write_text(json.dumps(result, indent=1), encoding="utf-8")
    if args.sheet:
        print("contact sheet ->", contact_sheet(result, args.sheet))
    real = [s for s in result["shots"] if s["kind"] == "shot"]
    print(f"{len(real)} shots, {len(result['shots']) - len(real)} transitions, "
          f"{len(result['angles'])} angles -> {out}")
    for a in result["angles"][:20]:
        print(f"  {a['id']:>4}  {a['shots']:>4} shots  {a['seconds']:>8.1f}s  "
              f"e.g. {a['example_time']}s")


if __name__ == "__main__":
    main()
