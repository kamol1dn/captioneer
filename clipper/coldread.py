"""A clip exactly as a stranger meets it: what is heard and what is on screen.

"Every clip must stand alone" is the brief clips are picked against, and the one
check that was always self-graded: the session that read the whole hour decides
whether a clip needs the hour. It cannot un-know the setup that fell in the
trimmed gap. A reader given only this text can.

``cold_read`` packs each clip with nothing from around it — not the title (that
is upload copy, written by someone who knew the story), not the note, not the
neighbouring lines — and the three questions the brief asks. Hand the text to a
fresh reader (a subagent with no other context) and compare its answers with
what the clip was cut to say.
"""
from typing import Dict, List, Optional

from caption_engine.transcriber.word import Word, is_filler

from . import graphics as graphics_mod

QUESTIONS = (
    "Answer from this text alone, as someone who has never seen the show:\n"
    "1. What is being discussed? Name the company, person or event.\n"
    "2. Why does it matter?\n"
    "3. What is the key point?\n"
    "4. Is anything referred to as if you already knew it (a name with no "
    "introduction, \"this\", \"that deal\", \"as we said\")? Quote it.\n"
    "5. Would you keep watching after the first sentence? Why or why not?\n"
    "Say \"cannot tell\" wherever the text does not answer."
)


def _speaker_at(utterances, t: float) -> str:
    for u in utterances:
        if u.start - 1e-3 <= t <= u.end + 1e-3:
            return u.speaker or ""
    return ""


def _heard(master_words: List[Word], utterances, clip) -> List[str]:
    """The kept words, a line per speaker turn, ``//`` where the cut jumps."""
    lines: List[str] = []
    for n, seg in enumerate(sorted(clip.segments, key=lambda s: s.start)):
        if n:
            lines.append("  //")
        who, run = None, []
        for w in master_words:
            if w.start is None or w.end is None or is_filler(w.text):
                continue
            if w.end <= seg.start + 1e-9 or w.start >= seg.end - 1e-9:
                continue
            spk = _speaker_at(utterances, (w.start + w.end) / 2)
            if run and spk != who:
                lines.append(f"  {(who + ': ') if who else ''}{' '.join(run)}")
                run = []
            who = spk
            run.append((w.text or "").strip())
        if run:
            lines.append(f"  {(who + ': ') if who else ''}{' '.join(run)}")
    return lines


def _fmt(sec: float) -> str:
    m, s = divmod(max(0.0, sec), 60)
    return f"{int(m)}:{s:04.1f}"


def clip_text(master_words: List[Word], utterances, clip, tb,
              polished: Optional[List[Word]] = None) -> str:
    """One clip as a viewer gets it. ``polished`` (the saved caption words, in
    program time) replaces the raw transcript when it exists: its names are
    already spelled right, and it is literally what is on screen."""
    out = [f"## clip {clip.id}  ({_fmt(clip.duration)})"]
    hook = (clip.hook or {}).get("props") or {}
    if hook.get("text"):
        out.append(f"ON SCREEN at the start: \"{str(hook['text']).replace('*', '')}\"")
    out.append("HEARD:")
    if polished:
        # One line per sentence: caption line breaks are a layout decision.
        line: List[str] = []
        for w in polished:
            text = (w.text or "").strip()
            if not text:
                continue
            line.append(text)
            if text.rstrip("\"')”’")[-1:] in ".!?…":
                out.append("  " + " ".join(line))
                line = []
        if line:
            out.append("  " + " ".join(line))
    else:
        out.extend(_heard(master_words, utterances, clip))
    cards = []
    for b in clip.broll:
        if not b.graphic:
            continue
        text = graphics_mod.on_screen_text(b.graphic.get("props"))
        if not text:
            continue
        try:
            start, _ = graphics_mod.broll_frames(clip, tb, b)
            at = _fmt(tb.to_seconds(start))
        except ValueError:
            at = "?"
        cards.append((at, f"  {at}  {' / '.join(text)}"))
    if cards:
        out.append("ON SCREEN during the clip:")
        out.extend(line for _, line in cards)
    return "\n".join(out)


def cold_read(master_words: List[Word], utterances, clips, tb,
              polished: Optional[Dict[str, List[Word]]] = None) -> str:
    blocks = [clip_text(master_words, utterances, c, tb, (polished or {}).get(c.id))
              for c in clips]
    return "\n\n".join(blocks) + "\n\n" + QUESTIONS
