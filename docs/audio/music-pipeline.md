# Music pipeline

How a new background track gets from a text prompt to a file the client plays, with a record of where it came
from. The tools are ported from Metal Clash (same developer); the differences are listed at the end.

Status (2026-12-20): the tools and their tests exist. No track has been made with them yet. The loudness numbers
are proposals and the developer has not confirmed them.

## The flow

1. **Blueprint and prompt.** `/music-designer` writes the blueprint and the prompt. Save the prompt as a plain
   text file in `data/music/prompts/` (example: `example_chapel_vigil.txt`).
2. **Check the prompt.** `music_gen.py check`. The developer reads the prompt too: the check is a word list.
3. **Generate**, one of:
   - **local**: the ACE-Step workflow in ComfyUI, which an agent runs through the ComfyUI MCP tools
     (text-to-music only; never the audio-to-audio workflow). No cost, nothing leaves the machine.
   - **cloud**: Lyria through `music_gen.py lyria`. Paid per render, and needs a dated terms check first.
   Engines the developer chose on 2026-12-24 (board decision `music-engine`): ACE-Step and ACE Music Flash (both
   local), and Lyria by whichever route the `music-tools` routing picks (the Gemini app, Flow or AI Studio). A
   render made outside `music_gen.py lyria` is recorded with `music_gen.py record`; the same rules hold on every
   route (text prompt only, nothing named, no audio input, dated terms check for a cloud render).
4. **Record.** Every render gets `<file>.record.json`. `lyria` writes it; for a local render run
   `music_gen.py record`. A render without a record cannot be installed.
5. **Analyze and edit** (optional). `music_edit.py analyze` measures tempo and bars; an edit file in
   `data/music/edits/` cuts the render to length on its bar lines; `music_edit.py render` writes the WAV and
   `<file>.wav.edit.json`.
6. **Master.** `music_master.py master` sets the level and refuses a file that would break the true-peak cap.
7. **The developer listens** on the board's Sound review tab and picks. An agent cannot listen: it can only
   report numbers (tempo, seam evidence, loudness, peak).
8. **Install.** `music_install.py install` encodes the MP3, writes the provenance file and prints the `BGM_MAP`
   line. The developer (or an agent, in a normal code change) adds that line to
   `frontend/src/context/AudioContext.jsx`.

Candidates live under `reports/music/<run>/`, which git ignores. Only the installed MP3, the prompt, the edit
file and the provenance file are committed.

## Rules

- **Text prompts only for music; no artist or work named; no audio as an input.** No reference tracks, no
  audio-to-audio, no "in the style of <name>".
- **A cloud render ships only after a dated terms check the developer accepts for that track.** `lyria` refuses
  without `--terms-checked YYYY-MM-DD` and writes the date into the record. The tool cannot verify that the check
  happened; the date is the developer's statement. The note in the wrapper's README (2026-11-19) says the check
  of the Gemini API terms had not been done at that time.
- **No agent types, prints or commits the API key.** `music_gen.py` never reads it: it starts the wrapper
  (`mc_gemini.py`) with that folder's own Python, and the wrapper reads the key in its own process.
- **Provenance per file.** Render record, edit record, master record and the hashes that link them, in
  `data/music/provenance/<track_key>.json`. `install` refuses when the chain of hashes is broken.
- **The denylist cannot be complete.** `data/music/prompt_denylist.txt` holds examples of composers, franchises,
  generators and music libraries. It catches slips; it does not replace the developer reading every prompt.

## Commands (repo root, `.venv\Scripts\python.exe`)

```
python tools/audio/music_gen.py check data/music/prompts/<name>.txt

python tools/audio/music_gen.py lyria data/music/prompts/<name>.txt --name <run> --terms-checked 2026-12-20 --dry-run
python tools/audio/music_gen.py lyria data/music/prompts/<name>.txt --name <run> --terms-checked 2026-12-20 --count 2
      -> reports/music/<run>/<run>_1.wav (or .mp3: the service decides), each with .record.json

python tools/audio/music_gen.py record reports/music/<run>/<file> --prompt data/music/prompts/<name>.txt \
      --engine "ACE-Step 1.5 XL turbo (ComfyUI, local)" --text-only --workflow <workflow.json> --seed 1234

python tools/audio/music_edit.py analyze reports/music/<run>/<file> --bpm-range 60 100
python tools/audio/music_edit.py render data/music/edits/<name>.json --out reports/music/<run>/<name>.wav \
      --source reports/music/<run>/<file>

python tools/audio/music_master.py measure <file> [<file> ...]
python tools/audio/music_master.py master reports/music/<run>/<name>.wav --out reports/music/<run>/<name>.master.wav

python tools/audio/music_install.py install reports/music/<run>/<name>.master.wav --id <track_key> \
      --title "<Title>" --record reports/music/<run>/<file>.record.json \
      [--edit reports/music/<run>/<name>.wav.edit.json]
```

Notes:

- `lyria --dry-run` prints the exact command and stops. `--count` is capped at 8 per run because each render is
  paid. An existing output is never overwritten: use another `--name`.
- The tools folder is `HOV_AUDIO_TOOLS` (default: the `metalclash-audio-tools` folder beside the repo container); the
  wrapper is `<that>/gemini-api/mc_gemini.py`. When the wrapper writes its own record, `lyria` keeps it inside
  the Heart of Virtue record as `wrapper_record`.
- `record --text-only` is an assertion: the tool cannot tell how a file was made. It does refuse a workflow JSON
  that contains a `LoadAudio` or `VAEEncodeAudio` node, which catches the common audio-to-audio graph and nothing
  cleverer. A cloud render made outside `lyria` needs `--cloud --terms-checked <date>`.
- `music_edit.py analyze` searches 140 to 175 BPM by default (Metal Clash's range). Give `--bpm-range` for
  anything slower, and trust the measured tempo over the one the prompt asked for. The edit file format is in the
  tool's docstring. Keep splices whose printed evidence is above about 0.8.
- `install --edit` takes the `.edit.json` that `render` wrote beside its WAV, not the edit file in
  `data/music/edits/`.
- `install` writes `frontend/public/assets/sounds/bgm/<Title>.mp3` (`--subdir ""` for the folder above it). It
  refuses to replace the MP3 or the provenance file without `--force`, refuses an MP3 that measures more than the
  tolerance from the target or above 0 dBTP, and only warns when the MP3 is above the cap the WAV met (MP3
  encoding raises peaks a little).
- Tests: `python -m pytest tools/audio/tests -q -k music`. They are outside `testpaths = tests`, so the default
  suite and CI do not run them.

## How the client plays music (and why there is no loop tool)

`AudioContext.jsx` maps a track key to a file in `BGM_MAP`, with `bgm_<key>.wav` as the fallback for a key that
is not in the map. Playback is two HTML `Audio` elements; a track change crossfades between them. Looping is
`element.loop = true`: the whole file, from its end back to its start. There are no loop points, no bar offsets
and no intro/loop split. The position of each track is remembered, so a track resumes where it left off.

So Metal Clash's `music_loop_end.py` (which trims a file to a loop point from `music.json`) has nothing to
work with and was not ported. What this means for a track: it restarts from the top, so write the ending to hand
back to the opening (the `ending` item of an edit, or a render that ends cleanly). An MP3 looped this way can
have a short gap at the wrap from encoder padding; that was not measured here.

## Measured: the music the game ships

`music_master.py measure`, 2026-12-20, every music file under `frontend/public/assets/sounds/` except `sfx/`.
Loudness is integrated (ITU-R BS.1770-4, gated); true peak is 4x oversampled. Format from `ffprobe`.

MP3s that `BGM_MAP` plays:

| File | Track key | LUFS | True peak (dBTP) | Length (s) | Format |
|---|---|---|---|---|---|
| `bgm/Virtue Quest.mp3` | adventure | -15.69 | -3.78 | 139.0 | 44.1 kHz mono, 102 kbit/s |
| `bgm/Crossing Blades.mp3` | battle | -12.03 | +0.61 | 195.0 | 48 kHz stereo, 251 kbit/s |
| `bgm/Against The Colossus.mp3` | boss_battle | -11.68 | +0.46 | 177.6 | 44.1 kHz stereo, 192 kbit/s |
| `dark_grotto.mp3` | dark_grotto | -15.17 | 0.00 | 86.5 | 48 kHz stereo, 125 kbit/s |
| `bgm_dungeon.mp3` | dungeon | -12.61 | -1.39 | 139.2 | 44.1 kHz mono, 131 kbit/s |
| `bgm_eastern_descent.mp3` | eastern_descent | -11.95 | +0.66 | 420.0 | 48 kHz stereo, 258 kbit/s |
| `bgm_grondia.mp3` | grondia | -11.91 | +0.34 | 300.0 | 48 kHz stereo, 252 kbit/s |
| `memory_flash.mp3` | memory_flash | -13.76 | +0.30 | 111.9 | 48 kHz stereo, 180 kbit/s |
| `bgm_nomad_camp.mp3` | nomad_camp | -11.86 | +0.07 | 270.0 | 48 kHz stereo, 257 kbit/s |
| `bgm/Jambo Heals U.mp3` | jambos_tent | -12.84 | +0.61 | 150.0 | 48 kHz stereo, 246 kbit/s |
| `bgm/We Got The Gear.mp3` | iron_and_oath | -11.42 | +0.25 | 180.0 | 48 kHz stereo, 258 kbit/s |

Median of these 11: **-12.03 LUFS**. Nine of the 11 peak above -1.0 dBTP, and eight peak above full scale.

Other music files in the folder:

| File | Used as | LUFS | True peak (dBTP) | Length (s) |
|---|---|---|---|---|
| `bgm/The Hammer And The Promise.mp3` | not in `BGM_MAP` | -13.04 | +0.94 | 180.0 |
| `theme_snippet.mp3` | not in `BGM_MAP` | -14.67 | -4.23 | 7.8 |
| `bgm_dream_space.wav` | dream_space (synth) | -23.36 | -14.10 | 60.0 |
| `bgm_mineral_pools.wav` | mineral_pools (synth) | -20.32 | -6.11 | 73.6 |
| `bgm_fanfare.wav` | fanfare (sting) | -8.50 | -4.07 | 2.6 |
| `bgm_dungeon.wav` | same track as the dungeon MP3; not in `BGM_MAP` | -12.64 | -1.02 | 139.2 |
| `theme_snippet.wav` | not in `BGM_MAP` | -14.76 | -4.72 | 7.8 |
| `final_cuts/bgm_adventure_v06.mp3` | not played | -11.86 | -1.61 | 139.0 |
| `final_cuts/bgm_adventure_v06.wav` | not played | -11.83 | -1.56 | 139.0 |
| `archive/bgm_adventure_v01.wav` | not played | -11.49 | -1.64 | 201.6 |
| `archive/bgm_adventure_v02.wav` | not played | -11.59 | -1.52 | 173.0 |
| `archive/bgm_adventure_v03.wav` | not played | -11.58 | -1.09 | 125.7 |
| `archive/bgm_adventure_v04.wav` | not played | -11.76 | -0.92 | 135.9 |
| `archive/bgm_battle_v01.wav` | not played | -9.78 | -1.15 | 186.8 |
| `archive/bgm_dungeon_v01.wav` | not played | -17.70 | -10.00 | 281.6 |

What the table shows: the shipped tracks spread over 4 LU (-15.7 to -11.4), and the two synthesized ambient
tracks sit 8 to 11 LU below the rest.

## Targets (`data/music/targets.json`)

**Confirmed by the developer on 2026-12-24** (board decision `music-targets`): -14 LUFS integrated, cap -1 dBTP.

| Key | Value | Where it comes from |
|---|---|---|
| `loudness_lufs` | -14.0 | the developer's decision; the 11 MP3s that `BGM_MAP` played before it have a median of -12.03 |
| `true_peak_dbtp` | -1.0 | the developer's decision; most tracks shipped before it do not meet it |
| `loudness_tolerance_lu` | 1.0 | Metal Clash's value, carried over |
| `band_cut` | none | Heart of Virtue has no warning band; the step is skipped |

The tool has one gain and no limiter, so a track reaches -14 LUFS under -1 dBTP only if its peaks are within about
13 dB of its loudness; a render that cannot is refused. The trial below was run at the earlier proposal of -12 LUFS,
which was tighter (about 11 dB). Tried on two
shipped tracks: `Virtue Quest.mp3` was refused (true peak -0.09 dBTP at -12.0 LUFS) and `bgm_dungeon.mp3` was
refused (-0.77 dBTP). The shipped tracks that sit near -12 LUFS get there by peaking above full scale. Tracks
shipped before 2026-12-24 are louder than the target; they are remastered only when the developer asks.

If the median is taken over all 13 MP3 files in the folder instead of the 11 that are played, it is -12.61,
which rounds to -12.5.

MP3 encoding in `install`: 256 kbit/s constant bitrate, 48 kHz, stereo (`libmp3lame`). Seven of the 13 shipped
MP3s are 48 kHz stereo at 246 to 262 kbit/s; the other six are lower (102 to 232 kbit/s). The repo's `tools/convert_audio.py`
uses VBR `-q:a 2` (about 190 kbit/s), which is lower than most of what ships.

## Where the shipped music came from

Not recorded anywhere that could be found. What was checked (2026-12-20):

- No provenance file, prompt, or generator settings for any shipped track exist in the repo.
- A search of the repo for Suno, Udio, AIVA, MusicGen, Lyria, ACE-Step, Stable Audio, Riffusion, Mubert, Soundraw
  and ElevenLabs finds only: the `/music-designer` skill and its harness prompt, which name Suno, MusicGen and
  AIVA as generators to write prompts for; and `docs/development/promo-video-pipeline.md`, which says to score
  the trailer "with the ACE-Step workflows". None of these says which tool made which track.
- `.claude/rules/audio.md` says all SFX and BGM are synthesized by the repo's own engine. `tools/songs/` has Song classes
  for the ambient, adventure, battle and dungeon material. Whether the rule holds for the titled MP3s is not
  established by anything in the repo.
- The commits that added the MP3s (`afa9cb2d`, `90a848ba`, `086f49d2`, `c41abe38`, `de4363cd`) do not name a
  source.

Only the developer knows. If any shipped track came from a cloud generator, the terms-check rule above applies
to it as well, after the fact.

## What is not built

- No limiter or compressor: a track that cannot reach the target under the cap is refused.
- No loop points (see above), no tension versions, no stems, no motif transcription.
- No script that queues the ACE-Step job: an agent runs the workflow through the ComfyUI MCP tools and then
  `music_gen.py record`.
- `install` does not edit `AudioContext.jsx`, `AudioContext.test.jsx` or any map's `bgm` key.
- Nothing sends candidates to the board's Sound review tab; that is done by hand or by the board's own tooling.
- The tests are not part of the default suite or CI.
- Nothing has been rendered through this pipeline: `lyria` was run only as `--dry-run` and against a stub.

## Differences from Metal Clash

| | Metal Clash | Heart of Virtue |
|---|---|---|
| `music_edit.py` | original | same renders for a valid edit; this copy adds refusals (no bars, network source path, unreadable WAV header falls back to ffmpeg) and fixes a later item at the source start rendering silent |
| Targets | `tuning.json` (`audio.music_*`) | `data/music/targets.json` |
| Loudness target | -18 LUFS, confirmed | -14.0 LUFS, confirmed 2026-12-24 |
| Band cut | always (warning band 1200 to 4000 Hz) | optional; none configured |
| `measure` | one file | several files |
| Generation | wrapper called by hand | `music_gen.py`: prompt check, denylist, terms-check date, record |
| Install | by hand: Ogg Vorbis q6 into `audio/music/<id>/`, entry in `music.json` | `music_install.py`: MP3 256k into `assets/sounds/bgm/`, provenance JSON, prints the `BGM_MAP` line |
| Looping | bar-line loop points, `music_loop_end.py` | whole-file loop in the browser; not ported |
| Versions | normal and tension per track | one file per track |
| Edit files | `data/music_edits/` | `data/music/edits/` |
