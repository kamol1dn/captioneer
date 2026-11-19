---
name: longform-panels
description: Make graphics for a long-form episode's layout panes (panel cards, page screenshots with marked phrases, headlines, names bar) and deliver them as one Premiere XML. Use when the user asks for long-form graphics, panels, "the long form pass", headlines or a names bar for a full episode. Not for reels (clip-episode, broll-pass) and not for a live Premiere timeline (skleyka-longform).
---

# Long-form panels

Graphics rendered at the size of a show's layout panes and laid on their own
tracks, from a JSON plan. The engine docs are short and current; this skill is
the order to read them in and the checks that exist so a mistake is caught
before a render.

## Read first

1. `shows/<show>/RULES.md`, then the show's long-form file it points to
   (`LONGFORM.md` or similar). That is where the client's taste is: how dense,
   which pane for which section, logos or type, what a panel may never do.
2. `longform/README.md`: the six steps of an episode (timings, screenshots,
   plan, preview, render and XML, text layers) with the exact commands.
3. `shows/<show>/longform.json`: the panes (`pane`, `size`, `track`) and what
   the tools check against (`limits`, `checks`).

Plans, shots, renders and build scripts live with the episode
(`<episode>/longform/`), never in this repo.

## The checks, in the order they save time

```
python -m clipper.panels lint plan.json      # no render: seconds
python -m clipper.panels stills plan.json    # one frame per panel, composited into the layout
python -m clipper.panels render plan.json
python -m clipper.panels xml plan_news.json plan_guests.json
```

- **`lint` first, and after every edit to a plan.** It reports a panel with
  more items than its pane holds (`layouts.<pane>.limits` in `longform.json`:
  past the pane's height a template just clips, with no error), a reveal panel
  that sits on a bare title longer than `checks.reveal_lead_max_sec`, a reveal
  cue that falls after the panel ends, a duplicate id and an unknown layout.
  Every other command prints the same warnings before it starts; none of them
  block.
- **`stills` and read every composite** in `panels/checks/`. The still is taken
  late in the panel, so it shows the finished state: it cannot show a slow
  opening, which is what `lint`'s reveal check is for.
- **A new limit goes in `longform.json`**, not in a note. When a template turns
  out to overflow a pane at N items, add `"<Template>": {"<list prop>": N-1}`
  under that layout's `limits`, and the next plan is checked against it.

## What the tool cannot see

- **Which pane a section uses.** It follows who is on camera in that section,
  and the plan does not know. Decide it per section from the timeline (count
  the video tracks with picture there), never from the last episode.
- **Whether a claim is true.** Check every name, number and logo on screen
  against its source page before rendering.
- **Retakes on an uncut timeline.** Put graphics on the last clean take only,
  and tell the user which ranges were skipped.

## Finding the words

`python -m longform.find WORDS.json "exact phrase"` gives a phrase's time; it
matches words as heard. When the episode already has a clipper project, its
transcript can be reused instead of transcribing again (the show's long-form
file says how the clocks map), and `semantic_search` on that project finds a
topic when you do not know the wording.
