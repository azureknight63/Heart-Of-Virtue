#!/usr/bin/env python3
"""Fit a picked portrait concept to the game's dialogue-portrait size and install it.

Stage 5 of docs/art/pipeline.md. A concept never ships as it is: this is the step that makes the shipped file.

Usage:
  python tools/art/portrait_fit.py art/concepts/gorran/gorran_pgorran_sad_codex_2026-12-21.png \
      --char gorran --emotion sad [--crop X Y W H] [--force] [--out-root DIR]
  python tools/art/portrait_fit.py --missing

The source must be a promoted concept under art/concepts/ (with its sidecar .json): only what the developer picked
is installed. It is cropped to the portrait's proportions (centre crop, or --crop in source pixels), scaled to
328 x 468 with Lanczos and written to frontend/public/assets/portraits/<char>/<emotion>.png. A provenance record goes
to art/portraits/<char>_<emotion>.json (source concept and its hash, crop, output hash). An existing portrait is
never overwritten without --force.

--missing lists, per character folder, the emotions that have no file yet.
"""
import argparse
import hashlib
import json
import os
import re
import sys

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SIZE = (328, 468)  # every shipped portrait (frontend/public/assets/portraits/*/<emotion>.png)
EMOTIONS = ("neutral", "happy", "sad", "angry", "surprised", "skeptical", "concerned", "curious")
PORTRAITS = os.path.join("frontend", "public", "assets", "portraits")
CONCEPTS = os.path.join("art", "concepts")
RECORDS = os.path.join("art", "portraits")
CHAR = re.compile(r"^[a-z][a-z0-9-]{1,31}$")  # folder names as shipped: gorran, votha-krr


class FitError(Exception):
    pass


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def centre_crop_box(w, h, size=SIZE):
    """The largest box of the portrait's proportions, centred across and kept to the top third down (faces sit high)."""
    want = size[0] / size[1]
    if w / h > want:
        cw = int(round(h * want))
        return ((w - cw) // 2, 0, cw, h)
    ch = int(round(w / want))
    return (0, (h - ch) // 3, w, ch)


def fit(im, crop=None, size=SIZE):
    w, h = im.size
    x, y, cw, ch = crop or centre_crop_box(w, h, size)
    if cw <= 0 or ch <= 0 or x < 0 or y < 0 or x + cw > w or y + ch > h:
        raise FitError("crop %s is outside the %d x %d source" % ((x, y, cw, ch), w, h))
    if abs(cw / ch - size[0] / size[1]) > 0.01:
        raise FitError("crop %d x %d is not the portrait's proportions (%d:%d)" % (cw, ch, size[0], size[1]))
    if cw < size[0] or ch < size[1]:
        raise FitError("crop is %d x %d px: smaller than the portrait (%d x %d px), it would be scaled up"
                       % (cw, ch, size[0], size[1]))
    return im.convert("RGB").crop((x, y, x + cw, y + ch)).resize(size, Image.LANCZOS), (x, y, cw, ch)


def install(src, char, emotion, crop=None, force=False, root=ROOT, out_root=None):
    """-> the written portrait path. root holds art/concepts; out_root (default: root) receives the portrait and
    its record, so a trial into another folder never replaces the repo's real record."""
    out_root = out_root or root
    if not CHAR.fullmatch(char):
        raise FitError("character folder must be lowercase letters, digits or hyphens: %r" % char)
    if emotion not in EMOTIONS:
        raise FitError("emotion must be one of: " + ", ".join(EMOTIONS))
    full = os.path.realpath(src)
    concepts = os.path.realpath(os.path.join(root, CONCEPTS))
    if not full.startswith(concepts + os.sep):
        raise FitError("the source must be a promoted concept under art/concepts/ (concept_gen.py promote): " + src)
    if not os.path.isfile(full) or not os.path.isfile(full[:-4] + ".json"):
        raise FitError("source or its sidecar .json not found: " + src)
    dst = os.path.join(out_root, PORTRAITS, char, emotion + ".png")
    if os.path.exists(dst) and not force:
        raise FitError("already exists (pass --force to replace it): " + dst)
    try:
        with Image.open(full) as im:
            out, box = fit(im, crop)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        out.save(dst, optimize=True)
    except OSError as e:  # PIL reports an unreadable image as an OSError
        raise FitError("cannot read or write the image: %s" % e)
    rec = {"character": char, "emotion": emotion,
           "file": os.path.join(PORTRAITS, char, emotion + ".png").replace(os.sep, "/"),
           "sha256": sha256_file(dst), "size": list(SIZE),
           "source": {"file": os.path.relpath(full, os.path.realpath(root)).replace(os.sep, "/"),
                      "sha256": sha256_file(full), "crop_xywh": list(box)},
           "tool": "tools/art/portrait_fit.py (centre or given crop, Lanczos)", "made_with_ai": True}
    rec_path = os.path.join(out_root, RECORDS, "%s_%s.json" % (char, emotion))
    os.makedirs(os.path.dirname(rec_path), exist_ok=True)
    with open(rec_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(rec, f, indent=1)
    return dst


def missing(out_root=ROOT):
    """{character: [emotions with no file]} for every character folder that lacks one."""
    base = os.path.join(out_root, PORTRAITS)
    out = {}
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        d = os.path.join(base, name)
        if os.path.isdir(d):
            gaps = [e for e in EMOTIONS if not os.path.isfile(os.path.join(d, e + ".png"))]
            if gaps:
                out[name] = gaps
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", nargs="?")
    ap.add_argument("--char")
    ap.add_argument("--emotion")
    ap.add_argument("--crop", type=int, nargs=4, metavar=("X", "Y", "W", "H"))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--out-root", help="write the portrait under this tree instead of the repo (a trial)")
    ap.add_argument("--missing", action="store_true")
    a = ap.parse_args(argv)
    if a.missing:
        for name, gaps in missing(a.out_root or ROOT).items():
            print("%s: %s" % (name, ", ".join(gaps)))
        return 0
    if not (a.src and a.char and a.emotion):
        ap.error("give a source image, --char and --emotion (or --missing)")
    try:
        print("wrote", install(a.src, a.char, a.emotion, tuple(a.crop) if a.crop else None, a.force,
                               out_root=a.out_root))
    except FitError as e:
        print("portrait_fit: %s" % e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
