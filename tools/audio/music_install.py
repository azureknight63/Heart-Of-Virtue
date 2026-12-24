"""Heart of Virtue music install: a mastered WAV becomes the MP3 the client plays, with its provenance file.

  python tools/audio/music_install.py install MASTERED.wav --id TRACK_KEY --title "Title" --record RENDER.record.json
                                              [--edit OUT.wav.edit.json] [--subdir bgm] [--force]

It needs MASTERED.wav.master.json beside the WAV (so the file came out of `music_master.py master` and has not
changed since), a render record from `music_gen.py` (text only; a cloud render also carries its dated terms
check), and an unbroken chain of hashes: render -> (edit ->) master. It encodes with ffmpeg (MP3, 256 kbit/s
constant, 48 kHz, stereo: what most shipped tracks are), measures the MP3 again, and writes
  frontend/public/assets/sounds/<subdir>/<Title>.mp3
  data/music/provenance/<TRACK_KEY>.json
It refuses to replace either without --force. It does NOT edit the client: it prints the BGM_MAP line to add to
frontend/src/context/AudioContext.jsx. How-to: docs/audio/music-pipeline.md.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import music_edit as me  # noqa: E402
import music_master as mm  # noqa: E402

ROOT = mm.ROOT
SOUNDS = ("frontend", "public", "assets", "sounds")
MP3_BITRATE = "256k"
MP3_RATE = 48000
MP3_CLIP_DBTP = 0.0  # an MP3 whose true peak is above full scale is refused; above the cap only warns


class InstallError(Exception):
    pass


def _load_json(path, what):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise InstallError("cannot read %s %s: %s" % (what, path, e))


def encode_command(wav, mp3, title):
    return ["ffmpeg", "-v", "error", "-y", "-i", wav, "-map_metadata", "-1", "-c:a", "libmp3lame",
            "-b:a", MP3_BITRATE, "-ar", str(MP3_RATE), "-ac", "2", "-metadata", "title=%s" % title, mp3]


def bgm_map_line(track_id, subdir, title):
    rel = "/".join(p for p in ("/assets/sounds", subdir, title + ".mp3") if p)
    return "    '%s': getAssetPath('%s')," % (track_id, rel.replace("\\", "\\\\").replace("'", "\\'"))


CLOUD_ENGINE = re.compile(r"lyria|gemini", re.IGNORECASE)  # an engine that only exists as a cloud service


def _is_past_date(value):
    try:
        return datetime.date.fromisoformat(str(value)) <= datetime.date.today()
    except ValueError:
        return False


def _shipped_render_record(render):
    """The render record as it goes into the tracked provenance file: the wrapper's own record (which can hold this
    machine's paths) is cut down to its model and request id; the full one stays beside the render."""
    out = dict(render)
    wrapper = out.pop("wrapper_record", None)
    if isinstance(wrapper, dict):
        out["wrapper_record"] = {k: wrapper[k] for k in ("model", "interaction_id") if k in wrapper}
    return out


def _check_chain(render, edit, master, tv):
    """The render record, the optional edit record and the master record must describe one file's history."""
    if render.get("text_only") is not True or not render.get("prompt") or not render.get("sha256"):
        raise InstallError("the render record is not one from music_gen.py (text_only, prompt, sha256): "
                           "make it with `music_gen.py record` or `music_gen.py lyria`")
    if not isinstance(render.get("cloud"), bool):
        raise InstallError("the render record does not say whether the render was a cloud one (cloud: true or false)")
    cloud = render["cloud"] or "wrapper_record" in render or bool(CLOUD_ENGINE.search(str(render.get("engine", ""))))
    if cloud and not _is_past_date(render.get("terms_checked")):
        raise InstallError("a cloud render without a dated terms check (YYYY-MM-DD, not in the future) does not ship")
    source = master.get("source", {}).get("sha256")
    if not source:
        raise InstallError("the master record does not say which file it was made from (source.sha256)")
    if edit is not None:
        if not edit.get("sha256"):
            raise InstallError("the edit record has no sha256 of its output")
        if edit.get("source", {}).get("sha256") != render["sha256"]:
            raise InstallError("the edit was not cut from the render the record describes (sha256 differs)")
        if source != edit.get("sha256"):
            raise InstallError("the master was not made from this edit (sha256 differs)")
    elif source != render["sha256"]:
        raise InstallError("the master was not made from the render the record describes (sha256 differs); "
                           "if it was edited first, pass --edit OUT.wav.edit.json")
    used = master.get("targets", {})
    band_now = {"lo_hz": tv["band"][0], "hi_hz": tv["band"][1], "cut_db": tv["band_cut"]} if tv.get("band") else None
    if (used.get("lufs") != tv["loudness"] or used.get("true_peak_dbtp") != tv["true_peak"]
            or used.get("band_cut") != band_now):
        raise InstallError("the file was mastered to other targets (%s LUFS, %s dBTP) than data/music/targets.json "
                           "holds now: master it again" % (used.get("lufs"), used.get("true_peak_dbtp")))


def install(mastered, track_id, title, record_path, edit_path=None, root=None, force=False, subdir="bgm",
            today=None):
    """-> (provenance dict, BGM_MAP line). Writes only under `root`."""
    root = root or ROOT
    if not re.fullmatch(r"[a-z][a-z0-9_]*", track_id or ""):
        raise InstallError("--id %r: a track key is lower-case letters, digits and _ (like 'nomad_camp')" % track_id)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ',!&()-]*[A-Za-z0-9!)]", title or ""):
        raise InstallError("--title %r: letters, digits, spaces and ',!&()- only (it becomes the file name)" % title)
    if not re.fullmatch(r"[A-Za-z0-9_-]*", subdir or ""):
        raise InstallError("--subdir %r: one folder name under assets/sounds, or empty" % subdir)
    if not os.path.isfile(mastered):
        raise InstallError("no file %s" % mastered)
    if not os.path.isfile(mastered + ".master.json"):
        raise InstallError("%s.master.json is missing: only the output of `music_master.py master` is installed" %
                           mastered)
    master = _load_json(mastered + ".master.json", "the master record")
    wav_sha = me.sha256_file(mastered)
    if master.get("sha256") != wav_sha:
        raise InstallError("%s changed after it was mastered (sha256 differs from its master record)" % mastered)
    render = _load_json(record_path, "the render record")
    edit = _load_json(edit_path, "the edit record") if edit_path else None
    try:
        tv = mm.targets(root)
    except mm.MasterError as e:
        raise InstallError(str(e))
    _check_chain(render, edit, master, tv)

    dest_dir = os.path.join(root, *SOUNDS, subdir) if subdir else os.path.join(root, *SOUNDS)
    dest = os.path.join(dest_dir, title + ".mp3")
    prov_path = os.path.join(root, "data", "music", "provenance", track_id + ".json")
    for path in (dest, prov_path):
        if os.path.exists(path) and not force:
            raise InstallError("%s exists already (--force replaces it)" % path)
    if shutil.which("ffmpeg") is None:
        raise InstallError("ffmpeg is not on the PATH")

    os.makedirs(dest_dir, exist_ok=True)
    tmp = dest + ".installing.mp3"
    cmd = encode_command(mastered, tmp, title)
    warnings = []
    try:
        subprocess.run(cmd, check=True, capture_output=True)
        got = mm.measure(tmp)
        if got["true_peak_dbtp"] > MP3_CLIP_DBTP:
            raise InstallError("the MP3's true peak is %.2f dBTP, above full scale: master to a lower peak" %
                               got["true_peak_dbtp"])
        if abs(got["lufs"] - tv["loudness"]) > tv["tolerance"]:
            raise InstallError("the MP3 measures %.2f LUFS, more than %g LU from the target %g" % (
                got["lufs"], tv["tolerance"], tv["loudness"]))
        if got["true_peak_dbtp"] > tv["true_peak"]:
            warnings.append("the MP3's true peak %.2f dBTP is above the cap %g dBTP that the WAV met (MP3 encoding "
                            "raises peaks)" % (got["true_peak_dbtp"], tv["true_peak"]))
        os.replace(tmp, dest)
    except subprocess.CalledProcessError as e:
        raise InstallError("ffmpeg failed: %s" % (e.stderr or b"").decode("utf-8", "replace").strip())
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)

    line = bgm_map_line(track_id, subdir, title)
    prov = {"track_key": track_id, "title": title,
            "installed_date": today or datetime.date.today().isoformat(),
            "file": {"path": "/".join(SOUNDS + ((subdir,) if subdir else ()) + (title + ".mp3",)),
                     "sha256": me.sha256_file(dest), "bytes": os.path.getsize(dest), "codec": "mp3",
                     "bitrate": MP3_BITRATE, "sample_rate_hz": MP3_RATE, "channels": 2,
                     "measured": got, "encode": " ".join(encode_command("MASTERED.wav", "OUT.mp3", title))},
            "mastered_wav": {"file": os.path.basename(mastered), "sha256": wav_sha},
            "targets_status": _load_json(os.path.join(root, "data", "music", "targets.json"), "the targets").get(
                "status", ""),
            "warnings": warnings, "bgm_map_line": line.strip(),
            "render": _shipped_render_record(render), "edit": edit, "master": master}
    os.makedirs(os.path.dirname(prov_path), exist_ok=True)
    with open(prov_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(prov, f, indent=1)
    return prov, line


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("install")
    i.add_argument("mastered")
    i.add_argument("--id", required=True, help="the track key maps and events use, e.g. nomad_camp")
    i.add_argument("--title", required=True, help="the track's title; it becomes the MP3's file name")
    i.add_argument("--record", required=True, help="the render's .record.json from music_gen.py")
    i.add_argument("--edit", help="the .edit.json that music_edit.py render wrote, when the render was edited")
    i.add_argument("--subdir", default="bgm", help="folder under frontend/public/assets/sounds (default: bgm)")
    i.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    try:
        prov, line = install(args.mastered, args.id, args.title, args.record, args.edit, force=args.force,
                             subdir=args.subdir)
    except (InstallError, me.EditError, mm.MasterError, OSError, subprocess.CalledProcessError) as e:
        print("music_install: %s" % e, file=sys.stderr)
        return 2
    print("%s: %.2f LUFS integrated, true peak %.2f dBTP, %.1f s" % (
        prov["file"]["path"], prov["file"]["measured"]["lufs"], prov["file"]["measured"]["true_peak_dbtp"],
        prov["file"]["measured"]["length_s"]))
    for w in prov["warnings"]:
        print("warning: %s" % w)
    print("provenance: data/music/provenance/%s.json" % args.id)
    print("Add this line to BGM_MAP in frontend/src/context/AudioContext.jsx (this tool does not edit the client):")
    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
