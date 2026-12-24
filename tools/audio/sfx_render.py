#!/usr/bin/env python3
"""Deterministic SFX renderer for Heart of Virtue (docs/audio/sfx-pipeline.md), ported from Metal Clash. numpy +
standard library (+ ffmpeg only to decode sample layers).

Inputs:  data/sfx/<family>.json recipes (every .json file directly in data/sfx/ except config.json, allowlist.json
         and sources.json), data/sfx/config.json (format, levels, tiers, each cue's tier),
         data/sfx/allowlist.json + sources.json (the licence gate, tools/audio/sfx_sources.py).
Outputs: audition renders, git-ignored: reports/sfx/<cue>/<cue>_v<N>.wav (44.1 kHz mono 16-bit) and
         <cue>_v<N>.wav.provenance.json beside each. Same recipe + seed = the same bytes.
         --install writes the picked take into the game: frontend/public/assets/sounds/sfx/<cue>.wav and its
         provenance record data/sfx/provenance/<cue>.json (both tracked).

Usage (repo root):
  python tools/audio/sfx_render.py                      render every family into reports/sfx/
  python tools/audio/sfx_render.py --family pilot --cue coin_gain
  python tools/audio/sfx_render.py --out DIR            render somewhere else (the licence gate still runs)
  python tools/audio/sfx_render.py --install CUE [--take N] [--force]
                                                        write one take into the game. --take is needed when the cue
                                                        has more than one take. Refuses to overwrite an installed
                                                        file that has no provenance record (the legacy sounds made by
                                                        tools/generate_audio.py) unless --force.
  python tools/audio/sfx_render.py --check              re-render every INSTALLED cue (one with a provenance record)
                                                        in memory and compare with the installed file (exit 1 on a
                                                        difference; a cue whose git-ignored original is not on this
                                                        machine is reported as skipped)

Family file schema (keys starting with "_" are comments):
  {"family": name,
   "kit": {name: value | {"config": "dotted.key of data/sfx/config.json"},
           "templates": {name: [LAYER, ...]}},
   "cues": {cue: {"variations": {"seeds": [int, ...], "pitch_semi": f, "dur_pct": f,
                                 "keep": [k, ...], "siblings": [SIBLING, ...]},
                  "length": s | "@kit_name" (exact length, else the tail is trimmed),
                  "loop": s, "loop_xfade": s (a seamless loop this long: one take, no shifts, no trim or fade; the
                          layers must run loop + loop_xfade long; the web client does not loop SFX today),
                  "snes": {"src_rate", "brr", "echo": {"delay_steps", "feedback", "mix"}} | null (null = no SNES pass),
                  "physical": true (optional: a tier 1 cue that is a physical sound, not held to the warning band),
                  "layers": [LAYER | {"use": template, "offset": s, "pitch_mul": x, "gain_db": dB,
                                      "dur_mul": x}, ...]}
            | {"far_of": parent_cue}}}
  LAYER: see tools/audio/sfx_dsp.py. Sample and AI layers: {"type": "sample" | "moss", "ref": source id,
         "role": "body" | "texture", "trim": [s0, s1], "pitch": x, "gain_db", "start", "dur", "env"}.
  Any string "@name", "@name[i]" or "@name.key" in a cue is replaced by that kit value.
The cue's tier comes from data/sfx/config.json ("cues"), never from the recipe.
Variation 0 is the recipe exactly; variation k > 0 draws pitch (+-pitch_semi) and time (+-dur_pct) from its seed.
"keep" lists the seeded variations that are rendered (default: all of them); a kept take keeps its number, file name
and bytes, so a developer pick stays the file that was auditioned.
SIBLING: {"take": N (file number, >= len(seeds), ascending), "seed": int, "pitch_semi": f, "dur_pct": f,
          "jitter": {"gain_db": f, "filter_pct": f, "decay_pct": f}}: a designed take beside the others. pitch_semi
          and dur_pct are exact shifts here, not ranges; "jitter" gives ranges drawn once per layer from the seed
          (layer gain, filter cutoff, decay time). A layer with "vary": false is left alone.
Tier 1 cues must have pitch_semi 0 (a warning is recognised by its pitch). The web client plays one file per cue
with no random pitch or volume, so there is no in-engine jitter to configure.
"_far" cues ("far_of") are derived from the parent's renders: low-pass, quieter, more echo (config "far").
"""
import argparse
import copy
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sfx_dsp as dsp  # noqa: E402
import sfx_sources as srcs  # noqa: E402

ROOT = srcs.ROOT
NOT_RECIPES = ("allowlist.json", "sources.json", "config.json")
OUT_REL = "reports/sfx"  # audition renders (git-ignored)
INSTALL_REL = "frontend/public/assets/sounds/sfx"  # where the game loads <cue>.wav from
PROV_REL = "data/sfx/provenance"  # one tracked record per installed cue
PIPELINE_VERSION = 1
AI_RESTRICTED = ("sonniss_gdc", "freesound")  # never shown to an AI model or service, not even as a picture
CONFIG_KEYS = ("format", "peak_max_dbfs", "level_window_ms", "level_tolerance_db", "warning_band_hz", "far")
PROV_SUFFIX = ".provenance.json"  # beside each audition take
CUE_RE = re.compile(r"[a-z0-9][a-z0-9_]*")  # a cue name becomes file and folder names: nothing else is accepted
FFMPEG_TIMEOUT_S = 120
DURATIONS_REMINDER = "now run: cd frontend && npm run sfx:durations"


class RenderError(Exception):
    pass


# ---------- data ----------

def load_config(root=ROOT):
    """data/sfx/config.json with its comments stripped. The DSP runs at one fixed rate, so the config must agree."""
    with open(os.path.join(root, "data", "sfx", "config.json"), encoding="utf-8") as f:
        config = strip_comments(json.load(f))
    fmt = config.get("format", {})
    if (fmt.get("rate"), fmt.get("channels"), fmt.get("bits")) != (dsp.RATE, 1, 16):
        raise RenderError("data/sfx/config.json format %s: this renderer writes %d Hz mono 16-bit (RATE in "
                          "tools/audio/sfx_dsp.py)" % (fmt, dsp.RATE))
    return config


def cv(config, key):
    """A value of the config by dotted key ("far.lowpass_hz", "tiers.3.level_dbfs")."""
    v = config
    for part in key.split("."):
        if not isinstance(v, dict) or part not in v:
            raise RenderError("key %s missing from data/sfx/config.json" % key)
        v = v[part]
    return v


def band(config):
    lo, hi = cv(config, "warning_band_hz")
    return float(lo), float(hi)


def level_target(config, tier):
    return float(cv(config, "tiers.%d.level_dbfs" % tier))


def length_max(config, tier):
    return float(cv(config, "tiers.%d.length_max_s" % tier))


def take_rel(cue, take):
    """Path of one audition take inside the output folder."""
    return "%s/%s_v%d.wav" % (cue, cue, take)


def installed_rel(cue):
    return "%s/%s.wav" % (INSTALL_REL, cue)


def prov_rel(cue):
    return "%s/%s.json" % (PROV_REL, cue)


def record_bytes(record):
    """A provenance record as it is written to disk (--check compares these bytes' content)."""
    return (json.dumps(record, indent=1, sort_keys=True) + "\n").encode("utf-8")


def cue_tier(config, cue):
    if not isinstance(cue, str) or not CUE_RE.fullmatch(cue):
        raise RenderError("%r is not a cue name (lower-case letters, digits and \"_\" only)" % (cue,))
    if cue not in config.get("cues", {}):
        raise RenderError("%s: no such cue in data/sfx/config.json (\"cues\")" % cue)
    tier = int(config["cues"][cue]["tier"])
    if str(tier) not in config.get("tiers", {}):
        raise RenderError("%s: tier %d is not defined in data/sfx/config.json" % (cue, tier))
    return tier


def cue_target(config, cue):
    """Level target of a cue: its tier's level plus its optional volume_db (baked in: the client has no per-cue
    volume)."""
    return level_target(config, cue_tier(config, cue)) + float(config["cues"][cue].get("volume_db", 0.0))


def family_files(root=ROOT):
    d = os.path.join(root, "data", "sfx")
    return sorted(os.path.join(d, n) for n in os.listdir(d) if n.endswith(".json") and n not in NOT_RECIPES)


def load_families(root=ROOT):
    fams = {}
    for p in family_files(root):
        with open(p, encoding="utf-8") as f:
            fam = json.load(f)
        rel = os.path.relpath(p, root).replace("\\", "/")
        if not isinstance(fam, dict) or "family" not in fam or not isinstance(fam.get("cues"), dict):
            raise RenderError("%s: a family file needs \"family\" and \"cues\"" % rel)
        if fam["family"] in fams:
            raise RenderError("%s and %s both declare family %s" % (fams[fam["family"]]["_path"], rel, fam["family"]))
        fam["_path"] = rel
        fams[fam["family"]] = fam
    return fams


def strip_comments(x):
    if isinstance(x, dict):
        return {k: strip_comments(v) for k, v in x.items() if not k.startswith("_")}
    if isinstance(x, list):
        return [strip_comments(v) for v in x]
    return x


def resolve_kit(kit, config):
    out = {}
    for k, v in kit.items():
        if k.startswith("_") or k == "templates":
            continue
        out[k] = cv(config, v["config"]) if isinstance(v, dict) and "config" in v else v
    return out


REF_RE = re.compile(r"^@([A-Za-z0-9_]+)((?:\.[A-Za-z0-9_]+|\[\d+\])*)$")


def resolve_refs(x, kit):
    if isinstance(x, dict):
        return {k: resolve_refs(v, kit) for k, v in x.items()}
    if isinstance(x, list):
        return [resolve_refs(v, kit) for v in x]
    if isinstance(x, str) and x.startswith("@"):
        m = REF_RE.match(x)
        if not m or m.group(1) not in kit:
            raise RenderError("unknown kit reference %s" % x)
        v = kit[m.group(1)]
        try:
            for part in re.findall(r"\.[A-Za-z0-9_]+|\[\d+\]", m.group(2)):
                v = v[int(part[1:-1])] if part.startswith("[") else v[part[1:]]
        except (KeyError, IndexError, TypeError):
            raise RenderError("unknown kit reference %s" % x) from None
        return v
    return x


def expand_templates(layers, templates):
    out = []
    for L in layers:
        if "use" not in L:
            out.append(L)
            continue
        if L["use"] not in templates:
            raise RenderError("unknown template %s" % L["use"])
        mul = float(L.get("pitch_mul", 1.0))
        for T in templates[L["use"]]:
            T = copy.deepcopy(T)
            T["start"] = T.get("start", 0.0) + float(L.get("offset", 0.0))
            T["gain_db"] = T.get("gain_db", 0.0) + float(L.get("gain_db", 0.0))
            for key in ("f0", "f1"):
                if key in T:
                    T[key] = T[key] * mul
            if "seq" in T:
                T["seq"] = [[f * mul, d] for f, d in T["seq"]]
            if "filter" in T and T["filter"].get("track"):
                T["filter"]["f0"] *= mul
                if "f1" in T["filter"]:
                    T["filter"]["f1"] *= mul
            if "dur_mul" in L and "dur" in T:
                T["dur"] = T["dur"] * float(L["dur_mul"])
            out.append(T)
    return out


def resolved_cue(fam, cue, config):
    """The cue recipe with comments stripped, kit references resolved and templates expanded."""
    kit = resolve_kit(fam.get("kit", {}), config)
    templates = resolve_refs(strip_comments(fam.get("kit", {}).get("templates", {})), kit)
    if cue not in fam["cues"]:
        raise RenderError("%s: no such cue in family %s" % (cue, fam.get("family")))
    rec = strip_comments(fam["cues"][cue])
    if "far_of" in rec:
        return rec
    if not isinstance(rec.get("layers"), list) or "seeds" not in (rec.get("variations") or {}):
        raise RenderError("%s: a cue needs \"layers\" and \"variations\" with \"seeds\"" % cue)
    rec = resolve_refs(rec, kit)
    rec["layers"] = expand_templates(rec["layers"], templates)
    return rec


def canonical_hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


# ---------- samples ----------

def ffmpeg_path():
    p = shutil.which("ffmpeg")
    if not p:
        raise RenderError("ffmpeg not found on PATH (needed to decode sample layers)")
    return p


def run_ffmpeg(args, what, text=False):
    """stdout of one ffmpeg call; a failure, a hang or a missing binary is a RenderError naming what was asked."""
    try:
        return subprocess.run([ffmpeg_path()] + args, capture_output=True, text=text, check=True,
                              timeout=FFMPEG_TIMEOUT_S).stdout
    except (subprocess.SubprocessError, OSError) as e:
        raise RenderError("ffmpeg failed (%s): %s" % (what, e)) from e


def ffmpeg_version():
    out = run_ffmpeg(["-version"], "version", text=True)
    return out.splitlines()[0] if out else "ffmpeg"


def decode_sample(path):
    """Mono float at the render rate of any audio file, decoded by ffmpeg (deterministic for one ffmpeg build)."""
    raw = run_ffmpeg(["-v", "error", "-nostdin", "-i", path, "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1",
                      "-ar", str(dsp.RATE), "-"], "decoding %s" % path)
    return np.frombuffer(raw, dtype="<i2").astype(float) / 32768.0


# ---------- render ----------

def variation_params(var_cfg, k, tier, exact_length):
    seeds = var_cfg["seeds"]
    rng = np.random.default_rng(int(seeds[k]))
    psemi = float(var_cfg.get("pitch_semi", 0.0))
    dpct = float(var_cfg.get("dur_pct", 0.0))
    if tier == 1 and psemi != 0.0:
        raise RenderError("tier 1 cue with pitch_semi %s: warnings keep their pitch" % psemi)
    if exact_length and dpct != 0.0:
        raise RenderError("exact-length cue with dur_pct %s" % dpct)
    if k == 0:
        return rng, 1.0, 1.0
    pitch = 2.0 ** (rng.uniform(-1.0, 1.0) * psemi / 12.0)
    tscale = 1.0 + rng.uniform(-1.0, 1.0) * dpct / 100.0
    return rng, pitch, tscale


def take_plan(var_cfg, cue="cue"):
    """The takes a cue renders, in file order -> [(file number, seed, sibling spec or None)]."""
    n = len(var_cfg["seeds"])
    keep = [int(k) for k in var_cfg.get("keep", range(n))]
    if not keep and not var_cfg.get("siblings"):
        raise RenderError("%s: no take left to render" % cue)
    if sorted(set(keep)) != keep or any(k < 0 or k >= n for k in keep):
        raise RenderError("%s: keep %s must be ascending variation numbers below %d" % (cue, keep, n))
    plan = [(k, int(var_cfg["seeds"][k]), None) for k in keep]
    last = n - 1
    for sib in var_cfg.get("siblings", []):
        k = int(sib["take"])
        if k <= last:
            raise RenderError("%s: sibling take %d must be above the %d seeds and every earlier sibling" % (cue, k, n))
        last = k
        plan.append((k, int(sib["seed"]), sib))
    return plan


def sibling_layers(layers, sib, tier, exact_length):
    """A sibling's take of the layers -> (rng for the noise, pitch, time scale, layers, jitter record).
    The designed shifts are exact; the per-layer jitter comes from its own stream ([seed, 1]), three draws a layer."""
    psemi, dpct = float(sib.get("pitch_semi", 0.0)), float(sib.get("dur_pct", 0.0))
    if tier == 1 and psemi != 0.0:
        raise RenderError("tier 1 sibling with pitch_semi %s: warnings keep their pitch" % psemi)
    if exact_length and dpct != 0.0:
        raise RenderError("exact-length sibling with dur_pct %s" % dpct)
    jit = sib.get("jitter", {})
    jr = np.random.default_rng([int(sib["seed"]), 1])
    out, drawn = [], []
    for layer in layers:
        g, f, d = (float(v) for v in jr.uniform(-1.0, 1.0, 3))
        layer = copy.deepcopy(layer)
        if layer.pop("vary", True) is False:
            out.append(layer)
            drawn.append(None)
            continue
        gain = g * float(jit.get("gain_db", 0.0))
        fmul = 1.0 + f * float(jit.get("filter_pct", 0.0)) / 100.0
        dmul = 1.0 + d * float(jit.get("decay_pct", 0.0)) / 100.0
        layer["gain_db"] = layer.get("gain_db", 0.0) + gain
        for key in ("f0", "f1"):
            if key in layer.get("filter", {}):
                layer["filter"][key] = layer["filter"][key] * fmul
        if "decay" in layer.get("env", {}):
            layer["env"]["decay"] = layer["env"]["decay"] * dmul
        if "decays" in layer:
            layer["decays"] = [x * dmul for x in layer["decays"]]
        out.append(layer)
        drawn.append([round(gain, 3), round(fmul, 4), round(dmul, 4)])
    pitch, tscale = 2.0 ** (psemi / 12.0), 1.0 + dpct / 100.0
    meta = {"pitch": round(pitch, 6), "tscale": round(tscale, 6), "sibling": True,
            "layers_gain_db_filter_decay": drawn}
    return np.random.default_rng(int(sib["seed"])), pitch, tscale, out, meta


def far_process(x, config):
    x = dsp.one_pole_lp(x, float(cv(config, "far.lowpass_hz")))
    steps = max(1, int(round(float(cv(config, "far.echo_delay_ms")) / dsp.ECHO_STEP_MS)))
    return dsp.sdsp_echo(x, delay_steps=steps, feedback=float(cv(config, "far.echo_feedback")),
                         mix=float(cv(config, "far.echo_mix")))


def finish(x, target, config, exact_length, loop=False):
    window = float(cv(config, "level_window_ms")) / 1000.0
    y = dsp.normalise(x, target, float(cv(config, "peak_max_dbfs")), window, float(cv(config, "level_tolerance_db")))
    if not loop:  # a loop keeps every sample: a trim or a fade would break its seam
        y = dsp.fit_length(y, exact_length) if exact_length else dsp.trim_tail(y)
    return dsp.to_pcm16(y)


def metrics(pcm, config):
    x = pcm.astype(float) / 32768.0
    lo, hi = band(config)
    return {"len_s": round(len(x) / dsp.RATE, 4),
            "peak_dbfs": round(dsp.peak_db(x), 2),
            "level_dbfs": round(dsp.window_rms_db(x, float(cv(config, "level_window_ms")) / 1000.0), 2),
            "onset_ms": round(dsp.onset_s(x) * 1000.0, 2),
            "warning_band_share": round(dsp.band_share(x, lo, hi), 4)}


def wav_bytes(pcm):
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(dsp.RATE)
        w.writeframes(pcm.tobytes())
    return bio.getvalue()


def render_cue(fam, cue, ctx):
    """Render one cue -> {path relative to the output folder: bytes} ("<cue>/<cue>_vN.wav" and its
    ".provenance.json"). ctx: config, allow, sources, root, cache, shipped (make_ctx)."""
    config = ctx["config"]
    tier = cue_tier(config, cue)
    rec = resolved_cue(fam, cue, config)
    out = {}
    if "far_of" in rec:
        parent = rec["far_of"]
        praw = render_raw(fam, parent, ctx)
        target = cue_target(config, parent) + float(cv(config, "far.gain_db"))
        prec = resolved_cue(fam, parent, config)
        check_far_parent(cue, tier, prec, ctx)
        raws = [(k, seed, far_process(x, config), meta) for k, seed, x, meta in praw["raws"]]
        exact, sources_used, recipe = None, praw["sources"], {"far_of": parent, "parent": prec}
        tool_chain, is_loop = praw["tool_chain"], False
    else:
        r = render_raw(fam, cue, ctx)
        raws, exact, sources_used, tool_chain = r["raws"], r["exact"], r["sources"], r["tool_chain"]
        target = cue_target(config, cue)
        recipe, is_loop = rec, rec.get("loop") is not None
    for k, seed, x, meta in raws:
        pcm = finish(x, target, config, exact, is_loop)
        name = take_rel(cue, k)
        data = wav_bytes(pcm)
        out[name] = data
        samples = [s for s in sources_used if s["source"] != srcs.MOSS_SOURCE]
        prov = {
            "file": name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "cue": cue,
            "family": fam["family"],
            "recipe_file": fam["_path"],
            "recipe_sha256": canonical_hash(recipe),
            "derived_from": recipe.get("far_of"),
            "variation": k,
            "seed": seed,
            "jitter": meta,
            "tier": tier,
            "level_target_dbfs": round(target, 2),
            "format": {"rate": dsp.RATE, "channels": 1, "bits": 16},
            "config": dict({key: cv(config, key) for key in CONFIG_KEYS}, cue=config["cues"][cue]),
            "sources": sources_used,
            "third_party_audio": bool(samples),
            "ai_restricted_audio": any(s["source"] in AI_RESTRICTED for s in samples),
            "ai_exposure": "generated" if any(s["source"] == srcs.MOSS_SOURCE for s in sources_used) else "none",
            "generator": {"tool": "tools/audio/sfx_render.py", "pipeline_version": PIPELINE_VERSION,
                          "python": "%d.%d" % sys.version_info[:2], "tool_chain": tool_chain},
            "metrics": metrics(pcm, config),
        }
        out[name + PROV_SUFFIX] = record_bytes(prov)
    return out


def check_far_parent(cue, tier, prec, ctx):
    """A _far cue ships its parent's layers at its OWN tier, so the tier rules are applied again here: the parent was
    only gated at the parent's tier."""
    if prec.get("loop") is not None:
        raise RenderError("%s: a _far cue of a loop is not supported (the echo and the tail trim break its seam)" % cue)
    _recs, errs = srcs.check_cue_layers(cue, prec["layers"], tier, ctx["allow"], ctx["sources"], ctx["root"])
    if errs:
        raise RenderError("licence gate refused:\n  " + "\n  ".join(errs))
    var_cfg = prec["variations"]
    shifts = [var_cfg.get("pitch_semi", 0.0)] + [s.get("pitch_semi", 0.0) for s in var_cfg.get("siblings", [])]
    if tier == 1 and any(float(p) != 0.0 for p in shifts):
        raise RenderError("%s: tier 1 cue derived from takes with pitch_semi: warnings keep their pitch" % cue)


def render_raw(fam, cue, ctx):
    """Un-normalised renders of every take, as (file number, seed, signal, jitter record) (cached per run, so a
    _far cue reuses its parent's)."""
    if cue in ctx["cache"]:
        return ctx["cache"][cue]
    config = ctx["config"]
    tier = cue_tier(config, cue)
    rec = resolved_cue(fam, cue, config)
    if "far_of" in rec:
        raise RenderError("%s: a _far cue cannot be a parent" % cue)
    recs, errs = srcs.check_cue_layers(cue, rec["layers"], tier, ctx["allow"], ctx["sources"], ctx["root"])
    if errs:
        raise RenderError("licence gate refused:\n  " + "\n  ".join(errs))
    moss = [r for r in recs.values() if r["source"] == srcs.MOSS_SOURCE]
    if moss and ctx.get("shipped") and not ctx["allow"]["sources"][srcs.MOSS_SOURCE].get("disclosure_date"):
        raise RenderError("%s: MOSS layers ship only after the game's AI disclosure is updated (allowlist "
                          "moss_v2.disclosure_date)" % cue)
    clips = {ref: decode_sample(os.path.join(ctx["root"], r["file"])) for ref, r in recs.items()}
    sources_used = [{"ref": ref, "source": r["source"], "sha256": r["sha256"], "licence": r["licence"],
                     "record_sha256": canonical_hash(r)} for ref, r in sorted(recs.items())]
    tool_chain = ["numpy %s" % np.__version__] + ([ffmpeg_version()] if recs else [])
    exact = rec.get("length")
    exact = float(exact) if exact is not None else None
    var_cfg = rec["variations"]
    loop = rec.get("loop")
    if loop is not None:
        if exact or len(var_cfg["seeds"]) != 1 or var_cfg.get("siblings") or float(var_cfg.get("pitch_semi", 0)) \
                or float(var_cfg.get("dur_pct", 0)):
            raise RenderError("%s: a loop is one take with no length, pitch or time shift" % cue)
        if (rec.get("snes") or {}).get("echo"):
            raise RenderError("%s: a loop takes no echo (its tail would not wrap)" % cue)
    raws = []
    for k, seed, sib in take_plan(var_cfg, cue):
        if sib is None:
            rng, pitch, tscale = variation_params(var_cfg, k, tier, exact)
            layers, meta = rec["layers"], {"pitch": round(pitch, 6), "tscale": round(tscale, 6)}
        else:
            rng, pitch, tscale, layers, meta = sibling_layers(rec["layers"], sib, tier, exact)
        parts = [dsp.render_layer(L, rng, pitch, tscale, clips.get(L.get("ref"))) for L in layers]
        x = dsp.snes_pass(dsp.mix_layers(parts), rec.get("snes"))
        if loop is not None:
            try:
                x = dsp.make_loop(x, float(loop), float(rec.get("loop_xfade", 0.04)))
            except ValueError as e:
                raise RenderError("%s: %s" % (cue, e)) from e
        raws.append((k, seed, x, meta))
    res = {"raws": raws, "exact": exact, "sources": sources_used, "tool_chain": tool_chain}
    ctx["cache"][cue] = res
    return res


def make_ctx(root=ROOT, shipped=True):
    """shipped: the render is headed for the game (--install, --check), so a MOSS layer needs the disclosure date.
    Audition renders into reports/ pass False."""
    return {"config": load_config(root), "allow": srcs.load_allowlist(
        os.path.join(root, "data", "sfx", "allowlist.json")), "sources": srcs.load_sources(
        os.path.join(root, "data", "sfx", "sources.json")), "root": root, "cache": {}, "shipped": shipped}


def render_all(families, only_family=None, only_cue=None, ctx=None):
    ctx = ctx or make_ctx()
    out = {}
    for name, fam in sorted(families.items()):
        if only_family and name != only_family:
            continue
        for cue in fam["cues"]:
            if cue.startswith("_") or (only_cue and cue != only_cue):
                continue
            out.update(render_cue(fam, cue, ctx))
    return out


def write_outputs(out, dest):
    """Write a render into dest. Takes of the same cues left there by an earlier render (a recipe that no longer
    makes them) are removed first, so the audition page never shows a stale take."""
    for cue in sorted({rel.split("/")[0] for rel in out}):
        folder = os.path.join(dest, cue)
        if os.path.isdir(folder):
            for nm in os.listdir(folder):
                take = re.match(r"^%s_v\d+\.wav(\.provenance\.json)?$" % re.escape(cue), nm)
                if take and "%s/%s" % (cue, nm) not in out:
                    os.remove(os.path.join(folder, nm))
    for rel, data in sorted(out.items()):
        p = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)


# ---------- install and check ----------

def find_family(families, cue):
    for _name, fam in sorted(families.items()):
        if cue in fam["cues"] and not cue.startswith("_"):
            return fam
    raise RenderError("%s: no recipe in data/sfx/ makes this cue" % cue)


def installed_files(out, cue, take):
    """The game file and its provenance record for one take of a rendered cue -> (wav bytes, record dict)."""
    rel = take_rel(cue, take)
    record = json.loads(out[rel + PROV_SUFFIX])
    record["installed"] = {"file": installed_rel(cue), "take": take}
    return out[rel], record


def install_cue(cue, take=None, root=ROOT, force=False):
    """Render one cue fresh (through the gate) and write the picked take into the game tree under root.
    Returns (installed wav path, provenance path, the record), paths relative to root."""
    fam = find_family(load_families(root), cue)
    out = render_cue(fam, cue, make_ctx(root, shipped=True))
    takes = sorted(json.loads(data)["variation"] for rel, data in out.items() if rel.endswith(PROV_SUFFIX))
    if take is None:
        if len(takes) != 1:
            raise RenderError("%s has takes %s: say which one with --take N" % (cue, takes))
        take = takes[0]
    if take not in takes:
        raise RenderError("%s has no take %s (takes: %s)" % (cue, take, takes))
    data, record = installed_files(out, cue, take)
    wav_rel, rec_rel = installed_rel(cue), prov_rel(cue)
    wav_p, prov_p = os.path.join(root, wav_rel), os.path.join(root, rec_rel)
    if os.path.exists(wav_p) and not os.path.exists(prov_p) and not force:
        raise RenderError("refusing to overwrite %s: it has no provenance record (%s), so this pipeline did not make "
                          "it (a legacy sound from tools/generate_audio.py?). Pass --force to replace it" % (
                              wav_rel, rec_rel))
    for p, blob in ((wav_p, data), (prov_p, record_bytes(record))):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + ".tmp", "wb") as f:  # no half-written file under the final name
            f.write(blob)
        os.replace(p + ".tmp", p)
    return wav_rel, rec_rel, record


def _same_record(a, b):
    """Provenance records agree. "generator" (python and numpy versions) is left out: it does not change what the
    file is when the bytes already match."""
    return {k: v for k, v in a.items() if k != "generator"} == {k: v for k, v in b.items() if k != "generator"}


def _unrenderable_status(cue, record, absent, ctx, root):
    """Result row of an installed cue whose original is not on this machine. It cannot be re-rendered, but every
    check that needs no original still runs: the installed file is the one its record names, and each source record
    still passes the gate (a source switched off, or a swapped file, is not "skipped")."""
    wav_p = os.path.join(root, installed_rel(cue))
    if not os.path.exists(wav_p):
        return cue, "differs", "installed file missing: %s" % installed_rel(cue)
    if srcs.sha256_file(wav_p) != record.get("sha256"):
        return cue, "differs", "%s is not the file its provenance record names" % installed_rel(cue)
    errs = []
    for s in record.get("sources", []):
        rec = ctx["sources"].get("sources", {}).get(s.get("ref"))
        if rec is None:
            errs.append("%s: no record in data/sfx/sources.json" % s.get("ref"))
        else:
            errs += srcs.record_errors(rec, ctx["allow"], root, absent_ok=True)
    if errs:
        return cue, "error", "licence gate refused: " + "; ".join(errs)
    return cue, "skipped", "original not present (%s)" % ", ".join(absent)


def check_installed(root=ROOT):
    """Compare a fresh render with every installed cue (one with a record under data/sfx/provenance/).
    Returns [(cue, status, detail)], status "ok" | "differs" | "error" | "skipped". "skipped" only when an original
    the cue needs is absent AND its source's originals are git-ignored (this repo is public; expected in CI)."""
    prov_dir = os.path.join(root, PROV_REL)
    names = sorted(n for n in os.listdir(prov_dir) if n.endswith(".json")) if os.path.isdir(prov_dir) else []
    if not names:
        return []
    families, ctx = load_families(root), make_ctx(root, shipped=True)
    results = []
    for nm in names:
        cue = os.path.splitext(nm)[0]
        try:
            with open(os.path.join(prov_dir, nm), encoding="utf-8") as f:
                record = json.load(f)
            take = int(record["installed"]["take"])
        except (ValueError, KeyError, TypeError) as e:
            results.append((cue, "error", "unreadable provenance record %s/%s (%s)" % (PROV_REL, nm, e)))
            continue
        known = ctx["sources"].get("sources", {})
        absent = [s.get("ref") for s in record.get("sources", []) if s.get("ref") in known
                  and srcs.original_absent_and_ignored(known[s["ref"]], ctx["allow"], root)]
        if absent:
            results.append(_unrenderable_status(cue, record, absent, ctx, root))
            continue
        try:
            out = render_cue(find_family(families, cue), cue, ctx)
            if take_rel(cue, take) not in out:
                raise RenderError("%s: the recipe no longer renders take %d" % (cue, take))
            data, fresh = installed_files(out, cue, take)
        except RenderError as e:
            results.append((cue, "error", str(e)))
            continue
        except (KeyError, IndexError, TypeError, ValueError) as e:  # one bad recipe is one row, not the whole run
            results.append((cue, "error", "malformed recipe (%s: %s)" % (type(e).__name__, e)))
            continue
        wav_p = os.path.join(root, installed_rel(cue))
        installed = None
        if os.path.exists(wav_p):
            with open(wav_p, "rb") as f:
                installed = f.read()
        if installed is None:
            results.append((cue, "differs", "installed file missing: %s" % installed_rel(cue)))
        elif installed != data:
            results.append((cue, "differs", "%s is not what the recipe renders now" % installed_rel(cue)))
        elif not _same_record(record, fresh):
            results.append((cue, "differs", "%s/%s is not the record of a fresh render" % (PROV_REL, nm)))
        else:
            results.append((cue, "ok", ""))
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", default=ROOT, help=argparse.SUPPRESS)
    ap.add_argument("--family")
    ap.add_argument("--cue")
    ap.add_argument("--out", help="render into this folder instead of %s/" % OUT_REL)
    ap.add_argument("--check", action="store_true", help="compare a fresh render with every installed cue")
    ap.add_argument("--install", metavar="CUE", help="write one take of CUE into %s/" % INSTALL_REL)
    ap.add_argument("--take", type=int, help="with --install: the take number (the N of <cue>_vN.wav)")
    ap.add_argument("--force", action="store_true",
                    help="with --install: replace an installed file that has no provenance record")
    args = ap.parse_args(argv)
    if args.check and args.install:
        ap.error("--check and --install are separate runs")
    if (args.take is not None or args.force) and not args.install:
        ap.error("--take and --force go with --install")
    root = args.root
    try:
        if args.check:
            results = check_installed(root)
            for cue, status, detail in results:
                print("sfx_render --check: %-24s %s%s" % (cue, status, ": " + detail if detail else ""))
            bad = [r for r in results if r[1] in ("differs", "error")]
            print("sfx_render --check: %d installed cues, %d ok, %d skipped, %d differ or fail" % (
                len(results), sum(r[1] == "ok" for r in results), sum(r[1] == "skipped" for r in results), len(bad)))
            return 1 if bad else 0
        if args.install:
            wav_rel, rec_rel, record = install_cue(args.install, args.take, root, args.force)
            m = record["metrics"]
            print("installed %s take %d -> %s (%.2f s, peak %.2f dBFS, level %.2f dBFS)" % (
                args.install, record["installed"]["take"], wav_rel, m["len_s"], m["peak_dbfs"], m["level_dbfs"]))
            print("provenance -> %s" % rec_rel)
            print(DURATIONS_REMINDER)
            return 0
        out = render_all(load_families(root), args.family, args.cue, make_ctx(root, shipped=False))
        if not out and (args.family or args.cue):
            raise RenderError("nothing to render: no cue matches --family %s --cue %s" % (args.family, args.cue))
    except RenderError as e:
        print("sfx_render: %s" % e, file=sys.stderr)
        return 2
    dest = args.out or os.path.join(root, OUT_REL)
    write_outputs(out, dest)
    for rel in sorted(out):
        if rel.endswith(PROV_SUFFIX):
            m = json.loads(out[rel])["metrics"]
            print("%-40s %5.2fs peak %6.2f level %6.2f onset %4.1fms band %.2f" % (
                rel[:-len(PROV_SUFFIX)], m["len_s"], m["peak_dbfs"], m["level_dbfs"], m["onset_ms"], m["warning_band_share"]))
    print("%d files -> %s" % (len(out), dest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
