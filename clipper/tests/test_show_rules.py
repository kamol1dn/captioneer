"""A show's numeric rules, held by validators instead of by memory.

Each check here replaces a sentence in a show's RULES.md that was written after
a re-render: cuts too fast to follow, cards gone before they were read, reel
graphics rendered landscape off a horizontal master, a panel with more points
than its pane holds, a reveal panel sitting on a bare title. What is pinned:
every one is a warning (the landscape render aside), and a show that sets no
rule validates exactly as before.

Run: venv\\Scripts\\python.exe -m clipper.tests.test_show_rules
"""
import sys

from ..edl import AudioPlan, BRoll, CameraCut, Clip, EDL, Segment, validate
from ..graphics import check_reel_frame, on_screen_words, short_holds
from ..panels import lint
from ..show import DEFAULT, Rules, parse
from ..timebase import Timebase

_failures = []


def check(cond, msg):
    if not cond:
        _failures.append(msg)
    return cond


OTG = {"rules": {"min_shot_sec": 2.5, "min_segment_sec": 3.0,
                 "card_hold": {"base_sec": 1.0, "per_word_sec": 0.35,
                               "min_sec": 2.5}}}


def _edl(segments, cuts=(), broll=(), size=(1440, 2560)):
    clip = Clip(id="c1", title="c1", segments=list(segments),
                camera_cuts=list(cuts), broll=list(broll))
    return EDL(timebase=Timebase(30, ntsc=True), frame_size=size,
               default_camera="A", clips=[clip],
               audio=AudioPlan(mode="pinned", pinned_camera="A"))


def _warnings(edl, rules=None):
    return validate(edl, ["A", "B"], 600.0, rules=rules)["warnings"]


def test_rules_parse_and_default_to_nothing():
    r = parse(OTG).rules
    check(r.min_shot_sec == 2.5 and r.min_segment_sec == 3.0, f"pacing: {r}")
    check(abs(r.card_hold(10) - 4.5) < 1e-9, f"10 words -> {r.card_hold(10)}")
    check(r.card_hold(1) == 2.5, "the floor holds for a one-word card")
    none = parse({"name": "x"}).rules
    check(none == Rules() and not none.checks_cards, "no block means no rules")
    check(DEFAULT.rules == Rules(), "the empty show has no rules")


def test_no_rules_changes_nothing():
    edl = _edl([Segment(10.0, 11.5), Segment(20.0, 30.0)])
    check(_warnings(edl) == _warnings(edl, Rules()),
          "an unset Rules must not add a warning")
    check(_warnings(edl) == [], f"1.5s is over the engine floor: {_warnings(edl)}")


def test_short_segment_warns_once():
    # A 1.5 s kept range is one segment and one shot: one warning, not two.
    edl = _edl([Segment(10.0, 11.5), Segment(20.0, 30.0)])
    w = _warnings(edl, parse(OTG).rules)
    check(len(w) == 1 and "under this show's 3s" in w[0], f"got {w}")


def test_short_shot_from_a_trim_vs_a_handover():
    rules = parse(OTG).rules
    # A (4s) | B (1s) | A (5s): a quick reply between two other shots.
    edl = _edl([Segment(10.0, 20.0)],
               cuts=[CameraCut(14.0, "B"), CameraCut(15.0, "A")])
    w = [x for x in _warnings(edl, rules) if "shot on cam" in x]
    check(len(w) == 1 and "handover" in w[0], f"handover: {w}")
    # A | A (2s after a camera cut that changes nothing): a trim's leftover.
    edl = _edl([Segment(10.0, 20.0)], cuts=[CameraCut(18.0, "A")])
    w = [x for x in _warnings(edl, rules) if "shot on cam" in x]
    check(len(w) == 1 and "trim" in w[0], f"trim: {w}")


def test_engine_glitch_floor_still_reported_as_a_glitch():
    edl = _edl([Segment(10.0, 20.0)],
               cuts=[CameraCut(14.0, "B"), CameraCut(14.3, "A")])
    w = [x for x in _warnings(edl, parse(OTG).rules) if "shot on cam" in x]
    check(len(w) == 1 and "glitch" in w[0], f"got {w}")


def test_on_screen_words_skips_files_and_settings():
    props = {"title": "*$177M* raised", "source": "Bloomberg",
             "logo": "D:/x/stripe.png", "image": "C:\\a\\b.png",
             "position": "bottom", "url": "https://x.com/a",
             "points": [{"text": "one two", "logo": {"src": "/p/q.svg"}},
                        {"text": "three"}],
             "value": 177, "decimals": 0}
    # $177M, raised, Bloomberg, one, two, three, and the numeric value.
    check(on_screen_words(props) == 7, f"counted {on_screen_words(props)}")
    check(on_screen_words(None) == 0, "no props, no words")


def test_card_too_short_to_read_warns():
    rules = parse(OTG).rules
    card = BRoll(start=12.0, end=14.0, id="g1", kind="overlay",
                 graphic={"template": "Explainer",
                          "props": {"title": "one two three four five six "
                                             "seven eight nine ten"}})
    w = short_holds(_edl([Segment(10.0, 30.0)], broll=[card]), rules)
    check(len(w) == 1 and "wants 4.5s" in w[0], f"got {w}")
    card.end = 16.6
    check(short_holds(_edl([Segment(10.0, 30.0)], broll=[card]), rules) == [],
          "4.6s for ten words is enough")


def test_card_rule_ignores_placeholders_and_unset_shows():
    card = BRoll(start=12.0, end=12.5, id="b1", kind="footage", query="x")
    edl = _edl([Segment(10.0, 30.0)], broll=[card])
    check(short_holds(edl, parse(OTG).rules) == [], "a placeholder has no words")
    card.graphic = {"template": "Punch", "props": {"text": "a b c d e f"}}
    check(short_holds(edl, Rules()) == [], "no card rule, no warning")
    check(short_holds(edl, None) == [], "no show, no warning")


def test_landscape_reel_frame_is_refused():
    edl = _edl([Segment(10.0, 30.0)], size=(3840, 2160))
    try:
        check_reel_frame(edl)
        check(False, "a 3840x2160 EDL must not render reel graphics")
    except ValueError as e:
        check("set_project_defaults" in str(e), f"says how to fix it: {e}")
    check_reel_frame(edl, allow_landscape=True)            # the override
    check_reel_frame(_edl([Segment(10.0, 30.0)]))          # portrait is fine


def _plan(items, limits=None, lead=6):
    lay = {"pane": (0, 0, 10, 10), "size": (10, 10), "track": 8}
    if limits:
        lay["limits"] = limits
    cfg = {"layouts": {"news": lay}}
    if lead:
        cfg["checks"] = {"reveal_lead_max_sec": lead}
    return {"_show": cfg, "items": items}


def test_panel_over_capacity_warns():
    item = {"id": "n01", "layout": "news", "start": 0, "end": 20,
            "template": "PPoints", "props": {"points": [1, 2, 3, 4]}}
    w = lint(_plan([item], limits={"PPoints": {"points": 3}}))
    check(len(w) == 1 and "holds 3" in w[0], f"got {w}")
    item["props"]["points"] = [1, 2, 3]
    check(lint(_plan([item], limits={"PPoints": {"points": 3}})) == [], "3 fits")
    item["props"]["points"] = [1, 2, 3, 4, 5]
    check(lint(_plan([item])) == [], "a show with no limits is not checked")


def test_reveal_panel_on_a_bare_title_warns():
    item = {"id": "n05", "layout": "news", "start": 100.0, "end": 140.0,
            "template": "PFlow", "props": {"steps": [1, 2]},
            "reveal_s": [None, 123.0, 130.0]}
    w = lint(_plan([item]))
    check(len(w) == 1 and "23.0s" in w[0] and "117.0" in w[0], f"got {w}")
    check(lint(_plan([item], lead=0)) == [], "no limit set, no warning")
    item["reveal_s"] = [104.0, 145.0]
    w = lint(_plan([item]))
    check(len(w) == 1 and "never show" in w[0], f"a cue past the end: {w}")


def test_lint_catches_plan_slips():
    a = {"id": "n01", "layout": "news", "start": 0, "end": 5, "template": "PStat"}
    b = {"id": "n01", "layout": "gest", "start": 9, "end": 5, "template": "PStat"}
    c = {"id": "n01", "layout": "news", "start": 6, "end": 9, "template": "PStat"}
    w = lint(_plan([a, b, c]))
    check(any("used twice on the news layout" in x for x in w), f"same id, same pane: {w}")
    check(any("two layouts" in x for x in w), f"same id, another pane: {w}")
    check(any("'gest'" in x for x in w), f"unknown layout: {w}")


def main():
    print("\ntest_show_rules")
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
