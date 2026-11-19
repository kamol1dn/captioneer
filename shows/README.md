# shows/

The client tier. Each show (a client's channel) gets a folder here with
everything that makes its output look like *that* show: caption presets,
graphics, fonts, transitions, long-form layouts, and the written rules for
editing it. The engine repo ignores everything in this folder except this
README. Each show is normally its own private git repo.

```
shows/
  _shared/fonts/          licensed faces several shows use
    graphics/             synced into graphics/public/fonts for Remotion
    <family>/             offered to the caption renderer
  <id>/
    show.json             reel dressing: graphics family, whooshes, outro (clipper/show.py);
                          "rules": {"min_shot_sec", "min_segment_sec", "card_hold": {"base_sec",
                          "per_word_sec", "min_sec"}} become validator warnings
    names.json            {"names": [{"right", "heard": [...], "ambiguous", "note"}]}: proper
                          nouns the ASR gets wrong; added to the caption prompt and flagged
    captions.json         {"group": "English", "presets": {name: CaptionStyle dict}}
    templates.json        {"templates": {...}}: the show's graphic templates
    graphics/index.ts     their Remotion components: export TEMPLATES (and COMPOSITIONS)
    fonts/                the show's own faces, laid out like _shared/fonts
    longform.json         long-form pane layouts (longform/, clipper/panels.py); a layout's
                          "limits": {template: {list prop: max}} and "checks":
                          {"reveal_lead_max_sec"} are what `clipper.panels lint` checks
    RULES.md              how this show is edited; read before working on it. Keep it short
                          and point to sibling files by job (LONGFORM.md, PACKAGING.md, ...)
```

Every file is optional. A show with no `graphics/` uses the engine's default
template family (`"graphics": "default"` in show.json).

Per-episode files (clipper projects, Skleyka scenes, long-form plans, renders)
live next to the episode's Premiere project, not here.

Set `CAPTIONEER_SHOWS` to keep this folder somewhere else.
