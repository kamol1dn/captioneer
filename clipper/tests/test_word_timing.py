"""Word timing on numbers and abbreviations, and the cuts that must not move.

Run: venv\\Scripts\\python.exe -m clipper.tests.test_word_timing

OTG EP25 (2026-10-23) shipped a reel whose cut after "PHP" kept only the "P":
the transcript ended the word 0.2 s before the speaker did. Measured against
the stems, every failure there was one of these, each pinned below:

* **Letterless tokens.** "2026." has no letters, so the aligner had no anchor
  and interpolated it into 0.05 s; the host took a second to say "twenty
  twenty-six". Aligned as spoken (``spoken``) it lands on the sound.
* **Letters that aren't the sounds.** "PHP" (decoded "pHB.") is three letters
  and three spoken letter names; aligned as written, its letters were
  squeezed onto the first two syllables.
* **An aligner deaf to the speech.** MMS heard nothing at all while a host said
  "twenty twenty-seven", already spelled out in words, and put the words 1.5 s
  late. English now aligns with the English wav2vec2 model.
* **A filler holding the next word's onset.** "AI" decoded as "[uh] I.": the
  filler's letters ran over the "A", and the "I" started 0.35 s late. A filler
  now ends at its first silence, and the word after it may start back to it.

And three that looked late but were right (a closure or a loudness step
inside the previous word is not a boundary): "particular, when", "again. The",
"seminar, we". They are pinned so a fix for the first kind can't break them.

The envelope tests need no model. The speech tests synthesise short phrases
with Windows' built-in synthesiser at run time (no audio is committed) and
align them with the real aligner; elsewhere they are skipped.
"""
import os
import subprocess
import sys
import tempfile
import wave

import numpy as np

from caption_engine.transcriber.word import Word

_failures = []
_skipped = []


def check(cond, msg):
    if not cond:
        _failures.append(msg)
    return cond


def W(text, start, end):
    return Word(text=text, start=start, end=end, probability=1.0)


def _env(spans, total=4.0, floor=1e-4):
    """10 ms RMS envelope: ``floor`` everywhere, ``level`` over each span."""
    env = np.full(int(round(total / 0.01)), floor)
    for a, b, level in spans:
        env[int(round(a / 0.01)):int(round(b / 0.01))] = level
    return env


# ── spoken forms ─────────────────────────────────────────────────────────────

def test_tokens_are_aligned_as_said():
    from caption_engine.transcriber.spoken import spoken
    cases = {
        "2026.": "twenty twenty siks", "1.8": "one point eight", "tax.": "taks",
        "$110M": "one hundred and ten million dollars", "45": "forty five",
        "45%": "forty five percent", "M&A": "em and ay", "PHP": "pee aitch pee",
        "pHB.": "pee aitch bee", "AI": "ay eye", "1990s": "nineteen nineties",
        "3rd": "third", "B2B": "bee two bee", "VCs": "vee sees", "1,000": "one thousand",
        "2005": "two thousand and five", "£5bn": "five billion pounds",
    }
    for token, want in cases.items():
        got = spoken(token)
        check(got == want, f"{token!r} is said {want!r}, got {got!r}")


def test_split_tokens_are_read_in_context():
    """As EP25 decoded them: "A.I." -> "A" ".I.", "120,000" -> "120" ",000"."""
    from caption_engine.transcriber.verbatim_backend import _spellings
    got = _spellings(["of", "A", ".I.", "U", ".S.,", "120", ",000", "a", "[um]"])
    want = ["of", "ay", "eye", "you", "es", "one hundred and twenty", "thousand", "a", "um"]
    check(got == want, f"read in context: {got}")


def test_words_stay_words():
    from caption_engine.transcriber.spoken import spoken
    for token, want in {"seminar,": "seminar", "The": "the", "I.": "i", "A": "a",
                        "don't": "don't", "iPhone": "iphone", "PayPal": "paypal",
                        "twenty": "twenty", "seven.": "seven", "NASDAQ": "nasdaq",
                        "OK": "okay", "SaaS": "sass", "RIFT": "rift", "NEON.": "neon"}.items():
        got = spoken(token)
        check(got == want, f"{token!r} is aligned as the word {want!r}, got {got!r}")


def test_aligner_spelling():
    from caption_engine.transcriber.verbatim_backend import _aligner, _spell
    check(_spell("[uh]") == "uh", "a filler is aligned as its sound")
    check(_spell("2026.") == "twenty twenty siks", "a year is aligned as said")
    check(_spell("2026.", "de") == "2026.", "German tokens are left to the MMS romaniser")
    check(_aligner("en").__name__.endswith("en_align"), "English aligns with the English model")
    check(_aligner("de").__name__.endswith("mms_align"), "German stays on MMS")


def test_length_cap_counts_what_is_said():
    from caption_engine.transcriber.verbatim_backend import max_token_s, trim_overlong
    # "2026." has no letters; capped on them it was cut to 0.4 s (EP25: 0.96 s).
    check(max_token_s("2026.") >= 1.2, f"a year may last a second: {max_token_s('2026.')}")
    env = _env([(1.00, 1.15, 0.1), (1.22, 1.45, 0.1), (1.52, 1.96, 0.1)])
    words = [W("2026.", 1.00, 1.96)]
    check(trim_overlong(words, env) == 0 and words[0].end == 1.96,
          f"'twenty twenty six' is not trimmed: {words[0].end}")


# ── fillers ──────────────────────────────────────────────────────────────────

def test_filler_ends_at_its_silence():
    """EP25 2441.6: "AI" decoded "[uh] I."; CTC held the filler's "h" over the "A"."""
    from caption_engine.transcriber.verbatim_backend import refine_extents
    env = _env([(0.81, 1.56, 0.05), (1.64, 2.08, 0.1), (2.40, 2.66, 0.1)])
    words = [W("[uh]", 1.07, 1.77), W("I.", 1.95, 1.97), W("Trying", 2.31, 2.60)]
    refine_extents(words, env, [(0.0, 4.0)], last_char=[1.70, 1.95, 2.55])
    check(abs(words[0].end - 1.56) <= 0.011, f"the filler ends at its silence: {words[0].end}")
    check(abs(words[1].start - 1.64) <= 0.011,
          f"the word owns the sound after it, from 1.64: {words[1].start}")
    # Within the 0.4 s a one-letter token may last (``max_token_s``).
    check(abs(words[1].end - 2.08) <= 0.05, f"and ends with it: {words[1].end}")


def test_filler_drawl_before_its_letters():
    """EP25 host mic 1640.8 "so that [um]": a long "aaam" whose "m" alone was pinned."""
    from caption_engine.transcriber.verbatim_backend import refine_extents
    env = _env([(0.62, 0.76, 0.1), (0.76, 0.90, 0.1), (0.90, 1.88, 0.06), (2.06, 2.20, 0.1)])
    words = [W("so", 0.64, 0.74), W("that", 0.76, 0.88), W("[um]", 1.52, 1.62),
             W("on", 2.14, 2.18)]
    refine_extents(words, env, [(0.0, 4.0)], last_char=[0.72, 0.86, 1.58, 2.16])
    check(abs(words[2].start - words[1].end) < 1e-6,
          f"no sounding gap before the filler ({words[1].end}, {words[2].start})")
    check(words[1].end <= 1.20, f"'that' doesn't take the drawl: {words[1].end}")
    check(abs(words[2].end - 1.88) <= 0.011, f"the filler ends with its sound: {words[2].end}")


def test_drawn_out_filler_still_reaches_its_end():
    from caption_engine.transcriber.verbatim_backend import refine_extents
    env = _env([(1.00, 2.10, 0.05), (2.40, 2.80, 0.1)])
    words = [W("[um]", 1.02, 1.12), W("so", 2.45, 2.70)]
    refine_extents(words, env, [(0.0, 4.0)], last_char=[1.08, 2.60])
    check(abs(words[0].end - 2.10) <= 0.011, f"'uhhhm' runs to 2.10: {words[0].end}")
    check(abs(words[1].start - 2.40) <= 0.011, f"'so' starts at its sound: {words[1].start}")


# ── boundaries that must not move ────────────────────────────────────────────

def test_stop_closure_is_not_a_boundary():
    """EP25 guest mic 868.4 "In particular, when": closures inside "particular"."""
    from caption_engine.transcriber.verbatim_backend import refine_extents
    env = _env([(0.34, 0.44, 0.1), (0.46, 0.50, 0.05), (0.54, 0.68, 0.1),
                (0.72, 0.90, 0.1), (0.90, 1.06, 0.08), (1.10, 1.30, 0.1)])
    words = [W("In", 0.36, 0.40), W("particular,", 0.46, 0.88), W("when", 0.92, 1.00),
             W("I", 1.04, 1.06), W("think", 1.10, 1.20)]
    refine_extents(words, env, [(0.0, 4.0)], last_char=[0.38, 0.86, 0.98, 1.04, 1.18])
    check(words[1].end >= 0.87, f"'particular,' keeps its last syllable: {words[1].end}")
    check(words[2].start >= 0.87, f"'when' doesn't start in the 't' closure: {words[2].start}")


def test_filler_rule_leaves_a_closure_alone():
    """EP25 host mic 2714.4 "[uh] again. The": a "g" closure inside "again"."""
    from caption_engine.transcriber.verbatim_backend import refine_extents
    env = _env([(0.11, 0.64, 0.03), (0.70, 0.78, 0.1), (0.78, 0.80, 0.01), (0.80, 0.94, 0.1),
                (0.95, 1.01, 0.08), (1.06, 1.30, 0.1)])
    words = [W("[uh]", 0.43, 0.47), W("again.", 0.75, 0.91), W("The", 0.95, 1.01),
             W("question", 1.05, 1.29)]
    refine_extents(words, env, [(0.0, 4.0)], last_char=[0.45, 0.89, 0.99, 1.27])
    check(abs(words[1].start - 0.70) <= 0.011, f"'again.' starts after the filler: {words[1].start}")
    check(words[2].start >= 0.93, f"'The' doesn't start in the 'g' closure: {words[2].start}")


def test_loudness_step_is_not_a_boundary():
    """EP25 host mic 214.9 "seminar, we": a soft "s" then louder vowels, no dip."""
    from caption_engine.transcriber.verbatim_backend import refine_extents
    env = _env([(0.86, 1.00, 0.02), (1.00, 1.36, 0.06), (1.36, 1.38, 0.04),
                (1.38, 1.68, 0.06)])
    words = [W("seminar,", 0.96, 1.30), W("we", 1.38, 1.44), W("are", 1.48, 1.54)]
    refine_extents(words, env, [(0.0, 4.0)], last_char=[1.28, 1.42, 1.52])
    check(abs(words[0].end - 1.36) <= 0.011 and abs(words[1].start - 1.36) <= 0.011,
          f"'we' starts at the dip after 'seminar', not at the step at 1.00 "
          f"({words[0].end}, {words[1].start})")


# ── synthesised speech through the real aligner ──────────────────────────────

# (what is said, how the recogniser wrote it); the second piece of each phrase
# is the token under test.
PHRASES = [
    [("by the end of", "by the end of"), ("twenty twenty six", "2026."),
     ("most of them are gone", "Most of them are gone.")],
    [("it is all built on", "It is all built on"), ("P. H. P.", "PHP."),
     ("these are already old", "These are already old.")],
    [("they raised", "They raised"), ("one hundred and ten million dollars", "$110M"),
     ("at a valuation of", "at a valuation of"), ("one point eight", "1.8"),
     ("billion", "billion.")],
    [("the", "The"), ("M and A", "M&A"), ("market is quiet", "market is quiet.")],
]


def _synthesise(texts):
    """16 kHz mono float32 speech per text from Windows' built-in synthesiser,
    or None where there is none."""
    if sys.platform != "win32":
        return None
    with tempfile.TemporaryDirectory() as d:
        paths = [os.path.join(d, f"{i}.wav") for i in range(len(texts))]
        lines = ["Add-Type -AssemblyName System.Speech",
                 "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer",
                 "$s.Rate = 1",
                 "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, "
                 "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, "
                 "[System.Speech.AudioFormat.AudioChannel]::Mono)"]
        for text, path in zip(texts, paths):
            lines += [f"$s.SetOutputToWaveFile('{path}', $f)", f"$s.Speak('{text}')"]
        lines.append("$s.Dispose()")
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                "; ".join(lines)], capture_output=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if r.returncode or not all(os.path.exists(p) for p in paths):
            return None
        out = []
        for p in paths:
            with wave.open(p) as w:
                out.append(np.frombuffer(w.readframes(w.getnframes()), np.int16)
                           .astype(np.float32) / 32768)
        return out


def _trim(x):
    """Drop the synthesiser's lead-in and tail silence."""
    hop = 160
    n = x.size // hop
    rms = np.sqrt((x[:n * hop].reshape(n, hop) ** 2).mean(1))
    loud = np.nonzero(rms > rms.max() * 0.03)[0]
    return x[max(0, loud[0] - 1) * hop:(loud[-1] + 2) * hop]


def _joined(pieces):
    """Pieces back to back with no pause, as connected speech runs; returns the
    signal and each piece's (start, end) in it."""
    rng = np.random.default_rng(0)
    lead = np.zeros(6400, np.float32)
    parts, spans, t = [lead], [], lead.size
    for p in pieces:
        parts.append(p)
        spans.append((t / 16000, (t + p.size) / 16000))
        t += p.size
    parts.append(np.zeros(6400, np.float32))
    sig = np.concatenate(parts)
    sig = sig + rng.normal(0, 3e-4, sig.size).astype(np.float32)   # room tone
    return sig, spans


def test_synthesised_numbers_and_abbreviations_cover_their_sound():
    from caption_engine.transcriber.verbatim_backend import retime_words

    texts = [said for phrase in PHRASES for said, _ in phrase]
    audio = _synthesise(texts)
    if audio is None:
        _skipped.append("no speech synthesiser here")
        return
    import torch
    device = "cuda" if torch.cuda.is_available() else "cpu"
    k = 0
    for phrase in PHRASES:
        pieces = [_trim(audio[k + i]) for i in range(len(phrase))]
        k += len(phrase)
        sig, spans = _joined(pieces)
        words, owner = [], []
        for pi, (_, written) in enumerate(phrase):
            for tok in written.split():
                words.append(W(tok, 0.0, sig.size / 16000))
                owner.append(pi)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "phrase.wav")
            with wave.open(path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes((np.clip(sig, -1, 1) * 32767).astype(np.int16).tobytes())
            timed = retime_words(path, words, language="en", device=device)
        timed.sort(key=lambda w: w.start)
        by_text = {}
        for w in timed:
            by_text.setdefault(w.text, w)
        for pi in range(1, len(phrase), 2):
            token = phrase[pi][1]
            t0, t1 = spans[pi]
            w = by_text[token]
            check(abs(w.start - t0) <= 0.08,
                  f"{token!r} starts with its sound at {t0:.2f}: {w.start:.2f}")
            check(t1 - 0.08 <= w.end <= t1 + 0.12,
                  f"{token!r} ends with its sound at {t1:.2f}: {w.end:.2f}")
            if pi + 1 < len(phrase):
                nxt = phrase[pi + 1][1].split()[0]
                check(by_text[nxt].start >= t1 - 0.08,
                      f"{nxt!r} starts after {token!r} ends at {t1:.2f}: "
                      f"{by_text[nxt].start:.2f}")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        before, skipped = len(_failures), len(_skipped)
        try:
            t()
        except Exception as e:               # noqa: BLE001
            _failures.append(f"{t.__name__} raised {e!r}")
        status = ("ok  " if len(_failures) == before else "FAIL")
        if len(_skipped) > skipped:
            status = "skip"
        print(f"  {status}  {t.__name__}")
    print()
    if _failures:
        print(f"{len(_failures)} failure(s):")
        for f in _failures:
            print("  -", f)
        sys.exit(1)
    print(f"all {len(tests)} tests passed" + (f" ({len(_skipped)} skipped)" if _skipped else ""))


if __name__ == "__main__":
    main()
