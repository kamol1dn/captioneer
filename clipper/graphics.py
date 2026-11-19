"""Rendered graphics for the b-roll pass: Remotion templates -> alpha ProRes.

The templates live in ``graphics/`` at the repo root, a small Node project (see
``graphics/templates.json`` for the list). This module is the Python side of the
seam: it checks props against that list, stages any image a prop points at,
works out the exact size, rate and frame count the file has to have, hands a
batch to ``graphics/render.mjs``, and attaches what comes back to the b-roll
entry it was rendered for.

Why the frame count comes from here and not from the caller: an overlay that is
a frame longer than its b-roll entry is silently trimmed by Premiere, and one a
frame shorter leaves a single-frame flash of nothing at the end. The entry's
length on the program timeline is already defined — by the same
round-then-accumulate rule the compiler uses for picture — so it is computed,
never passed in.
"""
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from caption_engine import shows as shows_root
from caption_engine.media import ffmpeg_bin

from .captions import program_ranges
from .edl import BRoll, Clip, EDL
from .timebase import Timebase

GRAPHICS_DIR = Path(__file__).resolve().parent.parent / "graphics"
MANIFEST_PATH = GRAPHICS_DIR / "templates.json"
# Images a prop points at are copied here so the renderer can serve them —
# headless Chrome cannot read an arbitrary path off disk.
STAGED_DIR = GRAPHICS_DIR / "public" / "_assets"
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif"}
_POSITIONS = ("top", "center", "bottom")


def manifest() -> Dict[str, dict]:
    """Every template: the engine's own, then each show's ``templates.json``.

    A show's entries are tagged with its id as ``show`` (the family they belong
    to); the engine's have none. Components for the show's entries come from
    its ``graphics/`` folder, synced into the bundle by ``sync-shows.mjs``.
    """
    out = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))["templates"]
    for sid, d in shows_root.each_json("templates.json"):
        for name, spec in d.get("templates", {}).items():
            if name in out:
                raise ValueError(f"template {name!r} in shows/{sid} is already "
                                 f"defined{' by ' + out[name]['show'] if out[name].get('show') else ' by the engine'}")
            out[name] = {**spec, "show": sid}
    return out


def for_show(show_id: str = "") -> Dict[str, dict]:
    """The templates one show may use: its graphics family, and nothing else.

    Two shows with two looks would otherwise hand an agent a menu of forty, half
    of them in the wrong brand, and a Gashtak reel wearing another show's chart
    is the kind of mistake nobody catches until it is published. A show whose
    ``graphics`` is "default" (or a project naming no show) gets the engine's
    own set; any other family is the templates that show's folder defines.
    """
    from . import show as show_mod
    family = show_mod.load(show_id).graphics if show_id else "default"
    if family in ("", "default"):
        return {name: spec for name, spec in manifest().items() if not spec.get("show")}
    return {name: spec for name, spec in manifest().items() if spec.get("show") == family}


def template_kind(template: str) -> str:
    """Where a template's file belongs.

    "overlay" sits on the picture, "footage" replaces it, "title" is the clip's
    hook and "outro" is the show's tail card — the last two are placed by their
    own tools, not on a b-roll entry, and saying so here is what lets
    ``plan_jobs`` reject them with a sentence that names the right tool.
    """
    spec = manifest()[template]
    if spec.get("placement"):
        return spec["placement"]
    return {"full": "footage", "title": "title"}.get(spec.get("frame"), "overlay")


def ensure_installed() -> None:
    if not (GRAPHICS_DIR / "node_modules" / "@remotion" / "renderer").exists():
        raise RuntimeError(
            f"the graphics renderer isn't installed — run `npm install` in "
            f"{GRAPHICS_DIR}")
    if shutil.which("node") is None:
        raise RuntimeError("node is not on PATH; the graphics renderer needs it")
    # Each show's components and fonts into the bundle. render.mjs does this
    # too, but Skleyka copies fonts out of public/fonts before it runs.
    proc = subprocess.run(["node", str(GRAPHICS_DIR / "sync-shows.mjs")], cwd=str(GRAPHICS_DIR),
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if proc.returncode:
        raise RuntimeError(f"syncing show graphics failed: {proc.stderr.strip()[-500:]}")


def check_props(template: str, props: dict) -> List[str]:
    """Problems with ``props`` for ``template``, empty when it will render.

    Unknown keys are errors rather than being ignored: a misspelt ``sufix`` would
    otherwise render a number with no unit and nothing would say why.
    """
    templates = manifest()
    spec = templates.get(template)
    if spec is None:
        return [f"unknown template {template!r} — one of: "
                f"{', '.join(sorted(templates))}"]
    errors = []
    unknown = sorted(set(props) - set(spec["props"]))
    if unknown:
        errors.append(f"{template}: unknown prop(s) {', '.join(unknown)} — "
                      f"allowed: {', '.join(spec['props'])}")
    for key in spec["required"]:
        if props.get(key) in (None, "", []):
            errors.append(f"{template}: {key!r} is required")
    if "position" in props and props["position"] not in _POSITIONS:
        errors.append(f"{template}: position must be one of {', '.join(_POSITIONS)}")
    for key in spec["image_props"]:
        p = props.get(key)
        if not p or str(p).startswith(("http://", "https://", "data:")):
            continue
        path = Path(p)
        if not path.is_file():
            errors.append(f"{template}: {key} {p!r} does not exist")
        elif path.suffix.lower() not in _IMAGE_EXTS:
            errors.append(f"{template}: {key} {p!r} is not an image "
                          f"({', '.join(sorted(_IMAGE_EXTS))})")
    return errors


def stage_images(template: str, props: dict, public_dir: Optional[Path] = None) -> dict:
    """Copy local image props into the renderer's public dir (or another
    project's ``public_dir``, under _assets/); return new props.

    Named by content hash, so staging the same screenshot twice is free and two
    different files called ``screenshot.png`` cannot collide.
    """
    out = dict(props)
    for key in manifest()[template]["image_props"]:
        p = props.get(key)
        if not p or str(p).startswith(("http://", "https://", "data:")):
            continue
        src = Path(p)
        digest = hashlib.sha1(src.read_bytes()).hexdigest()[:16]
        staged = Path(public_dir) / "_assets" if public_dir else STAGED_DIR
        staged.mkdir(parents=True, exist_ok=True)
        dest = staged / f"{digest}{src.suffix.lower()}"
        if not dest.exists():
            shutil.copyfile(src, dest)
        out[key] = f"_assets/{dest.name}"
    return out


def broll_frames(clip: Clip, tb: Timebase, b: BRoll) -> Tuple[int, int]:
    """(program_start_frame, frame_count) of a b-roll entry in the finished short.

    An entry may run across segment joins: its start and end each sit inside a
    kept segment, and its length is what plays between them on the short (the
    trimmed gaps don't count). Raises when either end is outside every kept
    segment — the validator rejects that shape anyway.
    """
    ranges = program_ranges(clip, tb)

    def at(t: float, end: bool):
        for m_start, m_end, p_start in ranges:
            inside = (m_start + 1e-9 < t <= m_end + 1e-9) if end else (m_start - 1e-9 <= t < m_end - 1e-9)
            if inside:
                return p_start + tb.to_frames(t) - tb.to_frames(m_start)
        return None

    start, end = at(b.start, False), at(b.end, True)
    if start is None or end is None or end <= start:
        raise ValueError(f"b-roll {b.id!r} ({b.start:.2f}-{b.end:.2f}) does not start and "
                         f"end inside kept segments of clip {clip.id!r}")
    return start, end - start


def program_frames(clip: Clip, tb: Timebase) -> int:
    """Length of the finished short in frames, by the compiler's own rule."""
    ranges = program_ranges(clip, tb)
    if not ranges:
        return 0
    m_start, m_end, p_start = ranges[-1]
    return p_start + tb.to_frames(m_end) - tb.to_frames(m_start)


def hook_frames(clip: Clip, tb: Timebase) -> int:
    """How long the clip's hook runs, in frames — never past the clip's end."""
    if not clip.hook:
        return 0
    return min(program_frames(clip, tb),
               tb.to_frames(float(clip.hook.get("seconds") or 0)))


def hook_conflicts(edl: EDL) -> List[str]:
    """Warnings for b-roll that starts while a clip's hook is still up.

    Legal — the hook has its own track — but two things landing in the first
    three seconds split the one moment the viewer gives the clip. A card that
    starts under the hook should wait for it to finish.
    """
    out = []
    for clip in edl.clips:
        n = hook_frames(clip, edl.timebase)
        if not n:
            continue
        for b in clip.broll:
            try:
                start, _ = broll_frames(clip, edl.timebase, b)
            except ValueError:
                continue
            if start < n:
                out.append(f"clip {clip.id}: {b.kind} {b.id!r} starts at "
                           f"{edl.timebase.to_seconds(start):.2f}s, under the hook "
                           f"(0-{edl.timebase.to_seconds(n):.2f}s) — start it after")
    return out


# Prop keys that hold a file, a URL or a setting rather than words on screen.
_NOT_TEXT_KEYS = {"image", "logo", "photo", "avatar", "src", "logos", "labelLogo",
                  "outletLogo", "orgLogo", "position", "align", "color", "accent",
                  "url", "logoKey", "style", "theme", "variant", "layout"}


def on_screen_text(props) -> List[str]:
    """The strings a rendered graphic puts in front of the viewer, in order.

    Every string in its props except the ones that are files, URLs or settings,
    with ``*emphasis*`` marks off. Numeric ``value`` props (a Stat's figure)
    come back as text.
    """
    out: List[str] = []

    def walk(v, key=None):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif key in _NOT_TEXT_KEYS:
            return
        elif isinstance(v, str):
            t = v.strip()
            if (not t or t.startswith(("http://", "https://", "#", "_assets/"))
                    or re.match(r"^[A-Za-z]:[\\/]", t) or t.startswith("/")
                    or re.fullmatch(r"[a-z]+\d+", t)):      # a slot key: "inline1"
                return
            out.append(" ".join(t.replace("*", " ").split()))
        elif key == "value" and isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append(f"{v:g}")

    walk(props or {})
    return out


def on_screen_words(props) -> int:
    """How many words a rendered graphic asks the viewer to read: a number is
    one word ("$177M"), punctuation on its own is none."""
    return sum(1 for t in on_screen_text(props) for w in t.split()
               if any(c.isalnum() for c in w))


def short_holds(edl: EDL, rules) -> List[str]:
    """Warnings for rendered cards that leave before they can be read.

    The show's rule (``clipper.show.Rules.card_hold``): a base plus so long per
    word, and never under a floor. OTG's came from a batch of reels whose cards
    "popup really fast, hard to fathom what is going on"; the fix was a sentence
    in RULES.md until this check. A show that sets no card rule gets nothing.
    The hook is left out: it is read in the scroll-or-stay window and has its
    own ceiling (``HOOK_MAX_SEC``).
    """
    if rules is None or not getattr(rules, "checks_cards", False):
        return []
    out = []
    fps = float(edl.timebase.fps)
    for clip in edl.clips:
        for b in clip.broll:
            if not b.graphic:
                continue
            try:
                _, frames = broll_frames(clip, edl.timebase, b)
            except ValueError:
                continue
            words = on_screen_words(b.graphic.get("props"))
            need = rules.card_hold(words)
            secs = frames / fps
            if secs < need - 0.05:
                out.append(f"clip {clip.id}: {b.graphic.get('template', b.kind)} "
                           f"{b.id!r} holds {secs:.1f}s for {words} word(s); this "
                           f"show wants {need:.1f}s — lengthen it or say less")
    return out


def stale_graphics(edl: EDL) -> List[str]:
    """Warnings for rendered graphics whose entry has since changed length.

    Moving an entry keeps its file, and a file rendered for 90 frames laid on a
    75-frame entry loses its exit animation to Premiere's trim — nothing errors,
    the graphic just cuts off hard.
    """
    out = []
    for clip in edl.clips:
        h = clip.hook or {}
        if h.get("source") and h.get("frames") != hook_frames(clip, edl.timebase):
            out.append(f"clip {clip.id}: hook was rendered for {h.get('frames')} "
                       f"frames but now runs {hook_frames(clip, edl.timebase)} — "
                       f"re-render it with render_hooks")
        for b in clip.broll:
            if not b.graphic or not b.source:
                continue
            try:
                _, frames = broll_frames(clip, edl.timebase, b)
            except ValueError:
                continue
            if frames != b.graphic.get("frames"):
                out.append(f"clip {clip.id}: graphic {b.id!r} was rendered for "
                           f"{b.graphic.get('frames')} frames but the entry is "
                           f"now {frames} — re-render it with render_graphics")
    return out


@dataclass
class Job:
    clip_id: str
    broll_id: str
    template: str
    props: dict           # as the caller gave them — what the EDL records
    render_props: dict    # with images staged — what the renderer sees
    frames: int
    program_start: int
    out: Path
    still: Path


def plan_jobs(edl: EDL, items: List[dict], out_dir: Path) -> Tuple[List[Job], List[str]]:
    """Resolve render requests against the EDL. Nothing is rendered here.

    Every item is checked before any rendering starts, so one bad prop in a
    batch of twelve fails in a second rather than after eleven renders.
    """
    jobs, errors = [], []
    for i, item in enumerate(items):
        tag = f"item #{i}"
        unknown = sorted(set(item) - {"clip_id", "broll_id", "template", "props"})
        if unknown:
            errors.append(f"{tag}: unknown field(s) {', '.join(unknown)}")
            continue
        clip = edl.clip(item.get("clip_id", ""))
        if clip is None:
            errors.append(f"{tag}: no clip {item.get('clip_id')!r}")
            continue
        b = next((x for x in clip.broll if x.id == item.get("broll_id")), None)
        if b is None:
            errors.append(f"{tag}: no b-roll {item.get('broll_id')!r} on clip "
                          f"{clip.id!r} — add it with add_broll first")
            continue
        template, props = item.get("template", ""), item.get("props") or {}
        problems = check_props(template, props)
        if problems:
            errors.extend(f"{tag}: {p}" for p in problems)
            continue
        # A card sits over the speaker, so it goes on the overlay track; a
        # full-screen frame replaces the picture, so it goes where footage does.
        # The other way round still renders, but lands on the wrong track — a
        # full-screen frame on overlay would hide any card meant to sit on it.
        want = template_kind(template)
        if want == "title":
            errors.append(f"{tag}: {template} is the clip's opening title — set "
                          f"it with set_clip_hook, not on a b-roll entry")
            continue
        if want == "outro":
            errors.append(f"{tag}: {template} is the show's tail card — it comes "
                          f"from the show config and is made by render_outro, "
                          f"not placed on a b-roll entry")
            continue
        if b.kind != want:
            errors.append(f"{tag}: {template} is a "
                          f"{'full-screen' if want == 'footage' else 'card'} "
                          f"template and renders onto a kind={want!r} entry; "
                          f"b-roll {b.id!r} is {b.kind!r}")
            continue
        try:
            p_start, frames = broll_frames(clip, edl.timebase, b)
        except ValueError as e:
            errors.append(f"{tag}: {e}")
            continue
        stem = f"{clip.id}_{b.id}"
        jobs.append(Job(clip_id=clip.id, broll_id=b.id, template=template,
                        props=props, render_props=stage_images(template, props),
                        frames=frames, program_start=p_start,
                        out=out_dir / f"{stem}.mov",
                        still=out_dir / f"{stem}.still.png"))
    return jobs, errors


def plan_hooks(edl: EDL, clip_ids: Optional[List[str]],
               out_dir: Path) -> Tuple[List[Job], List[str]]:
    """Render jobs for clip hooks: every clip with one, or just ``clip_ids``."""
    jobs, errors = [], []
    wanted = [c for c in edl.clips if clip_ids is None or c.id in clip_ids]
    if clip_ids:
        missing = sorted(set(clip_ids) - {c.id for c in wanted})
        errors.extend(f"no clip {cid!r}" for cid in missing)
    for clip in wanted:
        if not clip.hook:
            if clip_ids:
                errors.append(f"clip {clip.id}: no hook set — use set_clip_hook")
            continue
        template = clip.hook.get("template", "Hook")
        props = clip.hook.get("props") or {}
        problems = check_props(template, props)
        if problems:
            errors.extend(f"clip {clip.id}: {p}" for p in problems)
            continue
        n = hook_frames(clip, edl.timebase)
        if n <= 0:
            errors.append(f"clip {clip.id}: hook has no duration")
            continue
        jobs.append(Job(clip_id=clip.id, broll_id="hook", template=template,
                        props=props, render_props=stage_images(template, props),
                        frames=n, program_start=0,
                        out=out_dir / f"{clip.id}_hook.mov",
                        still=out_dir / f"{clip.id}_hook.still.png"))
    return jobs, errors


def plan_outro(edl: EDL, show, out_dir: Path) -> Tuple[List[Job], List[str]]:
    """The one render job for a show's tail card, shared by every clip.

    One file, not one per clip: the card says the same thing on every reel and
    runs for the same length, so rendering it per clip would be the same frames
    twelve times. It lands at ``outro.mov``, which is the name the compiler
    looks for.
    """
    o = getattr(show, "outro", None)
    if o is None or not o.template:
        return [], [f"show {show.id or 'none'!r} has no outro"]
    props = dict(o.props or {})
    if o.scrim:
        props.setdefault("scrim", o.scrim)
    problems = check_props(o.template, props)
    if problems:
        return [], [f"outro: {p}" for p in problems]
    if o.hold <= 0:
        return [], ["outro: hold is 0 frames"]
    return [Job(clip_id="", broll_id="outro", template=o.template, props=props,
                render_props=stage_images(o.template, props),
                frames=int(o.hold), program_start=0,
                out=out_dir / "outro.mov",
                still=out_dir / "outro.still.png")], []


def check_reel_frame(edl: EDL, allow_landscape: bool = False) -> None:
    """Refuse to render reel graphics into a landscape frame.

    A project made from the raw horizontal master copies its 3840x2160 into the
    EDL, and every card, hook and tail card then renders landscape without a
    word of complaint (OTG EP24, reels 11 and 14: a render pass each). Reel
    graphics are vertical by design — the safe zones in ``graphics/src/theme``
    are — so this is an error with a named way out rather than a warning.
    """
    w, h = edl.frame_size
    if w > h and not allow_landscape:
        raise ValueError(
            f"the EDL's frame is {w}x{h} (landscape), so these graphics would "
            f"render landscape. For vertical reels cut from a horizontal master, "
            f"fix it once with set_project_defaults(frame_size=[1440, 2560]) "
            f"(or the size your reels deliver at). Pass allow_landscape=True "
            f"only if a landscape graphic is really what you want.")


def render(jobs: List[Job], edl: EDL, timeout: float = 1800,
           allow_landscape: bool = False) -> List[dict]:
    """Render a batch through ``graphics/render.mjs``; one result per job."""
    check_reel_frame(edl, allow_landscape)
    ensure_installed()
    w, h = edl.frame_size
    spec = {"jobs": [{
        "template": j.template, "props": j.render_props,
        "width": w, "height": h, "fps": float(edl.timebase.fps),
        "frames": j.frames, "out": str(j.out), "still": str(j.still),
    } for j in jobs]}
    for j in jobs:
        j.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        spec_path = Path(tmp) / "jobs.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        proc = subprocess.run(
            ["node", str(GRAPHICS_DIR / "render.mjs"), str(spec_path)],
            cwd=GRAPHICS_DIR, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            shell=False)
    by_out = {}
    for line in proc.stdout.splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "out" in r:
            by_out[r["out"]] = r
    results = []
    for j in jobs:
        r = by_out.get(str(j.out))
        if r is None:
            tail = (proc.stderr or "").strip().splitlines()[-15:]
            r = {"ok": False, "error": "renderer exited before this job: "
                 + " | ".join(tail)}
        results.append(r)
    return results


def composite_check(still: Path, background: Optional[Path], out: Path,
                    frame_size: Tuple[int, int]) -> Path:
    """Lay a graphic's still over the picture it will sit on.

    A transparent PNG on its own says nothing about whether the graphic covers a
    face or fights the captions, which is most of what is worth checking. When
    the camera frame is not available the check falls back to mid grey, which
    at least shows the card against something.
    """
    w, h = frame_size
    ff = ffmpeg_bin("ffmpeg")
    if background and background.exists():
        bg = ["-i", str(background)]
        base = f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}[bg]"
    else:
        bg = ["-f", "lavfi", "-i", f"color=c=0x555555:s={w}x{h}"]
        base = "[0:v]null[bg]"
    subprocess.run(
        [ff, "-y", "-v", "error", *bg, "-i", str(still),
         "-filter_complex", f"{base};[bg][1:v]overlay=0:0,scale={w // 2}:{h // 2}",
         "-frames:v", "1", str(out)],
        check=True, capture_output=True)
    return out


def grab_program_frame(compiled, program_frame: int, out: Path) -> Optional[Path]:
    """The camera frame shown at ``program_frame`` of a compiled clip, or None.

    Approximate on purpose — it ignores punch-in scale — because it only has to
    show what is roughly underneath a graphic, not match picture to the pixel.
    """
    fps = float(compiled.timebase.fps)
    item = next((it for it in compiled.program_video()
                 if it.start <= program_frame < it.end), None)
    if item is None or not item.path or not Path(item.path).is_file():
        return None
    t = (item.in_ + program_frame - item.start) / fps
    try:
        subprocess.run(
            [ffmpeg_bin("ffmpeg"), "-y", "-v", "error", "-ss", f"{t:.3f}", "-i", item.path,
             "-frames:v", "1", str(out)],
            check=True, capture_output=True, timeout=60)
    except (subprocess.SubprocessError, OSError):
        return None
    return out if out.exists() else None
