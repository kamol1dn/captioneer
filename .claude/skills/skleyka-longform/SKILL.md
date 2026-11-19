---
name: skleyka-longform
description: Dress a long-form episode inside the user's live Premiere timeline through the Skleyka bridge - read the multicam edit, transcribe it, and place graphics, sounds and baked cards on Skleyka's own tracks. Use when the user says "start" on a long-form episode that is open in Premiere, asks to place graphics on the timeline, or mentions Skleyka. Not for reels (clip-episode) and not for pane graphics delivered as XML (longform-panels).
---

# Long-form in a live Premiere timeline (Skleyka)

The user syncs, switches angles and trims in Premiere; Skleyka reads that edit
and works above it. The MCP server is `skleyka`. If its tools are missing, the
server is not connected: say so rather than reaching for Premiere another way.

## Read first, in this order

1. `shows/<show>/RULES.md`, then the show's own handoff and long-form graphics
   files it points to. The handoff is the step-by-step for an episode
   (transcribe, who said what, plan, **the user confirms**, craft, review); the
   graphics file is the house language (which kinds of graphic, how often, what
   a full-screen scene looks like). Nothing is placed before the user has said
   yes to the plan.
2. `skleyka/README.md`: how the bridge talks to Premiere, what Skleyka may
   touch, the rules learned by probing Premiere, and "Keep Premiere alive".

## The few rules that are about safety, not taste

- **`bridge_status` first.** It says whether Premiere is open on the episode
  and the bridge is running.
- **Skleyka writes only to its own lanes** (`SKL ...` tracks and clips) and to
  the multicam edit through `set_angle` / `move_switch`. Everything else is
  read-only. Anything destructive or experimental goes on a clone of the
  sequence, deleted afterwards.
- **Save and copy the project before a batch, and after it.** A scripted batch
  is not one undo step.
- **Never run `transcribe_program` and `analyze_frames` together**, and keep
  frame exports to a few dozen with pauses: they share the GPU with Premiere
  and it has wedged under that load.
- **A re-render gets a new file name.** Premiere locks media it uses; write
  `name_v2.mov` and `replace_overlay`.
- **An angle switch must never turn a trim into a jump**, and must not leave a
  sliver of the old angle: check the cut's edges with `read_timeline` first.

## Where things live

Engine code is this repo; everything an episode makes is in
`<episode>/skleyka/` (overlays, scenes, renders, samples, transcripts). A new
template or kit piece that will recur goes in the engine or the show's
`graphics/`; a one-off scene stays with its episode.
