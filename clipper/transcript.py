"""Word[] -> utterances -> the compact text views an agent actually reads.

The reason this file exists at all is token budget. A 1-hour episode at ~150
wpm is ~9,000 words; the flat per-word JSON caption_engine already produces
would be several hundred KB and is not something to hand an agent as a first
move. Three views sit on top of the same utterance list, cheapest first:

* ``outline``      — one line per ~20s bucket. ~1 hour ≈ 3.5k tokens. The map.
* ``search``        — grep over utterance text, returns only the hits.
* ``get_transcript`` — the full text of a requested window, hard-capped.

There is exactly one utterance list per project, not one per camera — nothing
here merges several transcripts into a shared timeline. That works because the
transcribed source is expected to hear *everyone*: either a camera whose mic
picks up the whole room, or, when the cameras carry isolated per-subject mics, a
combined mix registered as an audio-only source and made primary.

Per-camera loudness at each utterance is the speaker-ID signal that would
otherwise need N transcripts or a diarization model. Isolated mics make that
signal sharper, not weaker — but the mix itself must stay out of the comparison,
since it contains every voice at once (see ``ingest.load_envelopes``).
"""
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from caption_engine.transcriber.word import Word

from . import energy as energy_mod
from . import paths

GAP_SPLIT_SEC = 0.6     # a pause this long ends an utterance
MAX_UTTERANCE_SEC = 12.0  # even without a pause, cap so one line doesn't run on

# A verbatim filler token and the space around it.
_FILLER_RUN = re.compile(r"\s*\[[a-z_]+\]\s*")


@dataclass
class Utterance:
    index: int
    start: float
    end: float
    text: str
    words: List[Word] = field(default_factory=list)
    # Set only when the transcript was built per-mic (see ``clipper.diarize``).
    # Empty means "unknown" — read the energy line instead.
    speaker: str = ""
    speaker_confidence: float = 0.0

    @property
    def duration(self) -> float:
        return self.end - self.start


def build_utterances(words: List[Word]) -> List[Utterance]:
    """Group words into utterances on timing gaps — the same idea as
    ``caption_engine.layout.builder.build_phrases``, but standalone (that one
    requires a ``CaptionStyle``) and coarser (transcript reading wants full
    sentences, not one-line reel captions)."""
    if not words:
        return []
    out: List[Utterance] = []
    bucket: List[Word] = [words[0]]
    for w in words[1:]:
        gap = w.start - bucket[-1].end
        span = w.end - bucket[0].start
        if gap > GAP_SPLIT_SEC or span > MAX_UTTERANCE_SEC:
            out.append(_utterance(len(out), bucket))
            bucket = [w]
        else:
            bucket.append(w)
    out.append(_utterance(len(out), bucket))
    return out


def _utterance(index: int, words: List[Word]) -> Utterance:
    return Utterance(index=index, start=words[0].start, end=words[-1].end,
                     text=" ".join(w.text for w in words).strip(), words=words)


# ── caching ──────────────────────────────────────────────────────────────────

def utterances_path(project) -> Path:
    return project.dir / "transcript.utterances.json"


def master_words(project) -> List[Word]:
    """The word list captions are cut from.

    A diarized ingest writes a merged, speaker-labelled master; otherwise the
    primary source's own transcript is the master. Everything downstream reads
    this rather than reaching for a camera's word file directly, so switching a
    project to per-mic transcription doesn't change any caller.
    """
    from caption_engine.transcriber.word import load_words

    merged = project.master_words_path
    if merged.exists():
        return load_words(str(merged))
    return load_words(str(project.words_path(project.primary_audio_camera)))


def speaker_words(project, utterances: List[Utterance]) -> Dict[str, List[Word]]:
    """Each labelled speaker's own transcript, from their own mic.

    A diarized master interleaves speakers wherever they overlap, so slicing it
    by one utterance's span would show a host's "yeah" inside the guest's
    sentence. Empty for a single-source project.
    """
    from caption_engine.transcriber.word import load_words

    out: Dict[str, List[Word]] = {}
    for spk in {u.speaker for u in utterances if u.speaker}:
        mic = project.transcription_mic(spk)
        path = project.words_path(mic) if mic else None
        if path is not None and path.exists():
            out[spk] = load_words(str(path))
    return out


def save_utterances(utterances: List[Utterance], project, path=None) -> None:
    """To the project's transcript, or to ``path`` (a re-time written aside)."""
    data = []
    for u in utterances:
        d = {"index": u.index, "start": u.start, "end": u.end, "text": u.text}
        if u.speaker:
            d["speaker"] = u.speaker
            d["speaker_confidence"] = u.speaker_confidence
        data.append(d)
    paths.write_json_atomic(path or utterances_path(project), data)


def load_utterances(project) -> List[Utterance]:
    data = paths.read_json(utterances_path(project), [])
    return [Utterance(index=d["index"], start=d["start"], end=d["end"],
                      text=d["text"], speaker=d.get("speaker", ""),
                      speaker_confidence=d.get("speaker_confidence", 0.0))
            for d in data]


# ── formatting ───────────────────────────────────────────────────────────────

def _fmt_t(t: float) -> str:
    m, s = divmod(max(0.0, t), 60)
    return f"{int(m):02d}:{s:04.1f}"


def energy_line(scores: Dict[str, int]) -> str:
    """``A88 B09 C04`` — hottest camera first, so the agent's eye lands on the
    likely speaker without scanning."""
    ordered = sorted(scores.items(), key=lambda kv: -kv[1])
    return " ".join(f"{cam}{score:02d}" for cam, score in ordered)


def format_transcript(utterances: List[Utterance],
                      envelopes: Dict[str, dict],
                      start: float = 0.0, end: Optional[float] = None,
                      max_chars: int = 8000) -> dict:
    """Render utterances in [start, end) as compact lines, capped at max_chars.

    Truncates on an utterance boundary and reports where the next call should
    resume — the pattern that keeps an hour-long transcript from ever needing
    to be read in one shot.
    """
    end = end if end is not None else float("inf")
    lines, used, truncated, next_start, last_end = [], 0, False, None, start
    for u in utterances:
        if u.end <= start or u.start >= end:
            continue
        # A per-mic transcript already knows the speaker; the energy line is the
        # fallback guess for a single-source transcript, not a second opinion.
        if u.speaker:
            who = f"{u.speaker}:"
        else:
            who = energy_line(
                energy_mod.speaker_scores(envelopes, u.start, u.end))
        line = f"#{u.index:04d} {_fmt_t(u.start)}-{_fmt_t(u.end)} {who} | {u.text}"
        if used + len(line) + 1 > max_chars and lines:
            truncated = True
            next_start = u.start
            break
        lines.append(line)
        used += len(line) + 1
        last_end = u.end
    return {
        "text": "\n".join(lines),
        "range_returned": [start, last_end if lines else start],
        "next_start": next_start,
        "truncated": truncated,
        "n_utterances": len(lines),
    }


# A sentence ends here; what follows is where a thought starts.
_SENT_END = re.compile(r"[.!?…][\"')\]]*\s+")
_NUMBER = re.compile(r"[$£€]?\d[\d,.]*(?:%|[kKmMbBtT]n?\b|x\b|st\b|nd\b|rd\b|th\b|s\b)?")
# Capitalised words that are grammar, not names.
_NOT_NAMES = {"I", "I'm", "I've", "I'll", "I'd", "OK", "Okay", "Yeah", "Yes", "No",
              "So", "And", "But", "The", "A", "An", "It", "It's", "We", "You",
              "They", "He", "She", "This", "That", "There", "What", "Why", "How",
              "When", "Where", "Who", "Which", "If", "Because", "Well", "Right",
              "Like", "Now", "Then", "Or", "In", "On", "At", "For", "To", "Of",
              "Is", "Are", "Do", "Does", "Did", "Can", "Could", "Would", "Should",
              "Let", "Let's", "My", "Our", "Your", "Their", "Its", "As", "Also",
              "Actually", "Basically", "Exactly", "Sure", "Thanks", "Thank",
              "Hello", "Hi", "Mhm", "Hmm", "Oh", "Um", "Uh", "Wow", "Not", "One",
              "Maybe", "Just", "Even", "Some", "Many", "Most", "All", "Every",
              "These", "Those", "Here", "From", "With", "By", "Was", "Were", "Have",
              "Has", "Had", "Will", "Be", "Been", "Absolutely", "Definitely",
              "Obviously", "Especially", "Whereas", "Whether", "While", "Since"}


def _tokens(text: str):
    """(word, opens a sentence) for each word, punctuation and possessive off."""
    opens = True
    for tok in _FILLER_RUN.sub(" ", text).split():
        w = re.sub(r"['’]s$", "", tok.strip(".,!?;:()[]\"…—–-"))
        if w:
            yield w, opens
        opens = bool(re.search(r"[.!?…][\"')\]]*$", tok))


def known_names(utterances: List[Utterance]) -> set:
    """Words the transcript capitalises in the middle of a sentence.

    A capital at a sentence start says nothing ("Cases of Nubank..."); one in
    the middle marks a name. Collected once over the whole transcript, so a name
    is still tagged where it happens to open a sentence ("Stripe did...").
    """
    names = set()
    for u in utterances:
        for w, opens in _tokens(u.text):
            if (not opens and len(w) > 1 and w[0].isupper()
                    and w not in _NOT_NAMES and not w[0].isdigit()):
                names.add(w)
    return names


def _signals(text: str, names_known: Optional[set] = None,
             max_names: int = 3, max_numbers: int = 2) -> Tuple[List[str], List[str], bool]:
    """(names, numbers, asks a question) said in a stretch of transcript.

    What a clip is usually built on: a company or a person, a figure, a
    question. Names come from ``known_names``, so a transcript written all in
    lower case (Kotib's Uzbek) yields none; numbers need digits, which Kotib
    does not write either. Both come back empty there rather than wrong.
    """
    clean = _FILLER_RUN.sub(" ", text)
    names: List[str] = []
    numbers: List[str] = []
    for m in _NUMBER.finditer(clean):
        n = m.group(0).rstrip(".,")
        if n and n not in numbers:
            numbers.append(n)
    for w, opens in _tokens(text):
        is_name = (w in names_known) if names_known is not None else (
            not opens and len(w) > 1 and w[0].isupper() and w not in _NOT_NAMES)
        if is_name and w not in names:
            names.append(w)
    return names[:max_names], numbers[:max_numbers], "?" in clean


def _snippet(text: str, limit: int = 60) -> str:
    """The stretch from its first sentence start, so it reads as a thought.

    Utterances split on pauses, not on sentences, so a bucket's first words are
    usually the tail of the last one ("tool went down from 4th to 7th...").
    Falls back to the opening words when no sentence starts inside.
    """
    clean = _FILLER_RUN.sub(" ", text).strip()
    m = _SENT_END.search(clean)
    if m and len(clean) - m.end() >= 20 and m.end() <= len(clean) * 0.6:
        clean = clean[m.end():]
    return clean if len(clean) <= limit else clean[:limit - 3].rstrip() + "..."


def build_outline(utterances: List[Utterance], envelopes: Dict[str, dict],
                  bucket_sec: float = 20.0,
                  start: float = 0.0, end: Optional[float] = None,
                  signals: bool = True) -> str:
    """One line per bucket: who talks, how many utterances, a snippet, and what
    the stretch is hung on.

        10:40-11:00  guest  5utt  "But these outages happen to everyone..."  [Nubank, Figment]
        12:00-12:20  sam>guest  3utt  "How do you price that risk?"  [$40M | ?]

    ``a>b`` is a handover inside the bucket, in the order they speak: an
    exchange, which is where a question-and-answer clip lives. The bracket
    holds up to three names and two numbers said there, and ``?`` when a
    question is asked. The snippet starts at the first sentence that begins in
    the bucket rather than at the tail of the previous one. ``signals=False``
    gives the bare line.

    Buckets with no speech collapse to a single ``silence`` line instead of one
    per empty bucket — a 20-minute Q&A pause shouldn't cost 60 outline lines.
    """
    if not utterances:
        return "(no transcript yet — run ingest)"
    end = end if end is not None else utterances[-1].end
    lines: List[str] = []
    t = start
    silence_run_start = None
    names_known = known_names(utterances) if signals else set()

    while t < end:
        b_end = min(t + bucket_sec, end)
        in_bucket = [u for u in utterances if u.start < b_end and u.end > t]
        if not in_bucket:
            if silence_run_start is None:
                silence_run_start = t
        else:
            if silence_run_start is not None:
                lines.append(f"{_fmt_t(silence_run_start)}-{_fmt_t(t)}  --  silence")
                silence_run_start = None
            # Text that belongs to this bucket: what starts in it. One long
            # utterance spilling over from the last bucket would otherwise be
            # every following line's snippet.
            own = [u for u in in_bucket if u.start >= t - 1e-6] or in_bucket
            labelled = [u.speaker for u in in_bucket if u.speaker]
            if labelled:
                order: List[str] = []
                for spk in labelled:
                    if spk not in order:
                        order.append(spk)
                # Whoever holds the most utterances leads when nobody hands over.
                dom = (">".join(order[:3]) if signals and len(order) > 1
                       else max(set(labelled), key=labelled.count))
            else:
                scores = energy_mod.speaker_scores(envelopes, t, b_end)
                dom = max(scores, key=scores.get) if scores else "?"
            text = " ".join(u.text for u in own)
            line = (f"{_fmt_t(t)}-{_fmt_t(b_end)}  {dom}  "
                    f"{len(in_bucket)}utt  \"{_snippet(text)}\"")
            if signals:
                names, numbers, asks = _signals(text, names_known)
                tags = " | ".join(x for x in (", ".join(names), ", ".join(numbers),
                                              "?" if asks else "") if x)
                if tags:
                    line += f"  [{tags}]"
            lines.append(line)
        t = b_end

    if silence_run_start is not None:
        lines.append(f"{_fmt_t(silence_run_start)}-{_fmt_t(end)}  --  silence")
    return "\n".join(lines)


def search(utterances: List[Utterance], query: str, regex: bool = False,
          max_hits: int = 30, context_sec: float = 4.0) -> List[dict]:
    """Find where something was said without reading the whole transcript.

    Matches with fillers taken out too, so "asset class" still finds a line
    that went "asset [uh] class".
    """
    pattern = re.compile(query if regex else re.escape(query), re.IGNORECASE)
    hits = []
    for u in utterances:
        if pattern.search(u.text) or pattern.search(_FILLER_RUN.sub(" ", u.text)):
            hits.append({"t": u.start, "index": u.index, "text": u.text})
            if len(hits) >= max_hits:
                break
    return hits


# ── word level ───────────────────────────────────────────────────────────────

PAUSE_SHOW_SEC = 0.25     # shorter gaps are just the space between words
_TOKENS_PER_LINE = 12


def format_words(words: List[Word], utterances: List[Utterance],
                 start: float, end: float, max_chars: int = 6000,
                 by_speaker: Optional[Dict[str, List[Word]]] = None) -> dict:
    """Every token in [start, end) with its onset, grouped by utterance.

    The utterance view is for finding a moment; this one is for cutting it —
    it shows the fillers, the pauses and the exact word times a boundary has to
    be placed between. ``by_speaker`` (speaker -> that speaker's own words) keeps
    overlapping speech attributed correctly on a diarized project; without it
    the merged master is sliced by utterance span.
    """
    lines: List[str] = []
    used, truncated, next_start = 0, False, None
    for u in utterances:
        if u.end <= start or u.start >= end:
            continue
        pool = (by_speaker or {}).get(u.speaker) or words
        toks = [w for w in pool
                if w.start >= u.start - 1e-3 and w.end <= u.end + 1e-3
                and w.end > start and w.start < end]
        if not toks:
            continue
        body: List[str] = []
        for i, w in enumerate(toks):
            if i:
                gap = w.start - toks[i - 1].end
                if gap >= PAUSE_SHOW_SEC:
                    body.append(f"({gap:.2f}s)")
            body.append(f"{w.start:.2f} {(w.text or '').strip()}")
        rows, row, n = [], [], 0
        for item in body:
            row.append(item)
            n += not item.startswith("(")
            if n >= _TOKENS_PER_LINE:
                rows.append(" ".join(row))
                row, n = [], 0
        if row:
            rows.append(" ".join(row))
        who = u.speaker or f"#{u.index:04d}"
        block = f"{who} {toks[0].start:.2f}-{toks[-1].end:.2f}\n  " + "\n  ".join(rows)
        if used + len(block) + 1 > max_chars and lines:
            truncated, next_start = True, u.start
            break
        lines.append(block)
        used += len(block) + 1
    return {"text": "\n".join(lines), "truncated": truncated,
            "next_start": next_start}
