---
name: clip-episode
description: Cut short vertical clips from a long multicam episode using the clipper engine MCP — pick moments from the transcript, choose camera angles, snap cuts to silence, add word-level captions, and export FCP7 XML for Premiere. Use when the user wants to make shorts/reels from an episode, asks to "cut clips" or "find moments" from footage, or mentions the clipper engine, an EDL, or exporting a timeline to Premiere.
---

# Cutting shorts from a multicam episode

Turn a long multicam recording into a set of short vertical clips, decided from
the transcript and exported as a Premiere-importable timeline. You make the edit
decisions; Premiere does the rendering.

## Before you start

The user drops the episode's material in a folder (typically `for claude/`):
normally the vertical reels sequence as FCP7 XML plus the audio to transcribe
(see "From the timeline" below — the usual route now). The clipper
project is created as `clipper/` right beside that media, so the whole episode
folder stays self-contained.

The MCP server is `clipper-engine`. If its tools aren't available, the server
isn't connected — say so rather than falling back to shell commands.

## Two ways in: flat exports, or the episode timeline

**Flat exports** (above) are the original route: one vertical video per angle,
each covering the same range. Simple, but a two-hour episode means four ~14 GB
renders before anything can start.

**From the timeline** skips those entirely. The user exports *only* the audio
they want transcribed, plus the episode sequence as FCP7 XML (Premiere: File >
Export > Final Cut Pro XML). Each angle then takes its picture from a V-track of
that timeline. Ask which route this episode is using if it isn't obvious — a
`.xml` beside the media is the tell.

For the timeline route:

1. **`inspect_master_xml(xml_path)`** to list sequences, then
   `inspect_master_xml(xml_path, sequence)` for the tracks. Read off which
   V-track is which angle from the clipitem names, sources and coverage. Ask the
   user to confirm the mapping — the track names can be misleading (on the
   Rahimov episode, V3's clipitems read `otabek 2` while the nest they point at
   is named `rahimovv2`), and a swap here silently gives every clip the wrong
   secondary angle.
2. **`create_project(..., master_xml=..., master_sequence=...)`** with
   `{"id": "H1", "source_track": "V1", "speaker": "host"}` in place of the flat
   export. The transcription source (the mix) is still a normal `path` camera
   and stays the `primary_audio_camera`.

   **Give each angle a `path` as well when you plan to diarize** — the isolated
   mic that person is heard on. Picture still comes off the timeline; the file
   is what supplies that camera's loudness envelope and its own transcript. A
   track-backed angle with no `path` has no audio at all, so it can never be a
   speaker's mic and `diarize=True` rejects the run outright.
3. **Set the EDL's audio mode to `source_tracks`**, which reproduces the
   timeline's own audio bed under the cut — one reel track per master A-track,
   **including each clip's mute state**. Do not pin a single source: what the
   editor mixed is the *sum* of those tracks, and on a real episode the enhanced
   mix alone covered 17% of the timeline while the camera scratch tracks were
   muted wholesale. The exported mix is still what `verify_clip_audio` and
   `export_preview` listen to, so that check is unchanged.

**Premiere drops multicam items on FCP XML export — it does not flatten them.**
A timeline of multicam clips exports with completely empty video tracks and one
line in the translation-results log saying so. The fix is on the Premiere side:
flatten the multicams, or stack the angles as plain clips. `inspect_master_xml`
and `create_project` both raise with that explanation rather than producing reels
with no picture.

**Crossfades hide clips from a naive reader.** Premiere writes `-1` for whichever
edge of a clipitem a transition defines, and the real value is the other edge
plus the source length. Reading `-1` as "no position" drops *both halves of every
crossfade* — on one real lav track that was 112 of 333 clips, which plays back as
audio cutting in and out at random. The reader recovers those edges and
butt-joins the resulting overlap (the dissolve becomes a hard cut at its own
start); only a clip with `-1` at *both* ends is genuinely unplaceable.

Two things that survive the round trip and are worth knowing: **nested sequences**
(the nest carries its own frame size, and a reframe is often split between an
inner scale and an outer offset — so nests are passed through whole rather than
resolved down to their camera file), and **Basic Motion**, which is where
Premiere bakes the vertical crop. Auto Reframe itself does not translate; what
lands is a single static value, so an angle with *animated* reframing arrives
frozen. Worth one visual check per episode, not per clip.

## Which show is this?

Every client is a **show**: a folder `shows/<id>/` (outside the engine's git)
with its caption presets, graphics family, dressing and a `RULES.md` saying how
that client's episodes are edited. **Ask once, at the start, if the user hasn't
said which show, then read `shows/<id>/RULES.md` before anything else.** Its
"Project settings" table gives the `language`, `caption_preset` and `show` to
pass to `create_project`; never think about them again after that, every later
tool reads them off the project. `list_shows` lists what exists.

RULES.md is where the client's taste lives: how many clips, how fast the cuts,
how dense the graphics, whether reels open on a hook, and where the cut goes
next (see "Where the cut goes next" below). This skill is the mechanics. Where
the two disagree, RULES.md wins. The show's numbers are also data the tools
read, so you do not have to carry them:

- `show.json` `rules`: pacing floors and card reading time. `set_edl`,
  `validate_edl` and every graphics edit warn against them.
- `names.json`: proper nouns the ASR keeps getting wrong. They arrive inside
  the caption prompt, and `set_clip_captions` flags a known mishearing left in.

`language` is not cosmetic. `"uz"` routes transcription to the Kotib Uzbek
model with MMS forced alignment instead of the English verbatim model, selects
the Uzbek section of `prompts.txt` (the `o‘`/`g‘` orthography and
Russian-code-switch rules), and makes `verify_clip_audio` listen in Uzbek.
Leave it unset on an Uzbek episode and everything still "works", badly and
silently: a mediocre auto-detected transcript, English caption rules applied to
Uzbek text, and a verification report that is pure noise.

**Working on a project created earlier?** Check `get_project`: projects made
before these were tracked have `language: ""` and no preset, so they'd
auto-detect and render with the default preset. Fix with
`set_project_defaults(project_id, language, caption_preset, show)` rather than
re-creating or hand-editing `project.json`. It doesn't re-transcribe: if the
transcript itself was made under the wrong language, re-run `ingest`.

Nothing else in the pipeline is language-specific. Two caveats:
`check_segments`' dangling-word and filler heuristics are English word lists,
so on a non-English show only its punctuation and gap checks fire. It says so
in its own output; read the joins yourself there. And the outline's names and
numbers need capitals and digits, which Kotib's Uzbek has neither of: find
moments there with `semantic_search`.

## House defaults

Don't ask about these; just do them.

- **A combined mix** (`mix.mp3`, `enhanced audio.mp3`) usually sits beside the
  other exports. Register it as an extra source and make it
  `primary_audio_camera` — verification and previews listen to it. It is
  audio-only, so it is never an angle and never a diarization target. If the
  folder has none, build one by summing the per-speaker tracks rather than
  going without.
- **Ingest with `diarize=True`.** Each subject has their own mic, so per-speaker
  transcription gives attributed lines and survives crosstalk. The mix stays
  pinned as the audio; the camera mics supply the words.
- **Run the two checks before captioning**: `check_segments` (does it read?) then
  `verify_clip_audio` (does it sound right?). Both catch defects that are
  invisible in the EDL, and fixing a boundary after captioning costs the polish.
- **A `.vtt` from a previous captioneer run** may exist one folder up. It is the
  same audio on the same timeline, so it's an excellent cross-reference for
  exact word times and for ASR name errors — but never hand-write it into files
  the engine owns; let ingest produce its own transcript.

## Pipeline

**1. Create.** `create_project(name, cameras=[{id, path, label, speaker}],
primary_audio_camera, language, caption_preset)`

On the timeline route this is
`create_project(..., master_xml=..., master_sequence=...)` with
`{id, source_track, label, speaker}` for each angle — see the section above.

`language` and `caption_preset` come from the show table above and are stored on
the project — ingest, captions, rendering and verification all default to them,
so they're passed here and nowhere else. The call warns if `language` is empty.

**If any subject has more than one camera, set `speaker` on each of that
subject's cameras** (`{"id": "A2", "speaker": "host", ...}`) — otherwise the
engine treats the second angle as a second person. Ask if the camera labels are
ambiguous; two cameras named `host wide` and `host tight` are one speaker. Omit
`speaker` entirely for the normal one-camera-per-subject setup; it defaults to
the camera's own id.

Camera ids are short (`A`, `B`, `C`, or `A1`/`A2` for two angles on one person).
Labels describe the *shot* (`host tight`, `host wide`, `guest`); `speaker` is
what says they're the same person. **Read the warnings it returns.** Mismatched
frame rates, durations differing by >0.5s, or a non-zero start timecode all mean
the exports may not share a common t=0 — surface these to the user before going
further, because every downstream cut inherits the error. A multi-angle speaker
also warns, naming the mic that will be transcribed for that person; check it's
the good one and pass `transcribe: true` on a different angle if not.

**2. Ingest.** `ingest(project_id, model_size="large-v3", diarize=True)` then
poll `ingest_status`. Computes a loudness envelope for every camera and
transcribes at word level. Minutes on an hour of audio — tell the user it's
running rather than sitting silent. It uses the project's language; pass
`language=` only to correct a project created without one (it's saved back).

**English transcribes verbatim.** WhisperX deletes "um"/"uh" and folds their
duration into the words around them — the transcript shows a clean pause where
the speaker said "uhhh", and a cut placed in that pause lands mid-filler. It
also drops restarts ("it's been like… of… it's been like a bad attitude") and
then force-aligns the words it kept onto the audio of the ones it dropped:
on EP21 that put "a bad attitude" 1.1 s early. So English ingests go through
CrisperWhisper instead: fillers come back as `[uh]`/`[um]` tokens, restarts are
kept, and every word's start and end are measured from the audio. On a guest
stretch of EP21 that found 21 fillers in 580 words where WhisperX found none,
and trims placed from it came through intact 50/56 times against 43/56. It
runs ~5x realtime, so a three-mic hour is ~30-40 minutes. `backend="whisperx"`
forces the old path; Uzbek is unaffected.

**Prefer `diarize=True` when each camera carries its own subject's mic** (the
normal two-track setup here). It transcribes one mic per speaker and merges them
into one speaker-labelled timeline, so `get_transcript` returns `A:` / `B:` per
line instead of an energy guess, and two people talking at once survive as two
lines. It costs one Whisper pass per **speaker** and needs at least two of them —
two angles on one person are one speaker, and the extra angle is transcribed by
nobody. `ingest_status` reports the choice under `diarization.mics`.

Every mic hears the whole room, so each raw transcript also contains the other
speaker 20-40 dB down. That bleed is rejected per word against the energy
envelopes; `ingest_status` reports what survived under `diarization`, keyed by
speaker. **Read that report** — a speaker whose transcript is almost entirely
`dropped_as_bleed` means the mics aren't as isolated as assumed, and the labels
can't be trusted.

Leave `diarize` off for a single room mic, or when only a combined mix exists.
Then the transcript has no labels and the energy line is the speaker signal.

The combined mix is never a diarization target — it contains every voice at once
and would win every bleed comparison. It stays registered as an audio-only
source so it can still be pinned as the audio you hear.

**3. Read the episode.** `get_outline` first — one line per ~20s bucket, the
whole hour in ~5k tokens:

    10:40-11:00  guest  5utt  "But these outages happen to everyone..."  [Nubank, Figment]
    12:00-12:20  sam>guest  3utt  "How do you price that risk?"  [$40M | ?]

`a>b` is a handover inside the bucket (an exchange: where a question and its
answer live). The bracket holds the names and numbers said there and `?` when a
question is asked. Scan the brackets for stories: a company plus a figure plus a
handover is a candidate before you have read a word of it. On an Uzbek episode
the brackets are nearly empty (Kotib writes lower case and spells numbers out),
so lean on the next tool instead.

`semantic_search(project_id, "where they disagree about money")` jumps to a
moment by what it is about: the `k` best ~20 s stretches, best first. Ask it the
client's brief as questions ("a breaking news story with a number", "the guest
explains why the deal failed", "a strong opinion about regulation") rather than
paging the transcript, and ask in English even on an Uzbek episode. A hit is
where to read, not a cut. `search_transcript` is for an exact word or name.

Then `get_transcript(start, end)` on the promising stretches.

Never pull the full transcript in one call. It's capped server-side; if
`truncated` comes back, continue from `next_start`.

**Pick boundaries from `get_words`, not from utterance times.** An utterance
line gives its start and end only; any cut inside it was a guess, and a guess
lands in a word. `get_words(start, end)` shows every token with its onset,
fillers included, and every pause of 0.25 s or more:

    guest 2464.94-2479.98
      2464.94 everyone (0.46s) 2465.85 [uh] 2466.31 there 2466.59 is ...

A word ends where the next token or pause begins. Read a minute or two around
each join you're about to make, and prefer boundaries that have a pause after
the last kept word — a join between words that run together is the one most
likely to leave a sliver of the dropped word.

**4. Pick the clips.** What makes a good short:

- A complete thought — a question and its answer, a claim and its payoff. If a
  viewer needs the previous two minutes to follow it, it isn't a clip.
- A strong first line. The first 2 seconds decide whether anyone watches. Prefer
  starting on a question, a claim, or a number — not on "so", "yeah", "I mean".
- Ends on the point, not on trailing filler.
- 30–60s typically. Say so if a moment genuinely needs 90s.

Cut filler and dead air by using **multiple segments** for one clip rather than
one long take: keep 124.3–141.8 and 208.0–240.5, drop the tangent between. How
fine to trim is the show's call: a show that sets `rules.min_segment_sec` wants
a short filler left in rather than one more join, and `set_edl` warns when a
kept range or a shot falls under its floor.

**Save what you weighed, not only what you cut.** `set_candidates(project_id,
[...])` records every moment you considered: `{start, end, title, kind, status:
picked | rejected | maybe, rank, what, why, point, needs, reason, clip_id}`. The
EDL keeps the winners; this keeps the ranking and the six you dropped and why,
so a re-cut after client notes, or the next session, starts from your reasoning
instead of from the transcript. `get_candidates` reads it back: look there
first on an episode someone has already been through.

### Every clip must stand alone

Unless the show's RULES.md says otherwise, assume the viewer has never seen the
podcast: within the clip itself they must get *what is being discussed*, *why
it matters*, and *the key point*. A clip that leans on context from the episode
or a sibling clip has failed, however good the exchange is. Fewer clips is
better than padding the count with ones that need context; report the
shortfall. Clients add their own brief on top of this (one ranks timely news
ahead of evergreen points, for instance); it is in their RULES.md.

**You cannot grade this yourself.** You read the hour, so you know the setup
that fell in the trimmed gap. `cold_read(project_id)` returns each clip as a
stranger gets it (the words heard, the hook, the text of each card, nothing
else) with the brief's questions. Hand that text, and only that text, to a
fresh subagent and compare its answers with what you cut the clip to say. Where
it "cannot tell" what is being discussed, the clip needs its setup line back or
a card that supplies it. Run it once the EDL is settled, before the rundown.

Two ways to satisfy this, and the cut is only one of them:

1. **In the cut**: keep the *setup line* that names the company and the event,
   even when the punchy reaction alone would cut tighter.
2. **On top, in Premiere**: b-roll, a title card, or on-screen context supplies
   the same information without spending clip time on it. This keeps the cut
   tight and the hook early.

So a clip whose *audio* leans on prior context is not automatically rejected:
ask whether it can be established visually instead. What is not acceptable is
shipping it with neither. Flag which clips need that treatment when presenting
the rundown.

**5. Choose angles.** With `diarize=True` the transcript states the speaker
(`A:` / `B:`) — cut to whoever the line belongs to and skip the guesswork. Fall
back to the energy line (`A88 B09 C04`) for an unlabelled transcript: the
highest number is whoever's mic is hottest, so almost certainly who's talking.

**Those labels are speaker ids, and `camera_cuts` wants camera ids.** They're the
same string in the usual setup, where a camera is its own speaker — `A:` means cut
to `A`. When cameras are grouped they differ: the transcript says `host:` and the
energy line reads `host88 guest09`, but a cut must name one of that person's
cameras. `get_project`'s `speakers` map is the translation, and the first camera
listed for a person is their main angle. Writing `"camera": "host"` is rejected by
`set_edl` as an unknown camera — that's the validator catching it, not a bug.

Either way, **check every handover**. Missing a switch is the easiest mistake to
make on a long episode: scan each clip's lines for a speaker change and confirm
a `camera_cut` sits at it. A clip that never switches is fine when one person
narrates throughout — but verify that, don't assume it.

- Cut to whoever is speaking. A wide gap (`A88 B09`) means confident; a narrow
  one (`A51 B47`) means crosstalk — hold the current angle rather than flipping.
- Don't switch faster than ~2s, or the show's `rules.min_shot_sec` when it
  sets one (the validator names the number). Sub-0.5s shots get flagged as
  glitches whatever the show. A short shot between two other cameras is a quick
  reply and can be right; one that shares a camera with its neighbour is a
  trim's leftover, and the warning says which.
- A cut on the *incoming* speaker's first word reads better than one a beat late.
- Use `get_energy(start, end)` for a finer look when the utterance average is
  ambiguous. It reports per camera; `by_speaker=True` asks who is talking
  instead of which angle is hottest.

### When a speaker has two cameras

`get_project` returns `speakers` as `{person: [camera ids]}`. A person with two
entries has a second angle on the same voice — a tight and a wide, say — and it
exists to hide jump cuts.

A jump cut is what a *same-camera* join with a gap in the source leaves behind:
filler removed from one continuous take, so the head teleports between identical
framings. Two ways to hide it, and they are not interchangeable:

- **The punch** (automatic, nothing to do): the compiler alternates a ~4% zoom
  across those joins so consecutive framings differ. Right for rapid filler
  trims — a half-second of "um" removed, several times in a row.
- **The second angle** (a `camera_cut` you write): switch to that person's other
  camera at the join. Right for a bigger removal or a topic beat, where the
  reframe reads as intentional. An angle change resets the punch to 100%, since a
  different camera already hides the join — so don't try to stack them.

Keep it occasional. **At most one same-speaker angle change every ~8–10s**; more
often and it reads as a camera hunting for focus rather than an edit. If you
find yourself wanting one at every join, the punch is already handling those —
leave them alone.

Say which in `why`: `"hide jump cut — 6s tangent removed"` reads very differently
from `"handover to guest"`, and the user audits that field.

Grouping matters upstream too: two angles on one person must share a `speaker` at
`create_project`, or a diarized ingest transcribes both mics and every line that
person says lands in the master timeline **twice**.

**6. Snap the cuts.** Run every segment boundary through
`snap_to_silence(times, roles=[...], explain=True)` before saving — role `"in"`
for each segment start, `"out"` for each end. Cuts landing mid-word are the
single most audible flaw in an automated edit, and this is cheap insurance.

On a verbatim transcript it snaps to the boundary between tokens nearest each
time — never into a word or a filler, of any speaker — and onto a frame inside
that boundary: an out point keeps ~60 ms after its last word, an in point
~40 ms before its first. Read what it returns:

- `context` — the tokens either side (`"growth. ⟩|⟨ [uh]"`). Check it is the
  join you meant; a time a little off picks the neighbouring boundary.
- `note` — the words run together there with no pause. Listen to that join,
  or move it one word to where `get_words` shows a pause.
- `ok: False` — no boundary within `max_shift`; the time is inside a long word.

A segment should neither open nor close on a filler: drop the `[uh]` by ending
the previous segment before it and starting the next after it.
`find_silences(start, end)` still shows the energy view; on a WhisperX-era
project, `snap_to_silence` falls back to it.

Snapping only guarantees you didn't cut *through* a word — it can't tell you the
words you kept form a sentence. **`check_segments(project_id)` does that**, so
run it after `set_edl` and before captioning. It reports the text either side of
every join and flags:

- `orphan_open` — a segment opening on a fragment ("...policy letter. ⟩JOIN⟨ of
  25 US tech companies") because the words that started the clause fell in the
  trimmed gap.
- `orphan_close` — stopping on a dangling "And"/"as"/"The", so the audio trails
  off mid-thought even when the caption reads fine.
- `hook` / `empty_segment`.
- `cuts_word` / `filler_edge` (verbatim projects) — a boundary inside a word,
  or a segment opening or closing on `[uh]`/`[um]`. Both are always real; fix
  them before anything else.

It defaults to high-confidence findings; every deliberate trim technically
starts mid-clause, so showing everything buries the real breakages. Pass
`min_confidence="medium"` to see the rest. These are **warnings** — read the
context and decide. Fix by nudging the boundary and re-snapping; `get_words`
gives the exact word time to move to.

Do this *before* captioning: changing a boundary afterwards makes the clip stale
and costs the caption polish.

**Then hear it.** `verify_clip_audio(project_id)` renders each clip's audio,
transcribes it, and diffs it against the words the cut is supposed to contain.
`check_segments` reasons about the plan; this checks the result, and it catches
the class of defect that only exists once segments are concatenated:

- `clipped_word` — a planned word the render doesn't say, sitting on a boundary:
  the cut sliced it into a fragment, so the audio has a truncated syllable.
- `stutter` — a word heard twice because a boundary landed inside it.
- `extra_speech` — audio the plan didn't expect.

Read `mismatch` sceptically; ASR disagrees with itself on names and numbers, so
a lone substitution is usually the recogniser wavering, not the cut. It costs an
ffmpeg pass plus a Whisper pass per clip, so run it once the EDL is settled —
but do run it. On an Uzbek project it re-transcribes through Kotib (the
project's language again), which ignores `model_size` and so costs a full Uzbek
pass per clip — slower, but the alternative is a diff against a transcript in the wrong
language, which is worthless. Both defects it was built for shipped in ep12 and both read
perfectly in the EDL.

**7. Save the EDL.** `set_edl(project_id, edl)` — one EDL holds all the clips.

- `segments` — kept ranges in master seconds; the clip is their concatenation.
- `camera_cuts` — `{at, camera, why}` over the master timeline; the camera at
  time t is the last cut at or before t. Independent of segments, so you can
  retime one without redoing the other. `camera` is a **camera id** (`A2`), never
  a speaker name (`host`). Fill in `why` — it's how the user audits your
  reasoning.
- `audio.mode` — `source_tracks` on the timeline route (it reproduces the
  master's A-tracks, see above); `pinned` on the mix for flat exports. Never
  switch audio with the picture: every camera records the same room, so cutting
  audio at each visual switch produces an audible tonal jump.
- `broll` — placeholders with a `query` describing wanted footage. They export
  as timeline markers, not offline clips.

Rejected on errors (overlaps, out-of-range, unknown camera); warnings don't
block. If it rejects, fix and resubmit — don't work around the validator.

**8. Review with the user.** `preview_edl_text` gives a readable rundown — show
it and get agreement before rendering anything. `export_preview(clip_id)`
renders one clip with ffmpeg to actually watch (approximate: no b-roll, single
audio track).

**9. Captions.** Per clip:

- `get_clip_captions(project_id, clip_id)` returns the words **and** the
  project's own refinement prompt from `prompts.txt`.
- **Follow that prompt exactly.** It carries hand-tuned rules — capitalization,
  numbers as digits, Uzbek orthography (`o‘`/`g‘` vs `ma’no`), Russian
  code-switching in Cyrillic quotes, emoji appended to a word with no space and
  never as a standalone entry, `line_break` on the last word of each line. Don't
  substitute your own judgment for it.
- Do **not** change `start`/`end` except where the prompt allows (merging a
  spoken number, merging a split word).
- `set_clip_captions(project_id, clip_id, words)` — validated against clip
  duration.

Beyond the prompt's rules, fix what the ASR misheard: proper nouns are what a
viewer notices. The names a show's episodes keep getting wrong are its
`names.json`; they are already in the prompt you were handed, and
`set_clip_captions` returns `name_flags` for any known mishearing still in the
words. A flag is a question, never a replacement: an entry marked ambiguous
("VISA" heard for Wise, when Visa is a real company) is only ever a note. Add a
name to the file when a new one keeps coming back wrong. If a figure looks
mis-transcribed, leave it out of the caption rather than burning in a wrong
number.

Polish every clip first, then render them all at once with
`render_all_captions(project_id)` — the project's preset is used automatically
(the engine's neutral `reels_classic` if it somehow has none), so pass `preset=` only to override for a
one-off; `list_caption_presets` shows what else exists. One call instead of
fourteen, ~11s per 60s clip. Strip-sized by default, positioned by hand in
Premiere; don't pass `full_frame=True` unless asked.

`caption_status(project_id)` is the "what's left" view: which clips are
polished, rendered, or **stale** (the cut changed after captioning, so their
timings no longer match picture — re-polish and re-render those).

No audio export and no re-transcription: words come from the master transcript
remapped onto the clip's program time, frame-exact against picture.

**10. Export.** `export_xml(project_id)` writes one XML with every clip as its
own sequence. Tell the user: File > Import in Premiere.

### Where the cut goes next

Two finishing routes exist, and the show's RULES.md says which it uses:

- **Premiere** (this skill's default): `export_xml`, then the `broll-pass`
  skill, then the editor finishes by hand.
- **Rendered end to end**: a show whose reels are framed, graphiced and
  rendered by the sibling renderer (`reel-studio`, beside this repo; start at
  its `CLAUDE.md`) takes this EDL, its captions and its rendered graphics as
  input. Steps 1-9 are the same; the XML is optional there, and everything
  below about tracks and toggles describes the Premiere route only.

**Then stop, and offer the b-roll pass.** Graphics, footage and on-screen
context are a separate skill — `broll-pass` — run in a **fresh session** over
this finished EDL. The cut is decided by then, and dressing it reads better from
a context that meets the clips the way a viewer does rather than remembering why
each boundary sits where it does.

Mention it *at export time*, not later: it wants to run before the user imports,
because adding b-roll changes the timeline and needs a re-export. Once they have
imported and started editing by hand, a re-import lands a duplicate copy of every
sequence beside the work in progress.

**Leave that pass something to work from.** When a clip only stands alone with
visual help — the case flagged under "Every clip must stand alone" above — put
one line in that clip's `note` saying what is missing: `"needs establishing:
what Stripe announced"`. Not a b-roll plan; the second pass decides that. Just
the thing you knew and it would otherwise have to guess.

### What lands on the timeline

Each sequence is built so the editor can change decisions without a re-export:

```
V3   captions (rendered overlay, spans the clip)
V2   camera B — every shot, only B's shots enabled
V1   camera A — every shot, only A's shots enabled
A1…  pinned: the mix enabled, camera mics disabled as scratch
     source_tracks: one track per master A-track, mute state kept
```

- **Angle changes are a toggle.** Every shot exists on every camera track;
  exactly one is enabled. To flip an angle in Premiere, disable the live clip
  and enable its twin — no re-export. Stacked twins share program timing, so a
  toggle can never shift the edit or desync captions. This is also the cheap way
  to try a second angle on one speaker: toggle it, watch it, keep it or don't.
- **One video track per camera, then b-roll, then captions on top.** The layout
  above is a two-camera example, not fixed: the camera stack grows with the
  number of cameras and captions stay topmost, so three cameras push the caption
  track up accordingly. Only cameras that carry picture are stacked; an
  audio-only mix never gets a video track.
- **One source is one audio track.** A stereo file has a single source audio
  track carrying two channels — emitting one clipitem per channel puts the same
  stereo pair on two tracks, which reads as duplicated audio.
- **Jump cuts are punched automatically.** Dropping filler out of one continuous
  take leaves two shots with identical framing, so the speaker's head teleports.
  The compiler alternates a small zoom (`style.jump_cut_punch`, default 4%)
  across same-camera cuts that have a real gap in the source, which makes the
  cut read as a deliberate reframe. Contiguous joins and angle changes are left
  at 100% — a different camera already hides the join. Set it to 0 to disable,
  or raise it if the user wants the effect more visible. Where a speaker has a
  second camera you can hide the bigger joins with an angle change instead — see
  "When a speaker has two cameras" above.
- Changing an angle via toggle does **not** update the EDL. If the user wants
  the change recorded, edit `camera_cuts` and re-export.

### What hand-finishing tells us about the cut

The engine delivers the camera stack, captions and audio; graphics and b-roll go
on afterwards. Cataloguing what lands up there is the **b-roll pass**'s job — a
separate skill, run in a fresh session (see the handoff at step 10) — so the
detail lives with it rather than here. Two things it tells us that belong in
this pass, both load-bearing:

1. **The picture edit and the audio are hard cuts — no transitions anywhere on
   V1 or the audio tracks.** Don't add dissolves between camera shots or fades
   at audio splices; that is not the house style. Graphics *do* get dissolves —
   that is the other pass's business, not this one's.
2. Premiere-native effects (Lumetri, Gaussian Blur, Warp Stabilizer, synthetic
   Black Video) do **not** survive an FCP7 XML round trip. A re-exported
   reference will list them as "not translated" — that is expected and harmless,
   not a bug to chase.

## Gotchas

- **Recut after captioning means re-caption.** Polished words are stored in
  program time. If segments change afterward, `caption_status` flags the clip
  `stale` — re-polish and re-render, or captions will drift against picture.
- **Caption overlays are large** — ProRes 4444 with alpha, ~115 MB per 60s
  clip, so a 14-clip episode is ~1.6 GB. They live in `clipper/captions/` and
  Premiere links to them, so they must stay put while the project is live. They
  are regenerable, so old episodes' overlays can be deleted once exported.
- **Moving the episode folder** is fine — camera paths are relative. But the
  exported XML holds absolute paths, so re-run `export_xml` after a move.
- **Master seconds, always.** Everything in the EDL is on the original timeline,
  never program time. Program time is derived at compile.
- **Don't hand-edit files** the tools own. Use `set_edl` / `set_clip_captions`
  so validation runs.
- **Transcription can OOM on an 8 GB GPU.** `ingest` fails with `CUDA failed
  with error out of memory` when something else (Premiere, Media Encoder) holds
  VRAM. Energy envelopes are cached, so a re-run resumes at the transcription
  step. The batch size lives in `clipper/_transcribe_worker.py` (`--batch-size`,
  default 4); lower it further before suggesting the user close Premiere.
- **The MCP server holds the engine code in memory.** If you change anything
  under `clipper/`, the running `clipper-engine` tools keep the old behaviour
  until the server restarts. Verify with the CLI instead — `python -m clipper
  export-xml <project_id>` loads fresh code and takes the same path — and tell
  the user a restart is needed before the MCP tools match.

## Judgment

Propose a full set of clips and explain the picks briefly — don't ask which
moment to look at next for every clip. But do check in before the expensive or
hard-to-undo steps: starting ingest on a long episode, and exporting after the
user has reviewed the rundown.

If the transcript doesn't support the number of clips asked for, say so instead
of padding with weak moments.
