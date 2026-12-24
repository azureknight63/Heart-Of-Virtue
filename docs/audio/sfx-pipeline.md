# Sound effects pipeline

A second way to make sound effects for Heart of Virtue, ported from the developer's other game (Metal Clash).
Recipes in `data/sfx/` are rendered by `tools/audio/sfx_render.py` into a git-ignored audition folder; the developer
listens, picks one take per cue, and installs it into the game. Every rendered file has a provenance record, and a
licence gate stands in front of every recorded or AI-generated layer. Not legal advice.

It does not replace the existing synth: see [Coexistence with the legacy synth](#coexistence-with-the-legacy-synth).

## Status (2026-12-20)

- Built and tested. Nothing is installed into the game yet: the three pilot cues are audition candidates only.
- Enabled sources (developer's decision, 2026-12-24): own synth, Kenney CC0, Sonniss, Freesound and MOSS.
  Freesound still refuses every sample until an uploader is vetted; MOSS until its weights are pinned, and a cue
  with a MOSS layer does not ship before the public AI disclosure date is set.
- The level, peak, length and far-version numbers in `data/sfx/config.json` are carried over from Metal Clash
  (`tuning.json`, the `audio.sfx_*` keys) and are **unreviewed for Heart of Virtue**. Only the sample rate was
  changed (32 kHz to 44.1 kHz).
- No agent has listened to the pilot cues (agents cannot). They were checked by numbers and, being pure synth, by
  spectrogram. Whether they sound right is the developer's call.

## The hard rule

**Sonniss or Freesound sample audio, or a spectrogram or any other picture of it, never goes to any AI model or
service. Agents check those renders by numbers only (level, peak, length, onset, band share). Spectrograms of
pure-synth renders are fine.**

Where it is enforced:

- `sfx_audition.py` draws spectrograms only for cues with no sample layer at all (Kenney too, to keep the rule
  simple). The installed file it places beside the takes is copied for listening only; no picture of it is drawn.
- `sfx_sources.py` and `sfx_add_source.py` never read audio content; they hash bytes and compare metadata.
- `sfx_index.py` is offline, read-only and returns paths, metadata and numbers only, never audio.
- Every provenance record carries `ai_restricted_audio: true` when a Sonniss or Freesound sample is in the file.
- A sample record must say `ai_exposure: "none"` or the gate refuses it.

The rule holds whether or not those sources are enabled.

## Files

| Path | What | In git |
|---|---|---|
| `data/sfx/config.json` | Output format, level/peak/window/tolerance values, per-tier level targets and length caps, far-version settings, and the `cues` map (cue to tier, optional `volume_db`) | yes |
| `data/sfx/<family>.json` | Recipes, one file per family (`pilot.json` is the first). Every `.json` directly in `data/sfx/` except `config.json`, `allowlist.json` and `sources.json` is a family | yes |
| `data/sfx/allowlist.json` | Accepted sources and licence versions, which sources are enabled, banned licences and sources, vetted Freesound uploaders, pinned MOSS weights. Edited by the developer | yes |
| `data/sfx/sources.json` | One record per external sample file or MOSS layer. Written by `sfx_add_source.py` only. Starts empty | yes |
| `data/sfx/provenance/<cue>.json` | The provenance record of each **installed** cue. A cue is "installed by this pipeline" exactly when this file exists | yes |
| `data/sfx/licences/<source>/` | Licence pages as saved on the download day, named by hash | yes |
| `data/sfx/freesound_api/<id>.json` | The raw Freesound API JSON of each Freesound sample | yes |
| `audio/sfx_src/<source>/` | The downloaded originals, unchanged | **only `kenney/`** |
| `reports/sfx/<cue>/<cue>_vN.wav` (+ `.provenance.json`) | Audition renders: every take of every cue | no (`reports/` is ignored) |
| `reports/sfx-audition/` | The audition page | no |
| `frontend/public/assets/sounds/sfx/<cue>.wav` | The file the game plays (one per cue name, 44.1 kHz mono 16-bit) | yes |
| `tools/audio/` | `sfx_dsp.py` (synth + optional SNES pass), `sfx_render.py`, `sfx_sources.py` (the gate), `sfx_add_source.py`, `sfx_audition.py`, `sfx_index.py`, `tests/` | yes |

### This repo is public

Sample originals live in `audio/sfx_src/<source>/`, and `.gitignore` ignores everything there except
`audio/sfx_src/kenney/`. **Only Kenney CC0 originals may be committed.** Sonniss files are licensed, not public
domain, and must never be pushed; Freesound and MOSS originals stay local too. The allowlist marks the committed
sources with `"originals_in_repo": true` (Kenney only); keep that in step with `.gitignore`.

The consequence: a cue that uses any non-committed original **cannot be re-rendered in CI or on a fresh clone**.
`--check` reports such a cue as `skipped: original not present` instead of failing, and only when the original file
is absent **and** its source's originals are git-ignored. A missing Kenney file is still a failure. A skipped cue is
unverified on that machine, not verified; run `--check` on the machine that holds the originals before committing
a change to the renderer or to such a recipe.

The rendered game file does contain the processed sample audio, and it is committed. That is the normal use the
licences allow (a sound inside a game), but it is one more reason the Sonniss and Freesound switches are the
developer's decision here.

## How it works

1. **Recipe.** A cue is a list of layers: own synth (`tone`, `noise`, `partials`, `crackle`, with sweeps, pitch
   steps, note patterns, vibrato, a swept state-variable filter, AM, drive, bit-crush, envelopes), `sample` layers
   (a record id from `sources.json`) and `moss` layers. A family's `kit` holds shared parts: named values (or
   `{"config": "dotted.key"}` to read one from `config.json`) and layer templates. The full schema is in the
   docstrings of `sfx_render.py` and `sfx_dsp.py`.
2. **Tier.** A cue's tier comes from `config.json` (`cues`), never from the recipe:

   | Tier | For | Level target (short-window) | Longest file |
   |---|---|---|---|
   | 1 | Warnings the player must never miss (low health, error) | -8 dBFS | 3 s |
   | 2 | Combat hits and actions | -10 dBFS | 1.5 s |
   | 3 | UI, movement and ambient ticks | -16 dBFS | 1.5 s |

   **A tier 1 cue's pitch never varies**: the renderer refuses `pitch_semi` other than 0 for a tier 1 cue or
   sibling, because a warning is recognised by its pitch.
3. <a id="picks-and-siblings"></a>**Takes.** Each cue lists its seeds. Take 0 is the recipe exactly; the others
   draw a pitch shift (`pitch_semi`) and a time stretch (`dur_pct`) from their seed, and every noise, crackle and
   partial phase reseeds. `"keep": [k]` renders only the listed takes (a kept take keeps its number, name and
   bytes). **Siblings** are designed takes beside the seeded ones: exact pitch and time shifts, plus a seeded
   per-layer jitter of gain, filter cutoff and decay inside the given ranges. The pilot cues use take 0 plus two
   siblings placed clearly apart, so the three takes are a real choice.
4. **SNES pass** (per cue, optional; `"snes": null` = off, and the pilot cues have it off). Resample to the
   storage rate (`src_rate`, default 32 kHz) through a gaussian interpolator, a BRR 4-bit round trip, gaussian
   playback back at 44.1 kHz, then an S-DSP-style echo (16 ms delay steps, 8-tap FIR, feedback). Era flavour, not a
   hardware copy.
5. **Loops and `_far` versions.** Carried over and tested, not used by any Heart of Virtue cue: `"loop": seconds`
   renders a seamless loop (the web client does not loop SFX today), and `"far_of": parent` derives a duller,
   quieter, more echoing version from the parent's renders (`config.json` `far`).
6. **Level.** Normalised to the tier's short-window level (the highest RMS over any `level_window_ms` window) plus
   the cue's optional `volume_db`, soft-limited under `peak_max_dbfs`, trailing silence trimmed (or cut to the
   exact `length` with a 10 ms fade). The web client has no per-cue volume, so `volume_db` is baked into the file.
7. **Outputs.** WAVs and provenance records in `reports/sfx/`. A record holds the recipe hash, seed, jitter, tier,
   level target, the config values used, the sources with their record hashes, the tool chain and the measured
   numbers (length, peak, level, onset, warning-band share).
8. <a id="installing-a-take"></a>**Install.** `--install CUE --take N` renders the cue fresh (through the gate)
   and writes take N as `frontend/public/assets/sounds/sfx/<cue>.wav` and its record as
   `data/sfx/provenance/<cue>.json`. The game then plays it by name: `playSFX('<cue>')` in
   `frontend/src/context/AudioContext.jsx`. Wiring the cue to a game event is separate work.

Same recipe + seed = the same bytes on the same machine (numpy only, no threads, no time stamps in the records).
Whether a different machine or numpy build gives the same bytes has not been tested, so `--check` is not wired
into CI; if it ever is, expect to pin the numpy version first.

### Commands (repo root)

Use the worktree's Python (`.venv/Scripts/python.exe`). The tools need numpy (in `requirements-dev.txt`);
`sfx_audition.py` also needs Pillow for the spectrograms; sample layers and `sfx_index.py` need `ffmpeg` on PATH.

```
python tools/audio/sfx_render.py                         # render every family into reports/sfx/
python tools/audio/sfx_render.py --cue coin_gain         # one cue (or --family pilot)
python tools/audio/sfx_render.py --out DIR               # render somewhere else (the gate still runs)
python tools/audio/sfx_audition.py                       # reports/sfx-audition/index.html
python tools/audio/sfx_render.py --install CUE --take N  # write one take into the game (+ provenance)
python tools/audio/sfx_render.py --check                 # fresh render == every installed cue? (exit 1 if not)
python tools/audio/sfx_add_source.py audit               # the registry and audio/sfx_src/ agree
python -m pytest tools/audio/tests -q -p no:randomly     # the audio tool tests
```

After an install, run `cd frontend && npm run sfx:durations` (the tool prints this reminder). The production build
fails if `frontend/src/utils/sfxDurations.js` is stale.

`--install` details:

- `--take` is required when the cue has more than one take.
- It **refuses to overwrite an installed file that has no provenance record** unless `--force`. The 19 existing
  sounds were made by the legacy synth and have no record, so they are never replaced silently.
- Re-installing a cue this pipeline installed (a record exists) needs no `--force`.
- A cue with a MOSS layer is refused until `moss_v2.disclosure_date` is set in the allowlist.

`--check` looks only at installed cues (those with a record). For each it reports `ok`, `differs`, `error` (the gate
or the recipe refused) or `skipped` (see [This repo is public](#this-repo-is-public)). Legacy files are not
checked. With nothing installed it reports 0 cues and exits 0.

The tool tests live outside `tests/` on purpose (`pytest.ini` has `testpaths = tests`), so the default
`python -m pytest -q` and CI do not run them. Run them by path when you touch `tools/audio/` or `data/sfx/`. They
never write into the real `frontend/` or `data/` trees.

## Sources and the licence gate

| Source | State here | Licence accepted | Conditions |
|---|---|---|---|
| Own synth (`tools/audio/sfx_dsp.py`) | **enabled** | ours | Keep every tier 1 warning synth |
| Kenney audio packs (`kenney`) | **enabled** | CC0 1.0 | The pack's `License.txt` saved as the snapshot. Originals may be committed |
| Sonniss #GameAudioGDC bundles (`sonniss_gdc`) | on | Sonniss GDC licence **version 2.0** (effective 2026-08-27) | Fresh downloads only (retrieved on or after 2026-08-27), bundle year recorded; never into any AI tool; never shipped as a pack; originals never committed |
| Freesound (`freesound`) | on, no vetted uploader yet | CC0 1.0, API `license` = CC0 on the download day | Only uploaders on the vetted list (empty here); texture layers only (`"role": "texture"`, under a synth or sample body) |
| MOSS-SoundEffect v2.0 (`moss_v2`) | on, weights not pinned, no disclosure date | Apache-2.0 | Local and offline, weights pinned by hash, text prompts that name no work, brand or library, processed texture layers only, never tier 1, never a whole cue, public AI disclosure before the first install |
| Never | | CC BY (any), CC BY-NC, BY-SA, BY-ND, Sampling+, GPL/LGPL, OGA-BY; Pixabay, OpenGameArt, Mixkit, BBC (RemArc) | Anything not on the allowlist is refused too |

The developer switched Sonniss, Freesound and MOSS on for Heart of Virtue on 2026-12-24 (board decision
`sfx-sources`). This repo is public, so their originals stay git-ignored. A source is on only with an explicit
`"enabled": true` in `data/sfx/allowlist.json`; only the developer changes it. While a source is off, the renderer
refuses any layer from it ("source ... is disabled for Heart of Virtue"), and `sfx_add_source.py` refuses to copy
anything for it.

The renderer (`sfx_sources.check_cue_layers`, run for every cue) **refuses** a cue when any sample or MOSS layer:
has no record; comes from a disabled source; its file is missing or its hash differs; its source is banned or not
on the allowlist; its licence name or version is banned or not on the allowlist for that source; its licence
snapshot is missing or changed; a Sonniss file predates licence 2.0; a sample's `ai_exposure` is not `none`; a
Freesound uploader is not vetted, the API licence is not CC0, or its API JSON changed; a texture-only source is
used as a body, or a cue is made only of texture layers; a MOSS layer is in a tier 1 cue, is the whole cue, has
weights that are not the pinned ones (or none are pinned yet), was not generated offline, has an unchecked prompt
or a prompt that names a work, brand or library on the denylist. `tools/audio/tests/test_sfx_gate.py` and
`test_pipeline_guards.py` test most of these refusals (not yet: wrong MOSS model or revision, weights that differ
from pinned ones, a render that was not offline), and `test_the_real_registry_is_clean` fails on any unlisted file under `audio/sfx_src/`.

The MOSS prompt denylist was rewritten for this game: the sound-library names and generic entries are kept, and
the mech-game titles are replaced with fantasy RPG titles and studios. It is a safety net, not a full list; the
developer still reads every prompt (`--prompt-checked`).

### What a record holds

Samples: `id`, `source`, `file` (under `audio/sfx_src/`), `sha256`, `original_name`, `source_url`, `uploader`,
`licence` {name, version, url}, `retrieved` (date), `licence_snapshot` {path, sha256}, `tool_chain`,
`ai_exposure: "none"`, `notes`; Sonniss adds `bundle_year`; Freesound adds `freesound_id`, `api_license`,
`api_json` {path, sha256} and `genai_pref`.
MOSS layers: `id`, `source: "moss_v2"`, `file`, `sha256` (the output WAV as generated is the source of truth, not
prompt + seed), `model`, `revision`, `weights_sha256`, `prompt`, `negative_prompt`, `seed`, `settings`, `offline`,
`code`, `licence`, `licence_snapshot`, `generated`, `prompt_check: "pass"`, `ai_exposure: "generated"`,
`disclosed_in`, optional `workflow_json`.

## Finding candidates

`tools/audio/sfx_index.py` builds and searches a local SQLite + FTS5 index of an external sample library (`.wav`,
`.ogg`, `.flac`) using only the standard library, `numpy` and the `ffmpeg` / `ffprobe` CLI: no AI/ML model and no
network. It opens library files read-only and returns paths, metadata and plain-DSP numbers only, never audio, so
the hard rule holds.

The library and index built for Metal Clash can be reused as they are with `--db`; nothing needs copying:

```
python tools/audio/sfx_index.py search --db <library folder>\sfx_index.sqlite \
       --text "door creak wood" --max-dur 1.5 --json
python tools/audio/sfx_index.py search --db <index.sqlite> --like <path_or_sha256> --k 10 --json
python tools/audio/sfx_index.py build <library_dir> --db <index.sqlite> [--tracklist <sonniss.csv>]
```

That library lives outside this repo and must stay there. Searching it returns paths and numbers only;
using a result in a recipe goes through `sfx_add_source.py` and the gate.

Indexed: path, size, SHA-256, library and publisher (from folder names), filename tokens, UCS CatID, embedded
metadata, optional tracklist CSV columns. Measured: duration, sample rate, channels, peak, approximate LUFS, attack
and decay times, spectral centroid, low/mid/high band shares, tonality, loopability. Search flags: `--text`,
`--min-dur`/`--max-dur`, `--min-attack-ms`/`--max-attack-ms`, `--min-decay-ms`/`--max-decay-ms`,
`--centroid-above`/`--centroid-below`, `--min-lufs`/`--max-lufs`, `--min-loopability`, `--tonal`/`--noisy`,
`--library`, `--catid`, `--like`.

## Adding a source (the developer's steps)

Download in your own browser. Nothing here goes on the network; the helper copies and hashes files and never reads
the audio. Do not open a Sonniss or Freesound file in any AI tool, and do not ask an agent to look at it or at a
picture of it.

**Kenney** (CC0, enabled)
1. Download the pack from kenney.nl and unzip it.
2. For each sound you want:
   `python tools/audio/sfx_add_source.py kenney --file <pack>/Audio/<name>.ogg --pack-url https://kenney.nl/assets/<pack> --licence-file <pack>/License.txt`
3. Commit the original (`audio/sfx_src/kenney/`), the licence snapshot and the record together.

**Sonniss #GameAudioGDC** (licence 2.0)
1. `sonniss_gdc` is on in `data/sfx/allowlist.json` (decided 2026-12-24). The repo is public and the originals
   stay on your machine.
2. Download the bundle fresh (licence 2.0 covers downloads from 2026-08-27). Save the licence page the same day:
   open https://sonniss.com/gdc-bundle-license/ and save it ("Webpage, HTML only") as `sonniss-licence.html`. Check
   it still says version 2.0; if not, stop: a new version is a new decision.
3. For each sound: `python tools/audio/sfx_add_source.py sonniss --file <bundle>/<library>/<name>.wav --bundle-year 2026 --bundle-url <download page URL> --library "<publisher> - <library>" --licence-page sonniss-licence.html`
4. The original lands in `audio/sfx_src/sonniss_gdc/`, which git ignores. Do not force-add it. Back it up yourself:
   without it the cue cannot be re-rendered.

**Freesound** (CC0, vetted uploaders, texture only)
1. `freesound` is on (decided 2026-12-24); it still refuses every sample until step 2 is done.
2. Vet the uploader once (all must hold): account several years old; many uploads of their own field recordings
   with consistent gear and descriptions; no takedowns or flags visible; the sound is not a recognisable product,
   film, game, broadcast or music. Then:
   `python tools/audio/sfx_add_source.py vet-uploader --username <name> --note "<what you checked>"`
3. Download the sound while logged in, and on the same day save its raw API record
   (`https://freesound.org/apiv2/sounds/<id>/?fields=id,url,name,username,license,created,description,tags,type,channels,samplerate`)
   as `<id>.json`. Its `license` must read CC0.
4. Save the CC0 legal code page (https://creativecommons.org/publicdomain/zero/1.0/legalcode.en) as `cc0.html`.
5. `python tools/audio/sfx_add_source.py freesound --file <id>__<user>__<name>.wav --api-json <id>.json --licence-page cc0.html [--genai-pref "<what the profile says>"]`
6. Use it only as `{"type": "sample", "ref": "fs<id>", "role": "texture", ...}` under a synth or sample body.

**MOSS layer** (needs pinned weights; needs the disclosure date before a cue ships)
1. `moss_v2` is on (decided 2026-12-24). Pin the weights once:
   `python tools/audio/sfx_add_source.py pin-moss --weights <model dir>/<each weight file>`.
2. Generate offline (`local_files_only: true`, `HF_HUB_OFFLINE=1`), text prompts only, no audio input, and save the
   raw WAV and a metadata JSON (`revision`, `prompt`, `negative_prompt`, `seed`, `seconds`, `steps`, `cfg_scale`,
   `sigma_shift`, `dtype`, `weight_quantization`, `device`, `gpu`, `driver`, `torch`, `local_files_only`, `code`).
3. Read the prompt: no film, game, brand, studio or sound library named. Then:
   `python tools/audio/sfx_add_source.py moss --file out.wav --meta out.json --licence-page apache-2.0.txt --weights <weight files> --workflow workflow.json --prompt-checked`
4. Before the first `--install` of a cue with a MOSS layer, update the game's public AI disclosure and set
   `moss_v2.disclosure_date` in the allowlist. Note `.claude/rules/audio.md` currently says SFX use no external AI
   audio generation; enabling MOSS means changing that rule too.

After any of these: `python tools/audio/sfx_add_source.py audit`, then use the printed `ref` in a recipe, render,
and run the audio tests. The helper prints why a new record is not usable yet if the gate would refuse it.

## Audition

`python tools/audio/sfx_audition.py` reads `reports/sfx/` and writes `reports/sfx-audition/index.html`: for each
cue, the file the game has installed now (if `frontend/public/assets/sounds/sfx/<cue>.wav` exists) beside every
new take, with level, peak, onset and band numbers, pick buttons and a note box, and "Copy picks" (JSON on the
clipboard). Open the page in a browser straight from disk. Spectrograms are drawn only for cues with no sample
layer (the hard rule); `spectrograms.png` is the contact sheet.

## Pilot family (`data/sfx/pilot.json`, synth only)

Three sounds the game does not have yet. Rendered to `reports/sfx/`, **not installed**, not wired to any event.

| Cue | Tier | What it is | Takes |
|---|---|---|---|
| `coin_gain` | 3 | Three coins landing on each other: contact clicks and short metal rings | v0 as written; v1 lower and slower (a heavier purse); v2 higher and quicker (small change) |
| `chest_open` | 3 | An iron latch, a hinge creak that speeds up, the lid knocking its stop | v0; v1 a bigger, older chest; v2 a small coffer |
| `door_open` | 3 | A latch clack, a slower and lower hinge groan with a faint squeak, a soft thud | v0; v1 a great oak door; v2 a light inner door |

The creaks are a stick-slip pulse train through two wood resonances. On paper that is how a hinge creaks; by ear
it may come out too regular, like a ratchet. That is the first thing to listen for.

## Coexistence with the legacy synth

The 19 sounds the game ships today are made by the Song-class synth: `tools/songs/sfx.py` on
`tools/audio_engine/core.py`, rendered by `python tools/generate_audio.py`. **That path is untouched** and still
makes those 19 files. `.claude/rules/audio.md` still describes it.

How the two live together:

- Both write `frontend/public/assets/sounds/sfx/<name>.wav` in the same format. The client does not care which
  tool made a file.
- A file with a record in `data/sfx/provenance/` belongs to this pipeline. A file without one is legacy.
- `--install` will not overwrite a legacy file without `--force`, and `--check` ignores legacy files.
- `generate_audio.py` has no such guard: it rewrites every sound in its `SONG_LIST` on every run. So if a legacy
  cue is ever replaced through this pipeline (`--install <name> --force`), remove its Song from `SONG_LIST` in the
  same change, or the next `generate_audio.py` run puts the old sound back. `--check` would then report the cue as
  `differs`.
- New cue names (like the pilot's) do not collide with anything.

## Differences from Metal Clash

- **No Godot.** No `.tres` randomizer, no `--map`, no `.wav.import` files, no `.gdignore`. The web client plays
  one file per cue with no random pitch or volume, so one take is installed per cue and the take "weights" are gone.
- **One config file.** `data/sfx/config.json` replaces `tuning.json` (the `audio.sfx_*` keys) and
  `audio.json` (each cue's tier). A kit value reads it with `{"config": "dotted.key"}` instead of
  `{"tuning": key}`; the railgun-only `tick_steps` kit helper is gone.
- **Three tiers, redefined** for this game (warnings; combat; UI, movement, ambience). Metal Clash's tier 5 and
  dialog tier are not carried over.
- **`volume_db` is baked in** to the rendered file's level, because the client has no per-cue volume.
- **44.1 kHz, not 32 kHz**, to match the existing files. `sfx_dsp.py` now derives its sample counts from times:
  the echo's 16 ms step and the crackle layer's hit lengths. The SNES pass keeps its own storage rate (default
  32 kHz) and resamples back. Its downsampling uses the same simple gaussian interpolator as before, so some
  aliasing of content above 16 kHz is possible, and the echo's FIR low-pass sits higher than on real hardware.
  The pass is off for the pilot cues, so none of this is audible yet.
- **Renders are auditions.** They go to git-ignored `reports/sfx/`, not into the repo. Only an installed take and
  its record are committed. `--check` compares installed cues only.
- **`--install`** is new, with the legacy-file guard.
- **Per-source `enabled` switch** in the allowlist, checked by the gate and by `sfx_add_source.py`. All five
  sources are on since 2026-12-24; the vetted-uploader list, the pinned weights and the sources registry start empty.
- **Public repo rules.** Originals are git-ignored except Kenney; `--check` and `sfx_add_source.py audit
  --allow-absent` skip a cue or record whose git-ignored original is not on the machine.
- **`steam_disclosure_date` is now `disclosure_date`** (and a MOSS record's `steam_disclosed_in` is
  `disclosed_in`): Heart of Virtue is a web game.
- **Prompt denylist** rewritten for a medieval fantasy RPG.
- **Tests** use a small synthetic family for takes, siblings, loops and far versions instead of the railgun
  recipes, and add the disabled-source, install and check cases. The Godot and tier-mix tests are dropped; a
  config check keeps tier 3 below tier 2.
- None of Metal Clash's recipes, sample records or audio files were copied.
