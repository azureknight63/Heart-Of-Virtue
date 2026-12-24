# Art pipeline: brief to shipped asset

How Heart of Virtue makes new art with generators: a brief, generated candidates in a review folder, the developer's
pick on the board, promotion into the repo with a record, and a fit step that makes the shipped file. Ported from
Metal Clash's art pipeline (2026-12-20); the differences are listed at the end. Run commands from the repo root.

The developer **picks** and **approves**; agents do everything else.

## Rules

- **No names.** Prompts and files never name, or say "like", a game, franchise, studio or artist. Describe the
  subject and the style in plain words (`art/concepts/BRIEF.md` holds the style blocks).
- **Lore first.** Check `docs/lore/` before writing a subject's wording (design pillar 1).
- **References are sent to the generator's company.** `concept_gen.py` attaches a reference only if it is generator
  output under `art/concepts/` or `reports/concepts/`, or lies in a folder the developer approved, with a date, in
  `art/concepts/ref_roots.json`. Nothing private is ever attached. The local ComfyUI route sends nothing anywhere.
- **Review folder first.** Generated images land in `reports/concepts/` (git-ignored). Only what the developer picks
  is promoted into `art/concepts/` and logged.
- **A concept is not an asset.** A shipped file is made from a promoted concept by a fit tool, with a record.
- **Disclosure.** `art/concepts/LOG.md` and the records under `art/portraits/` are the list of what was made with
  a generator.

## Files

| Path | What |
|---|---|
| `art/concepts/BRIEF.md` | Style and subject prompt blocks |
| `art/concepts/ref_roots.json` | Folders the developer approved as reference sources (dated) |
| `art/concepts/<class>/` | Promoted concepts with a sidecar `.json` each; `LOG.md` has one row per concept |
| `art/portraits/<char>_<emotion>.json` | Record of each installed portrait (source concept, crop, hashes) |
| `reports/concepts/<run>/` | Candidates, records and a contact sheet. Git-ignored |
| `tools/art/concept_gen.py` | Generate through the Codex CLI (the developer's ChatGPT account); promote a pick |
| `tools/art/comfy_generate.py`, `comfy/gen_api.json` | Generate with the local ComfyUI (SDXL, optional pixel-art LoRA) |
| `tools/art/portrait_fit.py` | Crop and scale a promoted concept to 328 x 468 and install it; `--missing` lists gaps |
| `tools/board/board_ops.py` | Put review copies in the board folder and print the board entry |

## Stages

1. **Brief.** Add or reuse a subject and style block in `art/concepts/BRIEF.md`. Write the prompt to a text file:
   subject + view + style + negatives.
2. **Generate.** Two routes, pick by the job:

   | Route | Command | Best for |
   |---|---|---|
   | ChatGPT image generation via Codex (cloud, default) | `python tools/art/concept_gen.py gen --name <run> --prompt-file <txt> [--ref <img> ...] [--count N]` | Portraits and anything that must match a reference |
   | Local ComfyUI (nothing leaves the machine) | `python tools/art/comfy_generate.py <run> --style sprite\|portrait\|scene --subject "..." --seeds 1 2 3` | Pixel sprites; free bulk tries; private work |

   Both write `reports/concepts/<run>/` with a `.json` record per image. ComfyUI must already be running
   (Desktop: port 8000); the tool never starts it and accepts only 127.0.0.1.
3. **Review.** `python tools/board/board_ops.py art --item <id> --title "..." --brief "..." <candidates>` copies
   review-sized files to the board folder and prints the entry. A sprite sheet is posted with `--sheet COLSxROWS
   --fps N` (values from the game's animation data, never a guess): each sheet then gets a looping GIF of its frames
   at game speed beside it, which is how the developer judges an animation. The agent publishes the files and writes the entry
   with the artifact tools. The developer gives each candidate a verdict (pick, maybe, revise, reject) and notes on
   the board's Art review tab.
4. **Promote the pick.** `python tools/art/concept_gen.py promote reports/concepts/<run>/<file>.png --cls <class>
   --view <view> --id <brief id> --notes "<on and off brief>"`. Copies it to `art/concepts/<class>/` with its sidecar
   and appends the `LOG.md` row. For a "revise" verdict, generate again with the candidate as `--ref` and "keep
   everything, change only ...".
5. **Fit and install.** Portraits: `python tools/art/portrait_fit.py <promoted png> --char <folder> --emotion
   <emotion> [--crop X Y W H]`. It refuses an unpromoted source, a crop of the wrong proportions, an upscale, and an
   existing file (without `--force`). Other asset kinds have no fit tool yet (below).
6. **Check in the game**, then commit the concept, its log row, the record and the shipped file together.

## State on 2026-12-20

- Works and is tested (`python -m pytest tools/art/tests -q`, 13 tests, no network): generation bookkeeping with a
  fake Codex CLI, promotion and logging, the reference rule, ComfyUI workflow building (dry run), the portrait fit,
  the board entry.
- **Local ComfyUI route: run for real** (three images, 2026-12-20, SDXL base 1.0 on port 8000). The sprite style
  with the `pixel-art-xl` LoRA gave usable cave bat candidates. The portrait style, text only, gave an ink-sketch
  stone face that is not Gorran (a human-like face, no crest, no glow): matching a shipped character needs a
  reference, which only the Codex route takes.
- **Codex route: not yet run for real from this repo** (it uses the developer's ChatGPT account). The CLI is
  installed (the desktop app's bundled copy); the bookkeeping around it is tested with a fake CLI.
- The style blocks in `BRIEF.md` were written by an agent from the shipped files and are not approved.
- First job waiting: Gorran has 2 of 8 portrait emotions. The developer approved the shipped portraits as style
  references on 2026-12-24 (`ref_roots.json`), so the six missing ones can be run through the Codex route.

## Not built

- Sprite conversion (cut, scale, palette, outline, lint) and sprite sheets: Metal Clash's converters are specific to
  its mech part layout and were not ported. The game ships no enemy sprites today; the cave bat review sheets were
  never installed. Port `convert_to_sprite.py` and `sprite_lint.py` when a sprite is actually going in.
- Request files with a registration gate (`concept_request.py`): they exist to make turned mech sheets convertible
  and have no use here yet.
- Fit tools for scenes, items, landing art.

## Differences from Metal Clash

- Categories are HoV's (portrait, enemy, npc, item, scene, map, ui, logo, marketing) or a character id.
- There is no private `reference/` folder here; instead a reference outside the concept folders needs a dated
  approval in `ref_roots.json`.
- `comfy_generate.py` writes to the same review folder as `concept_gen.py`, with a compatible record, and has style
  templates (sprite, portrait, scene) in place of mech part subjects.
- `portrait_fit.py` and `board_ops.py` are new. The review board is one artifact with three tabs, not three.
- This repo is public and its assets are CC BY-NC-ND 4.0: everything promoted is published.
