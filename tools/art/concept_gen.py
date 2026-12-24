#!/usr/bin/env python3
"""Generate concept art headless through the Codex CLI (the developer's ChatGPT account), then promote picks.

Stages 2 and 3 of docs/art/pipeline.md. Ported from Metal Clash's tools/art/concept_gen.py.

Usage:
  python tools/art/concept_gen.py gen --name gorran_sad --prompt-file PROMPT.txt [--ref IMG ...] [--count 2]
  python tools/art/concept_gen.py promote reports/concepts/gorran_sad/gorran_sad_1.png \
      --cls gorran --view sad --id P-GORRAN --notes "what is on or off brief"

gen      runs `codex exec` once per image with the image_generation tool, in a scratch folder holding copies of the
         reference images, and writes reports/concepts/<name>/<name>_<n>.png plus a .json record (prompt, references,
         generator, date) and a <name>_sheet.png contact sheet. reports/ is git-ignored: nothing reaches the repo
         until it is promoted.
promote  copies one picked image to art/concepts/<cls>/<cls>_<id>_<view>_codex_<date>.png with a sidecar <image>.json
         (prompt, references, generator, date and the request it answers) and appends its row to art/concepts/LOG.md.
         <cls> is a category (portrait ... marketing) or a character / creature id (gorran: art/concepts/gorran/).
         Promote only what the developer picked. art/concepts/ is the one place for generated source art in the repo;
         a shipped asset is made from it by a fit tool (tools/art/portrait_fit.py), never copied as it is.

Rules (docs/art/pipeline.md#rules): references are sent to OpenAI, so only generator output from art/concepts/ or
reports/concepts/ may be attached, plus folders the developer has approved in art/concepts/ref_roots.json; prompts
never name a game, franchise, studio or artist. The Codex binary is $HOV_CODEX_BIN, else `codex` on PATH, else the
newest one bundled with the Windows ChatGPT/Codex desktop app.
"""
import argparse
import datetime
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUNS_DIR = os.path.join(ROOT, "reports", "concepts")
CONCEPTS_DIR = os.path.join(ROOT, "art", "concepts")
LOG_PATH = os.path.join(CONCEPTS_DIR, "LOG.md")
REF_ROOTS = (CONCEPTS_DIR, RUNS_DIR)
REF_ROOTS_FILE = os.path.join(CONCEPTS_DIR, "ref_roots.json")
APP_GLOB = r"C:\Program Files\WindowsApps\OpenAI.Codex_*\app\resources\codex.exe"
OUT_NAME = "concept_out.png"
CODEX_TIMEOUT_S = 1800  # one image takes minutes; a hung run must still end
RUN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")  # --name and --id become file names
VIEW_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
EXTERNAL_REF = "<approved folder outside the repo>"
WRAPPER = (
    "Use your image generation tool to create exactly ONE image from the art brief below. Save the generated image "
    "as the PNG file {out} in the current working directory. Do not create, edit or delete any other file. Reply "
    "with only the file name.{refs}\n\nART BRIEF:\n{prompt}"
)


def codex_bin():
    """Path of the Codex CLI: $HOV_CODEX_BIN, `codex` on PATH, else the desktop app's bundled copy (newest)."""
    env = os.environ.get("HOV_CODEX_BIN")
    if env:
        return env
    found = shutil.which("codex")
    if found:
        return found
    bundled = sorted(glob.glob(APP_GLOB))
    if bundled:
        return bundled[-1]
    if os.name == "nt":  # WindowsApps cannot be listed without admin rights; ask Windows where the app lives
        try:
            res = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "(Get-AppxPackage -Name OpenAI.Codex | Sort-Object Version | "
                                  "Select-Object -Last 1).InstallLocation"],
                                 text=True, capture_output=True, timeout=60)
            exe = os.path.join(res.stdout.strip(), "app", "resources", "codex.exe")
            if res.stdout.strip() and os.path.isfile(exe):
                return exe
        except (OSError, subprocess.SubprocessError):
            pass
    raise SystemExit("concept_gen: no Codex CLI found (set HOV_CODEX_BIN or install the ChatGPT/Codex app)")


def approved_roots(roots_file=None):
    """Extra reference folders the developer approved (art/concepts/ref_roots.json: {"roots": [{"path", "approved",
    "note"}]}), as absolute paths. A missing file or an entry without an approval date approves nothing."""
    try:
        with open(roots_file or REF_ROOTS_FILE, encoding="utf-8") as f:
            entries = json.load(f).get("roots", [])
    except (OSError, ValueError):
        return []
    out = []
    for e in entries:
        if isinstance(e, dict) and e.get("path") and ISO_DATE.fullmatch(str(e.get("approved", ""))):
            out.append(os.path.realpath(os.path.join(ROOT, e["path"])))
    return out


def check_ref(path, roots_file=None):
    """A reference is sent to OpenAI: it must be generator output under art/concepts/ or reports/concepts/, or lie
    in a folder the developer approved in art/concepts/ref_roots.json."""
    full = os.path.realpath(path)
    roots = [os.path.realpath(r) for r in REF_ROOTS] + approved_roots(roots_file)
    if not any(full.startswith(r + os.sep) for r in roots):
        raise SystemExit("concept_gen: references must come from art/concepts/, reports/concepts/ or a folder "
                         "approved in art/concepts/ref_roots.json: " + path)
    if not os.path.isfile(full):
        raise SystemExit("concept_gen: reference not found: " + path)
    return full


def wrap_prompt(prompt, n_refs):
    refs = ""
    if n_refs:
        names = ", ".join("ref%d.png" % (i + 1) for i in range(n_refs))
        refs = " The attached image(s) %s are references, as the brief describes." % names
    return WRAPPER.format(out=OUT_NAME, refs=refs, prompt=prompt.strip())


def run_codex(prompt, refs, workdir, cmd=None):
    """One `codex exec` run in workdir; returns the generated PNG path or raises."""
    cmd = cmd or [codex_bin()]
    staged = []
    for i, r in enumerate(refs):
        dst = os.path.join(workdir, "ref%d.png" % (i + 1))
        Image.open(r).convert("RGB").save(dst)
        staged.append(dst)
    args = cmd + ["exec", "--skip-git-repo-check", "--cd", workdir, "-s", "workspace-write"]
    for s in staged:
        args += ["-i", s]
    args.append("-")  # prompt from stdin: -i takes several values and would swallow a positional prompt
    try:
        res = subprocess.run(args, input=wrap_prompt(prompt, len(staged)), text=True, capture_output=True,
                             encoding="utf-8", errors="replace", timeout=CODEX_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise RuntimeError("codex exec did not finish in %d s" % CODEX_TIMEOUT_S)
    out = os.path.join(workdir, OUT_NAME)
    if res.returncode != 0 or not os.path.isfile(out):
        tail = (res.stdout + res.stderr)[-1500:]
        raise RuntimeError("codex exec made no image (exit %d):\n%s" % (res.returncode, tail))
    return out


def codex_version(cmd=None):
    try:
        res = subprocess.run((cmd or [codex_bin()]) + ["--version"], text=True, capture_output=True, timeout=60)
        return res.stdout.strip() or "codex (version unknown)"
    except (OSError, subprocess.TimeoutExpired):
        return "codex (version unknown)"


def sheet(paths, out, thumb=320):
    ims = [Image.open(p).convert("RGB") for p in paths]
    canvas = Image.new("RGB", (thumb * len(ims), thumb), (255, 255, 255))
    for i, im in enumerate(ims):
        im.thumbnail((thumb, thumb))
        canvas.paste(im, (i * thumb + (thumb - im.width) // 2, (thumb - im.height) // 2))
    canvas.save(out)


def sidecar_path(image_path):
    """The provenance record beside an image: same name, .json."""
    return os.path.splitext(image_path)[0] + ".json"


def ref_label(path):
    """How a reference is written into a tracked record: repo-relative, or a neutral label for an approved folder
    outside the repo (its real path would put this machine's folder names into git)."""
    try:
        rel = os.path.relpath(path, os.path.realpath(ROOT))
    except ValueError:  # another drive
        rel = ".."
    if rel.startswith(".."):
        return "%s/%s" % (EXTERNAL_REF, os.path.basename(path))
    return rel.replace(os.sep, "/")


def numbered_images(run_dir, name):
    """{n: file name} of the images <name>_<n>.png already in a run folder."""
    found = {}
    for f in os.listdir(run_dir):
        stem, ext = os.path.splitext(f)
        if ext == ".png" and stem.startswith(name + "_") and stem[len(name) + 1:].isdigit():
            found[int(stem[len(name) + 1:])] = f
    return found


def cmd_gen(a, cmd=None, today=None):
    """Generates outside the lock (minutes per image); only number allocation, publication and the sheet are locked, so
    a concurrent run of the same name waits seconds, not a whole generation."""
    from art_lock import locked
    if not RUN_NAME.fullmatch(a.name or ""):  # before anything is generated: it names a folder and files
        raise SystemExit("concept_gen: --name %r: letters, digits, _ and - only" % a.name)
    if a.prompt:
        prompt = a.prompt
    else:
        with open(a.prompt_file, encoding="utf-8") as f:
            prompt = f.read()
    refs = [check_ref(r) for r in (a.ref or [])]
    ref_labels = [ref_label(r) for r in refs]
    run_dir = os.path.join(a.runs_dir or RUNS_DIR, a.name)
    os.makedirs(run_dir, exist_ok=True)
    version = codex_version(cmd)
    made = []
    try:
        _generate(a, prompt, refs, ref_labels, run_dir, version, made, cmd, today)
    finally:  # images made before a failure still get their sheet
        if made:
            with locked(os.path.join(run_dir, ".concept.lock")):
                every = numbered_images(run_dir, a.name)
                sheet([os.path.join(run_dir, every[n]) for n in sorted(every)],
                      os.path.join(run_dir, a.name + "_sheet.png"))
    return made


def _generate(a, prompt, refs, ref_labels, run_dir, version, made, cmd, today):
    from art_lock import locked
    for _ in range(a.count):
        with tempfile.TemporaryDirectory(prefix="hov_concept_") as wd:
            img = run_codex(prompt, refs, wd, cmd)
            with locked(os.path.join(run_dir, ".concept.lock")):
                n = max(numbered_images(run_dir, a.name), default=0) + 1  # a rerun adds to the run, never overwrites
                dst = os.path.join(run_dir, "%s_%d.png" % (a.name, n))
                with open(img, "rb") as source, open(dst, "xb") as target:
                    shutil.copyfileobj(source, target)
                rec = {"prompt": prompt, "refs": ref_labels,
                       "generator": version + ", image_generation tool, developer's ChatGPT account",
                       "date": (today or datetime.date.today()).isoformat()}
                with open(sidecar_path(dst), "x", encoding="utf-8", newline="\n") as f:
                    json.dump(rec, f, indent=2)
        made.append(dst)
        print("wrote", dst)


CATEGORIES = ("portrait", "enemy", "npc", "item", "scene", "map", "ui", "logo", "marketing")
DESIGN_ID = re.compile(r"[a-z][a-z0-9_]{1,31}")  # a character or creature id: gorran, votha_krr, cave_bat


def concept_class(value):
    """--cls: one of CATEGORIES, or a character / creature id, which names its folder art/concepts/<id>/."""
    if value in CATEGORIES or DESIGN_ID.fullmatch(value):
        return value
    raise argparse.ArgumentTypeError("not a category (%s) or an id (lowercase, digits, underscore): %r"
                                     % (", ".join(CATEGORIES), value))


def _cell(value):
    """Text for one cell of the LOG.md table: no cell break, no line break."""
    return " ".join(str(value).replace("|", "/").split())


def log_row(rel_path, cls, view, rec, notes, pid):
    refs = ", ".join("`%s`" % _cell(r) for r in rec.get("refs", [])) or "none"
    return "| `%s` | %s | %s | %s: \"%s\" (references: %s) | %s | %s | %s |" % (
        rel_path, cls.capitalize(), _cell(view), _cell(pid), _cell(rec["prompt"]), refs, _cell(rec["generator"]),
        _cell(rec["date"]), _cell(notes))


def cmd_promote(a, concepts_dir=None, log_path=None):
    from art_lock import locked
    concepts_dir = concepts_dir or CONCEPTS_DIR
    with locked(os.path.join(concepts_dir, ".promote.lock")):
        return _promote(a, concepts_dir, log_path or LOG_PATH)


def _generation_record(src):
    """The record a generator wrote beside src. Only an image that has one, with a prompt, a generator and a date,
    is promoted: art/concepts/ is trusted as generator output by check_ref."""
    if os.path.splitext(src)[1].lower() != ".png":
        raise SystemExit("concept_gen: promote takes a generated .png: " + src)
    try:
        with open(sidecar_path(src), encoding="utf-8") as f:
            rec = json.load(f)
    except (OSError, ValueError):
        raise SystemExit("concept_gen: no generation record beside " + src)
    if not isinstance(rec, dict) or not rec.get("prompt") or not rec.get("generator") \
            or not ISO_DATE.fullmatch(str(rec.get("date", ""))):
        raise SystemExit("concept_gen: the record beside %s is not a generation record (prompt, generator, date)" % src)
    return rec


def _promote(a, concepts_dir, log_path):
    rec = _generation_record(a.src)
    if not RUN_NAME.fullmatch(a.id or "") or not VIEW_NAME.fullmatch(a.view or ""):
        raise SystemExit("concept_gen: --id (letters, digits, _ and -) or --view (lowercase, digits, _ and -) is not "
                         "a usable name: %r, %r" % (a.id, a.view))
    if not (a.cls in CATEGORIES or DESIGN_ID.fullmatch(str(a.cls))):
        raise SystemExit("concept_gen: --cls %r is not a category or an id" % (a.cls,))
    maker = "comfyui" if str(rec["generator"]).lower().startswith("local comfyui") else "codex"
    name = "%s_%s_%s_%s_%s.png" % (a.cls, a.id.lower().replace("-", ""), a.view, maker, rec["date"])
    dst_dir = os.path.join(concepts_dir, a.cls)
    os.makedirs(dst_dir, exist_ok=True)
    dst = os.path.join(dst_dir, name)
    side = sidecar_path(dst)
    if os.path.exists(dst) or os.path.exists(side):
        raise SystemExit("concept_gen: already promoted: " + dst)
    # Read and stage the log before reserving any artifact destination.
    with open(log_path, "rb") as f:
        text = f.read().decode("utf-8")
    row = log_row("%s/%s" % (a.cls, name), a.cls, a.view, rec, a.notes, a.id)
    created = []
    staged_log = None
    try:
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(os.path.abspath(log_path)), delete=False) as f:
            staged_log = f.name
            f.write((text.rstrip("\n") + "\n" + row + "\n").encode("utf-8"))
        with open(dst, "xb") as target:
            created.append(dst)
            with open(a.src, "rb") as source:
                shutil.copyfileobj(source, target)
        with open(side, "x", encoding="utf-8", newline="\n") as f:
            created.append(side)
            json.dump(dict(rec, request={"id": a.id, "class": a.cls, "view": a.view, "notes": a.notes}), f, indent=2)
        os.replace(staged_log, log_path)
        staged_log = None
    except BaseException:
        for path in reversed(created):
            os.remove(path)
        raise
    finally:
        if staged_log is not None:
            os.remove(staged_log)
    print("promoted", dst)
    return dst


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gen")
    g.add_argument("--name", required=True)
    src = g.add_mutually_exclusive_group(required=True)
    src.add_argument("--prompt")
    src.add_argument("--prompt-file")
    g.add_argument("--ref", action="append")
    g.add_argument("--count", type=int, default=1)
    g.add_argument("--runs-dir")
    p = sub.add_parser("promote")
    p.add_argument("src")
    p.add_argument("--cls", required=True, type=concept_class,
                   help="a category (%s) or a character / creature id (gorran)" % ", ".join(CATEGORIES))
    p.add_argument("--view", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--notes", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "gen":
        cmd_gen(a)
    else:
        cmd_promote(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())
