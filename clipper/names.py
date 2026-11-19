"""A show's proper nouns, and the ways its ASR keeps getting them wrong.

A viewer forgives a soft cut before a misspelt guest. Every show collects the
same handful of offenders episode after episode, and until this file they lived
as a sentence in the show's RULES.md that each captioning session had to carry
in its head. ``shows/<id>/names.json`` holds them as data instead::

    {"names": [
      {"right": "Otabek", "heard": ["Otome"]},
      {"right": "Andreessen Horowitz", "heard": ["Anderson Horowitz"]},
      {"right": "Wise", "heard": ["VISA"], "ambiguous": true,
       "note": "only in a story about Wise; Visa is also a real company"}
    ]}

Two uses, both advisory:

* ``prompt_block`` adds the list to the caption-refinement prompt.
* ``flag`` reports caption words that still carry a known mishearing.

Nothing is ever replaced automatically: "VISA" is sometimes Visa. An entry
marked ``ambiguous`` goes in the prompt with its note and is never flagged. A
show with no file changes nothing: the prompt is byte for byte what it was.
"""
import re
from typing import List, Optional

from caption_engine import shows as shows_root

FILE = "names.json"


def load(show_id: str) -> List[dict]:
    """The show's entries, each ``{right, heard[], ambiguous, note}``; [] if none."""
    if not show_id:
        return []
    data = shows_root.read_json(show_id, FILE)
    out = []
    for e in (data or {}).get("names") or []:
        right = str(e.get("right") or "").strip()
        if not right:
            continue
        out.append({"right": right,
                    "heard": [str(h).strip() for h in e.get("heard") or [] if str(h).strip()],
                    "ambiguous": bool(e.get("ambiguous")),
                    "note": str(e.get("note") or "").strip()})
    return out


def prompt_block(names: List[dict]) -> str:
    """The lines appended to the refinement prompt; empty when there are none."""
    if not names:
        return ""
    lines = ["NAMES THIS SHOW'S TRANSCRIPTS GET WRONG (fix the spelling where the "
             "context fits; never change a word that is right as it stands):"]
    for e in names:
        line = f"- {e['right']}"
        if e["heard"]:
            line += " (often transcribed as " + ", ".join(f'"{h}"' for h in e["heard"]) + ")"
        if e["note"]:
            line += f": {e['note']}"
        lines.append(line)
    return "\n".join(lines)


def add_to_prompt(prompt: str, names: List[dict]) -> str:
    """``prompt`` with the names block ahead of the words; unchanged without names."""
    block = prompt_block(names)
    if not block:
        return prompt
    marker = "Transcription JSON:"
    i = prompt.rfind(marker)
    if i < 0:
        return prompt.rstrip("\n") + "\n\n" + block + "\n"
    return prompt[:i] + block + "\n\n" + prompt[i:]


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", s.lower().replace("’", "'").replace("'", "")).strip()


def flag(texts: List[str], names: List[dict]) -> List[dict]:
    """Known mishearings still present in a clip's caption words.

    ``texts`` is the words in order. A mishearing of several words ("Anderson
    Horowitz") matches across consecutive words. Returns ``{index, found,
    right}`` per hit, for a person to look at.
    """
    words = [_norm(t) for t in texts]
    hits: List[dict] = []
    for e in names:
        if e["ambiguous"]:
            continue
        for heard in e["heard"]:
            want = _norm(heard).split()
            if not want or _norm(heard) == _norm(e["right"]):
                continue
            n = len(want)
            for i in range(len(words) - n + 1):
                if words[i:i + n] == want:
                    hits.append({"index": i, "found": " ".join(texts[i:i + n]),
                                 "right": e["right"]})
    return sorted(hits, key=lambda h: h["index"])


def for_project(project) -> List[dict]:
    return load(getattr(project, "show_id", "") or "")


def refine(prompt: str, project) -> str:
    """The refinement prompt with this project's show names added."""
    return add_to_prompt(prompt, for_project(project))


def check(texts: List[str], project) -> Optional[List[str]]:
    """Warnings for a clip's saved captions, or None when there is nothing to say."""
    hits = flag(texts, for_project(project))
    if not hits:
        return None
    return [f"word {h['index'] + 1}: \"{h['found']}\" is a known mishearing of "
            f"\"{h['right']}\" on this show; check it" for h in hits]
