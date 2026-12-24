# Art briefs and prompt blocks

Prompt recipe: **[SUBJECT] + [VIEW] + [STYLE] + [NEG]**. With a reference, start with "The attached image is the STYLE
REFERENCE: copy its line work, hatching, palette and framing; draw a different expression / subject." Rules:
`docs/art/pipeline.md#rules` (no game, franchise, studio or artist is ever named).

The style blocks below describe what the game already ships, as seen in `frontend/public/assets/portraits/` on
2026-12-20. They are a first draft written by an agent from looking at the files, not a style bible the developer
has approved: correct them here when a round comes back off-style.

## [STYLE] dialogue portrait

> Hand-inked character portrait in a sketchbook style: heavy black ink outlines, dense cross-hatching for shadow,
> a muted grey-green wash with very little colour, one cold pale accent light. Head and shoulders, facing the viewer,
> upright 7:10 format. A plain pale grey mat border around the picture, like a mounted drawing. Dark medieval fantasy.

## [NEG] dialogue portrait

> No text, no signature, no watermark. Not a photo, not a 3D render, not glossy, not anime. No bright saturated
> colours. One character only. No modern clothing or objects.

## [VIEW] expression set

One request per expression, same character, same framing, same light. The eight the game uses:
`neutral`, `happy`, `sad`, `angry`, `surprised`, `skeptical`, `concerned`, `curious`
(`python tools/art/portrait_fit.py --missing` lists the gaps).

## [STYLE] creature sprite (pixel)

> 16-bit era pixel art game sprite, side view, limited palette, dark selective outline, light from the top left,
> flat plain solid background, no anti-aliasing, chunky readable silhouette. Dark medieval fantasy.

## Subjects

### P-GORRAN: Gorran (ally)

Subject as drawn in the two shipped portraits (`gorran/neutral.png`, `gorran/angry.png`): a golem of cracked grey
stone plates, a faceted angular head with a jagged crest, deep-set eyes that glow pale blue-white, massive slab
shoulders, a cave behind him. Check `docs/lore/` for his canon before writing an expression's wording: a stone face
shows feeling through the eyes' glow, the tilt of the head and the set of the shoulders more than through a mouth.
Missing: happy, sad, surprised, skeptical, concerned, curious.
