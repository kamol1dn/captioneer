"""The moments considered for clips, and why each was or wasn't cut.

Picking is the part of an edit that leaves no trace. The EDL records the clips
that were chosen; the six that were weighed and dropped, the ranking that put a
news story ahead of a better-argued evergreen point, and the verdict "needs a
card saying what Stripe announced" all lived in one session's context and went
with it. A second pass, a re-cut after client notes, or the long-form graphics
pass then starts from nothing.

``candidates.json`` sits beside the EDL and holds that reasoning. It is a
separate file on purpose: the EDL is read by other tools (the XML compiler, an
external renderer's importer) that should never have to step over it.

A candidate::

    {"id": "k03", "start": 812.4, "end": 871.0,
     "title": "Revolut gets its US bank charter",
     "kind": "news",                 # free text: news | guest | evergreen ...
     "status": "picked",             # picked | rejected | maybe
     "rank": 2,
     "what": "...", "why": "...", "point": "...",   # the standalone test
     "needs": "establishing: what the OCC is",       # visual context, if any
     "reason": "timely; stands alone with one card",
     "clip_id": "02"}                # the EDL clip it became

Only ``start``/``end`` are checked; the rest is the editor's own words.
"""
from pathlib import Path
from typing import List, Optional

from . import paths

STATUSES = ("picked", "rejected", "maybe")
FILE = "candidates.json"


def path_for(project) -> Path:
    return project.dir / FILE


def load(project) -> List[dict]:
    return list(paths.read_json(path_for(project), []) or [])


def validate(candidates: List[dict], master_duration: Optional[float] = None) -> List[str]:
    errors: List[str] = []
    seen = set()
    for n, c in enumerate(candidates):
        tag = f"candidate #{n + 1}" + (f" ({c.get('id')})" if c.get("id") else "")
        try:
            start, end = float(c["start"]), float(c["end"])
        except (KeyError, TypeError, ValueError):
            errors.append(f"{tag}: needs numeric start and end (master seconds)")
            continue
        if end <= start:
            errors.append(f"{tag}: ends at or before it starts")
        if master_duration and end > master_duration + 0.1:
            errors.append(f"{tag}: ends at {end:.1f}s, past the {master_duration:.1f}s source")
        if c.get("status") and c["status"] not in STATUSES:
            errors.append(f"{tag}: status {c['status']!r} is not one of {STATUSES}")
        if c.get("id"):
            if c["id"] in seen:
                errors.append(f"{tag}: duplicate id")
            seen.add(c["id"])
    return errors


def save(project, candidates: List[dict]) -> List[dict]:
    """Write the list, giving ids to entries that have none. Returns it."""
    used = {c["id"] for c in candidates if c.get("id")}
    n = 1
    out = []
    for c in candidates:
        c = dict(c)
        if not c.get("id"):
            while f"k{n:02d}" in used:
                n += 1
            c["id"] = f"k{n:02d}"
            used.add(c["id"])
        c.setdefault("status", "maybe")
        out.append(c)
    out.sort(key=lambda c: (c.get("rank") is None, c.get("rank") or 0, float(c["start"])))
    paths.write_json_atomic(path_for(project), out)
    return out


def summary(candidates: List[dict]) -> str:
    """One line per candidate, picked first: what a later session reads."""
    if not candidates:
        return "(no candidates saved)"
    order = {s: i for i, s in enumerate(STATUSES)}
    lines = []
    for c in sorted(candidates, key=lambda c: (order.get(c.get("status"), 9),
                                               c.get("rank") or 999, float(c["start"]))):
        m, s = divmod(float(c["start"]), 60)
        bits = [f"{c['id']}", f"{c.get('status', 'maybe'):8}", f"{int(m):02d}:{s:04.1f}",
                f"{float(c['end']) - float(c['start']):4.0f}s"]
        if c.get("kind"):
            bits.append(f"[{c['kind']}]")
        line = " ".join(bits) + f"  {c.get('title') or '(untitled)'}"
        if c.get("clip_id"):
            line += f"  -> clip {c['clip_id']}"
        for key in ("reason", "needs"):
            if c.get(key):
                line += f"\n      {key}: {c[key]}"
        lines.append(line)
    counts = {s: sum(1 for c in candidates if c.get("status") == s) for s in STATUSES}
    lines.append("")
    lines.append(", ".join(f"{v} {k}" for k, v in counts.items() if v))
    return "\n".join(lines)
