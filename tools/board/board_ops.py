#!/usr/bin/env python3
"""Prepare candidates for the Heart of Virtue board (the review artifact): its Art review and Sound review tabs.

The board is an artifact, not part of the repo. Its page and media live in a folder outside the worktrees
($HOV_BOARD_DIR, default: `_board` beside the worktree folders) and its content in the artifact's database. This
tool does the two parts a script can do: it puts review copies of the files into the board folder (art as JPEG or
PNG at most 1200 px, sound as MP3) and prints the database document to write. An agent then publishes the new files
(publish_files) and writes the document (db_write) with the artifact tools; nothing here goes on the network.

Usage:
  python tools/board/board_ops.py art  --item gorran-sad --title "Gorran: sad" --brief "..." [--lane Portraits]
        [--pixel] reports/concepts/gorran_sad/gorran_sad_1.png reports/concepts/gorran_sad/gorran_sad_2.png
  python tools/board/board_ops.py art  --item cave-bat-fly --title "Cave bat: fly" --sheet 4x1 --fps 8 [--frames 4]
        reports/concepts/cave_bat/fly_1.png       a sprite sheet: each one is posted with a looping GIF of its
        frames at the game's speed. Take COLSxROWS, the frame count and the fps from the game's animation data.
  python tools/board/board_ops.py sound --item chest-open --cue "chest_open" --family "Pilot SFX" --ask "Which take?"
        [--current frontend/public/assets/sounds/sfx/x.wav] reports/sfx/chest_open/chest_open_v0.wav ...

Each candidate's label is its file stem; the record beside a file fills the note (generator and date for art;
level, peak and length for sound): `<file>.provenance.json`, else `<stem>.json`, else `<file>.record.json`. The printed JSON is
{"collection", "id", "doc", "files": [paths to publish, relative to the board folder]}.

Hard rule (docs/audio/sfx-pipeline.md): this tool never opens, draws or describes audio; it only transcodes it,
and it refuses audio that holds Sonniss or Freesound samples (the board is a hosted page an agent publishes).
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SAFE = re.compile(r"[^A-Za-z0-9_.\-]+")  # the page only serves art/ and audio/ files with these characters
MAX_PX = 1200
JPEG_QUALITY = 88
MP3_BITRATE = "128k"
ART_DIR, AUDIO_DIR = "art", "audio"
ITEM_ID = re.compile(r"[a-z0-9][a-z0-9-]*")
SIDECAR_SUFFIXES = (".provenance.json", ".json", ".record.json")  # tried in this order
GIF_TARGET_PX = 384  # a frame is enlarged (whole factor) towards this size
GIF_MAX_SCALE = 8
GIF_MAX_FPS = 50  # a GIF frame cannot be shown for less than 20 ms
ORIGINALS = ("audio", "sfx_src")  # third-party sample originals
OPEN_ORIGINALS = "kenney"  # the one source whose audio may be shown anywhere
INSTALLED_PROVENANCE = ("data", "sfx", "provenance")


class BoardError(Exception):
    pass


def board_dir():
    return os.environ.get("HOV_BOARD_DIR") or os.path.join(os.path.dirname(ROOT), "_board")


def stem(path):
    return os.path.splitext(os.path.basename(path))[0]


def safe_name(item, path, ext):
    return SAFE.sub("_", "%s__%s" % (item, stem(path))) + ext


def place(out_dir, subdir, item, src, ext, taken):
    """-> (path relative to the board folder, absolute destination) of one review copy. Two inputs that would land
    on one name (same stem in two folders, "a b" and "a_b") are refused: the reviewer would judge the wrong file."""
    rel = "%s/%s" % (subdir, safe_name(item, src, ext))
    key = rel.lower()  # the board folder is on a file system that ignores case
    if key in taken:
        raise BoardError("%s and %s would both be posted as %s: rename one" % (taken[key], src, rel))
    taken[key] = src
    return rel, os.path.join(out_dir, subdir, os.path.basename(rel))


def sidecar(path):
    """The record beside a file, first of SIDECAR_SUFFIXES that reads as a JSON object; {} when there is none."""
    for p in sidecar_paths(path):
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError) as e:
            print("board_ops: cannot read %s (%s); its note is left out" % (p, e), file=sys.stderr)
            continue
        if isinstance(rec, dict):
            return rec
    return {}


def art_note(rec):
    bits = [str(rec[k]) for k in ("generator", "date") if rec.get(k)]
    if rec.get("seed") is not None:
        bits.append("seed %s" % rec["seed"])
    return "; ".join(bits)


def sound_meta(rec):
    m = rec.get("metrics") if isinstance(rec.get("metrics"), dict) else rec
    bits = []
    for key, fmt in (("level_dbfs", "%.1f dBFS"), ("peak_dbfs", "peak %.1f"), ("len_s", "%.2f s"),
                     ("lufs", "%.1f LUFS"), ("true_peak_dbtp", "%.1f dBTP")):
        if isinstance(m.get(key), (int, float)):
            bits.append(fmt % m[key])
    return ", ".join(bits)


def copy_art(src, dst, pixel):
    from PIL import Image
    with Image.open(src) as im:
        if dst.endswith(".png"):
            im = im.convert("RGBA")  # a sprite's transparent background stays transparent
        else:
            im = im.convert("RGB")
        if max(im.size) > MAX_PX:
            im.thumbnail((MAX_PX, MAX_PX), Image.NEAREST if pixel else Image.LANCZOS)
        if dst.endswith(".png"):
            im.save(dst, optimize=True)
        else:
            im.save(dst, quality=JPEG_QUALITY)


def parse_sheet(text):
    """--sheet COLSxROWS -> (cols, rows)."""
    m = re.fullmatch(r"([1-9][0-9]?)x([1-9][0-9]?)", text or "")
    if not m:
        raise BoardError("--sheet takes COLSxROWS, for example 4x1: %r" % text)
    return int(m.group(1)), int(m.group(2))


def sheet_frames(im, cols, rows, count=None):
    """The frames of a sprite sheet, read left to right, top to bottom. The sheet must divide evenly."""
    w, h = im.size
    if w % cols or h % rows:
        raise BoardError("a %d x %d sheet does not divide into %d x %d frames" % (w, h, cols, rows))
    fw, fh = w // cols, h // rows
    total = cols * rows
    count = total if count is None else count
    if not 1 <= count <= total:
        raise BoardError("--frames %d: the sheet holds %d" % (count, total))
    return [im.crop(((i % cols) * fw, (i // cols) * fh, (i % cols + 1) * fw, (i // cols + 1) * fh))
            for i in range(count)]


def gif_frame_ms(fps):
    """The time one frame is shown. A GIF stores it in steps of 10 ms, and browsers slow anything under 20 ms down,
    so the nearest step is used and the card says what it is: 8 fps (125 ms) plays at 120 ms a frame."""
    if not 1 <= fps <= GIF_MAX_FPS:
        raise BoardError("--fps %s: 1 to %d (the speed the game plays this animation at)" % (fps, GIF_MAX_FPS))
    return max(20, int(round(100.0 / fps)) * 10)


def write_sheet_gif(src, dst, cols, rows, fps, count=None):
    """A looping GIF of the sheet's frames at the game's speed (fps), enlarged by a whole factor with hard pixels so
    a small sprite can be judged. Transparent pixels stay transparent."""
    from PIL import Image
    frame_ms = gif_frame_ms(fps)
    with Image.open(src) as im:
        frames = sheet_frames(im.convert("RGBA"), cols, rows, count)
    scale = max(1, min(GIF_MAX_SCALE, GIF_TARGET_PX // max(frames[0].size)))
    out = []
    for fr in frames:
        if scale > 1:
            fr = fr.resize((fr.width * scale, fr.height * scale), Image.NEAREST)
        out.append(fr)
    out[0].save(dst, save_all=True, append_images=out[1:], duration=frame_ms, loop=0, disposal=2)
    return len(out), frame_ms


def copy_sound(src, dst, run=subprocess.run):
    # one audio stream, no tags: a source file's title, comment or cover art has no business on the board
    run(["ffmpeg", "-v", "error", "-y", "-i", src, "-map", "0:a:0", "-map_metadata", "-1",
         "-codec:a", "libmp3lame", "-b:a", MP3_BITRATE, dst], check=True)


def sidecar_paths(path):
    return (path + SIDECAR_SUFFIXES[0], os.path.splitext(path)[0] + SIDECAR_SUFFIXES[1], path + SIDECAR_SUFFIXES[2])


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def restricted_reason(src, root=ROOT):
    """Why this audio may not be posted, or None. The board is a hosted page that an agent publishes, so the hard
    rule applies: audio holding a source the allowlist marks ai_exposure "forbidden" (Sonniss, Freesound), and the
    originals themselves, stay off it. Such takes are judged on the local audition page instead.

    Every record that exists for the file is read: the ones beside it and, for an installed cue, the one in
    data/sfx/provenance/. The check fails closed: a record that cannot be read, an SFX render record (it has "cue")
    that does not say ai_restricted_audio false in so many words, or one whose hash is not this file's, refuses."""
    full = os.path.realpath(src)
    originals = os.path.realpath(os.path.join(root, *ORIGINALS))
    if full.startswith(originals + os.sep) and not full.startswith(os.path.join(originals, OPEN_ORIGINALS) + os.sep):
        return "it is a third-party original under %s/" % "/".join(ORIGINALS)
    paths = list(sidecar_paths(src)) + [os.path.join(root, *INSTALLED_PROVENANCE, stem(src) + ".json")]
    for p in paths:
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            return "its record %s cannot be read, so it cannot be shown to be free of restricted audio" % p
        if not isinstance(rec, dict):
            continue  # not a provenance record
        if rec.get("ai_restricted_audio") is True:
            return "its record says it holds AI-restricted sample audio"
        if "cue" in rec:  # an SFX render record: it must clear this very file
            if rec.get("ai_restricted_audio") is not False:
                return "its SFX record does not say whether it holds AI-restricted audio"
            if rec.get("sha256") != sha256_file(src):
                return "its SFX record describes another file (sha256 differs): render it again"
    return None


def cmd_art(a, out_dir=None):
    out_dir = out_dir or board_dir()
    sheet = parse_sheet(a.sheet) if getattr(a, "sheet", None) else None
    if sheet and not getattr(a, "fps", None):
        raise BoardError("--sheet needs --fps: the speed the game plays this animation at (not a guess)")
    os.makedirs(os.path.join(out_dir, ART_DIR), exist_ok=True)
    cands, files, taken = [], [], {}
    pixel = a.pixel or bool(sheet)  # a sprite sheet is pixel art: PNG, hard pixels
    for i, src in enumerate(a.files):
        rel, dst = place(out_dir, ART_DIR, a.item, src, ".png" if pixel else ".jpg", taken)
        copy_art(src, dst, pixel)
        cand = {"id": "c%d" % (i + 1), "label": stem(src), "file": rel}
        note = art_note(sidecar(src))
        if note:
            cand["note"] = note
        if pixel:
            cand["px"] = True
        cands.append(cand)
        files.append(rel)
        if sheet:  # every sheet is posted with its animation beside it
            gif_rel, gif_dst = place(out_dir, ART_DIR, a.item, stem(src) + "_anim", ".gif", taken)
            n, frame_ms = write_sheet_gif(src, gif_dst, sheet[0], sheet[1], a.fps, getattr(a, "frames", None))
            cands.append({"id": "c%d-anim" % (i + 1), "label": "%s: animation" % stem(src), "file": gif_rel,
                          "note": "%d frames, game speed %g fps; this GIF shows each frame for %d ms, looping"
                                  % (n, a.fps, frame_ms), "px": True, "ref": True})
            files.append(gif_rel)
    doc = {"title": a.title, "brief": a.brief or "", "lane": a.lane, "laneOrder": a.lane_order, "order": a.order,
           "status": "review", "cands": cands, "postedAt": a.now}
    return {"collection": "art", "id": a.item, "doc": doc, "files": files}


def cmd_sound(a, out_dir=None, run=subprocess.run, root=ROOT):
    out_dir = out_dir or board_dir()
    takes = ([(a.current, True)] if a.current else []) + [(f, False) for f in a.files]
    for src, _ in takes:  # before anything is written
        why = restricted_reason(src, root)
        if why:
            raise BoardError("%s is not posted: %s. Review it on the local audition page "
                             "(tools/audio/sfx_audition.py)." % (src, why))
    os.makedirs(os.path.join(out_dir, AUDIO_DIR), exist_ok=True)
    cells, files, taken, number = [], [], {}, 0
    for src, is_ref in takes:
        rel, dst = place(out_dir, AUDIO_DIR, a.item, src, ".mp3", taken)
        copy_sound(src, dst, run)
        if not is_ref:
            number += 1  # take ids do not move when a reference is added or dropped
        cell = {"id": "ref" if is_ref else "t%d" % number, "file": rel,
                "label": "In the game now" if is_ref else stem(src)}
        meta = sound_meta(sidecar(src))
        if meta:
            cell["meta"] = meta
        if is_ref:
            cell["ref"] = True
        cells.append(cell)
        files.append(rel)
    doc = {"cue": a.cue, "family": a.family, "famOrder": a.family_order, "order": a.order, "status": "review",
           "ask": a.ask or "", "note": a.note or "", "cells": cells, "postedAt": a.now}
    return {"collection": "sound", "id": a.item, "doc": doc, "files": files}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("art", "sound"):
        p = sub.add_parser(name)
        p.add_argument("--item", required=True, help="document id: lowercase letters, digits, hyphens")
        p.add_argument("--order", type=int, default=0)
        p.add_argument("files", nargs="+")
        if name == "art":
            p.add_argument("--title", required=True)
            p.add_argument("--brief")
            p.add_argument("--lane", default="Candidates")
            p.add_argument("--lane-order", type=int, default=0)
            p.add_argument("--pixel", action="store_true", help="pixel art: PNG, nearest-neighbour, shown crisp")
            p.add_argument("--sheet", help="COLSxROWS: the files are sprite sheets; each also gets an animated GIF")
            p.add_argument("--fps", type=float, help="with --sheet: the speed the game plays the animation at")
            p.add_argument("--frames", type=int, help="with --sheet: frames used, when the last row is not full")
        else:
            p.add_argument("--cue", required=True)
            p.add_argument("--family", default="Candidates")
            p.add_argument("--family-order", type=int, default=0)
            p.add_argument("--ask")
            p.add_argument("--note")
            p.add_argument("--current", help="the file in the game now, shown first as the reference")
    a = ap.parse_args(argv)
    if not ITEM_ID.fullmatch(a.item):
        ap.error("--item must be lowercase letters, digits and hyphens")
    a.now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    try:
        out = cmd_art(a) if a.cmd == "art" else cmd_sound(a)
    except (BoardError, OSError, subprocess.CalledProcessError) as e:
        print("board_ops: %s" % e, file=sys.stderr)
        return 2
    json.dump(out, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
