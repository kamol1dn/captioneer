"""The picking side: the outline's signals, saved candidates, show names, the
cold read, and the lower-case transcript fix.

None of this cuts anything. It decides what an agent *sees* when it chooses
moments and what it leaves behind for the next session, which is where a
selection goes wrong quietly: a story hidden behind a bucket's first words, a
standalone verdict that only the session that read the episode could give, a
guest's name burnt in the way the recogniser heard it.

Run: venv\\Scripts\\python.exe -m clipper.tests.test_selection
"""
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from caption_engine.transcriber.word import Word

from .. import candidates, coldread, names
from ..edl import BRoll, Clip, Segment
from ..sanity import check_clip
from ..timebase import Timebase
from ..transcript import Utterance, _signals, _snippet, build_outline, known_names

_failures = []
TB = Timebase(30, ntsc=True)


def check(cond, msg):
    if not cond:
        _failures.append(msg)
    return cond


def U(i, start, end, text, speaker=""):
    return Utterance(index=i, start=start, end=end, text=text, speaker=speaker)


def W(text, start, end):
    return Word(text=text, start=start, end=end)


# ── outline ──────────────────────────────────────────────────────────────────

def test_names_are_mid_sentence_capitals_wherever_they_occur():
    utts = [U(0, 0, 5, "Cases like this matter. We saw it at Nubank last year."),
            U(1, 5, 9, "Nubank fixed it. Programs were paused.")]
    known = known_names(utts)
    check(known == {"Nubank"}, f"only the name: {known}")
    got, _, _ = _signals(utts[1].text, known)
    check(got == ["Nubank"], f"tagged at a sentence start too: {got}")


def test_numbers_and_questions():
    _, numbers, asks = _signals("They raised $177M in 2026, up 45%. Why now?", set())
    check(numbers == ["$177M", "2026"], f"two numbers, in order: {numbers}")
    check(asks, "a question mark is a question")
    _, numbers, asks = _signals("nothing to see here.", set())
    check(numbers == [] and not asks, "plain talk has no signals")


def test_snippet_starts_at_a_sentence():
    s = _snippet("tool went down on the 7th. Customers at Range use both, so they stayed up.")
    check(s.startswith("Customers at Range"), f"got {s!r}")
    check(_snippet("no sentence boundary in this one at all") ==
          "no sentence boundary in this one at all", "falls back to the opening")
    check(_snippet("a [uh] filler [um] goes") == "a filler goes", "fillers are not text")


def test_outline_line_carries_handover_and_tags():
    utts = [U(0, 0, 8, "So how big is Stripe now?", "sam"),
            U(1, 9, 18, "It processed $1.4T last year, more than Adyen.", "guest"),
            U(2, 25, 30, "and that is the whole point.", "guest")]
    lines = build_outline(utts, {}, bucket_sec=20.0).split("\n")
    check("sam>guest" in lines[0], f"handover in speaking order: {lines[0]}")
    check("[Stripe, Adyen | $1.4T | ?]" in lines[0], f"tags: {lines[0]}")
    check(lines[1].count("[") == 0, f"an empty bucket has no bracket: {lines[1]}")
    bare = build_outline(utts, {}, bucket_sec=20.0, signals=False).split("\n")
    check("[" not in bare[0] and ">" not in bare[0],
          f"signals=False is the bare line: {bare[0]}")


def test_lowercase_transcript_yields_no_names():
    utts = [U(0, 0, 9, "bbc u britaniyaning eng iftixori, bilasiz. nega shunday?", "B")]
    line = build_outline(utts, {}, bucket_sec=20.0)
    check(line.endswith("[?]"), f"only the question survives: {line}")


# ── check_segments on a lower-case transcript ────────────────────────────────

def test_lowercase_join_is_not_a_fragment():
    # Sentence. //cut// sentence. In Kotib's lower case every opener is "lower".
    words = [W("hamma", 0.0, 0.4), W("yoqda", 0.5, 0.9), W("negativ.", 1.0, 1.5),
             W("o'tkazib", 5.0, 5.4), W("yuborilgan.", 5.5, 6.0),
             W("lekin", 9.0, 9.4), W("bir", 9.5, 9.8), W("kun.", 9.9, 10.3)]
    clip = Clip(id="c", segments=[Segment(0.0, 1.6), Segment(8.9, 10.4)])
    kinds = [i["kind"] for i in check_clip(words, clip)["issues"]
             if i["confidence"] == "high"]
    check("orphan_open" not in kinds, f"lower case is not a fragment: {kinds}")
    cased = [W("Everything", 0.0, 0.4), W("is", 0.5, 0.9), W("negative.", 1.0, 1.5),
             W("Skipped", 5.0, 5.4), W("entirely.", 5.5, 6.0),
             W("of", 9.0, 9.4), W("two", 9.5, 9.8), W("days.", 9.9, 10.3)]
    kinds = [i["kind"] for i in check_clip(cased, clip)["issues"]
             if i["confidence"] == "high"]
    check("orphan_open" in kinds, f"a real fragment still flags: {kinds}")


# ── names ────────────────────────────────────────────────────────────────────

NAMES = [{"right": "Otabek", "heard": ["Otome"], "ambiguous": False, "note": ""},
         {"right": "Andreessen Horowitz", "heard": ["Anderson Horowitz"],
          "ambiguous": False, "note": ""},
         {"right": "Wise", "heard": ["VISA"], "ambiguous": True,
          "note": "only in a story about Wise"}]


def test_no_names_leaves_the_prompt_alone():
    prompt = "RULES:\n- x\nTranscription JSON:\n[]\n"
    check(names.add_to_prompt(prompt, []) == prompt, "byte-identical without names")


def test_names_go_ahead_of_the_words():
    prompt = "RULES:\n- x\nTranscription JSON:\n[]\n"
    out = names.add_to_prompt(prompt, NAMES)
    check(out.index("Otabek") < out.index("Transcription JSON:"), "before the JSON")
    check(out.endswith("Transcription JSON:\n[]\n"), "the words are untouched")
    check('"Otome"' in out and "only in a story about Wise" in out, out)


def test_flags_mishearings_but_never_the_ambiguous_ones():
    texts = ["So", "Otome,", "what", "did", "Anderson", "Horowitz", "say", "about", "VISA?"]
    hits = names.flag(texts, NAMES)
    check([(h["index"], h["right"]) for h in hits] ==
          [(1, "Otabek"), (4, "Andreessen Horowitz")], f"got {hits}")
    check(names.flag(["Otabek", "said"], NAMES) == [], "a right name is not flagged")


# ── candidates ───────────────────────────────────────────────────────────────

def test_candidates_round_trip_with_ids_and_order():
    with tempfile.TemporaryDirectory() as tmp:
        project = SimpleNamespace(dir=Path(tmp))
        saved = candidates.save(project, [
            {"start": 300.0, "end": 350.0, "title": "evergreen point",
             "status": "rejected", "reason": "needs the previous two minutes"},
            {"start": 100.0, "end": 160.0, "title": "bank charter", "rank": 1,
             "status": "picked", "kind": "news", "clip_id": "01"}])
        check([c["id"] for c in saved] == ["k02", "k01"] or
              sorted(c["id"] for c in saved) == ["k01", "k02"], f"ids: {saved}")
        check(saved[0]["title"] == "bank charter", "ranked first")
        check(candidates.load(project) == saved, "reads back what it wrote")
        text = candidates.summary(saved)
        check("picked" in text.split("\n")[0] and "-> clip 01" in text, text)
        check("reason: needs the previous two minutes" in text, text)


def test_candidates_validation():
    errs = candidates.validate([{"start": 5, "end": 2}, {"title": "x"},
                                {"start": 1, "end": 900, "status": "nope"}], 600.0)
    check(len(errs) == 4, f"inverted, untimed, past the end, bad status: {errs}")
    check(candidates.validate([{"start": 1, "end": 2}], 600.0) == [], "minimal is fine")


# ── cold read ────────────────────────────────────────────────────────────────

def test_cold_read_gives_only_what_a_viewer_gets():
    words = [W("So", 9.0, 9.3), W("it's", 10.0, 10.3), W("aggressive", 10.4, 11.0),
             W("from", 11.1, 11.3), W("Stripe.", 11.4, 12.0), W("[uh]", 12.1, 12.4),
             W("Why?", 20.0, 20.5), W("Because", 21.0, 21.5), W("margins.", 21.6, 22.2)]
    utts = [U(0, 9.0, 12.4, "", "sam"), U(1, 20.0, 20.5, "", "otabek"),
            U(2, 21.0, 22.2, "", "sam")]
    card = BRoll(start=10.5, end=11.9, id="g1", kind="overlay",
                 graphic={"template": "Headline",
                          "props": {"headline": "Stripe buys *Bridge*",
                                    "logo": "D:/logos/stripe.png"}})
    clip = Clip(id="03", title="SECRET TITLE", note="SECRET NOTE",
                segments=[Segment(9.9, 12.5), Segment(19.9, 22.3)], broll=[card],
                hook={"props": {"text": "*$1.1B* for a stablecoin"}, "seconds": 3})
    text = coldread.cold_read(words, utts, [clip], TB)
    check("SECRET" not in text, "no title, no note")
    check("So" not in text.split("HEARD:")[1].split("\n")[1], "words outside the cut are gone")
    check("[uh]" not in text, "fillers are not heard as words")
    check("sam: it's aggressive from Stripe." in text, text)
    check("  //" in text and "otabek: Why?" in text, "the jump and the speaker turn show")
    check('"$1.1B for a stablecoin"' in text, "the hook, emphasis marks off")
    check("Stripe buys Bridge" in text and "stripe.png" not in text, "card text, not files")
    check("What is being discussed?" in text, "ends on the questions")


def test_cold_read_prefers_polished_captions():
    words = [W("raw", 10.0, 10.5)]
    polished = [W("Anthropic", 0.0, 0.5), W("filed.", 0.6, 1.0), W("Why?", 1.2, 1.6)]
    clip = Clip(id="01", segments=[Segment(9.9, 12.0)])
    text = coldread.cold_read(words, [], [clip], TB, {"01": polished})
    check("  Anthropic filed.\n  Why?" in text, f"a line per sentence: {text}")
    check("raw" not in text, "the raw transcript is replaced")


def main():
    print("\ntest_selection")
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
