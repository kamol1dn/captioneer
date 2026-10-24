"""Re-time a project's verbatim transcript instead of ingesting it again.

An alignment fix reaches a project transcribed before it without a second
Whisper pass: each transcribed mic's words keep their text and are re-aligned to
the same audio (``verbatim_backend.retime_words``), then a diarized project's
speakers are merged again exactly as ingest merges them. An EDL is in master
seconds, so it stays valid; captions already rendered for a clip need
rendering again to pick up the new times.

    python -m clipper retime <project>               # in place; originals kept
    python -m clipper retime <project> --out <dir>   # write the new files there

In place, each file it replaces is first copied to ``*.pre-retime.json`` (once:
a second run keeps the first original).
"""
import shutil
from pathlib import Path
from typing import Callable, Dict, List, Optional

from caption_engine.transcriber.word import Word, load_words, save_words

from . import transcript as transcript_mod
from .project import Project


def retime_project(project: Project, out_dir: Optional[str] = None,
                   cameras: Optional[List[str]] = None, device: str = "cuda",
                   say: Callable[[str], None] = print) -> Dict[str, dict]:
    """Re-align every verbatim-transcribed mic and rebuild the transcript.

    Returns, per camera, how many words there are and how many moved.
    """
    from caption_engine.transcriber.verbatim_backend import retime_words

    from .diarize import merge_per_mic, merged_words
    from .ingest import VERBATIM_MODEL, load_envelopes

    out = Path(out_dir) if out_dir else project.dir
    in_place = out.resolve() == project.dir.resolve()
    targets = [c for c in project.cameras
               if c.model == VERBATIM_MODEL and c.path
               and project.words_path(c.id).exists()
               and (not cameras or c.id in cameras)]
    if not targets:
        raise ValueError("no verbatim-transcribed cameras to re-time")

    def write(words: List[Word], src: Path, rel: str) -> None:
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if in_place:
            _backup(src)
        save_words(words, str(dst))

    report: Dict[str, dict] = {}
    retimed: Dict[str, List[Word]] = {}
    for cam in targets:
        src = project.words_path(cam.id)
        before = load_words(str(src))
        say(f"retiming {cam.id}: {len(before)} words")
        after = retime_words(cam.path, before, language=project.language or "en",
                             device=device, progress=say)
        write(after, src, f"cameras/{src.name}")
        retimed[cam.id] = after
        report[cam.id] = _moved(before, after)

    if project.master_words_path.exists():
        # Diarized: every speaker's mic goes back into the merge, re-timed or not.
        spoken = {}
        for spk in project.speakers:
            mic = project.transcription_mic(spk)
            if mic in retimed:
                spoken[spk] = retimed[mic]
            elif mic and project.words_path(mic).exists():
                spoken[spk] = load_words(str(project.words_path(mic)))
        utterances, merge = merge_per_mic(spoken, load_envelopes(project, by_speaker=True))
        write(merged_words(utterances), project.master_words_path,
              project.master_words_path.name)
        report["_merge"] = merge
    elif project.primary_audio_camera in retimed:
        utterances = transcript_mod.build_utterances(retimed[project.primary_audio_camera])
    else:
        return report
    upath = transcript_mod.utterances_path(project)
    if in_place:
        _backup(upath)
    transcript_mod.save_utterances(utterances, project, path=out / upath.name)
    return report


def _backup(path: Path) -> None:
    keep = path.with_name(path.name.replace(".json", ".pre-retime.json"))
    if path.exists() and not keep.exists():
        shutil.copy2(path, keep)


def _moved(before: List[Word], after: List[Word]) -> dict:
    """How far the re-timing moved each word's edges."""
    key = lambda w: (w.start, w.end)                          # noqa: E731
    pairs = [(a, b) for a, b in zip(sorted(before, key=key), sorted(after, key=key))
             if a.text == b.text]
    shift = [max(abs(a.start - b.start), abs(a.end - b.end)) for a, b in pairs]
    return {"words": len(after),
            "moved_over_50ms": sum(d > 0.05 for d in shift),
            "moved_over_200ms": sum(d > 0.2 for d in shift)}
