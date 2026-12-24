---
paths:
  - "tools/audio_engine/**"
  - "tools/songs/**"
  - "tools/generate_audio.py"
  - "tools/audio_player.py"
  - "tools/convert_audio.py"
  - "frontend/public/assets/sounds/**"
  - "frontend/src/utils/combatSfx.js"
  - "frontend/src/utils/sfxDurations.js"
  - "frontend/scripts/**"
  - "frontend/src/context/**"
  - "tools/audio/**"
  - "data/sfx/**"
  - "data/music/**"
---

# Audio rules

All SFX and BGM are **procedurally synthesized** by the Wave Synthesis Engine (`tools/audio_engine/core.py`) via Song classes in `tools/songs/` — no external AI audio generation for SFX. Render with `python tools/generate_audio.py` → `frontend/public/assets/sounds/`; audition with `python tools/audio_player.py` (tempo/pitch/waveform GUI).

- Engine: `generate_tone` (ADSR + vibrato LFO), `generate_tone_sweep` (phase-accumulator sweep, all waveforms), `generate_chord` (ADSR, ZeroDivision-guarded for very short envelopes), `mix_layers`, `generate_percussion_pattern`; waveforms sine/square/sawtooth/triangle/noise. The sound designer has authority to extend the engine when a design needs it — add tests for new synthesis functions.
- Songs: `sfx.py` (AttackHit/Miss/Parry/Swipe, EnemyDeath, Move, LevelUp, QuestComplete, ItemUse, Heal, StatusHit, PlayerDeath), `ambient.py` (MineralPools, DreamSpace), `adventure.py`, `battle.py`, `dungeon.py`.
- **After adding or regenerating a WAV, run `cd frontend && npm run sfx:durations`** — `prebuild` runs `generate-sfx-durations.mjs --check` and fails the production build if `utils/sfxDurations.js` is stale. Combat SFX mapping lives in `utils/combatSfx.js`; move animations reference sfx through `ANIMATION_CONFIGS`.
- Use `/sound-designer` (Song class design and audits) and `/music-designer` (BGM blueprints and generator prompts). Open audio TODOs are in `TODOS.md`.

## Recipe and generation pipelines (2026-12-20, ported from Metal Clash)

A second path sits beside the Song classes; it does not replace them and `tools/generate_audio.py` is untouched.

- **SFX recipes**: `data/sfx/<family>.json` rendered by `tools/audio/sfx_render.py` to the git-ignored `reports/sfx/`; `--install CUE --take N` writes `frontend/public/assets/sounds/sfx/<cue>.wav` plus `data/sfx/provenance/<cue>.json` and refuses to clobber a Song-made file without `--force`. Full doc: `docs/audio/sfx-pipeline.md`. Sources go through the licence gate (`sfx_sources.py`, `data/sfx/allowlist.json`): all five sources are on since the developer's decision of 2026-12-24 (own synth, Kenney CC0, Sonniss, Freesound, MOSS AI layers). Freesound refuses until an uploader is vetted; MOSS until its weights are pinned, and a cue with a MOSS layer does not ship before `disclosure_date` is set, so "no external AI audio for SFX" holds until then. This repo is public: only Kenney originals may be committed.
- **Hard rule**: Sonniss or Freesound sample audio, or a spectrogram or any other picture of it, never goes to any AI model or service. Check such renders by numbers only.
- **Music**: `tools/audio/music_gen.py` (prompt check, Lyria wrapper, provenance record), `music_edit.py`, `music_master.py`, `music_install.py`; doc `docs/audio/music-pipeline.md`. Text prompts only, no artist or work named, no audio input; a cloud render needs a dated terms check; no agent reads, prints or commits the Gemini key. Loudness targets in `data/music/targets.json` are confirmed (2026-12-24): -14 LUFS, cap -1 dBTP.
- Candidates go to the developer on the board's Sound review tab (`tools/board/board_ops.py sound`); an agent cannot judge a sound by ear. A take that holds Sonniss or Freesound audio is refused there (the board is a hosted page): it is judged on the local audition page (`tools/audio/sfx_audition.py`). Sprite sheets go to the Art review tab with `--sheet COLSxROWS --fps N`, which adds a game-speed GIF beside each sheet.
- Tests live outside the default suite: `python -m pytest tools/audio/tests tools/art/tests -q` (needs numpy from `requirements-dev.txt`).
