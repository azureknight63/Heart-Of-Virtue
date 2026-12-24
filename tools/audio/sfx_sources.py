"""Sources registry and licence gate of the SFX pipeline (docs/audio/sfx-pipeline.md#sources-and-the-licence-gate).
Ported from Metal Clash; the Heart of Virtue additions are the per-source "enabled" switch and absent_ok.

data/sfx/allowlist.json  which sources and licence versions are accepted and which of them are switched on
                         ("enabled": true) for this game, the vetted Freesound uploaders, the pinned MOSS weights; the
                         developer edits it (each new source, licence version or switch is a decision).
data/sfx/sources.json    one record per external sample file or AI layer, written by tools/audio/sfx_add_source.py.

check_layer() is the gate: the renderer calls it for every non-synth layer and refuses the cue on any error.
Hard rule: sample audio of Sonniss or Freesound, or a spectrogram or any other picture of it, never goes to any AI
model or service. Nothing in this module reads audio content; it hashes bytes and compares metadata.

This repo is public. Originals live under audio/sfx_src/<source>/ and .gitignore ignores all of it except
audio/sfx_src/kenney/ (the sources marked "originals_in_repo": true in the allowlist; keep the two in step). A record
whose original is absent on this machine and whose source is not committed can be told apart with
original_absent_and_ignored(): sfx_render.py --check skips such a cue, it does not fail it.
"""
import datetime
import hashlib
import json
import os

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
ALLOWLIST = os.path.join(ROOT, "data", "sfx", "allowlist.json")
SOURCES = os.path.join(ROOT, "data", "sfx", "sources.json")
SAMPLE_DIR = "audio/sfx_src"  # repo path of the stored originals (git-ignored except kenney/)
SAMPLE_DIR_KEEP = ("README.md", ".gitkeep")  # files the audit does not count as originals
MOSS_SOURCE = "moss_v2"  # allowlist id of the local AI texture layers
CLIP_LAYER_TYPES = ("sample", "moss")  # recipe layer types that play a stored file, so pass through the gate
# where each kind of evidence file is kept; a record may only point inside its own folder
SNAPSHOT_DIRS = {"licence_snapshot": "data/sfx/licences", "api_json": "data/sfx/freesound_api",
                 "workflow_json": "data/sfx/moss_workflows"}

SAMPLE_FIELDS = ("id", "source", "file", "sha256", "original_name", "source_url", "uploader", "licence", "retrieved",
                 "licence_snapshot", "tool_chain", "ai_exposure")
MOSS_FIELDS = ("id", "source", "file", "sha256", "model", "revision", "weights_sha256", "prompt", "negative_prompt",
               "seed", "settings", "offline", "code", "licence", "licence_snapshot", "generated", "prompt_check",
               "ai_exposure")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def allowlist_path(root=ROOT):
    return os.path.join(root, "data", "sfx", "allowlist.json")


def sources_path(root=ROOT):
    return os.path.join(root, "data", "sfx", "sources.json")


def load_allowlist(path=ALLOWLIST):
    return load_json(path)


def load_sources(path=SOURCES):
    if not os.path.exists(path):
        return {"sources": {}}
    return load_json(path)


def _abs(root, rel):
    return os.path.normpath(os.path.join(root, rel))


def inside_folder(rel, folder):
    """rel is a repo-relative path of a file inside folder once ".." and "." are resolved (never absolute)."""
    rel = str(rel)
    norm = os.path.normpath(rel).replace("\\", "/")
    return not os.path.isabs(rel) and norm.startswith(folder.rstrip("/") + "/")


def in_source_folder(rel, src):
    """rel names a file inside audio/sfx_src/<src>/. A record that says "kenney" but points into another source's
    folder (or out of the tree) would otherwise pass as that enabled source."""
    return inside_folder(rel, "%s/%s" % (SAMPLE_DIR, src))


def iso_date(value):
    """A YYYY-MM-DD value as a date, or None when it is anything else."""
    try:
        return datetime.date.fromisoformat(str(value))
    except ValueError:
        return None


def source_conf(allow, src):
    """The allowlist entry of one source; {} when it has none."""
    return allow.get("sources", {}).get(src) or {}


def _norm(s):
    return " ".join(str(s).lower().replace("-", " ").replace("_", " ").split())


def licence_banned(allow, name):
    n = _norm(name)
    return any(_norm(b) == n or n.startswith(_norm(b) + " ") for b in allow.get("banned_licences", []))


def check_snapshot(rec, root, errs, key="licence_snapshot"):
    snap = rec.get(key)
    if not isinstance(snap, dict):
        errs.append("%s: %s must be an object with path and sha256" % (rec.get("id"), key))
        return
    p = snap.get("path")
    folder = SNAPSHOT_DIRS[key]
    if key == "licence_snapshot":
        folder = "%s/%s" % (folder, rec.get("source"))  # evidence for one source is not evidence for another
    if not p:
        errs.append("%s: %s file missing (%s)" % (rec.get("id"), key, p))
    elif not inside_folder(p, folder):
        errs.append("%s: %s must be a file under %s/ (%s)" % (rec.get("id"), key, folder, p))
    elif not os.path.exists(_abs(root, p)):
        errs.append("%s: %s file missing (%s)" % (rec.get("id"), key, p))
    elif sha256_file(_abs(root, p)) != snap.get("sha256"):
        errs.append("%s: %s hash changed (%s)" % (rec.get("id"), key, p))


def source_enabled(allow, src):
    """A source is switched on for this game only by an explicit "enabled": true in the allowlist."""
    return source_conf(allow, src).get("enabled") is True


def disabled_message(rid, src):
    return ("%s: source %s is disabled for Heart of Virtue (\"enabled\": false in data/sfx/allowlist.json); "
            "only the developer switches a source on" % (rid, src))


def original_absent_and_ignored(rec, allow, root=ROOT):
    """True when the record's original file is not on this machine AND its source's originals are git-ignored (every
    source without "originals_in_repo": true). Such a cue cannot be re-rendered here, which is expected in CI; a
    missing original of a committed source (Kenney) is a real failure and returns False."""
    conf = source_conf(allow, rec.get("source"))
    if conf.get("originals_in_repo") is True or not rec.get("file"):
        return False
    return not os.path.exists(_abs(root, rec["file"]))


def _licence_errors(rec, conf, allow):
    """The record's licence is one the allowlist accepts for this source, and it was obtained while that licence
    version applied. Dates are compared as dates: a free-form "retrieved" is an error, not a pass."""
    rid, lic = rec.get("id", "?"), rec["licence"]
    if not isinstance(lic, dict):
        return ["%s: licence must be an object with name and version" % rid]
    errs = []
    name, version = lic.get("name", ""), lic.get("version")
    if licence_banned(allow, name):
        errs.append("%s: licence %s is banned" % (rid, name))
    listed = [x for x in conf.get("licences", []) if _norm(x["name"]) == _norm(name) and str(x["version"]) == str(version)]
    if not listed:
        errs.append("%s: licence %s %s is not on the allowlist for %s" % (rid, name, version, rec.get("source")))
        return errs
    floor = listed[0].get("downloaded_on_or_after")
    if floor:
        obtained = rec.get("retrieved", rec.get("generated", ""))
        got, need = iso_date(obtained), iso_date(floor)
        if got is None or need is None:
            errs.append("%s: retrieved date %r cannot be compared with %r (both must be YYYY-MM-DD)" % (rid, obtained, floor))
        elif got < need:
            errs.append("%s: retrieved %s, before licence version %s took effect" % (rid, obtained, version))
    return errs


def _sample_errors(rec, conf, root):
    rid, errs = rec.get("id", "?"), []
    if rec["ai_exposure"] != "none":
        errs.append("%s: ai_exposure must be none for a sample" % rid)
    for f in conf.get("required", []):
        if rec.get(f) in (None, ""):
            errs.append("%s: missing field %s" % (rid, f))
    if rec.get("source") == "freesound":
        if rec.get("uploader") not in [u["username"] for u in conf.get("vetted_uploaders", [])]:
            errs.append("%s: Freesound uploader %r is not vetted" % (rid, rec.get("uploader")))
        if rec.get("api_license") not in conf.get("api_license_values", []):
            errs.append("%s: Freesound API licence %r is not CC0" % (rid, rec.get("api_license")))
        before = len(errs)
        check_snapshot(rec, root, errs, "api_json")
        if len(errs) == before:
            errs += _freesound_api_errors(rec, root)
    return errs


def _freesound_api_errors(rec, root):
    """The saved API record must be this sound's: the folder is shared, so a true hash of another sound's JSON is
    not evidence for this one."""
    rid = rec.get("id", "?")
    try:
        with open(_abs(root, rec["api_json"]["path"]), encoding="utf-8") as f:
            api = json.load(f)
    except (OSError, ValueError):
        return ["%s: the Freesound API record cannot be read" % rid]
    if not isinstance(api, dict):
        return ["%s: the Freesound API record is not an object" % rid]
    pairs = (("id", "freesound_id"), ("username", "uploader"), ("license", "api_license"))
    return ["%s: the Freesound API record's %s (%r) is not the record's %s (%r)" % (rid, a, api.get(a), b, rec.get(b))
            for a, b in pairs if str(api.get(a)) != str(rec.get(b))]


def _ai_layer_errors(rec, conf, root):
    rid, errs = rec.get("id", "?"), []
    if rec["model"] != conf.get("model") or rec["revision"] != conf.get("revision"):
        errs.append("%s: model or revision not the pinned one" % rid)
    pinned = conf.get("weights_sha256") or {}
    if not pinned:
        errs.append("%s: no MOSS weights are pinned in the allowlist yet" % rid)
    elif rec["weights_sha256"] != pinned:
        errs.append("%s: weights hashes differ from the pinned ones" % rid)
    if rec["offline"] is not True:
        errs.append("%s: not generated offline (local_files_only)" % rid)
    if rec["prompt_check"] != "pass":
        errs.append("%s: prompt not checked by the developer" % rid)
    text = (str(rec["prompt"]) + " " + str(rec["negative_prompt"])).lower()
    for term in conf.get("prompt_denylist", []):
        if term.lower() in text:
            errs.append("%s: prompt names %r" % (rid, term))
    if rec["ai_exposure"] != "generated":
        errs.append("%s: ai_exposure must be generated for an AI layer" % rid)
    if rec.get("workflow_json"):
        check_snapshot(rec, root, errs, "workflow_json")
    return errs


def record_errors(rec, allow, root=ROOT, absent_ok=False):
    """Problems with one record on its own (no layer context). Empty = the record passes the gate.
    absent_ok: do not report the missing original of a git-ignored source (the registry audit in CI); the renderer
    never passes it, since it needs the file."""
    errs = []
    rid = rec.get("id", "?")
    src = rec.get("source")
    if src in allow.get("banned_sources", []):
        return ["%s: source %s is banned" % (rid, src)]
    conf = source_conf(allow, src)
    if not conf or conf.get("kind") == "synth":
        return ["%s: source %r is not on the allowlist" % (rid, src)]
    if not source_enabled(allow, src):
        return [disabled_message(rid, src)]
    fields = MOSS_FIELDS if conf["kind"] == "ai_layer" else SAMPLE_FIELDS
    for f in fields:
        if rec.get(f) is None or (rec[f] == "" and f != "negative_prompt"):
            errs.append("%s: missing field %s" % (rid, f))
    if errs:
        return errs
    if not isinstance(rec["file"], str):
        return ["%s: file must be a path" % rid]
    p = _abs(root, rec["file"])
    if not in_source_folder(rec["file"], src):
        errs.append("%s: file must live under %s/%s/" % (rid, SAMPLE_DIR, src))
    if not os.path.exists(p):
        if not (absent_ok and original_absent_and_ignored(rec, allow, root)):
            errs.append("%s: file missing (%s)" % (rid, rec["file"]))
    elif sha256_file(p) != rec["sha256"]:
        errs.append("%s: file hash mismatch (%s)" % (rid, rec["file"]))
    errs += _licence_errors(rec, conf, allow)
    check_snapshot(rec, root, errs)
    errs += _sample_errors(rec, conf, root) if conf["kind"] == "sample" else _ai_layer_errors(rec, conf, root)
    return errs


def check_layer(layer, cue_tier, allow, sources, root=ROOT):
    """Gate one non-synth layer of a cue. Returns (record, errors)."""
    ref = layer.get("ref")
    rec = sources.get("sources", {}).get(ref)
    if rec is None:
        return None, ["layer ref %r has no record in data/sfx/sources.json" % ref]
    errs = record_errors(rec, allow, root)
    conf = source_conf(allow, rec.get("source"))
    if conf.get("texture_only") and layer.get("role") != "texture":
        errs.append("%s: %s layers are texture layers only (role \"texture\")" % (ref, rec.get("source")))
    if cue_tier in conf.get("never_tier", []):
        errs.append("%s: %s layers are never used in a tier %d cue (warnings stay synth)" % (ref, rec.get("source"), cue_tier))
    if layer["type"] != conf.get("layer_type", "sample"):
        errs.append("%s: layer type must be %s" % (ref, conf.get("layer_type", "sample")))
    return rec, errs


def check_cue_layers(cue, layers, cue_tier, allow, sources, root=ROOT):
    """Gate every non-synth layer of one cue, plus the whole-cue rules. Returns (records by ref, errors)."""
    recs, errs = {}, []
    kinds = []
    for L in layers:
        if L["type"] not in CLIP_LAYER_TYPES:
            kinds.append("synth")
            continue
        rec, e = check_layer(L, cue_tier, allow, sources, root)
        errs += ["%s: %s" % (cue, x) for x in e]
        if rec is not None:
            recs[L["ref"]] = rec
            kinds.append(rec.get("source"))
    srcs_conf = allow.get("sources", {})
    if "synth" in kinds and not source_enabled(allow, "own_synth"):
        errs.append(disabled_message(cue, "own_synth"))
    for src, conf in srcs_conf.items():
        if conf.get("never_alone") and kinds and all(k == src for k in kinds):
            errs.append("%s: made only of %s layers (never a finished cue on its own)" % (cue, src))
    if kinds and all(k != "synth" and srcs_conf.get(k, {}).get("texture_only") for k in kinds):
        errs.append("%s: only texture layers; a cue needs a synth or sample body" % cue)
    return recs, errs


def audit_registry(allow, sources, root=ROOT, absent_ok=False):
    """Every record passes, and every file under audio/sfx_src/ has exactly one record. absent_ok: see
    record_errors (a clone without the git-ignored originals still audits clean)."""
    errs = []
    files = {}
    for rid, rec in sources.get("sources", {}).items():
        if rec.get("id") != rid:
            errs.append("%s: id field does not match its key" % rid)
        errs += record_errors(rec, allow, root, absent_ok)
        if not isinstance(rec.get("file"), str) or not rec["file"]:
            continue  # record_errors has reported it
        key = os.path.normcase(_abs(root, rec["file"]))
        if key in files:
            errs.append("%s: %s already belongs to record %s" % (rid, rec["file"], files[key]))
        else:
            files[key] = rid
    base = _abs(root, SAMPLE_DIR)
    for dirpath, _dirs, names in os.walk(base):
        for nm in names:
            if nm in SAMPLE_DIR_KEEP:
                continue
            p = os.path.normcase(os.path.join(dirpath, nm))
            if p not in files:
                errs.append("unlisted file under %s: %s" % (SAMPLE_DIR, os.path.relpath(p, root)))
    return errs
