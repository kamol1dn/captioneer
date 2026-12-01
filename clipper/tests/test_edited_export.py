"""One finished video in, instead of a file per camera.

Run: venv\\Scripts\\python.exe -m clipper.tests.test_edited_export

No video, audio or model is loaded: frames, face observations, voice vectors
and overlap activations are synthetic. What is pinned is the reasoning each
step does on top of its model, which is where the first real episode (a
three-person Uzbek podcast, 1 h 44 min, 419 shots) went wrong while this was
being built:

* **Wide shot read as a split screen.** The table shot's faces were 9 to 12%
  of the frame; a fixed 12% line put half of those shots on each side. The
  line is now relative to the show's own close-ups.
* **A moving person splits an angle.** Grouping shots by thumbnail alone made
  one camera on an animated host into fifteen "angles". Who is in a shot comes
  from faces, not from thumbnails; the thumbnail groups are only a hint.
* **Reaction shots in the voice prints.** The camera sits on a listener while
  someone else talks. The print has to survive that, and the turn must follow
  the voice, not the picture.
* **Separation that did not separate.** Two outputs that both sound like the
  same person must not replace the transcript.
"""
import sys

import numpy as np

from caption_engine.transcriber.word import Word

from .. import faces, overlaps, shots, voices

_failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + (f"  {detail}" if detail and not cond else ""))
    if not cond:
        _failures.append(name)


# ── shots ────────────────────────────────────────────────────────────────────

def _frames(plan, noise=2.0, seed=0):
    """Grey frames for a list of (pattern id, n frames): each pattern is a
    fixed random image, every frame of it gets a little noise."""
    rng = np.random.default_rng(seed)
    base = {}
    for pid, n in plan:
        if pid not in base:
            base[pid] = rng.integers(30, 220, (shots.SIGNAL_H, shots.SIGNAL_W)).astype(np.float64)
        for _ in range(n):
            yield np.clip(base[pid] + rng.normal(0, noise, base[pid].shape), 0, 255).astype(np.uint8)


def test_shots():
    plan = [("A", 60), ("B", 40), ("A", 50), ("C", 2), ("B", 30)]
    diffs, thumbs = shots.frame_signal(_frames(plan))
    cuts = shots.find_cuts(diffs)
    check("cuts land on the first frame of each new shot", cuts == [60, 100, 150, 152], str(cuts))

    built = shots.build_shots(cuts, len(diffs), thumbs)
    check("a two-frame shot is a transition, not an angle",
          [s.kind for s in built] == ["shot", "shot", "shot", "transition", "shot"])
    angles = shots.group_angles(built)
    labels = [s.angle for s in built]
    check("the same framing is the same angle wherever it recurs",
          labels[0] == labels[2] and labels[1] == labels[4] and labels[0] != labels[1], str(labels))
    check("angles are named by screen time, most first",
          angles[0]["id"] == "a1" and labels[0] == "a1")

    # Motion inside a shot is not a cut: brighten a patch gradually.
    rng = np.random.default_rng(1)
    img = rng.integers(30, 220, (shots.SIGNAL_H, shots.SIGNAL_W)).astype(np.float64)
    moving = []
    for i in range(80):
        f = img.copy()
        f[5:20, (i // 2) % 40:(i // 2) % 40 + 10] += 60
        moving.append(np.clip(f, 0, 255).astype(np.uint8))
    d, _ = shots.frame_signal(iter(moving))
    check("something moving through frame is not a cut", shots.find_cuts(d) == [])


# ── faces ────────────────────────────────────────────────────────────────────

def _vec(axis, wobble=0.0, seed=0):
    v = np.zeros(16)
    v[axis] = 1.0
    if wobble:
        v += np.random.default_rng(seed).normal(0, wobble, 16)
    return v / np.linalg.norm(v)


def _face(shot, sample, who, x, h, seed=0):
    return {"shot": shot, "sample": sample, "box": [x, 0.2, h * 0.45, h],
            "score": 0.9, "vec": _vec(who, 0.05, seed)}


def test_faces():
    shot_list = []
    seen = []

    def add(kind_faces, seconds):
        i = len(shot_list)
        start = shot_list[-1]["end"] if shot_list else 0.0
        shot_list.append({"i": i, "kind": "shot", "start": start, "end": start + seconds,
                          "start_frame": int(start * 24), "end_frame": int((start + seconds) * 24)})
        for sample in range(3):
            if not kind_faces:
                seen.append({"shot": i, "sample": i * 10 + sample, "box": None})
            for who, x, h in kind_faces:
                seen.append(_face(i, i * 10 + sample, who, x, h, seed=i * 31 + sample))

    add([], 8)                                          # 0 teaser title
    add([], 6)                                          # 1 logo sting
    for _ in range(4):
        add([(0, 0.4, 0.32)], 30)                       # person 0 close-up
        add([(1, 0.45, 0.33)], 12)                      # person 1 close-up
        add([(2, 0.4, 0.31)], 8)                        # person 2 close-up
    add([(2, 0.15, 0.09), (0, 0.5, 0.11), (1, 0.8, 0.124)], 40)   # the table
    add([(0, 0.2, 0.31), (1, 0.7, 0.33)], 10)           # editor's split screen
    add([(5, 0.4, 0.3)], 4)                             # a stranger, once

    centres = faces.find_people(seen)
    check("three people found; a face seen in one shot is not a person", len(centres) == 3)
    people = faces.label_shots(shot_list, seen, centres)
    check("people are named by solo screen time",
          [p["id"] for p in people] == ["p1", "p2", "p3"]
          and people[0]["solo_seconds"] == 120.0)
    by = {s["i"]: s for s in shot_list}
    check("a close-up is single:<person>", by[2]["label"] == "single:p1" and by[3]["label"] == "single:p2")
    check("the table is wide even with a face over the old fixed line",
          by[14]["shows"] == "wide", by[14]["label"])
    check("people in a group shot are listed left to right",
          by[14]["label"] == "wide:p3+p1+p2", by[14]["label"])
    check("large faces side by side are multi (a split screen)", by[15]["label"] == "multi:p1+p2")
    check("a face that is nobody we know is 'other'", by[16]["shows"] == "other")

    result = {"shots": shot_list}
    body = faces.mark_body(result)
    check("the body starts when the opening logo ends", body[0] == 14.0, str(body))
    check("shots before it are the teaser",
          [s["zone"] for s in shot_list[:3]] == ["teaser", "teaser", "body"])


# ── voices ───────────────────────────────────────────────────────────────────

def test_voices():
    step = voices.STEP
    n = 2400                                            # ten minutes of windows
    centres = np.arange(n) * step + step / 2
    rng = np.random.default_rng(3)
    # Who is really talking: 20 s turns p1, p2, p3 in rotation.
    truth = np.array(["p1", "p2", "p3"])[(centres // 20).astype(int) % 3]
    axis = {"p1": 0, "p2": 1, "p3": 2}
    vectors = np.stack([_vec(axis[t], 0.25, seed=int(i)) for i, t in enumerate(truth)])
    speech = np.ones(n, dtype=bool)

    # The picture: the editor shows the speaker, except that a quarter of the
    # time the camera is on p1 listening while someone else talks.
    shot_list = []
    for k in range(int(centres[-1] // 20) + 1):
        speaker = ["p1", "p2", "p3"][k % 3]
        shown = "p1" if (k % 4 == 1) else speaker
        shot_list.append({"start": k * 20.0, "end": k * 20.0 + 20.0, "shows": "single",
                          "zone": "body", "people": [{"id": shown}]})

    prints, report = voices.voice_prints(shot_list, centres, vectors, speech)
    check("each print points at its own voice despite reaction shots",
          all(int(np.argmax(prints[p][:3])) == axis[p] for p in ("p1", "p2", "p3")))
    check("the report shows p1 is often on screen while silent",
          report["people"]["p1"]["shown_while_speaking"] < 0.8
          and report["people"]["p2"]["shown_while_speaking"] > 0.95,
          str(report["people"]))

    labels, mixed = voices.label_windows(vectors, speech, prints)
    turn_list = voices.turns(centres, labels, mixed)
    check("turns follow the voice, not the picture",
          [t["speaker"] for t in turn_list[:6]] == ["p1", "p2", "p3", "p1", "p2", "p3"],
          str([(t["start"], t["speaker"]) for t in turn_list[:8]]))
    check("turn boundaries are within half a second of the truth",
          all(abs(t["start"] - round(t["start"] / 20) * 20) <= 0.5 for t in turn_list))

    # A stray window of another voice inside a turn is not a turn.
    lab = np.array(["p1"] * 40 + ["p2"] + ["p1"] * 40 + ["p2"] * 40, dtype=object)
    out = voices.turns(np.arange(len(lab)) * step, voices._smooth(lab), np.zeros(len(lab), bool))
    check("a single stray window does not split a turn",
          [t["speaker"] for t in out] == ["p1", "p2"])

    # Words: the larger share of the word decides; a word in a gap takes the
    # nearest turn.
    tl = [{"start": 0.0, "end": 5.0, "speaker": "p1"}, {"start": 5.0, "end": 9.0, "speaker": "p2"},
          {"start": 12.0, "end": 15.0, "speaker": "p1"}]
    words = [Word("a", 1.0, 1.4), Word("b", 4.7, 5.1), Word("c", 4.95, 5.6),
             Word("d", 9.1, 9.3), Word("e", 10.4, 10.6), Word("f", 12.5, 12.9)]
    who = voices.assign_words(words, tl)
    check("a word goes to the turn holding more of it",
          who == ["p1", "p1", "p2", "p2", "", "p1"], str(who))
    # A handover with no pause: one run of words by timing, two people.
    run = [Word("men", 1.0, 1.3), Word("aytdim", 1.35, 1.8),
           Word("ha", 1.85, 2.0), Word("to'g'ri", 2.05, 2.5)]
    utts = voices.speaker_utterances(run, ["p1", "p1", "p2", "p2"])
    check("an utterance never mixes two speakers, even with no pause between them",
          [(u.speaker, u.text) for u in utts] == [("p1", "men aytdim"), ("p2", "ha to'g'ri")],
          str([(u.speaker, u.text) for u in utts]))


# ── overlaps ─────────────────────────────────────────────────────────────────

def test_overlaps():
    act = np.zeros(1000)
    act[100:160] = 0.9                                  # 1.0 s at 60 fps-ish
    act[170:200] = 0.8                                  # joined to it (short gap)
    act[400:405] = 0.9                                  # a click
    act[600:700] = 0.45                                 # never reaches onset
    act[800:860] = 0.9
    act[860:900] = 0.42                                 # hysteresis: stays on above offset
    step = 1 / 60
    got = overlaps.ranges(act, 0.0, step)
    check("close overlaps join, a click is dropped, a weak second voice is not overlap",
          len(got) == 2 and abs(got[0][0] - 100 * step) < 1e-3 and abs(got[0][1] - 200 * step) < 1e-3,
          str(got))
    check("an overlap lasts until the second voice falls below the offset",
          abs(got[1][1] - 900 * step) < 1e-3, str(got))

    check("two voices matching two people are accepted",
          overlaps.accept([("p1", 0.68, 0.30), ("p3", 0.49, 0.29)]))
    check("both outputs sounding like one person is not a separation",
          not overlaps.accept([("p1", 0.50, 0.14), ("p1", 0.46, 0.10)]))
    check("a voice that could be either of two people is not accepted",
          not overlaps.accept([("p1", 0.44, 0.04), ("p3", 0.50, 0.30)]))

    words = [Word("one", 0.0, 0.4), Word("garble", 2.0, 2.5), Word("two", 4.0, 4.3)]
    speakers = ["p1", "p1", "p2"]
    refined = [
        {"start": 1.8, "end": 2.8, "accepted": True, "voices": [
            {"speaker": "p1", "words": [{"text": "clean", "start": 1.9, "end": 2.3}]},
            {"speaker": "p3", "words": [{"text": "ha", "start": 2.1, "end": 2.2}]}]},
        {"start": 3.9, "end": 4.4, "accepted": False, "voices": [
            {"speaker": "p2", "words": []}, {"speaker": "p2", "words": []}]},
    ]
    w, s = overlaps.merge_words(words, speakers, refined)
    check("an accepted overlap replaces the mix's words with both voices, in time order",
          [(x["text"], y) for x, y in zip(w, s)]
          == [("one", "p1"), ("clean", "p1"), ("ha", "p3"), ("two", "p2")],
          str([(x["text"], y) for x, y in zip(w, s)]))
    refined[0]["voices"][0]["words"] = []
    refined[0]["voices"][1]["words"] = []
    w, _ = overlaps.merge_words(words, speakers, refined)
    check("an accepted overlap with no words leaves the transcript alone",
          [x["text"] for x in w] == ["one", "garble", "two"])


def main():
    test_shots()
    test_faces()
    test_voices()
    test_overlaps()
    print()
    if _failures:
        print(f"{len(_failures)} FAILED: " + "; ".join(_failures))
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    main()
