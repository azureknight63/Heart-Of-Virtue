# data/music

Data for the music pipeline. How-to and rules: `docs/audio/music-pipeline.md`.

- `targets.json`: loudness, tolerance, true-peak cap and the optional band cut that `tools/audio/music_master.py`
  masters to. Confirmed by the developer on 2026-12-24: -14 LUFS, cap -1 dBTP.
- `prompt_denylist.txt`: names a prompt may not contain (`tools/audio/music_gen.py check`). Examples only; the
  developer still reads every prompt.
- `prompts/`: one text file per prompt. Text only; no artist or work named; no audio as an input.
- `edits/`: edit files for `tools/audio/music_edit.py render` (format in that tool's docstring).
- `provenance/`: one `<track_key>.json` per installed track, written by `tools/audio/music_install.py`.

Renders and other candidates are not kept here: they go to `reports/music/<run>/`, which git ignores.
