"""Step one for a finished episode: everything the planning session needs.

A multicam project is ready to cut once it is ingested. A project made from one
edited video needs more worked out first, because the things a multicam project
is *given* (which angle is which, whose mic is whose) have to be recovered from
the picture and the mix. This runs those steps in order and leaves their
results in the project folder:

    shots.json             the cuts, who is in each shot, teaser and outro
    voices.npz             a voice vector per quarter second (cache)
    voice_prints.npz       one voice print per person
    turns.json             who is speaking when
    (the transcript)       the usual ingest, one pass over the mix
    overlaps.json          where two people speak at once
    overlaps.refined.json  those overlaps separated and re-transcribed
    speakers.words.json    the speaker of every word
    people.json            real names for p1, p2, ... (``--name p1=Name``)
    review.notes.json      what the reviewer typed on the page (read, not written)
    review.html            the page a person checks all of it on

Each step is skipped when its file is already there, so the command can be run
again after the transcript finishes, or after an EDL is written, and only does
what is missing. ``--redo shots,faces`` forces steps; ``--only review`` runs
one.

The picture steps read ``--proxy`` when given: a 720p copy is enough to find
cuts and faces, and seeking in it is far quicker than in a 4K master.
"""
import json
from pathlib import Path
from typing import List, Optional

import numpy as np

from . import paths
from .project import Project

STEPS = ["shots", "faces", "voices", "transcript", "overlaps", "refine",
         "speakers", "review"]


def _read(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _write(path: Path, data) -> None:
    paths.write_json_atomic(path, data)


def clips_for_review(project: Project) -> List[dict]:
    """The EDL's clips as the review page wants them: sections in play order."""
    from .edl import EDL

    edl = EDL.load(project.edl_path) if project.edl_path.exists() else None
    if edl is None:
        return []
    return [{"id": c.id, "title": c.title, "note": c.note,
             "segments": [{"start": s.start, "end": s.end} for s in c.segments]}
            for c in edl.clips]


def _overlaps_for_review(overlap_list: List[list], refined: List[dict]) -> List[dict]:
    """Every overlap, marked where its two voices were separated and used."""
    used = {(round(r["start"], 3), round(r["end"], 3)) for r in refined
            if r["accepted"] and any(v["words"] for v in r["voices"])}
    return [{"start": a, "end": b, "separated": (round(a, 3), round(b, 3)) in used}
            for a, b in overlap_list]


def run(project: Project, proxy: str = "", redo: Optional[List[str]] = None,
        only: Optional[List[str]] = None, log=print) -> dict:
    from . import faces, overlaps, review, shots, transcript, voices
    from caption_engine.transcriber.word import Word, load_words, save_words

    cam = project.camera(project.primary_audio_camera)
    if cam is None or not cam.path:
        raise ValueError("the project needs a primary camera with a file: the edited video")
    video = cam.path
    picture = proxy or video
    d = project.dir
    redo = set(redo or [])
    wanted = lambda step: (only is None or step in only)
    stale = lambda step, path: step in redo or not path.exists()
    done: dict = {}

    shots_path = d / "shots.json"
    if wanted("shots") and stale("shots", shots_path):
        log("shots: finding cuts")
        _write(shots_path, shots.analyze(picture))
        redo.add("faces")
    shot_map = _read(shots_path)

    if wanted("faces") and shot_map and ("faces" in redo or "people" not in shot_map):
        log("faces: who is in each shot")
        faces.analyze(picture, shot_map)
        _write(shots_path, shot_map)
        redo.add("voices")
    # Real names live in their own file, so re-running the face step (which
    # renumbers nobody, but rewrites shots.json) cannot lose them.
    names = _read(d / "people.json", {})
    # What the reviewer did on the page (saved by ``clipper.review_server``)
    # is the latest word: names typed there, and a corrected body range.
    notes = _read(d / "review.notes.json", {}) or {}
    typed = {k: v for k, v in (notes.get("names") or {}).items() if v}
    if typed and {**names, **typed} != names:
        names = {**names, **typed}
        _write(d / "people.json", names)
    for p in (shot_map or {}).get("people", []):
        if names.get(p["id"]):
            p["name"] = names[p["id"]]
    body = notes.get("body")
    if shot_map and body and len(body) == 2 and body[0] < body[1]             and [round(x, 2) for x in body] != [round(x, 2) for x in shot_map.get("body", [])]:
        log(f"body: set on the review page to {body[0]:.1f} .. {body[1]:.1f}")
        faces.set_body(shot_map, float(body[0]), float(body[1]))
        _write(shots_path, {**shot_map, "people": [
            {k: v for k, v in p.items() if k != "name"} for p in shot_map["people"]]})
    if shot_map:
        done["shots"] = sum(1 for s in shot_map["shots"] if s["kind"] == "shot")
        done["people"] = [p["id"] for p in shot_map.get("people", [])]
        done["body"] = shot_map.get("body")

    turns_path, prints_path = d / "turns.json", d / "voice_prints.npz"
    if wanted("voices") and shot_map and stale("voices", turns_path):
        log("voices: who is speaking when")
        centres, vectors, level = voices.window_vectors(video, str(d / "voices.npz"))
        speech = voices.speech_mask(level)
        prints, report = voices.voice_prints(shot_map["shots"], centres, vectors, speech)
        np.savez(prints_path, **prints)
        labels, mixed = voices.label_windows(vectors, speech, prints)
        _write(turns_path, {"report": report,
                            "turns": voices.turns(centres, labels, mixed)})
        redo.add("speakers")
    turns = _read(turns_path)

    words_path = project.words_path(cam.id)
    if wanted("transcript") and stale("transcript", words_path):
        state = (project.ingest_state or {}).get("state")
        if state == "running":
            log("transcript: an ingest is already running; run this again when it is done")
        else:
            from . import ingest
            log("transcript: transcribing the mix (the slow step)")
            ingest.start_ingest(project, language=project.language or None).done.wait()
        redo.update(["refine", "speakers"])
    have_words = words_path.exists()

    overlaps_path = d / "overlaps.json"
    if wanted("overlaps") and stale("overlaps", overlaps_path):
        log("overlaps: where two people speak at once")
        _write(overlaps_path, overlaps.detect(video))
        redo.add("refine")
    overlap_list = _read(overlaps_path, [])
    done["overlaps"] = len(overlap_list)

    refined_path = d / "overlaps.refined.json"
    if (wanted("refine") and have_words and prints_path.exists()
            and stale("refine", refined_path)):
        from caption_engine.transcriber import transcribe
        log("refine: separating and re-transcribing the longer overlaps")
        prints = dict(np.load(prints_path))
        language = project.language or None
        refined = overlaps.refine(video, overlap_list, prints,
                                  lambda p: transcribe(p, language=language),
                                  progress=lambda m: log("  " + m))
        _write(refined_path, refined)
        redo.add("speakers")
    refined = _read(refined_path, [])
    done["overlaps_separated"] = sum(1 for r in refined if r["accepted"])

    speakers_path = d / "speakers.words.json"
    if (wanted("speakers") and have_words and turns
            and stale("speakers", speakers_path)):
        log("speakers: giving each word to a speaker")
        words = load_words(str(words_path))
        speakers = voices.assign_words(words, turns["turns"])
        if any(r["accepted"] for r in refined):
            merged, speakers = overlaps.merge_words(words, speakers, refined)
            words = [Word(text=w["text"], start=w["start"], end=w["end"]) for w in merged]
            # The separated words become the master, the way a per-mic ingest's
            # merged words do; captions and search read the master.
            save_words(words, str(project.master_words_path))
        else:
            project.master_words_path.unlink(missing_ok=True)
        _write(speakers_path, speakers)
        done["words"] = len(words)
    if wanted("speakers") and have_words and speakers_path.exists():
        # Always rewritten: it is cheap, and it is where a name typed after the
        # first run reaches the transcript the planning session reads.
        speakers = _read(speakers_path, [])
        words = transcript.master_words(project)
        if len(words) == len(speakers):
            named = [names.get(s, s) for s in speakers]
            transcript.save_utterances(voices.speaker_utterances(words, named), project)

    if wanted("review") and shot_map:
        words_for_page = None
        if have_words and speakers_path.exists():
            speakers = _read(speakers_path, [])
            words = transcript.master_words(project)
            if len(words) == len(speakers):
                words_for_page = [{"text": w.text, "start": w.start, "end": w.end,
                                   "speaker": s} for w, s in zip(words, speakers)]
        out = review.build(shot_map, str(d / "review.html"), video, turns=turns,
                           title=project.name, words=words_for_page,
                           clips=clips_for_review(project),
                           overlaps=_overlaps_for_review(overlap_list, refined))
        done["review"] = out
        log(f"review: {out}")
    return done


def main(argv=None) -> None:
    import argparse
    ap = argparse.ArgumentParser(description="process one edited episode: cuts, "
                                 "people, speakers, transcript, review page")
    ap.add_argument("project_id")
    ap.add_argument("--proxy", default="", help="a 720p copy to read the picture from")
    ap.add_argument("--redo", default="", help="comma-separated steps to run again")
    ap.add_argument("--only", default="", help="comma-separated steps to run, nothing else")
    ap.add_argument("--name", action="append", default=[], metavar="p1=Name",
                    help="a person's real name, repeatable; kept in people.json")
    args = ap.parse_args(argv)
    project = Project.load(args.project_id)
    if project is None:
        raise SystemExit(f"no project {args.project_id!r}")
    if args.name:
        names = _read(project.dir / "people.json", {})
        for item in args.name:
            pid, _, name = item.partition("=")
            if name.strip():
                names[pid.strip()] = name.strip()
            else:
                names.pop(pid.strip(), None)
        _write(project.dir / "people.json", names)
    split = lambda s: [x.strip() for x in s.split(",") if x.strip()]
    for name in split(args.redo) + split(args.only):
        if name not in STEPS:
            raise SystemExit(f"unknown step {name!r}; steps are {', '.join(STEPS)}")
    result = run(project, proxy=args.proxy, redo=split(args.redo),
                 only=split(args.only) or None)
    print(json.dumps(result, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
