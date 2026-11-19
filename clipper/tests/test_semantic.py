"""Semantic search: everything around the model, which needs none to test.

The embedding model is 1.1 GB and its quality was measured on shipped clips
(the numbers are in ``clipper/semantic.py``; re-measure by ranking each clip's
title against its own episode). What can break silently lives outside it: a
window that drops the last utterance, an index that survives a re-time and
answers with stale times, and a keyword ranking of nothing dragging down a
query asked in another language.

Run: venv\\Scripts\\python.exe -m clipper.tests.test_semantic
"""
import sys

import numpy as np

from .. import semantic
from ..transcript import Utterance

_failures = []


def check(cond, msg):
    if not cond:
        _failures.append(msg)
    return cond


def U(i, start, end, text="x", speaker=""):
    return Utterance(index=i, start=start, end=end, text=text, speaker=speaker)


def _talk(n=30, each=4.0):
    return [U(i, i * each, i * each + each - 0.2, f"line {i}") for i in range(n)]


def test_windows_cover_every_utterance_and_overlap():
    utts = _talk()
    spans = semantic.windows(utts, 20.0)
    covered = set()
    for a, b in spans:
        covered.update(range(a, b + 1))
        check(utts[b].end - utts[a].start >= 19.0 or b == len(utts) - 1,
              f"window {a}-{b} is short")
    check(covered == set(range(len(utts))), "no utterance left out")
    check(spans[-1][1] == len(utts) - 1, "the last utterance is in the last window")
    check(all(spans[k + 1][0] <= spans[k][1] for k in range(len(spans) - 1)),
          "neighbours overlap, so a moment on an edge sits whole in one of them")
    check(all(spans[k + 1][0] > spans[k][0] for k in range(len(spans) - 1)),
          "and every window moves forward")


def test_windows_on_tiny_transcripts():
    check(semantic.windows([]) == [], "nothing in, nothing out")
    check(semantic.windows([U(0, 0, 3)]) == [(0, 0)], "one utterance is one window")


def test_window_text_drops_fillers():
    utts = [U(0, 0, 2, "asset [uh] class"), U(1, 2, 4, "[um] matters")]
    check(semantic.window_text(utts, (0, 1)) == "asset class matters",
          repr(semantic.window_text(utts, (0, 1))))


def test_signature_follows_text_and_timing():
    a = _talk(5)
    same = _talk(5)
    check(semantic.signature(a) == semantic.signature(same), "stable for the same transcript")
    same[2].text = "line two, corrected"
    check(semantic.signature(a) != semantic.signature(same), "a text fix invalidates")
    moved = _talk(5)
    moved[3].start += 0.05
    check(semantic.signature(a) != semantic.signature(moved), "so does a re-time")


def test_keyword_coverage():
    docs = ["Stripe bought Bridge for a billion", "the weather in Tashkent", ""]
    scores, coverage = semantic.keyword_scores("Stripe Bridge deal", docs)
    check(scores[0] > 0 and scores[1] == 0 and scores[2] == 0, f"scores {scores}")
    check(abs(coverage - 2 / 3) < 1e-6, f"two of three query words occur: {coverage}")
    _, none = semantic.keyword_scores("where they disagree about money",
                                      ["pul haqida bahslashishdi", "futbol"])
    check(none == 0.0, "an English question shares no word with Uzbek speech")


def test_fuse_ignores_keywords_without_coverage():
    sem = np.array([0.9, 0.5, 0.1])
    kw = np.array([0.0, 0.0, 5.0])          # only the worst semantic match has the word
    order = list(np.argsort(-semantic.fuse(sem, kw, coverage=0.2)))
    check(order == [0, 1, 2], f"low coverage: meaning alone decides, got {order}")
    fused = semantic.fuse(sem, kw, coverage=1.0)
    check(fused[2] > fused[1], "with coverage, the keyword match is lifted")
    plain = semantic.fuse(sem, np.zeros(3), coverage=1.0)
    check(list(np.argsort(-plain)) == [0, 1, 2], "zero keyword scores add nothing")


def main():
    print("\ntest_semantic")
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
