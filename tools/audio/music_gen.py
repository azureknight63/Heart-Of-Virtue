"""Heart of Virtue music renders: the prompt check, the cloud (Lyria) call through the existing wrapper, and the
provenance record every render needs before it can be installed.

  python tools/audio/music_gen.py check PROMPT.txt
        refuses a prompt that is empty, is not plain text, points at an audio file, or names something on
        data/music/prompt_denylist.txt
  python tools/audio/music_gen.py lyria PROMPT.txt --name RUN --terms-checked YYYY-MM-DD [--count N] [--dry-run]
        `check`, then one paid Lyria render per count through the wrapper outside the repo
        (<HOV_AUDIO_TOOLS>/gemini-api/mc_gemini.py, run with that folder's own Python). Outputs:
        reports/music/RUN/RUN_<n>.wav (or .mp3 when the service returns MP3) and <file>.record.json.
        --dry-run prints the exact command and stops: nothing is sent, nothing is written.
  python tools/audio/music_gen.py record FILE --prompt PROMPT.txt --engine "NAME" --text-only
                                         [--workflow workflow.json] [--seed N] [--cloud --terms-checked YYYY-MM-DD]
        the same record for a render made another way (the local ACE-Step workflow in ComfyUI), after `check`

Rules (docs/audio/music-pipeline.md):
  Text prompts only for music; no artist or work named; no audio as an input.
  A cloud render ships only after a dated terms check the developer accepts for that track.
  No agent types, prints or commits the API key. This tool never reads the key: the wrapper does, in its own process.

Only the standard library.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
# the Metal Clash audio tools checkout beside this repo's container folder (override with HOV_AUDIO_TOOLS)
DEFAULT_TOOLS_DIR = os.path.normpath(os.path.join(ROOT, "..", "..", "metalclash-audio-tools"))
TOOLS_ENV = "HOV_AUDIO_TOOLS"
RULE_TEXT = "Text prompts only for music; no artist or work named; no audio as an input."
RULE_CLOUD = "A cloud render ships only after a dated terms check the developer accepts for that track."
LYRIA_ENGINE = "Lyria (Gemini API) through mc_gemini.py"
MAX_COUNT = 8  # every Lyria render costs money: a larger batch is the developer's call, in several runs
AUDIO_REFERENCE = re.compile(r"(https?://|www\.)\S+|\S+\.(wav|mp3|ogg|flac|m4a|aiff?|mid|midi)\b", re.IGNORECASE)
# a prompt is sent to a cloud service: a pasted credential must never ride along. Matched by shape, never echoed.
SECRET_SHAPED = re.compile(r"AIza[0-9A-Za-z_\-]{20,}|\b(sk|ghp|gho|xox[abp])[-_][0-9A-Za-z_\-]{16,}|[0-9A-Za-z_\-+/=]{40,}")
AUDIO_INPUT_NODES = ("LoadAudio", "VAEEncodeAudio")  # ComfyUI nodes that feed audio into a workflow


class GenError(Exception):
    pass


# ---------------------------------------------------------------- the prompt check
def read_denylist(root=None):
    """-> the terms of data/music/prompt_denylist.txt (one per line; `#` starts a comment). No file: refuse."""
    path = os.path.join(root or ROOT, "data", "music", "prompt_denylist.txt")
    try:
        with open(path, encoding="utf-8") as f:
            lines = [line.split("#", 1)[0].strip() for line in f]
    except OSError:
        raise GenError("no denylist at %s: the prompt check cannot run without it" % path)
    terms = [t for t in lines if t]
    if not terms:
        raise GenError("the denylist %s is empty" % path)
    return terms


def _words(text):
    return " ".join(re.sub(r"[\W_]+", " ", text.casefold()).split())


def prompt_problems(text, terms):
    """-> the reasons this prompt is refused (an empty list: it passes). The list of names cannot be complete."""
    problems = []
    if not text.strip():
        return ["the prompt is empty"]
    if SECRET_SHAPED.search(text):
        problems.append("the prompt holds something shaped like a key or token (not shown here)")
    if any(ord(c) < 32 and c not in "\t\r\n" for c in text):
        problems.append("the prompt is not plain text (control characters)")
    ref = None if SECRET_SHAPED.search(text) else AUDIO_REFERENCE.search(text)  # never quote a token back
    if ref:
        problems.append("the prompt points at a file or an address (%r): no audio as an input" % ref.group(0))
    flat = " %s " % _words(text)
    hits = sorted({t for t in terms if _words(t) and " %s " % _words(t) in flat}, key=str.casefold)
    if hits:
        problems.append("the prompt names: %s (no artist or work named)" % ", ".join(hits))
    return problems


def read_prompt(path):
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise GenError("cannot read the prompt %s: %s" % (path, e))
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise GenError("the prompt %s is not UTF-8 text" % path)


def check(prompt_path, root=None):
    """-> the prompt text, or raise GenError with every reason it is refused."""
    text = read_prompt(prompt_path)
    problems = prompt_problems(text, read_denylist(root))
    if problems:
        raise GenError("%s refused: %s. Rule: %s" % (prompt_path, "; ".join(problems), RULE_TEXT))
    return text


# ---------------------------------------------------------------- records
def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def a_date(text):
    """A YYYY-MM-DD date that is not in the future, or raise GenError."""
    try:
        day = datetime.date.fromisoformat(str(text))
    except ValueError:
        raise GenError("%r is not a date (YYYY-MM-DD)" % text)
    if day > datetime.date.today():
        raise GenError("the terms check date %s is in the future" % day.isoformat())
    return day.isoformat()


def build_record(out_path, prompt_path, prompt_text, engine, tool, cloud, terms_checked=None, workflow=None,
                 seed=None, render_date=None, wrapper_record=None):
    rec = {"kind": "music", "engine": engine, "cloud": bool(cloud), "text_only": True,
           "prompt": prompt_text.strip(), "prompt_sha256": hashlib.sha256(prompt_text.encode("utf-8")).hexdigest(),
           "prompt_file": os.path.basename(prompt_path),
           "render_date": render_date or datetime.date.today().isoformat(),
           "recorded_date": datetime.date.today().isoformat(), "tool": tool,
           "file": os.path.basename(out_path), "sha256": sha256_file(out_path), "bytes": os.path.getsize(out_path),
           "rules": [RULE_TEXT, RULE_CLOUD]}
    if terms_checked:
        rec["terms_checked"] = terms_checked
        rec["terms_note"] = "the date the developer gave for the terms check; this tool cannot verify the check"
    if workflow:
        rec["workflow"] = workflow
    if seed is not None:
        rec["seed"] = seed
    if wrapper_record is not None:
        rec["wrapper_record"] = wrapper_record
    return rec


def write_record(out_path, rec):
    with open(out_path + ".record.json", "w", encoding="utf-8", newline="\n") as f:
        json.dump(rec, f, indent=1)
    return out_path + ".record.json"


# ---------------------------------------------------------------- the cloud render (Lyria)
def lyria_tool(environ=None):
    """-> (python, script) of the wrapper outside the repo. Its folder comes from HOV_AUDIO_TOOLS."""
    environ = os.environ if environ is None else environ
    folder = os.path.join(environ.get(TOOLS_ENV) or DEFAULT_TOOLS_DIR, "gemini-api")
    for rel in (os.path.join("Scripts", "python.exe"), os.path.join("bin", "python")):
        if os.path.isfile(os.path.join(folder, rel)):
            return os.path.join(folder, rel), os.path.join(folder, "mc_gemini.py")
    return os.path.join(folder, "Scripts", "python.exe"), os.path.join(folder, "mc_gemini.py")


def lyria_command(python, script, prompt_path, out_path):
    return [python, script, "music", prompt_path, out_path]


def _run(cmd):
    """The wrapper's own output goes straight to the terminal; it never prints the key."""
    return subprocess.run(cmd).returncode


def _arrived(out_wav):
    """The wrapper names the file after what the service returns: .wav as asked, or .mp3."""
    for path in (out_wav, os.path.splitext(out_wav)[0] + ".mp3"):
        if os.path.isfile(path):
            return path
    return None


def lyria(prompt_path, name, terms_checked, count=1, dry_run=False, root=None, runner=None, environ=None,
          out=print):
    """-> the commands (dry run) or the output files. `runner(cmd) -> exit code` is the only thing that renders."""
    if not terms_checked:
        raise GenError("--terms-checked YYYY-MM-DD is required. Rule: %s" % RULE_CLOUD)
    terms_checked = a_date(terms_checked)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name or ""):
        raise GenError("--name %r: letters, digits, _ and - only" % name)
    if not 1 <= count <= MAX_COUNT:
        raise GenError("--count %d: 1 to %d (every render is paid)" % (count, MAX_COUNT))
    text = check(prompt_path, root)
    python, script = lyria_tool(environ)
    run_dir = os.path.join(root or ROOT, "reports", "music", name)
    outs = [os.path.join(run_dir, "%s_%d.wav" % (name, n)) for n in range(1, count + 1)]
    cmds = [lyria_command(python, script, prompt_path, o) for o in outs]
    if dry_run:
        out("dry run: nothing is sent and nothing is written. Terms check recorded as %s." % terms_checked)
        for cmd in cmds:
            out(subprocess.list2cmdline(cmd))
        for path in (python, script):
            if not os.path.isfile(path):
                out("note: %s does not exist (set %s to the tools folder)" % (path, TOOLS_ENV))
        return cmds
    for path in (python, script):
        if not os.path.isfile(path):
            raise GenError("%s does not exist (set %s to the tools folder)" % (path, TOOLS_ENV))
    taken = [p for p in (_arrived(o) for o in outs) if p]
    if taken:
        raise GenError("%s exists already: pick another --name (a render is never overwritten)" % taken[0])
    os.makedirs(run_dir, exist_ok=True)
    runner = runner or _run
    made = []
    checked = hashlib.sha256(text.encode("utf-8")).hexdigest()
    for cmd, out_wav in zip(cmds, outs):
        # the wrapper reads the prompt file itself: stop if it is no longer the text that was checked
        if hashlib.sha256(read_prompt(prompt_path).encode("utf-8")).hexdigest() != checked:
            raise GenError("%s changed after it was checked; %d of %d rendered" % (prompt_path, len(made), count))
        code = runner(cmd)
        got = _arrived(out_wav)
        if code != 0 or not got:
            raise GenError("the wrapper failed (exit code %s) for %s; %d of %d rendered" % (
                code, os.path.basename(out_wav), len(made), count))
        wrapper_record = None
        if os.path.isfile(got + ".record.json"):  # the wrapper's own record is kept inside ours
            with open(got + ".record.json", encoding="utf-8") as f:
                wrapper_record = json.load(f)
        engine = LYRIA_ENGINE
        if wrapper_record and wrapper_record.get("model"):
            engine = "%s, model %s" % (LYRIA_ENGINE, wrapper_record["model"])
        tool = "gemini-api/%s" % os.path.basename(script)  # a label, not this machine's path
        write_record(got, build_record(got, prompt_path, text, engine, tool, cloud=True,
                                       terms_checked=terms_checked, wrapper_record=wrapper_record))
        out("%s and its record" % got)
        made.append(got)
    return made


# ---------------------------------------------------------------- a render made another way
def workflow_entry(path):
    """-> {"file", "sha256"} of a ComfyUI workflow; refuses one that loads audio (not a complete check)."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        json.loads(text)
    except (OSError, ValueError) as e:
        raise GenError("cannot read the workflow %s: %s" % (path, e))
    for node in AUDIO_INPUT_NODES:
        if re.search(r'"%s"' % node, text):
            raise GenError("the workflow %s has a %s node: no audio as an input" % (path, node))
    return {"file": os.path.basename(path), "sha256": sha256_file(path)}


def record(file_path, prompt_path, engine, text_only, workflow=None, seed=None, cloud=False, terms_checked=None,
           force=False, root=None):
    """Write FILE.record.json for a render made outside this tool. -> the record's path."""
    if not text_only:
        raise GenError("--text-only is required: it is your statement that only text went into this render. "
                       "Rule: %s" % RULE_TEXT)
    if not (engine or "").strip():
        raise GenError("--engine is empty")
    if cloud and not terms_checked:
        raise GenError("--cloud needs --terms-checked YYYY-MM-DD. Rule: %s" % RULE_CLOUD)
    if terms_checked:
        terms_checked = a_date(terms_checked)
    if not os.path.isfile(file_path):
        raise GenError("no file %s" % file_path)
    if os.path.exists(file_path + ".record.json") and not force:
        raise GenError("%s.record.json exists already (--force replaces it)" % file_path)
    text = check(prompt_path, root)
    wf = workflow_entry(workflow) if workflow else None
    made = datetime.date.fromtimestamp(os.path.getmtime(file_path)).isoformat()
    rec = build_record(file_path, prompt_path, text, engine.strip(), "tools/audio/music_gen.py record", cloud=cloud,
                       terms_checked=terms_checked, workflow=wf, seed=seed, render_date=made)
    rec["text_only_asserted_by"] = "--text-only flag"
    return write_record(file_path, rec)


# ---------------------------------------------------------------- command line
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("prompt")
    ly = sub.add_parser("lyria")
    ly.add_argument("prompt")
    ly.add_argument("--name", required=True)
    ly.add_argument("--count", type=int, default=1)
    ly.add_argument("--terms-checked", help="the date of the terms check the developer accepts (YYYY-MM-DD)")
    ly.add_argument("--dry-run", action="store_true")
    r = sub.add_parser("record")
    r.add_argument("file")
    r.add_argument("--prompt", required=True)
    r.add_argument("--engine", required=True)
    r.add_argument("--text-only", action="store_true")
    r.add_argument("--workflow")
    r.add_argument("--seed", type=int)
    r.add_argument("--cloud", action="store_true")
    r.add_argument("--terms-checked")
    r.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "check":
            check(args.prompt)
            print("%s: passes the check (the list cannot be complete: the developer still reads the prompt)" %
                  args.prompt)
        elif args.cmd == "lyria":
            lyria(args.prompt, args.name, args.terms_checked, args.count, args.dry_run)
        else:
            print(record(args.file, args.prompt, args.engine, args.text_only, args.workflow, args.seed, args.cloud,
                         args.terms_checked, args.force))
        return 0
    except GenError as e:
        print("music_gen: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
