"""align_script: a known script's numbers are timed from their sound.

The aligner only knows letters, so "$500" used to have nothing to anchor on.
The script is spelled as it is said for alignment and the spans are mapped back
onto its own tokens. What is pinned here is that mapping, which needs no model:
every spoken word belongs to exactly one token, a token spans its words, and a
token with no sound is left for interpolation rather than given a made-up time.

Run: venv\\Scripts\\python.exe -m clipper.tests.test_align_script
"""
import sys

from caption_engine.toolkit import spoken_script, tokens_from_spoken

_failures = []


def check(cond, msg):
    if not cond:
        _failures.append(msg)
    return cond


def test_numbers_and_symbols_become_words_with_an_owner():
    tokens = ["We", "raised", "$500", "in", "2026."]
    said, owner = spoken_script(tokens)
    check(said == ["we", "raised", "five", "hundred", "dollars", "in",
                   "twenty", "twenty", "siks"], f"said {said}")
    check(owner == [0, 1, 2, 2, 2, 3, 4, 4, 4], f"owner {owner}")
    check(all(w.replace("'", "").isalpha() for w in said), "letters only")


def test_token_spans_its_spoken_words():
    tokens = ["raised", "$500", "in"]
    said, owner = spoken_script(tokens)
    aligned = [{"word": w, "start": 1.0 + 0.5 * k, "end": 1.4 + 0.5 * k, "score": 0.8}
               for k, w in enumerate(said)]
    out = tokens_from_spoken(tokens, owner, aligned)
    check([o["word"] for o in out] == tokens, "the script's own words come back")
    check(out[1]["start"] == 1.5 and out[1]["end"] == 2.9,
          f"$500 spans five..dollars: {out[1]}")
    check(abs(out[1]["score"] - 0.8) < 1e-9, "score is the mean of its words")


def test_soundless_and_unplaced_tokens_stay_untimed():
    tokens = ["yes", "—", "API"]
    said, owner = spoken_script(tokens)
    check(1 not in owner, f"a lone dash owns no spoken word: {owner}")
    aligned = [{"word": w, "start": None, "end": None} for w in said]
    aligned[0] = {"word": said[0], "start": 0.1, "end": 0.3, "score": 1.0}
    out = tokens_from_spoken(tokens, owner, aligned)
    check(out[0]["start"] == 0.1, "placed word keeps its time")
    check(out[1]["start"] is None and out[2]["start"] is None,
          "nothing invented for the dash or the unplaced abbreviation")


def main():
    print("\ntest_align_script")
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        before = len(_failures)
        try:
            t()
        except Exception as e:
            _failures.append(f"{t.__name__} raised {type(e).__name__}: {e}")
        print(f"  {'ok' if len(_failures) == before else 'FAIL':4}  {t.__name__}")
    print()
    if _failures:
        print(f"{len(_failures)} failure(s):")
        for f in _failures:
            print("  -", f)
        return 1
    print(f"all {len(tests)} tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
