#!/usr/bin/env python3
"""Generate candidate images with a LOCAL ComfyUI server. Local only: the host must be 127.0.0.1 or localhost.
Nothing is downloaded and ComfyUI is never started by this tool. Ported from Metal Clash's tools/art/comfy_generate.py.

Usage:
  python tools/art/comfy_generate.py NAME --style sprite --subject "cave bat, wings spread" --seeds 1 2 3
      [--port 8000] [--preset base|turbo] [--lora pixel-art-xl.safetensors | --no-lora] [--lora-strength 1.2]
      [--steps N] [--cfg X] [--checkpoint NAME] [--guide sketch.png --denoise 0.7] [--dry-run]
      [--positive "full prompt" --negative "full negative"] [--width 1024 --height 1024]

Outputs: reports/concepts/<NAME>/<NAME>_s<seed>.png plus a .json record beside it (prompt and settings: the record
of what was asked), in the same git-ignored review folder concept_gen.py uses, so a pick is promoted the same way
(concept_gen.py promote). NAME is a lowercase run id such as cave_bat_idle.

Styles (--style; the prompt template and whether the pixel-art LoRA is used)
  sprite    (default) 16-bit pixel art creature or item on a flat background, pixel-art-xl LoRA on.
  portrait  ink-sketch bust in the look of the shipped dialogue portraits, LoRA off, 704x1024.
  scene     ink-sketch location concept, LoRA off, 1344x768.
--positive replaces the whole template.

Presets
  base  (default) SDXL base 1.0: 25 steps, CFG 7, dpmpp_2m karras.
  turbo  SDXL Turbo checkpoint (not installed on the developer's machine as of 2026-12-20): 4 steps, CFG 1.0.
The LoRA has no trigger word. Its output is 8x: downscale with nearest neighbour before using it as a sprite.

Exit codes: 0 ok, 2 bad arguments, 3 server not reachable, 4 LoRA or checkpoint not known to the server,
5 generation failed or timed out.
"""
import argparse
import copy
import datetime
import json
import mimetypes
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
WORKFLOW = os.path.join(HERE, "comfy", "gen_api.json")
ALLOWED_HOSTS = ("127.0.0.1", "localhost")
DEFAULT_PORT = 8000  # ComfyUI Desktop; the classic standalone server uses 8188

PRESETS = {
    "base": {"checkpoint": "sd_xl_base_1.0.safetensors", "steps": 25, "cfg": 7.0,
             "sampler": "dpmpp_2m", "scheduler": "karras"},
    "turbo": {"checkpoint": "sd_xl_turbo_1.0_fp16.safetensors", "steps": 4, "cfg": 1.0,
              "sampler": "euler_ancestral", "scheduler": "simple"},
}

# No style names a game, franchise, studio or artist (docs/art/pipeline.md#rules).
STYLES = {
    "sprite": {
        "lora": True, "size": (1024, 1024),
        "positive": ("16-bit era pixel art, {subject}, single creature or object, side view, limited palette, "
                     "dark selective outline, light from top left, flat plain solid background, no anti-aliasing, "
                     "game sprite, chunky readable silhouette, dark medieval fantasy"),
        "negative": ("blurry, anti-aliased, smooth gradient, 3D render, photo, text, watermark, noisy background, "
                     "multiple objects, cropped, scenery, modern, science fiction"),
    },
    "portrait": {
        "lora": False, "size": (704, 1024),
        "positive": ("hand-inked character portrait, {subject}, head and shoulders bust, facing the viewer, "
                     "heavy black ink lines, dense cross-hatching, muted grey-green wash, one cold accent light, "
                     "sketchbook illustration, plain dark background, dark medieval fantasy"),
        "negative": ("photo, 3D render, glossy, anime, bright saturated colours, text, watermark, signature, frame, "
                     "border, full body, multiple people, modern clothing"),
    },
    "scene": {
        "lora": False, "size": (1344, 768),
        "positive": ("hand-inked environment concept, {subject}, wide view, heavy black ink lines, cross-hatching, "
                     "muted wash, deep shadows, sketchbook illustration, dark medieval fantasy"),
        "negative": ("photo, 3D render, glossy, bright saturated colours, text, watermark, signature, people in "
                     "the foreground, modern buildings"),
    },
}


class ComfyError(Exception):
    def __init__(self, msg, code):
        super().__init__(msg)
        self.code = code


def build_workflow(a, subject):
    try:
        with open(WORKFLOW, "r", encoding="utf-8") as f:
            wf = json.load(f)
    except (OSError, ValueError) as e:
        raise ComfyError("cannot read the workflow %s: %s" % (WORKFLOW, e), 2)
    wf = {k: v for k, v in wf.items() if not k.startswith("_")}
    wf["1"]["inputs"]["ckpt_name"] = a.checkpoint
    wf["3"]["inputs"]["text"] = a.positive or STYLES[a.style]["positive"].format(subject=subject)
    wf["4"]["inputs"]["text"] = a.negative or STYLES[a.style]["negative"]
    wf["5"]["inputs"]["width"] = a.width
    wf["5"]["inputs"]["height"] = a.height
    k = wf["6"]["inputs"]
    k.update(steps=a.steps, cfg=a.cfg, sampler_name=a.sampler, scheduler=a.scheduler, denoise=a.denoise)
    if a.no_lora:
        del wf["2"]
        wf["3"]["inputs"]["clip"] = ["1", 1]
        wf["4"]["inputs"]["clip"] = ["1", 1]
        k["model"] = ["1", 0]
    else:
        wf["2"]["inputs"].update(lora_name=a.lora, strength_model=a.lora_strength, strength_clip=a.lora_strength)
    if a.guide:
        wf["9"]["inputs"]["image"] = os.path.basename(a.guide)
        k["latent_image"] = ["10", 0]
        del wf["5"]
    else:
        del wf["9"], wf["10"]
    wf["8"]["inputs"]["filename_prefix"] = "heartofvirtue/%s" % a.name
    return wf


def base_url(port):
    return "http://127.0.0.1:%d" % port


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # a local ComfyUI has no reason to send this tool elsewhere


# No proxy (the environment's or the system's) and no redirects: prompts and guide images stay on this machine.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _open(req, timeout):
    # Only ever called with 127.0.0.1 URLs built by base_url().
    return _OPENER.open(req, timeout=timeout)


def get_json(url, timeout=10):
    with _open(url, timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def check_server(port):
    try:
        get_json(base_url(port) + "/system_stats", 5)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ComfyError(
            "ComfyUI is not reachable at %s (%s). Start ComfyUI yourself, check the port (ComfyUI Desktop "
            "uses 8000, standalone 8188) and retry with --port. This tool does not start it."
            % (base_url(port), getattr(e, "reason", e)), 3)


def _choices(port, node, field):
    info = get_json("%s/object_info/%s" % (base_url(port), node))
    spec = info[node]["input"]["required"][field][0]
    return list(spec)


def check_models(port, a):
    try:
        ckpts = _choices(port, "CheckpointLoaderSimple", "ckpt_name")
        if a.checkpoint not in ckpts:
            raise ComfyError("checkpoint %r is not visible to ComfyUI. It lists: %s"
                             % (a.checkpoint, ", ".join(ckpts) or "(none)"), 4)
        if not a.no_lora:
            loras = _choices(port, "LoraLoader", "lora_name")
            if a.lora not in loras:
                raise ComfyError(
                    "LoRA file %r is missing: ComfyUI lists %s. Put it in <ComfyUI models dir>/loras or pass "
                    "--no-lora." % (a.lora, ", ".join(loras) or "no LoRAs"), 4)
    except (urllib.error.URLError, KeyError, OSError, ValueError) as e:
        raise ComfyError("could not read the model lists from ComfyUI: %s" % e, 3)


def upload_guide(port, path):
    if not os.path.isfile(path):
        raise ComfyError("guide image not found: %s" % path, 2)
    boundary = uuid.uuid4().hex
    name = os.path.basename(path)
    ctype = mimetypes.guess_type(name)[0] or "image/png"
    body = (("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n"
             % (boundary, name, ctype)).encode() + _read_bytes(path) +
            ("\r\n--%s\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n--%s--\r\n"
             % (boundary, boundary)).encode())
    req = urllib.request.Request(base_url(port) + "/upload/image", data=body, method="POST",
                                 headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    try:
        with _open(req, 30) as r:
            return json.loads(r.read().decode())["name"]
    except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
        raise ComfyError("guide upload failed: %s" % e, 5)


def _read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def run_prompt(port, wf, timeout):
    data = json.dumps({"prompt": wf, "client_id": uuid.uuid4().hex}).encode()
    req = urllib.request.Request(base_url(port) + "/prompt", data=data, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with _open(req, 30) as r:
            pid = json.loads(r.read().decode())["prompt_id"]
    except urllib.error.HTTPError as e:
        raise ComfyError("ComfyUI rejected the workflow: %s" % e.read().decode(errors="replace")[:600], 5)
    except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
        raise ComfyError("could not submit the workflow: %s" % e, 3)
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(1.0)
        try:
            hist = get_json("%s/history/%s" % (base_url(port), pid), 10)
        except (urllib.error.URLError, OSError, ValueError):
            continue
        if pid in hist:
            entry = hist[pid]
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                raise ComfyError("generation failed inside ComfyUI: %s" % json.dumps(status)[:600], 5)
            for out in entry.get("outputs", {}).values():
                for im in out.get("images", []):
                    q = urllib.parse.urlencode({"filename": im["filename"], "subfolder": im.get("subfolder", ""),
                                                "type": im.get("type", "output")})
                    try:
                        with _open(base_url(port) + "/view?" + q, 60) as r:
                            return r.read()
                    except (urllib.error.URLError, OSError) as e:
                        raise ComfyError("could not fetch the finished image: %s" % e, 5)
            raise ComfyError("ComfyUI finished but returned no image", 5)
    raise ComfyError("timed out after %d s waiting for ComfyUI" % timeout, 5)


def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", help="run id, lowercase letters, digits, underscore")
    ap.add_argument("--style", choices=sorted(STYLES), default="sprite")
    ap.add_argument("--subject", help="what to draw (needed unless --positive is given)")
    ap.add_argument("--seeds", type=int, nargs="+", default=[1])
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="ComfyUI port on 127.0.0.1 (default 8000)")
    ap.add_argument("--host", default="127.0.0.1",
                    help="a guard, not a setting: anything but 127.0.0.1 or localhost is refused, and the tool always "
                         "connects to 127.0.0.1")
    ap.add_argument("--preset", choices=sorted(PRESETS), default="base")
    ap.add_argument("--checkpoint")
    ap.add_argument("--steps", type=int)
    ap.add_argument("--cfg", type=float)
    ap.add_argument("--sampler")
    ap.add_argument("--scheduler")
    ap.add_argument("--lora", default="pixel-art-xl.safetensors")
    ap.add_argument("--lora-strength", type=float, default=1.2)
    ap.add_argument("--no-lora", action="store_true", help="also the default for the portrait and scene styles")
    ap.add_argument("--with-lora", action="store_true", help="force the LoRA on for a style that has it off")
    ap.add_argument("--guide", help="sketch or silhouette image for img2img (uploaded to the local server)")
    ap.add_argument("--denoise", type=float, help="1.0 text-only; 0.6 to 0.8 with --guide")
    ap.add_argument("--out", default=os.path.join(ROOT, "reports", "concepts"))
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--positive", help="full positive prompt (replaces the style template)")
    ap.add_argument("--negative", help="full negative prompt (replaces the default)")
    ap.add_argument("--width", type=int, help="default: the style's width")
    ap.add_argument("--height", type=int, help="default: the style's height")
    ap.add_argument("--dry-run", action="store_true", help="print the workflow and exit; no network")
    a = ap.parse_args(argv)
    if a.host not in ALLOWED_HOSTS:
        ap.error("only a local ComfyUI is allowed (host must be 127.0.0.1 or localhost)")
    if not re.fullmatch(r"[a-z0-9_]+", a.name):
        ap.error("name must match [a-z0-9_]+")
    if not a.subject and not a.positive:
        ap.error("give --subject (or a full --positive)")
    st = STYLES[a.style]
    a.no_lora = a.no_lora or (not st["lora"] and not a.with_lora)
    a.width = a.width or st["size"][0]
    a.height = a.height or st["size"][1]
    p = PRESETS[a.preset]
    for key in ("checkpoint", "steps", "cfg", "sampler", "scheduler"):
        if getattr(a, key) is None:
            setattr(a, key, p[key])
    if a.denoise is None:
        a.denoise = 0.7 if a.guide else 1.0
    return a


def main(argv=None):
    a = parse_args(argv)
    subject = a.subject or ""
    try:
        wf = build_workflow(a, subject)
        if a.dry_run:
            print(json.dumps(wf, indent=2))
            return 0
        check_server(a.port)
        check_models(a.port, a)
        if a.guide:
            wf["9"]["inputs"]["image"] = upload_guide(a.port, a.guide)
        outdir = os.path.join(a.out, a.name)
        os.makedirs(outdir, exist_ok=True)
        for seed in a.seeds:
            w = copy.deepcopy(wf)
            w["6"]["inputs"]["seed"] = seed
            png = run_prompt(a.port, w, a.timeout)
            path = os.path.join(outdir, "%s_s%d.png" % (a.name, seed))
            with open(path, "wb") as f:
                f.write(png)
            rec = {"prompt": w["3"]["inputs"]["text"], "refs": [], "date": datetime.date.today().isoformat(),
                   "generator": "local ComfyUI, %s%s" % (a.checkpoint, "" if a.no_lora else " + " + a.lora),
                   "name": a.name, "style": a.style, "seed": seed, "subject": subject,
                   "negative": w["4"]["inputs"]["text"], "checkpoint": a.checkpoint,
                   "width": a.width, "height": a.height,
                   "lora": None if a.no_lora else a.lora, "lora_strength": a.lora_strength,
                   "steps": a.steps, "cfg": a.cfg, "sampler": a.sampler, "scheduler": a.scheduler,
                   "guide": os.path.basename(a.guide) if a.guide else None,  # a name, not this machine's path
                   "denoise": a.denoise}
            with open(path[:-4] + ".json", "w", encoding="utf-8") as f:
                json.dump(rec, f, indent=2)
            print("saved %s" % path)
    except ComfyError as e:
        print("error: %s" % e, file=sys.stderr)
        return e.code
    return 0


if __name__ == "__main__":
    sys.exit(main())
