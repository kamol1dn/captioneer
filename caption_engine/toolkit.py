"""Plain-function tool surface for agents, plus a CLI mirror.

``caption_engine.mcp_server`` wraps exactly these functions, so the whole
surface is testable from a shell with real tracebacks:

    python -m caption_engine.toolkit transcribe reel.mp4
    python -m caption_engine.toolkit align voice.wav --text-file script.txt
    python -m caption_engine.toolkit render voice.words.json -o captions.mov --preset reels_classic
    python -m caption_engine.toolkit research https://www.instagram.com/reel/XXXX/ -o research/

Every command prints one JSON object on stdout (logs go to stderr).
"""
import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from .transcriber import Word, save_words, load_words, transcribe
from .transcriber.device import resolve_device


def _words_path(media: str, out_json: Optional[str]) -> str:
    if out_json:
        return out_json
    p = Path(media)
    return str(p.with_name(f"{p.stem}.words.json"))


def summarize(words: List[Word], words_json: str) -> dict:
    return {
        "words_json": str(Path(words_json).resolve()),
        "word_count": len(words),
        "speech_start": round(words[0].start, 3) if words else None,
        "speech_end": round(words[-1].end, 3) if words else None,
        "text": " ".join(w.text for w in words),
    }


def transcribe_media(path: str, language: Optional[str] = "en",
                     model: str = "large-v3",
                     out_json: Optional[str] = None) -> dict:
    """Transcribe any audio/video to word-level timings (WhisperX aligned).
    Writes ``<stem>.words.json`` next to the input unless ``out_json`` is set."""
    words = transcribe(path, model_size=model, language=language, align=True)
    out = _words_path(path, out_json)
    save_words(words, out)
    return summarize(words, out)


def spoken_script(tokens: List[str]) -> tuple:
    """A script's tokens as an aligner can hear them, and the way back.

    The forced aligner only knows letters, so "$500" or "2026" has nothing in it
    to place and used to get a time interpolated from its neighbours. Each token
    is spelled the way it is said ("five hundred dollars", "twenty twenty six":
    ``transcriber.spoken``), the aligner places those words, and the span they
    cover is the token's. Returns ``(words, owner)``: the flat spoken words and,
    for each, the index of the token it came from. A token with no sound (a lone
    dash) owns no word.
    """
    from .transcriber.spoken import spoken_tokens

    words: List[str] = []
    owner: List[int] = []
    for i, said in enumerate(spoken_tokens(tokens)):
        for w in said.split():
            words.append(w)
            owner.append(i)
    return words, owner


def tokens_from_spoken(tokens: List[str], owner: List[int],
                       aligned: List[dict]) -> List[dict]:
    """Map aligned spoken words back onto the script's own tokens.

    A token starts where its first spoken word starts and ends where its last
    one ends; the score is their mean. ``aligned`` is 1:1 with ``owner``. Tokens
    left without a time (no sound, or the aligner placed none of their words)
    come back with ``start``/``end`` None, for the caller to interpolate.
    """
    out = [{"word": t, "start": None, "end": None, "score": None} for t in tokens]
    scores: dict = {}
    for a, i in zip(aligned, owner):
        if a.get("start") is None or a.get("end") is None:
            continue
        o = out[i]
        o["start"] = a["start"] if o["start"] is None else min(o["start"], a["start"])
        o["end"] = a["end"] if o["end"] is None else max(o["end"], a["end"])
        scores.setdefault(i, []).append(float(a.get("score") or 0.0))
    for i, vals in scores.items():
        out[i]["score"] = sum(vals) / len(vals)
    return out


def align_script(audio_path: str, text: str, language: str = "en",
                 out_json: Optional[str] = None) -> dict:
    """Force-align a *known* script to its audio: no speech recognition, so the
    words are exactly the script's words and nothing can be misheard. This is
    the right tool for TTS output or a voiceover read from a script.

    English numbers, symbols and abbreviations ("$500", "2026", "45%", "API")
    are aligned as they are said and timed from the sound; the words written
    back are the script's own. ``interpolated`` counts what still had no sound
    to anchor on (a lone dash; in other languages, any digit or symbol, since
    the spoken spellings are English only: spell numbers out there).
    """
    import whisperx
    from .transcriber.audio import load_audio, SAMPLE_RATE
    from .transcriber.whisperx_backend import _words_from_whisperx

    device = resolve_device("auto")
    audio = load_audio(audio_path)
    duration = len(audio) / SAMPLE_RATE
    tokens = text.split()
    script = " ".join(tokens)

    def run(script_text: str) -> List[dict]:
        result = whisperx.align(
            [{"text": script_text, "start": 0.0, "end": duration}],
            model, metadata, audio, device, return_char_alignments=False,
        )
        return [w for seg in result.get("segments", []) for w in seg.get("words", [])]

    model, metadata = whisperx.load_align_model(language_code=language, device=device)
    raw = None
    if (language or "").lower().startswith("en"):
        said, owner = spoken_script(tokens)
        if said:
            aligned = run(" ".join(said))
            # 1:1 with what was sent, or the mapping means nothing: fall back.
            if [str(a.get("word", "")) for a in aligned] == said:
                raw = tokens_from_spoken(tokens, owner, aligned)
    if raw is None:
        raw = run(script)
    interpolated = sum(1 for w in raw if w.get("start") is None)
    words = _words_from_whisperx(raw)

    out = _words_path(audio_path, out_json)
    save_words(words, out)
    return {**summarize(words, out), "audio_duration": round(duration, 3),
            "script_words": len(script.split()), "interpolated": interpolated}


def render_overlay(words_json: str, output_mov: str, preset: str = "reels_classic",
                   width: Optional[int] = None, height: Optional[int] = None,
                   fps: Optional[int] = None, duration: Optional[float] = None) -> dict:
    """Render word-by-word captions from a words.json to a transparent overlay
    using a caption preset: ProRes 4444 for .mov, VP9+alpha for .webm."""
    from . import engine, presets

    style = presets.get(preset)
    if width:
        style.width = width
    if height:
        style.height = height
    if fps:
        style.fps = fps
    out = engine.make_captions(words_json=words_json, output_mov=output_mov,
                               style=style, duration=duration)
    return {"output": str(Path(out).resolve()), "preset": preset,
            "size": f"{style.width}x{style.height}@{style.fps}"}


def list_presets() -> dict:
    from . import presets
    return {"presets": presets.names(), "groups": presets.groups()}


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m caption_engine.toolkit",
                                 description="Captioneer agent tools (JSON out)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("transcribe", help="media -> aligned words.json")
    t.add_argument("path")
    t.add_argument("--language", default="en", help="ISO code; 'auto' to detect")
    t.add_argument("--model", default="large-v3")
    t.add_argument("-j", "--json", dest="out_json")

    a = sub.add_parser("align", help="known script + audio -> words.json")
    a.add_argument("audio")
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--text")
    g.add_argument("--text-file")
    a.add_argument("--language", default="en")
    a.add_argument("-j", "--json", dest="out_json")

    r = sub.add_parser("render", help="words.json -> alpha ProRes .mov")
    r.add_argument("words_json")
    r.add_argument("-o", "--output", required=True)
    r.add_argument("--preset", default="reels_classic")
    r.add_argument("--width", type=int)
    r.add_argument("--height", type=int)
    r.add_argument("--fps", type=int)

    rs = sub.add_parser("research", help="URL or file -> cuts, frames, transcript, pacing report")
    rs.add_argument("source")
    rs.add_argument("-o", "--out", default="research")
    rs.add_argument("--language", default="en")
    rs.add_argument("--model", default="large-v3")
    rs.add_argument("--scene-threshold", type=float, default=0.3)
    rs.add_argument("--cookies-from-browser", default=None,
                    help="Passed to yt-dlp for sites that need a login (e.g. 'chrome')")

    sub.add_parser("presets", help="list caption presets")

    args = ap.parse_args(argv)
    real_stdout = sys.stdout
    sys.stdout = sys.stderr  # keep library chatter off the JSON channel
    try:
        if args.cmd == "transcribe":
            lang = None if args.language == "auto" else args.language
            res = transcribe_media(args.path, lang, args.model, args.out_json)
        elif args.cmd == "align":
            text = args.text if args.text is not None else Path(args.text_file).read_text(encoding="utf-8")
            res = align_script(args.audio, text, args.language, args.out_json)
        elif args.cmd == "render":
            res = render_overlay(args.words_json, args.output, args.preset,
                                 args.width, args.height, args.fps)
        elif args.cmd == "research":
            from .research import research_video
            res = research_video(args.source, args.out, args.language, args.model,
                                 args.scene_threshold, args.cookies_from_browser)
        else:
            res = list_presets()
    finally:
        sys.stdout = real_stdout
    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
