#!/usr/bin/env python3
"""Add a downloaded sample or a MOSS layer to the SFX sources registry (docs/audio/sfx-pipeline.md#adding-a-source).
The DEVELOPER runs this right after downloading; it never goes on the network and never reads the audio itself (it
copies and hashes bytes). It stores the file under audio/sfx_src/<source>/, the licence page you saved under
data/sfx/licences/<source>/, and writes one record to data/sfx/sources.json. Then it runs the licence gate on the new
record and prints what (if anything) still blocks it.

Heart of Virtue: a source that is not "enabled": true in data/sfx/allowlist.json is refused before anything is copied
(exit 2). This repo is public: audio/sfx_src/ is git-ignored except kenney/, so only Kenney CC0 originals are ever
committed.

  python tools/audio/sfx_add_source.py kenney   --file DL/impactMetal_000.ogg --pack-url https://kenney.nl/assets/impact-sounds \\
         --licence-file DL/License.txt
  python tools/audio/sfx_add_source.py sonniss  --file DL/x.wav --bundle-year 2026 --bundle-url URL --library "Publisher - Library" \\
         --licence-page DL/sonniss-licence.html
  python tools/audio/sfx_add_source.py freesound --file DL/123456__user__name.wav --api-json DL/123456.json \\
         --licence-page DL/cc0-legalcode.html
  python tools/audio/sfx_add_source.py moss     --file OUT/layer.wav --meta OUT/layer_meta.json --licence-page DL/apache-2.0.txt \\
         --weights W/transformer.safetensors W/vae.pth ... [--workflow OUT/workflow.json]
  python tools/audio/sfx_add_source.py vet-uploader --username NAME --note "why this account passed the check"
  python tools/audio/sfx_add_source.py pin-moss --weights W/transformer.safetensors W/vae.pth ...
  python tools/audio/sfx_add_source.py audit [--allow-absent]
Common options: --id ID (default from the file name), --retrieved YYYY-MM-DD (default today), --notes TEXT.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sfx_sources as srcs  # noqa: E402

SNAP_DIR = srcs.SNAPSHOT_DIRS["licence_snapshot"]
API_DIR = srcs.SNAPSHOT_DIRS["api_json"]
WORKFLOW_DIR = srcs.SNAPSHOT_DIRS["workflow_json"]
ID_RE = re.compile(r"[a-z0-9][a-z0-9_]*")  # a record id becomes a file name: nothing else is accepted
FREESOUND_ID_RE = re.compile(r"[0-9]+")


def slug(s):
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:60] or "sample"


def iso_date_arg(text):
    """argparse type of --retrieved: the gate compares it as a date, so it has to be one."""
    if srcs.iso_date(text) is None:
        raise argparse.ArgumentTypeError("%r is not a YYYY-MM-DD date" % text)
    return srcs.iso_date(text).isoformat()


def write_json(path, data):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def store(root, src_path, rel_dir, name):
    """Copy a file into the repo (never overwriting a different file, never outside rel_dir); returns
    {path, sha256}."""
    dest_rel = "%s/%s" % (rel_dir, name)
    if not srcs.inside_folder(dest_rel, rel_dir):
        raise SystemExit("refusing to write outside %s/: %r" % (rel_dir, name))
    dest = os.path.join(root, dest_rel)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    h = srcs.sha256_file(src_path)
    if os.path.exists(dest) and srcs.sha256_file(dest) != h:
        raise SystemExit("refusing to overwrite %s with a different file" % dest_rel)
    shutil.copyfile(src_path, dest)
    return {"path": dest_rel, "sha256": h}


def store_snapshot(root, src_path, source):
    """Licence pages are shared by many samples: stored once, named by their hash."""
    h = srcs.sha256_file(src_path)
    ext = os.path.splitext(src_path)[1].lower() or ".txt"
    return store(root, src_path, "%s/%s" % (SNAP_DIR, source), "%s%s" % (h[:16], ext))


def preflight(root, rid, paths):
    """Everything that can refuse an add is checked before the first copy, so a refusal leaves no orphan file."""
    if not ID_RE.fullmatch(rid):
        raise SystemExit("id %r: lower-case letters, digits and \"_\" only" % rid)
    for p in paths:
        if not os.path.isfile(p):
            raise SystemExit("no such file: %s" % p)
    if rid in srcs.load_sources(srcs.sources_path(root)).get("sources", {}):
        raise SystemExit("a record %s already exists" % rid)


def add_record(root, rec):
    path = srcs.sources_path(root)
    data = srcs.load_sources(path)
    data.setdefault("sources", {})
    if rec["id"] in data["sources"]:
        raise SystemExit("a record %s already exists" % rec["id"])
    data["sources"][rec["id"]] = rec
    data["sources"] = dict(sorted(data["sources"].items()))
    write_json(path, data)


def require_enabled(allow, source):
    """Nothing is copied into the repo for a source the developer has not switched on for this game."""
    if not srcs.source_enabled(allow, source):
        raise SystemExit(srcs.disabled_message("sfx_add_source", source))


def sample_record(args, root, allow, source, licence_path, uploader, source_url, rid=None, extra=None):
    """Store one downloaded sample and its licence page, and write its record. rid: the record id when the caller
    has already worked it out (Freesound names it after the sound's number)."""
    require_enabled(allow, source)
    rid = rid or args.id or "%s_%s" % (source, slug(os.path.splitext(os.path.basename(args.file))[0]))
    preflight(root, rid, [args.file, licence_path])
    ext = os.path.splitext(args.file)[1].lower()
    stored = store(root, args.file, "%s/%s" % (srcs.SAMPLE_DIR, source), rid + ext)
    rec = {
        "id": rid,
        "source": source,
        "file": stored["path"],
        "sha256": stored["sha256"],
        "original_name": os.path.basename(args.file),
        "source_url": source_url,
        "uploader": uploader,
        "licence": current_licence(allow, source),
        "retrieved": args.retrieved,
        "licence_snapshot": store_snapshot(root, licence_path, source),
        "tool_chain": ["downloaded file stored unchanged; decoded at render time by ffmpeg to mono at the render rate"],
        "ai_exposure": "none",
        "notes": args.notes or "",
    }
    rec.update(extra or {})
    add_record(root, rec)
    return rec


def report(rec, allow, root):
    """The add is done; say whether the gate accepts the record yet (it may still wait on a developer step such as
    vetting an uploader, which is why this warns instead of refusing)."""
    errs = srcs.record_errors(rec, allow, root)
    print("added %s -> %s" % (rec["id"], rec["file"]))
    if errs:
        print("NOT usable yet (the renderer will refuse it):")
        for e in errs:
            print("  - " + e)
        return 1
    conf = srcs.source_conf(allow, rec["source"])
    print("passes the licence gate. Use it in a recipe layer: {\"type\": \"%s\", \"ref\": \"%s\", \"role\": \"%s\"}"
          % (conf.get("layer_type", "sample"), rec["id"], "texture" if conf.get("texture_only") else "body"))
    return 0


def current_licence(allow, source):
    """The licence a new download falls under: the LAST entry of the source's "licences" list (keep it newest
    last)."""
    x = allow["sources"][source]["licences"][-1]
    return {"name": x["name"], "version": x["version"], "url": x["url"]}


def weights_hashes(paths):
    """{file name: sha256} of the MOSS weight files; the gate compares a record's map with the pinned one."""
    return {os.path.basename(w): srcs.sha256_file(w) for w in paths}


def cmd_kenney(args, root):
    allow = srcs.load_allowlist(srcs.allowlist_path(root))
    rec = sample_record(args, root, allow, "kenney", args.licence_file, "Kenney (kenney.nl)", args.pack_url)
    return report(rec, allow, root)


def cmd_sonniss(args, root):
    allow = srcs.load_allowlist(srcs.allowlist_path(root))
    rec = sample_record(args, root, allow, "sonniss_gdc", args.licence_page, args.library, args.bundle_url,
                        extra={"bundle_year": args.bundle_year})
    return report(rec, allow, root)


def cmd_freesound(args, root):
    allow = srcs.load_allowlist(srcs.allowlist_path(root))
    require_enabled(allow, "freesound")
    with open(args.api_json, encoding="utf-8") as f:
        api = json.load(f)
    fid = str(api.get("id", ""))
    if not FREESOUND_ID_RE.fullmatch(fid):  # it comes from a downloaded file and becomes a file name
        raise SystemExit("the API JSON has no numeric sound id (%r)" % fid)
    rid = args.id or "fs%s" % fid
    preflight(root, rid, [args.file, args.licence_page])
    api_stored = store(root, args.api_json, API_DIR, "%s.json" % fid)
    rec = sample_record(
        args, root, allow, "freesound", args.licence_page, api.get("username", ""),
        api.get("url", "https://freesound.org/s/%s/" % fid), rid=rid,
        extra={"freesound_id": fid, "api_license": api.get("license", ""), "api_json": api_stored,
               "genai_pref": args.genai_pref or ""})
    return report(rec, allow, root)


def cmd_moss(args, root):
    allow = srcs.load_allowlist(srcs.allowlist_path(root))
    conf = allow["sources"][srcs.MOSS_SOURCE]
    require_enabled(allow, srcs.MOSS_SOURCE)
    with open(args.meta, encoding="utf-8") as f:
        meta = json.load(f)
    rid = args.id or "moss_%s" % slug(os.path.splitext(os.path.basename(args.file))[0])
    preflight(root, rid, [args.file, args.licence_page] + list(args.weights) + ([args.workflow] if args.workflow else []))
    stored = store(root, args.file, "%s/%s" % (srcs.SAMPLE_DIR, srcs.MOSS_SOURCE),
                   rid + os.path.splitext(args.file)[1].lower())
    rec = {
        "id": rid,
        "source": srcs.MOSS_SOURCE,
        "file": stored["path"],
        "sha256": stored["sha256"],
        "model": meta.get("model", conf["model"]),
        "revision": meta.get("revision", ""),
        "weights_sha256": weights_hashes(args.weights),
        "prompt": meta.get("prompt", ""),
        "negative_prompt": meta.get("negative_prompt", ""),
        "seed": meta.get("seed"),
        "settings": {k: meta.get(k) for k in ("seconds", "steps", "cfg_scale", "sigma_shift", "dtype",
                                              "weight_quantization", "append_duration_suffix", "device", "gpu",
                                              "driver", "torch")},
        "offline": meta.get("local_files_only") is True,  # the JSON value true and nothing else ("false" is a string)
        "code": meta.get("code", {}),
        "licence": current_licence(allow, srcs.MOSS_SOURCE),
        "licence_snapshot": store_snapshot(root, args.licence_page, srcs.MOSS_SOURCE),
        "generated": args.retrieved,
        "prompt_check": "pass" if args.prompt_checked else "",
        "ai_exposure": "generated",
        "disclosed_in": conf.get("disclosure_date"),
        "notes": args.notes or "",
    }
    if args.workflow:
        rec["workflow_json"] = store(root, args.workflow, WORKFLOW_DIR, rid + ".json")
    add_record(root, rec)
    return report(rec, allow, root)


def cmd_vet(args, root):
    p = srcs.allowlist_path(root)
    allow = srcs.load_allowlist(p)
    vetted = allow["sources"]["freesound"].setdefault("vetted_uploaders", [])
    if any(u["username"] == args.username for u in vetted):
        print("%s is already vetted" % args.username)
        return 0
    vetted.append({"username": args.username, "vetted": args.retrieved, "note": args.note})
    write_json(p, allow)
    print("vetted Freesound uploader %s" % args.username)
    return 0


def cmd_pin(args, root):
    p = srcs.allowlist_path(root)
    allow = srcs.load_allowlist(p)
    allow["sources"][srcs.MOSS_SOURCE]["weights_sha256"] = weights_hashes(args.weights)
    write_json(p, allow)
    print("pinned %d MOSS weight files" % len(args.weights))
    return 0


def cmd_audit(args, root):
    allow = srcs.load_allowlist(srcs.allowlist_path(root))
    errs = srcs.audit_registry(allow, srcs.load_sources(srcs.sources_path(root)), root, absent_ok=args.allow_absent)
    for e in errs:
        print("  - " + e)
    print("audit: %s" % ("FAIL" if errs else "ok"))
    return 1 if errs else 0


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=srcs.ROOT, help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--id")
        p.add_argument("--retrieved", type=iso_date_arg, default=datetime.date.today().isoformat())
        p.add_argument("--notes")

    p = sub.add_parser("kenney")
    common(p)
    p.add_argument("--file", required=True)
    p.add_argument("--pack-url", required=True)
    p.add_argument("--licence-file", required=True, help="the License.txt shipped in the pack")
    p = sub.add_parser("sonniss")
    common(p)
    p.add_argument("--file", required=True)
    p.add_argument("--bundle-year", required=True)
    p.add_argument("--bundle-url", required=True)
    p.add_argument("--library", required=True, help="publisher and library name inside the bundle")
    p.add_argument("--licence-page", required=True, help="the licence page saved from the browser on the download day")
    p = sub.add_parser("freesound")
    common(p)
    p.add_argument("--file", required=True)
    p.add_argument("--api-json", required=True, help="the raw APIv2 sound instance JSON saved on the download day")
    p.add_argument("--licence-page", required=True, help="the CC0 1.0 legal code page saved from the browser")
    p.add_argument("--genai-pref", help="the uploader's Gen AI preference shown on the day, if any")
    p = sub.add_parser("moss")
    common(p)
    p.add_argument("--file", required=True, help="the raw output WAV as generated")
    p.add_argument("--meta", required=True, help="generation metadata JSON (prompt, seed, settings, revision, ...)")
    p.add_argument("--licence-page", required=True)
    p.add_argument("--weights", nargs="+", required=True, help="the local weight files used")
    p.add_argument("--workflow")
    p.add_argument("--prompt-checked", action="store_true",
                   help="you read the prompt: it names no film, game, brand or library")
    p = sub.add_parser("vet-uploader")
    common(p)
    p.add_argument("--username", required=True)
    p.add_argument("--note", required=True)
    p = sub.add_parser("pin-moss")
    p.add_argument("--weights", nargs="+", required=True)
    p = sub.add_parser("audit")
    p.add_argument("--allow-absent", action="store_true",
                   help="do not fail on a missing original of a git-ignored source (a clone without the originals)")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    fn = {"kenney": cmd_kenney, "sonniss": cmd_sonniss, "freesound": cmd_freesound, "moss": cmd_moss,
          "vet-uploader": cmd_vet, "pin-moss": cmd_pin, "audit": cmd_audit}[args.cmd]
    try:
        return fn(args, args.root)
    except SystemExit as e:
        if isinstance(e.code, str):  # a refusal with a message: print it and return 2 (callable from tests)
            print("sfx_add_source: %s" % e.code, file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    sys.exit(main())
